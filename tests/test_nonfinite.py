import gzip

import nibabel as nib
import numpy as np
import pytest
from matplotlib.figure import Figure

from voxelqc import imaging, mosaic
from voxelqc.server import create_app


def test_scaled_series_uses_the_same_finite_range_in_frames_and_mosaic(tmp_path):
    # NiBabel may promote the scaled proxy to float128 on Linux.
    raw = np.zeros((2, 2, 2, 2), dtype=np.int16)
    raw[1, :, :, 0] = 4
    raw[..., 1] = 4
    image = nib.Nifti2Image(raw, np.eye(4))
    image.header.set_slope_inter(1e308, 0)
    path = tmp_path / "scaled.nii"
    nib.save(image, path)
    with np.errstate(over="ignore"):
        data = imaging.series_frame(path, 0, interactive=True).dataobj
        assert data.dtype == np.float64
        assert (data[0] == 0).all() and np.isposinf(data[1]).all()
        with pytest.raises(ValueError, match="no finite voxels"):
            imaging.pixels(path, frame_index=1)


def test_nonfinite_voxels_in_signed_limits_and_automatic_slices():
    data = np.full((4, 5, 7), np.nan)
    data[1:3, 2, 2] = [-2, np.inf]
    data[1:3, 2, 5] = [5, -np.inf]
    assert [v.voxel_index for v in mosaic.automatic_axial_views(data, None, np.eye(4), 7, 0, 0)] == [2, 5]
    assert mosaic.resolve_signed_max(data, None, 0, None) == 5
    pos, neg = mosaic.signed_overlay_arrays(data, None, 0, 5)
    np.testing.assert_array_equal(pos[np.isfinite(pos)], [5])
    np.testing.assert_array_equal(neg[np.isfinite(neg)], [2])
    assert mosaic.compute_display_limits(data, None, None, None) == pytest.approx(np.percentile([-2,5], [2.5,97.5]))
    assert mosaic.compute_display_limits(np.array([np.nan, np.inf, 0, 1]), None, None, None) == (0, 1)


def test_sparse_scalar_mosaic_preserves_missing_source_and_mask_values(tmp_path, monkeypatch):
    affine = np.diag([2., 2., 3., 1.])
    scalar = np.full((5, 6, 7), np.nan, dtype=np.float64)
    scalar[1:4, 1, 3] = [-1.125, 0, 4.10000000001]
    scalar[0, 0, 0], scalar[-1, -1, -1] = np.inf, -np.inf
    mask = np.zeros(scalar.shape, dtype=np.uint8)
    mask[1:4, 1, 3] = 1
    for name, values in [('base', np.ones(scalar.shape)), ('map', scalar), ('mask', mask)]:
        image = nib.Nifti1Image(values, affine)
        image.header.set_xyzt_units("mm")
        image.set_sform(affine, 1)
        nib.save(image, tmp_path / f"example-{name}.nii")
    cfg = tmp_path / "workspace.ini"
    cfg.write_text("""[Sparse]
underlay = {subject}-base.nii
overlay = {subject}-map.nii
mask = {subject}-mask.nii
signed_overlay = true
n_slices = 3
min_active_voxels = 1
""")
    app = create_app(cfg, tmp_path, tmp_path / "state", tmp_path / "cache")
    case = app.extensions["catalog"].tasks["Sparse"]["cases"][0]
    client = app.test_client()
    source = tmp_path / "example-map.nii"
    source_bytes = source.read_bytes()
    original_title = Figure.suptitle
    titles = []
    def capture_title(fig, title, **kwargs):
        titles.append(title)
        return original_title(fig, title, **kwargs)
    monkeypatch.setattr(Figure, "suptitle", capture_title)
    for mode in ("overlay", "combined"):
        url = f"/api/mosaic/{case['id']}/{mode}.png"
        response = client.get(url)
        assert response.status_code == 200, response.get_json(silent=True)
        assert "Nonfinite voxels omitted" in titles[-1]
    data = client.get(f"/api/volume/{case['id']}/masked.nii.gz").data
    masked = nib.Nifti1Image.from_bytes(gzip.decompress(data))
    np.testing.assert_array_equal(masked.affine, affine)
    np.testing.assert_array_equal(np.asarray(masked.dataobj), scalar)
    cli_png = tmp_path / "sparse-cli.png"
    monkeypatch.setattr("sys.argv", ["make-nifti-mosaic", "--underlay", str(tmp_path / "example-base.nii"),
                                    "--overlay", str(source), "--output", str(cli_png),
                                    "--signed-overlay", "--n-slices", "3", "--dpi", "65"])
    assert mosaic.main() == 0
    assert cli_png.read_bytes().startswith(b"\x89PNG")
    assert "Nonfinite voxels omitted" in titles[-1]
    assert source.read_bytes() == source_bytes

    # A nonempty mask covering only unavailable voxels has no measured overlay.
    unavailable = np.zeros_like(mask)
    unavailable[0, 0, 0] = 1
    mask_image = nib.Nifti1Image(unavailable, affine)
    mask_image.header.set_xyzt_units("mm")
    mask_image.set_sform(affine, 1)
    nib.save(mask_image, tmp_path / "example-mask.nii")
    for path in (f"/api/volume/{case['id']}/masked.nii.gz",
                 f"/api/mosaic/{case['id']}/combined.png"):
        response = client.get(path)
        assert response.status_code == 422 and "no finite voxels inside the mask" in response.json["error"]

    scalar[1:4, 1, 3] = 0
    nib.save(nib.Nifti1Image(scalar, affine), source)
    url = f"/api/mosaic/{case['id']}/overlay.png?mask=0"
    assert client.get(url).status_code == 200
    assert "All finite source voxels are zero" in titles[-1]
    scalar[1:4, 1, 3] = np.nan
    nib.save(nib.Nifti1Image(scalar, affine), source)
    failed = client.get(url)
    assert failed.status_code == 422 and "no finite voxels" in failed.json["error"]
