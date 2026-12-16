import json
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory


def create_review_versions(con):
    con.execute("""CREATE TABLE IF NOT EXISTS review_versions
                (dataset TEXT NOT NULL, id TEXT NOT NULL, revision TEXT NOT NULL, record TEXT NOT NULL,
                 PRIMARY KEY(dataset,id,revision))""")


def save_review_version(con, dataset, case, revision, record):
    if record["status"] == "Unreviewed" and not any(value for key, value in record.items() if key != "status"):
        con.execute("DELETE FROM review_versions WHERE dataset=? AND id=? AND revision=?", (dataset, case, revision))
    else:
        con.execute("INSERT OR REPLACE INTO review_versions VALUES(?,?,?,?)",
                    (dataset, case, revision, json.dumps(record, sort_keys=True)))


def default_state(home):
    share = home / ".local" / "share"
    state = share / "voxelqc"
    target = state / "reviews.sqlite"
    previous = share / "neuroqc" / target.name
    if target.exists() or not previous.is_file():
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
