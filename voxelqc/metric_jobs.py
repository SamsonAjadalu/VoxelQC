"""On-demand cohort measurements with input-versioned caches and review links."""

import csv
import io
import json
import os
import tempfile
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path
from threading import Event, Lock, Thread

import nibabel

from .catalog import digest, unique_columns
from .config import IDS
from .imaging import Cache, version
from .metrics import METRIC_FIELDS, METRIC_VERSION, calculate_metrics, metric_column, required_images


PREFERRED = {"image": ("mean", "std", "nonfinite"), "mask": ("volume",), "overlap": ("dice", "jaccard"),
             "correlation": ("pearson_r",), "temporal": ("mean_tsnr", "mean_dvars")}


def stamp(path):
    if path is None:
        return None
    try:
        return list(version(path))
    except OSError:
        return [str(path), None]


def read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(data, output, ensure_ascii=False, allow_nan=False)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def cell(value):
    return "" if value is None else str(value)


class MetricPlan:
    def __init__(self, catalog, task, directory):
        self.task = task
        self.specs = task["metrics"]
        self.roles = sorted({role for spec in self.specs for role in required_images(spec)})
        self.path = directory / (digest((str(catalog.config), str(catalog.root), task["name"])) + ".json")
        metadata = list(dict.fromkeys(key for item in task["cases"] for key in item["meta"]))
        reserved = set(IDS) | {"case_id", "metric_definition_version", "source_revision"}
        self.metadata_columns = unique_columns(metadata, reserved, "Metadata")
        raw = [metric_column(spec, field) for spec in self.specs
               for field in (*METRIC_FIELDS[spec["type"]], "status")]
        self.columns = unique_columns(raw, reserved | set(metadata), "Generated")
        self.fields = [*IDS, *self.metadata_columns.values(), *self.columns.values()]
        self.help = {}
        self.preferred = []
        self.numeric = []
        for spec in self.specs:
            kind = spec["type"]
            for field, (unit, description) in METRIC_FIELDS[kind].items():
                column = self.columns[metric_column(spec, field)]
                self.help[column] = {"description": description, **({"unit":unit} if unit else {})}
                if field != "orientation":
                    self.numeric.append(column)
                if field in PREFERRED[kind]:
                    self.preferred.append(column)

    def paths(self, catalog, item):
        return {role: catalog.assets[item["assets"][role]] for role in self.roles if role in item["assets"]}

    def snapshot(self, catalog):
        inputs = []
        for item in self.task["cases"]:
            paths = self.paths(catalog, item)
            inputs.append({"case_id":item["id"], "key":item["key"], "metadata":item["meta"],
                           "sources":{role:stamp(paths.get(role)) for role in self.roles}})
        return inputs


class MetricJobs:
    """At most one background job for a workspace, with cooperative cancellation."""

    def __init__(self, catalog, cache_dir):
        self.catalog = catalog
        directory = Path(cache_dir) / "metrics"
        self.plans = {}
        self.by_task = {}
        self.sources = {}
        self.lock = Lock()
        self.jobs = {}
        self.active = None
        reserved = set(catalog.tasks)
        for task in catalog.tasks.values():
            if not task.get("metrics"):
                continue
            name = base = task["name"] + " · Generated QC metrics"
            suffix = 2
            while name in reserved:
                name = f"{base} ({suffix})"
                suffix += 1
            reserved.add(name)
            self.plans[name] = MetricPlan(catalog, task, directory / "tables")
            self.by_task[task["name"]] = name
            self.sources[name] = {catalog.config:stamp(catalog.config)}
            inventory = getattr(catalog, "inventory", None)
            if inventory is not None:
                self.sources[name][inventory.path] = stamp(inventory.path)
            for key in ("metadata", task["name"] + ".metadata"):
                if spec := catalog.table_specs.get(key):
                    path = catalog.root / spec["file"]
                    self.sources[name][path] = stamp(path)
        self.cache = Cache(directory / "values") if self.plans else None

    def snapshot(self, name):
        if any(stamp(path) != expected for path, expected in self.sources[name].items()):
            raise ValueError("The workspace, inventory or metadata changed. Restart VoxelQC before computing metrics.")
        plan = self.plans[name]
        inputs = plan.snapshot(self.catalog)
        return inputs, digest((METRIC_VERSION, plan.specs, plan.fields, inputs, list(self.sources[name].values())))

    def inspect(self, name):
        plan = self.plans[name]
        with self.lock:
            job = dict(self.jobs.get(name, {}))
        total = len(plan.task["cases"])
        if job.get("state") in {"running", "cancelling"}:
            return job, None
        stored = read_json(plan.path)
        if isinstance(stored, dict) and stored.get("version") == METRIC_VERSION:
            try:
                _, revision = self.snapshot(name)
                rows = stored.get("rows")
                if (stored.get("revision") == revision and stored.get("fields") == plan.fields and
                        isinstance(rows, list) and len(rows) == total and
                        stored.get("numeric_fields") == plan.numeric and
                        stored.get("preferred_fields") == plan.preferred and stored.get("metric_help") == plan.help and
                        all(isinstance(row, dict) and row.get("case_id") == item["id"] and
                            isinstance(row.get("values"), dict) and set(row["values"]) == set(plan.fields) and
                            all(isinstance(value, str) for value in row["values"].values()) and
                            isinstance(row.get("source_revision"), str)
                            for row, item in zip(rows, plan.task["cases"], strict=True)) and
                        isinstance(stored.get("unavailable"), int)):
                    return {"state":"ready", "completed":total, "total":total,
                            "unavailable":stored["unavailable"], "revision":revision}, stored
            except (ValueError, KeyError) as exc:
                return {"state":"failed", "completed":0, "total":total, "message":str(exc)}, None
        if job.get("state") in {"failed", "cancelled"}:
            return job, None
        return {"state":"stale" if stored else "idle", "completed":0, "total":total}, None

    def start(self, name):
        with self.lock:
            if self.active is not None:
                if self.active[0] != name:
                    raise ValueError("Another QC metric calculation is running. Wait for it to finish or cancel it.")
                return dict(self.jobs[name])
            stop = Event()
            self.active = (name, stop)
            self.jobs[name] = {"state":"running", "completed":0, "total":len(self.plans[name].task["cases"]), "unavailable":0}
            worker = Thread(target=self.run, args=(name, stop), daemon=True, name="voxelqc-metrics")
            worker.start()
            return dict(self.jobs[name])

    def cancel(self, name):
        with self.lock:
            if self.active is not None and self.active[0] == name:
                self.active[1].set()
                self.jobs[name]["state"] = "cancelling"
        return self.inspect(name)[0]

    def measurement(self, spec, paths, source_revisions, check):
        used = required_images(spec)
        selected = {role: paths[role] for role in used if role in paths}
        revisions = {role: source_revisions[role] for role in used}
        key = digest(("measurement", METRIC_VERSION, spec["type"], spec["images"], spec.get("mask"), revisions))

        def valid(path):
            data = read_json(path)
            return (isinstance(data, dict) and set(data) == {"values", "notes"} and
                    isinstance(data["values"], dict) and set(data["values"]) <= set(METRIC_FIELDS[spec["type"]]) and
                    isinstance(data["notes"], list) and all(isinstance(note, str) for note in data["notes"]))

        def compute(path):
            result = calculate_metrics(spec, selected, check)
            if any(stamp(selected.get(role)) != revisions[role] for role in used):
                raise ValueError("An input image changed during QC measurement")
            path.write_text(json.dumps(result, allow_nan=False), encoding="utf-8")

        try:
            path, _ = self.cache.get(key, ".json", compute, valid, nullcontext())
            result = read_json(path)
            if result is None:
                raise ValueError("The cached measurement could not be read")
            return result, False
        except InterruptedError:
            raise
        except (OSError, ValueError, EOFError, nibabel.filebasedimages.ImageFileError) as exc:
            return {"values":{}, "notes":[str(exc)]}, True

    def run(self, name, stop):
        def check():
            if stop.is_set():
                raise InterruptedError("QC metric calculation cancelled")

        plan = self.plans[name]
        try:
            inputs, revision = self.snapshot(name)
            rows = []
            unavailable = 0
            for source, item in zip(inputs, plan.task["cases"], strict=True):
                check()
                paths = plan.paths(self.catalog, item)
                values = dict.fromkeys(plan.fields, "")
                values.update(zip(IDS, item["key"]))
                values.update((alias, item["meta"].get(column, "")) for column, alias in plan.metadata_columns.items())
                for spec in plan.specs:
                    check()
                    result, error = self.measurement(spec, paths, source["sources"], check)
                    for field, value in result["values"].items():
                        values[plan.columns[metric_column(spec, field)]] = cell(value)
                    description = " · ".join(result["notes"])
                    status = ("Unavailable · " + description) if error else (description or "Available")
                    values[plan.columns[metric_column(spec, "status")]] = status
                    unavailable += int(error)
                rows.append({"case_id":item["id"], "values":values, "source_revision":digest(source["sources"])})
                with self.lock:
                    self.jobs[name].update(completed=len(rows), unavailable=unavailable)
            check()
            if self.snapshot(name)[1] != revision:
                raise ValueError("Inputs changed during calculation. Run the measurements again.")
            write_json(plan.path, {"version":METRIC_VERSION, "revision":revision, "task":plan.task["name"],
                                  "created":datetime.now(timezone.utc).isoformat(), "specs":plan.specs,
                                  "inputs":inputs, "fields":plan.fields, "metric_help":plan.help,
                                  "numeric_fields":plan.numeric, "preferred_fields":plan.preferred,
                                  "rows":rows, "unavailable":unavailable})
            state = {"state":"ready", "revision":revision}
        except InterruptedError:
            state = {"state":"cancelled", "message":"Metric calculation cancelled"}
        except Exception as exc:
            state = {"state":"failed", "message":str(exc) or type(exc).__name__}
        with self.lock:
            self.jobs[name].update(state)
            self.active = None

    def manifest(self, manifest):
        if not self.plans:
            return manifest
        for index, task in enumerate(manifest["tasks"]):
            name = self.by_task.get(task["name"])
            if name is None:
                continue
            _, result = self.inspect(name)
            if result is None:
                continue
            plan = self.plans[name]
            by_case = {row["case_id"]:row["values"] for row in result["rows"]}
            cases = [{**item, "meta":{**item["meta"], **{column:by_case[item["id"]][column]
                      for column in plan.columns.values()}}} for item in task["cases"]]
            manifest["tasks"][index] = {**task, "cases":cases, "display_columns":[*task["display_columns"], *plan.preferred]}
        return manifest

    @staticmethod
    def export_csv(result):
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        writer.writerow(["case_id", "metric_definition_version", "source_revision", *result["fields"]])
        for row in result["rows"]:
            writer.writerow([row["case_id"], result["version"], row["source_revision"],
                             *(row["values"][field] for field in result["fields"])])
        return output.getvalue()
