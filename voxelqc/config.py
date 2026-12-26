"""Workspace configuration and shared task validation."""
import math
import re
from argparse import Namespace
from pathlib import Path

from . import mosaic

from .workspace_yaml import named_metadata, yaml_sections

IDS = ("subject", "session", "run")
FIGURE_SUFFIXES = (".png", ".jpg", ".jpeg", ".svg")
VOLUME_SUFFIXES = (".nii", ".nii.gz", ".mgh", ".mgz")
RENDER = mosaic.PATTERN_VALUE_KEYS | {"underlay_vmin", "underlay_vmax"}
META = {"file", "columns", "subject_column", "session_column", "run_column"}
TOKEN = re.compile(r"\{(subject|session|run)\}")


def relative(path):
    if not path or Path(path).is_absolute() or ".." in Path(path).parts:
        raise ValueError(f"Expected a dataset-relative path: {path!r}")
    return path


def patterns(value):
    alternatives = value if isinstance(value, list) else [s.strip() for s in value.split("|")]
    result = [relative(path) for path in alternatives]
    for pattern in result:
        if re.search(r"[{}*?]", TOKEN.sub("", pattern)):
            raise ValueError(f"Unknown placeholder or wildcard: {pattern}")
    return result


def sections(path):
    result = {}
    current = None
    for number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            name = line[1:-1].strip()
            if not name or name in result:
                raise ValueError(f"Line {number}: empty or duplicate section {name!r}")
            current = result[name] = {}
            continue
        if current is None or "=" not in line:
            raise ValueError(f"Line {number}: expected a section or key = value")
        key, value = (v.strip() for v in line.split("=", 1))
        if not value or key in current:
            raise ValueError(f"Line {number}: empty value or duplicate {key}")
        current[key] = value
    return result


def render_settings(values, section):
    result = {}
    for k, v in values.items():
        if k not in RENDER:
            raise ValueError(f"Unknown render option {k}")
        value = str(v)
        if k in ("underlay_vmin", "underlay_vmax"):
            result[k] = float(value)
        else:
            result[k] = mosaic.parse_pattern_value(k, value, section)
        nums = result[k] if isinstance(result[k], list) else [result[k]]
        try:
            if any(isinstance(x, (int, float)) and not math.isfinite(x) for x in nums):
                raise ValueError(f"Non-finite {k}")
        except OverflowError as exc:
            raise ValueError(f"{k} is outside the supported numeric range") from exc
    args = Namespace(**{**dict.fromkeys(RENDER), **mosaic.DEFAULTS, **result})
    mosaic.validate_args(args)
    if ("vmin" in result) != ("vmax" in result):
        raise ValueError("Overlay minimum and maximum must be specified together")
    for low, high in (("vmin", "vmax"), ("underlay_vmin", "underlay_vmax")):
        if low in result and high in result and result[low] >= result[high]:
            raise ValueError(f"{low} must be less than {high}")
    # Keep interactive render jobs within a fixed pixel budget.
    count = sum(len(result.get(axis, [])) for axis in ("sagittal_mm", "coronal_mm", "axial_mm")) or args.n_slices
    if count > 120 or args.dpi > 600 or count * (3.2 * args.dpi) ** 2 > 80_000_000:
        raise ValueError("Mosaic exceeds the 120-slice, 600-DPI or 80-megapixel limit")
    return result


def load_config(path):
    _, tasks, metadata = read_workspace(path)
    return tasks, metadata


def read_workspace(path):
    dataset, tasks, metadata = read_workspace_options(path)
    return dataset.get("root"), tasks, metadata


def read_workspace_options(path):
    if path.suffix.lower() in {".yaml", ".yml"}:
        dataset, raw, group_names = yaml_sections(path, RENDER)
    else:
        dataset, raw, group_names = {}, sections(path), ()
    if "inventory" in dataset:
        relative(dataset["inventory"])
    tasks, metadata = {}, {}
    for name, values in raw.items():
        if name == "metadata" and named_metadata(values):
            metadata[name] = values
            continue
        if name == "metadata" or name.endswith(".metadata"):
            if set(values) - META or "file" not in values or "subject_column" not in values:
                raise ValueError(f"[{name}] requires file and subject_column")
            relative(values["file"])
            metadata[name] = values
            continue
        scope = values.get("scope", "case")
        if scope not in {"case", "cohort"}:
            raise ValueError(f"[{name}] invalid scope")
        figures = sorted((k for k in values if re.fullmatch(r"figure_[1-9]\d*", k)), key=lambda x: int(x[7:]))
        plots = sorted((k for k in values if re.fullmatch(r"plot_[1-9]\d*", k)), key=lambda x: int(x[5:]))
        images = values.get("images")
        if images is not None and not isinstance(images, dict):
            raise ValueError(f"[{name}] images requires a YAML mapping")
        kind = "mri" if images or "underlay" in values else "figure" if figures else "group"
        slots = figures if kind == "figure" else [k for k in ("underlay", "overlay", "mask", "output") if k in values]
        supporting_figures = figures if images else []
        if images and slots:
            raise ValueError(f"[{name}] images cannot be mixed with legacy image keys")
        if name in group_names and "case_task" not in values:
            raise ValueError(f"group_qc.{name}.case_task requires a scan task name")
        if kind == "group" and (scope != "cohort" or "case_task" not in values or (not plots and name not in group_names)):
            raise ValueError(f"[{name}] needs an underlay, figure or cohort plots with case_task")
        allowed = {"scope", *slots}
        if scope == "case":
            allowed.update({"flag_reasons", "flag_list", "ratings"})
        if kind == "mri":
            if scope != "case":
                raise ValueError("MRI review requires case scope")
            allowed.update(RENDER | {"default_mode", "default_display", "timeline"})
            allowed.update({"images", "default_underlay", "default_overlays"} if images else {"underlay_name", "overlay_name"})
            if images:
                allowed.add("metrics")
            allowed.update(supporting_figures)
            allowed.update(k + "_name" for k in supporting_figures)
        elif kind == "figure":
            allowed.update(k + "_name" for k in figures)
        else:
            allowed.update({"case_task", "group_by", *plots})
            allowed.update(f"{plot}_{key}" for plot in plots for key in ("name", "unit", "description"))
        unknown = set(values) - allowed
        if unknown:
            raise ValueError(f"[{name}] unexpected keys: {sorted(unknown)}")
        paths = ({key: patterns(spec["path"]) if "path" in spec else [] for key, spec in images.items()} if images
                 else {k: patterns(values[k]) for k in slots})
        for k, alternatives in paths.items():
            suffixes = FIGURE_SUFFIXES if kind == "figure" else (".png",) if not images and k == "output" else VOLUME_SUFFIXES
            if any(not p.lower().endswith(suffixes) for p in alternatives):
                raise ValueError(f"[{name}] invalid file type for {k}")
        if kind == "mri" and "output" not in slots and not any(TOKEN.search(p) for ps in paths.values() for p in ps):
            scope = "direct"
        figure_paths = {key: patterns(values[key]) for key in supporting_figures}
        for key, alternatives in figure_paths.items():
            if any(not p.lower().endswith(FIGURE_SUFFIXES) for p in alternatives):
                raise ValueError(f"[{name}] invalid file type for {key}")
            if scope == "direct" and any(TOKEN.search(p) for p in alternatives):
                raise ValueError(f"[{name}] direct task supporting figures require fixed paths")
        if review_only := values.keys() & {"flag_list", "ratings"}:
            if scope != "case":
                raise ValueError(f"[{name}] {', '.join(sorted(review_only))} requires case scope")
            if "ratings" in values and not isinstance(values["ratings"], list):
                raise ValueError(f"[{name}] ratings requires a YAML mapping")
            if (flag_list := values.get("flag_list")) and not relative(flag_list).lower().endswith((".csv", ".tsv")):
                raise ValueError(f"[{name}] flag_list requires a CSV or TSV file")
        timelines = values.get("timeline", {})
        if not isinstance(timelines, dict):
            raise ValueError(f"[{name}] timeline requires a YAML mapping")
        timeline_paths = {}
        for role, spec in timelines.items():
            if role not in paths or (not images and role not in {"underlay", "overlay"}):
                raise ValueError(f"[{name}] timeline requires a configured {role} image")
            sources = patterns(spec["file"])
            if any(not p.lower().endswith((".csv", ".tsv")) for p in sources):
                raise ValueError(f"[{name}] {role} timeline requires CSV or TSV files")
            if scope == "direct" and any(TOKEN.search(p) for p in sources):
                raise ValueError(f"[{name}] direct task timelines require fixed paths")
            timeline_paths[role] = sources
        if scope == "cohort" and any(TOKEN.search(p) for ps in paths.values() for p in ps):
            raise ValueError("Dataset figures require fixed paths")
        displays = {"combined", "underlay", "overlay", "side_by_side"}
        if images:
            displays.add("grid")
        if values.get("default_mode", "mosaic") not in {"mosaic", "interactive"} or values.get("default_display", "combined") not in displays:
            raise ValueError(f"[{name}] invalid default view")
        options = {k: v for k, v in values.items() if k not in slots and k not in supporting_figures and
                   k not in RENDER and k not in {"images", "timeline", "metrics"}}
        tasks[name] = task = dict(name=name, kind=kind, scope=scope, paths=paths, plots=plots, options=options,
                                  timeline_paths=timeline_paths,
                                  timelines={role: {k: v for k, v in spec.items() if k != "file"} for role, spec in timelines.items()},
                                  settings=render_settings({k: v for k, v in values.items() if k in RENDER}, name))
        if supporting_figures:
            task["figure_paths"] = figure_paths
            task["supporting_figures"] = [dict(id=key, name=values.get(key + "_name", f"Figure {index}"))
                                          for index, key in enumerate(supporting_figures, 1)]
        if images:
            underlay = values.get("default_underlay", next(iter(images)))
            overlays = values.get("default_overlays", [])
            if underlay is not None and underlay not in images:
                raise ValueError(f"[{name}] default_underlay must be null or name a configured image: {underlay!r}")
            if underlay in overlays or set(overlays) - images.keys() or len(set(overlays)) != len(overlays):
                raise ValueError(f"[{name}] default_overlays must name distinct configured images other than the default underlay")
            task["images"] = [dict(id=image_id, name=spec["name"]) for image_id, spec in images.items()]
            if references := {key: spec["reference"] for key, spec in images.items() if "reference" in spec}:
                task["references"] = references
            options.update(default_underlay=underlay, default_overlays=overlays)
            if metrics := values.get("metrics"):
                from .metrics import required_images
                for spec in metrics:
                    if missing := set(required_images(spec)) - images.keys():
                        raise ValueError(f"[{name}] {spec['name']} metrics reference unknown images: {sorted(missing)}")
                task["metrics"] = metrics
    if not tasks:
        raise ValueError("No tasks defined")
    shared = metadata.get("metadata")
    if named_metadata(shared):
        for title, spec in shared.items():
            relative(spec["file"])
            if title in group_names or title + ".metadata" in metadata:
                raise ValueError(f"metadata.{title} conflicts with an existing Group QC table")
            for target in spec.get("tasks", ()):
                if target not in tasks or tasks[target]["scope"] != "case":
                    raise ValueError(f"metadata.{title}.tasks must name case-review tasks: {target!r}")
        shared = None
    for name in metadata:
        if name != "metadata" and name[:-9] not in tasks:
            raise ValueError(f"Unknown task for [{name}]")
    for task in tasks.values():
        if task["kind"] != "group":
            continue
        target_name = task["options"]["case_task"]
        target = tasks.get(target_name)
        name = task["name"]
        source = name + ".metadata"
        if name not in group_names:
            if not target or target["scope"] != "case" or source not in metadata:
                raise ValueError("Group QC requires a case-scoped target and a task metadata section")
            continue
        if not target or target["scope"] != "case":
            raise ValueError(f"group_qc.{name}.case_task must name a case task: {target_name!r}")
        if source not in metadata:
            inherited = metadata.get(target_name + ".metadata", shared)
            if inherited is None:
                raise ValueError(f"group_qc.{name} needs metadata on {target_name!r}, in the workspace, or on this entry")
            metadata[source] = inherited
    return dataset, tasks, metadata
