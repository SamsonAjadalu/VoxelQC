"""Discover local asset paths and create an ordinary YAML review workspace."""

import errno
import fcntl
import os
import re
import secrets
import sqlite3
import tempfile
from collections import defaultdict
from contextlib import closing
from copy import deepcopy
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from threading import Event, Lock, Thread
from urllib.parse import parse_qs, urlencode, urlsplit

import yaml
from flask import Flask, abort, jsonify, render_template, request
from werkzeug.exceptions import HTTPException

from .builder_options import (metadata_draft, metric_definitions, rating_definitions, recorded_criteria,
                              suggest_identifiers, table_draft, table_headers, target_scales, task_options_draft,
                              update_legacy_table, update_metadata)
from .catalog import Catalog, digest, resolve_path, source_stamp
from .config import FIGURE_SUFFIXES, IDS, TOKEN, VOLUME_SUFFIXES
from .group_workspace import GroupExplorer, required_review_role, workspace_key
from .pipeline_flags import workspace_flags
from .server import create_catalog_app
from .state import check_task_names, workspace_task_names
from .workspace_yaml import mapping, paths, sequence, text, yaml_document


MAX_DISCOVERY_ENTRIES = 200_000
MAX_SUGGESTIONS = 2_000
PREVIEW_PAGE_SIZE = 50
ENTITY_NAMES = {"sub": "subject", "subject": "subject", "participant": "subject", "ses": "session",
                "session": "session", "visit": "session", "run": "run"}
DIRECTORY_ENTITY = re.compile(r"^(sub|subject|participant|ses|session|visit|run)([-_])([A-Za-z0-9+]+)$")
FILE_ENTITY = re.compile(r"(^|_)(sub|ses|run)-([A-Za-z0-9+]+)(?=[_.]|$)")
BARE_ID = re.compile(r"(?=.*[0-9])[A-Za-z0-9][A-Za-z0-9+.-]*$")


def user_path(path):
    try:
        return Path(path).expanduser()
    except RuntimeError as exc:
        raise ValueError(f"Cannot expand {path}: {exc}") from exc


def directory(path):
    root = resolve_path(user_path(text(path, "Folder")))
    if not root.is_dir():
        raise ValueError(f"Folder does not exist: {root}")
    return root


def asset_kind(path):
    lower = str(path).lower()
    if lower.endswith(VOLUME_SUFFIXES):
        return "image"
    if lower.endswith(FIGURE_SUFFIXES):
        return "figure"
    return None


def case_directories(parts, field):
    """Find bare folders between already identified earlier and later entities."""
    earlier, later = IDS[:IDS.index(field)], IDS[IDS.index(field) + 1:]
    lower = max((i for i, p in enumerate(parts[:-1])
                 if any("{" + name + "}" in p for name in earlier)), default=-1)
    upper = min((i for i, p in enumerate(parts[:-1])
                 if any("{" + name + "}" in p for name in later)), default=len(parts) - 1)
    return [i for i in range(lower + 1, upper) if not TOKEN.search(parts[i])]


def directory_pattern(parts, index, field):
    return "/".join([*parts[:index], "{" + field + "}", *parts[index + 1:]])


def known_directory_patterns(parts, original, field, known):
    return [directory_pattern(parts, i, field) for i in case_directories(parts, field)
            if "/".join(original[:i + 1]) in known]


def explicit_pattern(path):
    """Use explicit directory and BIDS filename entities, checking repeated IDs."""
    identities = {}

    def token(entity, value):
        name = ENTITY_NAMES[entity]
        if name in identities and identities[name] != value:
            raise ValueError(f"Conflicting {name} identifiers")
        identities[name] = value
        return "{" + name + "}"

    parts = path.split("/")
    for index, part in enumerate(parts[:-1]):
        if match := DIRECTORY_ENTITY.fullmatch(part):
            entity, delimiter, value = match.groups()
            parts[index] = entity + delimiter + token(entity, value)
    parts[-1] = FILE_ENTITY.sub(lambda match: match[1] + match[2] + "-" + token(match[2], match[3]), parts[-1])
    # A bare folder can repeat an explicit filename identifier. Retain a
    # placeholder there too, so files in that same case folder can be grouped.
    matches = {}
    for field in IDS:
        if field not in identities or any("{" + field + "}" in part for part in parts[:-1]):
            continue
        matches[field] = [i for i in case_directories(parts, field) if parts[i] == identities[field]]
    ambiguous = set()
    original = path.split("/")
    for field, candidates in matches.items():
        if len(candidates) == 1 and not any(candidates[0] in peers for name, peers in matches.items() if name != field):
            parts[candidates[0]] = "{" + field + "}"
        else:
            ambiguous.update("/".join(original[:i + 1]) for i in candidates)
    return parts, identities, ambiguous


def established_folders(groups, variants):
    """Identify the exact directories supported by an unambiguous repeated pattern."""
    known = set()
    for candidates in groups:
        supported = [directory for variant, directory in candidates if len(variants[variant]) >= 2]
        if len(supported) == 1:
            known.add(supported[0])
    return known


def folder_role_key(parts, index, label):
    """Group numbered siblings such as V01 and V02, keeping unrelated names literal."""
    numbered = re.fullmatch(r"([A-Za-z]*)[0-9]+", label)
    return (*parts[:index], numbered[1] if numbered else label, bool(numbered))


def related_folder_pattern(pattern, roles):
    """Reuse a bare folder's role only under the same parent pattern."""
    if not roles or "{subject}" not in pattern:
        return pattern
    parts = pattern.split("/")
    for field in ("session", "run"):
        token = "{" + field + "}"
        if token in pattern:
            continue
        # A run folder may itself be inside a visit folder identified above.
        matches = []
        for i in case_directories(parts, field):
            possible = roles.get(folder_role_key(parts, i, parts[i]))
            if possible and len(possible) > 1:
                return None
            if possible and token in possible:
                matches.append(i)
        if len(matches) > 1:
            return None
        if matches:
            parts[matches[0]] = token
    return "/".join(parts)


def suggested_paths(files):
    """Suggest only explicit IDs or a repeated, unambiguous numeric/ID folder."""
    inferred = "Identifiers inferred from the dataset's case folders. Verify the subject, session and run in Preview."
    explicit, prepared, variants = [], [], defaultdict(set)
    warnings = []
    known = {field:set() for field in IDS}
    uncertain = set()
    for path in files:
        if any(char in path for char in "{}*?"):
            if len(warnings) < 10:
                warnings.append(f"Path needs manual handling because it contains a reserved character: {path}")
            continue
        try:
            parts, ids, ambiguous = explicit_pattern(path)
        except ValueError as exc:
            explicit.append((path, path.split("/"), {}, str(exc)))
            continue
        original = path.split("/")
        uncertain.update(ambiguous)
        for index, part in enumerate(parts[:-1]):
            directory = "/".join(original[:index + 1])
            for field in IDS:
                if "{" + field + "}" in part:
                    known[field].add(directory)
        explicit.append((path, parts, ids, None))

    conflicts = {directory for field, folders in known.items() for directory in folders
                 if any(directory in peers for other, peers in known.items() if other != field)}
    for folders in known.values():
        folders.difference_update(conflicts)
    uncertain.difference_update(set().union(*known.values()))
    uncertain.update(conflicts)
    explicit_subjects, explicit_runs = known["subject"].copy(), known["run"].copy()
    non_subject_folders = known["session"] | known["run"] | uncertain
    for path, parts, ids, problem in explicit:
        original = path.split("/")
        candidates = []
        if "subject" not in ids and not problem:
            # A bare directory after an explicit session/run is not a subject.
            for index in case_directories(parts, "subject"):
                part = parts[index]
                directory = "/".join(original[:index + 1])
                if BARE_ID.fullmatch(part) and directory not in non_subject_folders:
                    variant = directory_pattern(parts, index, "subject")
                    variants[variant].add(part)
                    candidates.append((variant, directory))
        prepared.append((path, parts, ids, candidates, problem))

    known["subject"].update(established_folders((row[3] for row in prepared), variants))
    non_run_folders = known["subject"] | known["session"] | uncertain
    resolved, run_variants = [], defaultdict(set)
    for path, parts, ids, candidates, problem in prepared:
        pattern, note = "/".join(parts), None
        if problem:
            note = problem + ". Choose the intended identifiers manually."
        elif "subject" not in ids:
            original = path.split("/")
            supported = (known_directory_patterns(parts, original, "subject", explicit_subjects)
                         or known_directory_patterns(parts, original, "subject", known["subject"])
                         or [variant for variant, _ in candidates if len(variants[variant]) >= 2])
            if len(supported) == 1:
                pattern = supported[0]
                note = "Subject inferred from the dataset's case folders. Verify the IDs in Preview."
            else:
                pattern = path
                if ids or candidates or supported:
                    note = "The subject folder is ambiguous. Edit the path to specify the IDs."
        runs = []
        if "{subject}" in pattern and "{session}" not in pattern and not problem:
            sessions = known_directory_patterns(pattern.split("/"), path.split("/"), "session", known["session"])
            if len(sessions) == 1:
                pattern = sessions[0]
                note = inferred
            elif sessions:
                note = "The session folder is ambiguous. Edit the path to specify the intended session."
        if "{subject}" in pattern and "{run}" not in pattern and not problem:
            parts = pattern.split("/")
            session = next((i for i, part in enumerate(parts[:-1]) if "{session}" in part), len(parts))
            for index in case_directories(parts, "run"):
                directory = "/".join(path.split("/")[:index + 1])
                if directory in known["run"] or (index > session and directory not in non_run_folders
                                                 and re.fullmatch(r"[0-9]+", parts[index])):
                    variant = directory_pattern(parts, index, "run")
                    run_variants[variant].add(parts[index])
                    runs.append((variant, directory))
        resolved.append((path, pattern, note, runs))

    known["run"].update(established_folders((row[3] for row in resolved), run_variants))
    patterns = []
    folder_roles = defaultdict(set)
    for path, pattern, note, runs in resolved:
        supported_runs = ([variant for variant, directory in runs if directory in explicit_runs]
                          or [variant for variant, directory in runs if directory in known["run"]]
                          or [variant for variant, _ in runs if len(run_variants[variant]) >= 2])
        if len(supported_runs) == 1:
            pattern = supported_runs[0]
            note = inferred
        elif runs:
            note = "The run folder is ambiguous. Edit the path to specify the intended run."
        # A file without a matching scan may still be specific to a visit
        # or run. Remember the role of sub-{subject}/01 from an explicit
        # filename even if no report exists for that particular scan.
        if "{subject}" in pattern:
            original = path.split("/")
            parts = pattern.split("/")
            for i, part in enumerate(parts[:-1]):
                if part in {"{session}", "{run}"}:
                    folder_roles[folder_role_key(parts, i, original[i])].add(part)
        patterns.append((path, pattern, note))

    grouped = {}
    for path, pattern, note in patterns:
        original = path.split("/")
        ambiguous = any("/".join(original[:i + 1]) in uncertain and not TOKEN.search(part)
                        for i, part in enumerate(pattern.split("/")[:-1]))
        refined = None if ambiguous else related_folder_pattern(pattern, folder_roles)
        if refined is None:
            note = "A folder matches multiple possible identifiers. Edit the path to specify the intended case IDs."
        elif refined != pattern:
            pattern, note = refined, inferred
        if pattern not in grouped:
            grouped[pattern] = {"path":pattern, "kind":asset_kind(path), "count":0, "example":path, "note":note}
        elif note and not grouped[pattern]["note"]:
            grouped[pattern]["note"] = note
        grouped[pattern]["count"] += 1
    suggestions = sorted(grouped.values(), key=lambda row: (-row["count"], row["path"].casefold(), row["path"]))
    if len(suggestions) > MAX_SUGGESTIONS:
        warnings.append(f"Showing {MAX_SUGGESTIONS} of {len(suggestions)} path suggestions. Narrow the folder or enter a path manually.")
    return suggestions[:MAX_SUGGESTIONS], warnings


def discover_files(root, stop, progress):
    files, examined, folders, errors, skipped_links = [], 0, 0, 0, 0
    tables = []
    pending = [root]
    limited = False
    while pending:
        if stop.is_set():
            raise InterruptedError
        folder = pending.pop()
        folders += 1
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if stop.is_set():
                        raise InterruptedError
                    examined += 1
                    if examined > MAX_DISCOVERY_ENTRIES:
                        limited = True
                        break
                    if not entry.name.startswith("."):
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                pending.append(Path(entry.path))
                            elif entry.is_dir():
                                skipped_links += 1
                            else:
                                kind = asset_kind(entry.name)
                                if (kind or entry.name.lower().endswith((".csv", ".tsv"))) and entry.is_file() and os.access(entry.path, os.R_OK):
                                    target = files if kind else tables
                                    target.append(Path(entry.path).relative_to(root).as_posix())
                        except OSError:
                            errors += 1
                    if examined % 256 == 0:
                        progress(examined, folders, len(files))
        except InterruptedError:
            raise
        except OSError:
            errors += 1
        if limited:
            break
    progress(examined, folders, len(files))
    if stop.is_set():
        raise InterruptedError
    suggestions, warnings = suggested_paths(files)
    if stop.is_set():
        raise InterruptedError
    if limited:
        warnings.append(f"Discovery reached {MAX_DISCOVERY_ENTRIES:,} entries; narrow the folder or enter the remaining paths manually.")
    if errors:
        warnings.append(f"{errors} folders or entries could not be read.")
    if skipped_links:
        warnings.append(f"{skipped_links} linked directories were skipped. Browse directly to one to discover its contents.")
    if len(tables) > MAX_SUGGESTIONS:
        warnings.append(f"Showing {MAX_SUGGESTIONS} of {len(tables)} CSV or TSV files. Enter another table path manually.")
    return suggestions, warnings, sorted(tables, key=str.casefold)[:MAX_SUGGESTIONS]


def role_id(name, reserved):
    base = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    if not base or not base[0].isalpha():
        base = "image_" + base if base else "image"
    if re.fullmatch(r"figure_[1-9]\d*", base):
        base = "image_" + base
    key, suffix = base, 2
    while key in reserved:
        key = f"{base}_{suffix}"
        suffix += 1
    return key


def path_text(value):
    return "\n".join(paths(value, "Path")).replace("\r\n", "\n").replace("\r", "\n")


def workspace_draft(catalog, document):
    """Expose only the fields the builder edits, keeping stable keys for existing definitions."""
    tasks = []
    for index, (name, definition) in enumerate(document["tasks"].items()):
        task = catalog.tasks[name]
        if task["kind"] == "group":
            continue
        key = f"existing-{index}"
        files = []
        roles = {}
        for role, spec in definition.get("images", {}).items():
            row_key = f"{key}-{len(files)}"
            roles[role] = row_key
            files.append(dict(key=row_key, kind="image", name=spec["name"],
                              path=path_text(spec["path"]) if "path" in spec else spec["reference"],
                              **({"reference":True} if "reference" in spec else {})))
        for number, spec in enumerate(definition.get("figures", []), 1):
            files.append(dict(key=f"{key}-{len(files)}", kind="figure",
                              name=spec.get("name", f"Figure {number}"), path=path_text(spec["path"])))
        options = task["options"]
        tasks.append(dict(key=key, name=name, files=files, underlay=roles.get(options.get("default_underlay")),
                          overlays=[roles[role] for role in options.get("default_overlays", [])],
                          **task_options_draft(task, roles),
                          mode=options.get("default_mode", "mosaic"), display=options.get("default_display", "combined")))
        if "metadata" in definition:
            tasks[-1]["legacy_metadata"] = table_draft(catalog.root, definition["metadata"])
    return {"root":str(catalog.root), "tasks":tasks, **metadata_draft(catalog.root, document, tasks)}


def draft_name(value, old, field):
    value = text(value, field)
    return value if value == old else value.strip()


def task_document(definition, name, original, previous, scales):
    task = deepcopy(original)
    old_rows = {}
    if previous:
        specs = [*original.get("images", {}).items(), *((None, spec) for spec in original.get("figures", []))]
        old_rows = {row["key"]:(row, role, spec) for row, (role, spec) in zip(previous["files"], specs)}
    images, figures, roles = {}, [], {}
    # A new image never takes over a removed image's ID and its metric/timeline links.
    reserved = set(original.get("images", {}))
    seen = set()
    for row in sequence(definition.get("files"), f"{name} files"):
        row = mapping(row, f"{name} image or figure")
        key = text(row.get("key"), "File selection")
        if key in seen:
            raise ValueError(f"{name}: duplicate file selection")
        seen.add(key)
        old_row, role, old_spec = old_rows.get(key, ({}, None, {}))
        kind = row.get("kind")
        if kind not in ("image", "figure") or (old_row and kind != old_row["kind"]):
            raise ValueError(f"{name}: invalid file type")
        label = draft_name(row.get("name"), old_row.get("name"), "Image or figure name")
        spec = deepcopy(old_spec)
        if kind == "image" or label != old_row.get("name"):
            spec["name"] = label
        path = text(row.get("path"), label + " path")
        if "reference" in old_spec:
            if path != old_spec["reference"]:
                raise ValueError(f"{label}: remove the built-in reference to choose a different file")
        elif path != old_row.get("path"):
            alternatives = path.split("\n")
            if any(asset_kind(item) != kind for item in alternatives):
                raise ValueError(f"{label}: choose a supported {kind} path on each line")
            spec["path"] = alternatives[0] if len(alternatives) == 1 else alternatives
        if kind == "image":
            role = role or role_id(label, reserved)
            reserved.add(role)
            images[role] = spec
            roles[key] = role
        else:
            figures.append(spec)
    if images:
        base = definition.get("underlay")
        overlays = definition.get("overlays", [])
        if ((base is not None and (not isinstance(base, str) or base not in roles)) or
                not isinstance(overlays, list) or not all(isinstance(key, str) and key in roles for key in overlays)):
            raise ValueError(f"{name}: invalid starting image selection")
        if base in overlays or len(overlays) != len(set(overlays)):
            raise ValueError(f"{name}: the starting underlay and overlays must be distinct")
        task["images"] = images
        if original.get("scope") == "cohort":
            task.pop("scope", None)
        for field, value, old in (
            ("default_underlay", roles.get(base), original.get("default_underlay", next(iter(original.get("images", {})), None))),
            ("default_overlays", [roles[key] for key in overlays], original.get("default_overlays", [])),
            ("default_mode", definition.get("mode", "mosaic"), original.get("default_mode", "mosaic")),
            ("default_display", definition.get("display", "grid"), original.get("default_display", "combined")),
        ):
            if not original.get("images") or field in original or value != old:
                task[field] = value
        # Removing or reordering the implicit first image can change the default.
        if "default_underlay" not in task and roles.get(base) != next(iter(images)):
            task["default_underlay"] = roles.get(base)
    else:
        for field in ("images", "default_underlay", "default_overlays", "default_mode", "default_display"):
            task.pop(field, None)
        if not previous or "images" in original or figures != original.get("figures"):
            if all(not TOKEN.search(path) for figure in figures for path in paths(figure["path"], "Figure path")):
                task["scope"] = "cohort"
            elif task.get("scope") == "cohort":
                task.pop("scope")
    if figures:
        task["figures"] = figures
    else:
        task.pop("figures", None)
    if "ratings" in definition:
        ratings = rating_definitions(definition["ratings"], original.get("ratings", {}),
                                     previous.get("recorded_criteria", []) if previous else [],
                                     scales)
        if ratings:
            task["ratings"] = ratings
        else:
            task.pop("ratings", None)
    if "metrics" in definition:
        metrics = metric_definitions(definition["metrics"], roles)
        if metrics:
            task["metrics"] = metrics
        else:
            task.pop("metrics", None)
    return task


def workspace_document(data, edit=None, *, state=None):
    data = mapping(data, "Workspace")
    root = directory(data.get("root"))
    root_changed = edit is not None and root != edit.catalog.root
    scales = {}
    if state and (state / "reviews.sqlite").is_file() and any(
            isinstance(task, dict) and task.get("ratings") for task in sequence(data.get("tasks"), "Tasks")):
        with closing(sqlite3.connect((state / "reviews.sqlite").resolve().as_uri() + "?mode=ro", uri=True)) as con:
            # Only an intentional edit within the active dataset can replace its scale.
            # This same YAML can already own a different scale at a previous root.
            owner = str(edit.catalog.config) if edit and not root_changed else None
            scales = target_scales(con, digest(str(root)), owner)
    document = deepcopy(edit.document) if edit else {}
    original_tasks = document.get("tasks", {})
    prior = {task["key"]:task for task in edit.draft["tasks"]} if edit else {}
    tasks, renamed, task_names, bindings = {}, {}, {}, {}
    for definition in sequence(data.get("tasks"), "Tasks"):
        definition = mapping(definition, "Task")
        key = definition.get("key")
        previous = prior.get(key) if isinstance(key, str) else None
        name = draft_name(definition.get("name"), previous["name"] if previous else None, "Task name")
        if key is not None:
            key = text(key, "Task selection")
            if key in task_names:
                raise ValueError("Duplicate task selection")
            task_names[key] = name
        if name in tasks:
            raise ValueError(f"Duplicate task name: {name}")
        if edit:
            identity = edit.names[previous["name"]][0] if previous else secrets.token_urlsafe(18)
            if name in edit.names and edit.names[name][0] != identity and edit.names[name][1]:
                raise ValueError(f"Task name {name!r} already belongs to another task in this workspace. Choose a different name.")
            bindings[name] = identity
        original = original_tasks[previous["name"]] if previous else {}
        tasks[name] = task_document(definition, name, original, previous, scales.get(name, {}))
        update_legacy_table(tasks[name], definition, root, root_changed=root_changed)
        if previous:
            renamed[previous["name"]] = name
    if edit:
        # Preserve existing cohort definitions and keep their case links valid.
        groups = {name:deepcopy(task) for name, task in original_tasks.items()
                  if edit.catalog.tasks[name]["kind"] == "group"}
        if overlap := tasks.keys() & groups.keys():
            raise ValueError(f"Task name already used by Group QC: {', '.join(sorted(overlap))}")
        if "group_qc" in document:
            document["group_qc"] = {name:deepcopy(group) for name, group in document["group_qc"].items()}
        for group in [*groups.values(), *document.get("group_qc", {}).values()]:
            target = group.get("case_task")
            if target not in renamed:
                raise ValueError(f"Group QC uses task {target!r}. Keep that task or update its Group QC definition in the YAML.")
            group["case_task"] = renamed[target]
        ordered = {}
        for name in original_tasks:
            if name in groups:
                ordered[name] = groups[name]
            elif name in renamed:
                ordered[renamed[name]] = tasks[renamed[name]]
        ordered.update((name, task) for name, task in tasks.items() if name not in ordered)
        tasks = ordered
    document["tasks"] = tasks
    if edit and "legacy_metadata" in edit.draft:
        if data.get("metadata"):
            raise ValueError("Convert the legacy shared metadata to named tables in YAML before adding more tables.")
        update_legacy_table(document, data, root, root_changed=root_changed)
    else:
        update_metadata(document, data.get("metadata", edit.draft.get("metadata", []) if edit else []), task_names)
    if not edit or (root_changed and
                    resolve_path(edit.catalog.config.parent / document.get("dataset", {}).get("root", ".")) != root):
        document.setdefault("dataset", {})["root"] = str(root)
    return document, bindings


def yaml_text(document):
    return yaml.safe_dump(document, sort_keys=False, allow_unicode=True)


def preview_catalog(document, root=None):
    with tempfile.TemporaryDirectory(prefix="voxelqc-preview-") as folder:
        config = Path(folder) / "workspace.yaml"
        config.write_text(yaml_text(document), encoding="utf-8")
        catalog = Catalog(config, root=root)
        workspace_flags(catalog)
        for name, task in catalog.tasks.items():
            if task["kind"] == "group":
                explorer = GroupExplorer(catalog, name)
                missing = set(explorer.defaults.get("metrics", [])) - set(explorer.table.fields)
                if missing:
                    catalog.warnings.append(f"{name}: configured Group QC plot columns missing: {', '.join(sorted(missing))}.")
        return catalog


def task_roles(task):
    if task["kind"] == "mri":
        roles = {entry["id"]:entry["name"] for entry in task["images"]}
        roles.update((figure_role(task, entry["id"]), entry["name"]) for entry in task.get("supporting_figures", []))
        return roles
    return {role:task["options"].get(role + "_name", role) for role in task["paths"]}


def figure_role(task, role):
    return "figure:" + role if role in task["paths"] else role


def case_assets(task, case):
    return {**case["assets"], **{figure_role(task, role):asset for role, asset in case.get("figures", {}).items()}}


def case_files(catalog, case):
    task, _ = catalog.cases[case["id"]]
    files = {}
    for role, asset in case_assets(task, case).items():
        path = catalog.assets[asset]
        files[role] = path.relative_to(catalog.root).as_posix() if path.is_relative_to(catalog.root) else str(path)
    return files


def preview_signature(catalog):
    cases = [(name, [(case["key"], case_files(catalog, case), case.get("timelines")) for case in task["cases"]])
             for name, task in catalog.tasks.items()]
    # Unlinked reports are absent from assets. Flag files are already covered by
    # source stamps and their rows are only loaded after open_saved checks this signature.
    reports = {name: summary["reports"] for name, summary in catalog.input_matches.items() if "reports" in summary}
    sources = {str(path):stamp for path, stamp in catalog.source_stamps.items() if path != catalog.config}
    return digest((cases, {asset:source_stamp(path) for asset, path in catalog.assets.items()}, reports, sources))


def preview_scope_warnings(catalog):
    @lru_cache(maxsize=None)
    def linked(directory):
        return directory != catalog.root and (directory.is_symlink() or linked(directory.parent))

    hidden = linked_files = 0
    for path in set(catalog.assets.values()):
        if not path.is_relative_to(catalog.root):
            continue
        hidden += int(any(part.startswith(".") for part in path.relative_to(catalog.root).parts))
        linked_files += int(linked(path.parent))
    warnings = []
    if hidden:
        warnings.append(f"Preview matches {hidden} hidden files or files in hidden folders skipped during discovery. Check the matched cases before saving.")
    if linked_files:
        warnings.append(f"Preview matches {linked_files} files in linked directories skipped during discovery. Check the matched cases before saving.")
    return warnings


def preview_summary(catalog):
    summaries = []
    for name, task in catalog.tasks.items():
        if task["kind"] == "group":
            continue
        roles = task_roles(task)
        count = dict.fromkeys(roles, 0)
        seen = {role:set() for role in roles}
        shared = set()
        for case in task["cases"]:
            for role, asset in case_assets(task, case).items():
                count[role] += 1
                if asset in seen[role]:
                    shared.add(role)
                seen[role].add(asset)
        required = roles.get(required_review_role(task, roles)) if task["kind"] == "mri" else None
        summaries.append({"required":required, "name":name, "scope":task["scope"], "cases":len(task["cases"]),
                          "roles":[{"id":role, "name":label, "matched":count[role],
                                    **({"shared":True} if role in shared else {})}
                                   for role, label in roles.items()]})
    return summaries


def save_yaml(destination, contents):
    if destination.suffix.lower() not in {".yaml", ".yml"}:
        raise ValueError("Choose a .yaml or .yml filename")
    if destination.exists() or destination.is_symlink():
        raise ValueError(f"File already exists: {destination}. Choose a new name.")
    if not destination.parent.is_dir():
        raise ValueError(f"Save folder does not exist: {destination.parent}")
    contents = contents.encode("utf-8")
    fd, temporary = tempfile.mkstemp(dir=destination.parent, prefix=".voxelqc-", suffix=".yaml")
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(contents)
        # Atomically publish a new file without overwriting a concurrent save.
        try:
            os.link(temporary, destination)
        except OSError as exc:
            if exc.errno not in {errno.EPERM, errno.EXDEV, errno.ENOTSUP, errno.EOPNOTSUPP}:
                raise
            # Some removable drives do not support hard links.
            with destination.open("xb") as output:
                output.write(contents)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return written_yaml_stamp(destination, contents)


def written_yaml_stamp(destination, contents):
    stamp = source_stamp(destination)
    try:
        matches = destination.read_bytes() == contents
    except OSError:
        matches = False
    if not matches or source_stamp(destination) != stamp:
        abort(409, "The YAML changed while saving. Reopen the current file before continuing.")
    return stamp


def replace_yaml(destination, contents, expected):
    """Replace the edited YAML atomically, unless it was changed since opening."""
    fd, temporary = tempfile.mkstemp(dir=destination.parent, prefix=".voxelqc-", suffix=".yaml")
    try:
        with os.fdopen(fd, "wb") as output:
            if source_stamp(destination) != expected:
                abort(409, "The YAML changed on disk. Cancel and reopen the current workspace before editing it.")
            os.chmod(temporary, destination.stat().st_mode & 0o777)
            output.write(contents)
            output.flush()
            os.fsync(output.fileno())
        if source_stamp(destination) != expected:
            abort(409, "The YAML changed on disk. Cancel and reopen the current workspace before editing it.")
        os.replace(temporary, destination)
        return written_yaml_stamp(destination, contents)
    finally:
        Path(temporary).unlink(missing_ok=True)


@dataclass
class WorkspaceEdit:
    catalog: Catalog
    contents: bytes
    stamp: tuple
    document: dict
    draft: dict
    case: str | None
    names: dict
    return_path: str | None

    @classmethod
    def open(cls, catalog, case, state, return_path=None):
        config = catalog.config
        stamp = source_stamp(config)
        if stamp != catalog.source_stamps[config]:
            abort(409, "The YAML changed on disk. Reopen the workspace before editing it.")
        contents = config.read_bytes()
        document = yaml_document(config)
        if source_stamp(config) != stamp:
            abort(409, "The YAML changed while opening the editor. Reopen the workspace.")
        draft = workspace_draft(catalog, document)
        if case in catalog.cases:
            draft["selected_task"] = catalog.cases[case][0]["name"]
        with closing(sqlite3.connect(state / "reviews.sqlite")) as con:
            names = workspace_task_names(con, config)
            recorded = recorded_criteria(con, config)
        for task in draft["tasks"]:
            task["recorded_criteria"] = sorted(recorded[names[task["name"]][0]])
        draft["reserved_names"] = [name for name, (_, reviewed) in names.items() if reviewed]
        if return_path:
            try:
                url = urlsplit(return_path)
                query = parse_qs(url.query)
                if (url.scheme or url.netloc or url.path != "/" or
                        query.get("case") != [case] or query.get("workspace_key") != [workspace_key(catalog)]):
                    return_path = None
                else:
                    return_path = "/?" + url.query
            except ValueError:
                return_path = None
        return cls(catalog, contents, stamp, document, draft, case, names, return_path)

    def return_url(self, catalog, *, cancelled=False):
        if self.case in catalog.cases and catalog.root == self.catalog.root:
            if cancelled and self.return_path:
                return self.return_path
            return "/?" + urlencode({"case":self.case, "workspace_key":workspace_key(catalog)})
        return "/"


class WorkspaceBuilder:
    """A loopback setup app with an editable local viewer at the same address."""

    def __init__(self, initial, state, cache, active=None):
        self.initial = directory(str(initial or Path.cwd()))
        # Bind setup to the same directories throughout the local session.
        # An existing viewer may have resolved a shortcut before it moved.
        if active is None:
            self.state, self.cache = resolve_path(state), resolve_path(cache)
        else:
            self.state = active.extensions["catalog"].review_state
            self.cache = active.extensions["render_cache"].root
        self.token = secrets.token_urlsafe(24)
        self.lock = Lock()
        self.scan, self.stop, self.preview, self.edit = None, None, None, None
        self.active = None
        self.builder = self.create_builder()
        if active is not None:
            self.activate(active)

    def __call__(self, environ, start_response):
        path = environ["PATH_INFO"]
        if path.startswith("/api/builder/") or path == "/workspace/edit":
            return self.builder(environ, start_response)
        # Finish viewer mutations before switching configuration and review bindings.
        if path.startswith("/api/") and environ["REQUEST_METHOD"] not in {"GET", "HEAD", "OPTIONS"}:
            with self.lock:
                return (self.active or self.builder)(environ, start_response)
        return (self.active or self.builder)(environ, start_response)

    def clear_setup(self):
        if self.stop is not None:
            self.stop.set()
        self.scan, self.stop, self.preview, self.edit = None, None, None, None

    def activate(self, app):
        app.config["WORKSPACE_INSTANCE"] = secrets.token_urlsafe(24)
        self.active = app
        self.clear_setup()

    def require_session(self):
        supplied = request.headers.get("X-VoxelQC-Builder", "")
        if not supplied.isascii() or not secrets.compare_digest(supplied, self.token):
            abort(403, "Reopen the workspace setup in this browser.")
        if self.active is not None and self.edit is None:
            abort(409, "A workspace has already been opened. Go to the viewer.")

    def scan_worker(self, root, stop, scan):
        def progress(examined, folders, files):
            with self.lock:
                scan.update(examined=examined, folders=folders, files=files)

        try:
            suggestions, warnings, tables = discover_files(root, stop, progress)
            result = {"state":"done", "suggestions":suggestions, "warnings":warnings, "tables":tables}
        except InterruptedError:
            result = {"state":"cancelled"}
        except Exception as exc:
            result = {"state":"failed", "error":str(exc)}
        with self.lock:
            scan.update(result)

    def blocked_tasks(self, document, catalog):
        existing = self.edit
        return [name for name, task in catalog.tasks.items() if task["kind"] != "group" and not task["cases"]
                and not (existing and catalog.root == existing.catalog.root
                         and name in existing.catalog.tasks and not existing.catalog.tasks[name]["cases"]
                         and document["tasks"][name] == existing.document["tasks"].get(name))]

    def open_saved(self, destination, root, signature, expected=None, task_names=None):
        catalog = Catalog(destination, root)
        if expected is not None and catalog.source_stamps[catalog.config] != expected:
            abort(409, "The YAML changed while opening the workspace. Reopen it before editing.")
        if preview_signature(catalog) != signature:
            abort(409, "The matched files changed while opening the workspace. Preview again.")
        if self.active is not None:
            self.active.extensions["check_review_database"]()
        return create_catalog_app(catalog, self.state, self.cache, task_names=task_names)

    def save_edit(self, document, root, signature, names):
        # Keep a stable lock through the final comparison, atomic replacement,
        # activation and any rollback. Locking the YAML inode loses protection
        # as soon as the first writer replaces it.
        fd = os.open(self.edit.catalog.config.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                abort(409, "Another editor is saving this workspace. Reopen the current YAML before editing.")
            return self._save_locked(document, root, signature, names)
        finally:
            os.close(fd)

    def _save_locked(self, document, root, signature, names):
        edit = self.edit
        destination = edit.catalog.config
        if source_stamp(destination) != edit.stamp:
            abort(409, "The YAML changed on disk. Cancel and reopen the current workspace before editing it.")
        jobs = self.active.extensions["metric_jobs"]
        with jobs.lock:
            if jobs.active is not None:
                abort(409, "A QC metric calculation is running. Finish it or cancel it in Group QC before saving changes.")
        installed = None
        if document != edit.document:
            installed = replace_yaml(destination, yaml_text(document).encode("utf-8"), edit.stamp)
        try:
            opened = self.open_saved(destination, root, signature, installed or edit.stamp, names)
        except Exception:
            if installed is not None:
                # Restore the exact original bytes. A concurrent external edit is never overwritten.
                edit.stamp = replace_yaml(destination, edit.contents, installed)
                edit.catalog.source_stamps[destination] = edit.stamp
                for sources in jobs.sources.values():
                    sources[destination] = list(edit.stamp)
            raise
        url = edit.return_url(opened.extensions["catalog"])
        self.activate(opened)
        return destination, url

    def create_builder(self):
        app = Flask(__name__)
        app.config.update(TRUSTED_HOSTS=["127.0.0.1", "localhost", "[::1]"], MAX_CONTENT_LENGTH=2 * 1024 * 1024)

        @app.before_request
        def verify():
            if request.path.startswith("/api/builder/"):
                with self.lock:
                    self.require_session()
                    if self.active is not None and request.endpoint in {"preview", "save"}:
                        self.active.extensions["check_review_database"]()

        @app.after_request
        def headers(response):
            response.headers.update({"Cache-Control":"no-store", "X-Content-Type-Options":"nosniff",
                                     "Cross-Origin-Resource-Policy":"same-origin",
                                     "Content-Security-Policy":"default-src 'self'; style-src 'self'; "
                                     "object-src 'none'; frame-ancestors 'none'"})
            return response

        @app.errorhandler(Exception)
        def error(exc):
            if isinstance(exc, HTTPException):
                return jsonify(error=exc.description), exc.code
            if isinstance(exc, (ValueError, OSError, sqlite3.Error)):
                return jsonify(error=str(exc)), 422
            app.logger.exception("Workspace setup error")
            return jsonify(error="Unexpected workspace setup error"), 500

        @app.get("/")
        def index():
            return render_template("new-workspace.html", token=self.token, initial=str(self.initial))

        @app.get("/workspace/edit")
        def edit_workspace():
            if request.headers.get("Sec-Fetch-Site") == "cross-site":
                abort(403, "Open the editor from the local viewer.")
            with self.lock:
                if self.active is None:
                    abort(404, "Open a workspace before editing.")
                self.active.extensions["check_review_database"]()
                catalog = self.active.extensions["catalog"]
                edit = WorkspaceEdit.open(catalog, request.args.get("case"), self.state, request.args.get("return"))
                self.clear_setup()
                self.edit = edit
                self.token = secrets.token_urlsafe(24)
                return render_template("new-workspace.html", token=self.token, initial=str(catalog.root),
                                       editing=True, destination=str(catalog.config))

        @app.get("/api/builder/draft")
        def draft():
            with self.lock:
                self.require_session()
                return jsonify(self.edit.draft if self.edit else {})

        @app.post("/api/builder/cancel")
        def cancel():
            with self.lock:
                self.require_session()
                if self.edit is None:
                    abort(409, "There is no workspace edit to cancel.")
                url = self.edit.return_url(self.active.extensions["catalog"], cancelled=True)
                self.clear_setup()
                return jsonify(url=url)

        @app.get("/api/builder/folders")
        def folders():
            root = directory(request.args.get("path", str(self.initial)))
            children = []
            with os.scandir(root) as entries:
                for entry in entries:
                    if entry.name.startswith("."):
                        continue
                    try:
                        if entry.is_dir():
                            children.append(entry.name)
                    except OSError as exc:
                        # An inaccessible link must not hide its siblings.
                        if exc.errno not in (errno.ELOOP, errno.EACCES, errno.EPERM, errno.ENOENT):
                            raise
            return jsonify(path=str(root), parent=str(root.parent), names=sorted(children, key=str.casefold)[:2000],
                           count=len(children))

        @app.post("/api/builder/discovery")
        def scan_start():
            root = directory(mapping(request.get_json(), "Discovery").get("root"))
            with self.lock:
                self.require_session()
                if self.scan and self.scan["state"] in {"running", "cancelling"}:
                    abort(409, "Wait for discovery to finish or cancel it.")
                self.scan = {"id":secrets.token_urlsafe(18), "root":str(root), "state":"running",
                             "examined":0, "folders":0, "files":0}
                self.stop = Event()
                Thread(target=self.scan_worker, args=(root, self.stop, self.scan), daemon=True, name="voxelqc-discovery").start()
                return jsonify(self.scan)

        @app.post("/api/builder/metadata")
        def metadata_headers():
            data = mapping(request.get_json(), "Metadata")
            root = directory(data.get("root"))
            filename = text(data.get("file"), "Metadata path")
            if not filename.lower().endswith((".csv", ".tsv")):
                raise ValueError("Choose a CSV or TSV file from the dataset folder")
            headers = table_headers(root, filename)
            return jsonify(headers=headers, suggested=suggest_identifiers(headers))

        def check_discovery():
            self.require_session()
            # Setup tabs share the builder, but a late poll or cancellation
            # must not act on a replacement scan, even for the same folder.
            expected = request.headers.get("X-VoxelQC-Discovery")
            if expected is not None and self.scan and expected != self.scan["id"]:
                abort(409, "Discovery was replaced in another tab. Select your folder and find files again.")

        @app.get("/api/builder/discovery")
        def scan_status():
            with self.lock:
                check_discovery()
                return jsonify(self.scan or {"state":"idle"})

        @app.post("/api/builder/discovery/cancel")
        def scan_cancel():
            with self.lock:
                check_discovery()
                if self.scan and self.scan["state"] == "running":
                    self.stop.set()
                    self.scan["state"] = "cancelling"
                return jsonify(self.scan or {"state":"idle"})

        @app.post("/api/builder/preview")
        def preview():
            data = mapping(request.get_json(), "Workspace")
            with self.lock:
                self.require_session()
                edit = self.edit
                self.preview = None
            root = directory(data.get("root"))
            document, names = workspace_document(data, edit, state=self.state)
            catalog = preview_catalog(document, root)
            if edit:
                with closing(sqlite3.connect(self.state / "reviews.sqlite")) as con:
                    check_task_names(con, edit.catalog.config, catalog, names)
            token = secrets.token_urlsafe(18)
            summaries = preview_summary(catalog)
            with self.lock:
                self.require_session()
                self.preview = (token, document, catalog, preview_signature(catalog), names, data)
                blocked = self.blocked_tasks(document, catalog)
            return jsonify(token=token, tasks=summaries, metadata=catalog.metadata_matches,
                           input_matches=catalog.input_matches,
                           warnings=[*catalog.warnings, *preview_scope_warnings(catalog)], yaml=yaml_text(document),
                           can_save=not blocked, save_path=str(edit.catalog.config if edit else root / "workspace.yaml"))

        @app.get("/api/builder/preview")
        def preview_page():
            with self.lock:
                self.require_session()
                if self.preview is None or self.preview[0] != request.args.get("token"):
                    abort(409, "Preview the current task definitions again.")
                catalog = self.preview[2]
            name = request.args.get("task")
            if name not in catalog.tasks:
                abort(404, "Choose a task")
            task = catalog.tasks[name]
            page = request.args.get("page", 0, type=int)
            if page < 0:
                abort(400, "Invalid preview page")
            start = page * PREVIEW_PAGE_SIZE
            cases = task["cases"][start:start + PREVIEW_PAGE_SIZE]
            return jsonify(cases=[{"key":case["key"], "files":case_files(catalog, case)} for case in cases],
                           page=page, page_size=PREVIEW_PAGE_SIZE, total=len(task["cases"]))

        @app.post("/api/builder/save")
        def save():
            data = mapping(request.get_json(), "Save")
            with self.lock:
                self.require_session()
                if self.preview is None or self.preview[0] != data.get("token"):
                    abort(409, "Preview the task definitions again before saving.")
                _, document, prior, signature, names, draft = self.preview
                if self.blocked_tasks(document, prior):
                    abort(422, "Every task needs at least one matched case or fixed image. Correct the paths and preview again.")
                if any(task.get("ratings") for task in draft["tasks"]):
                    # Another workspace may have registered a scale since Preview.
                    current, _ = workspace_document(draft, self.edit, state=self.state)
                    if current != document:
                        abort(409, "The dataset's rating scales changed. Preview the workspace again before saving.")
                if (any(source_stamp(path) != stamp for path, stamp in prior.source_stamps.items() if path != prior.config)
                        or preview_signature(preview_catalog(document, prior.root)) != signature):
                    abort(409, "The matched files or metadata changed. Preview the workspace again before saving.")
                if self.edit is not None:
                    destination, url = self.save_edit(document, prior.root, signature, names)
                    return jsonify(path=str(destination), url=url)
                destination = user_path(text(data.get("path"), "Save path")).absolute()
                destination = resolve_path(destination.parent) / destination.name
                expected = save_yaml(destination, yaml_text(document))
                try:
                    opened = self.open_saved(destination, prior.root, signature, expected)
                except (ValueError, OSError, sqlite3.Error, HTTPException) as exc:
                    if isinstance(exc, HTTPException):
                        abort(exc.code, f"Saved {destination}, but the viewer could not open it: {exc.description}")
                    abort(422, f"Saved {destination}, but the viewer could not open it: {exc}")
                self.activate(opened)
            return jsonify(path=str(destination), url="/")

        return app
