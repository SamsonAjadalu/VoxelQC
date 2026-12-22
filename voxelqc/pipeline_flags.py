"""Read pipeline alerts independently of the review database."""

import csv
from collections import defaultdict


FIELDS = ("subject", "session", "run", "reason", "note")


def read_flags(path):
    by_subject = defaultdict(list)
    with path.open(encoding="utf-8-sig", newline="") as source:
        rows = csv.DictReader(source, delimiter="\t" if path.suffix.lower() == ".tsv" else ",")
        names = rows.fieldnames or []
        if "subject" not in names or len(set(names)) != len(names):
            raise ValueError(f"{path.name} needs a subject column and unique column names")
        for row in rows:
            missing = {key for key, value in row.items() if value is None}
            # Optional trailing notes may be omitted, but an absent identity
            # cell must never silently turn into a wildcard.
            if None in row or missing - {"reason", "note"}:
                raise ValueError(f"{path.name}, line {rows.line_num} has the wrong number of fields")
            fields = {key: row.get(key) or "" for key in FIELDS}
            for key in ("reason", "note"):
                fields[key] = fields[key].strip()
            if not fields["subject"]:
                raise ValueError(f"{path.name}, line {rows.line_num} needs a subject")
            by_subject[fields["subject"]].append({key: value for key, value in fields.items() if value})
    return by_subject


def workspace_flags(catalog):
    """Return source rows for exact cases, with optional session and run constraints."""
    flags, sources = {}, {}
    for task in catalog.tasks.values():
        source = task["options"].get("flag_list")
        if not source or task["scope"] != "case":
            continue
        path = (catalog.root / source).resolve()
        if not path.is_relative_to(catalog.root):
            raise ValueError("Flag list must be inside the dataset root")
        if path not in sources:
            sources[path] = read_flags(path)
        for item in task["cases"]:
            subject, session, run = item["key"]
            matches = [
                row for row in sources[path].get(subject, ())
                if row.get("session", session) == session and row.get("run", run) == run
            ]
            if matches:
                flags[item["id"]] = matches
    return flags, bool(sources)
