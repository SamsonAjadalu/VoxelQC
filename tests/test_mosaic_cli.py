import matplotlib
import numpy as np
import pytest

from voxelqc.mosaic import automatic_axial_views, parse_args, parse_pattern_value


def test_automatic_slices_stay_within_the_eligible_slices_with_or_without_a_mask():
    overlay = np.zeros((2, 2, 10), dtype=float)
    overlay[:, :, [1, 4, 7, 9]] = 1

    for mask in (None, np.where(overlay > 0, 1, 0)):
        views = automatic_axial_views(
            overlay, mask, np.eye(4), n_slices=3, min_active_percent=50, min_active_voxels=0,
        )
        assert [view.voxel_index for view in views] == [1, 7, 9]


def test_automatic_slices_do_not_duplicate_a_single_eligible_slice():
    overlay = np.zeros((2, 2, 5), dtype=float)
    overlay[:, :, 2] = 1

    views = automatic_axial_views(
        overlay, None, np.eye(4), n_slices=4, min_active_percent=50, min_active_voxels=0,
    )
    assert [view.voxel_index for view in views] == [2]


def test_registered_colormaps_are_accepted_by_the_cli_and_patterns(monkeypatch):
    for name in matplotlib.colormaps:
        monkeypatch.setattr("sys.argv", [
            "voxelqc.mosaic", "--output", "qc.png", "--underlay-cmap", name, "--overlay-cmap", name,
        ])
        args = parse_args()
        assert (args.underlay_cmap, args.overlay_cmap) == (name, name)
        for key in ("underlay_cmap", "overlay_cmap"):
            assert parse_pattern_value(key, name, "qc") == name


def test_unknown_colormap_errors_identify_the_flag_or_pattern_section(monkeypatch):
    for key in ("underlay_cmap", "overlay_cmap"):
        flag = "--" + key.replace("_", "-")
        monkeypatch.setattr("sys.argv", ["voxelqc.mosaic", "--output", "qc.png", flag, "unknown-cmap"])
        with pytest.raises(ValueError, match=f"invalid colormap 'unknown-cmap' for {flag}"):
            parse_args()
        with pytest.raises(ValueError, match=rf"invalid colormap 'unknown-cmap' for {key} in section \[qc\]"):
            parse_pattern_value(key, "unknown-cmap", "qc")


def test_custom_red_colormap_varies_only_the_red_channel():
    colors = matplotlib.colormaps["dark_to_bright_red"](np.linspace(0, 1, 256))
    np.testing.assert_array_equal(colors[:, 1:3], 0)
    assert colors[0, 0] > 0
    assert np.all(np.diff(colors[:, 0]) > 0)
    assert colors[-1, 0] == 1
