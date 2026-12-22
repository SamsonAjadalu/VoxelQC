"""Descriptive, explicitly configured quality measurements on native MRI grids."""

import math
from pathlib import Path

import nibabel as nib
import numpy as np

from .imaging import aligned, header, validate_payload, version
from .mosaic import load_volume


METRIC_VERSION = 1
# Each entry defines the exported column, its unit, and its interpretation.
METRIC_FIELDS = {
    "image": {
        "size_x": ("voxels", "First spatial dimension."),
        "size_y": ("voxels", "Second spatial dimension."),
        "size_z": ("voxels", "Third spatial dimension."),
        "frames": ("frames", "Number of volumes in the image."),
        "spacing_x": ("mm", "Voxel spacing along the first image axis."),
        "spacing_y": ("mm", "Voxel spacing along the second image axis."),
        "spacing_z": ("mm", "Voxel spacing along the third image axis."),
        "orientation": ("", "Orientation of the native image axes."),
        "finite": ("samples", "Finite samples in the selected region across all frames."),
        "nonfinite": ("samples", "NaN or infinite samples in the selected region across all frames."),
        "mean": ("", "Mean of finite native intensity values across frames."),
        "std": ("", "Population standard deviation of finite native intensity values."),
        "min": ("", "Minimum finite native intensity."),
        "max": ("", "Maximum finite native intensity."),
        "median": ("", "Median of finite intensities in a single 3D volume."),
        "iqr": ("", "75th minus 25th percentile in a single 3D volume."),
    },
    "mask": {
        "voxels": ("voxels", "Number of active voxels in a binary mask."),
        "volume": ("mL", "Active voxel count times physical voxel volume."),
    },
    "overlap": {
        "dice": ("", "Twice the intersection divided by the sum of mask sizes."),
        "jaccard": ("", "Intersection divided by union of binary masks."),
        "volume_difference": ("mL", "Second mask volume minus first mask volume."),
    },
    "correlation": {
        "pearson_r": ("", "Pearson correlation of paired finite intensities in registered, same-contrast volumes."),
        "paired_voxels": ("voxels", "Number of finite voxel pairs used for correlation."),
    },
    "temporal": {
        "mean_tsnr": ("", "Mean voxelwise temporal mean divided by sample standard deviation, over complete, varying voxels."),
        "mean_dvars": ("", "Mean root-mean-square native intensity difference between consecutive frames."),
        "max_dvars": ("", "Maximum root-mean-square native intensity difference between consecutive frames."),
        "tsnr_voxels": ("voxels", "Voxels with a complete finite time series and positive temporal variance."),
        "dvars_pairs": ("pairs", "Consecutive frame pairs with finite overlapping samples in the region."),
    },
}


def required_images(spec):
    return list(dict.fromkeys([*spec["images"], *([spec["mask"]] if "mask" in spec else [])]))


def metric_column(spec, field):
    return f"{spec['name']} / {field}"


class MetricImage:
    def __init__(self, path):
        self.path = Path(path)
        self.stamp = version(self.path)
        self.info = header(self.stamp, allow_series=True)
        validate_payload(self.stamp)
        self.image = (nib.load(self.path, keep_file_open=True) if self.path.name.lower().endswith((".nii", ".nii.gz"))
                      else load_volume(self.path))

    def frame(self, index=0):
        data = self.image.dataobj[..., index] if self.info["frames"] > 1 else self.image.dataobj
        values = np.asanyarray(data)
        if values.dtype.kind in "iu" and values.dtype.itemsize == 8 and (
                np.any(values > 2**53 - 1) or (values.dtype.kind == "i" and np.any(values < -(2**53 - 1)))):
            raise ValueError("Intensity values outside the exact 53-bit integer range")
        return values.reshape(self.info["shape"]).astype(np.float64, copy=False)

    def single_volume(self):
        if self.info["frames"] != 1:
            raise ValueError("This measurement requires a 3D image")
        return self.frame()

    def binary_mask(self):
        values = self.single_volume()
        if not np.all((values == 0) | (values == 1)):
            raise ValueError("Expected a finite binary mask with values 0 and 1")
        return values == 1

    def voxel_volume_ml(self):
        if self.info["unit"] != "mm":
            raise ValueError("Physical volume requires spatial units in millimetres")
        return abs(float(np.linalg.det(self.image.affine[:3, :3]))) / 1000


def region(image, mask):
    if mask is None:
        return None
    if not aligned(image.info, mask.info):
        raise ValueError("The region mask and image must have the same coded spatial grid")
    selected = mask.binary_mask()
    if not selected.any():
        raise ValueError("The region mask is empty")
    return selected


def paired_grid(first, second):
    if not aligned(first.info, second.info):
        raise ValueError("Paired measurements require images on the same registered, coded spatial grid")


def image_measurements(image, roi, check):
    info = image.info
    result = dict(zip(("size_x", "size_y", "size_z"), info["shape"]))
    if info["unit"] == "mm":
        result.update(zip(("spacing_x", "spacing_y", "spacing_z"), info["voxel_spacing"]))
    result.update(frames=info["frames"], orientation=info["axes"])
    count = missing = 0
    mean = m2 = 0.
    minimum, maximum = math.inf, -math.inf
    for frame in range(info["frames"]):
        check()
        values = image.frame(frame)
        values = values[roi] if roi is not None else values.ravel()
        finite = values[np.isfinite(values)]
        missing += values.size - finite.size
        if not finite.size:
            continue
        batch_mean = float(finite.mean())
        batch_m2 = float(finite.var() * finite.size)
        total = count + finite.size
        delta = batch_mean - mean
        m2 += batch_m2 + delta * delta * count * finite.size / total
        mean += delta * finite.size / total
        count = total
        minimum = min(minimum, float(finite.min()))
        maximum = max(maximum, float(finite.max()))
        if info["frames"] == 1:
            lower, median, upper = np.percentile(finite, [25, 50, 75])
            result.update(median=float(median), iqr=float(upper - lower))
    result.update(finite=int(count), nonfinite=int(missing))
    notes = []
    if count:
        result.update(mean=mean, std=math.sqrt(max(0., m2 / count)) if math.isfinite(m2) else math.nan,
                      min=minimum, max=maximum)
    else:
        notes.append("No finite intensity samples")
    if info["unit"] != "mm":
        notes.append("Spatial units unspecified")
    if info["frames"] > 1:
        notes.append("Median and IQR are available for 3D images")
    return result, notes


def mask_measurements(image):
    count = int(image.binary_mask().sum())
    result = {"voxels": count}
    if image.info["unit"] == "mm":
        result["volume"] = count * image.voxel_volume_ml()
    return result, [] if "volume" in result else ["Spatial units unspecified"]


def overlap_measurements(first, second):
    paired_grid(first, second)
    a, b = first.binary_mask(), second.binary_mask()
    total = int(a.sum()) + int(b.sum())
    result = {"volume_difference": (int(b.sum()) - int(a.sum())) * first.voxel_volume_ml()}
    if not total:
        return result, ["Both masks are empty; overlap is undefined"]
    intersection = int((a & b).sum())
    result.update(dice=2 * intersection / total, jaccard=intersection / (total - intersection))
    return result, []


def correlation_measurements(first, second, roi):
    paired_grid(first, second)
    a, b = first.single_volume(), second.single_volume()
    valid = np.isfinite(a) & np.isfinite(b)
    if roi is not None:
        valid &= roi
    a, b = a[valid], b[valid]
    result = {"paired_voxels": int(a.size)}
    if a.size < 2 or np.min(a) == np.max(a) or np.min(b) == np.max(b):
        return result, ["Correlation requires two varying finite intensity samples"]
    result["pearson_r"] = float(np.corrcoef(a, b)[0, 1])
    return result, []


def temporal_measurements(image, roi, check):
    frames = image.info["frames"]
    if frames < 2:
        raise ValueError("Temporal measurements require at least two image frames")
    size = int(roi.sum()) if roi is not None else math.prod(image.info["shape"])
    mean, m2 = np.zeros(size), np.zeros(size)
    complete = np.ones(size, dtype=bool)
    previous, previous_valid = None, None
    dvars = []
    for frame in range(frames):
        check()
        values = image.frame(frame)
        values = values[roi] if roi is not None else values.ravel()
        valid = np.isfinite(values)
        complete &= valid
        if previous is not None:
            common = valid & previous_valid
            if common.any():
                delta = values[common] - previous[common]
                dvars.append(float(np.sqrt(np.mean(delta * delta))))
        observed = np.where(valid, values, 0.)
        delta = observed - mean
        mean += delta / (frame + 1)
        m2 += delta * (observed - mean)
        previous, previous_valid = observed, valid
    deviation = np.sqrt(np.maximum(m2 / (frames - 1), 0.))
    usable = complete & (deviation > 0) & np.isfinite(deviation) & np.isfinite(mean)
    result = {"tsnr_voxels": int(usable.sum()), "dvars_pairs": len(dvars)}
    notes = []
    if usable.any():
        result["mean_tsnr"] = float(np.mean(mean[usable] / deviation[usable]))
    else:
        notes.append("No complete varying voxel series")
    if dvars:
        result.update(mean_dvars=float(np.mean(dvars)), max_dvars=max(dvars))
    else:
        notes.append("No finite consecutive frame pairs")
    return result, notes


def calculate_metrics(spec, paths, check=lambda: None):
    """Return physical/statistical measurements and an explanation of undefined values."""
    check()
    missing = set(required_images(spec)) - paths.keys()
    if missing:
        raise ValueError("Missing images: " + ", ".join(sorted(missing)))
    inputs = {role: MetricImage(paths[role]) for role in required_images(spec)}
    images = [inputs[role] for role in spec["images"]]
    kind = spec["type"]
    roi = region(images[0], inputs.get(spec.get("mask")))
    with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
        if kind == "image":
            values, notes = image_measurements(images[0], roi, check)
        elif kind == "mask":
            values, notes = mask_measurements(images[0])
        elif kind == "overlap":
            values, notes = overlap_measurements(*images)
        elif kind == "correlation":
            values, notes = correlation_measurements(*images, roi)
        elif kind == "temporal":
            values, notes = temporal_measurements(images[0], roi, check)
        else:
            raise ValueError(f"Unknown metric type {kind!r}")
    check()
    if any(version(image.path) != image.stamp for image in inputs.values()):
        raise ValueError("An input image changed during measurement")
    for key, value in list(values.items()):
        if isinstance(value, (int, float)) and not math.isfinite(value):
            del values[key]
            notes.append(f"{key} is undefined")
    return {"values": values, "notes": notes}
