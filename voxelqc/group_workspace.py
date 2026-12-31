"""Connect metadata rows to local review assets and existing workspace cases."""
import os
from collections import Counter, defaultdict
from functools import cached_property, lru_cache
from pathlib import Path
from urllib.parse import quote

from .catalog import WorkspaceCatalog, digest, exact_spelling, resolve_path, source_stamp
from .config import FIGURE_SUFFIXES, IDS, VOLUME_SUFFIXES
from .group_table import MISSING_CELLS, GroupTable, is_identifier_column
from .imaging import image_identity
from .observation_table import ObservationTable, describe_case, provenance


CASE_COLUMN_NAMES = (("subject", "subject_id", "participant_id", "participant", "id", "mrn"),
                     ("session", "session_id"), ("run", "run_id"))


def identity_column(fields, name):
    matches = [field for field in fields if field.strip().casefold() == name]
    if len(matches) > 1:
        raise ValueError(f"Ambiguous identity columns {', '.join(map(repr, matches))}. Give each identity a unique header.")
    return next(iter(matches), None)


def image_path(root, value):
    if not value.lower().endswith(FIGURE_SUFFIXES + VOLUME_SUFFIXES):
        return None
    try:
        original = root / value
        # Windows resolve() silently substitutes the actual spelling, which
        # could turn a missing participant into another participant's scan.
        if os.name == "nt" and original.is_relative_to(root) and not exact_spelling(root, original):
            return None
        path = original.resolve()
        if path.is_relative_to(root) and path.is_file() and exact_spelling(root, path):
            return path
    except (ValueError, OSError, RuntimeError):
        pass
    return None


def normalized_reference(root, value):
    # Equivalent spellings should identify the same image. Preserve the original
    # value if it cannot be normalized to a local dataset reference.
    if root is not None:
        try:
            path = (root / value).resolve()
            if path.is_relative_to(root):
                return path.relative_to(root).as_posix()
        except (OSError, RuntimeError, ValueError):
            pass
    return value


def observation_keys(table, declared=(), root=None, previous=False, legacy_whitespace=False,
                     former_path_keys=None):
    """Identify rows independently of their position and ordinary QC scores."""
    dimensions = {"pipeline", "pipeline_name", "processing", "variant"}
    names = {f["name"]: f["kind"] for f in table.schema}
    explicit = identity_column(table.fields, "observation_id")
    identity = set(declared) - {explicit}
    identity.update(c for c in table.fields if c != explicit and (
        c.strip().casefold() in dimensions or (names[c] != "metric" and is_identifier_column(c))
    ))
    identity = sorted(identity)
    paths = [c for c in table.fields if names[c] == "path"]
    reference = lru_cache(maxsize=None)(lambda value: normalized_reference(root, value))
    keys, claims = [], []
    for row in table.rows:
        def cell(column):
            return row[column].strip() if legacy_whitespace else row[column]
        value = cell(explicit) if explicit else ""
        labels = {c: cell(c) for c in identity if cell(c)}
        assets = {c: reference(cell(c)) for c in paths
                  if cell(c).lower().endswith(FIGURE_SUFFIXES + VOLUME_SUFFIXES)}
        def anchor():
            if value:
                return digest(("observation_id", value, labels, assets))
            return digest(("observation", labels, assets)) if labels or assets else digest(("row", row))

        # A column such as "scan" can look like an ID and also carry the
        # image path. Use the same spelling in both halves of the key, but
        # never normalize literal participant, visit or run identifiers.
        normalized = {c: path for c, path in assets.items()
                      if c in labels and c not in declared and labels[c] != path}
        if normalized:
            if former_path_keys is not None:
                former_path_keys[len(keys)] = anchor()
            labels.update(normalized)
        key = anchor()
        claim = digest(("observation_id", value)) if value else key
        if previous:
            key = claim
        keys.append(key)
        claims.append(claim)
    return keys, claims


def bookmark_keys(keys, rows, retired=()):
    counts = Counter(keys)
    snapshots = [digest(("row", key, row)) if counts[key] > 1 or key in retired else key
                 for key, row in zip(keys, rows, strict=True)]
    counts = Counter(snapshots)
    return [key[:24] if counts[key] == 1 else None for key in snapshots]


class TableCatalog(WorkspaceCatalog):
    """Build case tasks from image references present in a standalone table."""
    def __init__(self, path, root):
        self.config = resolve_path(path)
        self.source_stamps = {self.config:source_stamp(self.config)}
        self.root = resolve_path(root) if root is not None else self.config.parent
        if not self.root.is_dir():
            raise ValueError(f"Image root must be a directory: {self.root}")
        self.table = GroupTable(self.config)
        recognized = {name:identity_column(self.table.fields, name)
                      for names in CASE_COLUMN_NAMES for name in names}
        explicit_id = identity_column(self.table.fields, "observation_id")
        keys = [next((recognized[k] for k in names if recognized[k] is not None), None) for names in CASE_COLUMN_NAMES]
        if not keys[0]:
            identifiers = [f["name"] for f in self.table.schema
                           if f["kind"] == "identifier" and f["name"] not in keys[1:]]
            # A padded score can look like an identifier. Prefer a named ID or
            # integer index before falling back to the first inferred identifier.
            keys[0] = next((f for f in identifiers if is_identifier_column(f)), identifiers[0] if identifiers else None)
        # Bind the displayed identity to reviews and bookmarks. Recomputing
        # legacy aliases with the same fields prevents redirects from older
        # hashes that omitted an inferred participant.
        declared = [c for c in keys if c]
        self.former_path_keys = {}
        anchors, claims = observation_keys(self.table, declared, root=self.root,
                                          former_path_keys=self.former_path_keys)
        self.observation_anchors = anchors
        claim_counts = Counter(claims)
        anchor_counts = Counter(anchors)
        self.colliding_anchors = {anchor for anchor, n in anchor_counts.items() if n > 1}
        prior_anchors, _ = observation_keys(self.table, declared, previous=True, legacy_whitespace=True)
        prior_counts = Counter(prior_anchors)
        trimmed_anchors, _ = observation_keys(self.table, declared, root=self.root, legacy_whitespace=True)
        self.row_keys = bookmark_keys(anchors, self.table.rows)
        self.namespace = digest((str(self.config), str(self.root)))
        previous = Path(path).resolve()
        self.previous_namespace = digest((str(previous), str(Path(root).resolve() if root is not None else previous.parent)))
        self.assets, self.tasks, self.cases = {}, {}, {}
        self.path_bindings = defaultdict(set)
        self.shared_columns, self.warnings = self.table.fields, []
        path_fields = [f["name"] for f in self.table.schema if f["kind"] == "path"]
        get_path = lru_cache(maxsize=None)(lambda value: image_path(self.root, value))
        # Retain the former IDs as aliases where a saved review can be attributed
        # to one observation. The original key/path hash alone cannot distinguish
        # multiple observations that share the same image.
        entries = []
        for i, row in enumerate(self.table.rows):
            paths = {col: p for col in path_fields if (p := get_path(row[col]))}
            if not paths:
                continue
            for col, path in paths.items():
                self.path_bindings[path].add(self.root / row[col])
            key = tuple(row[col] if col else "" for col in keys)
            legacy_key = tuple(value.strip() for value in key)
            signature = digest((legacy_key, {c: row[c] for c in path_fields if row[c].strip()}))
            # A path or identity formerly interpreted differently is a new observation.
            # An older decision must not be attached to a newly resolved image.
            same_legacy_inputs = (anchors[i] == trimmed_anchors[i] and all(
                get_path(row[col]) == get_path(row[col].strip()) for col in path_fields))
            entries.append((i, key, signature, paths, same_legacy_inputs))
        signatures = Counter(e[2] for e in entries)
        keys_seen = Counter(e[1] for e in entries)
        copies = Counter()
        self.legacy_aliases = {}
        self.path_aliases = {}
        self.ambiguous_review_ids = set()
        ambiguous_rows = 0
        self.links = [(None, None)] * len(self.table.rows)
        for i, key, signature, paths, same_legacy_inputs in entries:
            row = self.table.rows[i]
            snapshot = digest((signature, row))
            copies[snapshot] += 1
            salted = digest((snapshot, copies[snapshot]))
            row_key = anchors[i][:24]
            prior = prior_anchors[i][:24]
            figures, volumes = {}, {}
            for col, p in paths.items():
                (figures if str(p).lower().endswith(FIGURE_SUFFIXES) else volumes)[col] = self.register_asset(p)
            label = " / ".join(filter(None, key))
            if not label or keys_seen[key] > 1:
                label = f"{label} · Row {i + 1}" if label else f"Row {i + 1}"
            shown_key = (key[0] or f"Row {i + 1}", *key[1:])

            item = dict(key=shown_key, meta=row, label=label, table_row=i + 1)
            if claim_counts[claims[i]] > 1:
                ambiguous_rows += 1
                names = [f"Volume · {col}" for col in volumes]
                if figures:
                    names.append("Review images")
                held_keys = (signature, salted, prior)
                if anchor_counts[anchors[i]] > 1:
                    held_keys += (row_key,)
                for name in names:
                    self.ambiguous_review_ids.update(digest((name, key))[:24] for key in held_keys)
                self.links[i] = (None, next(iter(figures.values()), None))
                continue
            legacy = (signature, salted) if signatures[signature] == 1 else (None, salted)
            # The oldest observation-ID key did not encode its participants or
            # files. It cannot establish which acquisition the decision meant.
            previous = (prior,) if (not explicit_id or not row[explicit_id].strip()) and prior_counts[prior_anchors[i]] == 1 else ()
            aliases = legacy + previous if same_legacy_inputs else ()
            primary = None
            for col, asset in volumes.items():
                name = f"Volume · {col}"
                case_id = self.add_case(item, row_key, name, "mri", {"underlay": asset}, {"underlay_name": col})
                self.add_legacy_aliases(name, case_id, signature, aliases)
                primary = primary or case_id
            if figures:
                assets = {f"figure_{path_fields.index(col) + 1}": asset for col, asset in figures.items()}
                options = {role + "_name": col for role, col in zip(assets, figures)}
                case_id = self.add_case(item, row_key, "Review images", "figure", assets, options)
                self.add_legacy_aliases("Review images", case_id, signature, aliases)
                primary = primary or case_id
            self.links[i] = (primary, next(iter(figures.values()), None))

        profiles = {field["name"]:field for field in self.table.schema}
        for task in self.tasks.values():
            task["field_sources"] = profiles

        if ambiguous_rows:
            self.warnings.append(
                f"{ambiguous_rows} image rows share an observation identity. "
                "Add a unique observation_id for each row to review them separately."
            )

    def bindings_changed(self, paths=None):
        bindings = self.path_bindings if paths is None else paths
        for path in bindings:
            for original in self.path_bindings.get(path, ()):
                try:
                    if original.resolve() != path:
                        return True
                except (OSError, RuntimeError, ValueError):
                    return True
        return False

    def retire_colliding_anchors(self, retired):
        """Rows may still be inspected after a previously observed collision."""
        if not retired:
            return
        self.row_keys = bookmark_keys(self.observation_anchors, self.table.rows, retired)
        blocked = {i for i, key in enumerate(self.observation_anchors) if key in retired}
        for index in blocked:
            _, preview = self.links[index]
            self.links[index] = (None, preview)
        removed = set()
        for task in self.tasks.values():
            keep = []
            for item in task["cases"]:
                if item["table_row"] - 1 in blocked:
                    removed.add(item["id"])
                    self.cases.pop(item["id"])
                else:
                    keep.append(item)
            task["cases"] = keep
        for alias, case_id in tuple(self.legacy_aliases.items()):
            if case_id in removed:
                self.legacy_aliases.pop(alias)
                self.ambiguous_review_ids.add(alias)
        self.ambiguous_review_ids.update(removed)
        past_collisions = sum(1 for i in blocked if self.observation_anchors[i] not in self.colliding_anchors)
        if past_collisions:
            self.warnings.append(
                f"{past_collisions} rows previously shared an observation identity. "
                "Add a unique observation_id to review them."
            )

    @cached_property
    def review_revision(self):
        # Identical case sets may be reviewed concurrently. Changes in what can
        # receive a rating supersede the old process for this source.
        manifest = sorted((case_id, sorted(item["assets"].items()))
                          for case_id, (_, item) in self.cases.items())
        # A viewer using the older table-wide slots must not keep writing
        # alongside one using observation-specific figure revisions.
        return digest(("table figures", manifest) if "Review images" in self.tasks else manifest)

    def add_legacy_aliases(self, name, case_id, base, aliases):
        for old in aliases:
            if old is None:
                self.ambiguous_review_ids.add(digest((name, base))[:24])
            else:
                old_id = digest((name, old))[:24]
                if old_id != case_id:
                    self.legacy_aliases[old_id] = case_id

    def add_case(self, row, row_key, name, kind, assets, options):
        if name not in self.tasks:
            self.tasks[name] = dict(name=name, kind=kind, scope="case", options={}, settings={},
                                    cases=[], plots=[], display_columns=self.table.fields)
        task = self.tasks[name]
        task["options"].update(options)
        case_id = digest((name, row_key))[:24]
        if old := self.former_path_keys.get(row["table_row"] - 1):
            old_id = digest((name, old[:24]))[:24]
            self.path_aliases[old_id] = case_id
            self.legacy_aliases[old_id] = case_id
        item = dict(row, id=case_id, assets=assets)
        task["cases"].append(item)
        self.cases[case_id] = (task, item)
        return case_id


def workspace_key(catalog):
    return digest((str(getattr(catalog, "owner", catalog.config)), str(catalog.root), str(catalog.review_state)))[:24]


def required_review_role(task, paths):
    if task["kind"] == "figure":
        figures = task.get("paths", paths)
        return min(figures, key=lambda role: int(role.partition("_")[2]), default=None)
    if task.get("images"):
        options = task["options"]
        return (options.get("default_underlay") or
                next(iter(options.get("default_overlays", [])), task["images"][0]["id"]))
    return "output" if "underlay" not in paths and "output" in paths else "underlay"


def workspace_tables(catalog):
    """Prefer a task's own metadata, then dataset metadata at its declared key."""
    if isinstance(catalog, TableCatalog):
        return {}
    sources = {}
    for name, task in catalog.tasks.items():
        spec = catalog.table_specs.get(name + ".metadata") or catalog.table_specs.get("metadata")
        if spec and (task["scope"] == "case" or task["kind"] == "group"):
            sources[name] = spec
    return sources


def legacy_table_key(spec):
    return Path(spec["file"]), tuple(spec.get(field + "_column") for field in IDS)


def group_table_choices(catalog, sources):
    """A preset can represent its own case task, never a different task."""
    def priority(name):
        task = catalog.tasks[name]
        return task["kind"] != "group", not task["cases"]

    presets, represented = {}, set()
    choices = []
    aliases = {}
    for name in sorted(sources, key=priority):
        task = catalog.tasks[name]
        key = legacy_table_key(sources[name])
        if task["kind"] == "group":
            presets.setdefault((key, task["options"]["case_task"]), name)
        aliases[name] = presets.get((key, name), name)
        # Expose declared task tables individually. One workspace-wide
        # inherited CSV can serve dozens of tasks without filling the menu.
        if aliases[name] == name and (name + ".metadata" in catalog.table_specs or key not in represented):
            choices.append(name)
            represented.add(key)
    return choices, aliases


class GroupExplorer:
    def __init__(self, catalog, name=None, *, generated=None, source_path=None, plan=None):
        self.catalog = catalog
        self.defaults = {}
        self.generated_revision = None
        self.field_sources = {}
        self.observations = None
        self.linked_cases = None
        self.summary = {}
        self._queue_inputs = ()
        self._bindings = {}
        if plan:
            # Identically named measurements can refer to different roles or
            # files. Bind the recipe even before the user clicks Calculate.
            task = plan.task
            inputs = {role: (task["paths"].get(role), task.get("references", {}).get(role))
                      for role in plan.roles}
            self._bindings["measurement"] = (task["name"], {m["name"]: m for m in plan.specs},
                                             inputs, plan.columns)
        if source := getattr(catalog, "named_tables", {}).get(name):
            self.name = name
            self._bindings["join"] = (source.dimensions, source.columns, sorted(source.tasks))
            observations = self.observations = ObservationTable(catalog, source, plan, generated)
            self.table = observations.table
            self.field_sources = observations.field_sources
            self.row_keys = observations.keys
            self.linked_cases = observations.cases
            self.links = [(cases[0] if len(cases) == 1 else None, None) for cases in observations.cases]
            self.defaults = observations.defaults
            self.summary = dict(row_unit=source.unit, match_summary=catalog.metadata_matches[name],
                                participant_count=len({row[source.columns[0]] for row in self.table.rows
                                                       if row[source.columns[0]].strip()}))
            if generated:
                self.generated_revision = generated["revision"]
            return
        if generated is not None:
            self.name = name
            rows = generated["rows"]
            self.table = GroupTable(source_path, table=(generated["fields"], [row["values"] for row in rows]))
            self.links = [(row["case_id"], None) for row in rows]
            self.row_keys = [digest(("generated-case", row["case_id"]))[:24] for row in rows]
            self.defaults = {"metrics":generated["preferred_fields"], "metric_help":generated["metric_help"]}
            if plan:
                self.field_sources = {alias: plan.task["field_sources"][field]
                                      for field, alias in plan.metadata_columns.items()}
                self.table.inherit_fields(self.field_sources)
                self.summary = dict(row_unit="scan", participant_count=len(
                    {item["key"][0] for item in plan.task["cases"] if item["key"][0]}))
                details = {alias: plan.task.get("metadata_details", {}).get(field, {"source": "Metadata"})
                           for field, alias in plan.metadata_columns.items()}
                for field in plan.columns.values():
                    details[field] = {**plan.help.get(field, {}), "source": "Generated"}
                self.defaults.update(provenance(details))
            self.generated_revision = generated["revision"]
            # These columns have known semantics, even if an entire cohort has
            # an empty metric, a binary value or a constant measurement.
            for field in self.table.schema:
                if field["name"] in IDS:
                    field["kind"] = "identifier"
                elif field["name"] in generated["numeric_fields"]:
                    field["kind"] = "metric"
            self.table.numeric_fields = list(dict.fromkeys([
                *self.table.numeric_fields, *generated["numeric_fields"]]))
            return
        if isinstance(catalog, TableCatalog):
            self.table = catalog.table
            self.name = catalog.config.name
            self.links = catalog.links
            self.row_keys = catalog.row_keys
            if len(catalog.tasks) > 1:
                # Keep the primary case_id for existing API clients. Queues,
                # bookmarks and input checks need every task on the row,
                # including figures and volumes beyond the first column.
                self.linked_cases = [[] for _ in self.table.rows]
                for case_id, (_, item) in catalog.cases.items():
                    self.linked_cases[item["table_row"] - 1].append(case_id)
                self.summary["shared_tasks"] = list(catalog.tasks)
            return
        sources = workspace_tables(catalog)
        spec = sources[name]
        self.table = GroupTable(catalog.root / spec["file"])
        self.name = name
        # A direct request for a task represented by a preset must have the
        # same defaults and links as the menu entry it displays.
        _, aliases = group_table_choices(catalog, sources)
        task = catalog.tasks[aliases[name]]
        if task["kind"] == "group":
            # An explicit case_task restricts the preset to that task.
            target_names = [task["options"]["case_task"]]
        else:
            table_key = legacy_table_key(spec)
            target_names = [other for other, source in sources.items()
                            if catalog.tasks[other]["scope"] == "case" and legacy_table_key(source) == table_key]
        columns = [(i, spec[key + "_column"]) for i, key in enumerate(IDS) if key + "_column" in spec]
        self._bindings["join"] = (columns, sorted(target_names))
        if any(c not in self.table.fields for _, c in columns):
            raise ValueError("Configured identifier column missing from the table")
        key_fields = {col for _, col in columns}
        for field in self.table.schema:
            if field["name"] in key_fields:
                field["kind"] = "identifier"
        anchors, _ = observation_keys(self.table, key_fields, root=catalog.root)
        self.row_keys = bookmark_keys(anchors, self.table.rows)
        options = task["options"]
        self.defaults["metrics"] = [options[plot] for plot in task["plots"]]
        labels, metric_help = {}, {}
        for plot in task["plots"]:
            column = options[plot]
            if label := options.get(f"{plot}_name"):
                labels.setdefault(column, label)
            help_fields = {key: options[f"{plot}_{key}"] for key in ("unit", "description") if f"{plot}_{key}" in options}
            if help_fields:
                metric_help.setdefault(column, help_fields)
        if labels:
            self.defaults["metric_labels"] = labels
        if metric_help:
            self.defaults["metric_help"] = metric_help
        if "group_by" in task["options"]:
            group_by = task["options"]["group_by"]
            if group_by not in self.table.fields:
                raise ValueError(f"Grouping column missing from the table: {group_by}")
            self.defaults["group_by"] = group_by
        row_keys = [tuple(row[c] for _, c in columns) for row in self.table.rows]
        frequency = Counter(row_keys)
        targets = defaultdict(list)
        for target_name in target_names:
            for item in catalog.tasks[target_name]["cases"]:
                targets[tuple(item["key"][i] for i, _ in columns)].append(item)
        # A single task can still have several runs per unique metadata row.
        if len(target_names) > 1 or any(len(targets.get(key, ())) > 1 and all(key) and frequency[key] == 1
                                        for key in row_keys):
            self.linked_cases = []
            self.summary["shared_tasks"] = target_names
        self.links = []
        for key in row_keys:
            hits = targets.get(key, ()) if all(key) and frequency[key] == 1 else ()
            if self.linked_cases is not None:
                self.linked_cases.append([item["id"] for item in hits])
            # A unique match in a different task still requires a deliberate
            # choice. Clicking a missing mask must not silently open raw MRI.
            if len(hits) == 1 and (len(target_names) == 1 or catalog.cases[hits[0]["id"]][0] is task):
                item = hits[0]
                preview = next((a for a in item["assets"].values()
                                if str(catalog.assets[a]).lower().endswith(FIGURE_SUFFIXES)), None)
                self.links.append((item["id"], preview))
            else:
                self.links.append((None, None))

    @cached_property
    def case_assets(self):
        if self.linked_cases is not None:
            ids = (cid for cases in self.linked_cases for cid in cases)
        else:
            ids = (cid for cid, _ in self.links if cid)
        return {cid: self.catalog.cases[cid][1]["assets"] for cid in ids}

    @cached_property
    def _row_revision(self):
        # PCA returns positional row indices. Hash the parsed data so another
        # server's ordering cannot be applied to this browser's table.
        # The required image can change even when every file stays in place.
        # Use the same role as review saves and the cache-independent table key.
        required = {cid: required_review_role(self.catalog.cases[cid][0], assets)
                    for cid, assets in self.case_assets.items()}
        signature = (self.snapshot_key, self.table.fields, self.table.rows, self.links, self.case_assets, required)
        if self.linked_cases is not None:
            signature += (self.linked_cases, self.row_keys)
        if self.observations is not None:
            signature += (self.observations.status,)
        if self.generated_revision is not None:
            signature += (self.generated_revision,)
        return digest(signature)

    @cached_property
    def table_key(self):
        # Bookmarks replay a selection on new rows. They must never apply it
        # to a different join or metric just because the header still matches.
        return digest((self.snapshot_key, self._bindings))[:24] if self._bindings else self.snapshot_key

    @cached_property
    def snapshot_key(self):
        # Preserve the on-disk format for queues with an exact row/scan snapshot.
        # Relocating the calculation cache does not make a new QC table.
        source = "generated" if self.generated_revision and not self.observations else str(self.table.path.resolve())
        key = (workspace_key(self.catalog), source, self.name)
        # An alias can outlive its original source in a saved chart URL.
        # Bind multi-source filters to the files, join keys and raw fields.
        if self.field_sources and (not self.observations or
                                   any(v["source"] != self.name for v in self.field_sources.values())):
            bindings = {k:(v["source"], v["file"], v["keys"], v["column"])
                        for k, v in self.field_sources.items()}
            key += (bindings,)
        # A single imported table can also displace a generated field.
        # Preserve existing queue keys when no generated names collide.
        if self.observations and self.observations.generated_aliases:
            key += (self.observations.generated_aliases,)
        return digest(key)[:24]

    def queue_snapshot(self):
        # Case and asset IDs both survive an in-place replacement. Sample each
        # linked file once per table check, even when many runs share a reference.
        assets = {asset for roles in self.case_assets.values() for asset in roles.values()}
        stamps = {asset: image_identity(source_stamp(self.catalog.assets[asset])) for asset in assets}
        revision = digest((self._row_revision, stamps))[:24]
        # Keep the previous snapshot for a second tab still on an unchanged
        # scan. A cold or evicted snapshot requires a fresh full-table check.
        if not self._queue_inputs or self._queue_inputs[0][0] != revision:
            self._queue_inputs = ((revision, stamps), *self._queue_inputs[:1])
        return revision, stamps

    @property
    def table_revision(self):
        return self.queue_snapshot()[0]

    def queued_images(self, key, revision, entries):
        """Validate the exact links, including secondary cases on shared rows."""
        if key != self.table_key:
            return None
        selected = defaultdict(set)
        for entry in entries:
            row = entry["row"]
            if row >= len(self.row_keys) or entry["key"] != self.row_keys[row]:
                return None
            selected[row].add(entry["id"])
        for row, ids in selected.items():
            links = self.linked_cases[row] if self.linked_cases is not None else (self.links[row][0],)
            if not ids.issubset(links) or any(self.catalog.cases[cid][0]["scope"] != "case" for cid in ids):
                return None
        current, stamps = self.queue_snapshot()
        if revision != current:
            return None
        # Use the same file versions for membership and the associated decisions.
        return {cid: {role: stamps[asset] for role, asset in self.case_assets[cid].items()}
                for cid in (entry["id"] for entry in entries)}

    def current_queue_case(self, case_id, revision):
        if case_id not in self.case_assets or self.catalog.cases[case_id][0]["scope"] != "case":
            return False
        # Next/Previous and review saves only need to recheck this scan.
        for saved, stamps in self._queue_inputs:
            if saved == revision:
                return all(image_identity(source_stamp(self.catalog.assets[asset])) == stamps[asset]
                           for asset in self.case_assets[case_id].values())
        return revision == self.table_revision

    @property
    def payload(self):
        return {**self._payload, "table_revision": self.table_revision}

    @cached_property
    def _payload(self):
        rows = []
        for values, (case_id, preview), key in zip(self.table.rows, self.links, self.row_keys, strict=True):
            url = f"/api/assets/{preview}/{quote(self.catalog.assets[preview].name, safe='')}" if preview else None
            reviewable = bool(case_id and self.catalog.cases[case_id][0]["scope"] == "case")
            rows.append(dict(values=values, case_id=case_id, preview=url, row_key=key, reviewable=reviewable))
            if self.linked_cases is not None:
                index = len(rows) - 1
                rows[-1]["cases"] = [describe_case(self.catalog, cid) for cid in self.linked_cases[index]]
                if self.observations is not None:
                    rows[-1]["match_status"] = self.observations.status[index]
            elif self.generated_revision:
                rows[-1]["cases"] = [describe_case(self.catalog, case_id)]
        workspace = not isinstance(self.catalog, TableCatalog)
        scope = workspace_key(self.catalog)
        comma_fields = set(self.table.comma_decimal_fields)
        comma_fields.update(self.table.comma_decimal_candidates.intersection(self.defaults.get("metrics", ())))
        return dict(name=self.name, fields=self.table.schema, numeric_fields=self.table.numeric_fields,
                    missing_cells=sorted(MISSING_CELLS),
                    comma_decimal_fields=[field for field in self.table.fields if field in comma_fields],
                    rows=rows, defaults=self.defaults, workspace=workspace,
                    workspace_key=scope, table_key=self.table_key,
                    source_file=str(self.table.path), config_file=str(self.catalog.config) if workspace else None,
                    review_messages=self.catalog.warnings if not workspace else [], **self.summary)
