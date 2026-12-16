"""Configuration, validation, and CSV columns for optional manual QC ratings."""

import math
import re


def is_label(value):
    return isinstance(value, str) and bool(value.strip())


def is_score(value):
    if type(value) is int:
        # A score must survive the browser's JSON number representation.
        try:
            return float(value) == value
        except OverflowError:
            return False
    return type(value) is float and math.isfinite(value)


def parse_ratings(value, field):
    if not isinstance(value, dict) or not value:
        raise ValueError(f"{field} requires a mapping of criterion names to rating definitions")
    criteria = []
    for key, spec in value.items():
        criterion = f"{field}.{key}"
        if not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", key):
            raise ValueError(f"{criterion} requires a criterion ID with only letters, numbers, underscores or hyphens")
        if not isinstance(spec, dict) or set(spec) - {"name", "choices"}:
            raise ValueError(f"{criterion} accepts name and choices")
        name, raw = spec.get("name", key), spec.get("choices")
        if not is_label(name) or not isinstance(raw, list) or not raw:
            raise ValueError(f"{criterion} requires a nonempty choices list and a text name if supplied")
        if all(is_label(entry) for entry in raw):
            choices = [{"label": label} for label in raw]
        elif all(is_score(entry) for entry in raw):
            choices = [{"score": score} for score in raw]
        elif all(isinstance(entry, dict) and set(entry) == {"score", "label"}
                 and is_score(entry["score"]) and is_label(entry["label"]) for entry in raw):
            choices = [{"score": entry["score"], "label": entry["label"]} for entry in raw]
        else:
            raise ValueError(f"{criterion}.choices must all be text, numbers, or score-and-label pairs")
        if len({tuple(entry.values()) for entry in choices}) != len(choices):
            raise ValueError(f"{criterion}.choices must be distinct")
        criteria.append(dict(id=key, name=name, choices=choices))
    return criteria


def apply_rating_updates(criteria, saved, changes):
    """Validate changed choices against the workspace and preserve other criteria."""
    if not isinstance(changes, dict) or not changes:
        raise ValueError("Ratings require one or more criterion choices")
    scales = {criterion["id"]: criterion["choices"] for criterion in criteria}
    result = saved.copy()
    for key, value in changes.items():
        if key not in scales:
            raise ValueError(f"Unknown rating criterion {key!r}")
        if value is None:
            result.pop(key, None)
            continue
        if not isinstance(value, dict) or ("score" in value and not is_score(value["score"])):
            raise ValueError(f"Invalid rating choice for {key!r}")
        choice = next((choice for choice in scales[key] if choice == value), None)
        if choice is None and value == saved.get(key):
            # A retry can resubmit a saved choice after the config's scale changed.
            choice = saved[key]
        if choice is None:
            raise ValueError(f"Invalid rating choice for {key!r}")
        result[key] = choice
    return result


def rating_export_columns(tasks, records=()):
    columns = {}
    for task in tasks:
        for criterion in task["options"].get("ratings", []):
            for field in criterion["choices"][0]:
                columns[f"rating.{criterion['id']}.{field}"] = None
    for record in records:
        for criterion, rating in record.get("ratings", {}).items():
            for field in rating:
                columns[f"rating.{criterion}.{field}"] = None
    return list(columns)


def rating_export_values(record, columns):
    ratings = record.get("ratings", {})
    values = []
    for column in columns:
        _, criterion, field = column.split(".")
        values.append(ratings.get(criterion, {}).get(field, ""))
    return values
