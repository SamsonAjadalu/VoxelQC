"""Column discovery and standardized PCA on the original rows of a QC table."""
import math
import re
from pathlib import Path

import numpy as np

from .config import FIGURE_SUFFIXES, VOLUME_SUFFIXES


MISSING_CELLS = {"", "na", "n/a", "nan", "null", "none", "inf", "infinity", "+inf",
            "-inf", "+infinity", "-infinity", "+nan", "-nan"}
# Python whitespace plus an embedded BOM, mirrored by trimCell in chart-values.js.
_CELL_PADDING = ("\t\n\v\f\r\x1c\x1d\x1e\x1f \x85\xa0\u1680\u2000\u2001\u2002\u2003\u2004"
                 "\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff")
_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_COMMA_NUMBER = re.compile(r"[+-]?[0-9]+,[0-9]+(?:[eE][+-]?[0-9]+)?")
_PADDED_INTEGER = re.compile(r"[+-]?0[0-9]+")
_FORMULA_LIKE = re.compile(r"^[\s\ufeff]*[=+@\-＝＋＠－]|^[\t\r\n]")
_ID_NAMES = {"id", "key", "index", "subject", "participant", "session", "run", "scan", "mrn",
             "visit", "patient", "sample", "specimen"}
_ASSET_SUFFIXES = FIGURE_SUFFIXES + VOLUME_SUFFIXES


def _number(value):
    value = value.strip(_CELL_PADDING)
    if _NUMBER.fullmatch(value):
        number = float(value)
        if math.isfinite(number):
            return number
    return math.nan


def measurement_cell(value, field):
    """Avoid turning signed missing markers into apostrophe-prefixed text."""
    if field.get("kind") == "metric" or field.get("numeric_markers"):
        text = value.strip(_CELL_PADDING).lower()
        if text.startswith(("+", "-")) and text in MISSING_CELLS:
            return "NA"
    return value


def spreadsheet_row(values):
    """Prefix formula-like text in CSV exports while preserving numeric values."""
    return [
        "'" + value if isinstance(value, str) and _FORMULA_LIKE.match(value)
        and not math.isfinite(_number(value)) else value
        for value in values
    ]


def is_identifier_column(name, numbers=None):
    # Split camelCase as well as delimited column names, e.g. specimenID, scan_index.
    words = re.findall(r"[a-z0-9]+", re.sub(r"([a-z])([A-Z])", r"\1_\2", name).lower())
    if words and words[-1] == "index":
        # An integer index can supply a missing display ID. Only a named
        # identity can also distinguish scans beside an existing ID, since
        # measurements such as motion_index can happen to be whole numbers.
        if len(words) == 1 or words[-2] in _ID_NAMES or words[-2] in {"image", "series", "acquisition"}:
            return True
        return numbers is not None and all(value.is_integer() for value in numbers)
    return bool(words and (words[-1] in {"id", "key"} or
                           (len(words) == 1 and words[0] in _ID_NAMES)))


def _profile(name, values):
    observed = [text for v in values if (text := v.strip(_CELL_PADDING)).lower() not in MISSING_CELLS]
    numbers = [n for v in observed if math.isfinite(n := _number(v))]
    numeric = bool(numbers) and len(numbers) == len(observed)
    # A table can mix real paths with free-text acquisition or processing errors.
    # Each candidate still has to resolve to a supported local file before use.
    if any(v.lower().endswith(_ASSET_SUFFIXES) for v in observed):
        kind = "path"
    elif is_identifier_column(name) or (numeric and any(_PADDED_INTEGER.fullmatch(v) for v in observed)):
        kind = "identifier"
    elif numeric and not all(n in (0, 1) for n in numbers):
        kind = "metric"
    else:
        kind = "category"
    # Keep mixed columns available for explicit numeric selection. Plots will
    # omit the rows carrying error text from that particular measurement.
    comma_candidate = any(_COMMA_NUMBER.fullmatch(value) for value in observed)
    comma_decimal = comma_candidate and all(
        _NUMBER.fullmatch(value) or _COMMA_NUMBER.fullmatch(value) for value in observed)
    index_candidate = kind in {"metric", "category"} and is_identifier_column(name, numbers)
    column = {"name": name, "kind": kind}
    # Binary flags and measures interspersed with failure messages are still
    # numeric for missing-value markers. A stray numeric site code among text
    # labels should not turn a region such as NA into a missing measurement.
    if kind == "category" and len(numbers) * 2 > len(observed):
        column["numeric_markers"] = True
    return column, bool(numbers), comma_decimal, comma_candidate, index_candidate


def metadata_fields(name, spec, header, rows):
    """Profile imports at their declared granularity, before repeating any rows."""
    keys = {key:value for key, value in spec.items() if key.endswith("_column")}
    result = {}
    for field in header:
        column, *_ = _profile(field, (row.get(field, "") for row in rows))
        column.pop("name")
        if field in keys.values():
            column = {"kind":"identifier"}
        result[field] = dict(source=name, file=spec["file"], column=field, keys=keys, **column)
    return result


class GroupTable:
    """A rectangular table whose zero-based row indices are shared by plots and review."""

    def __init__(self, path, *, table=None):
        from .catalog import read_table

        self.path = Path(path)
        # The standalone CLI dispatches on .csv/.tsv. Existing workspaces can
        # explicitly name a tab-separated table with another file extension.
        self.fields, self.rows = read_table(self.path) if table is None else table
        if any(not field.strip() for field in self.fields):
            raise ValueError("Every table column needs a header")
        self.schema = []
        self.numeric_fields = []
        self.comma_decimal_fields = []
        self.comma_decimal_candidates = set()
        index_candidates = []
        for field in self.fields:
            column, numeric, comma_decimal, comma_candidate, index_candidate = _profile(
                field, (row[field] for row in self.rows))
            self.schema.append(column)
            if index_candidate:
                index_candidates.append(column)
            if numeric:
                self.numeric_fields.append(field)
            if comma_decimal:
                self.comma_decimal_fields.append(field)
            if comma_candidate:
                self.comma_decimal_candidates.add(field)
        # A generic integer index is a fallback only. A later named or
        # zero-padded ID must win regardless of the order of CSV columns.
        if not any(column["kind"] == "identifier" for column in self.schema):
            for column in index_candidates:
                column["kind"] = "identifier"

    def inherit_fields(self, sources):
        # Reprofiling after a join can make literal site names such as NA
        # disappear, or turn missing measurements into real categories.
        for field in self.schema:
            if source := sources.get(field["name"]):
                field["kind"] = source["kind"]
                field.pop("numeric_markers", None)
                if source.get("numeric_markers"):
                    field["numeric_markers"] = True

    def pca(self, columns):
        if not isinstance(columns, (list, tuple)) or not all(isinstance(c, str) for c in columns):
            raise ValueError("Choose numeric columns for PCA")
        if any(c not in self.fields for c in columns):
            raise ValueError("PCA selection contains an unknown table column")
        if len(columns) < 2 or len(set(columns)) != len(columns):
            raise ValueError("Choose at least two distinct numeric columns for PCA")

        arrays, used, dropped = [], [], []
        for col in columns:
            values = np.array([_number(row[col]) for row in self.rows])
            finite = values[np.isfinite(values)]
            if finite.size and np.min(finite) != np.max(finite):
                arrays.append(values)
                used.append(col)
            else:
                dropped.append(col)
        if len(used) < 2:
            raise ValueError("PCA needs at least two columns with varying finite values")

        values = np.column_stack(arrays)
        indices = np.flatnonzero(np.isfinite(values).all(axis=1))
        if indices.size < 3:
            raise ValueError(f"PCA needs at least three complete rows ({indices.size} available)")
        values = values[indices]
        varying = np.min(values, axis=0) != np.max(values, axis=0)
        dropped_after_screening = [name for name, keep in zip(used, varying) if not keep]
        used = [name for name, keep in zip(used, varying) if keep]
        if len(used) < 2:
            raise ValueError("PCA needs at least two columns that vary across the complete rows")

        # Exact power-of-two rescaling keeps the mean and variance finite even for
        # very large or subnormal finite numbers. Center the offsets for precision.
        values = values[:, varying]
        _, exponents = np.frexp(np.max(np.abs(values), axis=0))
        scaled = np.ldexp(values, -exponents)
        offsets = scaled - scaled[0]
        centered = offsets - offsets.mean(axis=0)
        standardized = centered / centered.std(axis=0, ddof=1)
        try:
            left, singular, axes = np.linalg.svd(standardized, full_matrices=False)
        except np.linalg.LinAlgError as exc:
            raise ValueError("PCA could not converge for these columns") from exc
        tolerance = singular[0] * max(standardized.shape) * np.finfo(float).eps
        if singular[1] <= tolerance:
            raise ValueError("The selected columns have only one independent component")

        # Orient by the first largest loading, treating rounding-level differences as ties.
        axes = axes[:2]
        magnitudes = np.abs(axes)
        largest = magnitudes.max(axis=1, keepdims=True)
        tied = largest - magnitudes <= 8 * np.finfo(axes.dtype).eps * largest
        signs = np.sign(axes[np.arange(2), np.argmax(tied, axis=1)])
        coefficients = axes.T * signs
        scores = left[:, :2] * singular[:2] * signs
        variance = singular ** 2
        return {
            "points": [{"row": int(row), "x": float(x), "y": float(y)}
                       for row, (x, y) in zip(indices, scores)],
            "variance": (100 * variance[:2] / variance.sum()).tolist(),
            "loadings": [{"column": col, "x": float(x), "y": float(y)}
                         for col, (x, y) in zip(used, coefficients)],
            "excluded": len(self.rows) - len(indices),
            "dropped": dropped + dropped_after_screening,
            "dropped_after_screening": dropped_after_screening,
        }
