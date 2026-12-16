"""Read optional, frame-indexed evidence attached to an exact 4D image."""

import csv
import math
import re

from .catalog import read_table


MISSING = {"", "na", "n/a", "nan", "null"}


def trace_value(text, kind, column, row):
    value = text.strip().lower()
    if value in MISSING:
        return None
    if kind == "marker" and value in {"true", "false"}:
        return int(value == "true")
    try:
        number = float(value)
        if math.isfinite(number):
            return number
    except ValueError:
        pass
    raise ValueError(f"Timeline row {row}: {column!r} requires a finite number or missing value")


def load_timeline(path, spec, image):
    total = image["frames"]
    if total < 2:
        raise ValueError("A timeline requires a 4D image")
    if total > 50_000 or path.stat().st_size > 16 * 1024**2:
        raise ValueError("Timeline exceeds the 50,000-frame or 16-MiB limit")
    try:
        headers, rows = read_table(path)
    except (csv.Error, UnicodeError) as exc:
        raise ValueError(f"Could not read timeline: {exc}") from exc
    frame_column = spec.get("frame_column")
    columns = {t["column"] for t in spec["traces"]}
    if frame_column:
        columns.add(frame_column)
    if missing := columns - set(headers):
        raise ValueError(f"Timeline is missing columns: {', '.join(sorted(missing))}")
    if not frame_column and len(rows) != total:
        raise ValueError(f"Timeline has {len(rows)} rows for {total} frames. Configure a frame column for a partial trace.")
    if not rows or len(rows) > total:
        raise ValueError("Timeline must contain between one row and the number of image frames")
    series = [{**t, "values": [None] * total} for t in spec["traces"]]
    seen = set()
    for i, row in enumerate(rows):
        frame = i
        if frame_column:
            value = row[frame_column].strip()
            if not re.fullmatch(r"[0-9]{1,9}", value):
                raise ValueError(f"Timeline row {i + 1}: expected an integer frame number")
            frame = int(value) - spec["frame_base"]
            if not 0 <= frame < total or frame in seen:
                raise ValueError(f"Timeline row {i + 1}: frame {value} is duplicated or outside the image")
            seen.add(frame)
        for t in series:
            column = t["column"]
            t["values"][frame] = trace_value(row[column], t.get("kind"), column, i + 1)
    return dict(frames=total, seconds_per_frame=image.get("seconds_per_frame"), source=path.name, traces=series)
