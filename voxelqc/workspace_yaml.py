"""Read a YAML workspace into the sections used by the catalog."""
import re

import yaml

from .reference_data import REFERENCE_FILES


class WorkspaceLoader(yaml.SafeLoader):
    def construct_object(self, node, deep=False):
        # Explicit tags bypass PyYAML's normal scalar syntax checks. Its
        # constructors can then raise Python errors without a source location.
        try:
            return super().construct_object(node, deep=deep)
        except (AttributeError, IndexError, KeyError, OverflowError, TypeError, ValueError) as exc:
            tag = node.tag.removeprefix("tag:yaml.org,2002:")
            if tag not in {"bool", "int", "float", "timestamp"}:
                raise
            raise yaml.constructor.ConstructorError(None, None, f"Invalid YAML {tag}", node.start_mark) from exc

    def compose_mapping_node(self, anchor):
        node = super().compose_mapping_node(anchor)
        local = {}
        sources = None
        for key_node, value in node.value:
            merge = key_node.tag == "tag:yaml.org,2002:merge"
            if (not isinstance(key_node, yaml.ScalarNode) or
                    (not merge and key_node.tag != "tag:yaml.org,2002:str") or
                    not key_node.value.strip()):
                raise yaml.constructor.ConstructorError(None, None, "expected a text key", key_node.start_mark)
            key = "<<" if merge else key_node.value
            if key in local:
                raise yaml.constructor.ConstructorError(None, None, f"duplicate key {key!r}", key_node.start_mark)
            local[key] = (key_node, value)
            if merge:
                if value.end_mark is None:
                    raise yaml.constructor.ConstructorError(None, None, "recursive merge", key_node.start_mark)
                sources = value.value if isinstance(value, yaml.SequenceNode) else [value]

        # PyYAML releases differ on the precedence of shared ancestor keys.
        # Children are already composed, so merge once by text, first source
        # wins, and let explicit fields override every inherited value.
        if sources is not None:
            del local["<<"]
            resolved = {}
            for source in reversed(sources):
                if not isinstance(source, yaml.MappingNode):
                    raise yaml.constructor.ConstructorError(None, None, "expected a mapping for merging", source.start_mark)
                if source is node or source.end_mark is None:
                    raise yaml.constructor.ConstructorError(None, None, "recursive merge", source.start_mark)
                resolved.update((k.value, (k, v)) for k, v in source.value)
            resolved.update(local)
            node.value = list(resolved.values())
        return node


def mapping(value, field, allowed=None):
    if not isinstance(value, dict):
        raise ValueError(f"{field} must be a mapping")
    if allowed is not None and (extra := value.keys() - allowed):
        raise ValueError(f"{field} has unexpected keys: {sorted(extra)}")
    return value


def text(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} requires nonempty text")
    return value


def sequence(value, field):
    if not isinstance(value, list) or not value:
        raise ValueError(f"{field} requires a nonempty list")
    return value


def paths(value, field):
    items = [value] if isinstance(value, str) else sequence(value, field)
    return [text(item, field) for item in items]


def table(value, field):
    fields = mapping(value, field)
    return {
        key: [text(item, key) for item in sequence(v, key)] if key == "columns" else text(v, key)
        for key, v in fields.items()
    }


def named_metadata(value):
    """The original single table uses a scalar file, never a nested mapping."""
    return isinstance(value, dict) and bool(value) and all(isinstance(v, dict) for v in value.values())


def metadata_tables(value):
    result = {}
    for name, definition in value.items():
        field = "metadata." + name
        allowed = {"file", "subject_column", "session_column", "run_column", "tasks", "metric_details"}
        spec = mapping(definition, field, allowed)
        parsed = {k: text(v, field + "." + k) for k, v in spec.items() if k not in {"tasks", "metric_details"}}
        if not text(parsed.get("file"), field + ".file").lower().endswith((".csv", ".tsv")):
            raise ValueError(f"{field}.file requires a CSV or TSV path")
        text(parsed.get("subject_column"), field + ".subject_column")
        columns = [v for k, v in parsed.items() if k.endswith("_column")]
        if len(set(columns)) != len(columns):
            raise ValueError(f"{field} requires distinct identifier columns")
        if "tasks" in spec:
            names = [text(t, field + ".tasks") for t in sequence(spec["tasks"], field + ".tasks")]
            if len(set(names)) != len(names):
                raise ValueError(f"{field}.tasks requires distinct task names")
            parsed["tasks"] = names
        details = {}
        for column, values in mapping(spec.get("metric_details", {}), field + ".metric_details").items():
            label = field + ".metric_details." + column
            details[column] = {k: text(v, label + "." + k)
                               for k, v in mapping(values, label, {"name", "unit", "description"}).items()}
        parsed["metric_details"] = details
        result[name] = parsed
    return result


def named_images(value, field):
    result = {}
    for image_id, spec in mapping(value, field).items():
        label = f"{field}.{image_id}"
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", image_id):
            raise ValueError(f"{label}: image IDs must start with a letter and use only letters, numbers, underscores or hyphens")
        spec = mapping(spec, label, {"name", "path", "reference"})
        name = text(spec.get("name"), label + ".name")
        if "reference" in spec:
            reference = text(spec["reference"], label + ".reference")
            if "path" in spec:
                raise ValueError(f"{label}: choose either path or reference")
            if reference not in REFERENCE_FILES:
                raise ValueError(f"{label}: unknown built-in reference {reference!r}")
            result[image_id] = {"name": name, "reference": reference}
        else:
            result[image_id] = {"name": name, "path": paths(spec.get("path"), label + ".path")}
    if not result:
        raise ValueError(f"{field} requires at least one image")
    return result


def timeline(value, field):
    result = {}
    for role, spec in mapping(value, field).items():
        label = f"{field}.{role}"
        spec = mapping(spec, label, {"file", "frame_column", "frame_base", "traces"})
        traces = []
        for i, trace in enumerate(sequence(spec.get("traces"), label + ".traces")):
            entry = f"{label}.traces[{i}]"
            trace = mapping(trace, entry, {"column", "name", "units", "kind"})
            trace = {key: text(val, f"{entry}.{key}") for key, val in trace.items()}
            text(trace.get("column"), entry + ".column")
            if trace.get("kind", "line") not in {"line", "marker"}:
                raise ValueError(f"{entry}.kind must be line or marker")
            traces.append(trace)
        if len(traces) > 12 or len({t["column"] for t in traces}) != len(traces):
            raise ValueError(f"{label} requires up to 12 distinct trace columns")
        base = spec.get("frame_base", 1)
        if type(base) is not int or base not in {0, 1} or ("frame_base" in spec and "frame_column" not in spec):
            raise ValueError(f"{label}.frame_base requires frame_column and must be 0 or 1")
        result[role] = {"file": paths(spec.get("file"), label + ".file"), "traces": traces}
        if "frame_column" in spec:
            result[role].update(frame_column=text(spec["frame_column"], label + ".frame_column"), frame_base=base)
    if not result:
        raise ValueError(f"{field} requires an image timeline")
    return result


def metric_groups(value, field):
    from .metrics import METRIC_FIELDS

    result = []
    for name, spec in mapping(value, field).items():
        label = f"{field}.{name}"
        name = text(name, label)
        spec = mapping(spec, label, {"type", "image", "images", "mask"})
        metric_type = text(spec.get("type"), label + ".type")
        if metric_type not in METRIC_FIELDS:
            raise ValueError(f"{label}.type must be one of {', '.join(METRIC_FIELDS)}")
        if metric_type in {"overlap", "correlation"}:
            if "image" in spec:
                raise ValueError(f"{label} requires two images")
            selected = [text(image, label + ".images") for image in sequence(spec.get("images"), label + ".images")]
            if len(selected) != 2 or selected[0] == selected[1]:
                raise ValueError(f"{label}.images requires two distinct image IDs")
        else:
            if "images" in spec:
                raise ValueError(f"{label} requires one image")
            selected = [text(spec.get("image"), label + ".image")]
        group = {"name": name, "type": metric_type, "images": selected}
        if "mask" in spec:
            if metric_type not in {"image", "correlation", "temporal"}:
                raise ValueError(f"{label}.mask is only available for image, correlation or temporal measurements")
            group["mask"] = text(spec["mask"], label + ".mask")
        result.append(group)
    if not result:
        raise ValueError(f"{field} requires at least one metric definition")
    return result


def task_sections(name, definition, render_keys, section="tasks"):
    field = f"{section}.{name}"
    options = {}
    sections = {name: options}
    for key, value in mapping(definition, field).items():
        label = f"{field}.{key}"
        if key == "metadata":
            sections[name + ".metadata"] = table(value, label)
        elif key == "timeline":
            options[key] = timeline(value, label)
        elif key == "metrics":
            options[key] = metric_groups(value, label)
        elif key == "images":
            options[key] = named_images(value, label)
        elif key == "default_underlay" and value is None:
            options[key] = None
        elif key == "default_overlays":
            if not isinstance(value, list):
                raise ValueError(f"{label} requires a list of image IDs")
            options[key] = [text(image, label) for image in value]
        elif key == "ratings":
            from .ratings import parse_ratings
            options[key] = parse_ratings(value, label)
        elif key in {"figures", "plots"}:
            entry_key = "path" if key == "figures" else "column"
            prefix = "figure" if key == "figures" else "plot"
            annotations = ("name",) if key == "figures" else ("name", "unit", "description")
            for i, entry in enumerate(sequence(value, label), 1):
                item_label = f"{label}[{i - 1}]"
                entry = mapping(entry, item_label, {entry_key, *annotations})
                slot = f"{prefix}_{i}"
                parse = paths if key == "figures" else text
                options[slot] = parse(entry.get(entry_key), f"{item_label}.{entry_key}")
                for annotation in annotations:
                    if annotation in entry:
                        options[f"{slot}_{annotation}"] = text(entry[annotation], f"{item_label}.{annotation}")
        elif re.fullmatch(r"(figure|plot)_\d+(_name)?", key):
            raise ValueError(f"{label}: use the figures or plots list")
        elif key == "output":
            raise ValueError(f"{label}: use a task with figures for saved images")
        elif key in {"underlay", "overlay", "mask", "underlay_name", "overlay_name"}:
            raise ValueError(f"{label}: define MRI inputs under images and select them with "
                             "default_underlay and default_overlays")
        elif key == "flag_reasons":
            options[key] = [text(item, label) for item in sequence(value, label)]
        elif key in {"sagittal_mm", "coronal_mm", "axial_mm"}:
            positions = sequence(value, label)
            if any(type(n) not in (int, float) for n in positions):
                raise ValueError(f"{label} requires numeric positions in millimetres")
            options[key] = " ".join(map(str, positions))
        elif key in render_keys and type(value) in (int, float, bool):
            options[key] = str(value)
        else:
            options[key] = text(value, label)
    return sections


def yaml_document(path):
    try:
        return yaml.load(path.read_text(encoding="utf-8-sig"), Loader=WorkspaceLoader)
    except RecursionError as exc:
        raise ValueError(f"{path}: YAML nesting is too deep") from exc
    except yaml.YAMLError as exc:
        raise ValueError(f"{path}: {exc}") from exc


def yaml_sections(path, render_keys):
    return workspace_sections(yaml_document(path), render_keys)


def workspace_sections(document, render_keys):
    from .remote_config import remote_settings
    workspace = mapping(document, "workspace", {"dataset", "tasks", "metadata", "group_qc", "remote"})
    if remote_settings(workspace.get("remote")) is not None:
        raise ValueError("Open remote workspaces with the VoxelQC command.")
    dataset = mapping(workspace.get("dataset", {}), "dataset", {"root", "inventory"})
    dataset = {key: text(value, "dataset." + key) for key, value in dataset.items()}
    sections = {}
    if "metadata" in workspace:
        value = workspace["metadata"]
        sections["metadata"] = metadata_tables(value) if named_metadata(value) else table(value, "metadata")
    for name, definition in mapping(workspace.get("tasks"), "tasks").items():
        if name == "metadata" or name.endswith(".metadata"):
            raise ValueError(f"Reserved task name: {name!r}")
        sections.update(task_sections(name, definition, render_keys))
    group_qc = mapping(workspace.get("group_qc", {}), "group_qc")
    for name, definition in group_qc.items():
        field = f"group_qc.{name}"
        if name == "metadata" or name.endswith(".metadata") or name in sections:
            raise ValueError(f"{field} requires a distinct name")
        definition = mapping(definition, field, {"case_task", "metadata", "plots", "group_by"})
        sections.update(task_sections(name, {"scope": "cohort", **definition}, render_keys, "group_qc"))
    return dataset, sections, group_qc.keys()
