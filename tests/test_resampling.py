from copy import deepcopy

import nibabel as nib
import numpy as np
import pytest
from PIL import Image

from voxelqc.imaging import Cache, geometry, named_geometry, resample_nearest
from voxelqc import mosaic
from voxelqc.review_evidence import validate_evidence
from voxelqc.server import create_app


def save_volume(path, values, affine, space=1, unit="mm"):
    image = nib.Nifti1Image(values, affine)
    image.set_sform(affine, space)
    image.set_qform(None, 0)
    image.header.set_xyzt_units(unit, "sec")
    nib.save(image, path)
    return path


def test_nearest_neighbor_maps_native_flipped_labels_and_leaves_exterior_transparent():
    source = np.array([10, 20, 30], dtype=np.float32)[:, None, None]
    source = np.broadcast_to(source, (3, 3, 3))
    affine = np.diag([-2, 2, 2, 1])
    affine[0, 3] = 6
    target = nib.Nifti1Image(np.zeros((10, 5, 5), dtype=np.float32), np.eye(4))
    actual = resample_nearest(source, affine, target)
    # Native x voxel centers are at 6, 4, and 2 mm; ties follow native texture order.
    expected = [np.nan, 30, 30, 30, 20, 20, 10, 10, np.nan, np.nan]
    np.testing.assert_array_equal(actual[:, 2, 2], expected)
    assert set(np.unique(actual[np.isfinite(actual)])) == {10, 20, 30}


def test_stack_compatibility_distinguishes_space_and_grid(tmp_path):
    values = np.ones((8, 8, 8), dtype=np.uint8)
    coarse = np.diag([2, 2, 2, 1])
    rotated = np.array([[0, -1, 0, 7], [1, 0, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]])
    far = np.eye(4)
    far[:3, 3] = 500
    paths = {key: save_volume(tmp_path / f"{key}.nii", values, affine, space, unit)
             for key, affine, space, unit in (("base", np.eye(4), 1, "mm"), ("identical", np.eye(4), 1, "mm"),
                 ("coarse", coarse, 1, "mm"), ("rotated", rotated, 1, "mm"), ("far", far, 1, "mm"),
                 ("template", coarse, 4, "mm"), ("uncoded", coarse, 0, "mm"), ("unknown_unit", coarse, 1, "unknown"))}
    info = named_geometry(paths)
    assert info["alignment"]["base"] == ["identical"]
    assert info["stackable"]["base"] == ["identical", "coarse", "rotated"]
    assert info["stack_errors"]["base"] == {"far": "Fields of view do not overlap", "template": "Different coded coordinate spaces",
                                          "uncoded": "Uncoded spatial transform", "unknown_unit": "Spatial units must be millimetres"}
    task = {"name": "Images", "images": [{"id": key, "name": key} for key in paths], "settings": {"n_slices": 2}}
    cache = Cache(tmp_path / "cache")
    for excluded in ("template", "far", "uncoded", "unknown_unit"):
        with pytest.raises(ValueError, match="compatible coded millimetre coordinates"):
            cache.named_mosaic(paths, task, "base", [excluded], {}, {})


def test_oblique_fields_separated_only_along_an_edge_cross_product(tmp_path):
    values = np.ones((16, 16, 16), np.float32)
    rotation = np.array([[-1, -1, -1], [1, -1, 0], [-1, -1, 2]]).T / np.sqrt([3, 2, 6])
    paths = {}
    for name, axes, offset in (("base", np.eye(3), 0), ("near", rotation, 14), ("far", rotation, 17)):
        affine = np.eye(4)
        affine[:3, :3] = axes
        affine[:3, 3] = [0, offset, -offset] - axes @ np.full(3, 7.5)
        paths[name] = save_volume(tmp_path / f"{name}.nii", values, affine)

    # All six face-normal tests pass. Projecting the corners onto y - z
    # proves that the two edges are separated, even with full voxel extents.
    corners = np.array(np.meshgrid(*[[-.5, 15.5]] * 3)).reshape(3, -1).T
    def projection(name):
        return nib.affines.apply_affine(nib.load(paths[name]).affine, corners) @ [0, 1, -1]

    assert projection("base").max() < projection("far").min()
    info = named_geometry(paths)
    assert info["stackable"]["base"] == ["near"]
    for a, b in (("base", "far"), ("far", "base")):
        assert info["stack_errors"][a][b] == "Fields of view do not overlap"


def test_mosaic_uses_native_window_and_padding_then_caches_selected_frame(tmp_path, monkeypatch):
    target = np.full((7, 7, 7), 50, dtype=np.float32)
    source = np.zeros((7, 7, 7), dtype=np.float32)
    source[1:6, 1:6, 1:6] = 10
    source[3, 3, 3] = 0  # Enclosed zero is visible, even on the crop boundary.
    source[5, 5, 5] = 100  # Outside the target, but part of the native display range.
    affine = np.diag([2, 2, 2, 1])
    paths = {"base": save_volume(tmp_path / "base.nii", target, np.eye(4)),
             "series": save_volume(tmp_path / "series.nii", np.stack([source, source * 2], axis=3), affine)}
    before = {key: path.read_bytes() for key, path in paths.items()}
    renders = []

    def render(args, base, overlay, mask, views, *limits, stack, **kwargs):
        renders.append(stack[0])
        Image.new("RGBA", (5, 5)).save(args.output)

    monkeypatch.setattr(mosaic, "render", render)
    task = {"name": "Frames", "images": [{"id": key, "name": key} for key in paths], "settings": {"n_slices": 2}}
    cache = Cache(tmp_path / "cache")
    settings = {"series": {"cmap": "winter", "low": 0, "high": 200}}
    first, result = cache.named_mosaic(paths, task, "base", ["series"], {}, settings, frames={"series": 1})
    assert result == "generated"
    second, result = cache.named_mosaic(paths, task, "base", ["series"], {}, settings, frames={"series": 2})
    assert result == "generated" and first != second
    assert cache.named_mosaic(paths, task, "base", ["series"], {}, settings, frames={"series": 2}) == (second, "hit")
    assert len(renders) == 2
    for layer, intensity in zip(renders, (10, 20)):
        assert layer.high == 200 and not layer.trim_padding
        assert np.isnan(layer.volume[0, 0, 0])
        assert layer.volume[2, 2, 2] == intensity
        assert layer.volume[6, 6, 6] == 0
    assert {key: path.read_bytes() for key, path in paths.items()} == before


def test_resampled_signed_scale_keeps_native_peak_outside_target_crop(tmp_path, monkeypatch):
    values = np.zeros((8, 8, 8), dtype=np.float32)
    values[1, 1, 1], values[2, 2, 2], values[7, 7, 7] = 3, -5, 50
    paths = {"base": save_volume(tmp_path / "base.nii", np.ones((6, 6, 6), dtype=np.float32), np.eye(4)),
             "map": save_volume(tmp_path / "map.nii", values, np.diag([2, 2, 2, 1]))}
    rendered = []

    def render(args, base, overlay, mask, views, *limits, stack, **kwargs):
        rendered.extend(stack)
        Image.new("RGBA", (5, 5)).save(args.output)

    monkeypatch.setattr(mosaic, "render", render)
    task = {"name": "Signed", "images": [{"id": key, "name": key} for key in paths], "settings": {"signed_overlay": True}}
    Cache(tmp_path / "cache").named_mosaic(paths, task, "base", ["map"], {}, {})
    negative, positive = rendered
    assert negative.low == -50 and positive.high == 50
    assert negative.volume[4, 4, 4] == -5 and positive.volume[2, 2, 2] == 3


def test_named_resampling_evidence_requires_correct_target_and_frame(tmp_path):
    subject = tmp_path / "001"
    subject.mkdir()
    save_volume(subject / "base.nii", np.ones((8, 8, 8), dtype=np.float32), np.eye(4))
    save_volume(subject / "scan.nii", np.ones((4, 4, 4, 2), dtype=np.float32), np.diag([2, 2, 2, 1]))
    config = tmp_path / "workspace.yaml"
    config.write_text("""tasks:
  Named:
    images:
      base: {name: Base, path: "{subject}/base.nii"}
      scan: {name: Scan, path: "{subject}/scan.nii"}
    default_overlays: [scan]
""")
    with create_app(config, tmp_path, tmp_path / "state", tmp_path / "cache").test_client() as client:
        case, = client.get("/api/workspace").json["tasks"][0]["cases"]
        id = case["id"]
        info = client.get("/api/geometry/" + id).json
        plan = {"method": "nearest", "target": "base", "overlays": ["scan"]}
        evidence = {"mode": "mosaic", "display": "combined", "columns": 0, "zoom": 1, "frames": {"scan": 2},
                    "mask": False, "settings": {}, "prepared": [], "offsets": {"combined": {"x": 0, "y": 0}},
                    "layers": {"underlay": "base", "base": "base", "checked": ["scan"], "overlays": ["scan"],
                               "comparison": None, "selected": "scan", "settings": {}}, "resampling": plan,
                    "sources": {layer: info["headers"][layer]["source_revision"] for layer in ("base", "scan")}}
        url = "/api/review/" + id
        result = client.put(url, json={"status": "Flagged", "evidence": evidence})
        assert result.status_code == 200, result.json
        for bad in ({"method": "linear"}, {"target": "scan"}, {"overlays": []}):
            tampered = deepcopy(evidence)
            tampered["resampling"].update(bad)
            assert client.put(url, json={"status": "Flagged", "evidence": tampered}).status_code == 422
        old = deepcopy(evidence)
        del old["resampling"]
        assert client.put(url, json={"status": "Flagged", "evidence": old}).status_code == 422
        assert client.get("/api/workspace").json["reviews"][id]["evidence"] == evidence


def test_legacy_resampling_preserves_independent_mosaics_and_native_mask_checks(tmp_path):
    paths = {"underlay": save_volume(tmp_path / "base.nii", np.ones((8, 8, 8), dtype=np.float32), np.eye(4)),
             "overlay": save_volume(tmp_path / "scan.nii", np.ones((4, 4, 4), dtype=np.float32), np.diag([2, 2, 2, 1])),
             "mask": save_volume(tmp_path / "mask.nii", np.ones((4, 4, 4), dtype=np.uint8), np.diag([2, 2, 2, 1]))}
    info = geometry(paths)
    assert info["combined"] and not info["aligned"] and info["overlay_mask"] and not info["mask"]
    task = {"name": "Legacy", "kind": "mri", "settings": {"n_slices": 2, "dpi": 60}}
    cache = Cache(tmp_path / "cache")
    combined, result = cache.mosaic(paths, task, "combined", {}, False, tmp_path / "config.yaml")
    assert combined.is_file() and result == "generated"
    with pytest.raises(ValueError, match="Mask grid differs from volume"):
        cache.mosaic(paths, task, "combined", {}, True, tmp_path / "config.yaml")
    assert cache.mosaic(paths, task, "overlay", {}, False, tmp_path / "config.yaml", paired=True)[0] == \
           cache.mosaic(paths, task, "overlay", {}, False, tmp_path / "config.yaml", paired=False)[0]
    evidence = {"mode": "mosaic", "display": "combined", "columns": 0, "zoom": 1, "frames": {},
                "mask": False, "settings": {}, "prepared": [], "offsets": {"combined": {"x": 0, "y": 0}},
                "resampling": {"method": "nearest", "target": "underlay", "overlays": ["overlay"]},
                "sources": {role: info["headers"][role]["source_revision"] for role in ("underlay", "overlay")}}
    validate_evidence(evidence, task, paths)
    del evidence["resampling"]
    with pytest.raises(ValueError, match="Invalid saved view resampling"):
        validate_evidence(evidence, task, paths)


def test_oblique_half_voxel_labels_include_both_support_faces():
    labels = np.arange(1, 1251, dtype=np.float32).reshape((25, 25, 2))
    # The fine sample grid starts at the lower face and ends at the upper
    # face. Ties go to the higher native index, clamped at the upper face.
    shape = (51, 51, 5)
    expected = labels[np.ix_(*(np.minimum(np.arange(2 * n + 1) // 2, n - 1) for n in labels.shape))]
    for degrees in range(45):
        angle = np.deg2rad(degrees)
        affine = np.eye(4)
        affine[:2, :2] = [[np.cos(angle), -np.sin(angle)], [np.sin(angle), np.cos(angle)]]
        # NIfTI-1 stores the same oblique axes at two resolutions as float32.
        affine = affine.astype(np.float32).astype(np.float64)
        source = affine @ np.diag([2, 2, 2, 1])
        target = nib.Nifti1Image(np.zeros((50, 50, 4), dtype=np.uint8), affine)
        np.testing.assert_array_equal(resample_nearest(labels, source, target), expected[1:, 1:, 1:],
                                      err_msg=f"{degrees} degrees, common origin")
        shifted = affine.copy()
        shifted[:3, 3] = -affine[:3, :3].sum(axis=1)
        target = nib.Nifti1Image(np.zeros(shape, dtype=np.uint8), shifted)
        np.testing.assert_array_equal(resample_nearest(labels, source, target), expected,
                                      err_msg=f"{degrees} degrees, both support faces")


def test_near_half_voxel_samples_keep_their_true_side():
    labels = np.arange(3, dtype=np.float32)[:, None, None]
    affine = np.diag([.5, 1., 1., 1.])
    for delta, expected in ((-1e-10, [np.nan, 0, 0, 1, 1, 2, 2]), (1e-10, [0, 0, 1, 1, 2, 2, np.nan])):
        affine[0, 3] = -.5 + delta
        target = nib.Nifti2Image(np.zeros((7, 1, 1), dtype=np.uint8), affine)
        np.testing.assert_array_equal(resample_nearest(labels, np.eye(4), target)[:, 0, 0], expected)
