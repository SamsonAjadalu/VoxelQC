"""Read pipeline alerts independently of the review database."""

from collections import Counter, defaultdict

from .catalog import table_reader
from .config import IDS
from .input_matches import EXAMPLE_LIMIT


FIELDS = ("subject", "session", "run", "reason", "note")


def read_flags(path, *, numbered=False):
    by_subject = defaultdict(list)
    with table_reader(path) as rows:
        names = rows.fieldnames or []
        if "subject" not in names or len(set(names)) != len(names):
            raise ValueError(f"{path.name} needs a subject column and unique column names")
        for number, row in enumerate(rows, 1):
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
            entry = {key: value for key, value in fields.items() if value}
            by_subject[fields["subject"]].append((number, entry) if numbered else entry)
    return by_subject


def flag_summary(source, rows, hits, linked):
    """Count each source record once, even when two records have identical contents."""
    unmatched, multiple = [], []
    total = 0
    for entries in rows.values():
        for number, row in entries:
            total += 1
            count = hits[number]
            examples = multiple if count > 1 else unmatched
            if count != 1 and len(examples) < EXAMPLE_LIMIT:
                examples.append(dict(row=number, key=tuple(row.get(field, "") for field in IDS), cases=count))
    return dict(source=source, total=total, matched=len(hits), unmatched=total - len(hits),
                multiple=sum(count > 1 for count in hits.values()), linked=linked, examples=unmatched + multiple)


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
            sources[path] = read_flags(path, numbered=True)
        rows = sources[path]
        hits = Counter()
        linked = 0
        for item in task["cases"]:
            subject, session, run = item["key"]
            matches = []
            for number, row in rows.get(subject, ()):
                if row.get("session", session) == session and row.get("run", run) == run:
                    matches.append(row)
                    hits[number] += 1
            if matches:
                flags[item["id"]] = matches
                linked += 1
        catalog.input_matches.setdefault(task["name"], {})["flags"] = flag_summary(source, rows, hits, linked)
    return flags, bool(sources)
