"""Translate optional workspace builder fields to and from ordinary YAML settings."""
import json
import re
from collections import defaultdict

from .catalog import read_table, table_reader
from .config import IDS, relative
from .ratings import is_score, parse_ratings
from .workspace_yaml import mapping, named_metadata, sequence, text


IDENTIFIERS = tuple(field + "_column" for field in IDS)
HEADER_ALIASES = {
    "subject_column": {"subject", "subjectid", "sub", "subid", "participant", "participantid", "patient", "patientid"},
    "session_column": {"session", "sessionid", "ses", "sesid", "visit", "visitid"},
    "run_column": {"run", "runid", "runnumber"},
}


def table_headers(root, filename):
    """Read only the header. Preview reads and validates the actual rows."""
    path = root / relative(text(filename, "Metadata path"))
    if not path.is_file():
        raise ValueError(f"Metadata file not found: {filename}")
    with table_reader(path) as reader:
        headers = reader.fieldnames
    if not headers or any(not h.strip() for h in headers) or len(set(headers)) != len(headers):
        raise ValueError(f"{filename}: missing or duplicate table headers")
    return headers


def suggest_identifiers(headers):
    # Match common spelling variations only for suggestions. The saved column
    # name and the values used in joins retain their exact original strings.
    names = {header: re.sub(r"[ _-]", "", header.strip().casefold()) for header in headers}
    result = {}
    for field, aliases in HEADER_ALIASES.items():
        candidates = [header for header, name in names.items() if name in aliases]
        if not candidates and field == "subject_column":
            candidates = [header for header, name in names.items() if name == "id"]
        if len(candidates) == 1:
            result[field] = candidates[0]
    return result


def table_draft(root, spec):
    entry = {k: spec[k] for k in ("file", *IDENTIFIERS) if k in spec}
    try:
        entry["headers"] = table_headers(root, spec["file"])
    except (OSError, ValueError) as exc:
        # A legacy workspace with a missing source can still be repaired.
        entry.update(headers=[], error=str(exc))
    return entry


def metadata_draft(root, document, tasks):
    metadata = document.get("metadata")
    if not metadata:
        return {}
    if not named_metadata(metadata):
        return {"legacy_metadata": table_draft(root, metadata)}
    keys = {task["name"]: task["key"] for task in tasks}
    tables = []
    for name, spec in metadata.items():
        entry = dict(name=name, **table_draft(root, spec))
        if "tasks" in spec:
            entry["tasks"] = [keys[task] for task in spec["tasks"]]
        if "metric_details" in spec:
            entry["details"] = [dict(column=column, **details) for column, details in spec["metric_details"].items()]
        tables.append(entry)
    return {"metadata": tables}


def optional_rows(value, field):
    if not isinstance(value, list):
        raise ValueError(f"{field} requires a list")
    return [mapping(row, field) for row in value]


def table_columns(row):
    columns = {k: text(row[k], k) for k in IDENTIFIERS if row.get(k, "") != ""}
    text(columns.get("subject_column"), "Subject column")
    return {"file": relative(text(row.get("file"), "Metadata path")), **columns}


def update_legacy_table(target, draft, root, *, root_changed):
    """Keep legacy columns, Group QC inheritance and older TSV extensions intact."""
    if "metadata" not in target or "legacy_metadata" not in draft:
        return
    original = target["metadata"]
    selection = table_columns(mapping(draft["legacy_metadata"], "Legacy metadata"))
    updated = {k: v for k, v in original.items() if k not in IDENTIFIERS}
    updated.update(selection)
    if updated == original and not root_changed:
        return
    filename = updated["file"]
    if filename != original["file"] and not filename.lower().endswith((".csv", ".tsv")):
        raise ValueError("Choose a CSV or TSV file")
    identifiers = [updated[k] for k in IDENTIFIERS if k in updated]
    if len(set(identifiers)) != len(identifiers):
        raise ValueError(f"{filename}: choose distinct identifier columns")
    if not (root / filename).is_file():
        raise ValueError(f"Metadata file not found: {filename}")
    header, _ = read_table(root / filename)
    required = set(identifiers) | set(original.get("columns", []))
    if missing := required - set(header):
        raise ValueError(f"{filename}: configured columns missing: {', '.join(sorted(missing))}")
    target["metadata"] = updated


def update_metadata(document, entries, task_names):
    tables = {}
    for row in optional_rows(entries, "Metadata tables"):
        name = text(row.get("name"), "Table name")
        if name in tables:
            raise ValueError(f"Duplicate metadata table name: {name}")
        spec = table_columns(row)
        if "tasks" in row:
            selected = sequence(row["tasks"], f"{name} selected tasks")
            if any(not isinstance(key, str) or key not in task_names for key in selected):
                raise ValueError(f"{name}: choose existing review tasks")
            spec["tasks"] = [task_names[key] for key in selected]
        if "details" in row:
            details = {}
            for item in optional_rows(row["details"], f"{name} metric details"):
                column = text(item.get("column"), f"{name} metric column")
                if column in details:
                    raise ValueError(f"{name}: duplicate details for {column!r}")
                details[column] = {k: text(item[k], k) for k in ("name", "unit", "description") if item.get(k, "") != ""}
            spec["metric_details"] = details
        tables[name] = spec
    if tables:
        document["metadata"] = tables
    else:
        document.pop("metadata", None)


def task_options_draft(task, roles):
    ratings = []
    for criterion in task["options"].get("ratings", []):
        first = criterion["choices"][0]
        kind = "pair" if len(first) == 2 else "score" if "score" in first else "text"
        choices = [{key: str(value) for key, value in choice.items()} for choice in criterion["choices"]]
        ratings.append(dict(id=criterion["id"], name=criterion["name"], type=kind, choices=choices))
    metrics = []
    for spec in task.get("metrics", []):
        row = dict(name=spec["name"], type=spec["type"], image=roles[spec["images"][0]])
        if len(spec["images"]) == 2:
            row["second"] = roles[spec["images"][1]]
        if "mask" in spec:
            row["mask"] = roles[spec["mask"]]
        metrics.append(row)
    return {"ratings": ratings, "metrics": metrics}


def same_scale(left, right):
    """Reordering the menu or writing a numeric score as a float is harmless."""
    def choices(scale):
        return {(item.get("score"), item.get("label")) for item in scale["choices"]}
    return right is not None and left["name"] == right["name"] and choices(left) == choices(right)


def remember_criterion_definitions(con, catalog):
    """Protect shared rating IDs, even for hand-authored YAMLs opened concurrently."""
    con.execute("""CREATE TABLE IF NOT EXISTS workspace_task_scales (
                   dataset TEXT, task TEXT, criterion TEXT, config TEXT, definition TEXT,
                   PRIMARY KEY(dataset,task,criterion,config))""")
    # Called inside the same BEGIN IMMEDIATE as workspace registration. Retain
    # the owner even after a criterion is removed so its old scores stay reserved.
    for name, task in catalog.tasks.items():
        for criterion in task["options"].get("ratings", []):
            key = criterion["id"]
            binding = (catalog.namespace, name, key, str(getattr(catalog, "owner", catalog.config)))
            for other, in con.execute("""SELECT definition FROM workspace_task_scales
                                         WHERE dataset=? AND task=? AND criterion=? AND config!=?""", binding):
                if not same_scale(criterion, json.loads(other)):
                    raise ValueError(f"[{name}] Another workspace uses rating ID {key!r} with a different "
                                     "name or scale in this dataset. Choose a different criterion ID "
                                     "or use a separate --state directory.")
            con.execute("""INSERT INTO workspace_task_scales VALUES(?,?,?,?,?)
                           ON CONFLICT(dataset,task,criterion,config) DO UPDATE SET definition=excluded.definition""",
                        (*binding, json.dumps(criterion, sort_keys=True)))


def dataset_criteria(con, dataset):
    """Return the IDs in use by recorded reviews, including retired criteria."""
    recorded = defaultdict(set)
    for task, raw, versioned in con.execute("""
            SELECT i.task,v.record,1 FROM review_versions v JOIN review_case_identities i USING(dataset,id)
             WHERE v.dataset=? AND v.record LIKE '%"ratings"%'
            UNION ALL
            SELECT i.task,r.ratings,0 FROM review_ratings r JOIN review_case_identities i USING(dataset,id)
             WHERE r.dataset=?""", (dataset, dataset)):
        record = json.loads(raw)
        recorded[task].update(record.get("ratings", {}) if versioned else record)
    return recorded


def target_scales(con, dataset, config=None):
    """Look up the selected dataset independently of the currently open workspace."""
    tables = {name for name, in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    scales = defaultdict(dict)
    if "workspace_task_scales" in tables:
        for name, key, owner, definition in con.execute(
                "SELECT task,criterion,config,definition FROM workspace_task_scales WHERE dataset=?", (dataset,)):
            other = scales[name].setdefault(key, [])
            if owner != config:
                other.append(json.loads(definition))
    if {"review_versions", "review_case_identities", "review_ratings"} <= tables:
        for name, keys in dataset_criteria(con, dataset).items():
            for key in keys:
                # Older review files contain only the chosen value, insufficient
                # to establish the meaning of a scale.
                scales[name].setdefault(key, [None])
    return scales


def recorded_criteria(con, config):
    """Reserve IDs recorded under this task's earlier names and dataset roots."""
    by_dataset = defaultdict(dict)
    for dataset, name, identity in con.execute("""
            SELECT dataset,name,identity FROM workspace_task_names
            JOIN workspace_task_datasets USING(identity) WHERE config=?""", (str(config),)):
        by_dataset[dataset][name] = identity
    recorded = defaultdict(set)
    for dataset, names in by_dataset.items():
        owners = defaultdict(set)
        for name, key, owner in con.execute(
                "SELECT task,criterion,config FROM workspace_task_scales WHERE dataset=?", (dataset,)):
            owners[name, key].add(owner)
        for task, keys in dataset_criteria(con, dataset).items():
            if task in names:
                # A scale seen only through another YAML can still be shared
                # when its definition matches. Unknown legacy IDs stay reserved.
                recorded[names[task]].update(key for key in keys if not owners[task, key]
                                             or str(config) in owners[task, key])
    return recorded


def rating_score(value, name):
    raw = str(value).strip()
    if not re.fullmatch(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?", raw):
        raise ValueError(f"{name}: enter a number for every score")
    score = int(raw) if re.fullmatch(r"[+-]?\d+", raw) else float(raw)
    if not is_score(score) or (score == 0 and re.search("[1-9]", re.split("[eE]", raw)[0])):
        raise ValueError(f"{name}: score {raw} is outside the range that the browser can save reliably")
    return score


def rating_definitions(rows, original, recorded, scales):
    result = {}
    reserved = set(original) | set(recorded)
    names = set()
    for row in optional_rows(rows, "Rating criteria"):
        name = text(row.get("name"), "Criterion name")
        visible_name = " ".join(name.split())
        if visible_name in names:
            raise ValueError(f"Duplicate rating criterion name: {name!r}. Give each criterion a distinct name.")
        names.add(visible_name)
        kind = row.get("type")
        if kind not in ("text", "score", "pair"):
            raise ValueError(f"{name}: choose a rating type")
        choices = []
        for item in sequence(row.get("choices"), f"{name} choices"):
            item = mapping(item, f"{name} choice")
            if kind == "text":
                choices.append(text(item.get("label"), f"{name} label"))
            elif kind == "score":
                choices.append(rating_score(item.get("score"), name))
            else:
                choices.append(dict(score=rating_score(item.get("score"), name),
                                    label=text(item.get("label"), f"{name} label")))
        spec = {"choices": choices}
        if kind == "text" and len({" ".join(label.split()) for label in choices}) != len(choices):
            raise ValueError(f"{name}: rating labels must be distinct")

        def conflicts(key):
            if key not in scales:
                return False
            criterion, = parse_ratings({key: {"name":name, **spec}}, "ratings")
            return any(not same_scale(criterion, other) for other in scales[key])

        if "id" in row:
            key = text(row["id"], "Criterion ID")
            if key not in original or key in result:
                raise ValueError(f"Unknown or repeated rating criterion ID: {key!r}")
            if conflicts(key):
                raise ValueError(f"{name}: criterion ID {key!r} has another scale in that dataset. "
                                 "Remove and add this criterion again to assign a new ID.")
        else:
            key = base = re.sub("[^a-z0-9]+", "_", name.lower()).strip("_") or "criterion"
            suffix = 2
            while key in reserved or conflicts(key):
                key = f"{base}_{suffix}"
                suffix += 1
            reserved.add(key)
        if key not in original or "name" in original[key] or name != key:
            spec["name"] = name
        result[key] = spec
    return result


def metric_definitions(rows, roles):
    result = {}
    for row in optional_rows(rows, "QC measurements"):
        name = text(row.get("name"), "Measurement name")
        if name in result:
            raise ValueError(f"Duplicate QC measurement name: {name}")
        kind = text(row.get("type"), "Measurement type")

        def selected(field):
            key = row.get(field)
            if not isinstance(key, str) or key not in roles:
                raise ValueError(f"{name} metrics reference unknown images. Select the {field} input again.")
            return roles[key]

        spec = {"type": kind}
        if kind in ("overlap", "correlation"):
            spec["images"] = [selected("image"), selected("second")]
        else:
            if row.get("second"):
                raise ValueError(f"{name} requires one image")
            spec["image"] = selected("image")
        if row.get("mask"):
            spec["mask"] = selected("mask")
        result[name] = spec
    return result
