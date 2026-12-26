import csv
import io
import json

import nibabel as nib
import numpy as np
import pytest

from legacy_review_fixture import legacy_fixture_sections
from voxelqc import config as workspace_config

from voxelqc.server import create_app
from review_client import put_current_review


@pytest.fixture(autouse=True)
def exercise_legacy_review(monkeypatch):
    monkeypatch.setattr(workspace_config, "yaml_sections", legacy_fixture_sections)


def workspace(tmp_path):
    root = tmp_path / "example"
    root.mkdir()
    for name in ("alpha.one", "alpha.two"):
        image = nib.Nifti1Image(np.ones((3, 3, 3, 4)), np.eye(4))
        image.header.set_xyzt_units("mm", "msec")
        image.header.set_zooms((1, 1, 1, 800))
        nib.save(image, root / f"{name}.nii")
    config = tmp_path / "review.yaml"
    config.write_text('''tasks:
  Functional review:
    underlay: "{subject}.{run}.nii"
    timeline:
      underlay:
        file: ["{subject}.{run}.tsv", "{subject}.csv"]
        frame_column: volume
        frame_base: 0
        traces:
          - {column: difference, units: mm}
          - {column: excluded, kind: marker}
''')
    args = (config, root, tmp_path / "state", tmp_path / "cache")
    return args


def test_sparse_indexed_data_checked_against_the_exact_run(tmp_path):
    args = workspace(tmp_path)
    root = args[1]
    exact = root / "alpha.one.tsv"
    exact.write_text("volume\tdifference\texcluded\n2\t1.3\ttrue\n0\tNA\tfalse\n")
    (root / "alpha.csv").write_text("volume,difference,excluded\n0,98,1\n")
    app = create_app(*args)
    cases = app.extensions["catalog"].tasks["Functional review"]["cases"]
    first, second = (f"/api/timeline/{case['id']}/underlay" for case in cases)
    client = app.test_client()
    data = client.get(first).json
    assert data["seconds_per_frame"] == 0.8
    assert [trace["values"] for trace in data["traces"]] == [[None, None, 1.3, None], [0, None, 1, None]]
    assert client.get(second).status_code == 404
    expected = data["revision"]
    case_id = cases[0]["id"]
    geometry = f"/api/geometry/{case_id}?timeline_revisions=1"
    assert client.get(geometry).json["timeline_revisions"] == {"underlay": expected}
    exact.write_text("volume\tdifference\texcluded\n2\t9.9\tfalse\n")
    assert client.get(geometry).json["timeline_revisions"]["underlay"] != expected
    assert client.get(first).json["traces"][0]["values"][2] == 9.9
    exact.write_text("volume\tdifference\texcluded\n0\t1\t0\n0\t2\t0\n")
    assert client.get(first).status_code == 422
    exact.write_text("volume\tdifference\texcluded\n8\t1\t0\n")
    assert client.get(first).status_code == 422


def test_new_flag_cannot_capture_a_replaced_timeline(tmp_path):
    args = workspace(tmp_path)
    trace = args[1] / "alpha.one.tsv"
    trace.write_text("volume\tdifference\texcluded\n0\t1\t0\n")
    app = create_app(*args)
    case = app.extensions["catalog"].tasks["Functional review"]["cases"][0]["id"]
    client = app.test_client()
    revision = client.get(f"/api/timeline/{case}/underlay").json["revision"]
    geometry = client.get(f"/api/geometry/{case}").json
    evidence = dict(display="underlay", positions={"underlay":[1, 1, 1]}, frames={"underlay":1}, mask=False,
                    sources={"underlay":geometry["headers"]["underlay"]["interactive_revision"]}, settings={},
                    timeline_revisions={"underlay":revision})
    trace.write_text("volume\tdifference\texcluded\n0\t9\t0\n")
    url = f"/api/review/{case}"
    response = put_current_review(client, url, json={"status":"Flagged", "evidence":evidence})
    assert response.status_code == 422 and "timeline changed" in response.json["error"]
    assert case not in client.get("/api/workspace").json["reviews"]
    evidence["timeline_revisions"]["underlay"] = client.get(f"/api/timeline/{case}/underlay").json["revision"]
    assert put_current_review(client, url, json={"status":"Flagged", "evidence":evidence}).status_code == 200
    trace.write_text("volume\tdifference\texcluded\n0\t12\t0\n")
    assert put_current_review(client, url, json={"status":"Flagged", "evidence":evidence}).status_code == 422
    assert client.get("/api/workspace").json["reviews"][case]["evidence"] == evidence


def test_timeline_retry_discovers_only_exact_case_paths(tmp_path):
    args = workspace(tmp_path)
    config, root, *_ = args
    config.write_text(config.read_text().replace('"{subject}.csv"', '"{subject}.csv", "{subject}.{run}.csv"'))
    app = create_app(*args)
    case = app.extensions["catalog"].tasks["Functional review"]["cases"][1]
    client = app.test_client()
    url = f"/api/timeline/{case['id']}/underlay"

    (root / "alpha.csv").write_text("volume,difference,excluded\n0,98,1\n")
    (root / "alpha.one.tsv").write_text("volume\tdifference\texcluded\n0\t3.5\t0\n")
    assert client.get(url).status_code == 404

    (root / "alpha.two.tsv").write_text("volume\tdifference\texcluded\n0\t2.5\t0\n")
    response = client.get(url)
    assert response.status_code == 200
    assert response.json["traces"][0]["values"] == [2.5, None, None, None]

    (root / "alpha.two.csv").write_text("volume,difference,excluded\n0,4.5,1\n")
    assert client.get(url).status_code == 422


def test_voxel_trace_samples_scaled_compressed_nifti(tmp_path):
    args = workspace(tmp_path)
    path = args[1] / "alpha.one.nii"
    data = np.arange(108, dtype=np.int16).reshape(3, 3, 3, 4)
    image = nib.Nifti1Image(data, np.eye(4))
    image.header.set_slope_inter(2, 5)
    nib.save(image, path.with_suffix(".nii.gz"))
    path.unlink()
    args[0].write_text(args[0].read_text().replace('"{subject}.{run}.nii"', '["{subject}.{run}.nii", "{subject}.{run}.nii.gz"]'))
    app = create_app(*args)
    case = app.extensions["catalog"].tasks["Functional review"]["cases"][0]["id"]
    client = app.test_client()
    origin = "/api/volume/" + case + "/underlay/voxel/"
    assert client.get(origin + "1/2/0").json["values"] == (data[1, 2, 0] * 2 + 5).tolist()
    assert client.get(origin + "0/1/2").json["values"] == (data[0, 1, 2] * 2 + 5).tolist()
    assert len(list(args[3].glob("*.nii"))) == 1
    assert client.get(origin + "3/0/0").status_code == 422


def test_evidence_is_atomic_exported_and_preserved_with_flag_details(tmp_path):
    args = workspace(tmp_path)
    app = create_app(*args)
    case = app.extensions["catalog"].tasks["Functional review"]["cases"][0]["id"]
    client = app.test_client()
    route = "/api/review/" + case
    revision = client.get("/api/geometry/" + case).json["headers"]["underlay"]["source_revision"]
    view = dict(display="underlay", positions={"underlay": [1, 1, 1]}, frames={"underlay": 3},
                sources={"underlay": revision}, mask=False, settings={})
    unreviewed = dict(status="Unreviewed", reason="", notes="")
    flagged = dict(status="Flagged", reason="Motion", notes="Signal jump", evidence=view)
    assert client.put(route, json={**flagged, "expected": unreviewed}).json == flagged
    assert client.put(route, json={**flagged, "expected": unreviewed}).json == flagged
    assert put_current_review(client, route, json={"status": "Passed", "expected": unreviewed}).status_code == 409
    assert client.put(route, json={**flagged, "evidence": {**view, "frames": {"underlay": 8}}}).status_code == 422
    reopened = create_app(*args).test_client()
    assert reopened.get("/api/workspace").json["reviews"][case] == flagged
    rows = list(csv.DictReader(io.StringIO(reopened.get("/api/export.csv").text)))
    assert json.loads(rows[0]["evidence"]) == view
    retained = put_current_review(reopened, route, json={"status": "Passed", "expected": flagged}).json
    assert retained == {**flagged, "status": "Passed"}
    assert all(not row["evidence"] for row in csv.DictReader(io.StringIO(reopened.get("/api/export.csv").text)))
    assert reopened.put(route, json={"status": "Flagged", "expected": retained}).json == flagged


@pytest.mark.parametrize("clip", [None, {"plane": [-.25, 270, 0], "preset": 1}])
def test_interactive_evidence_validates_and_persists_camera(tmp_path, clip):
    args = workspace(tmp_path)
    app = create_app(*args)
    case = app.extensions["catalog"].tasks["Functional review"]["cases"][0]["id"]
    client = app.test_client()
    route = f"/api/review/{case}"
    revision = client.get(f"/api/geometry/{case}").json["headers"]["underlay"]["source_revision"]
    camera = dict(pan=[2.5, -4, 1], sliceType=4, azimuth=117, elevation=13)
    if clip is not None:
        camera["clip"] = clip
    view = dict(display="underlay", positions={"underlay": [1, 1, 1]}, frames={"underlay": 2},
                sources={"underlay": revision}, mask=False, settings={}, zoom=1.75,
                cameras={"underlay": camera})
    flagged = dict(status="Flagged", notes="Zoomed finding", reason="Motion", evidence=view)
    assert client.put(route, json=flagged).json == flagged
    for change in (
        {"zoom": 0},
        {"cameras": {}},
        {"cameras": {"overlay": camera}},
        {"cameras": {"underlay": {**camera, "pan": [1, None, 3]}}},
        {"cameras": {"underlay": {**camera, "sliceType": 5}}},
        {"cameras": {"underlay": {**camera, "azimuth": "117"}}},
        {"cameras": {"underlay": {**camera, "clip": None}}},
        {"cameras": {"underlay": {**camera, "clip": {"plane": [0, 90], "preset": 2}}}},
        {"cameras": {"underlay": {**camera, "clip": {"plane": [2, 90, 0], "preset": 2}}}},
        {"cameras": {"underlay": {**camera, "clip": {"plane": [0, 90, 0], "preset": 7}}}},
        {"cameras": {"underlay": {**camera, "clip": {"plane": [0, 90, 0], "preset": True}}}},
    ):
        assert client.put(route, json={**flagged, "evidence": {**view, **change}}).status_code == 422
    reopened = create_app(*args).test_client()
    assert reopened.get("/api/workspace").json["reviews"][case] == flagged


def test_mosaic_evidence_validates_render_and_frame_metadata(tmp_path):
    args = workspace(tmp_path)
    app = create_app(*args)
    case = app.extensions["catalog"].tasks["Functional review"]["cases"][0]["id"]
    client = app.test_client()
    route = f"/api/review/{case}"
    revision = client.get(f"/api/geometry/{case}").json["headers"]["underlay"]["source_revision"]
    view = dict(mode="mosaic", display="underlay", frames={"underlay": 3}, sources={"underlay": revision},
                mask=True, settings={"n_slices": 6}, columns=3, zoom=2, offsets={"underlay": {"x": .4, "y": .6}},
                prepared=[])
    flagged = dict(status="Flagged", notes="Mosaic crop", reason="Motion", evidence=view)
    assert client.put(route, json=flagged).json == flagged
    for change in ({"columns": 17}, {"zoom": 0}, {"frames": {"underlay": 8}}, {"offsets": {}},
                   {"sources": {"underlay": "stale"}}, {"prepared": ["underlay"]}):
        assert client.put(route, json={**flagged, "evidence": {**view, **change}}).status_code == 422
    assert client.get("/api/workspace").json["reviews"][case] == flagged
