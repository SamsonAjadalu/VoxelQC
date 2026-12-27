"""Discovery must distinguish workspace aliases from distinct case identifiers."""
import os
import threading
import unicodedata
from concurrent.futures import ThreadPoolExecutor

import nibabel as nib
import numpy as np
import pytest
import yaml
from PIL import Image
from werkzeug.test import Client
from werkzeug.wrappers import Response

from review_client import put_current_review
from test_metrics import measure
from voxelqc.remote import RemoteLayout
from voxelqc.server import create_app
from voxelqc.workspace_builder import WorkspaceBuilder


def launch(source):
    folder = source.parent
    return create_app(source, None, folder / "state", folder / "cache").test_client()


def test_unreadable_exact_does_not_restore_shared_review(tmp_path):
    paths = ["{subject}/{run}/mask.nii", "shared.nii"]
    config = tmp_path / "workspace.yaml"
    config.write_text(yaml.safe_dump({"tasks":{"Check":{"images":{
        "t1":{"path":"{subject}/{run}/scan.nii", "name":"T1"},
        "roi":{"path":paths, "name":"ROI"}}, "default_underlay":"t1"}}}))
    mask = np.indices((12, 12, 12))[0] < 6
    for run in ("01", "02"):
        sub = tmp_path / "P" / run
        sub.mkdir(parents=True)
        nib.save(nib.Nifti1Image(np.where(mask, 101, 191).astype("i2"), np.eye(4)), sub / "scan.nii")
    shared = tmp_path / "shared.nii"
    exact = tmp_path / "P/01/mask.nii"
    nib.save(nib.Nifti1Image(mask.astype("i2"), np.eye(4)), shared)
    client = launch(config)
    first, other = client.get("/api/workspace").json["tasks"][0]["cases"]
    route = "/api/review/" + first["id"]
    assert put_current_review(client, route, json={"status":"Passed"}).status_code == 200
    nib.save(nib.Nifti1Image((~mask).astype("i2"), np.eye(4)), exact)
    assert put_current_review(launch(config), route, json={"status":"Flagged"}).status_code == 200
    exact.chmod(0)
    try:
        if os.access(exact, os.R_OK):
            pytest.skip("Read access bypasses permissions")
        client = launch(config)
        assert "Passed" not in client.get("/api/export.csv").text
        assert "roi" in client.get("/api/geometry/" + first["id"]).json["errors"]
        assert "roi" in client.get("/api/geometry/" + other["id"]).json["headers"]
    finally:
        exact.chmod(0o600)
    assert "roi" in launch(config).get("/api/geometry/" + first["id"]).json["headers"]


@pytest.mark.parametrize("standalone", [True, False])
def test_id_alias_never_displays_another_case(tmp_path, standalone):
    folder = tmp_path / "AA05"
    folder.mkdir()
    Image.new("RGB", (16, 16), "red").save(folder / "report.png")
    nib.save(nib.Nifti1Image(np.ones((5, 5, 5)), np.eye(4)), folder / "raw.nii")
    if standalone:
        config = tmp_path / "cases.csv"
        config.write_text("subject,path,report\nAA05,AA05/raw.nii,AA05/report.png\naa05,aa05/raw.nii,aa05/report.png\n")
    else:
        config = tmp_path / "cases.yaml"
        config.write_text('''dataset: {inventory: files.txt}
tasks:
  Anatomy:
    images:
      raw: {name: T1, path: "{subject}/raw.nii"}
  Reports:
    figures: [{name: Figure, path: "{subject}/report.png"}]
''')
        (tmp_path / "files.txt").write_text("AA05/raw.nii\naa05/raw.nii\nAA05/report.png\naa05/report.png\n")
    client = launch(config)
    catalog = client.application.extensions["catalog"]
    assert len(catalog.cases) == (2 if standalone else 4)
    for task, case in catalog.cases.values():
        present = case["key"][0] == "AA05"
        response = put_current_review(client, "/api/review/" + case["id"], json={"status":"Passed"})
        assert response.status_code == (200 if present else 422)
        for asset in case["assets"].values():
            path = catalog.assets[asset]
            assert client.get(f"/api/assets/{asset}/{path.name}").status_code == (200 if present else 422)
            if not present and path.suffix == ".nii":
                with pytest.raises(OSError):
                    measure("image", {"raw":path}, ["raw"])


@pytest.mark.parametrize("alternate", ["review.csv", unicodedata.normalize("NFD", "Réview.csv")])
def test_same_file_one_history_distinct_paths_remain_independent(tmp_path, alternate):
    path = tmp_path / ("Review.csv" if alternate.isascii() else "Réview.csv")
    alias = tmp_path / alternate
    Image.new("RGB", (10, 8), "green").save(tmp_path / "ok.png")
    path.write_text("subject,path\n01,ok.png\n")
    identical = alias.exists()
    if not identical:
        alias.write_bytes(path.read_bytes())
    client = launch(path)
    item = next(iter(client.application.extensions["catalog"].cases))
    assert put_current_review(client, "/api/review/" + item, json={"status":"Flagged"}).status_code == 200
    assert ("Flagged" in launch(alias).get("/api/export.csv").text) == identical
    def remote_state(source):
        return RemoteLayout(tmp_path, "0.2.0", source, "/data", "yaml", work_dir=tmp_path).state
    assert (remote_state(path) == remote_state(alias)) == identical


def test_competing_editors_cannot_both_replace_yaml(tmp_path, monkeypatch):
    config = tmp_path / "study.yaml"
    config.write_text('tasks:\n  QC:\n    figures: [{name: Original, path: "{subject}.png"}]\n')
    Image.new("RGB", (10, 8), "green").save(tmp_path / "01.png")

    def editor(label):
        app = launch(config).application
        builder = WorkspaceBuilder(tmp_path, tmp_path/"state", tmp_path/"cache", active=app)
        client = Client(builder, Response)
        assert client.get("/workspace/edit").status_code == 200
        headers = {"X-VoxelQC-Builder":builder.token}
        draft = client.get("/api/builder/draft", headers=headers).json
        draft["tasks"][0]["files"][0]["name"] = label
        preview = client.post("/api/builder/preview", headers=headers, json=draft)
        assert preview.status_code == 200, preview.json
        return lambda: client.post("/api/builder/save", headers=headers, json={"token":preview.json["token"]})

    first, second = editor("First"), editor("Second")
    entered, release = threading.Event(), threading.Event()
    replace = os.replace

    def delayed(source, target):
        if target == config and not entered.is_set():
            entered.set()
            assert release.wait(10)
        return replace(source, target)

    monkeypatch.setattr(os, "replace", delayed)
    with ThreadPoolExecutor(max_workers=2) as executor:
        a = executor.submit(first)
        assert entered.wait(5)
        b = executor.submit(second)
        try:
            b.result(timeout=1)
        except TimeoutError:
            pass
        finally:
            release.set()
        assert sorted([a.result().status_code, b.result().status_code]) == [200, 409]
    assert ("First" in config.read_text()) == (a.result().status_code == 200)
