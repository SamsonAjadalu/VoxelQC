import nibabel as nib
import numpy as np
import pytest
from PIL import Image

from voxelqc.imaging import Cache, named_geometry, validate_layer_settings
from matplotlib import pyplot as plt


def scene(tmp_path):
    base = np.zeros((9, 9, 5), dtype=np.float32)
    base[1:8, 1:8, :] = 0.75
    lower = np.zeros_like(base)
    lower[2:7, 2:7, :] = 1
    upper = np.zeros_like(base)
    upper[3:6, 3:6, 1:4] = 1
    upper[4, 4, 2] = 0
    shifted = np.eye(4)
    shifted[0, 3] = 1
    paths = {}
    for name, data, affine in (
        ("base", base, np.eye(4)), ("lower", lower, np.eye(4)), ("upper", np.stack([upper, upper * .4], axis=3), np.eye(4)),
        ("shifted", lower, shifted), ("empty_frame", np.stack([upper, np.full_like(upper, np.nan)], axis=3), np.eye(4)),
    ):
        image = nib.Nifti1Image(data, affine)
        image.set_sform(affine, 1)
        image.header.set_xyzt_units("mm")
        paths[name] = tmp_path / f"{name}.nii"
        nib.save(image, paths[name])
    task = {"name": "Named layers", "images": [{"id": key, "name": key.title()} for key in paths],
            "settings": {"dpi": 70, "axial_mm": [2]}}
    style = {key: {"cmap": palette, "low": 0, "high": 1, "opacity": 1}
             for key, palette in (("base", "gray"), ("lower", "autumn"), ("upper", "winter"))}
    return Cache(tmp_path / "cache"), paths, task, style


def count_color(png, cmap, level):
    pixels = np.asarray(Image.open(png))
    # Read the image interior. Color scales below the scan use the same LUT.
    interior = pixels[pixels.shape[0] // 4: pixels.shape[0] // 2, :, :3]
    rgb = plt.get_cmap(cmap)(float(level), bytes=True)[:3]
    return np.count_nonzero(np.all(interior == rgb, axis=2))


def test_named_mosaic_draws_top_layer_over_the_lower_layer_and_keeps_enclosed_zeros(tmp_path):
    cache, paths, task, style = scene(tmp_path)
    native, result = cache.named_mosaic(paths, task, "base", ["lower", "upper"], {}, style)
    assert result == "generated"
    assert count_color(native, "gray", .75) > 100  # Both overlays expose the underlay at their exterior borders.
    assert count_color(native, "winter", 0) > 100  # The enclosed zero has the first Winter color.
    assert count_color(native, "winter", 1) > 200   # The nonzero part of the top overlay uses Winter.
    assert cache.named_mosaic(paths, task, "base", ["lower", "upper"], {}, style) == (native, "hit")

    reverse, _ = cache.named_mosaic(paths, task, "base", ["upper", "lower"], {}, style)
    assert reverse != native
    assert count_color(reverse, "autumn", 1) > count_color(native, "autumn", 1)
    assert count_color(reverse, "winter", 1) == 0

    frame_two, _ = cache.named_mosaic(paths, task, "base", ["lower", "upper"], {}, style, frames={"upper": 2})
    assert frame_two != native
    assert count_color(frame_two, "winter", .4) > 200
    assert count_color(frame_two, "winter", 1) == 0


def test_named_mosaic_keeps_other_images_visible_when_a_series_frame_has_no_finite_samples(tmp_path):
    cache, paths, task, style = scene(tmp_path)
    png, _ = cache.named_mosaic(paths, task, "base", ["lower", "empty_frame"], {}, style, frames={"empty_frame": 2})
    assert count_color(png, "autumn", 1) > 100


def test_named_geometry_and_mosaic_reject_unaligned_or_invalid_selections(tmp_path):
    cache, paths, task, style = scene(tmp_path)
    geometry = named_geometry({**paths, "missing": tmp_path / "missing.nii"})
    assert geometry["alignment"]["base"] == ["lower", "upper", "empty_frame"]
    assert geometry["alignment"]["shifted"] == []
    assert geometry["headers"]["upper"]["frames"] == 2
    assert "missing" in geometry["errors"]
    assert "shifted" in geometry["stackable"]["base"]
    resampled, result = cache.named_mosaic(paths, task, "base", ["shifted"], {}, style)
    assert resampled.is_file() and result == "generated"
    with pytest.raises(ValueError, match="matching coded millimetre grids"):
        cache.named_mosaic(paths, task, "shifted", [], {}, style, paired_reference="base")
    # A separate pane still shows its native grid.
    path, _ = cache.named_mosaic(paths, task, "shifted", [], {}, style, overlay_pane=True)
    assert path.is_file()
    with pytest.raises(ValueError, match="available range"):
        cache.named_mosaic(paths, task, "base", ["upper"], {}, style, frames={"upper": 3})
    with pytest.raises(ValueError, match="Darkest must be less than Brightest"):
        validate_layer_settings(task, {"base": {"low": 1, "high": 0}})
    with pytest.raises(ValueError, match="between 0 and 1"):
        validate_layer_settings(task, {"upper": {"opacity": 1.1}})


@pytest.mark.parametrize("position", [7, 15, None])
def test_automatic_mosaic_explains_an_overlay_outside_selected_planes(tmp_path, position):
    import json
    cache, paths, task, style = scene(tmp_path)
    task["settings"] = {"dpi":70, "n_slices":3, "min_active_voxels":10}
    for role in ("base", "lower"):
        data = np.full((33, 33, 31), 0.6 if role == "base" else 0, dtype=np.float32)
        if role == "lower" and position is not None:
            data[9:24, 9:24, position] = 1
        image = nib.Nifti1Image(data, np.eye(4))
        image.set_sform(np.eye(4), 1)
        image.header.set_xyzt_units("mm")
        nib.save(image, paths[role])
    def draw(changes):
        png, _ = cache.named_mosaic(paths, task, "base", ["lower"], changes, style)
        with Image.open(png) as rendered:
            notice = json.loads(rendered.info.get("VoxelQC-stack-status", "{}")).get("lower")
        return count_color(png, "autumn", 1), notice

    pixels, notice = draw({})
    if position == 7:
        assert pixels == 0 and notice == "off-slice"
        pixels, notice = draw({"axial_mm":[7]})
        assert pixels > 500 and notice is None
    elif position == 15:
        assert pixels > 500 and notice is None
    else:
        assert pixels == 0 and notice == "empty"
