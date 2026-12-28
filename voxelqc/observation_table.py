"""Plot imported observations at their own level, joining scans only one-to-one."""

from .catalog import digest, unique_columns
from .config import IDS
from .group_table import GroupTable


def describe_case(catalog, case_id):
    task, case = catalog.cases[case_id]
    return dict(id=case_id, task=task["name"], reviewable=task["scope"] == "case",
                **dict(zip(IDS, case["key"], strict=True)))


def provenance(details):
    return {
        "metric_labels": {k: item["name"] for k, item in details.items() if "name" in item},
        "metric_help": {k: {field: value for field, value in item.items() if field != "name"}
                        for k, item in details.items()},
    }


class ObservationTable:
    """An imported table, optionally extended by one compatible measurement plan."""

    def __init__(self, catalog, source, plan=None, generated=None):
        self.source = source
        self.rows = []
        self.cases = []
        self.measurement_ids = []
        self.status = []
        self.keys = []
        self.fields = list(source.header)
        self.field_sources = dict(source.field_sources)
        details = {field: {**source.spec["metric_details"].get(field, {}), "source": source.name}
                   for field in source.fields}
        extra = {}
        measurements = {}
        calculated = {}
        self.generated_aliases = {}
        if plan:
            # Preserve all original headers. A broader CSV may have a field
            # with the same name, so map through the per-task aliases.
            task = plan.task
            owned = set(source.aliases[task["name"]].values())
            used = set(self.fields)
            extra = unique_columns([k for k in plan.metadata_columns if k not in owned], used, "Metadata")
            self.fields.extend(extra.values())
            for field, column in extra.items():
                self.field_sources[column] = task["field_sources"][field]
                details[column] = task.get("metadata_details", {}).get(field, {"source": "Metadata"})
            # A refreshed CSV can claim a generated name before the next
            # calculation. Resolve both levels of aliases even while idle.
            planned = unique_columns(plan.columns.values(), used, "Generated")
            self.generated_aliases = {raw: planned[field] for raw, field in plan.columns.items()
                                      if raw != planned[field]}
            if generated:
                measurements = {r["case_id"]: r["values"] for r in generated["rows"]}
                calculated = planned
                self.fields.extend(calculated.values())
                for field, column in calculated.items():
                    details[column] = {**plan.help.get(field, {}), "source": "Generated"}
        self.calculated = calculated
        self.defaults = provenance(details)

        def append(key, row, matches, status):
            values = dict.fromkeys(self.fields, "")
            values.update(row)
            # A duplicate CSV key blocks navigation and all disputed fields.
            # The calculation still belongs to a unique scan in the same task.
            candidates = source.links.get(key, []) if plan and status == "Duplicate key" else matches
            case_id = candidates[0] if len(candidates) == 1 else None
            if plan and case_id:
                item = catalog.cases[case_id][1]
                values.update((alias, item["meta"].get(field, "")) for field, alias in extra.items())
                if calculated:
                    values.update((alias, measurements[case_id][field]) for field, alias in calculated.items())
            self.rows.append(values)
            self.cases.append(matches)
            self.measurement_ids.append(case_id)
            self.status.append(status)
            self.keys.append(None if status in {"Incomplete key", "Duplicate key"} else
                             digest(("metadata", source.name, source.dimensions, key))[:24])

        for observation in source.observations():
            append(*observation)
        if plan:
            for item in plan.task["cases"]:
                key = source.key(item["key"])
                if key not in source.rows:
                    append(key, dict(zip(source.columns, key, strict=True)), [item["id"]], "No CSV match")

        self.table = GroupTable(catalog.root / source.spec["file"], table=(self.fields, self.rows))
        self.table.inherit_fields(self.field_sources)
        if calculated:
            numeric = [calculated[k] for k in plan.numeric]
            self.table.numeric_fields = list(dict.fromkeys([*self.table.numeric_fields, *numeric]))
            for field in self.table.schema:
                if field["name"] in numeric:
                    field["kind"] = "metric"
            self.defaults["metrics"] = [calculated[k] for k in plan.preferred]

    def export(self, result):
        """Use the very same rows as the plot, including both sides of a failed join."""
        by_id = {r["case_id"]: r["source_revision"] for r in result["rows"]}
        aliases = unique_columns(self.fields, {"case_id", "metric_definition_version", "source_revision",
                                                "match_status"}, "Metadata")
        rows = []
        for values, case_id, status in zip(self.rows, self.measurement_ids, self.status, strict=True):
            cells = {aliases[k]: v for k, v in values.items()}
            rows.append(dict(case_id=case_id or "", source_revision=by_id.get(case_id, ""),
                             values={**cells, "match_status": status}))
        # Use the same aliases in provenance and CSV, including calculated
        # names that collide with original imported headers.
        calculated = {k: aliases[v] for k, v in self.calculated.items()}
        return {**result, "rows": rows, "fields": [*aliases.values(), "match_status"],
                "field_sources": {aliases[k]: v for k, v in self.field_sources.items()},
                "numeric_fields": [calculated[k] for k in result["numeric_fields"]],
                "preferred_fields": [calculated[k] for k in result["preferred_fields"]],
                "metric_help": {calculated[k]: v for k, v in result["metric_help"].items()}}
