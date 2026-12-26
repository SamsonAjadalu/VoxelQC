"""Descriptive, explicitly configured quality measurements on native MRI grids."""

import math
from pathlib import Path

import nibabel as nib
import numpy as np

from .imaging import aligned, header, image_values, validate_payload, version
from .mosaic import load_volume


# Earlier versions could lose a finite mean DVARS when its peak overflowed.
METRIC_VERSION = 4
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
        values = image_values(self.image, index if self.info["frames"] > 1 else None)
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


def scale_samples(values, low, high):
    """Normalize a finite sample copy in place without squaring extreme magnitudes."""
    exponent = math.frexp(max(abs(low), abs(high)))[1]
    np.ldexp(values, -exponent, out=values)
    return exponent


def image_measurements(image, roi, check):
    info = image.info
    result = dict(zip(("size_x", "size_y", "size_z"), info["shape"]))
    if info["unit"] == "mm":
        result.update(zip(("spacing_x", "spacing_y", "spacing_z"), info["voxel_spacing"]))
    result.update(frames=info["frames"], orientation=info["axes"])
    count = missing = 0
    mean = m2 = baseline = 0.
    exponent = 0
    minimum, maximum = math.inf, -math.inf
    for frame in range(info["frames"]):
        check()
        values = image.frame(frame)
        values = values[roi] if roi is not None else values.ravel()
        finite = values[np.isfinite(values)]
        missing += values.size - finite.size
        if not finite.size:
            continue
        minimum = min(minimum, float(finite.min()))
        maximum = max(maximum, float(finite.max()))
        # Retain small offsets even when their mean rounds to the baseline.
        origin = max(minimum, 0.) + min(maximum, 0.)
        finite -= origin
        if info["frames"] == 1:
            # Quantiles need the original range even if a distant outlier
            # would drive ordinary samples to zero during normalization.
            if math.isfinite(maximum - minimum):
                lower, median, upper = np.percentile(finite, [25, 50, 75])
            else:
                lower, median, upper = np.percentile(finite * .5, [25, 50, 75]) * 2
            result.update(median=float(median + origin), iqr=float(upper - lower))
        power = scale_samples(finite, minimum, maximum)
        origin = math.ldexp(origin, -power)
        # A new extreme can change the scale or baseline of all previous frames.
        if count:
            shift = exponent - power
            mean = math.ldexp(mean, shift) + (math.ldexp(baseline, shift) - origin)
            m2 = math.ldexp(m2, 2 * shift)
        baseline, exponent = origin, power
        batch_mean = float(finite.mean())
        batch_m2 = float(finite.var() * finite.size)
        total = count + finite.size
        delta = batch_mean - mean
        m2 += batch_m2 + delta * delta * count * finite.size / total
        mean += delta * finite.size / total
        count = total
    result.update(finite=int(count), nonfinite=int(missing))
    notes = []
    if count:
        result.update(mean=float(np.ldexp(mean + baseline, exponent)),
                      std=float(np.ldexp(math.sqrt(m2 / count), exponent)),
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
    for samples in (a, b):
        if samples.size < 2 or (low := samples.min()) == (high := samples.max()):
            return result, ["Correlation requires two varying finite intensity samples"]
        scale_samples(samples, low, high)
        samples -= samples[0]
    result["pearson_r"] = float(np.corrcoef(a, b)[0, 1])
    return result, []


def temporal_measurements(image, roi, check):
    frames = image.info["frames"]
    if frames < 2:
        raise ValueError("Temporal measurements require at least two image frames")
    size = int(roi.sum()) if roi is not None else math.prod(image.info["shape"])
    mean, deviation = np.zeros(size), np.zeros(size)
    complete = np.ones(size, dtype=bool)
    previous, previous_valid = None, None
    dvars = []
    # tSNR is invariant to positive scaling within each voxel. Leave room
    # below subnormal inputs for the running mean and sample deviation.
    boost = 2.0 ** 64
    scale = boost
    limit = np.finfo(float).max / (4 * boost)
    for frame in range(frames):
        check()
        values = image.frame(frame)
        values = values[roi] if roi is not None else values.ravel()
        valid = np.isfinite(values)
        complete &= valid
        # Only extreme voxels need the opposite adjustment. Keep earlier
        # accumulators in the same units when such a value first appears.
        if np.fmax.reduce(values, initial=0.) > limit or np.fmin.reduce(values, initial=0.) < -limit:
            large = (np.abs(values) > limit) & (scale == boost)
            scale = np.where(large, .25, scale)
            if previous is not None:
                for array in (baseline, mean, deviation):
                    array[large] *= .25 / boost
        if previous is None:
            baseline = values * scale
            previous = values
            previous_valid = valid
            continue
        common = valid & previous_valid
        if common.any():
            delta = values[common] - previous[common]
            # A single difference can exceed float64 even if the RMS fits.
            overflow = not np.isfinite(delta).all()
            if overflow:
                delta = values[common] * .5 - previous[common] * .5
            power = scale_samples(delta, delta.min(), delta.max()) + int(overflow)
            np.square(delta, out=delta)
            # Keep the scale separate until averaging. Even a single RMS
            # above the float64 range can contribute to a finite mean.
            dvars.append((math.sqrt(delta.mean()), power))
        # Work on differences from frame one. Track sample deviation directly
        # with the Welford recurrence to avoid overflowing or underflowing squares.
        delta = values * scale
        delta -= baseline
        delta -= mean
        mean += delta / (frame + 1)
        deviation *= math.sqrt((frame - 1) / frame)
        delta /= math.sqrt(frame + 1)
        np.hypot(deviation, delta, out=deviation)
        previous, previous_valid = values, valid
    mean += baseline
    usable = complete & (deviation > 0) & np.isfinite(deviation) & np.isfinite(mean)
    result = {"tsnr_voxels": int(usable.sum()), "dvars_pairs": len(dvars)}
    notes = []
    if usable.any():
        result["mean_tsnr"] = float(np.mean(mean[usable] / deviation[usable]))
    else:
        notes.append("No complete varying voxel series")
    if dvars:
        power = max((exponent for rms, exponent in dvars if rms), default=0)
        samples = [math.ldexp(rms, exponent - power) for rms, exponent in dvars]
        average = math.fsum(samples) / len(samples)
        result.update(mean_dvars=float(np.ldexp(average, power)), max_dvars=float(np.ldexp(max(samples), power)))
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
        if value is None or (isinstance(value, (int, float)) and not math.isfinite(value)):
            del values[key]
            notes.append(f"{key} is undefined")
    return {"values": values, "notes": notes}
