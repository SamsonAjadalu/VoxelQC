import gzip
import os

import nibabel as nib
import numpy as np
import pytest
from PIL import Image

from voxelqc.server import create_app


def client_for(tmp_path, images):
    config = tmp_path / "workspace.yaml"
    entries = "".join(f"      {role}: {{name: {role}, path: {path.name}}}\n" for role, path in images.items())
    config.write_text("tasks:\n  Volume check:\n    images:\n" + entries)
    client = create_app(config, tmp_path, tmp_path / "state", tmp_path / "cache").test_client()
    case = client.get("/api/workspace").json["tasks"][0]["cases"][0]
    return client, case


@pytest.mark.parametrize("series", [False, True])
def test_interactive_uses_the_same_world_transform_for_rounded_qform_and_sform(tmp_path, series):
    axis = np.array([2.0, 3.0, 6.0]) / 7
    affine = np.eye(4)
    affine[:3, :3] = 2 * np.outer(axis, axis) - np.eye(3)
    affine[:3, 3] = [-33, 78, -20]
    values = np.arange(18 * 22 * 27, dtype=np.int16).reshape(18, 22, 27)
    data = np.stack((values, values + 50), axis=3) if series else values
    paths = {}
    for role in ("reference", "converted"):
        img = nib.Nifti1Image(data, affine)
        img.header.set_xyzt_units("mm")
        img.set_sform(affine, code=1 if role == "reference" else 0)
        img.set_qform(affine, code=1 if role == "converted" else 0)
        img.header.set_slope_inter(0.25, -8)
        paths[role] = tmp_path / f"{role}.nii.gz"
        nib.save(img, paths[role])
    client, case = client_for(tmp_path, paths)
    geometry = client.get("/api/geometry/" + case["id"]).json
    assert geometry["alignment"]["reference"] == ["converted"]
    header = geometry["headers"]["converted"]
    assert header["interactive_nifti"]
    assert header["interactive_revision"] != header["source_revision"]
    url = "/api/volume/" + case["id"] + "/image/"
    response = client.get(url + ("converted/frame/1.nii" if series else "converted.nii.gz"))
    assert response.status_code == 200, response.json
    payload = response.data if series else gzip.decompress(response.data)
    converted = nib.Nifti1Image.from_bytes(payload)
    np.testing.assert_allclose(converted.affine, nib.load(paths["reference"]).affine, atol=1e-6)
    np.testing.assert_allclose(converted.get_fdata(), (values + (50 if series else 0)) * 0.25 - 8)
    assert converted.header["sform_code"] == 1
    assert converted.header["qform_code"] == 0


def test_conflicting_codes_disable_combining_and_interactive_uses_sform(tmp_path):
    data = np.arange(64, dtype=np.int16).reshape(4, 4, 4)
    sform = np.eye(4)
    qform = np.eye(4)
    qform[0, 3] = 12
    paths = {role: tmp_path / f"{role}.nii" for role in ("reference", "scan")}
    for role, path in paths.items():
        image = nib.Nifti1Image(data, sform)
        image.header.set_xyzt_units("mm")
        image.set_sform(sform, code=1)
        image.set_qform(qform, code=4 if role == "scan" else 0)
        nib.save(image, path)
    client, case = client_for(tmp_path, paths)
    geometry = client.get("/api/geometry/" + case["id"]).json
    assert geometry["headers"]["scan"]["conflicting"]
    assert geometry["alignment"]["scan"] == []
    response = client.get(f"/api/volume/{case['id']}/image/scan.nii.gz")
    assert response.status_code == 200, response.json
    converted = nib.Nifti1Image.from_bytes(gzip.decompress(response.data))
    np.testing.assert_array_equal(converted.affine, sform)
    np.testing.assert_array_equal(converted.get_fdata(), data)


@pytest.mark.parametrize("suffix", [".nii", ".nii.gz"])
def test_truncated_volume_cannot_be_combined_or_served_as_an_intact_asset(tmp_path, suffix):
    values = np.arange(64, dtype=np.int16).reshape(4, 4, 4)
    image = nib.Nifti1Image(values, np.eye(4))
    image.header.set_xyzt_units("mm")
    original = tmp_path / "reference.nii"
    nib.save(image, original)
    damaged = tmp_path / ("truncated" + suffix)
    payload = original.read_bytes()[:-32]
    damaged.write_bytes(gzip.compress(payload) if suffix == ".nii.gz" else payload)
    client, case = client_for(tmp_path, {"reference": original, "damaged": damaged})
    result = client.get("/api/geometry/" + case["id"]).json
    assert result["alignment"]["reference"] == []
    assert "incomplete voxel payload" in result["errors"]["damaged"]
    assert "damaged" not in result["headers"]
    response = client.get(f"/api/assets/{case['assets']['damaged']}/{damaged.name}")
    assert response.status_code == 422
    assert "incomplete voxel payload" in response.json["error"]


def test_prepared_mosaic_revalidation_uses_png_and_source_change_times(tmp_path):
    folder = tmp_path / "001"
    folder.mkdir()
    config = tmp_path / "workspace.ini"
    config.write_text("[Prepared]\nunderlay={subject}/source.nii\noutput={subject}/preview.png\n")
    path, prepared = folder / "source.nii", folder / "preview.png"
    data = np.arange(8 ** 3, dtype=np.int16).reshape(8, 8, 8)
    image = nib.Nifti1Image(data, np.eye(4))
    image.header.set_xyzt_units("mm")
    nib.save(image, path)
    old_time = 1_700_000_000
    os.utime(path, (old_time, old_time))
    os.utime(config, (old_time, old_time))
    Image.new("RGB", (20, 20), "red").save(prepared, compress_level=0)
    os.utime(prepared, (old_time + 20, old_time + 20))
    app = create_app(config, tmp_path, tmp_path / "state", tmp_path / "cache")
    client = app.test_client()
    case = client.get("/api/workspace").json["tasks"][0]["cases"][0]
    url = f"/api/mosaic/{case['id']}/underlay.png"
    first = client.get(url)
    saved = prepared.stat()
    assert first.headers["X-VoxelQC-Cache"] == "prepared"
    assert client.get(url, headers={"If-None-Match": first.headers["ETag"]}).status_code == 304
    Image.new("RGB", (20, 20), "blue").save(prepared, compress_level=0)
    os.utime(prepared, ns=(saved.st_atime_ns, saved.st_mtime_ns))
    assert prepared.stat().st_size == saved.st_size
    second = client.get(url, headers={"If-None-Match": first.headers["ETag"],
                                      "If-Modified-Since": first.headers["Last-Modified"]})
    assert second.status_code == 200
    assert second.headers["X-VoxelQC-Cache"] == "prepared"
    assert second.data != first.data
    assert second.headers["ETag"] != first.headers["ETag"]
    data[2, 3, 4] = 999
    nib.save(nib.Nifti1Image(data, image.affine, image.header), path)
    os.utime(path, (old_time, old_time))
    third = client.get(url, headers={"If-None-Match": second.headers["ETag"]})
    assert third.status_code == 200
    assert third.headers["X-VoxelQC-Cache"] == "generated"
