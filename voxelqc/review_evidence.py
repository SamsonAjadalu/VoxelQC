"""Validate saved review views against the current case inputs."""

import math
import re

from .catalog import digest
from .imaging import geometry, named_geometry, resampling_plan, settings_for, validate_layer_settings, version


DISPLAY_PANES = {
    "underlay": {"underlay"}, "overlay": {"overlay"}, "combined": {"combined"},
    "side_by_side": {"underlay", "overlay"},
}
INTERACTIVE_GRID_PAGE_SIZE = 6


def validate_resampling(evidence, headers, base, overlays):
    expected = resampling_plan(headers, base, overlays) if overlays else None
    if evidence.get("resampling") != expected or (expected is None and "resampling" in evidence):
        raise ValueError("Invalid saved view resampling")


def validate_evidence(evidence, task, paths, supporting_figures=None, timelines=None):
    if isinstance(evidence, dict) and "supporting_figure" in evidence:
        evidence = evidence.copy()
        figure = evidence.pop("supporting_figure")
        if (not isinstance(figure, dict) or set(figure) != {"id", "revision"} or
                not isinstance(figure["id"], str) or not isinstance(figure["revision"], str)):
            raise ValueError("Invalid saved supporting figure")
        path = (supporting_figures or {}).get(figure["id"])
        try:
            current = digest(version(path)) if path is not None else None
        except OSError:
            current = None
        if figure["revision"] != current:
            raise ValueError("The displayed supporting figure changed or is unavailable")
    if isinstance(evidence, dict) and "timeline_revisions" in evidence:
        evidence = evidence.copy()
        revisions = evidence.pop("timeline_revisions")
        frames = evidence.get("frames")
        if (evidence.get("mode") == "mosaic" or not isinstance(revisions, dict) or not isinstance(frames, dict)
                or revisions.keys() - frames.keys() or not all(
                    isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) for value in revisions.values())):
            raise ValueError("Invalid saved timeline revisions")
        if any((timelines or {}).get(role) != revision for role, revision in revisions.items()):
            raise ValueError("The displayed timeline changed or is unavailable")
    if task.get("images"):
        return validate_named_evidence(evidence, task, paths)
    if isinstance(evidence, dict) and evidence.get("mode") == "mosaic":
        return validate_mosaic_evidence(evidence, task, paths)
    required = {"display", "positions", "frames", "sources", "mask", "settings"}
    if not isinstance(evidence, dict) or set(evidence) - {"appearance", "zoom", "cameras", "resampling"} != required:
        raise ValueError("Invalid saved view")
    display, positions, frames, sources, mask, settings = (
        evidence[key] for key in ("display", "positions", "frames", "sources", "mask", "settings")
    )
    if task["kind"] != "mri" or not isinstance(display, str) or display not in DISPLAY_PANES:
        raise ValueError("Saved view requires an Interactive image")
    if not all(isinstance(value, dict) for value in (positions, frames, sources, settings)) or type(mask) is not bool:
        raise ValueError("Invalid saved view")
    if set(positions) != DISPLAY_PANES[display] or not all(valid_triplet(point) for point in positions.values()):
        raise ValueError("Saved view requires a finite RAS position for each displayed pane")
    zoom = evidence.get("zoom", 1)
    if type(zoom) not in (int, float) or not 1 <= zoom <= 4:
        raise ValueError("Invalid saved Interactive zoom")
    if "cameras" in evidence:
        cameras = evidence["cameras"]
        if not isinstance(cameras, dict) or set(cameras) != set(positions) or not all(
            valid_camera(camera) for camera in cameras.values()
        ):
            raise ValueError("Invalid saved Interactive camera")
    roles = {"underlay", "overlay"} if display == "combined" else DISPLAY_PANES[display]
    current = geometry(paths)
    headers = current["headers"]
    if roles - headers.keys() or (display == "combined" and not current["combined"]):
        raise ValueError("The saved view's image layers are unavailable")
    validate_resampling(evidence, headers, "underlay", ["overlay"] if display == "combined" else [])
    if mask and (display != "combined" or not current["mask"] or not current["overlay_mask"]):
        raise ValueError("The saved view's mask is unavailable")
    appearance = evidence.get("appearance", {})
    if not isinstance(appearance, dict) or appearance.keys() - positions.keys():
        raise ValueError("Invalid saved comparison")
    for pane, state in appearance.items():
        if state == "mask-outline" and pane != "overlay" and current["mask"]:
            continue
        if pane == "combined" and state == "overlay-outline" and headers["overlay"]["frames"] == 1:
            continue
        if pane == "combined" and state in ("underlay", "overlay") and all(headers[r]["frames"] == 1 for r in roles):
            continue
        raise ValueError("Invalid saved comparison")
    expected = roles | ({"mask"} if mask or "mask-outline" in appearance.values() else set())
    validate_sources_and_frames(sources, frames, {role: headers[role]["interactive_revision"] for role in expected},
                                {role: headers[role]["frames"] for role in roles})
    validate_settings(task, settings)


def validate_named_evidence(evidence, task, paths):
    common = {"display", "frames", "sources", "mask", "settings", "layers", "zoom"}
    mosaic = isinstance(evidence, dict) and evidence.get("mode") == "mosaic"
    fields = ({"mode", "columns", "offsets", "prepared"} if mosaic else {"positions", "cameras"})
    optional = {"resampling", "centers"} if mosaic else {"appearance", "grid_page", "resampling"}
    if not isinstance(evidence, dict) or set(evidence) - optional != common | fields or evidence["mask"] is not False:
        raise ValueError("Invalid saved named image view")
    display = evidence["display"]
    if not isinstance(display, str) or display not in DISPLAY_PANES.keys() | {"grid"}:
        raise ValueError("Invalid saved display")
    layers = evidence["layers"]
    layer_fields = {"underlay", "overlays", "comparison", "selected", "settings"}
    if not isinstance(layers, dict) or layers.keys() not in (layer_fields, layer_fields | {"checked", "base"}):
        raise ValueError("Invalid saved layer selection")
    ids = [image["id"] for image in task["images"]]
    underlay, overlays, comparison = (layers[key] for key in ("underlay", "overlays", "comparison"))
    has_comparison = display in {"overlay", "side_by_side"}
    if ((underlay is not None and underlay not in ids) or not isinstance(overlays, list)
            or overlays != [layer for layer in ids if layer in overlays]
            or (display == "combined") != bool(overlays)
            or (has_comparison and (comparison not in ids or comparison == underlay))
            or (not has_comparison and comparison is not None) or underlay in overlays):
        raise ValueError("The saved view's layers are no longer configured in the same order")
    current = named_geometry(paths)
    headers = current["headers"]
    compatible = current["stackable" if "resampling" in evidence else "alignment"]
    if "checked" in layers:
        panes, rendered = named_layer_presentation(display, layers, ids, current, compatible)
        base = layers["base"]
    else:
        if (display == "grid" or underlay not in headers
                or set(overlays) - set(compatible[underlay])):
            raise ValueError("The saved view's image layers are unavailable")
        panes = DISPLAY_PANES[display]
        base = underlay
        rendered = [comparison] if display == "overlay" else [underlay, *overlays]
        if display == "side_by_side":
            rendered.append(comparison)
    if set(rendered) - headers.keys():
        raise ValueError("The saved view's image layers are unavailable")
    validate_resampling(evidence, headers, base, overlays)
    if "grid_page" in evidence:
        page = evidence["grid_page"]
        if display != "grid" or type(page) is not int or not 0 <= page * INTERACTIVE_GRID_PAGE_SIZE < len(rendered):
            raise ValueError("Invalid saved image page")
        start = page * INTERACTIVE_GRID_PAGE_SIZE
        rendered = rendered[start:start + INTERACTIVE_GRID_PAGE_SIZE]
        panes = {f"image:{layer}" for layer in rendered}
    if layers["selected"] not in rendered or not isinstance(layers["settings"], dict) or (
            layers["settings"].keys() - set(rendered)):
        raise ValueError("Invalid saved active layer or layer settings")
    zoom, frames, sources, settings = (evidence[key] for key in ("zoom", "frames", "sources", "settings"))
    if type(zoom) not in (int, float) or not 1 <= zoom <= 4 or not all(
            isinstance(value, dict) for value in (frames, sources, settings)):
        raise ValueError("Invalid saved view layout")
    if mosaic:
        columns = evidence["columns"]
        if (type(columns) is not int or (columns != 0 and not 2 <= columns <= 10)
                or evidence["prepared"] != [] or not valid_mosaic_pan(evidence, panes)):
            raise ValueError("Invalid saved Mosaic layout")
    else:
        positions, cameras = evidence["positions"], evidence["cameras"]
        if not all(isinstance(values, dict) and values.keys() == panes and all(test(v) for v in values.values())
                   for values, test in ((positions, valid_triplet), (cameras, valid_camera))):
            raise ValueError("Invalid saved Interactive position or camera")
        appearance = evidence.get("appearance", {})
        if not isinstance(appearance, dict) or appearance.keys() - {"combined"}:
            raise ValueError("Invalid saved comparison")
        if appearance:
            state = appearance["combined"]
            if (display != "combined" or len(overlays) != 1 or headers[overlays[0]]["frames"] != 1
                    or state not in ("underlay", "overlay", "overlay-outline")
                    or (state != "overlay-outline" and headers[base]["frames"] != 1)):
                raise ValueError("Invalid saved comparison")
    revision_key = "source_revision" if mosaic else "interactive_revision"
    validate_sources_and_frames(sources, frames, {layer: headers[layer][revision_key] for layer in rendered},
                                {layer: headers[layer]["frames"] for layer in rendered})
    reset_settings = {**dict.fromkeys(task["settings"], ""), **settings}
    validate_settings(task, reset_settings)
    validate_layer_settings({**task, "settings": settings_for(task, reset_settings)}, layers["settings"])


def named_layer_presentation(display, layers, ids, current, compatible):
    underlay, checked, base, overlays, comparison = (
        layers[key] for key in ("underlay", "checked", "base", "overlays", "comparison")
    )
    headers = current["headers"]
    if (not isinstance(checked, list) or checked != [layer for layer in ids if layer in checked]
            or underlay in checked or (underlay is not None and underlay not in headers)):
        raise ValueError("Invalid saved layer selection")
    visible = [layer for layer in checked if layer in headers]
    if underlay is not None:
        visible.insert(0, underlay)
    if display == "grid":
        if base is not None or not visible:
            raise ValueError("Invalid saved grid")
        return {f"image:{layer}" for layer in visible}, visible
    if not isinstance(base, str) or base not in headers:
        raise ValueError("The saved view's base is unavailable")
    if display == "overlay":
        return DISPLAY_PANES[display], [comparison]
    if display == "side_by_side":
        if underlay is None or base != underlay:
            raise ValueError("The saved side by side view requires an underlay")
        return DISPLAY_PANES[display], [underlay, comparison]
    if not visible or base != visible[0]:
        raise ValueError("The saved view's base has changed")
    if overlays != [layer for layer in visible[1:] if layer in compatible[base]]:
        raise ValueError("The saved view's image layers are unavailable")
    return DISPLAY_PANES[display], [base, *overlays]


def valid_offset(offset):
    return (isinstance(offset, dict) and set(offset) == {"x", "y"} and
            all(type(value) in (int, float) and 0 <= value <= 1 for value in offset.values()))


def valid_mosaic_pan(evidence, panes):
    # Older views stored only scroll-range offsets. New views also preserve
    # the point in each image independently of the original viewport size.
    def valid(positions):
        return (isinstance(positions, dict) and positions.keys() == panes
                and all(valid_offset(point) for point in positions.values()))

    return valid(evidence["offsets"]) and ("centers" not in evidence or valid(evidence["centers"]))


def valid_triplet(point):
    return isinstance(point, list) and len(point) == 3 and all(
        type(value) in (int, float) and -1e9 < value < 1e9 for value in point
    )


def valid_camera(camera):
    if not isinstance(camera, dict):
        return False
    if "clip" in camera:
        # NiiVue has six active clipping presets. Its wheel adjusts depth
        # independently of the preset, from -1.5 to 1.5.
        clip = camera["clip"]
        if not (isinstance(clip, dict) and set(clip) == {"plane", "preset"}
                and valid_triplet(clip["plane"]) and -1.5 <= clip["plane"][0] <= 1.5
                and type(clip["preset"]) is int and 1 <= clip["preset"] <= 6):
            return False
    # NiiVue's supported slice layouts run from axial (0) to 3D render (4).
    return (set(camera) - {"clip"} == {"pan", "sliceType", "azimuth", "elevation"}
            and valid_triplet(camera["pan"]) and type(camera["sliceType"]) is int and 0 <= camera["sliceType"] <= 4
            and all(type(value) in (int, float) and -1e9 < value < 1e9
                    for value in (camera["azimuth"], camera["elevation"])))


def validate_mosaic_evidence(evidence, task, paths):
    required = {"mode", "display", "frames", "sources", "mask", "settings", "columns", "zoom", "offsets", "prepared"}
    if set(evidence) - {"resampling", "centers"} != required:
        raise ValueError("Invalid saved Mosaic view")
    display, sources, frames, settings, offsets, prepared = (
        evidence[key] for key in ("display", "sources", "frames", "settings", "offsets", "prepared")
    )
    if task["kind"] != "mri" or not isinstance(display, str) or display not in DISPLAY_PANES:
        raise ValueError("Saved Mosaic view requires an MRI case")
    if not all(isinstance(value, dict) for value in (sources, frames, settings, offsets)) or type(evidence["mask"]) is not bool:
        raise ValueError("Invalid saved Mosaic view")
    panes = DISPLAY_PANES[display]
    columns, zoom = evidence["columns"], evidence["zoom"]
    if type(columns) is not int or (columns != 0 and not 2 <= columns <= 10) or type(zoom) not in (int, float) or not 1 <= zoom <= 4:
        raise ValueError("Invalid saved Mosaic layout")
    if not valid_mosaic_pan(evidence, panes):
        raise ValueError("Invalid saved Mosaic pan")
    current = geometry(paths)
    headers = current["headers"]
    roles = {"underlay", "overlay"} if display == "combined" else panes
    primary = "combined" if current["aligned"] else "underlay"
    if (not isinstance(prepared, list) or prepared not in ([], [primary])
            or (prepared and (primary not in panes or not current.get("output_revision")
                              or (display == "side_by_side" and current["aligned"])))):
        raise ValueError("Invalid saved prepared mosaic")
    if (roles - headers.keys() - set(prepared)) or (display == "combined" and not current["combined"]):
        raise ValueError("The saved view's image layers are unavailable")
    validate_resampling(evidence, headers, "underlay", ["overlay"] if display == "combined" else [])
    image_roles = roles & headers.keys()
    revisions = {role: headers[role]["source_revision"] for role in image_roles}
    if prepared:
        revisions["output"] = current["output_revision"]
    shared_grid = display == "combined" or (display == "side_by_side" and current["aligned"])
    if shared_grid:
        has_mask = current["mask"] and current["overlay_mask"]
        if display == "combined" and evidence["mask"] and "mask" in paths and not has_mask:
            raise ValueError("The saved view's mask is unavailable")
    else:
        has_mask = ("underlay" in image_roles and current["mask"]) or ("overlay" in image_roles and current["overlay_mask"])
    if evidence["mask"] and has_mask:
        revisions["mask"] = headers["mask"]["source_revision"]
    validate_sources_and_frames(sources, frames, revisions, {role: headers[role]["frames"] for role in image_roles})
    if prepared and frames and (display != "side_by_side" or "underlay" in frames):
        raise ValueError("A prepared mosaic cannot restore a different frame")
    validate_settings(task, {**dict.fromkeys(task["settings"], ""), **settings})


def validate_sources_and_frames(sources, frames, revisions, totals):
    if sources != revisions:
        raise ValueError("An image used by this view has changed. Reopen it before saving evidence.")
    if set(frames) != {role for role, total in totals.items() if total > 1} or any(
        type(frame) is not int or not 1 <= frame <= totals[role] for role, frame in frames.items()
    ):
        raise ValueError("Saved view has a frame outside the image")


def validate_settings(task, settings):
    if any(type(value) not in (str, bool, int, float) or (isinstance(value, float) and not math.isfinite(value))
           for value in settings.values()):
        raise ValueError("Invalid saved view settings")
    settings_for(task, settings)
