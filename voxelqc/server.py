import csv
import hashlib
import io
import json
import os
import re
import sqlite3
from collections import defaultdict
from contextlib import closing, contextmanager
from functools import lru_cache, wraps
from pathlib import Path
from urllib.parse import urlencode
from uuid import uuid4
from xml.etree import ElementTree

import nibabel
import numpy as np
from flask import Flask, Response, abort, jsonify, make_response, redirect, render_template, request, send_file, url_for
from PIL import Image
from werkzeug.exceptions import HTTPException

from .catalog import Catalog, digest, resolve_path, source_stamp
from .config import mosaic
from .group_table import MISSING_CELLS, spreadsheet_row
from .group_workspace import (GroupExplorer, TableCatalog, group_table_choices, required_review_role, workspace_key,
                              workspace_tables)
from .imaging import (Cache, geometry, header, image_identity, image_values, named_geometry, series_frame, settings_for,
                      png_ok, validate_layer_settings, validate_payload, version, wide_integer)
from .metric_jobs import MetricJobs
from .pipeline_flags import workspace_flags
from .ratings import rating_export_columns, rating_export_values
from .ratings import apply_rating_updates
from .review_evidence import INTERACTIVE_GRID_PAGE_SIZE, validate_evidence
from .state import (create_review_versions, mark_reviewed_tasks, remember_review_identities,
                    remember_workspace_tasks, review_generation, review_store_id, save_review_version)
from .timeline import load_timeline


REVIEW_SELECT = """SELECT r.id,r.status,r.reason,r.notes,e.evidence,q.ratings FROM reviews r
                   LEFT JOIN review_evidence e USING(dataset,id)
                   LEFT JOIN review_ratings q USING(dataset,id) WHERE r.dataset=?"""
REVIEW_NOTE_LIMIT = 12_000
SCAN_CHANGED = "The scan inputs changed. Reload this case to review the current images."


def review_coverage(task):
    roles = set()
    found = 0
    for item in task["cases"]:
        role = required_review_role(task, item["assets"])
        if role is not None:
            roles.add(role)
            found += role in item["assets"]
    if not roles and (role := required_review_role(task, task.get("paths", {}))) is not None:
        roles.add(role)
    return {"required_roles": sorted(roles), "discovered": found}


def table_figure_revision(identities):
    # Figure numbers label columns across the whole table. An unrelated row
    # can turn an empty column into a path, shifting every later display slot.
    ordered = sorted(identities, key=lambda role: int(role.partition("_")[2]))
    return digest(("table figures", [identities[role] for role in ordered]))


def review_source(task, paths):
    identities = {role: image_identity(source_stamp(path)) for role, path in paths.items()}
    return review_revision(task, identities)


def review_revision(task, identities):
    if task["kind"] == "figure" and "paths" not in task:
        revision = table_figure_revision(identities)
        stable, original = task.get("legacy_figure_revision", (None, None))
        return original if revision == stable else revision
    return digest((required_review_role(task, identities), sorted(identities.items())))


def valid_queue_entries(entries):
    if not isinstance(entries, list) or not entries:
        return False
    seen = set()
    for item in entries:
        if (not isinstance(item, dict) or item.keys() != {"id", "key", "row"}
                or type(item["row"]) is not int or item["row"] < 0
                or not all(isinstance(item[k], str) and re.fullmatch("[0-9a-f]{24}", item[k]) for k in ("id", "key"))
                or item["id"] in seen):
            return False
        seen.add(item["id"])
    return True


def preserve_table_figure_revisions(con, catalog, versioned):
    """Retain an exact legacy revision, including its retry receipts, across slot changes."""
    # Pin the original match once. Other historical layouts must stay archived
    # even if a reviewer later clears the decision or removes a column.
    aliases = {case: (stable, original) for case, stable, original in con.execute(
        "SELECT id,stable,original FROM table_figure_revisions WHERE dataset=?", (catalog.namespace,))}
    for case_id in versioned.intersection(catalog.cases) - aliases.keys():
        task, item = catalog.cases[case_id]
        if task["kind"] != "figure":
            continue
        assets = item["assets"]
        identities = {role: image_identity(source_stamp(catalog.assets[asset])) for role, asset in assets.items()}
        original = digest((required_review_role(task, assets), sorted(identities.items())))
        matched = con.execute("SELECT 1 FROM review_versions WHERE dataset=? AND id=? AND revision=?",
                              (catalog.namespace, case_id, original)).fetchone()
        # An unknown prior layout is history, even if its slot numbers later
        # come back. Remember the non-match before accepting a new decision.
        aliases[case_id] = (table_figure_revision(identities), original) if matched else (None, None)
        con.execute("INSERT INTO table_figure_revisions VALUES(?,?,?,?)",
                    (catalog.namespace, case_id, *aliases[case_id]))
    for case_id in aliases.keys() & catalog.cases.keys():
        if aliases[case_id][0] is not None:
            task, item = catalog.cases[case_id]
            catalog.cases[case_id] = ({**task, "legacy_figure_revision": aliases[case_id]}, item)


def migrate_reference_reviews(con, catalog, recorded):
    """Upgrade old local stamps only while the original inputs are still verifiable."""
    for case_id in set(recorded).intersection(catalog.cases):
        task, item = catalog.cases[case_id]
        if not task.get("references"):
            continue
        paths = {role: catalog.assets[asset] for role, asset in item["assets"].items()}
        stamps = {role: source_stamp(path) for role, path in paths.items()}
        target = required_review_role(task, paths)
        old = digest((target, sorted(stamps.items())))
        row = con.execute("SELECT record FROM review_versions WHERE dataset=? AND id=? AND revision=?",
                          (catalog.namespace, case_id, old)).fetchone()
        if not row:
            continue
        identities = {role: image_identity(stamp) for role, stamp in stamps.items()}
        if any(identity[0] == "unavailable reference" for identity in identities.values()):
            continue
        new = digest((target, sorted(identities.items())))
        if new == old:
            continue
        record = json.loads(row[0])
        sources = (record.get("evidence") or {}).get("sources") or {}
        for role in sources.keys() & task["references"].keys():
            for transform in (None, "centered coordinates", "canonical affine"):
                if sources[role] == digest((stamps[role], transform) if transform else stamps[role]):
                    sources[role] = digest((identities[role], transform) if transform else identities[role])
                    break
        con.execute("""UPDATE OR IGNORE review_versions SET revision=?, record=?
                       WHERE dataset=? AND id=? AND revision=?""",
                    (new, json.dumps(record, sort_keys=True), catalog.namespace, case_id, old))


@lru_cache(maxsize=64)
def check_review_image(stamp):
    path = Path(stamp[0])
    if path.suffix.lower() == ".svg":
        try:
            if ElementTree.parse(path).getroot().tag.split("}")[-1] != "svg":
                raise ValueError("Invalid SVG image")
        except (ElementTree.ParseError, LookupError) as exc:
            raise ValueError("Invalid SVG image") from exc
    else:
        if path.suffix.lower() == ".png":
            if not png_ok(path):
                raise ValueError("Incomplete, invalid or oversized PNG image")
        else:
            with Image.open(path) as image:
                image.verify()
        with Image.open(path) as image:
            image.load()


@lru_cache(maxsize=64)
def check_review_volume(stamp, frame):
    path = Path(stamp[0])
    info = header(stamp, allow_series=True)
    validate_payload(stamp)
    if not 1 <= frame <= info["frames"]:
        raise ValueError("The reviewed frame is outside the image series")
    proxy = mosaic.load_volume(path).dataobj
    if proxy.dtype.kind != "f" and not (wide_integer(proxy.dtype) and proxy.dtype.itemsize == 8) and (
            proxy.slope, proxy.inter) == (1, 0):
        return
    with np.errstate(over="ignore", invalid="ignore"):
        image = mosaic.load_volume(path)
        values = image_values(image, frame - 1 if info["frames"] > 1 else None)
    if not np.isfinite(values).any():
        raise ValueError("The required review image contains no finite voxels at this frame")


def review_record(status="Unreviewed", reason="", notes="", evidence=None, ratings=None):
    result = dict(status=status, reason=reason, notes=notes)
    if evidence is not None:
        result["evidence"] = json.loads(evidence)
    if ratings is not None:
        result["ratings"] = json.loads(ratings)
    return result


def migrate_table_reviews(con, catalog):
    """Move only attributable legacy reviews. Keep held records for recovery."""
    con.execute("""CREATE TABLE IF NOT EXISTS held_table_reviews
                (dataset TEXT, id TEXT, status TEXT, reason TEXT, notes TEXT)""")
    namespace = catalog.namespace
    con.execute("""CREATE TABLE IF NOT EXISTS table_review_collisions
                (dataset TEXT, kind TEXT, key TEXT, PRIMARY KEY(dataset,kind,key))""")
    con.executemany("INSERT OR IGNORE INTO table_review_collisions VALUES(?,?,?)",
                    ((namespace, "observation", key) for key in catalog.colliding_anchors))
    retired = {row[0] for row in con.execute(
        "SELECT key FROM table_review_collisions WHERE dataset=? AND kind='observation'", (namespace,))}
    migrated = {catalog.observation_anchors[i] for i, old in catalog.former_path_keys.items() if old in retired}
    con.executemany("INSERT OR IGNORE INTO table_review_collisions VALUES(?,?,?)",
                    ((namespace, "observation", key) for key in migrated))
    retired.update(migrated)
    catalog.retire_colliding_anchors(retired)
    con.executemany("INSERT OR IGNORE INTO table_review_collisions VALUES(?,?,?)",
                    ((namespace, "case", key) for key in catalog.ambiguous_review_ids))
    retired_cases = {row[0] for row in con.execute(
        "SELECT key FROM table_review_collisions WHERE dataset=? AND kind='case'", (namespace,))}
    con.execute("""CREATE TABLE IF NOT EXISTS table_review_sources
                (dataset TEXT PRIMARY KEY, revision TEXT, generation INTEGER)""")
    con.execute("""INSERT INTO table_review_sources VALUES(?,?,1)
                ON CONFLICT(dataset) DO UPDATE SET revision=excluded.revision, generation=generation+1
                WHERE revision != excluded.revision""", (namespace, catalog.review_revision))
    catalog.review_generation, = con.execute(
        "SELECT generation FROM table_review_sources WHERE dataset=?", (namespace,)).fetchone()
    records = {row[0]: row[1:] for row in con.execute(
        REVIEW_SELECT, (namespace,))}
    held = {row[0] for row in con.execute(
        "SELECT id FROM held_table_reviews WHERE dataset=?", (namespace,))}
    withheld = retired_cases & records.keys()
    candidates = defaultdict(list)
    for old, current in catalog.legacy_aliases.items():
        if old in records and old not in held and old not in withheld:
            candidates[current].append(old)

    for current, aliases in candidates.items():
        decisions = {records[old] for old in aliases}
        if current in records:
            decisions.add(records[current])
        if len(decisions) != 1:
            withheld.update(aliases)
            continue
        if current not in records:
            first = aliases.pop()
            con.execute("UPDATE reviews SET id=? WHERE dataset=? AND id=?", (current, namespace, first))
            con.execute("UPDATE review_evidence SET id=? WHERE dataset=? AND id=?", (current, namespace, first))
            records[current] = records.pop(first)
        for old in aliases:
            con.execute("DELETE FROM reviews WHERE dataset=? AND id=?", (namespace, old))
            con.execute("DELETE FROM review_evidence WHERE dataset=? AND id=?", (namespace, old))
            records.pop(old)

    for old in withheld:
        con.execute("INSERT INTO held_table_reviews VALUES(?,?,?,?,?)", (namespace, old, *records.pop(old)[:3]))
        con.execute("""INSERT OR REPLACE INTO held_review_evidence SELECT * FROM review_evidence
                       WHERE dataset=? AND id=?""", (namespace, old))
        con.execute("DELETE FROM review_evidence WHERE dataset=? AND id=?", (namespace, old))
        con.execute("DELETE FROM reviews WHERE dataset=? AND id=?", (namespace, old))
    for old in held | retired_cases | withheld:
        catalog.legacy_aliases.pop(old, None)
    held_count, = con.execute("SELECT COUNT(*) FROM held_table_reviews WHERE dataset=?", (namespace,)).fetchone()
    con.execute("""CREATE TABLE IF NOT EXISTS table_figure_revisions
                (dataset TEXT, id TEXT, stable TEXT, original TEXT, PRIMARY KEY(dataset,id))""")
    versioned = {row[0] for row in con.execute("SELECT DISTINCT id FROM review_versions WHERE dataset=?", (namespace,))}
    # A formerly unnormalized "scan" path is safe to migrate only if the
    # canonical case has no prior decisions (including a deliberate clear).
    # Keep all source revisions so a replaced image still needs a new review.
    for old in versioned & catalog.path_aliases.keys():
        current = catalog.path_aliases[old]
        if old not in catalog.legacy_aliases or current not in catalog.cases or current in versioned:
            continue
        if con.execute("SELECT 1 FROM review_case_identities WHERE dataset=? AND id=?",
                       (namespace, current)).fetchone():
            continue
        for table in ("review_versions", "review_case_identities", "table_figure_revisions", "table_review_labels"):
            con.execute(f"UPDATE {table} SET id=? WHERE dataset=? AND id=?", (current, namespace, old))
        versioned.remove(old)
        versioned.add(current)
    preserve_table_figure_revisions(con, catalog, versioned)
    # Backfill only versioned IDs that still have a unique current match.
    # Unattributed legacy records must remain unknown.
    remember_review_identities(con, namespace, catalog.cases, versioned)
    unmatched = len((records.keys() | versioned) - catalog.cases.keys()) + held_count
    if unmatched:
        catalog.warnings.append(
            f"{unmatched} saved table review(s) could not be matched to a current case. "
            "The review database retains them. Check that the original observations still exist."
        )


def review_owner(con, catalog):
    """Bind immutable Slurm stages to one logical owner under the launch lock.

    Keep the existing owner path when upgrading so that table keys, queue
    fingerprints and scale history are unchanged. Never use this alias to
    read files or check the active stage for changes.
    """
    path, state = catalog.config, catalog.review_state
    if (state.name != "state" or path.parent != state.parent / "configs"
            or state.parent.parent.name != "workspaces" or not re.fullmatch(r"[0-9a-f]{64}\.yaml", path.name)):
        return path
    con.execute("CREATE TABLE IF NOT EXISTS remote_owner (id INTEGER PRIMARY KEY, config TEXT NOT NULL)")
    row = con.execute("SELECT config FROM remote_owner WHERE id=1").fetchone()
    if row:
        return Path(row[0])
    # Only an unambiguous old queue can be adopted. Preserve divergent
    # records for recovery, without silently picking a stale selection.
    stages = {Path(p) for p, in con.execute("SELECT DISTINCT config FROM workspace_task_names")
              if Path(p).parent == path.parent}
    scopes = {key for key, in con.execute("SELECT workspace FROM saved_review_queues")}
    queued = [p for p in stages if digest((str(p), str(catalog.root), str(state)))[:24] in scopes]
    if len(queued) > 1:
        catalog.warnings.append("Multiple older remote queues found. Start a new selection to continue.")
        owner = path.parent / "workspace.yaml"
    else:
        owner = queued[0] if queued else min(stages, default=path)
    con.execute("INSERT INTO remote_owner VALUES(1,?)", (str(owner),))
    return owner


def create_app(config, root, state, cache_dir, *, progress=None):
    standalone = Path(config).suffix.lower() in {".csv", ".tsv"}
    catalog = TableCatalog(config, root) if standalone else Catalog(config, root, progress=progress)
    return create_catalog_app(catalog, state, cache_dir)


def create_catalog_app(catalog, state, cache_dir, *, task_names=None):
    standalone = isinstance(catalog, TableCatalog)
    pipeline_flags, has_flag_lists = workspace_flags(catalog)
    source_message = ("The source table changed. Restart VoxelQC to review the current rows." if standalone else
                      "The workspace, metadata, inventory or flag list changed. Restart VoxelQC to review the current inputs.")

    def sources_changed():
        return any(source_stamp(path) != stamp for path, stamp in catalog.source_stamps.items())

    if sources_changed() or (standalone and catalog.bindings_changed()):
        raise ValueError(source_message)
    # Bind a tab to the QC information it was shown, even if the port,
    # workspace and scan revision are reused by a new worker. Remote launches
    # may restage identical YAML under a different filename. Hash those bytes,
    # and reuse the existing stamps for large tables, inventories and flags.
    stamps = dict(catalog.source_stamps)
    configuration = None
    if not standalone:
        stamps.pop(catalog.config)
        configuration = hashlib.sha256(catalog.config.read_bytes()).hexdigest()
    snapshot = digest((configuration, sorted(stamps.values())))
    sources = workspace_tables(catalog)
    table_choices, table_aliases = group_table_choices(catalog, sources)
    named_tables = getattr(catalog, "named_tables", {})
    cache_dir = resolve_path(cache_dir)
    metrics = MetricJobs(catalog, cache_dir)
    # Put the scan-level measurements next to the original visit table.
    choices = list(named_tables)
    for task, name in metrics.by_task.items():
        if name not in choices:
            adjacent = [choices.index(t.name) for t in named_tables.values() if t.tasks == [task]]
            if adjacent:
                choices.insert(max(adjacent) + 1, name)
    table_choices = list(dict.fromkeys([*choices, *table_choices, *metrics.plans]))
    all_tables = list(dict.fromkeys([*named_tables, *sources, *metrics.plans]))
    for name, generated in metrics.by_task.items():
        table_aliases.setdefault(name, generated)
    for table in sorted(named_tables.values(), key=lambda t: -len(t.dimensions)):
        for task in table.tasks:
            table_aliases.setdefault(task, table.name)
    sources.update({name: table.spec for name, table in named_tables.items()})
    # A port can be reused for the same scans with a different review store.
    # Resolve once so the database and the browser both follow the same root.
    state = resolve_path(state)
    catalog.review_state = state
    table_paths = {name: catalog.root / spec["file"] for name, spec in sources.items()}
    if standalone:
        table_paths[None] = catalog.config
    table_stamps = {name: catalog.source_stamps[path] for name, path in table_paths.items()}

    @lru_cache(maxsize=4)
    def explorer(name):
        assert_current_source()
        result = GroupExplorer(catalog, name, plan=metrics.plans.get(name))
        assert_current_source()
        return result

    cache = Cache(cache_dir)
    state.mkdir(parents=True, exist_ok=True)
    db = state / "reviews.sqlite"
    with closing(sqlite3.connect(db, timeout=10)) as con:
        database_file = db.stat()
        # Concurrent launches share this state directory. Lock before
        # inspecting the schema so each upgrade and its backfill run once.
        con.execute("BEGIN IMMEDIATE")
        con.execute("""CREATE TABLE IF NOT EXISTS reviews
                    (dataset TEXT, id TEXT, status TEXT, reason TEXT, notes TEXT,
                     PRIMARY KEY(dataset,id))""")
        for table in ("review_evidence", "held_review_evidence"):
            con.execute(f"""CREATE TABLE IF NOT EXISTS {table}
                         (dataset TEXT, id TEXT, evidence TEXT NOT NULL, PRIMARY KEY(dataset,id))""")
        con.execute("""CREATE TABLE IF NOT EXISTS review_ratings
                    (dataset TEXT, id TEXT, ratings TEXT NOT NULL, PRIMARY KEY(dataset,id))""")
        create_review_versions(con)
        previous = getattr(catalog, "previous_namespace", catalog.namespace)
        if previous != catalog.namespace and con.execute(
                "SELECT 1 FROM reviews WHERE dataset=? UNION ALL SELECT 1 FROM review_versions WHERE dataset=? LIMIT 1",
                (previous, previous)).fetchone():
            catalog.warnings.append("A prior history exists under the requested spelling. "
                                    "It remains separate. Verify the review history before continuing.")
        catalog.owner = review_owner(con, catalog)
        scope = workspace_key(catalog)
        if standalone:
            migrate_table_reviews(con, catalog)
        else:
            # Backfill known identities for reviews saved by earlier versions.
            recorded = [row[0] for row in con.execute(
                "SELECT id FROM review_versions WHERE dataset=? UNION SELECT id FROM reviews WHERE dataset=?",
                (catalog.namespace, catalog.namespace))]
            remember_review_identities(con, catalog.namespace, catalog.cases, recorded)
            migrate_reference_reviews(con, catalog, recorded)
            remember_workspace_tasks(con, catalog, recorded, task_names)
            from .builder_options import remember_criterion_definitions
            remember_criterion_definitions(con, catalog)
            con.execute("""CREATE TABLE IF NOT EXISTS workspace_review_sources
                        (workspace TEXT PRIMARY KEY, revision TEXT, generation INTEGER)""")
            # Concurrent Slurm workers have immutable YAML copies. The older
            # worker cannot observe changed scales or metadata bindings by
            # checking its own files, even though both share review storage.
            cases = sorted((id, sorted(item["assets"].items()))
                           for id, (task, item) in catalog.cases.items() if task["scope"] == "case")
            manifest_revision = digest((snapshot, cases))
            con.execute("""INSERT INTO workspace_review_sources VALUES(?,?,1)
                        ON CONFLICT(workspace) DO UPDATE SET revision=excluded.revision, generation=generation+1
                        WHERE revision != excluded.revision""", (scope, manifest_revision))
            generation, = con.execute("SELECT generation FROM workspace_review_sources WHERE workspace=?", (scope,)).fetchone()
        # A backup carries the same store ID but occupies another file. A
        # freshly created database can reuse the inode but has a new ID. Bind
        # browser decisions to both, without changing durable queue keys or
        # retiring a worker on another mount of the same shared storage.
        snapshot = digest((snapshot, review_store_id(con), database_file.st_ino))
        if sources_changed() or (standalone and catalog.bindings_changed()):
            raise ValueError(source_message)
        con.commit()
    app = Flask(__name__)
    app.config.update(TRUSTED_HOSTS=["127.0.0.1", "localhost", "[::1]"], MAX_CONTENT_LENGTH=65536)

    def check_review_database():
        # Normal saves change the file's timestamps. A replaced database can
        # have all the same workspace keys, but a different review history.
        try:
            if os.path.samestat(database_file, db.stat()):
                return
        except FileNotFoundError:
            pass
        abort(409, "The review database was moved or replaced. Restart VoxelQC before continuing.")

    @contextmanager
    def review_connection(timeout=5):
        check_review_database()
        # Never recreate a missing database in an active session.
        with closing(sqlite3.connect(db.as_uri() + "?mode=rw", uri=True, timeout=timeout)) as con:
            check_review_database()
            yield con
        # A writer can wait for a reader while the path is replaced. Check
        # after commit and close, before confirming a save or returning data.
        check_review_database()

    app.extensions.update(catalog=catalog, render_cache=cache, metric_jobs=metrics,
                          check_review_database=check_review_database)

    def assert_current_source():
        if sources_changed():
            abort(409, source_message)

    def assert_current_bindings(paths=None):
        if standalone and catalog.bindings_changed(paths):
            abort(409, "An image path in the source table now resolves to another file. Restart VoxelQC.")

    def current_queue_case(task_name, revision, case_id):
        if task_name in metrics.plans:
            _, result = metrics.inspect(task_name)
            if result is not None:
                return generated_explorer(task_name, result).current_queue_case(case_id, revision)
        if task_name not in table_stamps or source_stamp(table_paths[task_name]) != table_stamps[task_name]:
            return False
        return explorer(task_name).current_queue_case(case_id, revision)

    def assert_current_table(con):
        # Restoring a backup in place can keep both the original file and
        # store ID. Check the tab's last observation inside the transaction.
        seen = request.headers.get("X-VoxelQC-Review-Generation")
        if seen is not None:
            if not (len(seen) <= 19 and seen.isascii() and seen.isdecimal()):
                abort(400, "Invalid review generation.")
            if review_generation(con, catalog.namespace) < int(seen):
                abort(409, "The review history was rolled back. Reload this workspace before continuing.")
        if standalone:
            result = con.execute("SELECT generation FROM table_review_sources WHERE dataset=?",
                                 (catalog.namespace,)).fetchone()
            if result != (catalog.review_generation,):
                abort(409, "The table's review cases have changed in another running viewer. Reopen this workspace.")
        else:
            result = con.execute("SELECT generation FROM workspace_review_sources WHERE workspace=?", (scope,)).fetchone()
            if result != (generation,):
                abort(409, "The review cases changed in another running viewer. Restart this workspace.")

    def reviews(require_current=False):
        with review_connection() as con:
            if require_current:
                assert_current_source()
            con.execute("BEGIN")
            assert_current_table(con)
            records = con.execute("SELECT id,revision,record FROM review_versions WHERE dataset=?",
                                  (catalog.namespace,))
            by_case = {}
            output = {}
            for id, revision, record in records:
                if id not in catalog.cases:
                    continue
                if id not in by_case:
                    by_case[id] = review_source(*case(id))
                if by_case[id] == revision:
                    output[id] = json.loads(record)
            if require_current:
                assert_current_source()
                if any(review_source(*case(id)) != revision for id, revision in by_case.items()):
                    abort(409, "Review inputs changed while reading the reviews. Reopen the case workspace.")
            return output

    def has_review_history(saved):
        with review_connection() as con:
            dataset = (catalog.namespace,)
            if standalone and con.execute("SELECT 1 FROM held_table_reviews WHERE dataset=? LIMIT 1", dataset).fetchone():
                return True
            if con.execute("SELECT 1 FROM reviews WHERE dataset=? LIMIT 1", dataset).fetchone():
                return True
            count, = con.execute("SELECT COUNT(*) FROM review_versions WHERE dataset=?", dataset).fetchone()
            return count > len(saved)

    def case(id):
        if id not in catalog.cases:
            abort(404)
        task, item = catalog.cases[id]
        paths = {role: catalog.assets[a] for role, a in item["assets"].items()}
        assert_current_bindings(paths.values())
        return task, paths

    def checked_scan(handler):
        """Return image data only for one consistent set of case inputs."""
        @wraps(handler)
        def handle(id, **kwargs):
            task, paths = case(id)
            revision = review_source(task, paths)
            expected = request.headers.get("X-VoxelQC-Review-Revision")
            if expected is not None and expected != revision:
                abort(409, SCAN_CHANGED)
            response = None
            try:
                response = handler(id, task, paths, **kwargs)
            finally:
                try:
                    assert_current_source()
                    assert_current_bindings(paths.values())
                    if revision != review_source(task, paths):
                        abort(409, SCAN_CHANGED)
                except Exception:
                    if isinstance(response, Response):
                        response.close()
                    raise
            return response
        return handle

    def timeline_revisions(task, item, roles):
        revisions = {}
        for role in roles:
            spec = task.get("timelines", {}).get(role)
            if spec is None:
                continue
            try:
                source = catalog.timeline_source(task, item, role)
                if source is not None:
                    revisions[role] = digest((version(source), spec))
            except (OSError, ValueError):
                # Missing or ambiguous traces cannot support new evidence.
                continue
        return revisions

    @app.errorhandler(Exception)
    def error(exc):
        if isinstance(exc, HTTPException):
            return jsonify(error=exc.description), exc.code
        if isinstance(exc, (ValueError, OSError, EOFError, nibabel.filebasedimages.ImageFileError)):
            return jsonify(error=str(exc)), 422
        app.logger.exception("Workspace error")
        return jsonify(error="Unexpected workspace error"), 500

    @app.before_request
    def verify_workspace():
        if not request.path.startswith("/api/"):
            return
        bootstrap = (request.path in {"/api/workspace", "/api/group/table"} and
                     request.headers.get("X-VoxelQC-Bootstrap") == "1")
        browser_tab = (request.headers.get("Sec-Fetch-Site") == "same-origin" or
                       (request.referrer or "").startswith(request.host_url))
        palette = request.path.startswith("/api/palette/")
        supplied = request.headers.get("X-VoxelQC-Workspace", request.args.get("workspace_key"))
        if supplied is not None:
            if supplied != scope:
                abort(409, "This tab belongs to a different workspace. Reopen the current workspace.")
        elif browser_tab and not bootstrap and not palette:
            abort(409, "This tab needs to be refreshed. Reopen the current workspace.")
        if (instance := app.config.get("WORKSPACE_INSTANCE")) is not None:
            supplied_instance = request.headers.get("X-VoxelQC-Workspace-Instance", request.args.get("workspace_instance"))
            if supplied_instance != instance and (supplied_instance is not None or browser_tab and not bootstrap and not palette):
                abort(409, "The workspace was edited or reopened. Reload this page to use the current configuration.")
        supplied_snapshot = request.headers.get("X-VoxelQC-Source-Snapshot")
        if (supplied_snapshot is not None or browser_tab and request.endpoint == "review") and supplied_snapshot != snapshot:
            abort(409, "The workspace or QC data changed. Reload this page before reviewing the current inputs.")
        if not palette:
            assert_current_source()
        if request.path in {"/api/workspace", "/api/group/table", "/api/group/pca", "/api/group/queue",
                            "/api/export.csv", "/api/review-history.csv"}:
            assert_current_bindings()

    @app.after_request
    def headers(resp):
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        resp.headers["Cache-Control"] = "private, no-store" if request.endpoint == "saved_queue" else "private, no-cache"
        resp.headers["Content-Security-Policy"] = ("sandbox; default-src 'none'" if resp.mimetype == "image/svg+xml"
            else "default-src 'self'; img-src 'self' blob: data:; style-src 'self' 'unsafe-inline'; "
                 "connect-src 'self' blob: data:; worker-src 'self' blob:; object-src 'none'; frame-ancestors 'none'")
        return resp

    def unavailable_case(message):
        accepts = request.accept_mimetypes.best_match(["application/json", "text/html"])
        body = render_template("case-unavailable.html", message=message) if accepts == "text/html" else jsonify(error=message)
        response = make_response(body, 404)
        response.vary.add("Accept")
        return response

    @app.get("/")
    def index():
        task_name = request.args.get("review_task")
        if standalone and "case" not in request.args and task_name is None:
            return app.send_static_file("group.html")
        case_id = request.args.get("case")
        if instance := request.args.get("workspace_instance"):
            if instance != app.config.get("WORKSPACE_INSTANCE"):
                return unavailable_case("The workspace was edited or reopened. Reopen Group QC to select a current case.")
        if (case_id is not None or task_name is not None) and request.args.get("workspace_key", scope) != scope:
            return unavailable_case("This case bookmark belongs to a different workspace")
        if task_name is not None:
            if task_name not in catalog.tasks or catalog.tasks[task_name]["kind"] == "group":
                return unavailable_case("This task is unavailable in the current workspace")
            if "anchor_case" in request.args and request.args["anchor_case"] not in catalog.cases:
                return unavailable_case("This case is unavailable in the current workspace")
        if case_id is not None and case_id not in catalog.cases:
            replacement = catalog.legacy_aliases.get(case_id) if standalone else None
            if replacement is None:
                return unavailable_case("This case is unavailable in the current workspace")
            query = request.args.copy()
            query["case"] = replacement
            return redirect(url_for("index") + "?" + urlencode(list(query.items(multi=True))))
        if case_id is not None and ("metric_task" in request.args or "metric_revision" in request.args):
            metric_task = request.args.get("metric_task")
            status = metrics.inspect(metric_task)[0] if metric_task in metrics.plans else {}
            if status.get("state") != "ready" or status.get("revision") != request.args.get("metric_revision"):
                return unavailable_case("The generated QC table changed. Reopen Group QC and use the current measurements")
            # Verify the incoming chart link once. Ordinary case bookmarks and
            # later independent reviews have their own input-version checks.
            query = request.args.copy()
            query.pop("metric_task", None)
            query.pop("metric_revision", None)
            return redirect(url_for("index") + "?" + urlencode(list(query.items(multi=True))))
        revision = request.args.get("queue_revision")
        if case_id is not None and "review_queue" in request.args and revision is not None:
            queue_task = request.args.get("queue_task")
            if not current_queue_case(queue_task or None, revision, case_id):
                return unavailable_case("The data table changed. Reopen Group QC to build a new review queue.")
        return app.send_static_file("index.html")

    @app.get("/group")
    def group():
        if not standalone and not request.args.get("task"):
            # A bookmark to /group opens the first explicitly configured cohort.
            # A workspace with case metadata alone can still explore that table.
            name = next((n for n in sources if n not in named_tables and catalog.tasks[n]["kind"] == "group"),
                        next(iter(all_tables), None))
            if name is None:
                return redirect(url_for("index"))
            query = request.args.copy()
            query["task"] = name
            return redirect(url_for("group") + "?" + urlencode(list(query.items(multi=True))))
        return app.send_static_file("group.html")

    def table_explorer(name):
        if standalone and not name:
            return explorer(None)
        if name in metrics.plans:
            assert_current_source()
            _, result = metrics.inspect(name)
            if result is None:
                return explorer(name) if name in named_tables else None
            return generated_explorer(name, result)
        return explorer(name) if name in sources else None

    def selected_table():
        name = request.args.get("task")
        source = table_explorer(name)
        if source is not None:
            return source
        if name in metrics.plans:
            abort(409, "Compute the QC metrics and reload the table.")
        abort(404, "Choose a task with a metadata table")

    generated_view = None

    def generated_explorer(name, result):
        # inspect() validates the current inputs first. Reuse the view and its
        # queue snapshots only for the same cached measurement file.
        nonlocal generated_view
        cached = generated_view
        if cached is not None and cached[0] is result:
            return cached[1]
        plan = metrics.plans[name]
        source = GroupExplorer(catalog, name, generated=result, source_path=plan.path, plan=plan)
        generated_view = (result, source)
        return source

    @app.get("/api/group/table")
    def group_table():
        name = request.args.get("task")
        instance = app.config.get("WORKSPACE_INSTANCE")
        if name in metrics.plans:
            assert_current_source()
            status, result = metrics.inspect(name)
            common = dict(table_choices=table_choices, active_table=name, generated=status, workspace_instance=instance)
            if result is None:
                if name in named_tables:
                    return jsonify(**explorer(name).payload, **common)
                return jsonify(name=name, workspace=True, workspace_key=scope,
                               config_file=str(catalog.config), **common), 202
            return jsonify(**generated_explorer(name, result).payload, **common)
        table = selected_table().payload
        if standalone:
            table["review_history_available"] = has_review_history(reviews())
        assert_current_source()
        assert_current_bindings()
        active = table["name"] if name in named_tables else table_aliases.get(table["name"], table["name"])
        return jsonify(**table, table_choices=table_choices, active_table=active, workspace_instance=instance)

    @app.post("/api/metrics/job")
    def metric_job():
        assert_current_source()
        data = request.get_json()
        if not isinstance(data, dict) or not isinstance(data.get("task"), str) or data["task"] not in metrics.plans:
            abort(404, "Choose a task with configured QC metrics")
        name = data["task"]
        if data.get("action") == "start":
            try:
                return jsonify(metrics.start(name))
            except ValueError as exc:
                abort(409, str(exc))
        if data.get("action") == "cancel":
            return jsonify(metrics.cancel(name))
        abort(400, "Choose start or cancel")

    @app.get("/api/metrics/status")
    def metric_status():
        assert_current_source()
        name = request.args.get("task")
        if name not in metrics.plans:
            abort(404, "Choose a task with configured QC metrics")
        return jsonify(metrics.inspect(name)[0])

    @app.get("/api/metrics/case/<id>")
    def case_metrics(id):
        assert_current_source()
        if id not in catalog.cases:
            abort(404)
        task, item = catalog.cases[id]
        if task["name"] not in metrics.by_task:
            abort(404, "No QC metrics are configured for this case")
        _, paths = case(id)
        result = metrics.case_values(task, item)
        return jsonify(**result, review_revision=review_source(task, paths))

    def generated_result():
        assert_current_source()
        name = request.args.get("task")
        if name not in metrics.plans:
            abort(404, "Choose a task with configured QC metrics")
        _, result = metrics.inspect(name)
        if result is None or (request.args.get("revision") is not None and request.args["revision"] != result["revision"]):
            abort(409, "Current QC metrics are unavailable. Compute them in Group QC.")
        explorer = generated_explorer(name, result)
        if explorer.observations:
            return explorer.observations.export(result)
        return {**result, "field_sources":explorer.field_sources}

    @app.get("/api/metrics/export.csv")
    def metric_export():
        result = generated_result()
        return Response(metrics.export_csv(result), mimetype="text/csv",
                        headers={"Content-Disposition":"attachment; filename=voxelqc_metrics.csv"})

    @app.get("/api/metrics/provenance.json")
    def metric_provenance():
        return jsonify(generated_result()), 200, {
            "Content-Disposition":"attachment; filename=voxelqc_metrics_provenance.json"}

    @app.get("/api/group/pca")
    def group_pca():
        source = selected_table()
        revision = request.args.get("table_revision")
        if revision is not None and revision != source.table_revision:
            abort(409, "The data table changed. Reload Group QC before running PCA.")
        try:
            return jsonify(source.table.pca(request.args.getlist("column")))
        except ValueError as exc:
            abort(400, str(exc))

    @app.get("/api/group/queue")
    def group_queue():
        table = selected_table().payload
        assert_current_source()
        assert_current_bindings()
        if (request.args.get("table_key") != table["table_key"] or
                request.args.get("table_revision") != table["table_revision"]):
            abort(409, "The data table changed. Reload Group QC before using the queue.")
        if request.args.get("reviews") == "1":
            return jsonify(reviews=reviews(require_current=True))
        return jsonify({})

    @app.route("/api/group/saved-queue", methods=["GET", "POST", "DELETE"])
    def saved_queue():
        # This endpoint never bootstraps a tab. Require its current workspace
        # even when the browser omits the Referer and Sec-Fetch-Site headers.
        if (request.headers.get("X-VoxelQC-Workspace") != scope or
                request.headers.get("X-VoxelQC-Workspace-Instance") != app.config.get("WORKSPACE_INSTANCE")):
            abort(409, "Reload the workspace before using a saved queue.")
        starting = request.method == "POST"
        if starting or request.method == "DELETE":
            if starting:
                # Bound the request by the actual workspace, including queues
                # too large for a single review's request limit.
                request.max_content_length = max(app.config["MAX_CONTENT_LENGTH"], 1024 + 128 * len(catalog.cases))
            try:
                body = request.get_json()
            except RecursionError:
                abort(400, "Invalid review queue request.")
            if not isinstance(body, dict):
                abort(400, "Invalid review queue request.")
        with review_connection(timeout=10) as con, con:
            if request.method == "DELETE":
                if not isinstance(body.get("token"), str) or not body["token"].isascii() or not body["token"]:
                    abort(400, "Specify which saved queue to forget.")
                con.execute("BEGIN IMMEDIATE")
                assert_current_table(con)
                deleted = con.execute("DELETE FROM saved_review_queues WHERE workspace=? AND token=?",
                                      (scope, body["token"]))
                if not deleted.rowcount:
                    abort(409, "The saved queue has changed. Refresh before clearing it.")
                return jsonify(queue=None)

            if starting:
                if (not valid_queue_entries(body.get("entries"))
                        or not isinstance(body.get("unreviewed_only", False), bool)
                        or not all(isinstance(body.get(k), str) for k in ("table_key", "table_revision"))):
                    abort(400, "Invalid review queue. Select unique cases from a single table.")
                token, task = str(uuid4()), request.args.get("task", "")
                key, revision, entries = body["table_key"], body["table_revision"], body["entries"]
            else:
                saved = con.execute("""SELECT token,task,table_key,table_revision,entries,fingerprint
                                       FROM saved_review_queues WHERE workspace=?""", (scope,)).fetchone()
                if not saved:
                    return jsonify(queue=None)
                token, task, key, revision, raw, fingerprint = saved
                try:
                    entries = json.loads(raw)
                except (ValueError, RecursionError):
                    entries = None

            # Build the initial snapshot outside the database lock.
            source = table_explorer(task)
            images = None
            if source is not None and (starting or valid_queue_entries(entries)):
                # Only a stored queue with a matching full fingerprint can
                # resume under the old key. Never accept it on a new selection.
                legacy = not starting and key == source.snapshot_key
                images = source.queued_images(source.table_key if legacy else key, revision, entries)
            versions = {cid: review_revision(catalog.cases[cid][0], roles) for cid, roles in (images or {}).items()}
            current = digest((task, key, revision, entries, versions)) if versions else None
            con.execute("BEGIN IMMEDIATE" if starting else "BEGIN")
            assert_current_table(con)
            if not starting and con.execute("SELECT token FROM saved_review_queues WHERE workspace=?",
                                            (scope,)).fetchone() != (token,):
                abort(409, "The saved queue changed. Refresh to see the latest queue.")
            name = task or catalog.config.name
            statuses = {}
            if current and (starting or current == fingerprint):
                for cid, version_id in versions.items():
                    record = versioned_review(con, cid, version_id)
                    if record:
                        statuses[cid] = {"status": record["status"]}
                # A scan can be replaced, or a measurement job can finish,
                # while we wait for another reviewer and read their decisions.
                latest = table_explorer(task)
                if latest is None or latest.table_revision != revision:
                    current = None
            else:
                current = None
            assert_current_source()
            assert_current_bindings()
            if current is None:
                if starting:
                    abort(409, "The data table or linked scans changed. Reload Group QC before starting a queue.")
                return jsonify(queue={"token": token, "name": name, "stale": True})

            if starting:
                if body.get("unreviewed_only") and any(r["status"] != "Unreviewed" for r in statuses.values()):
                    abort(422, "Some selected scans were just reviewed. Refresh the decisions and try again.")
                con.execute("""INSERT OR REPLACE INTO saved_review_queues VALUES(?,?,?,?,?,?,?)""",
                            (scope, token, task, key, revision, json.dumps(entries), current))
            return jsonify(queue={"token": token, "name": name, "task": task, "table_key": source.table_key,
                                  "table_revision": revision, "entries": entries, "reviews": statuses})

    @app.get("/api/workspace")
    def workspace():
        assert_current_source()
        coverage = {name: review_coverage(task) for name, task in catalog.tasks.items() if task["scope"] == "case"}
        manifest = metrics.manifest(catalog.manifest())
        saved = reviews()
        history_available = has_review_history(saved)
        assert_current_source()
        assert_current_bindings()
        return jsonify(**manifest, group_tables=all_tables, group_table_for_task=table_aliases,
                       missing_cells=sorted(MISSING_CELLS),
                       generated_metric_tables=metrics.by_task, review_coverage=coverage,
                       pipeline_flags=pipeline_flags, interactive_grid_page_size=INTERACTIVE_GRID_PAGE_SIZE,
                       workspace_key=scope, workspace_instance=app.config.get("WORKSPACE_INSTANCE"),
                       source_snapshot=snapshot,
                       review_history_available=history_available,
                       standalone_table=standalone, reviews=saved, review_note_limit=REVIEW_NOTE_LIMIT,
                       config_file=str(catalog.config), dataset_root=str(catalog.root), colormaps=list(mosaic.matplotlib.colormaps))

    @app.get("/api/geometry/<id>")
    @checked_scan
    def geom(id, task, paths):
        revision = review_source(task, paths)
        result = named_geometry(paths) if task.get("images") else geometry(paths)
        result["review_revision"] = revision
        result["asset_revisions"] = {role:digest(source_stamp(path)) for role, path in paths.items()}
        if request.args.get("timeline_revisions") == "1":
            result["timeline_revisions"] = timeline_revisions(task, catalog.cases[id][1], result["headers"])
        return jsonify(result)

    @app.get("/api/timeline/<id>/<role>")
    @checked_scan
    def timeline(id, task, paths, role):
        spec = task.get("timelines", {}).get(role)
        if not spec or role not in paths:
            abort(404, "No timeline is configured for this image")
        source = catalog.timeline_source(task, catalog.cases[id][1], role)
        if source is None:
            detail = "Timeline file is missing for this exact case"
            if catalog.inventory is not None:
                detail += ". If you have added it, update the file inventory and restart VoxelQC."
            abort(404, detail)
        stamp = version(source)
        image = header(version(paths[role]), allow_series=True)
        data = load_timeline(source, spec, image)
        if stamp != version(source):
            abort(409, "Timeline changed while reading it. Try again.")
        return jsonify(**data, revision=digest((stamp, spec)))

    @app.get("/api/assets/<asset>/<name>")
    def asset_file(asset, name):
        path = catalog.assets.get(asset)
        if not path:
            abort(404)
        assert_current_bindings([path])
        expected = request.headers.get("X-VoxelQC-Source-Revision")
        case_id = request.headers.get("X-VoxelQC-Case")
        figure_role = request.headers.get("X-VoxelQC-Supporting-Figure")
        if figure_role is not None and case_id is None:
            abort(400, "A supporting figure request needs its case identifier.")
        if case_id is not None:
            task, paths = case(case_id)
            case_revision = review_source(task, paths)
            supplied = request.headers.get("X-VoxelQC-Review-Revision")
            if figure_role is not None:
                item = catalog.cases[case_id][1]
                if item.get("figures", {}).get(figure_role) != asset:
                    abort(409, "The supporting figure does not belong to this case.")
                if supplied is not None and supplied != case_revision:
                    abort(409, SCAN_CHANGED)
            elif path not in paths.values() or supplied != case_revision:
                abort(409, SCAN_CHANGED)
        stamp = source_stamp(path)
        if expected is not None and expected != digest(stamp):
            abort(409, SCAN_CHANGED)
        if len(stamp) != 5:
            abort(422, f"The image file is unavailable: {path.name}")
        etag = digest(stamp)
        # Buffer one requested image (4D volumes load via the frame API) so
        # the bytes and ETag describe the same revision, even during a write.
        try:
            if path.name.lower().endswith((".nii", ".nii.gz")):
                validate_payload(stamp)
            contents = b"" if request.if_none_match.contains_weak(etag) else path.read_bytes()
        finally:
            assert_current_source()
            assert_current_bindings([path])
            if source_stamp(path) != stamp:
                abort(409, SCAN_CHANGED)
            if case_id is not None and case_revision != review_source(task, paths):
                abort(409, SCAN_CHANGED)
        return send_file(io.BytesIO(contents), download_name=path.name, conditional=bool(request.if_none_match), etag=etag,
                         last_modified=max(stamp[2], stamp[3]) / 1e9,
                         mimetype="application/octet-stream" if str(path).endswith((".nii.gz", ".nii")) else None)

    @app.get("/api/volume/<id>/masked.nii.gz")
    @checked_scan
    def masked(id, task, paths):
        if "overlay" not in paths or "mask" not in paths:
            abort(404)
        return send_file(cache.masked_volume(paths["overlay"], paths["mask"]), mimetype="application/octet-stream")

    @app.get("/api/volume/<id>/<role>.nii.gz")
    @checked_scan
    def nifti_volume(id, task, paths, role):
        if role not in {"underlay", "overlay", "mask"} or role not in paths or not header(version(paths[role]))["interactive_nifti"]:
            abort(404)
        return send_file(cache.nifti_volume(paths[role]), mimetype="application/octet-stream")

    @app.get("/api/volume/<id>/<role>/frame/<int:index>.nii")
    @checked_scan
    def volume_frame(id, task, paths, role, index):
        layer = "overlay" if role == "masked" else role
        if layer not in {"underlay", "overlay"} or layer not in paths or (role == "masked" and "mask" not in paths):
            abort(404)
        frame = series_frame(paths[layer], index, mask=paths["mask"] if role == "masked" else None,
                             interactive=True)
        return Response(frame.to_bytes(), mimetype="application/octet-stream")

    @app.get("/api/volume/<id>/<role>/voxel/<int:x>/<int:y>/<int:z>")
    @checked_scan
    def voxel_trace(id, task, paths, role, x, y, z):
        layer = "overlay" if role == "masked" else role
        if layer not in {"underlay", "overlay"} or layer not in paths or (role == "masked" and "mask" not in paths):
            abort(404)
        return jsonify(cache.voxel_trace(paths[layer], (x, y, z), paths["mask"] if role == "masked" else None))

    def named_image(task, paths, layer):
        if not task.get("images") or layer not in paths:
            abort(404)
        return paths[layer]

    @app.get("/api/volume/<id>/image/<layer>.nii.gz")
    @checked_scan
    def named_nifti_volume(id, task, paths, layer):
        path = named_image(task, paths, layer)
        if not header(version(path))["interactive_nifti"]:
            abort(404)
        return send_file(cache.nifti_volume(path), mimetype="application/octet-stream")

    @app.get("/api/volume/<id>/image/<layer>/frame/<int:index>.nii")
    @checked_scan
    def named_volume_frame(id, task, paths, layer, index):
        frame = series_frame(named_image(task, paths, layer), index, interactive=True)
        return Response(frame.to_bytes(), mimetype="application/octet-stream")

    @app.get("/api/volume/<id>/image/<layer>/voxel/<int:x>/<int:y>/<int:z>")
    @checked_scan
    def named_voxel_trace(id, task, paths, layer, x, y, z):
        return jsonify(cache.voxel_trace(named_image(task, paths, layer), (x, y, z)))

    @app.get("/api/palette/<name>")
    def palette(name):
        mosaic.validate_colormap(name, "palette")
        rgb = mosaic.matplotlib.colormaps[name](np.linspace(0, 1, 256), bytes=True)
        return jsonify(**{k: rgb[:, i].tolist() for i, k in enumerate("RGBA")}, I=list(range(256)))

    @app.post("/api/settings/<id>")
    def validate_settings(id):
        task, _ = case(id)
        changes = request.get_json()
        if task["kind"] != "mri" or not isinstance(changes, dict):
            abort(400)
        if task.get("images") and set(changes) == {"settings", "layers"}:
            if not isinstance(changes["settings"], dict):
                abort(400)
            return jsonify(settings=settings_for(task, changes["settings"]),
                           layers=validate_layer_settings(task, changes["layers"]))
        return jsonify(settings_for(task, changes))

    @app.get("/api/mosaic/<id>/<mode>.png")
    @checked_scan
    def mosaic_image(id, task, paths, mode):
        changes = json.loads(request.args.get("settings", "{}"))
        if not isinstance(changes, dict) or task["kind"] != "mri":
            abort(400)
        columns = request.args.get("columns", type=int)
        if "columns" in request.args and (columns is None or not 2 <= columns <= 10):
            abort(400, "Mosaic columns must be an integer from 2 to 10")
        if task.get("images"):
            layers = json.loads(request.args.get("layers", "[]"))
            frames = json.loads(request.args.get("frames", "{}"))
            layer_settings = json.loads(request.args.get("layer_settings", "{}"))
            reference = request.args.get("reference")
            if (mode not in {"underlay", "overlay", "combined"} or not isinstance(layers, list) or
                    not layers or (mode == "combined") != (len(layers) > 1) or
                    not all(isinstance(layer, str) and layer in paths for layer in layers)):
                abort(400, "Choose the images for this Mosaic view")
            ordered_ids = [image["id"] for image in task["images"] if image["id"] in layers[1:]]
            if layers[1:] != ordered_ids or layers[0] in ordered_ids:
                abort(400, "Overlay IDs must be unique and follow the task's image order")
            if not isinstance(frames, dict) or not all(
                    type(frame) is int and frame > 0 and (key in layers or key == reference)
                    for key, frame in frames.items()):
                abort(400, "Mosaic frame numbers must be positive integers for the displayed images")
            path, result = cache.named_mosaic(paths, task, layers[0], layers[1:], changes, layer_settings,
                                              columns=columns, frames=frames, paired_reference=reference,
                                              overlay_pane=mode == "overlay" or request.args.get("base_overlay") == "1")
        else:
            frames = {}
            for role in ("underlay", "overlay"):
                param = role + "_frame"
                if param in request.args:
                    frame = request.args.get(param, type=int)
                    if frame is None or frame < 1:
                        abort(400, "Mosaic frame numbers must be positive integers")
                    frames[role] = frame
            path, result = cache.mosaic(paths, task, mode, changes, request.args.get("mask", "1") == "1",
                                        catalog.config, paired=request.args.get("pair") == "1", columns=columns,
                                        frames=frames, allow_prepared=request.args.get("prepared", "1") != "0")
        stamp = version(path)
        # A replacement PNG can have the same length and mtime as the old one.
        # A date alone also cannot resolve edits within the same HTTP second.
        resp = send_file(path, mimetype="image/png", etag=digest(stamp),
                         last_modified=max(stamp[2], stamp[3]) / 1e9,
                         conditional=bool(request.if_none_match))
        resp.headers["X-VoxelQC-Cache"] = result
        if result != "prepared":
            with Image.open(path) as rendered:
                if status := rendered.info.get("VoxelQC-stack-status"):
                    resp.headers["X-VoxelQC-Stack-Status"] = status
        return resp

    def versioned_review(con, id, revision):
        stored = con.execute("SELECT record FROM review_versions WHERE dataset=? AND id=? AND revision=?",
                             (catalog.namespace, id, revision)).fetchone()
        return json.loads(stored[0]) if stored else None

    @app.get("/api/review/<id>/context")
    def review_context(id):
        assert_current_source()
        task, paths = case(id)
        if task["scope"] != "case":
            abort(400)
        revision = review_source(task, paths)
        if "queue_revision" in request.args and not current_queue_case(
                request.args.get("queue_task") or None, request.args["queue_revision"], id):
            abort(409, "The queued scan or table changed. Return to Group QC to build a new review queue.")
        with review_connection() as con:
            con.execute("BEGIN")
            assert_current_table(con)
            current = versioned_review(con, id, revision)
            sequence = review_generation(con, catalog.namespace)
            previous = con.execute("""SELECT EXISTS(SELECT 1 FROM review_versions
                                   WHERE dataset=? AND id=? AND revision!=?) OR EXISTS(
                                   SELECT 1 FROM reviews WHERE dataset=? AND id=?)""",
                                   (catalog.namespace, id, revision, catalog.namespace, id)).fetchone()[0]
        return jsonify(revision=revision, required_role=required_review_role(task, paths),
                       record=current, previous=bool(previous), generation=sequence)

    @app.get("/api/review-history.csv")
    def review_history():
        assert_current_source()
        out = io.StringIO(newline="")
        writer = csv.writer(out)
        writer.writerow(["case_id", "task", "subject", "session", "run", "input_revision", "status", "reason", "notes",
                         "evidence", "ratings"])

        def add(id, revision, status, reason, notes, evidence, ratings):
            if standalone:
                # Neither the first identity nor today's row tells us which
                # inferred subject the reviewer saw in an older table.
                identity = labels.get((id, revision), (identities.get(id, ("",))[0], "", "", ""))
            else:
                task, item = catalog.cases.get(id, ({}, {}))
                identity = identities.get(id, (task.get("name", ""), *item.get("key", ("", "", ""))))
            writer.writerow(spreadsheet_row([id, *identity,
                                             revision, status, reason, notes, evidence or "", ratings or ""]))

        with review_connection() as con:
            con.execute("BEGIN")
            assert_current_table(con)
            identities = {row[0]:row[1:] for row in con.execute(
                "SELECT id,task,subject,session,run FROM review_case_identities WHERE dataset=?", (catalog.namespace,))}
            labels = {(row[0], row[1]):row[2:] for row in con.execute(
                "SELECT id,revision,task,subject,session,run FROM table_review_labels WHERE dataset=?", (catalog.namespace,))}
            for row in con.execute(REVIEW_SELECT, (catalog.namespace,)):
                add(row[0], "Unknown", *row[1:])
            if standalone:
                for id, status, reason, notes, evidence in con.execute("""
                        SELECT h.id,h.status,h.reason,h.notes,e.evidence FROM held_table_reviews h
                        LEFT JOIN held_review_evidence e USING(dataset,id) WHERE h.dataset=?""", (catalog.namespace,)):
                    add(id, "Unknown", status, reason, notes, evidence, None)
            for id, revision, raw in con.execute("SELECT id,revision,record FROM review_versions WHERE dataset=?",
                                                (catalog.namespace,)):
                if id in catalog.cases and revision == review_source(*case(id)):
                    continue
                record = json.loads(raw)
                add(id, revision, record["status"], record["reason"], record["notes"],
                    json.dumps(record["evidence"]) if "evidence" in record else "",
                    json.dumps(record["ratings"]) if "ratings" in record else "")
        return review_csv(out, "voxelqc_review_history.csv")

    def review_csv(out, filename):
        # Older reviews may contain unpaired surrogate escapes in their JSON.
        # Make these visible in both downloads without changing the saved text.
        return Response(out.getvalue().encode("utf-8", errors="backslashreplace"), mimetype="text/csv",
                        headers={"Content-Disposition": f"attachment; filename={filename}"})

    def confirmed_review(con, record):
        response = jsonify(record)
        response.headers["X-VoxelQC-Review-Generation"] = str(review_generation(con, catalog.namespace))
        return response

    @app.post("/api/review/<id>/dismiss")
    @app.put("/api/review/<id>")
    def review(id):
        dismissing = request.method == "POST"
        task, paths = case(id)
        # Conditional writes include both the previous and proposed review.
        request.max_content_length = 2 * app.config["MAX_CONTENT_LENGTH"] + 1024
        row = request.get_json()
        if task["scope"] != "case" or not isinstance(row, dict):
            abort(400)
        operation = row.get("operation_id")
        if (dismissing or "operation_id" in row) and (
                not isinstance(operation, str) or not 1 <= len(operation) <= 128):
            abort(400, "Invalid review operation ID.")
        if "queue_revision" in row and (not isinstance(row["queue_revision"], str)
                                        or not isinstance(row.get("queue_task", ""), str)):
            abort(400, "Invalid review queue identifiers.")
        writes_review = "status" in row
        writes_ratings = "ratings" in row
        if writes_review:
            if row["status"] not in ("Passed", "Flagged", "Unreviewed"):
                abort(400)
        elif not writes_ratings or {"reason", "notes", "evidence"} & row.keys():
            abort(400)
        expected = row.get("expected", {})
        if "expected" in row and (not isinstance(expected, dict)
                                  or not isinstance(expected.get("ratings", {}), dict)):
            abort(400)
        details = {key: row[key] for key in ("reason", "notes") if key in row}
        for key, value in details.items():
            if not isinstance(value, str):
                abort(400, "Review reason and notes must be text.")
            try:
                value.encode("utf-8")
            except UnicodeEncodeError:
                abort(400, f"Review {key} must contain valid Unicode text.")
            if len(value) > REVIEW_NOTE_LIMIT:
                abort(400, f"Shorten the review {key} to {REVIEW_NOTE_LIMIT:,} characters or fewer.")
        if row.get("evidence") is not None:
            details["evidence"] = row["evidence"]
        with review_connection(timeout=10) as con, con:
            # Status-only writes retain the latest flag details under the same lock.
            con.execute("BEGIN IMMEDIATE")
            assert_current_source()
            assert_current_table(con)
            revision = review_source(task, paths)
            supplied_revision = row.get("review_revision")
            browser = (request.headers.get("Sec-Fetch-Site") == "same-origin" or
                       (request.referrer or "").startswith(request.host_url))
            binds_decision = row.get("status") == "Passed" or writes_ratings
            if (dismissing or browser or binds_decision or supplied_revision is not None) and supplied_revision != revision:
                abort(409, "The review inputs changed. Reopen the case to review the current images.")
            if "queue_revision" in row and not current_queue_case(row.get("queue_task") or None, row["queue_revision"], id):
                abort(409, "The data table changed. Reopen Group QC or leave the queue before saving.")
            current = versioned_review(con, id, revision) or review_record()
            if operation is not None:
                # The receipt and mutation commit atomically. A lost reply can
                # be retried after a restart or another reviewer clearing it.
                receipt = (catalog.namespace, operation)
                try:
                    fingerprint = digest((id, revision, row))
                except UnicodeEncodeError:
                    # A correction can echo an old unpaired surrogate in
                    # "expected". Keep existing receipts stable and distinguish
                    # that character from a literal backslash escape.
                    fingerprint = digest((id, revision, json.dumps(row, sort_keys=True)))
                previous = con.execute("SELECT fingerprint FROM review_operations WHERE dataset=? AND operation=?",
                                       receipt).fetchone()
                # Serialize Dismiss with the original PUT. If the PUT hasn't
                # committed, reserve its exact operation so a late delivery
                # cannot change the review after we report the saved state.
                dismissed = "dismissed:" + fingerprint
                if previous and previous[0] not in (fingerprint, dismissed):
                    abort(409, "This operation ID already belongs to a different review change.")
                if dismissing:
                    if not previous:
                        con.execute("INSERT INTO review_operations VALUES(?,?,?)", (*receipt, dismissed))
                    return jsonify(committed=previous == (fingerprint,), record=current, revision=revision,
                                   generation=review_generation(con, catalog.namespace))
                if previous == (dismissed,):
                    return jsonify(error="This change was dismissed.", current=current,
                                   generation=review_generation(con, catalog.namespace)), 409
                if previous:
                    return confirmed_review(con, current)
            status = row["status"] if writes_review else current["status"]
            desired = {**current, **details, "status": status}
            if "evidence" in row and row["evidence"] is None:
                desired.pop("evidence", None)
            previous_ratings = current.get("ratings", {})
            ratings = previous_ratings
            if writes_ratings:
                ratings = apply_rating_updates(task["options"].get("ratings", []), previous_ratings, row["ratings"])
                if ratings:
                    desired["ratings"] = ratings
                else:
                    desired.pop("ratings", None)
            if "expected" in row:
                # Decision changes and individual rating edits can merge independently.
                details_only = current["status"] == status == "Flagged" and "evidence" not in row and bool(details)

                def review_fields(record):
                    return {key: value for key, value in record.items()
                            if key != "ratings" and (key != "evidence" or not details_only)}

                review_conflict = writes_review and review_fields(current) not in (
                    review_fields(expected), review_fields(desired))
                expected_ratings = expected.get("ratings", {})
                rating_conflict = writes_ratings and any(
                    previous_ratings.get(key) not in (expected_ratings.get(key), ratings.get(key))
                    for key in row["ratings"])
                if review_conflict or rating_conflict:
                    return jsonify(error="This review has changed since you opened it.", current=current,
                                   generation=review_generation(con, catalog.namespace)), 409
            requires_image = (writes_review and status == "Passed" or
                              writes_ratings and any(ratings.get(key) is not None for key in row["ratings"]))
            if requires_image:
                target = paths.get(required_review_role(task, paths))
                if target is None:
                    abort(422, "The required review image is missing. Flag the case to report the problem.")
                try:
                    if task["kind"] == "figure" or target.suffix.lower() == ".png":
                        check_review_image(version(target))
                    else:
                        frame = row.get("review_frame", 1)
                        if type(frame) is not int:
                            abort(400, "The reviewed frame must be an integer.")
                        check_review_volume(version(target), frame)
                except (ValueError, OSError, EOFError, Image.DecompressionBombError,
                        nibabel.filebasedimages.ImageFileError) as exc:
                    abort(422, f"The required review image cannot be loaded. {exc}")
            evidence = desired.get("evidence")
            if evidence is not None and (evidence != current.get("evidence") or
                                         ("evidence" in row and status == "Flagged")):
                if status != "Flagged":
                    abort(400, "Only a flag can save a new view")
                figures = {role: catalog.assets[asset] for role, asset in catalog.cases[id][1].get("figures", {}).items()}
                timelines = timeline_revisions(task, catalog.cases[id][1], task.get("timelines", {}))
                validate_evidence(evidence, task, paths, figures, timelines)
            if revision != review_source(task, paths):
                abort(409, "The review inputs changed during the save. Reopen the current case.")
            assert_current_source()
            label = (task["name"], *catalog.cases[id][1]["key"]) if standalone else None
            stored = save_review_version(con, catalog.namespace, id, revision, desired, table_label=label)
            if operation is not None:
                con.execute("INSERT INTO review_operations VALUES(?,?,?)", (*receipt, fingerprint))
            if stored:
                remember_review_identities(con, catalog.namespace, catalog.cases, (id,))
                if not standalone:
                    mark_reviewed_tasks(con, catalog, (task["name"],))
            return confirmed_review(con, desired)

    @app.get("/api/export.csv")
    def export():
        records = reviews(require_current=True)
        out = io.StringIO(newline="")
        writer = csv.writer(out)
        header = ["dataset", "task", "subject", "session", "run", "status", "reason", "notes"]
        if standalone:
            header.extend(["source_table", "table_row"])
        # Spreadsheet escaping can give distinct identifiers identical text.
        header.append("case_id")
        pipeline_columns = ["pipeline_flagged", "pipeline_flags"] if has_flag_lists else []
        rating_columns = rating_export_columns(catalog.tasks.values(), records.values())
        writer.writerow(spreadsheet_row([*header, "evidence", *pipeline_columns, *rating_columns]))
        for id, (task, item) in catalog.cases.items():
            if task["scope"] == "case":
                record = records.get(id, {})
                status = record.get("status", "Unreviewed")
                details = (record["reason"], record["notes"]) if status == "Flagged" else ("", "")
                row = [catalog.root.name, task["name"], *item["key"], status, *details]
                if standalone:
                    row.extend([catalog.config.name, item["table_row"]])
                row.append(id)
                evidence = record.get("evidence") if status == "Flagged" else None
                row.append(json.dumps(evidence, sort_keys=True) if evidence else "")
                if has_flag_lists:
                    alerts = pipeline_flags.get(id, [])
                    row.extend(["true" if alerts else "false", json.dumps(alerts, ensure_ascii=False) if alerts else ""])
                row.extend(rating_export_values(record, rating_columns))
                writer.writerow(spreadsheet_row(row))
        assert_current_source()
        assert_current_bindings()
        return review_csv(out, "voxelqc_reviews.csv")
    return app
