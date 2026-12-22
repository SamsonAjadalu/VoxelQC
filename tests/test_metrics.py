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
