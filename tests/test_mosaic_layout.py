from collections import Counter

import nibabel as nib
import numpy as np
import pytest
from PIL import Image

from voxelqc import mosaic
from voxelqc.imaging import draw, geometry
from voxelqc.server import create_app
from matplotlib import pyplot as plt


def test_compact_grid_packs_fifty_slices_without_stretching():
    views = [mosaic.View("A", "z", i, i) for i in range(50)]
    fig, panels, scales = mosaic.compact_panels(
        [("A", views)], (64, 76, 80), (1, 1.5, 2), title="Axial", bars=0
    )
    try:
        width, height = fig.get_size_inches()
        boxes = [panel.get_position() for panel, _ in panels]
        rows = Counter(round(box.y0, 12) for box in boxes)
        assert 5 < max(rows.values()) <= 10
        assert height / width < 1.3
        assert scales == []
        assert [view for _, view in panels] == views
        for box in boxes:
            assert box.height * height / (box.width * width) == pytest.approx(76 * 1.5 / 64)
        for left, right in zip(boxes, boxes[1:]):
            if left.y0 == pytest.approx(right.y0):
                assert left.x1 == pytest.approx(right.x0)
    finally:
        plt.close(fig)

    fig, panels, _ = mosaic.compact_panels(
        [("A", views)], (64, 76, 80), (1, 1.5, 2), title="Axial", bars=0, column_cap=4
    )
    try:
        rows = Counter(round(panel.get_position().y0, 12) for panel, _ in panels)
        assert max(rows.values()) == 4
        assert len(rows) == 13
        assert [view for _, view in panels] == views
    finally:
        plt.close(fig)


def test_mosaic_paints_exterior_zeros_black_and_keeps_the_enclosed_zero(tmp_path):
    plane = np.zeros((5, 7, 1), dtype=np.float32)
    plane[1:4, 1:6, 0] = 0.8
    plane[2, 3, 0] = 0
    source = tmp_path / "image.nii"
    nib.save(nib.Nifti1Image(plane, np.eye(4)), source)
    output = tmp_path / "display.png"
    draw(output, {"overlay": source}, "overlay", {"n_slices": 1, "dpi": 70, "vmin": 0, "vmax": 1})
    png = np.asarray(Image.open(output))
    color = np.asarray(plt.get_cmap("jet")(0.0, bytes=True)[:3])
    blue = np.all(png[..., :3] == color, axis=-1)
    y, x = np.nonzero(blue)
    assert x.size > 0
    assert (x.min() + x.max()) / 2 == pytest.approx(png.shape[1] / 2, abs=2)
    assert x.size < png.shape[0] * png.shape[1] * 0.05
    assert np.all(png[[0, -1], :, :3] == 0) and np.all(png[:, [0, -1], :3] == 0)
    assert np.all(png[..., 3] == 255)

    valid_mask = np.zeros(plane.shape[:2], dtype=bool)
    valid_mask[0, 1] = True
    padded = mosaic.trim_exterior_padding(plane, 0, 1, valid_mask[..., None])[:, :, 0]
    assert np.ma.is_masked(padded[0, 0])
    assert padded[0, 1] == 0
    assert padded[2, 3] == 0
    assert padded[2, 4] == plane[2, 4, 0]


def test_mosaic_padding_follows_the_window_and_connects_across_slices():
    volume = np.full((6, 6, 6), 8, np.float32)
    for location in ((1, 1, 0), (1, 1, 1), (2, 1, 1), (2, 1, 2), (2, 2, 2), (2, 2, 3)):
        volume[location] = 2
    volume[2, 2, 4] = 4
    volume[4, 4, 4] = 2
    volume[4, 4, 3] = 0
    hidden = mosaic.trim_exterior_padding(volume, 4, 8)
    assert np.ma.is_masked(hidden[2, 2, 3])
    assert hidden[2, 2, 4] == 4
    assert hidden[4, 4, 4] == 2
    assert hidden[4, 4, 3] == 0
    assert mosaic.trim_exterior_padding(volume, 0, 8)[1, 1, 0] == 2
    assert volume[2, 2, 3] == 2


def test_aligned_side_by_side_uses_one_slice_schedule(tmp_path, monkeypatch):
    for role, slices in [("anatomy", [1, 3, 5]), ("mask", [2, 4, 6])]:
        values = np.zeros((8, 8, 8), dtype=np.float32)
        values[:, :, slices] = 1
        affine = np.eye(4)
        if role == "mask":
            affine[2, 3] = 1e-6
        image = nib.Nifti1Image(values, affine)
        image.header.set_xyzt_units("mm")
        if role == "mask":
            image.header.set_zooms((2, 3, 4))
        nib.save(image, tmp_path / f"case-{role}.nii.gz")
    config = tmp_path / "workspace.ini"
    config.write_text("""[Comparison]
underlay = {subject}-anatomy.nii.gz
overlay = {subject}-mask.nii.gz
n_slices = 3
""")
    app = create_app(config, None, tmp_path / "reviews", tmp_path / "cache")
    case, = app.extensions["catalog"].tasks["Comparison"]["cases"]
    seen = []

    def record(args, underlay, overlay, mask, views, *limits, **options):
        assert args.plane_spacing == pytest.approx((1, 1, 1))
        seen.append((args.column_cap, [view.voxel_index for view in views]))
        Image.new("RGB", (2, 2)).save(args.output)

    monkeypatch.setattr(mosaic, "render", record)
    client = app.test_client()
    url = f"/api/mosaic/{case['id']}"
    for mode, options in [("overlay", ""), ("underlay", "?pair=1"), ("overlay", "?pair=1"),
                          ("overlay", "?pair=1&columns=4")]:
        response = client.get(f"{url}/{mode}.png{options}")
        assert response.status_code == 200
    assert seen == [(None, [2, 4, 6]), (None, [1, 3, 5]), (None, [1, 3, 5]), (4, [1, 3, 5])]
    seen.clear()
    for mode, paired in [("overlay", "0"), ("underlay", "1"), ("overlay", "1")]:
        response = client.get(f"{url}/{mode}.png", query_string={
            "pair": paired, "settings": '{"axial_mm":[1.5]}',
        })
        assert response.status_code == 200
    assert seen == [(None, [1]), (None, [2]), (None, [2])]
    assert client.get(f"{url}/overlay.png?columns=11").status_code == 400
    assert client.get(f"{url}/overlay.png?columns=2.5").status_code == 400


def test_oblique_volumes_on_opposite_sides_of_an_orientation_tie_remain_independent(tmp_path):
    paths = {}
    for role, delta in [("underlay", -1e-6), ("overlay", 1e-6)]:
        angle = np.pi / 4 + delta
        c, s = np.cos(angle), np.sin(angle)
        affine = np.eye(4)
        affine[:2, :2] = [[c, -s], [s, c]]
        image = nib.Nifti1Image(np.ones((8, 12, 6)), affine)
        image.header.set_xyzt_units("mm")
        paths[role] = tmp_path / f"{role}.nii.gz"
        nib.save(image, paths[role])
    result = geometry(paths)
    assert not result["errors"]
    assert list(result["headers"]) == ["underlay", "overlay"]
    assert result["combined"] and not result["aligned"]


def test_manual_oblique_coordinates_resolve_to_the_labelled_slice_centres():
    angle = np.deg2rad(23)
    c, s = np.cos(angle), np.sin(angle)
    affine = np.array([[c * 1.5, -s * 2, 0, -40], [s * 1.5, c * 2, 0, -10],
                       [0, 0, 3, 0], [0, 0, 0, 1]])
    shape = (24, 28, 20)
    for orientation, slices in zip("SCA", shape, strict=True):
        for index in range(slices):
            centre = mosaic.view_mm_position(affine, orientation, index, shape)
            assert mosaic.world_mm_to_voxel_index(affine, shape, orientation, centre) == index
            assert mosaic.world_mm_to_voxel_index(affine, shape, orientation, round(centre, 1)) == index


@pytest.mark.parametrize("offset, fill, error", [(0, 0, "Mask contains no active voxels"),
    (2, 1, "Mask grid differs from volume")])
def test_combined_mosaic_and_interactive_reject_unusable_masks(tmp_path, offset, fill, error):
    for role in ("underlay", "overlay", "mask"):
        affine = np.eye(4)
        affine[2, 3] = offset if role == "mask" else 0
        values = np.full((8, 8, 8), fill if role == "mask" else 1, dtype=np.float32)
        image = nib.Nifti1Image(values, affine)
        image.header.set_xyzt_units("mm")
        nib.save(image, tmp_path / f"case-{role}.nii.gz")
    config = tmp_path / "workspace.ini"
    config.write_text("""[Check]
underlay = {subject}-underlay.nii.gz
overlay = {subject}-overlay.nii.gz
mask = {subject}-mask.nii.gz
dpi = 50
""")
    app = create_app(config, None, tmp_path / "state", tmp_path / "cache")
    case, = app.extensions["catalog"].tasks["Check"]["cases"]
    client = app.test_client()
    mosaic_url = f"/api/mosaic/{case['id']}/combined.png"
    for url in (mosaic_url, f"/api/volume/{case['id']}/masked.nii.gz"):
        result = client.get(url)
        assert result.status_code == 422
        assert result.json["error"] == error
    assert client.get(f"{mosaic_url}?mask=0").status_code == 200


@pytest.mark.parametrize("threshold", [2.3, 0.7, 2.25, 2.4])
def test_signed_threshold_and_darkest_compare_stored_values_to_exact_limit(threshold):
    stored = np.float32(threshold)
    neighbors = np.array([np.nextafter(stored, np.float32(0)), stored,
                          np.nextafter(stored, np.float32(4))])
    expected = np.array([float(value) >= threshold for value in neighbors])
    volume = np.stack([neighbors, -neighbors])
    window = {"signed_threshold": threshold, "signed_max": 4, "opacity": 1}
    negative, positive = mosaic.signed_mosaic_overlays(volume, window, "Signal")
    pos, neg = mosaic.signed_overlay_arrays(volume, None, threshold, 4)
    for pixels in (positive.volume[0], negative.volume[1], pos[0], neg[1]):
        np.testing.assert_array_equal(np.isfinite(pixels), expected)
    trimmed = mosaic.trim_exterior_padding(neighbors[:, None, None], threshold, 4)
    np.testing.assert_array_equal(np.ma.getmaskarray(trimmed).ravel(), ~expected)
    below = volume[:, ~expected]
    assert mosaic.signed_mosaic_overlays(below, window, "Signal") == []
    with pytest.raises(ValueError, match="no visible nonzero"):
        mosaic.resolve_signed_max(below, None, threshold, None)


@pytest.mark.parametrize("exterior", [np.nan, np.inf, -np.inf])
@pytest.mark.parametrize("low", [0, 0.5])
def test_nonfinite_padding_connects_exterior_zeros_without_hiding_tissue(exterior, low):
    volume = np.ones((9, 9, 9), dtype=np.float32)
    volume[0, 3, 4] = exterior
    volume[1:4, 3, 4] = 0
    volume[3, 4:6, 4] = 0
    volume[6, 6, 6] = 0  # enclosed
    protected = np.zeros_like(volume)
    protected[3, 5, 4] = 1
    hidden = np.ma.getmaskarray(mosaic.trim_exterior_padding(volume, low, 2, protected))
    expected = np.zeros(volume.shape, dtype=bool)
    expected[:4, 3, 4] = True
    expected[3, 4, 4] = True
    np.testing.assert_array_equal(hidden, expected)
