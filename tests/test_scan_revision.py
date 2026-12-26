import json
import os
from pathlib import Path

import nibabel as nib
import numpy as np
import pytest
import yaml
from PIL import Image

from voxelqc.server import create_app


def save_series(path, offset=0):
    values = np.arange(3 * 3 * 3 * 3, dtype=np.float32).reshape((3, 3, 3, 3)) + offset
    image = nib.Nifti1Image(values, np.eye(4))
    image.header.set_xyzt_units("mm", "sec")
    nib.save(image, path)
    return values


def test_scan_revision_guards_render_and_trace_requests(tmp_path):
    config = tmp_path / "workspace.yaml"
    config.write_text('''tasks:
  MRI:
    images:
      raw: {name: Raw series, path: "{subject}.nii.gz"}
    timeline:
      raw:
        file: "{subject}.csv"
        traces: [{column: metric}]
''')
    scan = tmp_path / "001.nii.gz"
    original = save_series(scan)
    (tmp_path / "001.csv").write_text("metric\n1\n2\n3\n")
    app = create_app(config, None, tmp_path / "state", tmp_path / "cache")
    client = app.test_client()
    case, = client.get("/api/workspace").json["tasks"][0]["cases"]
    base = f"/api/volume/{case['id']}/image/raw"
    geom = client.get(f"/api/geometry/{case['id']}").json
    context = client.get(f"/api/review/{case['id']}/context").json
    assert geom["review_revision"] == context["revision"]
    headers = {"X-VoxelQC-Review-Revision": geom["review_revision"]}
    trace = base + "/voxel/1/1/1"
    assert client.get(trace, headers=headers).json["values"] == original[1, 1, 1].tolist()

    updated = save_series(scan, 1000)
    routes = [base + "/frame/1.nii", trace, f"/api/timeline/{case['id']}/raw",
              f"/api/mosaic/{case['id']}/underlay.png?layers=" + json.dumps(["raw"])]
    for route in routes:
        response = client.get(route, headers=headers)
        assert response.status_code == 409 and "Reload" in response.json["error"]
    fresh = client.get(f"/api/geometry/{case['id']}").json
    assert fresh["review_revision"] != geom["review_revision"]
    assert client.get(trace, headers={"X-VoxelQC-Review-Revision": fresh["review_revision"]}).json["values"] == updated[1, 1, 1].tolist()


def test_figure_pixels_and_etag_must_match_the_displayed_revision(tmp_path):
    config = tmp_path / "workspace.yaml"
    config.write_text('''tasks:
  Figures:
    figures: [{name: Image, path: "{subject}.png"}]
''')
    path = tmp_path / "001.png"
    Image.new("RGB", (4, 4), "red").save(path)
    Image.new("RGB", (4, 4), "green").save(tmp_path / "002.png")
    client = create_app(config, None, tmp_path / "state", tmp_path / "cache").test_client()
    case, other = client.get("/api/workspace").json["tasks"][0]["cases"]
    geom = client.get(f"/api/geometry/{case['id']}").json
    role, asset = next(iter(case["assets"].items()))
    url = f"/api/assets/{asset}/001.png"
    headers = {"X-VoxelQC-Source-Revision":geom["asset_revisions"][role],
               "X-VoxelQC-Review-Revision":geom["review_revision"], "X-VoxelQC-Case":case["id"]}
    initial = client.get(url, headers=headers)
    assert initial.status_code == 200
    other_asset = other["assets"][role]
    assert client.get(f"/api/assets/{other_asset}/002.png", headers=headers).status_code == 409
    assert client.get(url, headers={**headers, "If-None-Match":initial.headers["ETag"]}).status_code == 304
    Image.new("RGB", (5, 5), "blue").save(path)
    assert client.get(url, headers=headers).status_code == 409
    current = client.get(url, headers={"If-None-Match":initial.headers["ETag"]})
    assert current.status_code == 200 and current.headers["ETag"] != initial.headers["ETag"]
    assert current.data == path.read_bytes()


def test_new_timeline_path_cannot_be_reinterpreted_as_another_case(tmp_path):
    config = tmp_path / "workspace.yaml"
    config.write_text('''tasks:
  MRI:
    images:
      raw: {name: Raw, path: "{subject}/raw.nii.gz"}
      proc: {name: Processed, path: "{subject}/proc.nii.gz"}
    timeline:
      raw: {file: "{subject}/trace.csv", traces: [{column: metric}]}
      proc: {file: "sub-{subject}/trace.csv", traces: [{column: metric}]}
''')
    for subject in ("001", "sub-001"):
        folder = tmp_path / subject
        folder.mkdir()
        save_series(folder / "raw.nii.gz")
        save_series(folder / "proc.nii.gz")
    client = create_app(config, None, tmp_path / "state", tmp_path / "cache").test_client()
    cases = {item["key"][0]:item["id"] for item in client.get("/api/workspace").json["tasks"][0]["cases"]}
    conflicting = tmp_path / "sub-001/trace.csv"
    conflicting.write_text("metric\n10\n20\n30\n")
    for subject, role in (("001", "proc"), ("sub-001", "raw")):
        response = client.get(f"/api/timeline/{cases[subject]}/{role}")
        assert response.status_code == 422 and "ambiguous timeline case identifiers" in response.json["error"]
    (tmp_path / "001/trace.csv").write_text("metric\n1\n2\n3\n")
    assert client.get(f"/api/timeline/{cases['001']}/raw").json["traces"][0]["values"] == [1, 2, 3]


def timeline_client(root, pattern, inventory=None):
    document = {"tasks": {"Review": {
        "images": {"raw": {"name": "Raw", "path": "{subject}.nii.gz"}},
        "timeline": {"raw": {"file": pattern, "traces": [{"column": "fd"}]}}}}}
    if inventory is not None:
        (root / "inventory.txt").write_text("\n".join(inventory))
        document["dataset"] = {"inventory": "inventory.txt"}
    config = root / "workspace.yaml"
    config.write_text(yaml.safe_dump(document))
    return create_app(config, root, root / "state", root / "cache").test_client()


@pytest.mark.parametrize("subject,pattern,stored", [
    ("AB1", "{subject}.tsv", "ab1.tsv"),
    ("AB1", "reports/{subject}/motion.tsv", "reports/ab1/motion.tsv"),
    ("AB1", "reports/{subject}/motion.tsv", "Reports/AB1/motion.tsv"),
    ("AB1", "reports/{subject}/motion.tsv", "reports/AB1/MOTION.tsv"),
    ("naïve", "{subject}.tsv", "nai\u0308ve.tsv"),
    (".", "{subject}/motion.tsv", "motion.tsv"),
    ("..", "{subject}/motion.tsv", "../motion.tsv"),
])
def test_unmatched_timeline_cannot_be_read_through_a_path_alias(tmp_path, subject, pattern, stored):
    root = tmp_path / "data"
    root.mkdir()
    save_series(root / f"{subject}.nii.gz")
    trace = root / stored
    trace.parent.mkdir(parents=True, exist_ok=True)
    trace.write_text("fd\n1\n2\n3\n")
    client = timeline_client(root, pattern)
    result = client.get("/api/workspace").json
    case, = result["tasks"][0]["cases"]
    assert result["input_matches"]["Review"]["reports"][0]["matched"] == 0
    assert client.get(f"/api/timeline/{case['id']}/raw").status_code == 404
    assert client.get(f"/api/geometry/{case['id']}?timeline_revisions=1").json["timeline_revisions"] == {}


@pytest.mark.parametrize("inventory", [True, False])
def test_timeline_rechecks_spelling_after_a_rename_and_accepts_exact_late_files(tmp_path, inventory):
    save_series(tmp_path / "AB.1.nii.gz")
    folder = tmp_path / "actual"
    folder.mkdir()
    (tmp_path / "alias").symlink_to(folder, target_is_directory=True)
    source = folder / "AB.1.tsv"
    source.write_text("fd\n1\n2\n3\n")
    entries = ["AB.1.nii.gz", "alias/AB.1.tsv"] if inventory else None
    client = timeline_client(tmp_path, "./alias/{subject}.tsv", entries)
    case, = client.get("/api/workspace").json["tasks"][0]["cases"]
    url = f"/api/timeline/{case['id']}/raw"
    assert client.get(url).json["traces"][0]["values"] == [1, 2, 3]
    other = source.rename(folder / "ab.1.tsv")
    assert client.get(url).status_code == 404
    other.rename(source)
    assert client.get(url).json["traces"][0]["values"] == [1, 2, 3]


def test_timeline_requests_reuse_unchanged_directory_listings(tmp_path, monkeypatch):
    for subject in ("001", "002"):
        save_series(tmp_path / f"{subject}.nii.gz")
        (tmp_path / f"{subject}.tsv").write_text("fd\n1\n2\n3\n")
    client = timeline_client(tmp_path, "{subject}.tsv")
    cases = client.get("/api/workspace").json["tasks"][0]["cases"]
    original = os.scandir
    scans = []

    def count_scans(path):
        if not isinstance(path, int) and Path(path) == tmp_path:
            scans.append(path)
        return original(path)

    monkeypatch.setattr(os, "scandir", count_scans)
    for case in cases:
        assert client.get(f"/api/timeline/{case['id']}/raw").status_code == 200
    assert len(scans) <= 1
