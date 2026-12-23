import csv
import io
import os
import re
import shutil
import sqlite3
import time
from threading import Event

import numpy as np
import nibabel as nib
import pytest
import yaml
from PIL import Image
from werkzeug.test import Client
from werkzeug.wrappers import Response

from voxelqc.catalog import Catalog
from voxelqc.server import create_app
from voxelqc.workspace_builder import WorkspaceBuilder, preview_catalog, preview_scope_warnings, preview_signature, suggested_paths


RAW = "sub-{subject}/ses-{session}/anat/sub-{subject}_ses-{session}_T1w.nii.gz"
MASK = "sub-{subject}/ses-{session}/anat/sub-{subject}_ses-{session}_mask.nii.gz"
FIGURE = "sub-{subject}/ses-{session}/qc.png"


def test_preview_reports_skipped_scope_and_detects_same_path_replacements(tmp_path):
    root = tmp_path / "dataset"
    for name in ("001", ".hidden"):
        folder = root / name
        folder.mkdir(parents=True)
        Image.new("RGB", (3, 3), "red").save(folder / "scan.png")
    outside = tmp_path / "outside"
    outside.mkdir()
    Image.new("RGB", (3, 3), "blue").save(outside / "scan.png")
    (root / "linked").symlink_to(outside, target_is_directory=True)
    document = {"dataset":{"root":str(root)}, "tasks":{"Review":{
        "figures":[{"name":"Scan", "path":"{subject}/scan.png"}]}}}
    catalog = preview_catalog(document)
    warnings = preview_scope_warnings(catalog)
    assert any("1 hidden" in warning for warning in warnings)
    assert any("1 files in linked" in warning for warning in warnings)
    signature = preview_signature(catalog)
    Image.new("RGB", (3, 3), "green").save(root / "001/scan.png")
    assert preview_signature(preview_catalog(document)) != signature


def create_dataset(root):
    for subject, session in (("001", "A"), ("001", "B"), ("010", "A")):
        base = root / f"sub-{subject}/ses-{session}"
        anat = base / "anat"
        anat.mkdir(parents=True, exist_ok=True)
        for suffix, values in [("T1w", np.arange(64).reshape((4, 4, 4))), ("mask", np.ones((4, 4, 4)))]:
            if (subject, session, suffix) == ("010", "A", "mask"):
                continue
            image = nib.Nifti1Image(values.astype(np.float32), np.eye(4))
            image.header.set_xyzt_units("mm")
            image.set_sform(np.eye(4), 1)
            nib.save(image, anat / f"sub-{subject}_ses-{session}_{suffix}.nii.gz")
        if session == "A":
            Image.new("RGB", (16, 12), "blue").save(base / "qc.png")


def test_suggestions_preserve_bids_labels_and_use_only_supported_bare_patterns():
    files = [
        RAW.format(subject="001", session="A"), RAW.format(subject="001", session="B"),
        RAW.format(subject="010", session="A"),
        "raw/001/T1.nii.gz", "raw/002/T1.nii.gz", "001/visit-A/func/01/bold.nii",
        "002/visit-A/func/01/bold.nii", "001/visit-A/func/02/bold.nii", "002/visit-A/func/02/bold.nii",
        "sub-001/ses-A/func/sub-001_ses-A_task-rest_run-01_bold.nii.gz",
        "sub-001/ses-A/func/sub-001_ses-A_task-rest_run-02_bold.nii.gz",
        "sub-001/sub-002_T1w.nii", "single/scan.nii", "name[one].png", "ambiguous?.nii",
    ]
    suggestions, warnings = suggested_paths(files)
    by_path = {row["path"]:row for row in suggestions}
    assert by_path[RAW]["count"] == 3
    assert by_path["raw/{subject}/T1.nii.gz"]["count"] == 2
    assert by_path["{subject}/visit-{session}/func/{run}/bold.nii"]["count"] == 4
    assert by_path["sub-{subject}/ses-{session}/func/sub-{subject}_ses-{session}_task-rest_run-{run}_bold.nii.gz"]["count"] == 2
    assert "Conflicting subject" in by_path["sub-001/sub-002_T1w.nii"]["note"]
    assert by_path["single/scan.nii"]["count"] == 1
    assert "name[one].png" in by_path
    assert "reserved character" in warnings[0]


def test_sparse_assets_follow_subject_and_run_folders_already_established_by_other_images(tmp_path):
    files = [
        "001/t1.nii.gz", "002/t1.nii.gz", "001/mask.nii.gz", "001/report.png",
        "sub-003/ses-A/01/raw.nii.gz", "sub-003/ses-A/02/raw.nii.gz",
        "sub-003/ses-A/01/motion.png",
        "004/sub-004_T1w.nii.gz", "004/carpet.png", "templates/reference.nii.gz",
    ]
    for relative in files:
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.suffix == ".png":
            Image.new("RGB", (4, 4), "blue").save(path)
        else:
            nib.save(nib.Nifti1Image(np.ones((2, 2, 2)), np.eye(4)), path)
    suggestions, _ = suggested_paths(files)
    patterns = {entry["path"]:entry["count"] for entry in suggestions}
    assert patterns["{subject}/t1.nii.gz"] == 2
    assert patterns["{subject}/mask.nii.gz"] == 1
    assert patterns["{subject}/report.png"] == 1
    assert patterns["sub-{subject}/ses-{session}/{run}/raw.nii.gz"] == 2
    assert patterns["sub-{subject}/ses-{session}/{run}/motion.png"] == 1
    assert patterns["{subject}/sub-{subject}_T1w.nii.gz"] == 1
    assert patterns["{subject}/carpet.png"] == 1
    assert patterns["templates/reference.nii.gz"] == 1

    builder = WorkspaceBuilder(tmp_path, tmp_path / "state", tmp_path / "cache")
    client = Client(builder, Response)
    headers = {"X-VoxelQC-Builder":builder.token}
    doc = {"root":str(tmp_path), "tasks":[{"name":"Anatomy", "underlay":"t1", "overlays":["mask", "template"],
        "files":[
            {"key":"t1", "kind":"image", "name":"Raw T1", "path":"{subject}/t1.nii.gz"},
            {"key":"mask", "kind":"image", "name":"Mask", "path":"{subject}/mask.nii.gz"},
            {"key":"template", "kind":"image", "name":"Reference", "path":"templates/reference.nii.gz"},
            {"key":"report", "kind":"figure", "name":"Report", "path":"{subject}/report.png"},
        ]}]}
    preview = client.post("/api/builder/preview", headers=headers, json=doc).json
    roles = {role["id"]:role for role in preview["tasks"][0]["roles"]}
    assert roles["mask"]["matched"] == roles["figure_1"]["matched"] == 1
    assert roles["reference"]["matched"] == 2 and roles["reference"]["shared"] is True
    rows = client.get("/api/builder/preview", headers=headers,
                      query_string={"token":preview["token"], "task":"Anatomy"}).json["cases"]
    assert rows[1]["key"] == ["002", "", ""]
    assert rows[1]["files"] == {"raw_t1":"002/t1.nii.gz", "reference":"templates/reference.nii.gz"}


@pytest.mark.parametrize("files, raw, report, keys", [
    (["ALPHA/sub-ALPHA_T1w.nii.gz", "BETA/sub-BETA_T1w.nii.gz", "ALPHA/report.png"],
     "{subject}/sub-{subject}_T1w.nii.gz", "{subject}/report.png", [("ALPHA", "", ""), ("BETA", "", "")]),
    (["sub-001/Baseline/sub-001_ses-Baseline_T1w.nii.gz", "sub-001/FollowUp/sub-001_ses-FollowUp_T1w.nii.gz",
      "sub-001/Baseline/report.png"], "sub-{subject}/{session}/sub-{subject}_ses-{session}_T1w.nii.gz",
     "sub-{subject}/{session}/report.png", [("001", "Baseline", ""), ("001", "FollowUp", "")]),
    (["sub-001/01/sub-001_run-01_T1w.nii.gz", "sub-001/02/sub-001_run-02_T1w.nii.gz", "sub-001/01/report.png"],
     "sub-{subject}/{run}/sub-{subject}_run-{run}_T1w.nii.gz", "sub-{subject}/{run}/report.png",
     [("001", "", "01"), ("001", "", "02")]),
    (["ALPHA/Baseline/01/sub-ALPHA_ses-Baseline_run-01_T1w.nii.gz",
      "ALPHA/Baseline/02/sub-ALPHA_ses-Baseline_run-02_T1w.nii.gz", "ALPHA/Baseline/01/report.png"],
     "{subject}/{session}/{run}/sub-{subject}_ses-{session}_run-{run}_T1w.nii.gz",
     "{subject}/{session}/{run}/report.png", [("ALPHA", "Baseline", "01"), ("ALPHA", "Baseline", "02")]),
])
def test_sparse_assets_use_bare_directories_identified_by_filename_entities(tmp_path, files, raw, report, keys):
    for relative in files:
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    suggestions, warnings = suggested_paths(files)
    assert not warnings
    assert {entry["path"]:entry["count"] for entry in suggestions} == {raw:2, report:1}
    config = tmp_path / "workspace.yaml"
    config.write_text(yaml.safe_dump({"tasks":{"Anatomy":{"images":{"raw":{"name":"T1", "path":raw}},
                      "figures":[{"name":"QC report", "path":report}]}}}))
    cases = Catalog(config).tasks["Anatomy"]["cases"]
    assert [case["key"] for case in cases] == keys
    assert cases[0]["figures"] and not cases[1]["figures"]


def test_builder_marks_unresolved_folder_roles_instead_of_guessing():
    files = ["001/01/sub-001_ses-01_run-01_T1w.nii.gz", "001/02/sub-001_ses-02_run-02_T1w.nii.gz",
             "001/01/report.png"]
    suggestions, _ = suggested_paths(files)
    report = next(row for row in suggestions if row["kind"] == "figure")
    assert "multiple possible identifiers" in report["note"]


def test_builder_keeps_leading_spaces_in_selected_literal_paths(tmp_path):
    for filename in ("raw.nii.gz", " raw.nii.gz", "report.png", " report.png"):
        (tmp_path / filename).touch()
    client_builder = WorkspaceBuilder(tmp_path, tmp_path / "state", tmp_path / "cache")
    client = Client(client_builder, Response)
    headers = {"X-VoxelQC-Builder":client_builder.token}
    document = {"root":str(tmp_path), "tasks":[{"name":"Analysis", "underlay":"raw", "files":[
        {"key":"raw", "kind":"image", "name":"Scan", "path":" raw.nii.gz"},
        {"key":"report", "kind":"figure", "name":"Figure", "path":" report.png"},
    ]}]}
    preview = client.post("/api/builder/preview", headers=headers, json=document).json
    rows = client.get("/api/builder/preview", headers=headers,
                      query_string={"token":preview["token"], "task":"Analysis"}).json["cases"]
    assert rows[0]["files"] == {"scan":" raw.nii.gz", "figure_1":" report.png"}


def definitions(root):
    return {"root":str(root), "tasks":[{
        "name":"Anatomy", "mode":"interactive", "display":"grid", "underlay":"1", "overlays":["2"],
        "files":[{"key":"1", "kind":"image", "name":"Raw T1", "path":RAW},
                 {"key":"2", "kind":"image", "name":"Brain mask", "path":MASK},
                 {"key":"3", "kind":"figure", "name":"Motion", "path":FIGURE}]
    }]}


def test_builder_previews_exact_cases_without_overwriting_and_opens_saved_yaml(tmp_path):
    root = tmp_path / "data with spaces"
    create_dataset(root)
    builder = WorkspaceBuilder(tmp_path, tmp_path / "state", tmp_path / "cache")
    client = Client(builder, Response)
    assert client.get("/").status_code == 200
    assert client.get("/api/builder/folders").status_code == 403
    token = re.search(r'<meta name="voxelqc-builder" content="([^"]+)"', client.get("/").text)[1]
    headers = {"X-VoxelQC-Builder":token}
    assert root.name in client.get("/api/builder/folders", headers=headers).json["names"]
    assert client.post("/api/builder/discovery", headers=headers, json={"root":str(root)}).status_code == 200
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        discovery = client.get("/api/builder/discovery", headers=headers).json
        if discovery["state"] == "done":
            break
        time.sleep(.02)
    assert discovery["files"] == 7
    assert {row["path"] for row in discovery["suggestions"]} == {RAW, MASK, FIGURE}
    options = definitions(root)
    preview = client.post("/api/builder/preview", headers=headers, json=options).json
    assert preview["tasks"][0]["roles"] == [{"id":"raw_t1", "name":"Raw T1", "matched":3},
                                            {"id":"brain_mask", "name":"Brain mask", "matched":2},
                                            {"id":"figure_1", "name":"Motion", "matched":2}]
    cases = client.get("/api/builder/preview", headers=headers,
                       query_string={"token":preview["token"], "task":"Anatomy"}).json["cases"]
    assert [item["key"] for item in cases] == [["001","A",""], ["001","B",""], ["010","A",""]]
    assert "figure_1" not in cases[1]["files"]
    assert "brain_mask" not in cases[2]["files"]
    assert cases[2]["files"]["raw_t1"] == RAW.format(subject="010", session="A")

    destination = tmp_path / "workspace.yaml"
    destination.write_text("existing file")
    save = {"token":preview["token"], "path":str(destination)}
    assert client.post("/api/builder/save", headers=headers, json=save).status_code == 422
    assert destination.read_text() == "existing file"
    destination = tmp_path / "new.yaml"
    save["path"] = str(destination)
    # A file added after preview changes the case/layer match.
    new = root / MASK.format(subject="010", session="A")
    new.write_bytes((root / MASK.format(subject="001", session="A")).read_bytes())
    assert client.post("/api/builder/save", headers=headers, json=save).status_code == 409
    assert not destination.exists()
    preview = client.post("/api/builder/preview", headers=headers, json=options).json
    save["token"] = preview["token"]
    assert client.post("/api/builder/save", headers=headers, json=save).json["url"] == "/"
    assert "New workspace" not in client.get("/").text
    assert client.get("/api/workspace").json["tasks"][0]["cases"][2]["key"] == ["010","A",""]
    yaml_doc = yaml.safe_load(destination.read_text())
    assert yaml_doc["dataset"]["root"] == str(root)
    assert yaml_doc["tasks"]["Anatomy"]["default_underlay"] == "raw_t1"
    assert yaml_doc["tasks"]["Anatomy"]["default_overlays"] == ["brain_mask"]
    assert Catalog(destination).tasks["Anatomy"]["cases"][2]["figures"]
    assert client.get("/api/builder/folders", headers=headers).status_code == 409


def test_builder_reports_empty_or_ambiguous_matches_and_supports_fixed_tasks(tmp_path):
    root = tmp_path / "data"
    create_dataset(root)
    builder = WorkspaceBuilder(root, tmp_path / "state", tmp_path / "cache")
    client = Client(builder, Response)
    headers = {"X-VoxelQC-Builder":builder.token}
    doc = definitions(root)
    original = root / RAW.format(subject="001", session="A")
    extra = original.with_name("sub-001_ses-A_acq-high_T1w.nii.gz")
    extra.write_bytes(original.read_bytes())
    doc["tasks"][0]["files"][0]["path"] = "sub-{subject}/ses-A/anat/sub-{subject}_ses-{session}_T1w.nii.gz"
    ambiguous = client.post("/api/builder/preview", headers=headers, json=doc)
    assert ambiguous.status_code == 422
    assert "would include BIDS entity 'acq-high'" in ambiguous.json["error"]
    doc["tasks"][0]["files"][0]["path"] = "sub-{subject}/ses-A/anat/sub-{subject}_ses-{session}_acq-high_T1w.nii.gz"
    corrected = client.post("/api/builder/preview", headers=headers, json=doc).json
    assert corrected["tasks"][0]["roles"][0]["matched"] == 1
    doc["tasks"] = [{"name":"Missing", "files":[{"key":"1", "name":"Missing", "path":"missing.nii.gz", "kind":"image"}],
                     "underlay":"1", "overlays":[]}]
    preview = client.post("/api/builder/preview", headers=headers, json=doc).json
    assert preview["tasks"][0]["cases"] == 0
    assert client.post("/api/builder/save", headers=headers,
                       json={"token":preview["token"], "path":str(tmp_path / "missing.yaml")}).status_code == 422
    doc["tasks"][0]["files"][0]["path"] = RAW.format(subject="001", session="A")
    fixed = client.post("/api/builder/preview", headers=headers, json=doc).json
    assert fixed["tasks"][0]["scope"] == "direct"
    assert fixed["tasks"][0]["cases"] == 1


def test_new_builder_does_not_open_a_concurrently_edited_saved_yaml(tmp_path, monkeypatch):
    from voxelqc import workspace_builder

    root = tmp_path / "data"
    create_dataset(root)
    builder = WorkspaceBuilder(root, tmp_path / "state", tmp_path / "cache")
    client = Client(builder, Response)
    headers = {"X-VoxelQC-Builder":builder.token}
    preview = preview_edit(client, headers, definitions(root))
    destination = tmp_path / "created.yaml"
    publish = workspace_builder.save_yaml
    changed = {}

    def external_edit(path, contents):
        stamp = publish(path, contents)
        changed.update(yaml.safe_load(contents))
        changed["tasks"]["Anatomy"]["default_mode"] = "mosaic"
        path.write_text(yaml.safe_dump(changed))
        return stamp

    monkeypatch.setattr(workspace_builder, "save_yaml", external_edit)
    response = client.post("/api/builder/save", headers=headers, json={"token":preview["token"], "path":str(destination)})
    assert response.status_code == 409
    assert builder.active is None
    assert yaml.safe_load(destination.read_text()) == changed


def test_discovery_cancel_and_retry(tmp_path, monkeypatch):
    from voxelqc import workspace_builder
    started = Event()
    original = workspace_builder.discover_files

    def block(root, stop, progress):
        started.set()
        assert stop.wait(5)
        raise InterruptedError

    monkeypatch.setattr(workspace_builder, "discover_files", block)
    builder = WorkspaceBuilder(tmp_path, tmp_path / "state", tmp_path / "cache")
    client = Client(builder, Response)
    headers = {"X-VoxelQC-Builder":builder.token}
    assert client.post("/api/builder/discovery", json={"root":str(tmp_path)}, headers=headers).status_code == 200
    assert started.wait(5)
    assert client.post("/api/builder/discovery/cancel", json={}, headers=headers).json["state"] == "cancelling"
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if client.get("/api/builder/discovery", headers=headers).json["state"] == "cancelled":
            break
        time.sleep(.02)
    assert client.get("/api/builder/discovery", headers=headers).json["state"] == "cancelled"
    monkeypatch.setattr(workspace_builder, "discover_files", original)
    assert client.post("/api/builder/discovery", json={"root":str(tmp_path)}, headers=headers).status_code == 200


@pytest.fixture
def editable_workspace(tmp_path):
    root = tmp_path / "data"
    create_dataset(root)
    (root / "quality.csv").write_text("subject,session,score,site\n001,A,9,A\n001,B,5,A\n010,A,7,B\n")
    (root / "flags.csv").write_text("subject,session,reason\n001,A,Motion\n")
    metadata = {"file":"quality.csv", "subject_column":"subject", "session_column":"session"}
    quality = {"case_task":"Anatomy", "plots":[{"column":"score", "unit":"a.u."}], "group_by":"site"}
    document = {
        "dataset":{"root":"data"},
        "metadata":metadata,
        "tasks":{
            "Legacy cohort":{"scope":"cohort", "case_task":"Anatomy", "metadata":metadata, "plots":[{"column":"score"}]},
            "Anatomy":{
                "images":{
                    "figure_1":{"name":"Raw T1", "path":[RAW, "alternate/{subject}/{session}/scan.nii.gz"]},
                    "mask":{"name":"Brain mask", "path":MASK},
                    "reference":{"name":"MNI", "reference":"mni152-2009c-asym-2mm"},
                },
                "default_overlays":["mask"],
                "default_display":"side_by_side",
                "overlay_cmap":"gray",
                "figures":[{"path":FIGURE}],
                "flag_list":"flags.csv",
                "flag_reasons":["Motion"],
                "ratings":{"quality":{"choices":["Good", "Poor"]}},
                "metrics":{"Volume":{"type":"mask", "image":"mask"}},
                "timeline":{"figure_1":{"file":"sub-{subject}/ses-{session}/motion.csv",
                                        "traces":[{"column":"motion"}]}},
            },
            "Fixed":{"images":{"scan":{"name":"Fixed scan", "path":RAW.format(subject="001", session="A")}}},
            "Reports":{"scope":"cohort", "figures":[{"path":FIGURE.format(subject="001", session="A")}]},
        },
        "group_qc":{"Quality":quality, "Other quality":quality}
    }
    config = tmp_path / "workspace.yaml"
    config.write_text("# Keep this comment on a no-op save.\n" + yaml.safe_dump(document, sort_keys=False))
    builder = WorkspaceBuilder(root, tmp_path / "state", tmp_path / "cache",
                               active=create_app(config, None, tmp_path / "state", tmp_path / "cache"))
    return root, config, document, builder, Client(builder, Response)


def open_editor(client, case=None):
    response = client.get("/workspace/edit", query_string={"case":case} if case else {})
    assert response.status_code == 200, response.text
    token = re.search(r'<meta name="voxelqc-builder" content="([^"]+)"', response.text)[1]
    headers = {"X-VoxelQC-Builder":token}
    return headers, client.get("/api/builder/draft", headers=headers).json


def preview_edit(client, headers, draft):
    response = client.post("/api/builder/preview", headers=headers, json=draft)
    assert response.status_code == 200, response.text
    assert response.json["can_save"]
    return response.json


def test_edit_round_trip_preserves_advanced_yaml_reviews_and_group_links(editable_workspace):
    root, config, document, builder, client = editable_workspace
    before = config.read_bytes()
    model = client.get("/api/workspace").json
    case = next(task for task in model["tasks"] if task["name"] == "Anatomy")["cases"][0]["id"]
    scope = model["workspace_key"]
    old_instance = model["workspace_instance"]
    context = client.get(f"/api/review/{case}/context").json
    record = {"status":"Flagged", "reason":"Motion", "notes":"original review",
              "ratings":{"quality":{"label":"Good"}}, "review_revision":context["revision"]}
    assert client.put(f"/api/review/{case}", json=record).status_code == 200
    headers, draft = open_editor(client, case)
    assert draft["selected_task"] == "Anatomy"
    assert [task["name"] for task in draft["tasks"]] == ["Anatomy", "Fixed", "Reports"]
    assert draft["tasks"][0]["display"] == "side_by_side"
    assert draft["tasks"][0]["files"][0]["path"] == RAW + "\nalternate/{subject}/{session}/scan.nii.gz"
    assert draft["tasks"][0]["files"][2]["reference"] is True
    preview = preview_edit(client, headers, draft)
    assert yaml.safe_load(preview["yaml"]) == document
    cases = client.get("/api/builder/preview", headers=headers,
                       query_string={"token":preview["token"], "task":"Anatomy"}).json["cases"]
    assert cases[0]["files"]["figure_1"].endswith("T1w.nii.gz")
    assert cases[0]["files"]["figure:figure_1"].endswith("qc.png")
    assert "reference" in cases[0]["files"]
    assert client.post("/api/builder/save", headers=headers, json={"token":preview["token"]}).status_code == 200
    assert config.read_bytes() == before
    model = client.get("/api/workspace").json
    assert model["workspace_key"] == scope
    assert model["reviews"][case]["notes"] == "original review"
    assert model["workspace_instance"] != old_instance
    stale_headers = {"X-VoxelQC-Workspace":scope, "X-VoxelQC-Workspace-Instance":old_instance}
    assert client.put(f"/api/review/{case}", headers=stale_headers, json={"status":"Unreviewed"}).status_code == 409
    assert client.get("/api/workspace", query_string={"workspace_instance":old_instance},
                      headers={"X-VoxelQC-Bootstrap":"1"}).status_code == 409

    headers, draft = open_editor(client, case)
    draft["tasks"][0]["files"][0]["name"] = "Renamed T1"
    preview = preview_edit(client, headers, draft)
    assert client.post("/api/builder/save", headers=headers, json={"token":preview["token"]}).status_code == 200
    updated = yaml.safe_load(config.read_text())
    document["tasks"]["Anatomy"]["images"]["figure_1"]["name"] = "Renamed T1"
    assert updated == document
    assert client.get(f"/api/review/{case}/context").json["record"]["ratings"]["quality"] == {"label":"Good"}
    assert client.get("/api/group/table", query_string={"task":"Quality"}).json["rows"][0]["case_id"] == case

    headers, draft = open_editor(client, case)
    old_path = draft["tasks"][0]["files"][0]["path"]
    draft["tasks"][0]["files"][0]["path"] = "changed/{subject}/{session}/scan.nii.gz"
    for subject, session in (("001","A"), ("001","B"), ("010","A")):
        changed = root / f"changed/{subject}/{session}/scan.nii.gz"
        changed.parent.mkdir(parents=True)
        shutil.copyfile(root / RAW.format(subject=subject, session=session), changed)
    preview = preview_edit(client, headers, draft)
    assert client.post("/api/builder/save", headers=headers, json={"token":preview["token"]}).status_code == 200
    changed = client.get(f"/api/review/{case}/context").json
    assert changed["record"] is None and changed["previous"]
    headers, draft = open_editor(client, case)
    draft["tasks"][0]["files"][0]["path"] = old_path
    preview = preview_edit(client, headers, draft)
    assert client.post("/api/builder/save", headers=headers, json={"token":preview["token"]}).status_code == 200
    assert client.get(f"/api/review/{case}/context").json["record"]["notes"] == "original review"

    headers, draft = open_editor(client, case)
    draft["tasks"][0]["name"] = "Anatomy renamed"
    preview = preview_edit(client, headers, draft)
    saved = client.post("/api/builder/save", headers=headers, json={"token":preview["token"]})
    assert saved.status_code == 200
    assert saved.json["url"] == "/"
    updated = yaml.safe_load(config.read_text())
    assert updated["group_qc"]["Quality"]["case_task"] == "Anatomy renamed"
    assert updated["group_qc"]["Other quality"]["case_task"] == "Anatomy renamed"
    assert updated["tasks"]["Legacy cohort"]["case_task"] == "Anatomy renamed"
    current = client.get("/api/workspace").json
    assert case not in current["reviews"] and current["review_history_available"]
    previous = next(csv.DictReader(io.StringIO(client.get("/api/review-history.csv").text)))
    assert (previous["case_id"], previous["task"], previous["subject"], previous["session"]) == (case, "Anatomy", "001", "A")
    assert previous["notes"] == "original review"

    headers, draft = open_editor(client)
    draft["tasks"][0]["name"] = "Anatomy"
    preview = preview_edit(client, headers, draft)
    assert client.post("/api/builder/save", headers=headers, json={"token":preview["token"]}).status_code == 200
    assert client.get("/api/workspace").json["reviews"][case]["notes"] == "original review"


def test_edit_cancel_and_conflicts_do_not_overwrite_workspace(editable_workspace):
    root, config, document, builder, client = editable_workspace
    before = config.read_bytes()
    model = client.get("/api/workspace").json
    case = next(task for task in model["tasks"] if task["name"] == "Anatomy")["cases"][1]["id"]
    headers, draft = open_editor(client, case)
    draft["tasks"][0]["files"][1]["name"] = "Edited mask"
    preview = preview_edit(client, headers, draft)
    cancelled = client.post("/api/builder/cancel", headers=headers, json={})
    assert cancelled.status_code == 200
    assert f"case={case}" in cancelled.json["url"]
    assert client.get(cancelled.json["url"]).status_code == 200
    assert config.read_bytes() == before
    assert client.get("/api/workspace").json["workspace_instance"] == model["workspace_instance"]
    assert client.post("/api/builder/save", headers=headers, json={"token":preview["token"]}).status_code == 409

    first, draft = open_editor(client, case)
    preview = preview_edit(client, first, draft)
    second, draft = open_editor(client, case)
    assert client.post("/api/builder/save", headers=first, json={"token":preview["token"]}).status_code == 403
    assert client.post("/api/builder/cancel", headers=first, json={}).status_code == 403
    draft["tasks"][0]["files"][1]["name"] = "Updated mask"
    preview = preview_edit(client, second, draft)
    flags = root / "flags.csv"
    flags.write_text("subject,session,reason\n001,A,Coverage\n")
    assert client.post("/api/builder/save", headers=second, json={"token":preview["token"]}).status_code == 409
    assert config.read_bytes() == before
    preview = preview_edit(client, second, draft)
    times = config.stat()
    config.write_bytes(before.replace(b"comment", b"COMMENT", 1))
    os.utime(config, ns=(times.st_atime_ns, times.st_mtime_ns))
    changed = config.read_bytes()
    assert client.post("/api/builder/save", headers=second, json={"token":preview["token"]}).status_code == 409
    assert config.read_bytes() == changed


def test_edit_preserves_existing_config_on_failed_activation(editable_workspace, monkeypatch):
    from voxelqc import workspace_builder

    root, config, document, builder, client = editable_workspace
    before = config.read_bytes()
    original_app = builder.active
    headers, draft = open_editor(client)
    draft["tasks"][0]["files"][0]["name"] = "Changed label"
    preview = preview_edit(client, headers, draft)
    real_create = workspace_builder.create_catalog_app

    def fail(*args, **kwargs):
        raise OSError("Injected viewer startup error")

    monkeypatch.setattr(workspace_builder, "create_catalog_app", fail)
    assert client.post("/api/builder/save", headers=headers, json={"token":preview["token"]}).status_code == 422
    assert config.read_bytes() == before
    assert builder.active is original_app
    assert client.get("/api/workspace").status_code == 200
    monkeypatch.setattr(workspace_builder, "create_catalog_app", real_create)
    assert client.post("/api/builder/save", headers=headers, json={"token":preview["token"]}).status_code == 200
    assert yaml.safe_load(config.read_text())["tasks"]["Anatomy"]["images"]["figure_1"]["name"] == "Changed label"


def test_edit_checks_dependencies_and_does_not_reassign_removed_image_ids(editable_workspace):
    root, config, document, builder, client = editable_workspace
    headers, draft = open_editor(client)
    task = draft["tasks"][0]
    removed = task["files"].pop(1)
    task["overlays"] = []
    task["files"].append({"key":"new-mask", "kind":"image", "name":"mask", "path":removed["path"]})
    reply = client.post("/api/builder/preview", headers=headers, json=draft)
    assert reply.status_code == 422
    assert "unknown images" in reply.json["error"]
    headers, draft = open_editor(client)
    draft["tasks"].pop(0)
    reply = client.post("/api/builder/preview", headers=headers, json=draft)
    assert reply.status_code == 422
    assert "Group QC uses task" in reply.json["error"]
    assert yaml.safe_load(config.read_text()) == document


def test_edit_refuses_invalid_group_schema_in_new_root(editable_workspace, tmp_path):
    root, config, document, builder, client = editable_workspace
    alternative = tmp_path / "alternative"
    shutil.copytree(root, alternative)
    (alternative / "quality.csv").write_text("subject,session,score\n001,A,9\n")
    headers, draft = open_editor(client)
    draft["root"] = str(alternative)
    result = client.post("/api/builder/preview", headers=headers, json=draft)
    assert result.status_code == 422
    assert "Grouping column missing" in result.json["error"]
    assert yaml.safe_load(config.read_text()) == document
    (alternative / "quality.csv").write_text("subject,session,new_metric,site\n001,A,3,A\n")
    preview = preview_edit(client, headers, draft)
    assert any("configured Group QC plot columns missing: score" in warning for warning in preview["warnings"])
    assert yaml.safe_load(config.read_text()) == document


def test_edit_no_op_preserves_cli_root_override_and_original_yaml(editable_workspace, tmp_path):
    root, config, document, builder, client = editable_workspace
    original = config.read_bytes()
    override = tmp_path / "override"
    shutil.copytree(root, override)
    state, cache = tmp_path / "override-state", tmp_path / "override-cache"
    client = Client(WorkspaceBuilder(override, state, cache, active=create_app(config, override, state, cache)), Response)
    headers, draft = open_editor(client)
    assert draft["root"] == str(override)
    preview = preview_edit(client, headers, draft)
    assert yaml.safe_load(preview["yaml"]) == document
    assert client.post("/api/builder/save", headers=headers, json={"token":preview["token"]}).status_code == 200
    assert client.get("/api/workspace").json["dataset_root"] == str(override)
    assert config.read_bytes() == original
    headers, draft = open_editor(client)
    draft["root"] = str(root)
    preview = preview_edit(client, headers, draft)
    assert client.post("/api/builder/save", headers=headers, json={"token":preview["token"]}).status_code == 200
    assert client.get("/api/workspace").json["dataset_root"] == str(root)
    assert config.read_bytes() == original


def test_edit_reserves_reviewed_task_names_and_reuses_unreviewed_names(tmp_path):
    root = tmp_path / "data"
    create_dataset(root)
    config = tmp_path / "workspace.yaml"
    config.write_text(yaml.safe_dump({
        "dataset":{"root":"data"}, "tasks":{
            "Skull":{"images":{"raw":{"name":"Raw", "path":RAW}},
                     "ratings":{"quality":{"choices":["Partial", "Complete"]}}},
            "Motion":{"images":{"raw":{"name":"Raw", "path":RAW}},
                      "ratings":{"quality":{"choices":["No motion", "Motion"]}}},
            "Unused":{"images":{"raw":{"name":"Raw", "path":RAW}}},
        }}, sort_keys=False))
    state, cache = tmp_path / "state", tmp_path / "cache"
    builder = WorkspaceBuilder(root, state, cache, active=create_app(config, None, state, cache))
    client = Client(builder, Response)
    model = client.get("/api/workspace").json
    motion = next(task for task in model["tasks"] if task["name"] == "Motion")["cases"][0]["id"]
    revision = client.get(f"/api/review/{motion}/context").json["revision"]
    result = client.put(f"/api/review/{motion}", json={"status":"Passed", "notes":"motion review",
                        "ratings":{"quality":{"label":"No motion"}}, "review_revision":revision})
    assert result.status_code == 200
    # The published database format stored decisions without a separate identity table.
    with sqlite3.connect(state / "reviews.sqlite") as con:
        con.execute("DELETE FROM review_case_identities")
    client = Client(WorkspaceBuilder(root, state, cache, active=create_app(config, None, state, cache)), Response)
    headers, draft = open_editor(client)
    draft["tasks"] = [task for task in draft["tasks"] if task["name"] != "Motion"]
    draft["tasks"][0]["name"] = "Motion"
    response = client.post("/api/builder/preview", headers=headers, json=draft)
    assert response.status_code == 422
    assert "belongs to another task" in response.json["error"]
    draft["tasks"][0]["name"] = "Skull"
    draft["tasks"] = [draft["tasks"][0]]
    preview = preview_edit(client, headers, draft)
    assert client.post("/api/builder/save", headers=headers, json={"token":preview["token"]}).status_code == 200
    previous = next(csv.DictReader(io.StringIO(client.get("/api/review-history.csv").text)))
    assert (previous["task"], previous["subject"], previous["session"], previous["notes"]) == ("Motion", "001", "A", "motion review")

    client = Client(WorkspaceBuilder(root, state, cache, active=create_app(config, None, state, cache)), Response)
    headers, draft = open_editor(client)
    assert "Motion" in draft["reserved_names"] and "Unused" not in draft["reserved_names"]
    new_task = {"key":"new", "name":"Motion", "files":[{"key":"new-image", "name":"Raw", "path":RAW, "kind":"image"}],
                "underlay":"new-image", "overlays":[]}
    draft["tasks"].append(new_task)
    assert client.post("/api/builder/preview", headers=headers, json=draft).status_code == 422
    new_task["name"] = "Unused"
    preview = preview_edit(client, headers, draft)
    assert client.post("/api/builder/save", headers=headers, json={"token":preview["token"]}).status_code == 200
    assert "Unused" in yaml.safe_load(config.read_text())["tasks"]
