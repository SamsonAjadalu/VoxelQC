"""Header-only geometry checks, lazy pixel reads, and atomic render caching."""
import gzip
import hashlib
import math
import os
import shutil
import tempfile
import zlib
from argparse import Namespace
from contextlib import nullcontext
from functools import lru_cache
from pathlib import Path
from threading import Lock

import nibabel as nib
import numpy as np
from PIL import Image

from .catalog import digest, newer_than, version
from .file_locks import cache_lock
from .config import RENDER, mosaic, render_settings
from .reference_data import reference_id

RENDERER = digest([Path(mosaic.__file__).read_text(), Path(__file__).read_text(),
                   mosaic.matplotlib.__version__, nib.__version__, np.__version__])
draw_lock = Lock()


def wide_integer(dtype):
    return dtype.kind in "iu" and dtype.itemsize >= 4


def checked_integers(values):
    if wide_integer(values.dtype) and values.dtype.itemsize == 8 and (
            np.any(values > 2**53 - 1) or (values.dtype.kind == "i" and np.any(values < -(2**53 - 1)))):
        raise ValueError("Image contains integers outside the exact 53-bit range")
    return values


def image_values(image, frame=None):
    proxy = image.dataobj
    # Validate wide integers before the proxy applies scaling, which can round
    # an out-of-range integer even when the resulting physical value is small.
    # Use the trace and viewer's float64 range for all scaled integers. Letting
    # the proxy choose float128 on some platforms can make an overflowed scan
    # look finite to Mosaic, generated metrics and the Pass check.
    if proxy.dtype.kind in "iu" and hasattr(proxy, "get_unscaled") and (
            proxy.dtype.itemsize == 8 or (proxy.slope, proxy.inter) != (1, 0)):
        raw = proxy.get_unscaled() if frame is None else proxy._get_unscaled((..., frame))
        values = checked_integers(raw).astype(np.float64)
        with np.errstate(over="ignore", invalid="ignore"):
            values *= proxy.slope
            values += proxy.inter
        return values
    return checked_integers(np.asanyarray(proxy if frame is None else proxy[..., frame]))


def float_view_values(img):
    # NiiVue's integer conversion drops the final voxel for these storage types.
    values = checked_integers(img.dataobj.get_unscaled())
    return values.reshape(mosaic.spatial_shape(img)).astype(np.float64)


def _checked_volume(path):
    """Treat malformed header fields as errors in this image, including for direct asset reads."""
    try:
        img = mosaic.load_volume(path)
    except (EOFError, gzip.BadGzipFile, zlib.error) as exc:
        # NiBabel can inflate the first block before validate_payload runs.
        raise ValueError(f"{Path(path).name} has an incomplete or invalid compressed volume") from exc
    except KeyError as exc:
        # MGHHeader.get_data_dtype looks up the on-disk code directly.
        if Path(path).suffix.lower() not in {".mgh", ".mgz"}:
            raise
        raise ValueError(f"{Path(path).name} has an invalid MGH datatype code ({exc})") from exc
    except (nib.spatialimages.HeaderDataError, nib.spatialimages.HeaderTypeError, OverflowError) as exc:
        # An infinite NIfTI vox_offset overflows when NiBabel builds the proxy.
        raise ValueError(f"{Path(path).name} has an invalid image header: {exc}") from exc
    if any(size <= 0 for size in img.shape):
        raise ValueError(f"{Path(path).name} has invalid image dimensions: {img.shape}")
    try:
        units = img.header.get_xyzt_units()
    except KeyError as exc:
        # NiBabel looks up spatial and temporal codes separately and raises
        # KeyError with only the unrecognized bit field.
        code = int(img.header["xyzt_units"])
        raise ValueError(f"{Path(path).name} has an invalid NIfTI xyzt_units code ({code})") from exc
    if not np.isfinite(img.affine).all() or abs(np.linalg.det(img.affine[:3, :3])) < 1e-10:
        raise ValueError("Invalid spatial transform")
    # A nearly collinear affine can have a large determinant yet lose an axis
    # when NiBabel derives the orientation from its normalized columns.
    axes = nib.aff2axcodes(img.affine)
    if None in axes:
        raise ValueError("Invalid spatial transform: incomplete axis orientation")
    return img, units, "".join(axes)


@lru_cache(maxsize=256)
def validate_payload(stamp, *, index_only=False):
    """Check the on-disk voxel extent without materializing a volume."""
    path = Path(stamp[0])
    img, _, _ = _checked_volume(path)
    if not index_only and "source_spacing" in img.extra and not img.header["sform_code"]:
        raise ValueError("Invalid voxel spacing without an independent coded sform")
    proxy = img.dataobj
    expected = proxy.offset + math.prod(proxy.shape) * proxy.dtype.itemsize
    if path.name.lower().endswith((".nii.gz", ".mgz")):
        # Check the gzip trailer as well as the number of uncompressed bytes.
        size = 0
        try:
            with gzip.open(path, "rb") as source:
                while block := source.read(1024 * 1024):
                    size += len(block)
        except (EOFError, gzip.BadGzipFile, zlib.error) as exc:
            raise ValueError(f"{path.name} has an incomplete or invalid compressed volume") from exc
    else:
        size = stamp[1]
    if size < expected:
        raise ValueError(f"{path.name} has an incomplete voxel payload ({size:,} of {expected:,} bytes)")
    if version(path) != stamp:
        raise ValueError("Source image changed while checking the volume")


def image_identity(stamp):
    # Built-ins move when a wheel is reinstalled. Only these small, shared
    # assets use content identity. User scans retain their strict file stamps.
    if len(stamp) == 5 and (key := reference_id(stamp[0])):
        try:
            return ("reference", key, file_checksum(tuple(stamp)))
        except (OSError, ValueError):
            # A missing or changing asset cannot prove an earlier review still applies.
            return ("unavailable reference", key, stamp)
    return stamp


@lru_cache(maxsize=64)
def header(stamp, allow_series=False):
    img, (unit, time_unit), axes = _checked_volume(stamp[0])
    if img.get_data_dtype().kind not in "biuf":
        raise ValueError(f"Expected a scalar real-valued volume, found {img.get_data_dtype().name}")
    frames = 1
    if allow_series and isinstance(img, (nib.Nifti1Image, nib.Nifti2Image)) and len(img.shape) == 4:
        frames = img.shape[3]
    shape = img.shape[:3] if frames > 1 else mosaic.spatial_shape(img)
    if unit not in {"mm", "unknown"}:
        raise ValueError(f"Expected spatial units in mm, found {unit}")
    qform, qcode = img.get_qform(coded=True)
    sform, scode = img.get_sform(coded=True)
    transforms_disagree = bool(qcode and scode and not np.allclose(
        qform, sform, atol=mosaic.AFFINE_ATOL, rtol=mosaic.AFFINE_RTOL))
    # The browser can otherwise choose a higher-coded qform or normalize a
    # rounded quaternion differently than the affine used for Mosaic and QC.
    # A coded sform is independent of pixdim. Only that matrix can
    # supply display spacing when the stored zooms are unusable.
    bad_spacing = "source_spacing" in img.extra
    canonical_sform = not scode or scode < qcode or bad_spacing
    fallback_transform = not (qcode or scode)
    converted = (canonical_sform or Path(stamp[0]).suffix.lower() in {".mgh", ".mgz"}
                 or wide_integer(img.get_data_dtype()))
    # Earlier Interactive views may have recorded coordinates on a different grid.
    identity = image_identity(stamp)
    revision = digest(identity)
    interactive_revision = (digest((identity, "centered coordinates")) if fallback_transform
                            else digest((identity, "canonical affine")) if canonical_sform else revision)
    time_scale = {"sec": 1, "msec": 1e-3, "usec": 1e-6}.get(time_unit)
    timing = {}
    if frames > 1 and time_scale is not None:
        seconds = float(img.header.get_zooms()[3]) * time_scale
        if np.isfinite(seconds) and seconds > 0:
            timing["seconds_per_frame"] = seconds
    spacing = tuple(float(value) if np.isfinite(value) and value > 0 else None
                    for value in img.extra.get("source_spacing", img.header.get_zooms()[:3]))
    return dict(conflicting=transforms_disagree, shape=shape, frames=frames, affine=img.affine.tolist(),
                axes=axes, unit=unit, space=int(scode or qcode),
                voxel_spacing=spacing, invalid_grid=bad_spacing and not bool(scode),
                data_type=img.get_data_dtype().name,
                qform_space=nib.nifti1.xform_codes.label[int(qcode)],
                sform_space=nib.nifti1.xform_codes.label[int(scode)],
                transforms_disagree=transforms_disagree, fallback_transform=fallback_transform,
                canonical_sform=canonical_sform,
                interactive_nifti=converted,
                source_revision=revision, interactive_revision=interactive_revision, **timing)


def view_header(stamp, allow_series):
    info = header(stamp, allow_series=allow_series)
    # A partial gzip read may yield plausible but corrupted voxels. Check
    # the stream once per version before displaying even the first frame.
    validate_payload(stamp)
    return info


def set_interactive_affine(image, affine, info):
    if info["canonical_sform"]:
        if None in info["voxel_spacing"]:
            image.header["pixdim"][1:4] = nib.affines.voxel_sizes(affine)
        image.set_sform(affine, code=info["space"] or "aligned")
        image.set_qform(None, code=0)


def space_incompatibility(a, b):
    if a.get("invalid_grid") or b.get("invalid_grid"):
        return "Invalid voxel spacing"
    if a["conflicting"] or b["conflicting"]:
        return "Conflicting coded transforms"
    if a["space"] <= 0 or b["space"] <= 0:
        return "Uncoded spatial transform"
    if a["space"] != b["space"]:
        return "Different coded coordinate spaces"
    if a["unit"] != "mm" or b["unit"] != "mm":
        return "Spatial units must be millimetres"
    return None


def aligned(a, b):
    return (space_incompatibility(a, b) is None and a["shape"] == b["shape"] and a["axes"] == b["axes"] and np.allclose(a["affine"], b["affine"],
                atol=mosaic.AFFINE_ATOL, rtol=mosaic.AFFINE_RTOL))


def stack_incompatibility(a, b):
    if reason := space_incompatibility(a, b):
        return reason

    def field(info):
        affine = np.asarray(info["affine"])
        half_size = np.asarray(info["shape"]) / 2
        center = nib.affines.apply_affine(affine, half_size - .5)
        return center, (affine[:3, :3] * half_size).T

    # Separating axis test for two affine voxel boxes. Pairs of half-edges
    # give the six face normals and nine possible edge-to-edge separators.
    center_a, edges_a = field(a)
    center_b, edges_b = field(b)
    edges = np.vstack((edges_a, edges_b))
    i, j = np.triu_indices(6, k=1)
    axes = np.cross(edges[i], edges[j])
    distance = np.abs(axes @ (center_b - center_a))
    radius = np.abs(axes @ edges.T).sum(axis=1)
    # Parallel edges have no separating axis. Mere contact has no volume.
    if np.any((radius > 0) & (distance >= radius)):
        return "Fields of view do not overlap"
    return None


def stack_compatible(a, b):
    return stack_incompatibility(a, b) is None


def resampling_plan(headers, base, overlays):
    layers = [layer for layer in overlays if not aligned(headers[base], headers[layer])]
    return {"method": "nearest", "target": base, "overlays": layers} if layers else None


def geometry(paths):
    geometry, errors = {}, {}
    for k in ("underlay", "overlay", "mask"):
        if k in paths:
            try:
                geometry[k] = view_header(version(paths[k]), allow_series=k != "mask")
            except (OSError, ValueError, nib.filebasedimages.ImageFileError) as exc:
                errors[k] = str(exc)
    def matches(k, reference="underlay"):
        return k in geometry and reference in geometry and aligned(geometry[reference], geometry[k])
    have_pair = "underlay" in geometry and "overlay" in geometry
    stack_error = stack_incompatibility(geometry["underlay"], geometry["overlay"]) if have_pair else None
    result = dict(headers=geometry, errors=errors, combined=bool(have_pair and stack_error is None),
                  aligned=bool(matches("overlay")), stack_error=stack_error,
                  mask=bool(matches("mask")), overlay_mask=bool(matches("mask", "overlay")))
    if "output" in paths:
        try:
            result["output_revision"] = digest(version(paths["output"]))
        except OSError:
            pass
    return result


def named_geometry(paths):
    headers, errors = {}, {}
    for image_id, path in paths.items():
        try:
            headers[image_id] = view_header(version(path), allow_series=True)
        except (OSError, ValueError, nib.filebasedimages.ImageFileError) as exc:
            errors[image_id] = str(exc)
    entries = list(headers.items())
    alignment = {image_id: [] for image_id, _ in entries}
    stackable = {image_id: [] for image_id, _ in entries}
    stack_errors = {image_id: {} for image_id, _ in entries}
    for index, (image_id, info) in enumerate(entries):
        for peer, peer_info in entries[:index]:
            if aligned(info, peer_info):
                alignment[image_id].append(peer)
                alignment[peer].append(image_id)
            if reason := stack_incompatibility(info, peer_info):
                stack_errors[image_id][peer] = reason
                stack_errors[peer][image_id] = reason
            else:
                stackable[image_id].append(peer)
                stackable[peer].append(image_id)
    return dict(headers=headers, errors=errors, alignment=alignment, stackable=stackable, stack_errors=stack_errors)


def settings_for(task, changes):
    # An empty text field removes a manual coordinate or optional limit.
    merged = dict(task["settings"])
    for key, value in changes.items():
        if key not in RENDER:
            raise ValueError(f"Unknown setting {key}")
        if value == "":
            merged.pop(key, None)
        else:
            merged[key] = value
    return render_settings({k: " ".join(map(str, v)) if isinstance(v, list) else v for k, v in merged.items()}, task["name"])


def validate_layer_settings(task, settings):
    numeric = {"low", "high", "opacity", "signed_threshold", "signed_max"}
    names = {image["id"]: image["name"] for image in task.get("images", ())}
    if not isinstance(settings, dict) or settings.keys() - names.keys():
        raise ValueError("Display settings must name a configured image")
    result = {}
    for image_id, overrides in settings.items():
        if not isinstance(overrides, dict) or overrides.keys() - numeric - {"cmap", "signed"}:
            raise ValueError(f"Unknown display setting for {names[image_id]}")
        values = {key: value for key, value in overrides.items() if value is not None}
        if "cmap" in values and (not isinstance(values["cmap"], str) or len(values["cmap"]) > 100):
            raise ValueError("Expected a colormap name")
        mosaic.validate_colormap(values.get("cmap"), names[image_id])
        if "signed" in values and type(values["signed"]) is not bool:
            raise ValueError("Signed display must be true or false")
        for key in numeric & values.keys():
            value = values[key]
            if type(value) not in (int, float) or abs(value) > float(np.finfo(np.float32).max) or not math.isfinite(value):
                raise ValueError(f"{key} must be a finite display value")
            values[key] = float(value)
        if not 0 <= values.get("opacity", 1) <= 1:
            raise ValueError("Opacity must be between 0 and 1")
        if values.get("low", -math.inf) >= values.get("high", math.inf):
            raise ValueError("Darkest must be less than Brightest")
        threshold = values.get("signed_threshold", task["settings"].get("signed_threshold", 0))
        peak = values.get("signed_max", task["settings"].get("signed_max", math.inf))
        if threshold < 0 or (peak is not None and peak <= threshold):
            raise ValueError("Signed threshold must be nonnegative and less than the signed maximum")
        result[image_id] = values
    return result


def named_window(settings, overrides, overlay=False, stacked=False):
    return {**dict(cmap=settings["overlay_cmap" if overlay else "underlay_cmap"],
                   low=settings.get("vmin" if overlay else "underlay_vmin"),
                   high=settings.get("vmax" if overlay else "underlay_vmax"),
                   opacity=settings["overlay_alpha"] if stacked else 1,
                   signed_threshold=settings["signed_threshold"], signed_max=settings["signed_max"]),
            **overrides, "signed": overlay and overrides.get("signed", settings["signed_overlay"])}


@lru_cache(maxsize=4)
def series_image(stamp):
    # Reuse the file proxy so forward reads on compressed runs can continue
    # from the current position. The proxy serializes seeks and reads.
    # On Windows a retained handle would prevent replacing or removing the
    # source and the decompressed trace cache after the request finishes.
    return mosaic.load_volume(stamp[0], keep_file_open=os.name != "nt")


def series_frame(path, index, mask=None, interactive=False):
    stamp = version(path)
    info = header(stamp, allow_series=True)
    if not 0 <= index < info["frames"] or info["frames"] == 1:
        raise ValueError("Frame is outside the 4D series")
    validate_payload(stamp)
    img = series_image(stamp)
    data = image_values(img, index)
    if interactive and wide_integer(data.dtype):
        data = data.astype(np.float64)
    if mask is not None:
        mask_stamp = version(mask)
        if not aligned(info, header(mask_stamp)):
            raise ValueError("Mask grid differs from volume")
        mask_data = image_values(mosaic.load_volume(mask)).reshape(info["shape"])
        validate_mask(mask_data)
        if np.isfinite(data).any():
            mosaic.validate_mask_coverage(data, mask_data)
        data = np.where((mask_data != 0) | ~np.isfinite(data), data, 0)
    frame = type(img)(data, img.affine, img.header.copy())
    frame.set_data_dtype(data.dtype)
    frame.header.set_slope_inter(1, 0)
    if interactive:
        set_interactive_affine(frame, img.affine, info)
    if version(path) != stamp or (mask is not None and version(mask) != mask_stamp):
        raise ValueError("Source image changed while reading the frame")
    return frame


def pixels(path, frame_index=None, allow_empty=False, canonical=True):
    image = mosaic.load_volume(path) if frame_index is None else series_frame(path, frame_index)
    shape = mosaic.spatial_shape(image)
    values = image_values(image).reshape(shape)
    image = type(image)(values, image.affine, image.header.copy())
    if canonical:
        image = nib.as_closest_canonical(image)
    data = np.asarray(image.dataobj, dtype=np.result_type(values.dtype, np.float32))
    if not allow_empty and not np.isfinite(data).any():
        raise ValueError(f"{path.name} contains no finite voxels")
    return image, data


def overlay_status(volume):
    finite = np.isfinite(volume)
    if not finite.any():
        return "no-finite"
    if not np.any(finite & (volume != 0)):
        return "empty"
    return None


STACK_MESSAGES = {"no-finite": "contains no finite voxels", "empty": "contains no nonzero finite voxels"}


def resample_nearest(volume, source_affine, target_image):
    """Sample source voxel centers in the target grid, leaving exterior transparent."""
    transform = np.linalg.solve(source_affine, target_image.affine)
    shape = target_image.shape[:3]
    result = np.full(shape, np.nan, dtype=volume.dtype)
    x, y = np.ogrid[:shape[0], :shape[1]]
    offsets = [row[0] * x + row[1] * y + row[3] for row in transform[:3]]
    source_shape = volume.shape
    # One plane at a time bounds temporary coordinate memory even for large MRI grids.
    for z in range(shape[2]):
        coords = [offset + transform[axis, 2] * z for axis, offset in enumerate(offsets)]
        inside = np.ones(shape[:2], dtype=bool)
        indices = []
        for coord, size in zip(coords, source_shape):
            # Solving even a pure 2:1 scaling in oblique coordinates can put
            # exact ties a few ulps below a half step or over a support face.
            # Snap only those ties before testing bounds and rounding in
            # native order. Keep genuinely exterior samples transparent.
            half = np.floor(coord) + .5
            coord = np.where(np.abs(coord - half) <= 8 * np.finfo(float).eps * size, half, coord)
            inside &= (coord >= -.5) & (coord <= size - .5)
            indices.append(np.clip(np.floor(coord + .5), 0, size - 1).astype(np.intp))
        plane = volume[tuple(indices)]
        result[:, :, z] = np.where(inside, plane, np.nan)
    return result


def validate_mask(mask):
    if not np.all((mask == 0) | (mask == 1)):
        raise ValueError("Mask must be binary")
    if not np.any(mask):
        raise ValueError("Mask contains no active voxels")


def draw(path, sources, mode, settings, paired=False, columns=None, frame_indices=None):
    frame_indices = frame_indices or {}
    args = Namespace(**{**dict.fromkeys(RENDER), **mosaic.DEFAULTS, **settings},
                     single_image=mode != "combined", compact_mosaic=True, paired_mosaic=paired,
                     column_cap=columns, output=path)
    role = "underlay" if mode == "combined" else mode
    image, base = pixels(sources[role], frame_indices.get(role))
    overlay = pixels(sources["overlay"], frame_indices.get("overlay"), allow_empty=True)[1] if mode == "combined" else base
    status = overlay_status(overlay)
    empty_overlay = status is not None
    stack_status = {"overlay": status} if status and mode in {"combined", "overlay"} else {}
    if mode == "overlay":
        args.underlay_cmap = args.overlay_cmap
        args.underlay_vmin, args.underlay_vmax = args.vmin, args.vmax
    mask = pixels(sources["mask"])[1] if "mask" in sources else None
    if mask is not None:
        validate_mask(mask)
    if mode == "combined" and status != "no-finite":
        mosaic.validate_mask_coverage(overlay, mask)
    args.signed_overlay = args.signed_overlay and mode != "underlay"
    if args.signed_overlay and mode == "overlay":
        args.overlay_alpha = 1
        args.underlay_cmap = "gray"
        args.underlay_vmin, args.underlay_vmax = 0, 1
    reference, reference_image = (base if empty_overlay else overlay), image
    if paired and mode == "overlay":
        reference_image, reference = pixels(sources["underlay"], frame_indices.get("underlay"))
    args.plane_spacing = nib.affines.voxel_sizes(reference_image.affine)
    if any((args.sagittal_mm, args.coronal_mm, args.axial_mm)):
        views = mosaic.manual_views(args, reference_image.affine, reference.shape)
    else:
        views = mosaic.automatic_axial_views(reference, mask, reference_image.affine, args.n_slices,
                                             args.min_active_percent, args.min_active_voxels)
    if empty_overlay or args.single_image or args.signed_overlay:
        limits = (0, 1)
    elif args.vmin is not None:
        limits = (args.vmin, args.vmax)
    else:
        limits = mosaic.workspace_limits(overlay, overlay=True, mask=mask)
    signed = None
    notices = []
    if args.signed_overlay and status != "no-finite":
        threshold = args.signed_threshold
        visible = mosaic.signed_visible(np.abs(overlay), threshold)
        if mask is not None:
            visible &= mask == 1
        if visible.any():
            signed = mosaic.resolve_signed_max(overlay, mask, threshold, args.signed_max)
        else:
            empty_overlay = True
            notices.append(f"No nonzero overlay values reach the signed threshold ({threshold:g})")
    shown_base = np.zeros_like(base) if args.signed_overlay and mode == "overlay" else base
    try:
        mosaic.render(args, shown_base, overlay, mask, views, *limits, signed, empty_overlay,
                      stack_notices=notices, stack_status=stack_status)
    finally:
        from matplotlib import pyplot
        pyplot.close("all")


def mosaic_limits(data, window, overlay=False):
    if window["low"] is not None and window["high"] is not None:
        return window["low"], window["high"]
    low, high = mosaic.workspace_limits(data, overlay=overlay)
    if window["low"] is not None:
        low = window["low"]
    if window["high"] is not None:
        high = window["high"]
    if low >= high:
        # One explicit end can lie outside the automatically computed range.
        if window["high"] is None:
            high = low + max(abs(low) * .01, 1)
        else:
            low = high - max(abs(high) * .01, 1)
    return low, high


def draw_named(path, sources, underlay, overlays, names, settings, layer_settings, frame_indices,
               columns, paired_reference, overlay_pane, resampling=None):
    options = {**dict.fromkeys(RENDER), **mosaic.DEFAULTS, **settings}
    base_window = named_window(options, layer_settings.get(underlay, {}), overlay=overlay_pane)
    base_frame = frame_indices.get(underlay)
    image, base = pixels(sources[underlay], base_frame, allow_empty=base_frame is not None)
    empty = not np.isfinite(base).any()
    base_low, base_high = mosaic_limits(np.zeros_like(base) if empty else base, base_window)
    notices = []
    stack_status = {}
    if empty:
        notices.append(f"{names[underlay]} contains no finite voxels")
        stack_status[underlay] = "no-finite"
    elif not np.isfinite(base).all():
        notices.append("Nonfinite voxels omitted")
    if overlay_pane and not empty and overlay_status(base) == "empty":
        notices.append(f"{names[underlay]} {STACK_MESSAGES['empty']}")
        stack_status[underlay] = "empty"
    stack = []
    overlay_layers = {}
    def add_signed(image_id, volume, window):
        signed = mosaic.signed_mosaic_overlays(volume, window, names[image_id])
        if not signed:
            notices.append(f"{names[image_id]} · No nonzero values reach the signed threshold ({window['signed_threshold']:g})")
        stack.extend(signed)

    if base_window["signed"] and not empty:
        add_signed(underlay, base, base_window)
    for image_id in overlays:
        window = named_window(options, layer_settings.get(image_id, {}), overlay=True, stacked=True)
        resampled = resampling is not None and image_id in resampling["overlays"]
        source_image, volume = pixels(sources[image_id], frame_indices.get(image_id), allow_empty=True,
                                      canonical=not resampled)
        if status := overlay_status(volume):
            notices.append(f"{names[image_id]} {STACK_MESSAGES[status]}")
            stack_status[image_id] = status
            continue
        if not window["opacity"]:
            continue
        start = len(stack)
        if window["signed"]:
            if resampled:
                # Use the native intensity range, including extrema outside the target.
                magnitude = np.abs(volume)
                visible = mosaic.signed_visible(magnitude, window["signed_threshold"])
                if window["signed_max"] is None and visible.any():
                    window["signed_max"] = float(magnitude[visible].max())
                volume = resample_nearest(volume, source_image.affine, image)
            add_signed(image_id, volume, window)
        else:
            low, high = mosaic_limits(volume, window, overlay=True)
            if resampled:
                # Padding is part of the source image, so determine it before
                # cropping to the target field of view (including enclosed zeros).
                volume = np.ma.filled(mosaic.trim_exterior_padding(volume, low, high), np.nan)
                volume = resample_nearest(volume, source_image.affine, image)
            stack.append(mosaic.MosaicOverlay(volume, window["cmap"], low, high, window["opacity"],
                                              names[image_id], trim_padding=not resampled))

        overlay_layers[image_id] = stack[start:]

    reference_image, reference = image, base
    if paired_reference is not None and paired_reference != underlay:
        reference_frame = frame_indices.get(paired_reference)
        reference_image, reference = pixels(sources[paired_reference], reference_frame,
                                            allow_empty=reference_frame is not None)
    # Keep panels at the same locations when a visible overlay is checked or hidden.
    if not np.isfinite(reference).any():
        reference = np.zeros_like(reference)
    args = Namespace(**{**options, "signed_overlay": False, "underlay_cmap": base_window["cmap"],
                        "underlay_vmin": base_low, "underlay_vmax": base_high},
                     single_image=True, compact_mosaic=True, paired_mosaic=paired_reference is not None,
                     column_cap=columns, output=path, plane_spacing=nib.affines.voxel_sizes(reference_image.affine))
    if any((args.sagittal_mm, args.coronal_mm, args.axial_mm)):
        views = mosaic.manual_views(args, reference_image.affine, reference.shape)
    else:
        views = mosaic.automatic_axial_views(reference, None, reference_image.affine, args.n_slices,
                                             args.min_active_percent, args.min_active_voxels)
    def has_signal(layer, view):
        plane = mosaic.extract_plane(layer.volume, view.orientation, view.voxel_index)
        return np.any(np.isfinite(plane) & (plane != 0))

    for image_id, layers in overlay_layers.items():
        if layers and not any(has_signal(layer, view) for layer in layers for view in views):
            notices.append(f"{names[image_id]} has no signal on the selected slices")
            stack_status[image_id] = "off-slice"
    if base_window["signed"]:
        args.underlay_cmap = "gray"
        args.underlay_vmin, args.underlay_vmax = 0, 1
        shown_base = np.zeros_like(base)
    else:
        shown_base = base
    try:
        mosaic.render(args, shown_base, shown_base, None, views, 0, 1, stack=stack,
                      base_opacity=base_window["opacity"], stack_notices=notices, stack_status=stack_status)
    finally:
        from matplotlib import pyplot
        pyplot.close("all")


@lru_cache(maxsize=256)
def _png_ok(stamp):
    try:
        with open(stamp[0], "rb") as stream:
            # Pillow verifies earlier chunks but stops before checking IEND's CRC.
            stream.seek(-12, os.SEEK_END)
            if stream.read() != b"\0\0\0\0IEND\xaeB\x60\x82":
                return False
            stream.seek(0)
            with Image.open(stream, formats=("PNG",)) as image:
                image.verify()
        return version(Path(stamp[0])) == stamp
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        return False


def png_ok(path):
    try:
        return _png_ok(version(path))
    except OSError:
        return False


@lru_cache(maxsize=256)
def file_checksum(stamp):
    path = Path(stamp[0])
    with path.open("rb") as source:
        checksum = hashlib.file_digest(source, "sha256").hexdigest()
    if version(path) != stamp:
        raise ValueError("Cached asset changed while checking its contents")
    return checksum


class Cache:
    def __init__(self, directory):
        self.root = directory
        directory.mkdir(parents=True, exist_ok=True)
        self.generated = 0

    def get(self, key, suffix, writer, valid, writer_lock=draw_lock):
        dest = self.root / (key + suffix)
        checksum_path = dest.with_name(dest.name + ".sha256")

        def matches():
            try:
                expected = checksum_path.read_text(encoding="ascii").strip()
                if not expected.startswith(key + " "):
                    return False
                stamp = version(dest)
                return (expected == f"{key} {file_checksum(stamp)}" and
                        valid(dest) and version(dest) == stamp)
            except (OSError, ValueError):
                return False

        if matches():
            return dest, "hit"
        # Bounded lock files and OS-released locks survive worker interruption.
        with cache_lock(self.root / (key[:2] + ".lock")):
            if matches():
                return dest, "hit"
            for stale in self.root.glob(key + ".tmp.*"):
                stale.unlink(missing_ok=True)
            fd, name = tempfile.mkstemp(dir=self.root, prefix=key + ".tmp.", suffix=suffix)
            os.close(fd)
            tmp = Path(name)
            tmp_checksum = tmp.with_name(tmp.name + ".sha256")
            try:
                with writer_lock:
                    writer(tmp)
                if not valid(tmp):
                    raise ValueError("Incomplete generated asset")
                tmp_checksum.write_text(f"{key} {file_checksum(version(tmp))}\n", encoding="ascii")
                tmp.replace(dest)
                tmp_checksum.replace(checksum_path)
                self.generated += 1
            finally:
                tmp.unlink(missing_ok=True)
                tmp_checksum.unlink(missing_ok=True)
        return dest, "generated"

    def voxel_trace(self, path, voxel, mask=None):
        original = path
        stamp = version(path)
        mask_stamp = version(mask) if mask is not None else None
        info = header(stamp, allow_series=True)
        if info["frames"] < 2 or any(not 0 <= i < n for i, n in zip(voxel, info["shape"])):
            raise ValueError("Select a voxel inside a 4D image")
        validate_payload(stamp)
        if path.name.lower().endswith(".nii.gz"):
            def decompress(dest):
                with gzip.open(path, "rb") as source, dest.open("wb") as target:
                    shutil.copyfileobj(source, target, length=1024 * 1024)
                if version(path) != stamp:
                    raise ValueError("Source image changed while opening the voxel trace")
            path = self.get(digest(("uncompressed-series", stamp)), ".nii", decompress,
                            lambda p: p.is_file() and p.stat().st_size > 0, nullcontext())[0]
        read_stamp = stamp if path == original else version(path)
        proxy = series_image(read_stamp).dataobj
        # With an uncompressed NIfTI, this is a memmap. Read the strided voxel
        # directly instead of asking the proxy to materialize adjacent planes.
        raw = checked_integers(proxy.get_unscaled()[voxel])
        values = raw.astype(np.float64) * proxy.slope + proxy.inter
        if mask is not None:
            if not aligned(info, header(mask_stamp)):
                raise ValueError("Mask grid differs from volume")
            mask_data = image_values(mosaic.load_volume(mask)).reshape(info["shape"])
            validate_mask(mask_data)
            if mask_data[voxel] == 0:
                values[np.isfinite(values)] = 0
        if (version(original) != stamp or version(path) != read_stamp or
                (mask is not None and version(mask) != mask_stamp)):
            raise ValueError("Source image changed while reading the voxel trace")
        return dict(values=[float(v) if np.isfinite(v) else None for v in values],
                    seconds_per_frame=info.get("seconds_per_frame"))

    def mosaic(self, paths, task, mode, changes, mask_on, config, paired=False, columns=None, frames=None,
               allow_prepared=True):
        settings = settings_for(task, changes)
        initial = {role: version(path) for role, path in paths.items() if path.exists()}
        geom = geometry(paths)
        role = "underlay" if mode == "combined" else mode
        if mode not in {"combined", "overlay", "underlay"}:
            raise ValueError("Unknown mosaic display")
        if mode == "combined" and not geom["combined"]:
            raise ValueError("Combined requires compatible coded millimetre coordinates")
        paired = paired and geom["aligned"] and mode in {"underlay", "overlay"}
        sources = {k: paths[k] for k in ("underlay", "overlay") if k in paths and (mode == k or mode == "combined")}
        if paired and mode == "overlay":
            sources["underlay"] = paths["underlay"]
        frames = frames or {}
        if frames.keys() - sources.keys():
            raise ValueError("Requested frame does not belong to this mosaic")
        frame_indices = {}
        for layer in sources:
            total = geom["headers"].get(layer, {}).get("frames", 1)
            frame = frames.get(layer, 1)
            if not 1 <= frame <= total:
                raise ValueError(f"{layer.capitalize()} frame {frame} is outside the available range (1–{total})")
            if total > 1:
                frame_indices[layer] = frame - 1
        if mask_on and "mask" in paths and role in geom["headers"]:
            shared = paired or mode == "combined"
            mask_matches = (geom["mask"] and geom["overlay_mask"]) if shared else geom["overlay_mask" if role == "overlay" else "mask"]
            if mask_matches:
                sources["mask"] = paths["mask"]
            elif mode == "combined":
                raise ValueError(geom["errors"].get("mask", "Mask grid differs from volume"))
        primary = "combined" if geom["aligned"] else "underlay"
        saved = paths.get("output")
        if (allow_prepared and saved and not frame_indices and not paired and (columns is None or not sources)
                and not changes and mask_on and mode == primary and png_ok(saved)):
            # A restored mtime cannot hide a subsequent write to a source.
            # Ties on coarse filesystems are insufficient evidence of freshness.
            saved_stamp = version(saved)
            inputs = (version(path) for path in (config, *sources.values()))
            if not sources or all(newer_than(saved_stamp, source) for source in inputs):
                return saved, "prepared"
        if role not in geom["headers"]:
            raise ValueError(geom["errors"].get(role, f"Missing {role}"))
        resampling = resampling_plan(geom["headers"], "underlay", ["overlay"]) if mode == "combined" else None
        stamps = {k: version(p) for k, p in sources.items()}
        key = digest((RENDERER, mode, paired, columns, stamps, settings, frame_indices, resampling))
        if any(initial.get(role) != stamp for role, stamp in stamps.items()):
            raise ValueError("Source image changed while checking mosaic geometry")

        def write(dest):
            if resampling:
                draw_named(dest, sources, "underlay", ["overlay"],
                           {role: task.get("options", {}).get(role + "_name", role.title()) for role in ("underlay", "overlay")},
                           settings, {}, frame_indices, columns, None, False, resampling)
            else:
                draw(dest, sources, mode, settings, paired, columns, frame_indices)
            if any(version(source) != stamps[role] for role, source in sources.items()):
                raise ValueError("Source image changed while drawing the mosaic")
        return self.get(key, ".png", write, png_ok)

    def named_mosaic(self, paths, task, underlay, overlays, changes, layer_settings, columns=None, frames=None,
                     paired_reference=None, overlay_pane=False):
        names = {image["id"]: image["name"] for image in task["images"]}
        layers = (underlay, *overlays)
        sources = layers if paired_reference is None or paired_reference in layers else (*layers, paired_reference)
        if len(set(layers)) != len(layers) or any(image_id not in names for image_id in sources):
            raise ValueError("Choose distinct, configured images for the mosaic")
        if set(sources) - paths.keys():
            raise ValueError("An image required by the mosaic is missing")
        paths = {image_id: paths[image_id] for image_id in sources}
        stamps = {image_id: version(path) for image_id, path in paths.items()}
        headers = {image_id: header(stamp, allow_series=True) for image_id, stamp in stamps.items()}
        if any(not stack_compatible(headers[underlay], headers[image_id]) for image_id in overlays):
            raise ValueError("Combined requires compatible coded millimetre coordinates")
        if paired_reference is not None and not aligned(headers[underlay], headers[paired_reference]):
            raise ValueError("Linked mosaics require matching coded millimetre grids")
        resampling = resampling_plan(headers, underlay, overlays)
        frames = {} if frames is None else frames
        if not isinstance(frames, dict) or frames.keys() - paths.keys():
            raise ValueError("Requested frame does not belong to this mosaic")
        frame_indices = {}
        for image_id, info in headers.items():
            frame = frames.get(image_id, 1)
            if type(frame) is not int or not 1 <= frame <= info["frames"]:
                raise ValueError(f"{names[image_id]} frame is outside the available range (1–{info['frames']})")
            if info["frames"] > 1:
                frame_indices[image_id] = frame - 1
        settings = settings_for(task, changes)
        overrides = validate_layer_settings({**task, "settings": settings}, layer_settings)
        overrides = {image_id: overrides[image_id] for image_id in layers if overrides.get(image_id)}
        # File dictionaries hash in ID order, so include the visible stack separately.
        key = digest((RENDERER, "named", layers, paired_reference, overlay_pane, columns, stamps,
                      settings, overrides, frame_indices, {image_id: names[image_id] for image_id in layers}, resampling))

        def write(dest):
            draw_named(dest, paths, underlay, overlays, names, settings, overrides, frame_indices,
                       columns, paired_reference, overlay_pane, resampling)
            if any(version(path) != stamps[image_id] for image_id, path in paths.items()):
                raise ValueError("Source image changed while drawing the mosaic")

        return self.get(key, ".png", write, png_ok)

    def nifti_volume(self, path):
        stamp = version(path)
        info = header(stamp)
        def write(dest):
            validate_payload(stamp)
            img = mosaic.load_volume(path)
            proxy = img.dataobj
            data = float_view_values(img) if wide_integer(img.get_data_dtype()) else proxy.get_unscaled()
            result = type(img)(data, img.affine, img.header.copy())
            result.set_data_dtype(data.dtype)
            result.header.set_slope_inter(proxy.slope, proxy.inter)
            set_interactive_affine(result, img.affine, info)
            nib.save(result, dest)
            if version(path) != stamp:
                raise ValueError("Source image changed while preparing the Interactive view")
        return self.get(digest((RENDERER, "nifti", stamp)), ".nii.gz",
                        write,
                        lambda dest: dest.is_file() and dest.stat().st_size > 0)[0]

    def masked_volume(self, image, mask):
        image_stamp, mask_stamp = version(image), version(mask)
        info = header(image_stamp)
        if not aligned(info, header(mask_stamp)):
            raise ValueError("Mask grid differs from volume")
        def write(path):
            validate_payload(image_stamp)
            validate_payload(mask_stamp)
            img = mosaic.load_volume(image)
            m = image_values(mosaic.load_volume(mask)).reshape(info["shape"])
            validate_mask(m)
            if wide_integer(img.get_data_dtype()):
                data = float_view_values(img)
                data *= img.dataobj.slope
                data += img.dataobj.inter
            else:
                data = image_values(img).reshape(mosaic.spatial_shape(img))
            if np.isfinite(data).any():
                mosaic.validate_mask_coverage(data, m)
            out = np.where((m != 0) | ~np.isfinite(data), data, 0)
            result = type(img)(out, img.affine, img.header.copy())
            result.set_data_dtype(out.dtype)
            set_interactive_affine(result, img.affine, info)
            nib.save(result, path)
            if version(image) != image_stamp or version(mask) != mask_stamp:
                raise ValueError("Source image changed while preparing the mask")
        return self.get(digest((RENDERER, "mask", image_stamp, mask_stamp)), ".nii.gz", write,
                        lambda p: p.is_file() and p.stat().st_size > 0)[0]
