"""Validate on-disk fields before any automatic header correction."""
import gzip

import nibabel as nib
import numpy as np
import pytest

from test_metrics import measure
from test_volume_integrity import client_for
from voxelqc.imaging import Cache, named_geometry, series_frame
from voxelqc.server import check_review_volume
from voxelqc.catalog import version


def damaged(root, cls, field, value, *, endian="<", compressed=False, coded=False):
    grid = np.diag([1., 3., 2., 1.])
    header = cls.header_class(endianness=endian)
    header.set_data_dtype(np.int16)
    mask = np.ones((8, 8, 8), dtype=np.int16)
    image = cls(mask, grid, header)
    image.set_qform(grid, code=0 if coded else 1)
    image.set_sform(grid, code=1 if coded else 0)
    image.header.set_xyzt_units("mm")
    original = image.to_bytes()
    before = cls.header_class(original[:header.sizeof_hdr], check=False)
    if field == "pixdim":
        before[field][2] = value
    else:
        before[field] = value
    payload = before.binaryblock + original[header.sizeof_hdr:]
    path = root / ("bad.nii.gz" if compressed else "bad.nii")
    path.write_bytes(gzip.compress(payload) if compressed else payload)
    return path


@pytest.mark.parametrize("cls", [nib.Nifti1Image, nib.Nifti2Image])
@pytest.mark.parametrize("endian", ["<", ">"])
@pytest.mark.parametrize("compressed", [True, False])
@pytest.mark.parametrize("field,value", [("vox_offset", 0), ("bitpix", 8)])
def test_wrong_voxel_interpretation_rejected(tmp_path, cls, endian, compressed, field, value):
    path = damaged(tmp_path, cls, field, value, endian=endian, compressed=compressed)
    assert "bad" in named_geometry({"bad":path})["errors"]
    with pytest.raises(ValueError, match=field):
        measure("image", {"bad":path}, ["bad"])
    with pytest.raises(ValueError, match=field):
        check_review_volume(version(path), 1)


@pytest.mark.parametrize("cls", [nib.Nifti1Image, nib.Nifti2Image])
@pytest.mark.parametrize("endian", ["<", ">"])
@pytest.mark.parametrize("compressed", [True, False])
def test_zero_spacing_cannot_forge_grid_agreement(tmp_path, cls, endian, compressed):
    path = damaged(tmp_path, cls, "pixdim", 0, endian=endian, compressed=compressed)
    atlas = tmp_path / "atlas.nii"
    grid = np.diag([1., 1., 2., 1.])
    image = cls(np.ones((8, 8, 8), dtype=np.int16), grid)
    image.set_sform(grid, code=1)
    image.header.set_xyzt_units("mm")
    nib.save(image, atlas)
    values = measure("mask", {"mask":path}, ["mask"])["values"]
    assert values == {"voxels": 512}
    with pytest.raises(ValueError, match="grid"):
        measure("overlap", {"mask":path, "atlas":atlas}, ["mask", "atlas"])
    assert "mask" in named_geometry({"mask":path})["errors"]


@pytest.mark.parametrize("cls", [nib.Nifti1Image, nib.Nifti2Image])
@pytest.mark.parametrize("value", [np.nan, 0])
def test_valid_sform_supplies_display_spacing_without_changing_source(tmp_path, cls, value):
    path = damaged(tmp_path, cls, "pixdim", value, coded=True)
    original = path.read_bytes()
    assert measure("mask", {"mask":path}, ["mask"])["values"]["volume"] == pytest.approx(3.072)
    assert named_geometry({"mask":path})["headers"]["mask"]["interactive_nifti"]
    view = nib.load(Cache(tmp_path / "cache").nifti_volume(path))
    assert view.header.get_zooms() == (1, 3, 2)
    assert path.read_bytes() == original


@pytest.mark.parametrize("suffix", [".mgh", ".mgz"])
def test_freesurfer_series_frame_trace_and_mosaic(tmp_path, suffix):
    values = np.arange(9 * 8 * 7 * 3, dtype=np.int16).reshape((9, 8, 7, 3))
    path = tmp_path / ("series" + suffix)
    nib.save(nib.MGHImage(values, np.eye(4)), path)
    client, case = client_for(tmp_path, {"scan":path})
    response = client.get(f"/api/volume/{case['id']}/image/scan/frame/2.nii")
    assert response.status_code == 200, response.data[:100]
    np.testing.assert_array_equal(nib.Nifti1Image.from_bytes(response.data).get_fdata(), values[..., 2])
    assert Cache(tmp_path / "cache").voxel_trace(path, (2, 3, 4))["values"] == values[2, 3, 4].tolist()
    mosaic = client.get(f"/api/mosaic/{case['id']}/underlay.png", query_string={"layers":'["scan"]', "frames":'{"scan":3}'})
    assert mosaic.status_code == 200, mosaic.data[:100]


@pytest.mark.parametrize("damage", ["crc", "footer", "voxel"])
def test_compressed_series_corruption_blocks_partial_frame(tmp_path, damage):
    path = tmp_path / "overlay.nii.gz"
    data = np.random.default_rng(777).integers(0, 12000, (24, 24, 24, 7), dtype=np.int16)
    nib.save(nib.Nifti2Image(data, np.eye(4)), path)
    raw = bytearray(path.read_bytes())
    if damage == "crc":
        raw[-8] ^= 1
    elif damage == "footer":
        del raw[-5:]
    else:
        raw = gzip.compress(gzip.decompress(raw)[:-1])
    path.write_bytes(raw)
    assert "overlay" in named_geometry({"overlay":path})["errors"]
    for interactive in (False, True):
        with pytest.raises(ValueError, match="incomplete"):
            series_frame(path, 0, interactive=interactive)
    nib.save(nib.Nifti2Image(data, np.eye(4)), path)
    np.testing.assert_array_equal(series_frame(path, 6).get_fdata(), data[..., -1])
