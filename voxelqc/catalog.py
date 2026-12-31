"""Discover actual files and join table rows without inferring missing identifiers."""
import csv
import hashlib
import json
import os
import re
from bisect import bisect_left
from collections import defaultdict
from contextlib import contextmanager
from glob import escape
from pathlib import Path
from functools import lru_cache
from unicodedata import normalize

from .config import IDS, TOKEN, read_workspace_options, relative
from .group_table import metadata_fields
from .input_matches import report_matches
from .metadata import MetadataTable
from .reference_data import REFERENCE_FILES, reference_id
from .workspace_yaml import named_metadata


def resolve_path(path):
    """Treat symlink loops as input errors on Python 3.12 as well as newer Python."""
    try:
        resolved = Path(path).resolve()
    except RuntimeError as exc:
        raise ValueError(f"Cannot resolve {path}: {exc}") from exc

    # Path.resolve follows symlinks but retains a caller's case and Unicode
    # spelling on APFS. Only adopt an actual directory entry for the same
    # file; never case-fold workspace IDs on case-sensitive filesystems.
    if os.name == "nt":
        # Windows resolve() already returns the stored spelling.
        return resolved
    parent = Path(resolved.anchor)
    for part in resolved.parts[1:]:
        child = parent / part
        try:
            entries = stored_names(version(parent))
            if part not in entries:
                folded = normalize("NFC", part).casefold()
                for name in entries:
                    if normalize("NFC", name).casefold() == folded and child.samefile(parent / name):
                        child = parent / name
                        break
        except (FileNotFoundError, PermissionError, NotADirectoryError):
            # An output directory may not exist yet, or allow traversal only.
            pass
        parent = child
    return parent


# See the BIDS entity table. Restrict this check to placeholders in filenames
# starting with sub- so ordinary, non-BIDS directory identifiers stay valid.
BIDS_PLACEHOLDER = re.compile(r"(?:^|_)(?:sub-(?P<subject>\{subject\})|ses-(?P<session>\{session\})|run-(?P<run>\{run\}))(?=[_.]|$)")
BIDS_ENTITY = re.compile(r"(?:^|_)((?:ses|task|acq|ce|rec|dir|run|mod|echo|flip|inv|mt|part|proc|hemi|space|"
                         r"split|recording|chunk|res|den|label|desc)-[A-Za-z0-9+]+)(?=_|$)")


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def version(path):
    s = path.stat()
    changed, identity = s.st_ctime_ns, s.st_ino
    if os.name == "nt":
        from .windows_files import file_revision
        changed, identity = file_revision(path, s)
    return str(path), s.st_size, s.st_mtime_ns, changed, identity


def newer_than(output, source):
    """Require newer mtime and independent evidence that the output came last."""
    if output[2] <= source[2]:
        return False
    saved, original = max(output[2:4]), max(source[2:4])
    if saved != original:
        return saved > original
    if os.name == "nt" and isinstance(output[4], str) and isinstance(source[4], str):
        # A USN orders tied writes only within one volume's change journal.
        device, _, sequence = output[4].split(":")
        other, _, previous = source[4].split(":")
        return device == other and int(sequence) > int(previous)
    return False


def source_stamp(path):
    try:
        return version(path)
    except OSError:
        return str(path), None


def directory_names(stamp):
    with os.scandir(stamp[0]) as entries:
        return frozenset(entry.name for entry in entries)


stored_names = lru_cache(maxsize=32)(directory_names)


def exact_spelling(root, path, names=stored_names):
    for part in path.relative_to(root).parts:
        if os.name == "nt":
            from .windows_files import exact_name
            if not exact_name(root / part):
                return False
        elif part not in names(version(root)):
            return False
        root = root / part
    return True


class InventoryAsset(Path):
    """Check declared names lazily, including parents that contain case IDs."""

    def stat(self, *, follow_symlinks=True):
        info = super().stat(follow_symlinks=follow_symlinks)
        root = getattr(self, "inventory_root", None)
        if root is not None and not exact_spelling(root, Path(self)):
            raise FileNotFoundError(f"Missing exact inventory path: {self.relative_to(root)}")
        return info


class FileInventory:
    """An operator-supplied snapshot of verified files, relative to the dataset."""
    def __init__(self, path):
        self.path = path
        paths = set()
        with path.open(encoding="utf-8-sig") as source:
            for number, line in enumerate(source, 1):
                entry = line.rstrip("\r\n")
                if not entry:
                    continue
                if "\0" in entry or entry.endswith("/") or Path(entry) == Path("."):
                    raise ValueError(f"{path}:{number}: expected a file path")
                paths.add(Path(relative(entry)).as_posix())
        self.paths = sorted(paths)

    def candidates(self, pattern, legacy_reference):
        token = TOKEN.search(pattern)
        prefix = pattern[:token.start()] if token else pattern
        i = bisect_left(self.paths, prefix)
        if token:
            while i < len(self.paths) and self.paths[i].startswith(prefix):
                yield self.paths[i]
                i += 1
        elif i < len(self.paths) and self.paths[i] == pattern:
            yield pattern
        elif legacy_reference:
            matches = [p for p in self.paths if p.endswith("/" + pattern)]
            if len(matches) > 1:
                raise ValueError(f"Ambiguous legacy reference {pattern!r}; specify its relative path")
            yield from matches


def discover(root, pattern, legacy_reference=False, inventory=None, candidate=None, *, retain_blocked=False):
    legacy_reference = legacy_reference and Path(pattern).name == pattern
    pattern = Path(pattern).as_posix()
    parts, glob_parts, fields = [], [], set()
    end = 0
    for token in TOKEN.finditer(pattern):
        field = token[1]
        literal = pattern[end:token.start()]
        parts.append(re.escape(literal))
        # Adjacent captures share one glob wildcard. A second star would
        # request recursion or invalidate the glob before the regex runs.
        if literal or not glob_parts:
            glob_parts.extend((escape(literal), "*"))
        parts.append(f"(?P={field})" if field in fields else f"(?P<{field}>[^/]+?)")
        fields.add(field)
        end = token.end()
    if candidate is not None:
        if not fields:
            return {("", "", ""):root / candidate} if candidate == pattern else {}
        candidates = (candidate,)
    elif inventory is not None:
        candidates = inventory.candidates(pattern, legacy_reference)
        if not fields:
            return {("", "", ""): root / name for name in candidates}
    elif not fields:
        path = root / pattern
        if path.is_file():
            return {("", "", ""): path} if retain_blocked or os.access(path, os.R_OK) else {}
        if not legacy_reference:
            return {}
        matches = [p for p in root.rglob(escape(pattern)) if p.is_file() and os.access(p, os.R_OK)]
        if len(matches) > 1:
            raise ValueError(f"Ambiguous legacy reference {pattern!r}; specify its relative path")
        return {("", "", ""): matches[0]} if matches else {}
    else:
        # Python 3.13+ can otherwise echo literal components using the requested
        # spelling even when a case-insensitive volume matched a different name.
        glob_pattern = "".join(glob_parts) + escape(pattern[end:])
        candidates = (p.relative_to(root).as_posix() for p in root.glob(glob_pattern, case_sensitive=True))
    expression = re.compile("".join(parts) + re.escape(pattern[end:]))
    # With literal separators and backreferences, lazy and greedy captures
    # select the shortest and longest possible capture lengths in field order.
    # Different assignments of the same filename cannot identify one case.
    alternate = (re.compile("".join(part.replace("[^/]+?", "[^/]+") if part.startswith("(?P<") else part
                                    for part in parts) + re.escape(pattern[end:])) if len(fields) > 1 else None)
    filename = Path(pattern).name
    checked_fields = [match.lastgroup for match in BIDS_PLACEHOLDER.finditer(filename)] if filename.startswith("sub-") else []
    found = {}
    for name in candidates:
        match = expression.fullmatch(name)
        if match:
            path = root / name
            if inventory is None and not (path.is_file() and (retain_blocked or os.access(path, os.R_OK))):
                continue
            values = match.groupdict()
            for field in checked_fields:
                label, _, remainder = values[field].partition("_")
                shape = r"[0-9]+" if field == "run" else r"[A-Za-z0-9+]+"
                entity = BIDS_ENTITY.search(remainder) if re.fullmatch(shape, label) else None
                if entity is not None:
                    raise ValueError(f"Pattern {pattern!r} would include BIDS entity {entity[1]!r} in the {field} "
                                     f"ID for {name!r}. Specify the entity literally in the path, or give each "
                                     "image a distinct named entry.")
            if alternate is not None and alternate.fullmatch(name).groupdict() != values:
                raise ValueError(f"Pattern {pattern!r} has ambiguous case identifiers for {name!r}. "
                                 "Add a literal directory or an identifier repeated in the path to disambiguate the case.")
            key = tuple(values.get(field, "") for field in IDS)
            if key in found and str(found[key]) != str(path):
                raise ValueError(f"Ambiguous path for {key} in {pattern}")
            found[key] = path
    return found


def subset_keys(key):
    # At most eight lookups, even for a large dataset.
    from itertools import product
    return product(*[(v, "") if v else ("",) for v in key])


def discover_slot(scan, patterns, task_name, slot, legacy_reference=False, warnings=None):
    found = {}
    identities = {}
    for pattern in patterns:
        for key, path in scan(pattern, legacy_reference).items():
            if key in found and str(found[key]) != str(path):
                raise ValueError(f"[{task_name}] {slot} collision for {key}: {found[key]} and {path}")
            # WindowsPath equality folds case, but inventories can declare
            # separate case IDs before the files exist. Validate spelling on access.
            spelling = str(path)
            if spelling in identities and identities[spelling] != key:
                raise ValueError(f"[{task_name}] {slot}: alternate patterns assign {path} to different case identifiers "
                                 f"{identities[spelling]} and {key}. Make the patterns unambiguous.")
            found[key] = path
            identities[spelling] = key
    fixed_paths = [p for p in patterns if not TOKEN.search(p)]
    if not found and fixed_paths and warnings is not None:
        paths = ", ".join(map(repr, fixed_paths))
        warnings.append(f"[{task_name}] {slot}: could not find a readable reference at {paths}. "
                        "Check the path relative to the dataset root.")
    return found


def slot_identity_conflicts(slots, task_name, exact=False):
    identities = {}
    for role, found in slots.items():
        for key, path in found.items():
            for previous, previous_role in identities.get(str(path), ()):
                compatible = previous == key if exact else previous in subset_keys(key) or key in subset_keys(previous)
                if not compatible:
                    yield previous_role, role, (f"[{task_name}] {previous_role} and {role} assign {path} to different case "
                                                f"identifiers {previous} and {key}. Make the paths unambiguous.")
            identities.setdefault(str(path), []).append((key, role))


def check_slot_identities(slots, task_name):
    for _, _, message in slot_identity_conflicts(slots, task_name):
        raise ValueError(message)


def case_anchors(task, slots, warnings, inventory=None):
    """Use actual matched identifiers to distinguish cases from shared inputs."""
    fixed_key = ("", "", "")
    fixed = {str(found[fixed_key]) for found in slots.values() if fixed_key in found}
    # A case-insensitive or Unicode-normalizing volume can return a different
    # spelling from the configured literal. Confirm only likely aliases on
    # disk, keeping distinct files and inventory-only lookups independent.
    spellings = defaultdict(list)
    if inventory is None:
        for path in fixed:
            spellings[normalize("NFC", str(path)).casefold()].append(path)

    def is_fixed(path):
        if str(path) in fixed:
            return True
        candidates = spellings.get(normalize("NFC", str(path)).casefold(), ())
        return any(path.samefile(other) for other in candidates)

    secondary = set() if task.get("images") else {"output", "mask"}
    anchors, independent = set(), set()
    for role, found in slots.items():
        # An exact reference selected in this task can also match a broad
        # subject pattern. Never create a participant from the same file.
        if fixed and task["scope"] == "case":
            overlaps = [key for key, path in found.items() if key != fixed_key and is_fixed(path)]
            for key in overlaps:
                path = found.pop(key)
                warnings.append(f"[{task['name']}] The fixed reference {path.as_posix()} also matched {role} for {key!r}. "
                                "It will be used only as a reference. To review it as a case, remove the fixed path.")
        if role == "mask" and not task.get("images"):
            continue
        anchors.update(key for key in found if key != fixed_key or task["scope"] != "case")
        if role not in secondary and len(task["paths"][role]) > 1:
            # Mixed layouts can have independent raw scans at both levels,
            # but an unmatched alternative does not establish another case.
            independent.update(parent for child in found for parent in subset_keys(child)
                               if parent != child and parent in found)
    shared = {parent for child in anchors for parent in subset_keys(child) if parent != child}
    return anchors - (shared - independent)


def matching_path(found, key, task_name, role, exact=False):
    hits = [(sum(bool(x) for x in k), p) for k in subset_keys(key)
            if (not exact or k == key) and (p := found.get(k))]
    if not hits:
        return None
    best = max(n for n, _ in hits)
    paths = {p for n, p in hits if n == best}
    if len(paths) > 1:
        raise ValueError(f"[{task_name}] ambiguous {role} for {key}")
    return paths.pop()


def unique_columns(fields, reserved, task_name):
    names = {}
    originals = set(fields)
    for column in fields:
        alias = column
        if alias in reserved:
            alias = base = f"{task_name} / {column}"
            suffix = 2
            while alias in originals or alias in reserved:
                alias = f"{base} ({suffix})"
                suffix += 1
        names[column] = alias
        reserved.add(alias)
    return names


def comparable_id(key):
    return tuple(normalize("NFC", value.strip()).casefold() for value in key)


def warn_identifier_spelling(warnings, title, cases, table=None):
    other = cases if table is None else table.rows
    seen = {}
    # Matching still uses the original strings. Compare folded keys solely to
    # report the first near miss without flooding startup output.
    if table is not None and not (cases := cases - other.keys()):
        return
    for key in sorted(cases):
        folded = comparable_id(key)
        if table is None and folded in seen:
            warnings.append(f"[{title}] Image identifiers {seen[folded]!r} and {key!r} differ only in "
                            "letter case or Unicode spelling or surrounding whitespace. Check that these should be separate cases.")
            return
        seen[folded] = key
    if table is not None:
        for key in other:
            if (case := seen.get(comparable_id(key))) is not None:
                warnings.append(f"[{title}] Image identifier {case!r} and metadata identifier {key!r} "
                                f"in {table.filename!r} differ only in letter case or Unicode spelling or surrounding whitespace. "
                                "Use the exact same identifiers in the files and the table.")
                return


class MalformedTable(ValueError):
    """A broken record boundary can put one participant's data in another row."""


@contextmanager
def table_reader(path):
    with path.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source, delimiter="," if path.suffix.lower() == ".csv" else "\t", strict=True)
        try:
            yield reader
        except csv.Error as exc:
            # DictReader.line_num is the end of the last completed record,
            # even when an open quote consumed several more physical lines.
            raise MalformedTable(f"{path}, line {reader.line_num + 1}: {exc}") from exc


def read_table(path):
    with table_reader(path) as reader:
        if not reader.fieldnames or len(set(reader.fieldnames)) != len(reader.fieldnames):
            raise ValueError("Missing or duplicate table headers")
        rows = list(reader)
        if any(None in r or None in r.values() for r in rows):
            raise ValueError("Table row width differs from its header")
        return reader.fieldnames, rows


class Table:
    def __init__(self, root, spec, warnings, source):
        self.indices, self.fields, self.display, self.rows = [], [], [], {}
        self.filename = spec["file"]
        self.field_sources = {}
        try:
            header, rows = read_table(root / spec["file"])
            self.field_sources = metadata_fields(source, spec, header, rows)
            selected_columns = spec.get("columns")
            if isinstance(selected_columns, str):
                selected_columns = [s.strip() for s in selected_columns.split(",")]
            columns = {k: spec[k + "_column"] for k in IDS if k + "_column" in spec}
            self.indices = [IDS.index(k) for k in columns]
            self.fields = [h for h in header if h not in columns.values()]
            self.display = selected_columns if selected_columns is not None else [h for h in header if h not in columns.values()]
            if set(columns.values()) - set(header) or set(self.display) - set(header):
                raise ValueError("Configured column missing from table")
            duplicates = incomplete = 0
            for row in rows:
                key = tuple(row[c] for c in columns.values())
                if not all(key):
                    incomplete += 1
                elif key in self.rows:
                    self.rows[key] = None
                    duplicates += 1
                else:
                    self.rows[key] = {c: row[c] for c in self.fields}
            if duplicates or incomplete:
                warnings.append(f"{source}: {duplicates} duplicate and {incomplete} incomplete keys excluded")
        except MalformedTable:
            raise
        except (OSError, UnicodeError, csv.Error, ValueError) as exc:
            self.rows.clear()
            warnings.append(f"{source}: {exc}")

    def key(self, identity):
        return tuple(identity[i] for i in self.indices)

    def values(self, identity):
        return self.rows.get(self.key(identity)) or {}


class WorkspaceCatalog:
    # Preview catalogs are not bound to a review database until opened.
    review_state = None

    def register_asset(self, path):
        key = reference_id(path)
        asset = digest(("reference", key) if key else str(path))[:24]
        if getattr(self, "inventory", None) is not None and path.is_relative_to(self.root):
            path = InventoryAsset(path)
            path.inventory_root = self.root
        self.assets[asset] = path
        return asset

    def manifest(self):
        return dict(dataset=self.root.name, shared_columns=self.shared_columns, warnings=self.warnings, filenames={k: p.name for k, p in self.assets.items()}, tasks=[
            {k: v for k, v in t.items() if k not in {"paths", "timeline_paths", "figure_paths", "references"}} for t in self.tasks.values()])


class Catalog(WorkspaceCatalog):
    def manifest(self):
        result = super().manifest()
        result["input_matches"] = self.input_matches
        # The builder presents these same counts in a structured preview.
        result["warnings"] = list(self.warnings)
        for name, summary in self.metadata_matches.items():
            if summary["examples"]:
                result["warnings"].append(
                    f"{name} · Rows matched: {summary['matched']} · Unused: {summary['unused']} · "
                    f"Conflicting: {summary['duplicates']} · Incomplete: {summary['incomplete']} · "
                    f"Scans without a match: {summary['missing']}. " + " · ".join(summary["examples"]))
        return result

    def __init__(self, config, root=None, *, progress=None):
        self.config = resolve_path(config)
        self.source_stamps = {self.config:source_stamp(self.config)}
        dataset, self.tasks, specs = read_workspace_options(self.config)
        named_specs = specs.pop("metadata") if named_metadata(specs.get("metadata")) else {}
        self.table_specs = specs
        directory = Path(root) if root is not None else self.config.parent / dataset.get("root", ".")
        self.root = resolve_path(directory)
        self.previous_namespace = digest(str(directory.resolve()))
        if not self.root.is_dir():
            raise ValueError(f"Dataset root must be a directory: {self.root}")
        self.warnings, self.assets, self.cases = [], {}, {}
        self.input_matches = {}
        self.ambiguous_timelines = defaultdict(set)
        # On-demand checks share unchanged parent listings across cases.
        self._timeline_names = lru_cache(maxsize=16)(directory_names)
        inventory = self.root / dataset["inventory"] if "inventory" in dataset else None
        sources = {self.root / spec["file"] for spec in specs.values()}
        sources.update(self.root / spec["file"] for spec in named_specs.values())
        sources.update(self.root / task["options"]["flag_list"] for task in self.tasks.values()
                       if task["options"].get("flag_list"))
        if inventory is not None:
            sources.add(inventory)
        self.source_stamps.update((path, source_stamp(path)) for path in sources if path not in self.source_stamps)
        self.inventory = FileInventory(inventory) if inventory is not None else None
        # Resolve specificity before checking readability. Dropping a blocked
        # run here could silently substitute a reviewed shared reference.
        scan = lru_cache(maxsize=None)(lambda p, legacy: discover(
            self.root, p, legacy, self.inventory, retain_blocked=True))
        tables = {k: Table(self.root, spec, self.warnings, k) for k, spec in specs.items()}
        self.named_tables = {}
        for name, spec in named_specs.items():
            try:
                header, rows = read_table(self.root / spec["file"])
                self.named_tables[name] = MetadataTable(name, spec, header, rows, self.tasks)
            except (OSError, UnicodeError, csv.Error, ValueError) as exc:
                raise ValueError(f"metadata.{name} ({spec['file']}): {exc}") from exc
        self.shared_columns = tables["metadata"].fields if "metadata" in tables else []
        file_tasks = sum(bool(task["paths"]) for task in self.tasks.values())
        file_task = 0
        for task in self.tasks.values():
            name = task["name"]
            if task["paths"]:
                file_task += 1
                if progress is not None:
                    progress(f"Finding files for {name} ({file_task}/{file_tasks})…")
            named = bool(task.get("images"))
            direct = task["scope"] == "direct"
            slots = {}
            for role, patterns in task["paths"].items():
                if reference := task.get("references", {}).get(role):
                    path = REFERENCE_FILES[reference]
                    if not path.is_file():
                        raise ValueError(f"[{name}] built-in reference {reference!r} is missing from this installation")
                    slots[role] = {("", "", ""): path}
                else:
                    if not named and role == "output":
                        patterns = [p if TOKEN.search(p) else "{subject}/" + p for p in patterns]
                    legacy = not named and not direct and role in {"underlay", "overlay", "mask"}
                    slots[role] = discover_slot(scan, patterns, name, role, legacy, warnings=self.warnings)
            anchors = case_anchors(task, slots, self.warnings, self.inventory)
            check_slot_identities(slots, name)
            timelines = {}
            for role, patterns in task["timeline_paths"].items():
                try:
                    timelines[role] = discover_slot(scan, patterns, name, role + " timeline")
                except ValueError as exc:
                    self.warnings.append(str(exc))
                    self.ambiguous_timelines[name].add(role)
            for first, second, message in slot_identity_conflicts(timelines, name, exact=True):
                self.warnings.append(message)
                self.ambiguous_timelines[name].update((first, second))
            for role in self.ambiguous_timelines[name]:
                timelines.pop(role, None)
            figures = {}
            for role, patterns in task.get("figure_paths", {}).items():
                try:
                    figures[role] = discover_slot(scan, patterns, name, role, warnings=self.warnings)
                except ValueError as exc:
                    # A supporting figure may be ambiguous independently of its MRI inputs.
                    self.warnings.append(str(exc))
            ambiguous_figures = set()
            for first, second, message in slot_identity_conflicts(figures, name):
                self.warnings.append(message)
                ambiguous_figures.update((first, second))
            for role in ambiguous_figures:
                figures.pop(role, None)
            items = task["cases"] = []
            sources = []
            reserved = set()
            task["display_columns"] = []
            for source in (() if direct else ("metadata", name + ".metadata")):
                if source not in tables:
                    continue
                table = tables[source]
                names = unique_columns(table.fields, reserved, name)
                task["display_columns"].extend(names[col] for col in table.display if col in names)
                task.setdefault("field_sources", {}).update(
                    (alias, table.field_sources[col]) for col, alias in names.items())
                sources.append((table, names))
            for key in sorted(anchors):
                item_assets = {}
                for role, found in slots.items():
                    exact = not named and role == "output"
                    if path := matching_path(found, key, name, role, exact):
                        item_assets[role] = self.register_asset(path)
                if task["kind"] == "mri" and not named and not direct and not {"underlay", "output"}.intersection(item_assets):
                    continue
                if task["scope"] == "case" and not key[0]:
                    raise ValueError(f"[{name}] missing subject in case pattern")
                case_id = digest((name, key))[:24]
                values = {}
                for table, names in sources:
                    values.update((names[col], val) for col, val in table.values(key).items())
                item = dict(id=case_id, key=key, assets=item_assets, meta=values)
                if task.get("supporting_figures"):
                    item["figures"] = {}
                    for role, found in figures.items():
                        try:
                            if path := matching_path(found, key, name, role):
                                item["figures"][role] = self.register_asset(path)
                        except ValueError as exc:
                            self.warnings.append(str(exc))
                # A trace belongs to a single exact image case, never a coarser run.
                item_timelines = {role: self.register_asset(found[key])
                                  for role, found in timelines.items() if role in item_assets and key in found}
                if item_timelines:
                    item["timelines"] = item_timelines
                self.cases[case_id] = (task, item)
                items.append(item)
            reports = list(report_matches(task, slots, figures, timelines, self.assets, self.root))
            if reports:
                self.input_matches[name] = {"reports": reports}
            if not direct:
                warn_identifier_spelling(self.warnings, name, {item["key"] for item in items})
                for table, _ in sources:
                    warn_identifier_spelling(self.warnings, name, {table.key(item["key"]) for item in items}, table)
            # Allocate colliding names in stable source order. Keep the
            # configured display order independent of who owns each alias.
            attached = [table for table in self.named_tables.values() if name in table.tasks]
            aliases = {table.name:unique_columns(table.fields, reserved, table.name)
                       for table in sorted(attached, key=lambda t: (len(t.dimensions), t.name))}
            for table in attached:
                table.attach(task, aliases[table.name])
        # Check the projected keys once even when several tasks share a table.
        for name, table in self.named_tables.items():
            warn_identifier_spelling(self.warnings, name, table.links.keys(), table)
        self.metadata_matches = {name: table.summary() for name, table in self.named_tables.items()}
        for task in self.tasks.values():
            if task["kind"] != "group":
                continue
            table = tables[task["name"] + ".metadata"]
            targets = self.tasks[task["options"]["case_task"]]["cases"]
            by_key = defaultdict(list)
            for item in targets:
                by_key[table.key(item["key"])].append(item)
            warn_identifier_spelling(self.warnings, task["name"], set(by_key), table)
            task["points"] = []
            columns = {task["options"][plot] for plot in task["plots"]}
            skipped = 0
            for key, values in table.rows.items():
                matches = by_key.get(key, [])
                if len(matches) == 1 and values is not None:
                    metrics = {col: values[col] for col in columns if col in values}
                    task["points"].append(dict(id=matches[0]["id"], key=matches[0]["key"], meta=metrics))
                else:
                    skipped += 1
            if skipped:
                self.warnings.append(f"{task['name']}: {skipped} rows without one exact case")
        self.namespace = digest(str(self.root))

    def _exact_timeline_spelling(self, path):
        # A successful stat can match another ID on case-insensitive or
        # Unicode-normalizing volumes. Check the stored names, including folders.
        return exact_spelling(self.root, path, self._timeline_names)

    def timeline_source(self, task, item, role):
        if role in self.ambiguous_timelines[task["name"]]:
            raise ValueError(f"[{task['name']}] ambiguous {role} timeline identifiers. Check the configured paths and restart VoxelQC.")
        if self.inventory is not None:
            source = self.assets.get(item.get("timelines", {}).get(role))
            if source is not None and any(item["key"]) and not self._exact_timeline_spelling(source):
                return None
            return source
        identity = {field: value for field, value in zip(IDS, item["key"]) if value}
        matches = set()
        for pattern in task["timeline_paths"][role]:
            if set(TOKEN.findall(pattern)) != identity.keys():
                continue
            # Normalize literal ./ in the configured pattern first. A substituted
            # ID must never turn into the current or parent directory.
            candidate = TOKEN.sub(lambda token: identity[token[1]], Path(pattern).as_posix())
            if any(part in {".", ".."} for part in candidate.split("/")):
                continue
            exact = self.root / candidate
            if exact.is_file() and os.access(exact, os.R_OK) and (not identity or self._exact_timeline_spelling(exact)):
                matches.add(exact)
        if len(matches) > 1:
            raise ValueError(f"[{task['name']}] multiple {role} timeline files for this exact case")
        source = next(iter(matches), None)
        if source is not None:
            # Newly added files may be retried without restarting. Verify that
            # no other configured timeline pattern interprets that same file
            # as another case before assigning it to this one.
            relative_path = source.relative_to(self.root).as_posix()
            for patterns in task["timeline_paths"].values():
                for pattern in patterns:
                    keys = discover(self.root, pattern, candidate=relative_path)
                    if keys and set(keys) != {tuple(item["key"])}:
                        raise ValueError(f"[{task['name']}] ambiguous timeline case identifiers for {source}")
        return source
