"""Discover local asset paths and create an ordinary YAML review workspace."""

import errno
import os
import re
import secrets
import sqlite3
import tempfile
from collections import defaultdict
from functools import lru_cache
from pathlib import Path
from threading import Event, Lock, Thread

import yaml
from flask import Flask, abort, jsonify, render_template, request
from werkzeug.exceptions import HTTPException

from .catalog import Catalog, digest, source_stamp
from .config import FIGURE_SUFFIXES, IDS, TOKEN, VOLUME_SUFFIXES
from .server import create_app
from .workspace_yaml import mapping, sequence, text


MAX_DISCOVERY_ENTRIES = 200_000
MAX_SUGGESTIONS = 2_000
PREVIEW_PAGE_SIZE = 50
ENTITY_NAMES = {"sub": "subject", "subject": "subject", "participant": "subject", "ses": "session",
                "session": "session", "visit": "session", "run": "run"}
DIRECTORY_ENTITY = re.compile(r"^(sub|subject|participant|ses|session|visit|run)([-_])([A-Za-z0-9+]+)$")
FILE_ENTITY = re.compile(r"(^|_)(sub|ses|run)-([A-Za-z0-9+]+)(?=[_.]|$)")
BARE_ID = re.compile(r"(?=.*[0-9])[A-Za-z0-9][A-Za-z0-9+.-]*$")


def directory(path):
    root = Path(text(path, "Folder")).expanduser().resolve()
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


def suggested_paths(files):
    """Suggest only explicit IDs or a repeated, unambiguous numeric/ID folder."""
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
                note = "Identifiers inferred from the dataset's case folders. Verify the subject, session and run in Preview."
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
    grouped = {}
    for path, pattern, note, runs in resolved:
        supported_runs = ([variant for variant, directory in runs if directory in explicit_runs]
                          or [variant for variant, directory in runs if directory in known["run"]]
                          or [variant for variant, _ in runs if len(run_variants[variant]) >= 2])
        if len(supported_runs) == 1:
            pattern = supported_runs[0]
            note = "Identifiers inferred from the dataset's case folders. Verify the subject, session and run in Preview."
        elif runs:
            note = "The run folder is ambiguous. Edit the path to specify the intended run."
        original = path.split("/")
        if any("/".join(original[:i + 1]) in uncertain and not TOKEN.search(part)
               for i, part in enumerate(pattern.split("/")[:-1])):
            note = "A folder matches multiple possible identifiers. Edit the path to specify the intended case IDs."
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
                            elif asset_kind(entry.name) and entry.is_file() and os.access(entry.path, os.R_OK):
                                files.append(Path(entry.path).relative_to(root).as_posix())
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
    return suggestions, warnings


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


def workspace_document(data):
    data = mapping(data, "Workspace")
    root = directory(data.get("root"))
    tasks = {}
    for definition in sequence(data.get("tasks"), "Tasks"):
        definition = mapping(definition, "Task")
        name = text(definition.get("name"), "Task name").strip()
        if name in tasks:
            raise ValueError(f"Duplicate task name: {name}")
        task, images, figures, roles = {}, {}, [], {}
        for row in sequence(definition.get("files"), f"{name} files"):
            row = mapping(row, f"{name} image")
            label = text(row.get("name"), "Image or figure name").strip()
            path = text(row.get("path"), label + " path")
            kind = asset_kind(path)
            if kind != row.get("kind") or kind is None:
                raise ValueError(f"{label}: choose a supported MRI or figure path")
            if kind == "image":
                key = text(row.get("key"), "Image selection")
                if key in roles:
                    raise ValueError(f"{name}: duplicate image selection")
                role = role_id(label, images)
                images[role] = {"name":label, "path":path}
                roles[key] = role
            else:
                figures.append({"name":label, "path":path})
        if images:
            base = definition.get("underlay")
            overlays = definition.get("overlays", [])
            if ((base is not None and (not isinstance(base, str) or base not in roles)) or
                    not isinstance(overlays, list) or not all(isinstance(key, str) and key in roles for key in overlays)):
                raise ValueError(f"{name}: invalid starting image selection")
            if base in overlays or len(overlays) != len(set(overlays)):
                raise ValueError(f"{name}: the starting underlay and overlays must be distinct")
            task.update(images=images, default_underlay=roles.get(base), default_overlays=[roles[key] for key in overlays],
                        default_mode=definition.get("mode", "mosaic"), default_display=definition.get("display", "grid"))
        elif all(not TOKEN.search(figure["path"]) for figure in figures):
            task["scope"] = "cohort"
        if figures:
            task["figures"] = figures
        tasks[name] = task
    return {"dataset":{"root":str(root)}, "tasks":tasks}


def yaml_text(document):
    return yaml.safe_dump(document, sort_keys=False, allow_unicode=True)


def preview_catalog(document):
    with tempfile.TemporaryDirectory(prefix="voxelqc-preview-") as folder:
        config = Path(folder) / "workspace.yaml"
        config.write_text(yaml_text(document), encoding="utf-8")
        return Catalog(config)


def task_roles(task):
    if task["kind"] == "mri":
        return {entry["id"]:entry["name"] for entry in [*task["images"], *task.get("supporting_figures", [])]}
    return {role:task["options"].get(role + "_name", role) for role in task["paths"]}


def case_files(catalog, case):
    return {role:catalog.assets[asset].relative_to(catalog.root).as_posix()
            for role, asset in {**case["assets"], **case.get("figures", {})}.items()}


def preview_signature(catalog):
    cases = [(name, [(case["key"], case_files(catalog, case)) for case in task["cases"]])
             for name, task in catalog.tasks.items()]
    return digest((cases, {asset:source_stamp(path) for asset, path in catalog.assets.items()}))


def preview_scope_warnings(catalog):
    @lru_cache(maxsize=None)
    def linked(directory):
        return directory != catalog.root and (directory.is_symlink() or linked(directory.parent))

    hidden = linked_files = 0
    for path in set(catalog.assets.values()):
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
        roles = task_roles(task)
        count = dict.fromkeys(roles, 0)
        seen = {role:set() for role in roles}
        shared = set()
        for case in task["cases"]:
            for role, asset in {**case["assets"], **case.get("figures", {})}.items():
                count[role] += 1
                if asset in seen[role]:
                    shared.add(role)
                seen[role].add(asset)
        summaries.append({"name":name, "scope":task["scope"], "cases":len(task["cases"]),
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
    fd, temporary = tempfile.mkstemp(dir=destination.parent, prefix=".voxelqc-", suffix=".yaml")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            output.write(contents)
        # Atomically publish a new file without overwriting a concurrent save.
        try:
            os.link(temporary, destination)
        except OSError as exc:
            if exc.errno not in {errno.EPERM, errno.EXDEV, errno.ENOTSUP, errno.EOPNOTSUPP}:
                raise
            # Some removable drives do not support hard links.
            with destination.open("x", encoding="utf-8") as output:
                output.write(contents)
    finally:
        Path(temporary).unlink(missing_ok=True)


class WorkspaceBuilder:
    """A loopback setup app that hands over to the ordinary viewer after saving."""

    def __init__(self, initial, state, cache):
        self.initial = directory(str(initial or Path.cwd()))
        self.state, self.cache = Path(state), Path(cache)
        self.token = secrets.token_urlsafe(24)
        self.lock = Lock()
        self.scan, self.stop, self.preview, self.active = None, None, None, None
        self.builder = self.create_builder()

    def __call__(self, environ, start_response):
        app = self.builder if environ["PATH_INFO"].startswith("/api/builder/") else self.active or self.builder
        return app(environ, start_response)

    def scan_worker(self, root, stop):
        def progress(examined, folders, files):
            with self.lock:
                self.scan.update(examined=examined, folders=folders, files=files)

        try:
            suggestions, warnings = discover_files(root, stop, progress)
            result = {"state":"done", "suggestions":suggestions, "warnings":warnings}
        except InterruptedError:
            result = {"state":"cancelled"}
        except Exception as exc:
            result = {"state":"failed", "error":str(exc)}
        with self.lock:
            self.scan.update(result)

    def create_builder(self):
        app = Flask(__name__)
        app.config.update(TRUSTED_HOSTS=["127.0.0.1", "localhost", "[::1]"], MAX_CONTENT_LENGTH=65536)

        @app.before_request
        def verify():
            if request.path.startswith("/api/builder/"):
                if not secrets.compare_digest(request.headers.get("X-VoxelQC-Builder", ""), self.token):
                    abort(403, "Reopen the workspace setup in this browser.")
                if self.active is not None:
                    abort(409, "A workspace has already been opened. Go to the viewer.")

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
            if isinstance(exc, (ValueError, OSError)):
                return jsonify(error=str(exc)), 422
            app.logger.exception("Workspace setup error")
            return jsonify(error="Unexpected workspace setup error"), 500

        @app.get("/")
        def index():
            return render_template("new-workspace.html", token=self.token, initial=str(self.initial))

        @app.get("/api/builder/folders")
        def folders():
            root = directory(request.args.get("path", str(self.initial)))
            children = []
            with os.scandir(root) as entries:
                for entry in entries:
                    if not entry.name.startswith(".") and entry.is_dir():
                        children.append(entry.name)
            return jsonify(path=str(root), parent=str(root.parent), names=sorted(children, key=str.casefold)[:2000],
                           count=len(children))

        @app.post("/api/builder/discovery")
        def scan_start():
            root = directory(mapping(request.get_json(), "Discovery").get("root"))
            with self.lock:
                if self.scan and self.scan["state"] in {"running", "cancelling"}:
                    abort(409, "Wait for discovery to finish or cancel it.")
                self.scan = {"root":str(root), "state":"running", "examined":0, "folders":0, "files":0}
                self.stop = Event()
                Thread(target=self.scan_worker, args=(root, self.stop), daemon=True, name="voxelqc-discovery").start()
                return jsonify(self.scan)

        @app.get("/api/builder/discovery")
        def scan_status():
            with self.lock:
                return jsonify(self.scan or {"state":"idle"})

        @app.post("/api/builder/discovery/cancel")
        def scan_cancel():
            with self.lock:
                if self.scan and self.scan["state"] == "running":
                    self.stop.set()
                    self.scan["state"] = "cancelling"
                return jsonify(self.scan or {"state":"idle"})

        @app.post("/api/builder/preview")
        def preview():
            document = workspace_document(request.get_json())
            catalog = preview_catalog(document)
            token = secrets.token_urlsafe(18)
            summaries = preview_summary(catalog)
            with self.lock:
                self.preview = (token, document, catalog, preview_signature(catalog))
            return jsonify(token=token, tasks=summaries, warnings=[*catalog.warnings, *preview_scope_warnings(catalog)], yaml=yaml_text(document),
                           save_path=str(Path(document["dataset"]["root"]) / "workspace.yaml"))

        @app.get("/api/builder/preview")
        def preview_page():
            with self.lock:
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
                if self.active is not None or self.preview is None or self.preview[0] != data.get("token"):
                    abort(409, "Preview the task definitions again before saving.")
                _, document, prior, signature = self.preview
                if any(not task["cases"] for task in prior.tasks.values()):
                    abort(422, "Every task needs at least one matched case or fixed image. Correct the paths and preview again.")
                destination = Path(text(data.get("path"), "Save path")).expanduser().absolute()
                if preview_signature(preview_catalog(document)) != signature:
                    abort(409, "The matched files changed. Preview the workspace again before saving.")
                save_yaml(destination, yaml_text(document))
                try:
                    opened = create_app(destination, None, self.state, self.cache)
                except (ValueError, OSError, sqlite3.Error) as exc:
                    abort(422, f"Saved {destination}, but the viewer could not open it: {exc}")
                if preview_signature(opened.extensions["catalog"]) != signature:
                    abort(409, f"Saved {destination}, but the matched files changed while opening it. Preview again or open the saved YAML.")
                self.active = opened
                if self.stop is not None:
                    self.stop.set()
            return jsonify(path=str(destination), url="/")

        return app
