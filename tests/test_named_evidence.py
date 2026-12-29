import json
import shutil
import sqlite3
from copy import deepcopy

import nibabel as nib
import numpy as np
import pytest

from voxelqc.catalog import digest, version
from voxelqc.reference_data import REFERENCE_FILES
from voxelqc.server import create_app


@pytest.fixture
def named_workspace(tmp_path):
    config = tmp_path / "named.yaml"
    config.write_text("""
tasks:
  Review:
    images:
      anatomy: {name: T1, path: "{subject}/base.nii"}
      first: {name: First run, path: "{subject}/first.nii"}
      second: {name: Second run, path: "{subject}/second.nii"}
      offset: {name: Different grid, path: "{subject}/offset.nii"}
      missing: {name: Missing scan, path: "{subject}/missing.nii"}
    default_overlays: [second, first]
  Direct:
    images:
      anatomy: {name: T1, path: "sample/base.nii"}
      second: {name: Second run, path: "sample/second.nii"}
    default_overlays: [second]
""", encoding="utf-8")
    subject = tmp_path / "sample"
    subject.mkdir()
    for stem, shape in (("base", (5, 6, 7)), ("first", (5, 6, 7, 3)), ("second", (5, 6, 7, 4))):
        image = nib.Nifti1Image(np.ones(shape, dtype=np.float32), np.eye(4))
        image.header.set_xyzt_units("mm", "sec")
        nib.save(image, subject / (stem + ".nii"))
    shifted = np.eye(4)
    shifted[0, 3] = 2
    image = nib.Nifti1Image(np.ones((5, 6, 7), dtype=np.float32), shifted)
    image.header.set_xyzt_units("mm")
    nib.save(image, subject / "offset.nii")
    return create_app(config, tmp_path, tmp_path / "state", tmp_path / "cache")


def source_revisions(geometry, ids):
    return {layer: geometry["headers"][layer]["source_revision"] for layer in ids}


@pytest.mark.parametrize("legacy", [False, True])
def test_bundled_reference_preserves_reviews_across_installations(tmp_path, monkeypatch, legacy):
    config = tmp_path / "review.yaml"
    config.write_text("""
tasks:
  Registration:
    images:
      template: {name: MNI, reference: mni152-2009c-asym-2mm}
      warped: {name: Warped, path: "{subject}/warped.nii.gz"}
    default_underlay: template
    default_overlays: [warped]
""")
    name = "mni152-2009c-asym-2mm"
    (tmp_path / "001").mkdir()
    scan = tmp_path / "001/warped.nii.gz"
    template = tmp_path / "first.nii.gz"
    image = nib.Nifti1Image(np.ones((4, 4, 4), dtype=np.float32), np.eye(4))
    image.header.set_xyzt_units("mm")
    nib.save(image, template)
    shutil.copyfile(template, scan)
    monkeypatch.setitem(REFERENCE_FILES, name, template)
    state = tmp_path / "state"

    def viewer():
        return create_app(config, None, state, tmp_path / "cache").test_client()

    first = viewer()
    case, = first.get("/api/workspace").json["tasks"][0]["cases"]
    url = "/api/review/" + case["id"]
    geometry = "/api/geometry/" + case["id"]
    view = {"mode": "mosaic", "display": "combined", "columns": 0, "zoom": 1,
            "frames": {}, "mask": False, "settings": {},
            "layers": {"underlay": "template", "overlays": ["warped"], "comparison": None,
                       "selected": "warped", "settings": {}},
            "offsets": {"combined": {"x": 0, "y": 0}}, "prepared": [],
            "sources": source_revisions(first.get(geometry).json, ("template", "warped"))}
    record = first.put(url, json={"status": "Flagged", "notes": "Check alignment", "evidence": view})
    assert record.status_code == 200, record.json
    if legacy:
        # An older installation used the absolute reference path and file times.
        old = deepcopy(record.json)
        old["evidence"]["sources"]["template"] = digest(version(template))
        old_revision = digest(("template", [("template", version(template)), ("warped", version(scan))]))
        with sqlite3.connect(state / "reviews.sqlite") as db:
            db.execute("UPDATE review_versions SET revision=?, record=?", (old_revision, json.dumps(old)))
        assert viewer().get(url + "/context").json["record"] == record.json

    copy = tmp_path / "second.nii.gz"
    shutil.copyfile(template, copy)
    monkeypatch.setitem(REFERENCE_FILES, name, copy)
    second = viewer()
    assert second.get(url + "/context").json["record"] == record.json
    assert source_revisions(second.get(geometry).json, view["sources"]) == view["sources"]
    assert second.put(url, json=record.json).status_code == 200
    assert first.get(url + "/context").status_code == 200

    # Changed template content must still invalidate the review.
    nib.save(nib.Nifti1Image(np.zeros(image.shape, dtype=np.float32), np.eye(4)), copy)
    assert second.get(url + "/context").json["record"] is None
    assert "Check alignment" in second.get("/api/review-history.csv").text


def test_named_saved_view_validates_active_layers_order_frames_and_sources(named_workspace):
    with named_workspace.test_client() as client:
        review, direct = client.get("/api/workspace").json["tasks"]
        case, = review["cases"]
        direct_case, = direct["cases"]
        assert client.get("/?case=" + direct_case["id"]).status_code == 200
        assert client.put("/api/review/" + direct_case["id"], json={"status": "Flagged"}).status_code == 400
        geometry = client.get("/api/geometry/" + case["id"]).json
        assert set(geometry["alignment"]["anatomy"]) == {"first", "second"}
        frames = {"first": 3, "second": 4}
        layers = {"underlay": "anatomy", "overlays": ["first", "second"], "comparison": None,
                  "selected": "second", "settings": {"second": {"cmap": "magma", "opacity": .2}}}
        evidence = {"mode": "mosaic", "display": "combined", "columns": 0, "zoom": 1,
                    "frames": frames, "mask": False, "settings": {"n_slices": 3}, "layers": layers,
                    "offsets": {"combined": {"x": 0, "y": .2}}, "prepared": [],
                    "sources": source_revisions(geometry, ("anatomy", "first", "second"))}
        url = "/api/review/" + case["id"]
        assert client.put(url, json={"status": "Flagged", "evidence": evidence}).json["evidence"] == evidence
        for invalid in [
            {"frames": {"first": 4, "second": 4}},
            {"layers": {**layers, "overlays": ["second", "first"]}},
            {"layers": {**layers, "selected": "missing"}},
            {"layers": {**layers, "settings": {"second": {"opacity": 2}}}},
            {"sources": {**evidence["sources"], "second": "changed"}},
        ]:
            attempt = client.put(url, json={"status": "Flagged", "evidence": {**evidence, **invalid}})
            assert attempt.status_code == 422

        interactive = deepcopy(evidence)
        for key in ("mode", "columns", "offsets", "prepared"):
            del interactive[key]
        interactive["positions"] = {"combined": [1, 2, 3]}
        interactive["cameras"] = {"combined": {"pan": [.1, 0, 0], "sliceType": 4, "azimuth": 40, "elevation": 10}}
        assert client.put(url, json={"status": "Flagged", "evidence": interactive}).json["evidence"] == interactive
        assert client.get("/api/workspace").json["reviews"][case["id"]]["evidence"] == interactive


@pytest.mark.parametrize("mosaic", [False, True])
def test_saved_grid_records_all_readable_checked_images_on_independent_grids(named_workspace, mosaic):
    with named_workspace.test_client() as client:
        case, = client.get("/api/workspace").json["tasks"][0]["cases"]
        geometry = client.get("/api/geometry/" + case["id"]).json
        assert geometry["alignment"]["offset"] == []
        layers = {"underlay": None, "base": None, "overlays": [], "comparison": None,
                  "checked": ["first", "second", "offset", "missing"], "selected": "offset",
                  "settings": {"offset": {"cmap": "magma"}}}
        sources = source_revisions(geometry, ("first", "second", "offset"))
        panes = [f"image:{layer}" for layer in sources]
        evidence = {"display": "grid", "zoom": 1, "mask": False, "layers": layers,
                    "settings": {}, "frames": {"first": 3, "second": 4}, "sources": sources}
        if mosaic:
            evidence.update(mode="mosaic", columns=0, prepared=[],
                            offsets={pane: {"x": 0, "y": .2} for pane in panes})
        else:
            camera = {"pan": [0, 0, 0], "sliceType": 4, "azimuth": 40, "elevation": 10}
            evidence.update(positions={pane: [1, 2, 3] for pane in panes},
                            cameras=dict.fromkeys(panes, camera))
        url = "/api/review/" + case["id"]
        result = client.put(url, json={"status": "Flagged", "evidence": evidence})
        assert result.status_code == 200, result.json
        assert result.json["evidence"] == evidence
        assert client.get("/api/workspace").json["reviews"][case["id"]]["evidence"] == evidence

        centers = {pane: {"x": .5, "y": (index + 1) / 4} for index, pane in enumerate(panes)}
        centered = {**evidence, "centers": centers}
        saved = client.put(url, json={"status": "Flagged", "evidence": centered})
        if mosaic:
            assert saved.status_code == 200, saved.json
            assert saved.json["evidence"] == centered
            for invalid in (None, {}, {panes[0]: centers[panes[0]]},
                            {**centers, panes[0]: {"x": False, "y": .5}},
                            {**centers, panes[1]: {"x": .5, "y": 1.01}}):
                response = client.put(url, json={"status": "Flagged", "evidence": {**evidence, "centers": invalid}})
                assert response.status_code == 422, response.json
            assert client.get(url + "/context").json["record"]["evidence"] == centered
        else:
            assert saved.status_code == 422

        pane_field = "offsets" if mosaic else "cameras"
        invalid_pages = (0, 1) if mosaic else (-1, 1, True)
        for invalid in (
            *({"grid_page": page} for page in invalid_pages),
            {"sources": source_revisions(geometry, ("first", "second"))},
            {"frames": {"first": 2}},
            {"layers": {**layers, "checked": ["second", "first", "offset"]}},
            {"layers": {**layers, "checked": ["first", "second", "offset", "offset"]}},
            {"layers": {**layers, "selected": "missing"}},
            {"layers": {**layers, "base": "first"}},
            {pane_field: {panes[0]: evidence[pane_field][panes[0]]}},
        ):
            response = client.put(url, json={"status": "Flagged", "evidence": {**evidence, **invalid}})
            assert response.status_code == 422, response.json


def test_saved_stack_can_use_a_checked_image_as_base_without_an_underlay(named_workspace):
    with named_workspace.test_client() as client:
        case, = client.get("/api/workspace").json["tasks"][0]["cases"]
        geometry = client.get("/api/geometry/" + case["id"]).json
        layers = {"underlay": None, "base": "first", "overlays": ["second"], "comparison": None,
                  "checked": ["first", "second", "offset", "missing"], "selected": "second", "settings": {}}
        evidence = {"mode": "mosaic", "display": "combined", "columns": 0, "zoom": 1,
                    "frames": {"first": 3, "second": 4}, "mask": False, "settings": {}, "layers": layers,
                    "offsets": {"combined": {"x": 0, "y": 0}}, "prepared": [],
                    "sources": source_revisions(geometry, ("first", "second"))}
        url = "/api/review/" + case["id"]
        result = client.put(url, json={"status": "Flagged", "evidence": evidence})
        assert result.status_code == 200, result.json
        assert result.json["evidence"] == evidence
        for invalid in (
            {**layers, "base": "second", "overlays": ["first"]},
            {**layers, "overlays": ["second", "offset"]},
            {**layers, "underlay": "first"},
        ):
            response = client.put(url, json={"status": "Flagged", "evidence": {**evidence, "layers": invalid}})
            assert response.status_code == 422, response.json

        solo = {**evidence, "display": "underlay", "frames": {}, "offsets": {"underlay": {"x": 0, "y": 0}},
                "layers": {**layers, "base": "offset", "overlays": [], "checked": ["offset"], "selected": "offset"},
                "sources": source_revisions(geometry, ("offset",))}
        assert client.put(url, json={"status": "Flagged", "evidence": solo}).json["evidence"] == solo
