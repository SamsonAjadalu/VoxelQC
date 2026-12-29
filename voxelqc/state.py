import json
import secrets
import stat
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory


def review_store_id(con):
    """Identify this history independently of the path and its reusable inode."""
    con.execute("""CREATE TABLE IF NOT EXISTS review_store
                (id INTEGER PRIMARY KEY CHECK(id=1), identity TEXT NOT NULL)""")
    row = con.execute("SELECT identity FROM review_store WHERE id=1").fetchone()
    if row:
        return row[0]
    identity = secrets.token_hex(16)
    con.execute("INSERT INTO review_store VALUES(1, ?)", (identity,))
    return identity


def create_review_versions(con):
    # Keep receipts even when a later clear removes the entire review.
    con.execute("""CREATE TABLE IF NOT EXISTS review_operations
                (dataset TEXT NOT NULL, operation TEXT NOT NULL, fingerprint TEXT NOT NULL,
                 PRIMARY KEY(dataset,operation)) WITHOUT ROWID""")
    con.execute("""CREATE TABLE IF NOT EXISTS review_versions
                (dataset TEXT NOT NULL, id TEXT NOT NULL, revision TEXT NOT NULL, record TEXT NOT NULL,
                 PRIMARY KEY(dataset,id,revision))""")
    # Order response snapshots independently from scan revisions. Keep the
    # counter through clears, worker restarts and lost-response retries.
    con.execute("""CREATE TABLE IF NOT EXISTS review_generations
                (dataset TEXT PRIMARY KEY, generation INTEGER NOT NULL) WITHOUT ROWID""")
    # Unlike decisions shared across a dataset, an ordered selection belongs
    # only to the exact workspace, dataset root and review state directory.
    con.execute("""CREATE TABLE IF NOT EXISTS saved_review_queues
                (workspace TEXT PRIMARY KEY, token TEXT NOT NULL, task TEXT NOT NULL,
                 table_key TEXT NOT NULL, table_revision TEXT NOT NULL, entries TEXT NOT NULL,
                 fingerprint TEXT NOT NULL) WITHOUT ROWID""")
    con.execute("""CREATE TABLE IF NOT EXISTS review_case_identities
                (dataset TEXT NOT NULL, id TEXT NOT NULL, task TEXT NOT NULL, subject TEXT NOT NULL,
                 session TEXT NOT NULL, run TEXT NOT NULL, PRIMARY KEY(dataset,id))""")
    # Standalone rows can change their display key without changing case ID.
    # Keep the historical label separate from the permanent case identity guard.
    con.execute("""CREATE TABLE IF NOT EXISTS table_review_labels
                (dataset TEXT NOT NULL, id TEXT NOT NULL, revision TEXT NOT NULL,
                 task TEXT NOT NULL, subject TEXT NOT NULL, session TEXT NOT NULL, run TEXT NOT NULL,
                 PRIMARY KEY(dataset,id,revision)) WITHOUT ROWID""")
    con.execute("""CREATE TABLE IF NOT EXISTS workspace_task_names
                (config TEXT NOT NULL, name TEXT NOT NULL, identity TEXT NOT NULL, reviewed INTEGER NOT NULL DEFAULT 0,
                 PRIMARY KEY(config,name))""")
    if "reviewed" not in {row[1] for row in con.execute("PRAGMA table_info(workspace_task_names)")}:
        con.execute("ALTER TABLE workspace_task_names ADD COLUMN reviewed INTEGER NOT NULL DEFAULT 1")
    con.execute("""CREATE TABLE IF NOT EXISTS workspace_task_datasets
                (identity TEXT NOT NULL, dataset TEXT NOT NULL, PRIMARY KEY(identity,dataset))""")


def remember_review_identities(con, dataset, cases, ids):
    """Retain a recorded case's identity after it leaves the workspace."""
    con.executemany("INSERT OR IGNORE INTO review_case_identities VALUES(?,?,?,?,?,?)",
                    ((dataset, id, cases[id][0]["name"], *cases[id][1]["key"])
                     for id in ids if id in cases))


def workspace_task_names(con, config):
    return {name:(identity, bool(reviewed)) for name, identity, reviewed in con.execute(
        "SELECT name,identity,reviewed FROM workspace_task_names WHERE config=?", (str(config),))}


def check_task_names(con, config, catalog, proposed):
    """A task may reclaim its own earlier name, but never take over another review identity."""
    names = workspace_task_names(con, config)
    for name, identity in proposed.items():
        if name in names and names[name][0] != identity and names[name][1]:
            raise ValueError(f"Task name {name!r} already belongs to another task in this workspace. Choose a different name.")
    fresh = {name for name, identity in proposed.items() if name not in names or names[name][0] != identity}
    if not fresh:
        return
    reviewed = {row[0] for row in con.execute(
        "SELECT id FROM review_versions WHERE dataset=? UNION SELECT id FROM reviews WHERE dataset=?",
        (catalog.namespace, catalog.namespace))}
    historical = {name for id, name in con.execute(
        "SELECT id,task FROM review_case_identities WHERE dataset=?", (catalog.namespace,)) if id in reviewed}
    historical.update(task["name"] for id, (task, _) in catalog.cases.items() if id in reviewed)
    if overlap := fresh & historical:
        raise ValueError(f"Task name {sorted(overlap)[0]!r} already has review history in this dataset. Choose a different name.")


def remember_workspace_tasks(con, catalog, recorded, proposed=None):
    owner = getattr(catalog, "owner", catalog.config)
    if proposed is not None:
        check_task_names(con, owner, catalog, proposed)
    names = workspace_task_names(con, owner)
    active = {name for name, task in catalog.tasks.items() if task["kind"] != "group"}
    con.executemany("""INSERT INTO workspace_task_names(config,name,identity) VALUES(?,?,?)
                       ON CONFLICT(config,name) DO UPDATE SET identity=excluded.identity WHERE reviewed=0""",
                    ((str(owner), name, (proposed or {}).get(name) or
                      (names[name][0] if name in names else secrets.token_urlsafe(18))) for name in active))
    con.executemany("DELETE FROM workspace_task_names WHERE config=? AND name=? AND reviewed=0",
                    ((str(owner), name) for name in names.keys() - active))
    # Seed existing workspaces on open and remember each root across edits and task renames.
    con.executemany("""INSERT OR IGNORE INTO workspace_task_datasets(identity,dataset)
                       SELECT identity,? FROM workspace_task_names WHERE config=? AND name=?""",
                    ((catalog.namespace, str(owner), name) for name in active))
    mark_reviewed_tasks(con, catalog, {catalog.cases[id][0]["name"] for id in recorded if id in catalog.cases})


def mark_reviewed_tasks(con, catalog, names):
    owner = getattr(catalog, "owner", catalog.config)
    con.executemany("UPDATE workspace_task_names SET reviewed=1 WHERE config=? AND name=?",
                    ((str(owner), name) for name in names))


def review_generation(con, dataset):
    row = con.execute("SELECT generation FROM review_generations WHERE dataset=?", (dataset,)).fetchone()
    return row[0] if row else 0


def save_review_version(con, dataset, case, revision, record, *, table_label=None):
    con.execute("""INSERT INTO review_generations VALUES(?,1)
                   ON CONFLICT(dataset) DO UPDATE SET generation=generation+1""", (dataset,))
    if record["status"] == "Unreviewed" and not any(value for key, value in record.items() if key != "status"):
        con.execute("DELETE FROM review_versions WHERE dataset=? AND id=? AND revision=?", (dataset, case, revision))
        con.execute("DELETE FROM table_review_labels WHERE dataset=? AND id=? AND revision=?", (dataset, case, revision))
        return False
    else:
        con.execute("INSERT OR REPLACE INTO review_versions VALUES(?,?,?,?)",
                    (dataset, case, revision, json.dumps(record, sort_keys=True)))
        if table_label is not None:
            con.execute("INSERT OR REPLACE INTO table_review_labels VALUES(?,?,?,?,?,?,?)",
                        (dataset, case, revision, *table_label))
        return True


def default_state(home):
    share = home / ".local" / "share"
    state = share / "voxelqc"
    target = state / "reviews.sqlite"
    previous = share / "neuroqc" / target.name
    # pathlib predicates suppress permission errors on recent Python versions.
    try:
        target.stat()
    except FileNotFoundError:
        if target.is_symlink():
            raise
    else:
        return state
    try:
        if not stat.S_ISREG(previous.stat().st_mode):
            raise ValueError(f"Expected a review database at {previous}")
    except FileNotFoundError:
        if previous.is_symlink():
            raise
        return state

    state.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=state) as staging:
        snapshot = Path(staging) / target.name
        snapshot.touch(mode=0o600)
        with closing(sqlite3.connect(previous.as_uri() + "?mode=ro", uri=True)) as source, \
             closing(sqlite3.connect(snapshot)) as copy:
            source.backup(copy)
        # Publish a complete snapshot without replacing a concurrent launch's database.
        try:
            target.hardlink_to(snapshot)
        except FileExistsError:
            pass
    return state
