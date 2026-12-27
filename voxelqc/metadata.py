"""Exact links from named metadata tables to workspace cases.

The table owns the observation key. A case's complete identity is retained
separately so a visit can link to several runs without duplicating the visit.
"""
from collections import defaultdict

from .config import IDS, TOKEN
from .group_table import metadata_fields


def case_dimensions(task):
    """Use the patterns, including alternatives that currently match no files."""
    fields = {field for paths in task["paths"].values() for path in paths for field in TOKEN.findall(path)}
    return tuple(field for field in IDS if field in fields)


class MetadataTable:
    def __init__(self, name, spec, header, rows, tasks):
        self.name = name
        self.spec = spec
        self.filename = spec["file"]
        self.header = header
        self.dimensions = tuple(field for field in IDS if field + "_column" in spec)
        self.columns = [spec[field + "_column"] for field in self.dimensions]
        self.indices = [IDS.index(field) for field in self.dimensions]
        self.fields = [field for field in header if field not in self.columns]
        self.unit = "run" if "run" in self.dimensions else "visit" if "session" in self.dimensions else "participant"
        self.tasks = [t for t, task in tasks.items() if task["scope"] == "case"
                      and ("tasks" not in spec or t in spec["tasks"])]
        self.aliases = {}
        if any(not field.strip() for field in header):
            raise ValueError("Every column needs a header")
        if missing := (set(self.columns) | spec["metric_details"].keys()) - set(header):
            raise ValueError(f"Columns missing from the table: {', '.join(sorted(missing))}")
        if set(self.columns) & spec["metric_details"].keys():
            raise ValueError("Use metric_details for measurements, not identifier columns")

        self.rows = {}
        self.incomplete = []
        self.conflicts = set()
        self.links = defaultdict(list)
        for row in rows:
            key = tuple(row[field] for field in self.columns)
            if not all(value.strip() for value in key):
                self.incomplete.append(key)
            elif key in self.rows:
                self.conflicts.add(key)
            else:
                self.rows[key] = row
        # Suppress the disputed measurements everywhere, including plots.
        for key in self.conflicts:
            self.rows[key] = dict(zip(self.columns, key))
        self.total = len(rows)
        self.field_sources = metadata_fields(name, spec, header, self.rows.values())

    def key(self, identity):
        return tuple(identity[i] for i in self.indices)

    def attach(self, task, aliases):
        self.aliases[task["name"]] = aliases
        task["display_columns"].extend(aliases.values())
        details = task.setdefault("metadata_details", {})
        sources = task.setdefault("field_sources", {})
        for field, alias in aliases.items():
            sources[alias] = self.field_sources[field]
            entry = self.spec["metric_details"].get(field, {})
            label = entry.get("name", field)
            if self.dimensions != case_dimensions(task):
                label += f" ({self.unit})"
            if alias != field:
                label += f" · {self.name}"
            details[alias] = {**entry, "name": label, "source": self.name}
        for item in task["cases"]:
            key = self.key(item["key"])
            self.links[key].append(item["id"])
            if key in self.rows and key not in self.conflicts:
                row = self.rows[key]
                item["meta"].update((alias, row[field]) for field, alias in aliases.items())

    def summary(self):
        valid = self.rows.keys() - self.conflicts
        unused = valid - self.links.keys()
        missing = self.links.keys() - valid
        examples = []
        for label, keys in (("Duplicate key", self.conflicts), ("Incomplete key", self.incomplete),
                            ("Scan missing", unused), ("No CSV match", missing - self.conflicts)):
            for key in sorted(keys)[:3]:
                examples.append(label + ": " + " / ".join(repr(value) for value in key))
        return dict(total=self.total, matched=len(valid) - len(unused), unused=len(unused),
                    missing=sum(len(self.links[key]) for key in missing),
                    duplicates=self.total - len(valid) - len(self.incomplete),
                    incomplete=len(self.incomplete), examples=examples)

    def observations(self):
        """Yield one observation per complete key, with ambiguous links withheld."""
        for key, row in self.rows.items():
            conflict = key in self.conflicts
            matches = [] if conflict else self.links.get(key, [])
            status = "Duplicate key" if conflict else "" if matches else "Scan missing"
            yield key, row, matches, status
        for key in self.incomplete:
            yield key, dict(zip(self.columns, key)), [], "Incomplete key"
