import hashlib

import nibabel as nib
import numpy as np
import pytest

from voxelqc.catalog import Catalog
from voxelqc.metrics import calculate_metrics


def save(root, name, values, affine=None, unit="mm", code=1):
    path = root / (name + ".nii.gz")
    grid = np.diag([2., 3., 4., 1.]) if affine is None else affine
    image = nib.Nifti1Image(np.array(values, dtype=np.float32), grid)
    image.header.set_xyzt_units(unit)
    image.set_sform(grid, code)
    image.set_qform(grid, code)
    nib.save(image, path)
    return path


def measure(kind, paths, roles, mask=None, check=lambda: None):
    spec = {"name":"Measurement", "type":kind, "images":roles}
    if mask is not None:
        spec["mask"] = mask
    return calculate_metrics(spec, paths, check)


def test_image_measurements_use_native_values_and_explicit_region(tmp_path):
    values = np.arange(1, 13, dtype=np.float32).reshape((2, 3, 2))
    values.flat[2], values.flat[8] = np.nan, np.inf
    mask = np.ones_like(values)
    mask.flat[11] = 0
    files = {"image":save(tmp_path, "image", values), "mask":save(tmp_path, "roi", mask)}
    before = hashlib.sha256(files["image"].read_bytes()).hexdigest()
    result = measure("image", files, ["image"], "mask")["values"]
    valid = values[np.isfinite(values) & (mask > 0)]
    assert [result[f"size_{axis}"] for axis in "xyz"] == [2, 3, 2]
    assert [result[f"spacing_{axis}"] for axis in "xyz"] == [2, 3, 4]
    assert result["orientation"] == "RAS"
    assert result["finite"] == valid.size and result["nonfinite"] == 2
    assert result["mean"] == pytest.approx(valid.mean())
    assert result["std"] == pytest.approx(valid.std())
    assert result["median"] == pytest.approx(np.median(valid))
    assert result["iqr"] == pytest.approx(np.diff(np.percentile(valid, [25, 75]))[0])
    assert hashlib.sha256(files["image"].read_bytes()).hexdigest() == before


def test_binary_mask_and_overlap_metrics_on_anisotropic_grid(tmp_path):
    a = np.zeros((2, 2, 2))
    b = a.copy()
    a.flat[:3] = 1
    b.flat[1:5] = 1
    files = {"a":save(tmp_path, "first", a), "b":save(tmp_path, "second", b),
             "empty":save(tmp_path, "empty", np.zeros_like(a))}
    assert measure("mask", files, ["a"])["values"] == pytest.approx({"voxels":3, "volume":.072})
    overlap = measure("overlap", files, ["a", "b"])["values"]
    assert overlap == pytest.approx({"dice":4/7, "jaccard":2/5, "volume_difference":.024})
    assert measure("mask", files, ["empty"])["values"] == {"voxels":0, "volume":0}
    assert measure("overlap", files, ["a", "empty"])["values"]["dice"] == 0
    empty = measure("overlap", {"a":files["empty"], "b":files["empty"]}, ["a", "b"])
    assert "dice" not in empty["values"] and empty["notes"]
    files["a"] = save(tmp_path, "nonbinary", a * 2)
    with pytest.raises(ValueError, match="binary mask"):
        measure("mask", files, ["a"])


def test_spatial_metrics_reject_different_or_uncoded_grids_and_constant_data(tmp_path):
    values = np.arange(8).reshape((2, 2, 2))
    affine = np.diag([2., 3., 4., 1.])
    moved = affine.copy()
    moved[0, 3] = 2
    files = {"first":save(tmp_path, "first", values), "second":save(tmp_path, "second", values*2+3),
             "shifted":save(tmp_path, "shifted", values, moved), "uncoded":save(tmp_path, "uncoded", values, code=0),
             "constant":save(tmp_path, "constant", np.ones_like(values))}
    assert measure("correlation", files, ["first", "second"])["values"] == pytest.approx({"pearson_r":1, "paired_voxels":8})
    for role in ("shifted", "uncoded"):
        with pytest.raises(ValueError, match="same registered, coded spatial grid"):
            measure("correlation", files, ["first", role])
    assert "pearson_r" not in measure("correlation", files, ["first", "constant"])["values"]
    files["mask"] = save(tmp_path, "shifted-mask", np.ones_like(values), moved)
    with pytest.raises(ValueError, match="region mask and image"):
        measure("image", files, ["first"], "mask")


def test_temporal_measurements_stream_frames_with_defined_missing_value_behavior(tmp_path):
    series = np.array([[1, 2, 3], [2, 4, 6], [np.nan, np.nan, np.nan]], dtype=np.float32).reshape((3, 1, 1, 3))
    files = {"bold":save(tmp_path, "series", series)}
    result = measure("temporal", files, ["bold"])["values"]
    assert result == pytest.approx({"mean_tsnr":2, "mean_dvars":np.sqrt(2.5), "max_dvars":np.sqrt(2.5),
                                     "tsnr_voxels":2, "dvars_pairs":2})
    intensity = measure("image", files, ["bold"])["values"]
    assert intensity["frames"] == 3 and intensity["finite"] == 6 and intensity["nonfinite"] == 3
    assert intensity["mean"] == pytest.approx(3) and "median" not in intensity
    checks = []

    def cancel():
        checks.append(1)
        if len(checks) == 3:
            raise InterruptedError

    with pytest.raises(InterruptedError):
        measure("temporal", files, ["bold"], check=cancel)


@pytest.mark.parametrize("samples,expected", [
    ([1e16, 1., -1e16], 1 / 3),
    ([-(2**53 - 1), .25, 2**53 - 1], 1 / 12),
    ([1e308, 1e308, -1e308, -1e308, 5.], 1.),
])
@pytest.mark.parametrize("series", [False, True])
def test_image_mean_preserves_small_residuals_after_cancellation(tmp_path, samples, expected, series):
    path = tmp_path / "signed.nii"
    shape = (1, 1, 1, -1) if series else (-1, 1, 1)
    image = nib.Nifti1Image(np.asarray(samples, dtype=np.float64).reshape(shape), np.eye(4))
    nib.save(image, path)
    result = measure("image", {"scan":path}, ["scan"])
    assert result["values"]["mean"] == pytest.approx(expected, rel=1e-14, abs=0)


def test_population_std_at_float_limit_is_finite_for_each_frame_order(tmp_path):
    limit = np.finfo(float).max
    path = tmp_path / "bounds.nii"
    for samples in ([limit] * 10 + [-limit] * 10, [limit, -limit] * 10):
        image = nib.Nifti1Image(np.array(samples).reshape(1, 1, 1, 20), np.eye(4))
        nib.save(image, path)
        result = measure("image", {"scan": path}, ["scan"])["values"]
        assert result["mean"] == 0
        assert result["std"] == pytest.approx(limit, rel=1e-14)


@pytest.mark.parametrize("sign", [1, -1])
def test_iqr_keeps_fractional_gap_between_large_quartiles(tmp_path, sign):
    x = 2**52
    values = sign * np.array([0, x, x, x, x, x + 1, x + 1], dtype=np.float64)
    path = tmp_path / "cluster.nii"
    nib.save(nib.Nifti1Image(values.reshape(-1, 1, 1), np.eye(4)), path)
    result = measure("image", {"scan":path}, ["scan"])
    # The two quartiles lie at x and x + 1/2, whose difference is representable.
    assert result["values"]["iqr"] == 0.5
    assert result["values"]["median"] == sign * x


@pytest.mark.parametrize("pair", [
    [2**52, 2**52 + 1], [1., np.nextafter(1., 2.)], [1e225, 2e225], [1e-225, 2e-225],
])
def test_offset_and_scale_preserve_native_statistics(tmp_path, pair):
    values = np.asarray(pair)
    paths = {"scan": tmp_path / "scan.nii", "series": tmp_path / "series.nii",
             "reference": save(tmp_path, "reference", np.array([0, 1]).reshape(1, 1, 2))}
    for role, shape in (("scan", (1, 1, 2)), ("series", (1, 1, 1, 2))):
        image = nib.Nifti1Image(values.reshape(shape), np.diag([2., 3., 4., 1.]), dtype=values.dtype)
        image.header.set_xyzt_units("mm")
        image.set_sform(image.affine, 1)
        nib.save(image, paths[role])
    # For two samples the population SD and IQR both equal half the gap.
    gap = float(values[1] - values[0])
    mean = float(values[0]) + gap / 2
    for role in ("scan", "series"):
        result = measure("image", paths, [role])["values"]
        assert result["std"] == pytest.approx(gap / 2, rel=1e-12, abs=0)
        assert result["mean"] == pytest.approx(mean, rel=1e-12, abs=0)
        if role == "scan":
            assert result["iqr"] == pytest.approx(gap / 2, rel=1e-12, abs=0)
    assert measure("correlation", paths, ["scan", "reference"])["values"]["pearson_r"] == pytest.approx(1)
    time = measure("temporal", paths, ["series"])["values"]
    assert time["mean_tsnr"] == pytest.approx(mean / gap * np.sqrt(2))
    assert time["mean_dvars"] == pytest.approx(gap, rel=1e-12, abs=0)


def test_invalid_header_spacing_is_explained_alongside_valid_measurements(tmp_path):
    image = nib.Nifti1Image(np.ones((2, 2, 2)), np.eye(4))
    image.header.set_xyzt_units("mm")
    image.header["pixdim"][2] = np.nan
    nib.save(image, tmp_path / "sample.nii")
    result = measure("image", {"scan": tmp_path / "sample.nii"}, ["scan"])
    assert result["values"]["spacing_x"] == result["values"]["mean"] == 1
    assert "spacing_y" not in result["values"]
    assert "spacing_y is undefined" in result["notes"]


def test_tsnr_counts_distinct_time_series_across_float64_range(tmp_path):
    tiny = np.nextafter(0., 1.)
    # Each pair has the same dimensionless ratio, including a zero baseline.
    values = np.array([[tiny, 2 * tiny], [1., 2.], [4e307, 8e307],
                       [0., tiny], [0., 1.], [0., 1e308]])
    path = tmp_path / "series.nii"
    nib.save(nib.Nifti1Image(values.reshape(6, 1, 1, 2), np.eye(4)), path)
    result = measure("temporal", {"scan": path}, ["scan"])["values"]
    assert result["tsnr_voxels"] == 6
    assert result["mean_tsnr"] == pytest.approx(np.sqrt(2))


@pytest.mark.parametrize("order", [[0, 1, 2], [0, 2, 1]])
def test_signed_tsnr_is_independent_of_voxel_and_frame_order(tmp_path, order):
    x = float(2**52)
    # Opposite voxel ratios cancel, leaving one third of the middle tSNR.
    pairs = np.array([[x, x + 1], [0., 1.], [-x, -x - 1]])[order]
    residual = np.array([1e16, 1., -1e16])[order]
    extreme = np.array([1e308, 1., -1e308])[order]
    for values, expected in [(pairs.reshape(3, 1, 1, 2), 1 / (3 * np.sqrt(2))),
                             (residual.reshape(1, 1, 1, 3), 1 / (3 * 1e16)),
                             (extreme.reshape(1, 1, 1, 3), (1 / 3) / 1e308)]:
        path = tmp_path / f"series-{values.size}.nii"
        nib.save(nib.Nifti1Image(values, np.eye(4)), path)
        result = measure("temporal", {"scan": path}, ["scan"])["values"]
        assert result["tsnr_voxels"] == len(values)
        assert result["mean_tsnr"] == pytest.approx(expected, rel=1e-13, abs=0)


@pytest.mark.parametrize("offset", [0, 1])
def test_signed_tsnr_preserves_fractional_offsets_before_voxel_averaging(tmp_path, offset):
    x = float(2**52 + offset)
    pairs = [[x, x + 1], [-x - 1, -x - 2]]
    # Each sample deviation is sqrt(1/2). The mean of the voxel means is -1/2.
    opposite = [[x, x + 1, x + 2, x + 3], [-x - 3, -x, -x - 1, -x - 2]]
    for samples, expected in [(pairs, -1 / np.sqrt(2)), (opposite, 0.)]:
        path = tmp_path / "series.nii"
        nib.save(nib.Nifti1Image(np.array(samples).reshape(2, 1, 1, -1), np.eye(4)), path)
        result = measure("temporal", {"scan": path}, ["scan"])["values"]
        assert result["tsnr_voxels"] == 2
        assert result["mean_tsnr"] == pytest.approx(expected, abs=1e-14)


def test_streaming_rms_and_frame_average_can_survive_overflowing_intermediates(tmp_path):
    values = np.zeros((2, 2, 1, 3))
    values[0, 0, 0] = [-1e308, 1e308, -1e308]
    path = tmp_path / "series.nii"
    nib.save(nib.Nifti1Image(values, np.eye(4)), path)
    result = measure("temporal", {"scan": path}, ["scan"])["values"]
    assert result["tsnr_voxels"] == 1 and result["dvars_pairs"] == 2
    assert result["mean_tsnr"] == pytest.approx(-1 / np.sqrt(12))
    assert result["max_dvars"] == result["mean_dvars"] == pytest.approx(1e308)


def test_mean_dvars_remains_available_when_only_the_peak_overflows(tmp_path):
    values = np.array([-1e308, 1e308, 1e308, 1e308]).reshape(1, 1, 1, 4)
    path = tmp_path / "series.nii"
    nib.save(nib.Nifti1Image(values, np.eye(4)), path)
    result = measure("temporal", {"scan": path}, ["scan"])
    # One frame difference exceeds float64. The other two differences are zero.
    assert result["values"]["dvars_pairs"] == 3
    assert result["values"]["mean_dvars"] == pytest.approx(2 * (1e308 / 3), rel=1e-12)
    assert "max_dvars" not in result["values"]
    assert result["notes"] == ["max_dvars is undefined"]


def test_workspace_metric_groups_reference_configured_images(tmp_path):
    config = tmp_path / "workspace.yaml"
    config.write_text('''tasks:
  MRI:
    images: {t1: {name: T1, path: "{subject}.nii.gz"}, mask: {name: Mask, path: "{subject}-mask.nii.gz"}}
    metrics:
      Anatomy: {type: image, image: t1, mask: mask}
      Brain: {type: mask, image: mask}
''')
    task = Catalog(config).tasks["MRI"]
    assert task["metrics"] == [{"name":"Anatomy", "type":"image", "images":["t1"], "mask":"mask"},
                               {"name":"Brain", "type":"mask", "images":["mask"]}]
    config.write_text(config.read_text().replace("type: mask, image: mask", "type: mask, image: missing"))
    with pytest.raises(ValueError, match="unknown images"):
        Catalog(config)


def test_equal_mask_cutoffs_and_signed_changes_round_after_scaling(tmp_path):
    from fractions import Fraction
    from voxelqc.group_table import GroupTable

    rows = []
    reference = {}
    for spacing, count, side in ((1., 1200000, 110), (2., 150000, 54), (2.5, 76800, 43)):
        grid = np.diag([-spacing, spacing, spacing, 1.])
        paths = {}
        for delta in (-1, 0, 1):
            mask = np.zeros((side,) * 3, dtype=np.uint8)
            mask.flat[:count + delta] = 1
            image = nib.Nifti2Image(mask, grid)
            image.header.set_xyzt_units("mm")
            image.set_sform(grid, 1)
            image.set_qform(grid, 1)
            paths[delta] = tmp_path / f"{spacing}-{delta}.nii"
            nib.save(image, paths[delta])
            value = measure("mask", {"mask": paths[delta]}, ["mask"])["values"]["volume"]
            reference[spacing, delta] = float(Fraction(spacing)**3 * (count + delta) / 1000)
            rows.append({"spacing": spacing, "delta": delta, "volume": value})
        for first, second in ((-1, 1), (1, -1)):
            change = measure("overlap", {"a":paths[first], "b":paths[second]}, ["a", "b"])["values"]
            assert change["volume_difference"] == float(Fraction(spacing)**3 * (second - first) / 1000)
    actual = {(row["spacing"], row["delta"]):row["volume"] for row in rows}
    assert actual == reference
    for predicate in (lambda n: n <= 1200, lambda n: n >= 1200, lambda n: n == 1200):
        assert {k for k, n in actual.items() if predicate(n)} == {k for k, n in reference.items() if predicate(n)}
    equal = [{"volume": str(n), "snr": str(i)} for i, ((_, delta), n) in enumerate(actual.items()) if not delta]
    table = GroupTable(tmp_path, table=(["volume", "snr"], equal))
    with pytest.raises(ValueError, match="varying finite values"):
        table.pca(["volume", "snr"])

    # A sheared grid has a different volume from the product of its axis lengths.
    grid = np.array([[-2., .5, 0, 0], [.5, 2., 0, 0], [0., .5, 3., 0], [0, 0, 0, 1]])
    mask = save(tmp_path, "shear", np.ones((3, 3, 3)), grid)
    assert measure("mask", {"mask":mask}, ["mask"])["values"]["volume"] == 27 * 4.25 * 3 / 1000
