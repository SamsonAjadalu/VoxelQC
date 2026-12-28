#!/usr/bin/env python3
"""Render a generic 3D NIfTI underlay/overlay mosaic."""

# Adapted from Samson Ajadalu's Make NIfTI Mosaic renderer.

from __future__ import annotations

import argparse
import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")

import nibabel as nib
import numpy as np
from matplotlib.cm import ScalarMappable
from matplotlib.colors import Colormap, LinearSegmentedColormap, Normalize
from matplotlib.patches import Rectangle


AFFINE_ATOL = 1e-5
AFFINE_RTOL = 1e-5
RED_CMAP_NAME = "dark_to_bright_red"
if RED_CMAP_NAME not in matplotlib.colormaps:
    matplotlib.colormaps.register(
        LinearSegmentedColormap.from_list(RED_CMAP_NAME, ["#400000", "#ff0000"])
    )

ORIENTATIONS = {"S": ("x", 0), "C": ("y", 1), "A": ("z", 2)}
ORIENTATION_NAMES = {"S": "sagittal", "C": "coronal", "A": "axial"}
DEFAULTS = {
    "n_slices": 10,
    "min_active_percent": 1.0,
    "min_active_voxels": 10,
    "underlay_cmap": "gray",
    "overlay_cmap": "jet",
    "overlay_alpha": 0.5,
    "signed_overlay": False,
    "signed_threshold": 0.0,
    "signed_max": None,
    "dpi": 300,
}
PATTERN_PATH_KEYS = {"underlay", "overlay", "mask", "output"}
PATTERN_VALUE_KEYS = {
    "sagittal_mm",
    "coronal_mm",
    "axial_mm",
    "n_slices",
    "min_active_percent",
    "min_active_voxels",
    "underlay_cmap",
    "overlay_cmap",
    "overlay_alpha",
    "signed_overlay",
    "signed_threshold",
    "signed_max",
    "vmin",
    "vmax",
    "title",
    "dpi",
}
PATTERN_KEYS = PATTERN_PATH_KEYS | PATTERN_VALUE_KEYS


@dataclass(frozen=True)
class View:
    orientation: str
    axis: str
    mm_position: float
    voxel_index: int


@dataclass(frozen=True)
class MosaicOverlay:
    volume: np.ndarray
    cmap: str | Colormap
    low: float
    high: float
    opacity: float
    label: str
    trim_padding: bool = False


def validate_colormap(name, setting):
    if name is not None and name not in matplotlib.colormaps:
        raise ValueError(
            f"invalid colormap {name!r} for {setting}. "
            f"Use a Matplotlib colormap name or {RED_CMAP_NAME!r}."
        )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Render a generic 3D NIfTI underlay/overlay mosaic.",
        epilog=f"Colormaps accept Matplotlib names and {RED_CMAP_NAME}.",
    )
    parser.add_argument("--underlay", type=Path)
    parser.add_argument("--overlay", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--input", type=Path)
    parser.add_argument("--patterns", type=Path)
    parser.add_argument("--mask", type=Path, help="Optional binary overlay-visibility mask.")
    parser.add_argument("--sagittal-mm", type=float, nargs="+")
    parser.add_argument("--coronal-mm", type=float, nargs="+")
    parser.add_argument("--axial-mm", type=float, nargs="+")
    parser.add_argument("--n-slices", type=int)
    parser.add_argument("--min-active-percent", type=float)
    parser.add_argument("--min-active-voxels", type=int)
    parser.add_argument("--underlay-cmap", metavar="NAME", help="Underlay colormap (default: gray).")
    parser.add_argument("--overlay-cmap", metavar="NAME", help="Overlay colormap (default: jet).")
    parser.add_argument("--overlay-alpha", type=float)
    parser.add_argument(
        "--signed-overlay",
        action="store_true",
        default=None,
        help="Display positive and negative overlay values on separate scales.",
    )
    parser.add_argument(
        "--signed-threshold",
        type=float,
        help="Hide signed overlay values below this absolute magnitude (default: 0).",
    )
    parser.add_argument(
        "--signed-max",
        type=float,
        help="Shared absolute display maximum; defaults to the largest visible magnitude.",
    )
    parser.add_argument("--vmin", type=float)
    parser.add_argument("--vmax", type=float)
    parser.add_argument("--title")
    parser.add_argument("--dpi", type=int)
    args = parser.parse_args()
    validate_colormap(args.underlay_cmap, "--underlay-cmap")
    validate_colormap(args.overlay_cmap, "--overlay-cmap")
    return args


def is_nifti_path(path):
    value = str(path).lower()
    return value.endswith(".nii") or value.endswith(".nii.gz")


def parse_pattern_value(key, value, section):
    value = value.strip()
    if key in {"underlay_cmap", "overlay_cmap"}:
        validate_colormap(value, f"{key} in section [{section}]")
    if key in {"sagittal_mm", "coronal_mm", "axial_mm"}:
        try:
            return [float(item) for item in value.split()]
        except ValueError as exc:
            raise ValueError(f"section [{section}] has invalid {key} values") from exc
    if key in {"n_slices", "min_active_voxels", "dpi"}:
        try:
            return int(value)
        except ValueError as exc:
            raise ValueError(f"section [{section}] has invalid integer {key}") from exc
    if key == "signed_overlay":
        lowered = value.lower()
        if lowered not in {"true", "false"}:
            raise ValueError(
                f"section [{section}] has invalid boolean signed_overlay; use true or false"
            )
        return lowered == "true"
    if key in {"min_active_percent", "overlay_alpha", "vmin", "vmax"}:
        try:
            return float(value)
        except ValueError as exc:
            raise ValueError(f"section [{section}] has invalid numeric {key}") from exc
    if key in {"signed_threshold", "signed_max"}:
        try:
            return float(value)
        except ValueError as exc:
            raise ValueError(f"section [{section}] has invalid numeric {key}") from exc
    return value


def parse_patterns(path):
    if not path.is_file():
        raise FileNotFoundError(f"patterns file does not exist: {path}")
    sections = {}
    current = None
    try:
        lines = path.read_text().splitlines()
    except OSError as exc:
        raise ValueError(f"could not read patterns file: {path}") from exc
    for line_number, raw_line in enumerate(lines, start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            current = line[1:-1].strip()
            if not current:
                raise ValueError(f"patterns file line {line_number}: empty section name")
            if current in sections:
                raise ValueError(f"patterns file has duplicate section [{current}]")
            sections[current] = {}
            continue
        if current is None or "=" not in line:
            raise ValueError(f"patterns file line {line_number}: expected [section] or key=value")
        key, value = (part.strip() for part in line.split("=", 1))
        if key not in PATTERN_KEYS:
            raise ValueError(f"section [{current}] has invalid key: {key}")
        if not value:
            raise ValueError(f"section [{current}] has an empty value for {key}")
        sections[current][key] = parse_pattern_value(key, value, current)
    if not sections:
        raise ValueError(f"patterns file contains no sections: {path}")
    for name, section in sections.items():
        for required in ("underlay", "overlay", "output"):
            if required not in section:
                raise ValueError(f"section [{name}] is missing required key: {required}")
        for key in ("underlay", "overlay", "mask"):
            if key in section and not is_nifti_path(section[key]):
                raise ValueError(
                    f"{key} pattern must resolve to a .nii or .nii.gz file"
                )
        if not str(section["output"]).lower().endswith(".png"):
            raise ValueError(f"section [{name}] output must be a PNG path")
    return sections


def discover_section_cases(input_root, section_name, section):
    directories = [
        path for path in input_root.iterdir()
        if path.is_dir() and not path.name.startswith((".", "_"))
    ]
    subject_directories = [path for path in directories if path.name.startswith("sub-")]
    subjects = sorted(path.name for path in (subject_directories or directories))
    if not any("{subject}" in str(section.get(key, "")) for key in ("underlay", "overlay", "mask", "output")):
        subjects = ["."]

    def resolve_pattern(pattern, subject):
        has_subject = "{subject}" in pattern
        if has_subject:
            try:
                pattern = pattern.format(subject=subject)
            except KeyError as exc:
                raise ValueError(f"section [{section_name}] has an unsupported pattern field: {exc.args[0]}") from exc
        direct = input_root / pattern
        if direct.is_file():
            return [direct]
        if has_subject:
            return []
        return sorted(path for path in input_root.rglob(pattern) if path.is_file())

    cases = []
    skipped = 0
    for subject in subjects:
        matches = {
            key: resolve_pattern(section[key], subject)
            for key in ("underlay", "overlay")
        }
        if "mask" in section:
            matches["mask"] = resolve_pattern(section["mask"], subject)
        for key in ("underlay", "overlay", "mask"):
            if key in section and "{subject}" not in section[key] and len(matches[key]) > 1:
                raise ValueError(
                    f"{key} pattern must include {{subject}} when it matches multiple subject files"
                )
        if len(matches["underlay"]) != 1:
            print(f"[{section_name}] skipped {subject}: expected one underlay match")
            skipped += 1
            continue
        if len(matches["overlay"]) != 1:
            print(f"[{section_name}] skipped {subject}: expected one overlay match")
            skipped += 1
            continue
        if "mask" in section and len(matches["mask"]) != 1:
            print(f"[{section_name}] skipped {subject}: expected one mask match")
            skipped += 1
            continue
        cases.append(
            {
                "case": subject,
                "underlay": matches["underlay"][0],
                "overlay": matches["overlay"][0],
                "mask": matches.get("mask", [None])[0],
            }
        )
    return cases, skipped


def resolve_case_output(output_root, case, output_pattern):
    case_root = output_root if case == "." else output_root / case
    if "{subject}" in output_pattern:
        return output_root / output_pattern.format(subject=case)
    return case_root / output_pattern


def apply_pattern_settings(args, section):
    """Apply section values only where the CLI did not provide a value."""
    option_names = {
        "sagittal_mm": "sagittal_mm",
        "coronal_mm": "coronal_mm",
        "axial_mm": "axial_mm",
        "n_slices": "n_slices",
        "min_active_percent": "min_active_percent",
        "min_active_voxels": "min_active_voxels",
        "underlay_cmap": "underlay_cmap",
        "overlay_cmap": "overlay_cmap",
        "overlay_alpha": "overlay_alpha",
        "signed_overlay": "signed_overlay",
        "signed_threshold": "signed_threshold",
        "signed_max": "signed_max",
        "vmin": "vmin",
        "vmax": "vmax",
        "title": "title",
        "dpi": "dpi",
    }
    for pattern_key, arg_name in option_names.items():
        if getattr(args, arg_name) is None and pattern_key in section:
            setattr(args, arg_name, section[pattern_key])


def build_case_args(base_args, section, match, output_root):
    args = argparse.Namespace(**vars(base_args))
    args.underlay = match["underlay"]
    args.overlay = match["overlay"]
    args.mask = base_args.mask if base_args.mask is not None else match["mask"]
    args.output = resolve_case_output(output_root, match["case"], section["output"])
    apply_pattern_settings(args, section)
    return args


def spatial_shape(image):
    shape = image.shape
    if len(shape) < 3 or any(size != 1 for size in shape[3:]):
        raise ValueError(f"Expected a 3D volume, found shape {shape}")
    return shape[:3]


def load_volume(path, *, keep_file_open=None):
    if Path(path).suffix.lower() not in {".mgz", ".mgh"}:
        image = nib.load(path, keep_file_open=keep_file_open)
        if isinstance(image, (nib.Nifti1Image, nib.Nifti2Image)):
            # NiBabel corrects inconsistent fields while loading. Inspect the
            # original header with the detected format and byte order.
            with nib.openers.ImageOpener(path) as stream:
                raw = type(image.header).from_fileobj(stream, check=False)
            if int(raw["bitpix"]) != image.dataobj.dtype.itemsize * 8:
                raise ValueError("Invalid NIfTI bitpix for the stored datatype")
            if (image.dataobj.offset < raw.single_vox_offset
                    or float(raw["vox_offset"]) != image.dataobj.offset):
                raise ValueError("Invalid NIfTI vox_offset inside the header or between bytes")
            spacing = raw["pixdim"][1:4]
            if not (np.isfinite(spacing) & (spacing > 0)).all():
                image.extra["source_spacing"] = tuple(spacing)
        return image
    # FreeSurfer stores scanner RAS in the first 90 bytes. Reading just the
    # header avoids inflating a whole MGZ to look for its optional footer.
    with nib.openers.ImageOpener(path) as stream:
        block = stream.read(90)
    if len(block) != 90 or int.from_bytes(block[:4], "big") != 1:
        raise ValueError("Invalid MGH volume header")
    if not int.from_bytes(block[28:30], "big", signed=True):
        raise ValueError("MGH volume has no stored scanner RAS transform")
    header = nib.freesurfer.mghformat.MGHHeader(block)
    shape = tuple(int(size) for size in header.get_data_shape())
    data = nib.arrayproxy.ArrayProxy(path, (shape, header.get_data_dtype(), header.get_data_offset()))
    affine = header.get_best_affine()
    image = nib.Nifti1Image(data, affine, dtype=header.get_data_dtype())
    image.set_sform(affine, code="scanner")
    image.header.set_xyzt_units("mm")
    return image


def load_spatial_image(path):
    image = load_volume(path)
    spatial_shape(image)
    return image if len(image.shape) == 3 else nib.squeeze_image(image)


def load_and_validate(args: argparse.Namespace):
    for label, path in (("underlay", args.underlay), ("overlay", args.overlay)):
        if not path.is_file():
            raise FileNotFoundError(f"{label} NIfTI does not exist: {path}")
    if args.mask is not None and not args.mask.is_file():
        raise FileNotFoundError(f"mask NIfTI does not exist: {args.mask}")

    underlay_img = load_spatial_image(args.underlay)
    overlay_img = load_spatial_image(args.overlay)
    mask_img = load_spatial_image(args.mask) if args.mask is not None else None
    images = [("underlay", underlay_img), ("overlay", overlay_img)]
    if mask_img is not None:
        images.append(("mask", mask_img))

    for label, image in images:
        if not np.isfinite(image.affine).all():
            raise ValueError(f"{label} has a non-finite affine")
    if underlay_img.shape != overlay_img.shape:
        raise ValueError(
            f"underlay and overlay shapes differ: {underlay_img.shape} vs {overlay_img.shape}"
        )
    if mask_img is not None and mask_img.shape != overlay_img.shape:
        raise ValueError(
            f"mask shape {mask_img.shape} does not match overlay shape {overlay_img.shape}"
        )
    for label, image in images[1:]:
        if not np.allclose(
            underlay_img.affine, image.affine, atol=AFFINE_ATOL, rtol=AFFINE_RTOL
        ):
            raise ValueError(f"underlay and {label} affines are incompatible")

    underlay_img = nib.as_closest_canonical(underlay_img)
    overlay_img = nib.as_closest_canonical(overlay_img)
    if mask_img is not None:
        mask_img = nib.as_closest_canonical(mask_img)
    underlay = np.asanyarray(underlay_img.dataobj, dtype=np.float64)
    overlay = np.asanyarray(overlay_img.dataobj, dtype=np.float64)
    mask = np.asanyarray(mask_img.dataobj, dtype=np.float64) if mask_img is not None else None
    for label, data in (("underlay", underlay), ("overlay", overlay)):
        if not np.isfinite(data).any():
            raise ValueError(f"{label} contains no finite voxels")
    if mask is not None and not np.all((mask == 0) | (mask == 1)):
        raise ValueError("mask must be strictly binary and contain only 0 and 1")
    return underlay_img, overlay_img, mask_img, underlay, overlay, mask


def validate_mask_coverage(overlay, mask):
    if mask is not None and np.any(mask) and not np.any((mask == 1) & np.isfinite(overlay)):
        raise ValueError("Overlay contains no finite voxels inside the mask")


def is_binary(data: np.ndarray) -> bool:
    finite = np.isfinite(data)
    return bool(finite.any() and np.all((data == 0) | (data == 1) | ~finite))


def visible_overlay(overlay: np.ndarray, mask: np.ndarray | None) -> np.ndarray:
    return overlay if mask is None else overlay[mask == 1]


def compute_display_limits(overlay, mask, requested_vmin, requested_vmax):
    if (requested_vmin is None) != (requested_vmax is None):
        raise ValueError("--vmin and --vmax must be supplied together")
    if requested_vmin is not None:
        if not np.isfinite([requested_vmin, requested_vmax]).all() or requested_vmin >= requested_vmax:
            raise ValueError("display range requires finite --vmin < --vmax")
        return float(requested_vmin), float(requested_vmax)
    if is_binary(overlay):
        return 0.0, 1.0
    values = visible_overlay(overlay, mask)
    values = values[np.isfinite(values) & (values != 0)]
    if values.size == 0:
        raise ValueError("overlay has no visible nonzero values for display normalization")
    low, high = np.percentile(values, [2.5, 97.5])
    if low == high:
        low, high = float(values.min()), float(values.max())
    if low == high:
        delta = max(abs(float(low)) * 0.01, 1.0)
        low, high = float(low) - delta, float(high) + delta
    return float(low), float(high)


def compute_underlay_limits(underlay):
    values = underlay[np.isfinite(underlay) & (underlay != 0)]
    if values.size == 0:
        values = underlay[np.isfinite(underlay)]
    if values.size == 0:
        raise ValueError("underlay contains no finite values")
    low, high = np.percentile(values, [2.5, 97.5])
    if low == high:
        low, high = float(values.min()), float(values.max())
    if low == high:
        delta = max(abs(float(low)) * 0.01, 1.0)
        low, high = float(low) - delta, float(high) + delta
    return float(low), float(high)


def workspace_limits(data, overlay=False, mask=None):
    """Estimate a viewer window from the center, as the Interactive viewer does."""
    if mask is None and not is_binary(data):
        center = data[tuple(slice(size // 4, size - size // 4) for size in data.shape)]
        valid = center[np.isfinite(center) & (center != 0)]
        if valid.size >= 25:
            low, high = np.percentile(valid, [2, 98])
            if low < high:
                return float(low), float(high)
    if overlay:
        return compute_display_limits(data, mask, None, None)
    return compute_underlay_limits(data)


def world_mm_to_voxel_index(affine, shape, orientation, mm_position):
    axis_index = ORIENTATIONS[orientation][1]
    first = view_mm_position(affine, orientation, 0, shape)
    last = view_mm_position(affine, orientation, shape[axis_index] - 1, shape)
    low, high = sorted((first, last))
    # The labels display one decimal place, including at the ends of the stack.
    tolerance = 0.05 + AFFINE_ATOL
    if mm_position < low - tolerance or mm_position > high + tolerance:
        axis = ORIENTATIONS[orientation][0]
        raise ValueError(
            f"{orientation} coordinate {mm_position:g} mm is outside the {axis}-range [{low:g}, {high:g}] mm"
        )
    if shape[axis_index] == 1:
        return 0
    # Slice centres keep the other two voxel coordinates fixed on oblique grids.
    step = affine[axis_index, axis_index]
    if step == 0 or low == high:
        raise ValueError(f"{orientation} slice centres cannot be distinguished by this world coordinate")
    return int(np.rint((np.clip(mm_position, low, high) - first) / step))


def view_mm_position(affine, orientation, voxel_index, shape):
    voxel = (np.asarray(shape, dtype=float) - 1.0) / 2.0
    axis = ORIENTATIONS[orientation][1]
    voxel[axis] = voxel_index
    return float(nib.affines.apply_affine(affine, voxel)[axis])


def manual_views(args, affine, shape):
    views = []
    for orientation, positions in (("S", args.sagittal_mm), ("C", args.coronal_mm), ("A", args.axial_mm)):
        if positions is None:
            continue
        for position in positions:
            index = world_mm_to_voxel_index(affine, shape, orientation, float(position))
            actual_mm_position = view_mm_position(affine, orientation, index, shape)
            views.append(
                View(
                    orientation,
                    ORIENTATIONS[orientation][0],
                    actual_mm_position,
                    index,
                )
            )
    return views


def automatic_axial_views(overlay, mask, affine, n_slices, min_active_percent, min_active_voxels):
    if mask is not None:
        activity = np.count_nonzero(mask > 0, axis=(0, 1))
        maximum = int(activity.max())
        if maximum == 0:
            raise ValueError("mask contains no active voxels")
        percentage_threshold = (min_active_percent / 100.0) * maximum
        threshold = max(percentage_threshold, min_active_voxels)
        eligible = np.flatnonzero(activity >= threshold)
        if eligible.size == 0:
            raise ValueError(
                "no axial slice qualifies: "
                f"maximum activity={maximum}, percentage threshold={percentage_threshold:g}, "
                f"min-active-voxels={min_active_voxels}, final threshold={threshold:g}"
            )
    else:
        finite = np.isfinite(overlay)
        activity = np.sum(np.abs(overlay), axis=(0, 1), where=finite, dtype=np.float64)
        maximum = float(activity.max())
        threshold = (min_active_percent / 100.0) * maximum
        eligible = np.flatnonzero((activity >= threshold) & finite.any(axis=(0, 1)))
        if maximum == 0 and n_slices == 1:
            eligible = eligible[len(eligible) // 2 : len(eligible) // 2 + 1]
        if eligible.size == 0:
            raise ValueError(
                f"no axial slice qualifies: maximum activity={maximum:g}, percentage threshold={threshold:g}"
            )
    n_selected = min(n_slices, eligible.size)
    eligible_positions = np.rint(
        np.linspace(0, eligible.size - 1, n_selected)
    ).astype(int)
    selected = eligible[eligible_positions].tolist()
    return [
        View("A", "z", view_mm_position(affine, "A", index, overlay.shape[0:3]), index)
        for index in selected
    ]


def extract_plane(data, orientation, index):
    axis = ORIENTATIONS[orientation][1]
    plane = data[index, :, :] if axis == 0 else data[:, index, :] if axis == 1 else data[:, :, index]
    return np.rot90(plane)


def balanced_grid(n_views, max_columns=5):
    rows = math.ceil(n_views / max_columns)
    columns = math.ceil(n_views / rows)
    return rows, columns


def compact_panels(present, shape, spacing, title, bars, column_cap=None):
    from matplotlib import pyplot as plt

    # Each orientation has the same display scale in mm. Giving axes their
    # actual aspect keeps them adjacent without stretching any image plane.
    sizes = {}
    for orientation, _ in present:
        width, height = (shape[axis] * spacing[axis] for axis in range(3) if axis != ORIENTATIONS[orientation][1])
        sizes[orientation] = width, height
    scale = 3.2 / max(max(size) for size in sizes.values())
    rows = []
    for orientation, views in present:
        width, height = sizes[orientation]
        if len(views) <= 15:
            _, columns = balanced_grid(len(views), min(5, column_cap or 5))
        else:
            # Favor a wide overview for dense runs. A physically narrow slice
            # needs more columns than a wide slice for the same mosaic aspect.
            def grid_error(columns):
                row_count = math.ceil(len(views) / columns)
                aspect = columns * width / (row_count * height)
                unused = (columns * row_count - len(views)) / len(views)
                return abs(math.log(aspect / 1.4)) + unused * 0.25

            columns = min(range(1, min(column_cap or 10, len(views)) + 1), key=grid_error)
        for start in range(0, len(views), columns):
            rows.append((views[start : start + columns], width * scale, height * scale))

    border = 0.12
    image_width = max(len(views) * width for views, width, _ in rows)
    fig_width = image_width + 2 * border
    title_height = 0.38 if title else 0
    slice_label_height = 0.36
    bars_per_row = 2 if image_width >= 4.5 else 1
    bar_rows = math.ceil(bars / bars_per_row)
    fig_height = sum(height + slice_label_height for _, _, height in rows) + 2 * border + title_height + 0.57 * bar_rows
    fig = plt.figure(figsize=(fig_width, fig_height), facecolor="black")
    top = fig_height - border - title_height
    panels = []
    for views, width, height in rows:
        top -= height + slice_label_height
        for column, view in enumerate(views):
            panel = fig.add_axes(((border + column * width) / fig_width, top / fig_height,
                                  width / fig_width, height / fig_height))
            panels.append((panel, view))
    scales = []
    for i in range(bars):
        row, col = divmod(i, bars_per_row)
        columns = min(bars_per_row, bars - row * bars_per_row)
        span = image_width / columns
        scales.append(fig.add_axes(((border + span * (col + 0.14)) / fig_width,
                                    (border + 0.41 + 0.57 * row) / fig_height,
                                    0.72 * span / fig_width, 0.09 / fig_height)))
    return fig, panels, scales


# Compare in double precision like the viewer. Otherwise NumPy may round
# the cutoff down to a float32 voxel value before comparing. A ufunc loop
# avoids making a full float64 copy of the volume.
_LIMIT_COMPARISON = (np.float64, np.float64, np.bool_)


def trim_exterior_padding(volume, low, high, protected=None):
    # Missing voxels are transparent and can connect padding to the edge.
    candidates = np.ascontiguousarray((volume == 0) | ~np.isfinite(volume))
    if 0 < low < high:
        candidates |= np.less(volume, low, signature=_LIMIT_COMPARISON)
    if protected is not None:
        candidates &= protected != 1
    if not candidates.any():
        return volume
    outside = np.zeros(volume.shape, dtype=bool)
    rays = np.empty_like(outside)
    axes = [(axis, size, math.prod(volume.shape[axis + 1:])) for axis, size in enumerate(volume.shape) if size > 1]
    for axis, _, _ in axes:
        # Sweep straight paths from the faces in linear time. Most volume
        # padding is reached here without putting individual voxels in a queue.
        np.logical_and.accumulate(candidates, axis=axis, out=rays)
        outside |= rays
        np.logical_and.accumulate(np.flip(candidates, axis), axis=axis, out=np.flip(rays, axis))
        outside |= rays
    if not outside.any():
        return volume
    candidates[outside] = False
    if not candidates.any():
        return np.ma.masked_array(volume, outside)
    # Continue from the unreached boundary. Each remaining voxel enters the
    # frontier at most once, including inside narrow or winding paths.
    rays.fill(False)
    for axis, _, _ in axes:
        next_to_edge = np.moveaxis(rays, axis, 0)
        reached = np.moveaxis(outside, axis, 0)
        next_to_edge[1:] |= reached[:-1]
        next_to_edge[:-1] |= reached[1:]
    frontier = np.flatnonzero(rays & candidates)
    available = candidates.ravel()
    hidden = outside.ravel()
    while frontier.size:
        available[frontier] = False
        hidden[frontier] = True
        following = []
        for _, size, stride in axes:
            index = (frontier // stride) % size
            for neighbor in (frontier[index > 0] - stride, frontier[index + 1 < size] + stride):
                neighbor = neighbor[available[neighbor]]
                available[neighbor] = False
                following.append(neighbor)
        frontier = np.concatenate(following)
    return np.ma.masked_array(volume, outside)


def fill_panel_gaps(fig, image_axes, dpi):
    fig.canvas.draw()
    boxes = [axis.get_position() for axis in image_axes]
    epsilon_x = 2.0 / (fig.get_figwidth() * dpi)
    epsilon_y = 2.0 / (fig.get_figheight() * dpi)

    for index, first in enumerate(boxes):
        for second in boxes[index + 1 :]:
            overlap_y = min(first.y1, second.y1) - max(first.y0, second.y0)
            overlap_x = min(first.x1, second.x1) - max(first.x0, second.x0)

            if overlap_y >= 0.8 * min(first.height, second.height):
                left, right = (first, second) if first.x0 <= second.x0 else (second, first)
                gap = right.x0 - left.x1
                if 0 < gap <= 0.15 * min(first.width, second.width):
                    fig.add_artist(
                        Rectangle(
                            (left.x1 - epsilon_x, max(first.y0, second.y0) - epsilon_y),
                            gap + 2 * epsilon_x,
                            overlap_y + 2 * epsilon_y,
                            transform=fig.transFigure,
                            facecolor="black",
                            edgecolor="none",
                            zorder=-1,
                        )
                    )
            elif overlap_x >= 0.8 * min(first.width, second.width):
                lower, upper = (first, second) if first.y0 <= second.y0 else (second, first)
                gap = upper.y0 - lower.y1
                if 0 < gap <= 0.15 * min(first.height, second.height):
                    fig.add_artist(
                        Rectangle(
                            (max(first.x0, second.x0) - epsilon_x, lower.y1 - epsilon_y),
                            overlap_x + 2 * epsilon_x,
                            gap + 2 * epsilon_y,
                            transform=fig.transFigure,
                            facecolor="black",
                            edgecolor="none",
                            zorder=-1,
                        )
                    )


def signed_visible(magnitude, threshold):
    reaches_limit = np.greater_equal(magnitude, threshold, signature=_LIMIT_COMPARISON)
    return np.isfinite(magnitude) & (magnitude > 0) & reaches_limit


def signed_overlay_arrays(overlay, mask, threshold, signed_max):
    visible_mask = np.ones(overlay.shape, dtype=bool) if mask is None else mask == 1
    absolute = np.abs(overlay)
    eligible = visible_mask & signed_visible(absolute, threshold)
    if not np.any(eligible):
        raise ValueError(
            "signed overlay has no visible nonzero values at or above "
            f"--signed-threshold {threshold:g}"
        )
    positive = np.where(
        eligible & (overlay > 0), np.clip(overlay, threshold, signed_max), np.nan
    )
    negative_magnitude = np.where(
        eligible & (overlay < 0), np.clip(absolute, threshold, signed_max), np.nan
    )
    return positive, negative_magnitude


def resolve_signed_max(overlay, mask, threshold, requested_max):
    visible_mask = np.ones(overlay.shape, dtype=bool) if mask is None else mask == 1
    absolute = np.abs(overlay)
    eligible = visible_mask & signed_visible(absolute, threshold)
    if not np.any(eligible):
        raise ValueError(
            "signed overlay has no visible nonzero values at or above "
            f"--signed-threshold {threshold:g}"
        )
    if requested_max is not None:
        return float(requested_max)
    return float(absolute[eligible].max())


def signed_mosaic_overlays(volume, window, name):
    threshold = window["signed_threshold"]
    absolute = np.abs(volume)
    visible = signed_visible(absolute, threshold)
    if not visible.any():
        return []
    peak = window["signed_max"] or float(absolute[visible].max())
    high = max(peak, np.nextafter(float(threshold), np.inf))
    layers = []
    if np.any(visible & (volume < 0)):
        negative = np.where(visible & (volume < 0), volume, np.nan)
        palette = LinearSegmentedColormap.from_list("signed_negative_green_blue", ["lime", "blue"])
        layers.append(MosaicOverlay(negative, palette, -high, -threshold, window["opacity"], f"{name} · Negative"))
    if np.any(visible & (volume > 0)):
        positive = np.where(visible & (volume > 0), volume, np.nan)
        palette = LinearSegmentedColormap.from_list("signed_positive_red_yellow", ["red", "yellow"])
        layers.append(MosaicOverlay(positive, palette, threshold, high, window["opacity"], f"{name} · Positive"))
    return layers


def render(args, underlay, overlay, mask, views, vmin, vmax, signed_max=None, empty_overlay=False,
           stack=(), base_opacity=1, stack_notices=(), stack_status=None):
    # Importing pyplot scans installed fonts on a cold cache. Interactive,
    # table and builder sessions do not need the renderer until Mosaic opens.
    from matplotlib import pyplot as plt

    max_columns = 5
    grouped_views = {
        orientation: [view for view in views if view.orientation == orientation]
        for orientation in ORIENTATIONS
    }
    present = [(orientation, row_views) for orientation, row_views in grouped_views.items() if row_views]
    equal_counts = len(present) > 1 and len({len(row_views) for _, row_views in present}) == 1
    compact = getattr(args, "compact_mosaic", False)
    underlay_low = getattr(args, "underlay_vmin", None)
    underlay_high = getattr(args, "underlay_vmax", None)
    if underlay_low is None or underlay_high is None:
        auto_low, auto_high = workspace_limits(underlay) if compact else compute_underlay_limits(underlay)
        underlay_low = auto_low if underlay_low is None else underlay_low
        underlay_high = auto_high if underlay_high is None else underlay_high
    single_image = getattr(args, "single_image", False)
    single = single_image or empty_overlay
    signed = args.signed_overlay and not empty_overlay
    column_cap = getattr(args, "column_cap", None)
    stack_maps = [(layer, trim_exterior_padding(layer.volume, layer.low, layer.high) if layer.trim_padding else layer.volume,
                   plt.get_cmap(layer.cmap).with_extremes(bad=(0, 0, 0, 0)),
                   Normalize(vmin=layer.low, vmax=layer.high)) for layer in stack]
    overlay_norm = Normalize(vmin=vmin, vmax=vmax) if not signed else None
    overlay_cmap = plt.get_cmap(args.overlay_cmap).copy() if not signed else None
    if overlay_cmap is not None:
        overlay_cmap = overlay_cmap.with_extremes(bad=(0, 0, 0, 0))
    underlay_cmap = plt.get_cmap(args.underlay_cmap)
    if empty_overlay and single_image:
        underlay_low, underlay_high, underlay_cmap = 0.0, 1.0, plt.get_cmap("gray")
    show_black_padding = compact and any(underlay_cmap(Normalize(underlay_low, underlay_high)(0))[:3])
    if compact:
        underlay_cmap = underlay_cmap.with_extremes(bad="black")
    base_display = trim_exterior_padding(underlay, underlay_low, underlay_high, mask) if show_black_padding else underlay
    colored_overlay = overlay
    if compact and mask is None and not single and not signed:
        colored_overlay = trim_exterior_padding(overlay, vmin, vmax)
    if signed:
        positive, negative_magnitude = signed_overlay_arrays(
            overlay, mask, args.signed_threshold, signed_max
        )
        normalization_max = max(signed_max, np.nextafter(args.signed_threshold, np.inf))
        positive_norm = Normalize(vmin=args.signed_threshold, vmax=normalization_max)
        negative_norm = Normalize(vmin=args.signed_threshold, vmax=normalization_max)
        positive_cmap = LinearSegmentedColormap.from_list(
            "signed_positive_red_yellow", ["red", "yellow"]
        )
        negative_cmap = LinearSegmentedColormap.from_list(
            "signed_negative_blue_green", ["blue", "lime"]
        )
        positive_cmap = positive_cmap.with_extremes(bad=(0, 0, 0, 0))
        negative_cmap = negative_cmap.with_extremes(bad=(0, 0, 0, 0))
        shown_signs = set()
        for view in views:
            if np.isfinite(extract_plane(positive, view.orientation, view.voxel_index)).any():
                shown_signs.add("positive")
            if np.isfinite(extract_plane(negative_magnitude, view.orientation, view.voxel_index)).any():
                shown_signs.add("negative")
    image_axes = []

    def draw_panel(panel, view, title):
        image_axes.append(panel)
        plane = extract_plane(base_display, view.orientation, view.voxel_index)
        panel.imshow(
            plane,
            cmap=underlay_cmap,
            vmin=underlay_low,
            vmax=underlay_high,
            alpha=base_opacity,
            interpolation="nearest",
        )
        if signed:
            panel.imshow(
                extract_plane(negative_magnitude, view.orientation, view.voxel_index),
                cmap=negative_cmap,
                norm=negative_norm,
                alpha=args.overlay_alpha,
                interpolation="nearest",
            )
            panel.imshow(
                extract_plane(positive, view.orientation, view.voxel_index),
                cmap=positive_cmap,
                norm=positive_norm,
                alpha=args.overlay_alpha,
                interpolation="nearest",
            )
        elif not single:
            plane = extract_plane(colored_overlay, view.orientation, view.voxel_index)
            if mask is not None:
                plane = np.ma.masked_where(extract_plane(mask, view.orientation, view.voxel_index) != 1, plane)
            elif not compact:
                plane = np.ma.masked_equal(plane, 0)
            panel.imshow(
                plane,
                cmap=overlay_cmap,
                norm=overlay_norm,
                alpha=args.overlay_alpha,
                interpolation="nearest",
            )
        for layer, rendered, palette, norm in stack_maps:
            plane = extract_plane(rendered, view.orientation, view.voxel_index)
            panel.imshow(plane, cmap=palette, norm=norm, alpha=layer.opacity, interpolation="nearest")
        spacing = getattr(args, "plane_spacing", None)
        if spacing is not None:
            remaining = [spacing[i] for i in range(3) if i != ORIENTATIONS[view.orientation][1]]
            panel.set_aspect(remaining[1] / remaining[0])
        panel.axis("off")
        outside_plane = compact
        caption = panel.text(
            0.5,
            1.0 if outside_plane else 0.985,
            title,
            ha="center",
            va="bottom" if outside_plane else "top",
            color="white",
            fontsize=22 if outside_plane else 10,
            transform=panel.transAxes,
            zorder=5,
        )
        if outside_plane:
            fit_label(fig, caption, panel.get_position(original=True).width * fig.get_figwidth())

    figure_title = args.title
    if len(present) == 1:
        orientation = present[0][0]
        orientation_name = ORIENTATION_NAMES[orientation].capitalize()
        if orientation in {"A", "C"}:
            orientation_name += " (neurological orientation)"
        figure_title = f"{args.title} | {orientation_name}" if args.title else orientation_name

    notices = []
    missing_overlay = not np.isfinite(overlay).all()
    if empty_overlay:
        role = "source" if single_image else "overlay"
        if missing_overlay and not np.isfinite(overlay).any():
            notices.append(f"{role.capitalize()} contains no finite voxels")
        else:
            qualifier = "finite " if missing_overlay else ""
            notices.append(f"All {qualifier}{role} voxels are zero")
    if missing_overlay or (not single_image and not np.isfinite(underlay).all()):
        notices.append("Nonfinite voxels omitted")
    notices.extend(stack_notices)
    figure_title = " | ".join(filter(None, [figure_title, *dict.fromkeys(notices)]))

    if compact:
        bar_count = (len(shown_signs) if signed else int(not single)) + len(stack_maps)
        reserve_title = bool(figure_title) or getattr(args, "paired_mosaic", False)
        fig, panels, scales = compact_panels(
            present, underlay.shape, args.plane_spacing, reserve_title, bar_count, column_cap
        )
        scales = iter(scales)
        for panel, view in panels:
            prefix = f"{view.orientation} {view.axis}=" if len(present) > 1 else ""
            draw_panel(panel, view, f"{prefix}{view.mm_position:+.1f} mm")
    elif len(present) > 1 and not equal_counts:
        flat_views = [view for _, row_views in present for view in row_views]
        n_rows, columns = balanced_grid(len(flat_views), max_columns)
        layout_rows = [flat_views[start : start + columns] for start in range(0, len(flat_views), columns)]
        fig = plt.figure(figsize=(3.2 * columns, 3.2 * len(layout_rows)), constrained_layout=True)
        grid = fig.add_gridspec(len(layout_rows), columns, wspace=0, hspace=0)
        for row, row_views in enumerate(layout_rows):
            for column, view in enumerate(row_views):
                panel = fig.add_subplot(grid[row, column])
                axis_name = ORIENTATIONS[view.orientation][0]
                draw_panel(panel, view, f"{view.orientation} {axis_name}={view.mm_position:+.1f} mm")
            for column in range(len(row_views), columns):
                empty_axis = fig.add_subplot(grid[row, column])
                empty_axis.axis("off")
    elif len(present) == 1:
        orientation, orientation_views = present[0]
        n_rows, columns = balanced_grid(len(orientation_views), max_columns)
        layout_rows = [
            orientation_views[start : start + columns]
            for start in range(0, len(orientation_views), columns)
        ]
        fig = plt.figure(figsize=(3.2 * columns, 3.2 * n_rows), constrained_layout=True)
        grid = fig.add_gridspec(n_rows, columns, wspace=0, hspace=0)
        for row, row_views in enumerate(layout_rows):
            for column, view in enumerate(row_views):
                panel = fig.add_subplot(grid[row, column])
                draw_panel(panel, view, f"{view.mm_position:+.1f} mm")
            for column in range(len(row_views), columns):
                empty_axis = fig.add_subplot(grid[row, column])
                empty_axis.axis("off")
    else:
        layout_rows = []
        for orientation, orientation_views in present:
            for start in range(0, len(orientation_views), max_columns):
                layout_rows.append((orientation, orientation_views[start : start + max_columns], start == 0))
        columns = max(len(row_views) for _, row_views, _ in layout_rows)
        label_width = 0.65
        fig = plt.figure(figsize=(3.2 * columns + label_width, 3.2 * len(layout_rows)), constrained_layout=True)
        grid = fig.add_gridspec(
            len(layout_rows),
            columns + 1,
            width_ratios=[label_width] + [1.0] * columns,
            wspace=0,
            hspace=0,
        )
        for row, (orientation, row_views, show_label) in enumerate(layout_rows):
            label_axis = fig.add_subplot(grid[row, 0])
            label_axis.axis("off")
            if show_label:
                label = (
                    ORIENTATION_NAMES[orientation]
                    if len(present) == 1
                    else f"{orientation} ({ORIENTATIONS[orientation][0]}, mm)"
                )
                label_axis.text(1.0, 0.5, label, ha="right", va="center", color="white", transform=label_axis.transAxes)
            for column, view in enumerate(row_views):
                panel = fig.add_subplot(grid[row, column + 1])
                title = f"{view.mm_position:+.1f} mm"
                draw_panel(panel, view, title)
            for column in range(len(row_views), columns):
                empty_axis = fig.add_subplot(grid[row, column + 1])
                empty_axis.axis("off")

    def add_colorbar(scalar_map, pad, label=""):
        if compact:
            bar = fig.colorbar(scalar_map, cax=next(scales), orientation="horizontal", label=label)
            bar.ax.xaxis.label.set_color("white")
            bar.ax.xaxis.get_offset_text().set_color("white")
        else:
            bar = fig.colorbar(scalar_map, ax=image_axes, shrink=0.82, pad=pad, label=label)
            bar.ax.yaxis.label.set_color("white")
            bar.ax.yaxis.get_offset_text().set_color("white")
        bar.ax.set_facecolor("black")
        bar.ax.tick_params(colors="white")

    if signed:
        if "negative" in shown_signs:
            negative_vmax = -args.signed_threshold
            if negative_vmax <= -signed_max:
                negative_vmax = np.nextafter(negative_vmax, np.inf)
            negative_scalar = ScalarMappable(
                norm=Normalize(vmin=-signed_max, vmax=negative_vmax),
                cmap=negative_cmap.reversed(),
            )
            negative_scalar.set_array([])
            add_colorbar(negative_scalar, 0.02, "Negative")
        if "positive" in shown_signs:
            positive_scalar = ScalarMappable(norm=positive_norm, cmap=positive_cmap)
            positive_scalar.set_array([])
            add_colorbar(positive_scalar, 0.08, "Positive")
    elif not single:
        scalar_map = ScalarMappable(norm=overlay_norm, cmap=overlay_cmap)
        scalar_map.set_array([])
        add_colorbar(scalar_map, 0.02)
    for layer, _, palette, norm in stack_maps:
        add_colorbar(ScalarMappable(norm=norm, cmap=palette), 0.02, layer.label)
    if figure_title:
        title = fig.suptitle(figure_title, fontsize=14, color="white")
        if compact:
            title.set_y(1 - 0.10 / fig.get_figheight())
            fit_label(fig, title, fig.get_figwidth() - 0.24)
    if not compact:
        fig.get_layout_engine().set(
            w_pad=0,
            h_pad=0,
            wspace=0,
            hspace=0,
            rect=(0.01, 0.01, 0.99, 0.93),
        )
        fill_panel_gaps(fig, image_axes, args.dpi)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    metadata = {"VoxelQC-stack-status": json.dumps(stack_status)} if stack_status else None
    fig.savefig(args.output, dpi=args.dpi, bbox_inches=None if compact else "tight", facecolor="black", transparent=False,
                metadata=metadata)
    plt.close(fig)


def fit_label(fig, label, width_inches):
    available = width_inches * fig.dpi
    actual = label.get_window_extent(fig.canvas.get_renderer()).width
    if actual > available:
        label.set_fontsize(label.get_fontsize() * available / actual)


def validate_args(args):
    if args.n_slices <= 0:
        raise ValueError("--n-slices must be positive")
    if args.min_active_percent < 0:
        raise ValueError("--min-active-percent must be >= 0")
    if args.min_active_voxels < 0:
        raise ValueError("--min-active-voxels must be >= 0")
    if not 0 <= args.overlay_alpha <= 1:
        raise ValueError("--overlay-alpha must be between 0 and 1")
    if args.dpi <= 0:
        raise ValueError("--dpi must be positive")
    if not np.isfinite(args.signed_threshold) or args.signed_threshold < 0:
        raise ValueError("--signed-threshold must be finite and >= 0")
    if args.signed_max is not None and (
        not np.isfinite(args.signed_max) or args.signed_max <= args.signed_threshold
    ):
        raise ValueError("--signed-max must be finite and greater than --signed-threshold")
    if args.signed_overlay:
        if args.vmin is not None or args.vmax is not None:
            raise ValueError("--vmin and --vmax cannot be used with --signed-overlay")
    elif args.signed_max is not None or args.signed_threshold != 0:
        raise ValueError("--signed-threshold and --signed-max require --signed-overlay")


def process_single(args, print_result=True):
    _, overlay_img, _, underlay, overlay, mask = load_and_validate(args)
    shape = tuple(overlay.shape)
    affine = overlay_img.affine
    for name, default in DEFAULTS.items():
        if getattr(args, name) is None:
            setattr(args, name, default)
    validate_args(args)
    validate_mask_coverage(overlay, mask)
    empty_overlay = not np.any(np.isfinite(overlay) & (overlay != 0))
    manual_supplied = any(x is not None for x in (args.sagittal_mm, args.coronal_mm, args.axial_mm))
    if manual_supplied:
        views, selection_method = manual_views(args, affine, shape), "manual"
    else:
        views = automatic_axial_views(underlay if empty_overlay else overlay, mask, affine, args.n_slices,
                                      args.min_active_percent, args.min_active_voxels)
        selection_method = "automatic"
    if not views:
        raise ValueError("no views were selected")
    if empty_overlay:
        vmin, vmax, signed_max = 0.0, 1.0, None
    elif args.signed_overlay:
        signed_max = resolve_signed_max(
            overlay, mask, args.signed_threshold, args.signed_max
        )
        if signed_max < args.signed_threshold:
            raise ValueError("--signed-max must be >= --signed-threshold")
        vmin = vmax = None
    else:
        signed_max = None
        vmin, vmax = compute_display_limits(overlay, mask, args.vmin, args.vmax)
    render(args, underlay, overlay, mask, views, vmin, vmax, signed_max, empty_overlay)
    if print_result:
        print(
            json.dumps(
                {
                    "output": str(args.output),
                    "views": [view.__dict__ for view in views],
                    "vmin": vmin,
                    "vmax": vmax,
                    "signed_max": signed_max,
                },
                indent=2,
            )
        )


def validate_cli_paths(args):
    if args.input is not None:
        if not args.input.is_dir():
            raise ValueError(f"--input must be a directory: {args.input}")
        if args.patterns is None:
            raise ValueError("folder input requires --patterns FILE")
        if args.underlay is not None or args.overlay is not None:
            raise ValueError("folder input cannot be combined with --underlay or --overlay")
        return "folder"
    if args.patterns is not None:
        raise ValueError("--patterns requires --input DIRECTORY")
    if args.underlay is None or args.overlay is None:
        raise ValueError("single-file usage requires --underlay FILE and --overlay FILE")
    for label, path in (("underlay", args.underlay), ("overlay", args.overlay), ("mask", args.mask)):
        if path is not None and not is_nifti_path(path):
            raise ValueError(f"{label} must end in .nii or .nii.gz")
    return "single"


def process_folder(args):
    sections = parse_patterns(args.patterns)
    processed = 0
    skipped = 0
    errors = 0
    for section_name, section in sections.items():
        cases, discovery_skipped = discover_section_cases(args.input, section_name, section)
        skipped += discovery_skipped
        if not cases:
            print(f"[{section_name}] no matches found; skipping")
            if discovery_skipped == 0:
                skipped += 1
            continue
        for match in cases:
            case_args = build_case_args(args, section, match, args.output)
            try:
                process_single(case_args, print_result=False)
                print(f"[{section_name}] processed {match['case']}: {case_args.output}")
                processed += 1
            except (FileNotFoundError, ValueError, OSError) as exc:
                print(f"[{section_name}] ERROR {match['case']}: {exc}")
                errors += 1
    print(f"processed={processed} skipped={skipped} errors={errors}")
    return 0 if errors == 0 else 1


def main() -> int:
    args = parse_args()
    workflow = validate_cli_paths(args)
    if workflow == "folder":
        return process_folder(args)
    for name, default in DEFAULTS.items():
        if getattr(args, name) is None:
            setattr(args, name, default)
    validate_args(args)
    process_single(args)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (FileNotFoundError, ValueError) as exc:
        raise SystemExit(f"ERROR: {exc}") from exc
