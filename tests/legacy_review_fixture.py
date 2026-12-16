"""Keep exercising the legacy renderer alongside public named-image tasks."""
from pathlib import Path

import yaml

from voxelqc.config import sections
from voxelqc.workspace_yaml import WorkspaceLoader, paths, workspace_sections

LEGACY_PATHS = {"underlay", "overlay", "mask"}
LEGACY_ROLES = LEGACY_PATHS | {"underlay_name", "overlay_name"}


def legacy_fixture_sections(path, render_keys, ini_roles=()):
    workspace = yaml.load(path.read_text(encoding="utf-8-sig"), Loader=WorkspaceLoader)
    legacy = sections(Path(__file__).with_name("fixtures") / "workspace.ini") if ini_roles else {}
    old_views = {}
    for name, task in workspace["tasks"].items():
        if name in ini_roles:
            old_views[name] = {key: value for key, value in legacy[name].items() if key in LEGACY_ROLES}
            for key in ("images", "default_underlay", "default_overlays"):
                task.pop(key, None)
            if task.get("default_display") == "grid":
                task["default_display"] = "side_by_side"
        else:
            old_views[name] = {
                key: paths(task.pop(key), f"test fixture {name}.{key}") if key in LEGACY_PATHS else task.pop(key)
                for key in sorted(LEGACY_ROLES & task.keys())
            }
    dataset, options, group_names = workspace_sections(workspace, render_keys)
    for name, images in old_views.items():
        options[name].update(images)
    return dataset, options, group_names
