import shutil

import nibabel as nib
import numpy as np
import pytest
from PIL import Image

from voxelqc.catalog import digest, version
from voxelqc.imaging import Cache, pixels, png_ok, series_frame
from voxelqc.metrics import calculate_metrics


def test_cache_rejects_a_valid_asset_from_another_source(tmp_path):
    cache = Cache(tmp_path / "cache")

    def png(key, color):
        return cache.get(key, ".png", lambda path: Image.new("RGB", (8, 8), color).save(path), png_ok)

    first, _ = png("a" * 64, "red")
    second, _ = png("b" * 64, "blue")
    for suffix in ("", ".sha256"):
        shutil.copyfile(str(second) + suffix, str(first) + suffix)
    path, state = png("a" * 64, "red")
    assert state == "generated"
    with Image.open(path) as image:
        assert image.getpixel((4, 4)) == (255, 0, 0)
    assert png("a" * 64, "red")[1] == "hit"

    paths = []
    for subject, offset in (("A", 0), ("B", 1000)):
        path = tmp_path / f"{subject}.nii.gz"
        data = np.broadcast_to(np.array([10., 20., 30.]) + offset, (3, 3, 3, 3)).copy()
        nib.save(nib.Nifti1Image(data, np.eye(4)), path)
        assert cache.voxel_trace(path, (1, 1, 1))["values"] == (data[1, 1, 1]).tolist()
        paths.append(path)
    first, second = (cache.root / (digest(("uncompressed-series", version(path))) + ".nii") for path in paths)
    shutil.copyfile(second, first)
    assert cache.voxel_trace(paths[0], (1, 1, 1))["values"] == [10., 20., 30.]


def test_scaled_values_keep_physical_precision_and_reject_unsafe_raw_int64(tmp_path):
    raw = np.arange(64, dtype=np.int16).reshape((4, 4, 4))
    expected = 1e9 + raw.astype(np.float64) * .25
    # A permuted grid also checks that canonicalization happens after scaling.
    affine = np.array([[0, -1, 0, 3], [1, 0, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1.]])
    scaled = nib.Nifti2Image(raw, affine)
    scaled.header.set_slope_inter(.25, 1e9)
    path = tmp_path / "scaled.nii"
    nib.save(scaled, path)
    np.testing.assert_array_equal(pixels(path, canonical=False)[1], expected)
    canonical = nib.as_closest_canonical(nib.Nifti2Image(expected, affine)).dataobj
    np.testing.assert_array_equal(pixels(path)[1], canonical)

    invalid = tmp_path / "unsafe.nii.gz"
    data = 2**53 + np.arange(54, dtype=np.int64).reshape((3, 3, 3, 2))
    image = nib.Nifti2Image(data, np.eye(4), dtype=np.int64)
    image.header.set_slope_inter(.5, -(2**52))
    nib.save(image, invalid)
    with pytest.raises(ValueError, match="53-bit"):
        series_frame(invalid, 1, interactive=True)
    with pytest.raises(ValueError, match="53-bit"):
        pixels(invalid, frame_index=1)
    with pytest.raises(ValueError, match="53-bit"):
        calculate_metrics({"type":"image", "images":["scan"]}, {"scan":invalid})
