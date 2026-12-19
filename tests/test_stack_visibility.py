import io
import json

import nibabel as nib
import numpy as np
from PIL import Image

from voxelqc.imaging import Cache
from voxelqc.server import create_app


def save(path, values, affine, scale=None):
    image = nib.Nifti1Image(values, affine)
    image.header.set_xyzt_units("mm")
    image.set_sform(affine, 1)
    if scale is not None:
        image.header.set_slope_inter(*scale)
    nib.save(image, path)
    return path


def test_mosaic_reports_empty_and_nonfinite_overlays_with_valid_layers_and_cache(tmp_path):
    subject = tmp_path / "001"
    subject.mkdir()
    coarse = np.diag([2, 2, 2, 1])
    save(subject / "base.nii", np.full((12, 12, 12), 50, dtype=np.int16), np.eye(4))
    save(subject / "healthy.nii", np.full((6, 6, 6), 100, dtype=np.int16), coarse)
    save(subject / "empty.nii", np.full((6, 6, 6), 5, dtype=np.int16), coarse, (1, -5))
    save(subject / "missing.nii", np.full((6, 6, 6), np.nan, dtype=np.float32), coarse)
    config = tmp_path / "workspace.yaml"
    config.write_text("""tasks:
  Stack:
    images:
      base: {name: Reference, path: "{subject}/base.nii"}
      healthy: {name: Healthy layer, path: "{subject}/healthy.nii"}
      empty: {name: Empty layer, path: "{subject}/empty.nii"}
      missing: {name: Nonfinite layer, path: "{subject}/missing.nii"}
    default_overlays: [healthy, empty, missing]
    overlay_cmap: autumn
    overlay_alpha: 1
    vmin: 0
    vmax: 100
    axial_mm: [6]
    dpi: 60
""")
    app = create_app(config, tmp_path, tmp_path / "state", tmp_path / "cache")
    with app.test_client() as client:
        case, = client.get("/api/workspace").json["tasks"][0]["cases"]
        url = f"/api/mosaic/{case['id']}/combined.png"
        query = {"layers": json.dumps(["base", "healthy", "empty", "missing"])}
        first = client.get(url, query_string=query)
        assert first.status_code == 200, first.json
        status = {"empty": "empty", "missing": "no-finite"}
        assert json.loads(first.headers["X-VoxelQC-Stack-Status"]) == status
        with Image.open(io.BytesIO(first.data)) as image:
            assert json.loads(image.info["VoxelQC-stack-status"]) == status
            rgb = np.asarray(image.convert("RGB"))
            assert np.count_nonzero((rgb[..., 0] > 240) & (rgb[..., 1] > 240) & (rgb[..., 2] < 20)) > 500
        again = client.get(url, query_string=query)
        assert again.headers["X-VoxelQC-Cache"] == "hit"
        assert again.data == first.data and json.loads(again.headers["X-VoxelQC-Stack-Status"]) == status
        query["layers"] = json.dumps(["base", "healthy"])
        assert "X-VoxelQC-Stack-Status" not in client.get(url, query_string=query).headers
        alone = client.get(f"/api/mosaic/{case['id']}/overlay.png", query_string={"layers": '["missing"]'})
        assert alone.status_code == 422 and "no finite voxels" in alone.json["error"]


def test_legacy_masked_nonfinite_overlay_preserves_underlay_and_native_missing_values(tmp_path):
    values = np.full((8, 8, 8), np.nan, dtype=np.float32)
    paths = {"underlay": save(tmp_path / "base.nii", np.full(values.shape, 50, dtype=np.float32), np.eye(4)),
             "overlay": save(tmp_path / "map.nii", values, np.eye(4)),
             "mask": save(tmp_path / "mask.nii", np.ones(values.shape, dtype=np.uint8), np.eye(4))}
    cache = Cache(tmp_path / "cache")
    task = {"name": "Legacy", "kind": "mri", "settings": {"n_slices": 2, "dpi": 60}}
    image, result = cache.mosaic(paths, task, "combined", {}, True, tmp_path / "config.yaml")
    assert result == "generated"
    with Image.open(image) as png:
        assert json.loads(png.info["VoxelQC-stack-status"]) == {"overlay": "no-finite"}
        rgb = np.asarray(png.convert("RGB"))
        assert np.count_nonzero((rgb[..., 0] == rgb[..., 1]) & (rgb[..., 0] > 20)) > 100
    masked = nib.load(cache.masked_volume(paths["overlay"], paths["mask"]))
    assert np.isnan(np.asarray(masked.dataobj)).all()
