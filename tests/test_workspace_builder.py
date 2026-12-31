import csv
import io
import os
import re
import shutil
import sqlite3
import time
from contextlib import closing
from threading import Event

import numpy as np
import nibabel as nib
import pytest
import yaml
from PIL import Image
from werkzeug.test import Client
from werkzeug.wrappers import Response

from voxelqc.catalog import Catalog
from voxelqc.file_locks import try_workspace_lock
from voxelqc.server import create_app
from voxelqc.workspace_builder import WorkspaceBuilder, preview_catalog, preview_scope_warnings, preview_signature, suggested_paths


RAW = "sub-{subject}/ses-{session}/anat/sub-{subject}_ses-{session}_T1w.nii.gz"
MASK = "sub-{subject}/ses-{session}/anat/sub-{subject}_ses-{session}_mask.nii.gz"
FIGURE = "sub-{subject}/ses-{session}/qc.png"


def test_browse_skips_a_symlink_loop_and_rejects_it_as_the_scan_root(tmp_path):
    (tmp_path / "valid").mkdir()
    (tmp_path / "alias").symlink_to("valid", target_is_directory=True)
    loop = tmp_path / "circular"
    loop.symlink_to(loop.name, target_is_directory=True)
    builder = WorkspaceBuilder(tmp_path, tmp_path / "state", tmp_path / "cache")
    client = builder.builder.test_client()
    headers = {"X-VoxelQC-Builder":builder.token}
    folders = client.get("/api/builder/folders", headers=headers)
    assert folders.status_code == 200
    assert folders.json["names"] == ["alias", "valid"]
    response = client.post("/api/builder/discovery", headers=headers, json={"root":str(loop)})
    assert response.status_code == 422
    assert loop.name in response.json["error"]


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


@pytest.mark.parametrize("folder, entity, report", [
    ("01", "ses-01", "{session}"),
    ("01", "run-01", "{run}"),
    ("ses-A/01", "ses-A_run-01", "ses-{session}/{run}"),
    ("Baseline/01", "ses-Baseline_run-01", "{session}/{run}"),
])
def test_discovery_avoids_sharing_sparse_reports_across_visits_or_runs(tmp_path, folder, entity, report):
    # 003 has a report but no scan to identify the bare folder. A second,
    # coarser suggestion would also match 001's report and show it on 02.
    files = [f"sub-001/{folder}/sub-001_{entity}_T1w.nii.gz",
             f"sub-001/{folder[:-2]}02/sub-001_{entity[:-2]}02_T1w.nii.gz",
             f"sub-001/{folder}/report.png", f"sub-003/{folder}/report.png"]
    for relative in files:
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    suggestions, _ = suggested_paths(files)
    expected = f"sub-{{subject}}/{report}/report.png"
    for rows in (suggestions, suggested_paths(reversed(files))[0]):
        assert [(r["path"], r["count"]) for r in rows if r["kind"] == "figure"] == [(expected, 2)]
    scan = next(row["path"] for row in suggestions if row["kind"] == "image")
    builder = WorkspaceBuilder(tmp_path, tmp_path / "state", tmp_path / "cache")
    client = Client(builder, Response)
    headers = {"X-VoxelQC-Builder":builder.token}
    task = {"name":"Anatomy", "underlay":"i", "files":[
        {"key":"i", "kind":"image", "name":"MRI", "path":scan},
        {"key":"f", "kind":"figure", "name":"Report", "path":expected}]}
    preview = preview_edit(client, headers, {"root":str(tmp_path), "tasks":[task]})
    assert preview["tasks"][0]["roles"][1]["matched"] == 1
    config = tmp_path / "workspace.yaml"
    save = client.post("/api/builder/save", headers=headers, json={"token":preview["token"], "path":str(config)})
    assert save.status_code == 200
    first, second = Catalog(config).tasks["Anatomy"]["cases"]
    assert first["figures"] and not second["figures"]


@pytest.mark.parametrize("reference", ["templates", "study-reference"])
def test_fixed_reference_overlapping_subject_pattern_is_shown_and_excluded(tmp_path, reference):
    files = [f"{folder}/T1.nii.gz" for folder in ("001", "002", reference)]
    for file in files:
        path = tmp_path / file
        path.parent.mkdir()
        nib.save(nib.Nifti1Image(np.ones((3, 3, 3)), np.eye(4)), path)
    suggestions, _ = suggested_paths(files)
    pattern = "{subject}/T1.nii.gz"
    assert {s["path"]:s["count"] for s in suggestions} == {pattern:2, files[-1]:1}
    builder = WorkspaceBuilder(tmp_path, tmp_path / "state", tmp_path / "cache")
    client = Client(builder, Response)
    headers = {"X-VoxelQC-Builder":builder.token}
    task = {"name":"Anatomy", "underlay":"t1", "files":[
        {"key":"t1", "kind":"image", "name":"T1", "path":pattern},
        {"key":"ref", "kind":"image", "name":"Template", "path":files[-1]}]}
    draft = {"root":str(tmp_path), "tasks":[task]}
    preview = preview_edit(client, headers, draft)
    assert any("fixed reference" in warning and files[-1] in warning for warning in preview["warnings"])
    assert preview["tasks"][0]["cases"] == 2
    config = tmp_path / "saved.yaml"
    save = client.post("/api/builder/save", headers=headers, json={"token":preview["token"], "path":str(config)})
    assert save.status_code == 200
    cases = Catalog(config).tasks["Anatomy"]["cases"]
    assert [case["key"][0] for case in cases] == ["001", "002"]
    assert all(case["assets"]["t1"] != case["assets"]["template"] for case in cases)
    # A folder name alone never makes a file a reference.
    headers, draft = open_editor(client)
    draft["tasks"][0]["files"].pop()
    assert preview_edit(client, headers, draft)["tasks"][0]["cases"] == 3


@pytest.mark.parametrize("entity, field", [("ses", "session"), ("run", "run")])
@pytest.mark.parametrize("scan, folder", [
    ("02", "01"), ("02", "03"), ("02", "99"), ("01", "02"), ("V01", "V02"), ("M6", "M12"),
])
def test_orphan_report_does_not_attach_to_a_different_scan(tmp_path, entity, field, scan, folder):
    # The only report is for a missing scan. The other scans' filenames
    # identify the numbered folders even when this folder has no scan.
    files = [f"sub-001/01/sub-001_{entity}-01_T1w.nii.gz",
             f"sub-003/{scan}/sub-003_{entity}-{scan}_T1w.nii.gz", f"sub-003/{folder}/report.png"]
    for relative in files:
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    suggestions, _ = suggested_paths(files)
    paths = {row["kind"]:row["path"] for row in suggestions}
    config = tmp_path / "workspace.yaml"
    task = {"images":{"scan":{"name":"MRI", "path":paths["image"]}}, "figures":[{"path":paths["figure"]}]}
    config.write_text(yaml.safe_dump({"tasks":{"QC":task}}))
    cases = Catalog(config).tasks["QC"]["cases"]
    assert len(cases) == 2
    assert not any(case["figures"] for case in cases)
    assert paths["figure"] == "sub-{subject}/{" + field + "}/report.png"


def test_single_scan_can_identify_both_missing_numeric_folders_without_reclassifying_shared_reports():
    files = ["sub-001/01/func/11/sub-001_ses-01_run-11_bold.nii.gz",
             "sub-001/02/func/12/report.png", "sub-001/01/func/Reference/report.png",
             "sub-001/Other/func/12/report.png"]
    suggestions, _ = suggested_paths(files)
    assert {row["path"] for row in suggestions if row["kind"] == "figure"} == {
        "sub-{subject}/{session}/func/{run}/report.png",
        "sub-{subject}/{session}/func/Reference/report.png",
        "sub-{subject}/Other/func/12/report.png",
    }


def test_sparse_folder_inference_respects_shared_folders_and_conflicting_layouts():
    files = ["sub-001/01/sub-001_ses-01_T1w.nii.gz", "sub-002/02/sub-002_ses-02_T1w.nii.gz",
             "sub-003/Other/report.png", "sub-003/03/report.png", "sub-003/derivatives/03/report.png"]
    suggestions, _ = suggested_paths(files)
    paths = {row["path"] for row in suggestions if row["kind"] == "figure"}
    assert paths == {"sub-{subject}/Other/report.png", "sub-{subject}/{session}/report.png",
                     "sub-{subject}/derivatives/03/report.png"}
    files.append("sub-004/04/sub-004_run-04_T1w.nii.gz")
    suggestions, _ = suggested_paths(files)
    report = next(row for row in suggestions if row["example"] == "sub-003/03/report.png")
    assert report["path"] == "sub-{subject}/03/report.png"
    assert "multiple possible identifiers" in report["note"]


def test_numbered_folders_require_the_same_prefix_and_explicit_evidence():
    shared = ["Other", "reports", "3D", "T1", "M12", "02", "v02"]
    files = ["sub-001/V01/sub-001_ses-V01_T1w.nii.gz", "sub-001/V02/report.png",
             *(f"sub-001/{folder}/report.png" for folder in shared)]
    suggestions, _ = suggested_paths(files)
    assert {row["path"] for row in suggestions if row["kind"] == "figure"} == {
        "sub-{subject}/{session}/report.png", *("sub-{subject}/" + folder + "/report.png" for folder in shared)
    }


def test_sparse_folder_variants_keep_explicit_filename_ids_and_use_all_known_dimensions():
    files = ["sub-001/01/sub-001_ses-01_T1w.nii.gz", "sub-002/01/sub-002_ses-02_T1w.nii.gz",
             "sub-001/Baseline/01/sub-001_ses-Baseline_run-01_bold.nii.gz",
             "sub-002/Baseline/01/sub-002_ses-Baseline_bold.nii.gz",
             "sub-001/Baseline/01/report.png", "sub-002/Baseline/01/report.png", "sub-003/Baseline/01/report.png"]
    suggestions, _ = suggested_paths(files)
    paths = {row["path"]:row["count"] for row in suggestions}
    assert paths["sub-{subject}/{session}/sub-{subject}_ses-{session}_T1w.nii.gz"] == 1
    assert paths["sub-{subject}/01/sub-{subject}_ses-{session}_T1w.nii.gz"] == 1
    assert paths["sub-{subject}/{session}/{run}/report.png"] == 3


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
    loop = tmp_path / "circular"
    loop.symlink_to(loop.name, target_is_directory=True)
    for path in (str(loop / "out.yaml"), "~voxelqc-user-that-does-not-exist/out.yaml"):
        response = client.post("/api/builder/save", headers=headers, json={**save, "path":path})
        assert response.status_code == 422
        assert "error" in response.json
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
    stale = {**headers, "X-VoxelQC-Discovery":"earlier-scan"}
    assert client.post("/api/builder/discovery/cancel", json={}, headers=stale).status_code == 409
    assert client.get("/api/builder/discovery", headers=stale).status_code == 409
    assert client.get("/api/builder/discovery", headers=headers).json["state"] == "running"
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


@pytest.mark.parametrize("when", ["new", "before editor", "after preview"])
def test_builder_keeps_launched_review_and_cache_roots_when_shortcut_moves(tmp_path, when):
    root, config = tmp_path / "data", tmp_path / "workspace.yaml"
    create_dataset(root)
    first, second, link = tmp_path / "A", tmp_path / "B", tmp_path / "current"
    first.mkdir()
    second.mkdir()
    link.symlink_to(first, target_is_directory=True)

    def switch():
        link.unlink()
        link.symlink_to(second, target_is_directory=True)

    if when == "new":
        builder = WorkspaceBuilder(root, link / "state", link / "cache")
        client = Client(builder, Response)
        headers, draft = {"X-VoxelQC-Builder":builder.token}, definitions(root)
        switch()
    else:
        config.write_text(yaml.safe_dump({"dataset":{"root":str(root)}, "tasks":{
            "Anatomy":{"images":{"raw":{"name":"T1", "path":RAW}}}}}))
        active = create_app(config, None, link / "state", link / "cache")
        if when == "before editor":
            switch()
        builder = WorkspaceBuilder(root, link / "state", link / "cache", active=active)
        client = Client(builder, Response)
        headers, draft = open_editor(client)
        draft["tasks"][0]["files"][0]["name"] = "Raw T1"
    preview = preview_edit(client, headers, draft)
    if when == "after preview":
        switch()
    saved = client.post("/api/builder/save", headers=headers, json={"token":preview["token"], "path":str(config)})
    assert saved.status_code == 200, saved.text

    case = client.get("/api/workspace").json["tasks"][0]["cases"][0]["id"]
    revision = client.get(f"/api/review/{case}/context").json["revision"]
    response = client.put(f"/api/review/{case}", json={"status":"Passed", "review_revision":revision})
    assert response.status_code == 200, response.text
    assert not list(second.iterdir())
    assert builder.active.extensions["render_cache"].root == first.resolve() / "cache"
    reopened = create_app(config, None, first / "state", first / "cache").test_client()
    assert reopened.get(f"/api/review/{case}/context").json["record"]["status"] == "Passed"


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


def test_save_while_another_editor_holds_the_lock(editable_workspace):
    _, config, _, builder, client = editable_workspace
    original = config.read_bytes()
    headers, draft = open_editor(client)
    draft["tasks"][0]["files"][1]["name"] = "Updated mask"
    preview = preview_edit(client, headers, draft)
    with try_workspace_lock(config.parent) as acquired:
        assert acquired
        result = client.post("/api/builder/save", headers=headers, json={"token": preview["token"]})
        assert result.status_code == 409
        assert "Another editor" in result.text
        assert config.read_bytes() == original
    preview = preview_edit(client, headers, draft)
    assert client.post("/api/builder/save", headers=headers, json={"token": preview["token"]}).status_code == 200
    assert "Updated mask" in config.read_text()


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


@pytest.mark.parametrize("suffix,delimiter", [("csv", ","), ("tsv", "\t")])
def test_table_quoting_preserves_multiline_values_and_stops_broken_records(tmp_path, suffix, delimiter):
    create_dataset(tmp_path)
    path = tmp_path / f"visits.{suffix}"
    builder = WorkspaceBuilder(tmp_path, tmp_path / "state", tmp_path / "cache")
    client = Client(builder, Response)
    headers = {"X-VoxelQC-Builder":builder.token}
    draft = definitions(tmp_path)
    spec = {"file":path.name, "subject_column":"subject", "session_column":"session"}
    draft["metadata"] = [{"name":"Visits", **spec}]
    body = 'subject,session,site\n001,A,"North\n001,B,South\n010,A,West\n'
    path.write_text(body.replace(",", delimiter))
    invalid = client.post("/api/builder/preview", headers=headers, json=draft)
    assert invalid.status_code == 422 and f"{path.name}, line 2" in invalid.json["error"]
    assert builder.preview is None
    legacy = {"dataset":{"root":str(tmp_path)}, "metadata":spec,
              "tasks":{"Review":{"images":{"scan":{"name":"Scan", "path":RAW}}}}}
    with pytest.raises(ValueError, match=f"{path.name}, line 2"):
        preview_catalog(legacy)

    path.write_text(body.replace("North", 'North\n""A"" wing"').replace(",", delimiter), newline="")
    preview = preview_edit(client, headers, draft)
    assert preview["metadata"]["Visits"]["matched"] == 3
    config = tmp_path / "configured.yaml"
    saved = client.post("/api/builder/save", headers=headers, json={"token":preview["token"], "path":str(config)})
    assert saved.status_code == 200
    rows = client.get("/api/group/table", query_string={"task":"Visits"}).json["rows"]
    assert [r["values"]["site"] for r in rows] == ['North\n"A" wing', "South", "West"]


def test_builder_read_headers_requires_session_and_only_suggests_unambiguous_keys(tmp_path):
    builder = WorkspaceBuilder(tmp_path, tmp_path / "state", tmp_path / "cache")
    client = Client(builder, Response)
    route = "/api/builder/metadata"
    headers = {"X-VoxelQC-Builder":builder.token}
    (tmp_path / "qc.tsv").write_text("\ufeffParticipant ID\tVisit\tRun_ID\tMeasure\n")
    (tmp_path / "ambiguous.csv").write_text("subject,participant_id,Visit,session,stage,score\n")
    (tmp_path / "bad.csv").write_text("id,name,id\n")
    data = {"root":str(tmp_path), "file":"qc.tsv"}
    assert client.post(route, json=data).status_code == 403
    result = client.post(route, json=data, headers=headers).json
    assert result["headers"] == ["Participant ID", "Visit", "Run_ID", "Measure"]
    assert result["suggested"] == {"subject_column":"Participant ID", "session_column":"Visit", "run_column":"Run_ID"}
    data["file"] = "ambiguous.csv"
    assert client.post(route, json=data, headers=headers).json["suggested"] == {}
    for data["file"] in ("../qc.tsv", "other.ini", "bad.csv", "missing.csv", str(tmp_path / "qc.tsv")):
        assert client.post(route, json=data, headers=headers).status_code == 422


def test_builder_scoped_tables_visit_matches_and_round_trip(tmp_path):
    create_dataset(tmp_path)
    for run in ("01", "02"):
        path = tmp_path / "sub-001/ses-A" / f"run-{run}" / "bold.nii.gz"
        path.parent.mkdir()
        shutil.copyfile(tmp_path / RAW.format(subject="001", session="A"), path)
    (tmp_path / "participants.csv").write_text(
        "pid,site\n001,North\n1,South\n010,East\n010,West\n,Central\n")
    visits = tmp_path / "visits.tsv"
    visits.write_text("pid\tvisit\tmean_fd\n001\tA\t0.2\n")
    builder = WorkspaceBuilder(tmp_path, tmp_path / "state", tmp_path / "cache")
    client = Client(builder, Response)
    headers = {"X-VoxelQC-Builder":builder.token}
    data = definitions(tmp_path)
    data["tasks"][0]["key"] = "a"
    data["tasks"].append({"key":"f", "name":"Functional", "underlay":"bold", "files":[
        {"key":"bold", "kind":"image", "name":"BOLD", "path":"sub-{subject}/ses-{session}/run-{run}/bold.nii.gz"}]})
    data["metadata"] = [
        {"name":"Participants", "file":"participants.csv", "subject_column":"pid"},
        {"name":"Visits", "file":"visits.tsv", "subject_column":"pid", "session_column":"visit", "tasks":["f"],
         "details":[{"column":"mean_fd", "name":"Mean FD", "unit":"mm", "description":"Mean displacement"}]}]
    preview = preview_edit(client, headers, data)
    counts = preview["metadata"]["Participants"]
    assert (counts["total"], counts["matched"], counts["unused"], counts["duplicates"],
            counts["incomplete"], counts["missing"]) == (5, 1, 1, 2, 1, 1)
    assert preview["metadata"]["Visits"]["matched"] == 1 and preview["metadata"]["Visits"]["missing"] == 0
    assert "Duplicate key" in str(counts["examples"]) and "010" in str(counts["examples"])
    expected = yaml.safe_load(preview["yaml"])
    assert "tasks" not in expected["metadata"]["Participants"]
    assert expected["metadata"]["Visits"]["tasks"] == ["Functional"]
    assert expected["metadata"]["Visits"]["metric_details"]["mean_fd"]["unit"] == "mm"
    config = tmp_path / "workspace.yaml"
    visits.write_text("pid\tvisit\tmean_fd\n001\tA\t0.3\n")
    save = {"token":preview["token"], "path":str(config)}
    assert client.post("/api/builder/save", headers=headers, json=save).status_code == 409
    assert not config.exists()
    save["token"] = preview_edit(client, headers, data)["token"]
    assert client.post("/api/builder/save", headers=headers, json=save).status_code == 200
    tasks = builder.active.extensions["catalog"].tasks
    assert [case["meta"] for case in tasks["Functional"]["cases"]] == [{"site":"North", "mean_fd":"0.3"}] * 2
    assert [case["meta"] for case in tasks["Anatomy"]["cases"]] == [{"site":"North"}, {"site":"North"}, {}]
    before = config.read_bytes()
    headers, draft = open_editor(client)
    table = draft["metadata"][1]
    assert table["headers"] == ["pid", "visit", "mean_fd"]
    assert table["tasks"] == [draft["tasks"][1]["key"]]
    preview = preview_edit(client, headers, draft)
    assert yaml.safe_load(preview["yaml"]) == expected
    assert client.post("/api/builder/save", headers=headers, json={"token":preview["token"]}).status_code == 200
    assert config.read_bytes() == before
    headers, draft = open_editor(client)
    draft["tasks"][1]["name"] = "BOLD review"
    updated = yaml.safe_load(preview_edit(client, headers, draft)["yaml"])
    assert updated["metadata"]["Visits"]["tasks"] == ["BOLD review"]
    draft["tasks"].pop()
    assert client.post("/api/builder/preview", headers=headers, json=draft).status_code == 422
    assert config.read_bytes() == before


def test_builder_accepts_all_metric_inputs_and_rating_forms_and_preserves_historical_ids(tmp_path):
    create_dataset(tmp_path)
    builder = WorkspaceBuilder(tmp_path, tmp_path / "state", tmp_path / "cache")
    client = Client(builder, Response)
    headers = {"X-VoxelQC-Builder":builder.token}
    data = definitions(tmp_path)
    raw = np.arange(64).reshape((4, 4, 4))
    for key, name, values in (("4", "Second mask", raw < 32), ("5", "Repeat", raw + 1),
                              ("6", "BOLD", raw[..., None] + np.arange(3))):
        pattern = "sub-{subject}/ses-{session}/" + key + ".nii.gz"
        data["tasks"][0]["files"].append({"kind":"image", "key":key, "name":name, "path":pattern})
        image = nib.Nifti1Image(values.astype(np.float32), np.eye(4))
        image.header.set_xyzt_units("mm")
        image.set_sform(np.eye(4), 1)
        nib.save(image, tmp_path / pattern.format(subject="001", session="A"))
    data["tasks"][0].update(ratings=[
        {"name":"Coverage", "type":"text", "choices":[{"label":"Partial"}, {"label":"Complete"}]},
        {"name":"Confidence", "type":"score", "choices":[{"score":"-2"}, {"score":"0.5"}]},
        {"name":"Motion", "type":"pair", "choices":[{"score":"0", "label":"Still"}, {"score":"1", "label":"Moved"}]},
    ], metrics=[
        {"name":"Intensity", "type":"image", "image":"1", "mask":"2"},
        {"name":"Volume", "type":"mask", "image":"2"},
        {"name":"Compare masks", "type":"overlap", "image":"2", "second":"4"},
        {"name":"Correlation", "type":"correlation", "image":"1", "second":"5", "mask":"2"},
        {"name":"Time series", "type":"temporal", "image":"6", "mask":"2"},
    ])
    preview = preview_edit(client, headers, data)
    expected = yaml.safe_load(preview["yaml"])
    task = expected["tasks"]["Anatomy"]
    assert task["metrics"]["Correlation"] == {"type":"correlation", "images":["raw_t1","repeat"], "mask":"brain_mask"}
    assert task["metrics"]["Volume"] == {"type":"mask", "image":"brain_mask"}
    assert task["ratings"]["coverage"]["choices"] == ["Partial", "Complete"]
    assert task["ratings"]["confidence"]["choices"] == [-2, .5]
    assert task["ratings"]["motion"]["choices"][0] == {"score":0, "label":"Still"}
    config = tmp_path / "ratings.yaml"
    assert client.post("/api/builder/save", headers=headers,
                       json={"token":preview["token"], "path":str(config)}).status_code == 200
    manifest = client.get("/api/workspace").json
    case = manifest["tasks"][0]["cases"][0]["id"]
    name = manifest["generated_metric_tables"]["Anatomy"]
    assert client.post("/api/metrics/job", json={"task":name, "action":"start"}).status_code == 200
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        result = client.get("/api/metrics/case/" + case).json
        if result["state"] in ("ready", "failed"):
            break
        time.sleep(.02)
    assert result["state"] == "ready", result
    values = result["values"]
    assert float(values["Intensity / mean"]) == pytest.approx(31.5)
    assert float(values["Volume / volume"]) == pytest.approx(.064)
    assert float(values["Compare masks / dice"]) == pytest.approx(2 / 3)
    assert float(values["Correlation / pearson_r"]) == pytest.approx(1)
    assert float(values["Time series / mean_tsnr"]) == pytest.approx(32.5)
    context = f"/api/review/{case}/context"
    saved = {"coverage":{"label":"Partial"}, "motion":{"score":0, "label":"Still"}}
    assert client.put(f"/api/review/{case}", json={
        "ratings":saved, "review_revision":client.get(context).json["revision"]}).status_code == 200
    headers, draft = open_editor(client)
    assert yaml.safe_load(preview_edit(client, headers, draft)["yaml"]) == expected
    edited = draft["tasks"][0]
    edited["files"][1]["name"] = "Label changed"
    edited["ratings"].pop(0)
    edited["ratings"][1].update(name="Motion severity", choices=[{"score":"3", "label":"Severe"}])
    preview = preview_edit(client, headers, draft)
    updated = yaml.safe_load(preview["yaml"])["tasks"]["Anatomy"]
    assert updated["metrics"] == task["metrics"]
    assert updated["ratings"]["motion"]["name"] == "Motion severity"
    assert client.post("/api/builder/save", headers=headers, json={"token":preview["token"]}).status_code == 200
    assert client.get(context).json["record"]["ratings"] == saved
    headers, draft = open_editor(client)
    draft["tasks"][0]["ratings"].append({"name":"Coverage", "type":"text", "choices":[{"label":"New scale"}]})
    current = yaml.safe_load(preview_edit(client, headers, draft)["yaml"])["tasks"]["Anatomy"]
    assert "coverage" not in current["ratings"] and "coverage_2" in current["ratings"]
    assert client.get(context).json["record"]["ratings"] == saved


def test_separate_yaml_cannot_reinterpret_shared_scores_even_after_an_equivalent_open(tmp_path):
    root, state, cache = tmp_path / "data", tmp_path / "state", tmp_path / "cache"
    create_dataset(root)
    original, other = tmp_path / "motion.yaml", tmp_path / "second.yaml"

    def write(path, name, choices):
        task = {"images":{"t1":{"name":"Raw", "path":RAW}}, "ratings":{"quality":{"name":name, "choices":choices}}}
        path.write_text(yaml.safe_dump({"dataset":{"root":str(root)}, "tasks":{"Anatomy":task}}))

    write(original, "Motion", [1, 2])
    first = create_app(original, None, state, cache).test_client()
    case = first.get("/api/workspace").json["tasks"][0]["cases"][0]["id"]
    url = f"/api/review/{case}"
    revision = first.get(url + "/context").json["revision"]
    ratings = {"quality":{"score":1}}
    assert first.put(url, json={"ratings":ratings, "review_revision":revision}).status_code == 200
    write(other, "Quality", [1, 2])
    with pytest.raises(ValueError, match="rating ID 'quality'.*different name or scale"):
        create_app(other, None, state, cache)

    write(other, "Motion", [2, 1.0])
    shared = create_app(other, None, state, cache)
    client = Client(WorkspaceBuilder(root, state, cache, active=shared), Response)
    assert client.get(url + "/context").json["record"]["ratings"] == ratings
    headers, draft = open_editor(client)
    draft["tasks"][0]["ratings"][0]["name"] = "Quality"
    rejected = client.post("/api/builder/preview", headers=headers, json=draft)
    assert rejected.status_code == 422 and "criterion ID 'quality'" in rejected.json["error"]
    write(other, "Motion", [0, 1])
    with pytest.raises(ValueError, match="rating ID 'quality'"):
        create_app(other, None, state, cache)
    assert first.get(url + "/context").json["record"]["ratings"] == ratings
    assert create_app(original, None, state, cache).test_client().get(url + "/context").json["record"]["ratings"] == ratings


@pytest.mark.parametrize("switch_root", [False, True])
@pytest.mark.parametrize(("target_name", "target_choices", "expected_id"), [
    ("Motion", [1, 2], "quality_2"),
    ("Quality", [0, 1], "quality_2"),
    ("Quality", [1, 2], "quality"),
])
def test_builder_checks_scales_before_allocating_ids(tmp_path, switch_root, target_name, target_choices, expected_id):
    state, cache = tmp_path / "state", tmp_path / "cache"
    root, other = tmp_path / "first", tmp_path / "second"
    create_dataset(root)
    create_dataset(other)
    images = {"raw":{"name":"Raw", "path":RAW}}

    def workspace(path, dataset, **extra):
        path.write_text(yaml.safe_dump({"dataset":{"root":str(dataset)},
                                        "tasks":{"Anatomy":{"images":images, **extra}}}))
        return create_app(path, None, state, cache)

    config = tmp_path / "first.yaml"
    builder = WorkspaceBuilder(root, state, cache, active=workspace(config, root if switch_root else other))
    client = Client(builder, Response)
    headers, draft = open_editor(client)
    draft["root"] = str(other)
    draft["tasks"][0]["ratings"].append({"name":"Quality", "type":"score", "choices":[{"score":"1"}, {"score":"2"}]})
    initial = preview_edit(client, headers, draft)
    # A separate YAML opens the target dataset after the first preview.
    second = workspace(tmp_path / "second.yaml", other, ratings={"quality":{"name":target_name,
                                                                         "choices":target_choices}}).test_client()
    case = second.get("/api/workspace").json["tasks"][0]["cases"][0]["id"]
    url = f"/api/review/{case}"
    score = {"quality":{"score":1}}
    revision = second.get(url + "/context").json["revision"]
    assert second.put(url, json={"ratings":score, "review_revision":revision}).status_code == 200
    if expected_id != "quality":
        assert client.post("/api/builder/save", headers=headers, json={"token":initial["token"]}).status_code == 409
    # Reopening the editor after a foreign score should still allow legitimate
    # sharing without treating all foreign IDs as locally retired.
    headers, _ = open_editor(client)
    preview = preview_edit(client, headers, draft)
    assert list(yaml.safe_load(preview["yaml"])["tasks"]["Anatomy"]["ratings"]) == [expected_id]
    assert client.post("/api/builder/save", headers=headers, json={"token":preview["token"]}).status_code == 200
    reopened = create_app(config, None, state, cache).test_client()
    model = reopened.get("/api/workspace").json
    assert model["tasks"][0]["options"]["ratings"][0]["id"] == expected_id
    assert model["reviews"][case]["ratings"] == score


@pytest.mark.parametrize("upgrade", [False, True])
def test_retired_rating_ids_follow_task_across_roots_and_renames(editable_workspace, tmp_path, upgrade):
    root, config, document, builder, client = editable_workspace
    alternate = tmp_path / "alternate"
    shutil.copytree(root, alternate)
    case = next(t for t in client.get("/api/workspace").json["tasks"] if t["name"] == "Anatomy")["cases"][0]["id"]
    context = f"/api/review/{case}/context"
    original = {"quality":{"label":"Good"}}
    assert client.put(f"/api/review/{case}", json={
        "ratings":original, "review_revision":client.get(context).json["revision"]}).status_code == 200

    def reopen(path):
        app = create_app(path, None, builder.state, builder.cache)
        return Client(WorkspaceBuilder(root, builder.state, builder.cache, active=app), Response)

    if upgrade:
        with sqlite3.connect(builder.state / "reviews.sqlite") as con:
            con.execute("DROP TABLE IF EXISTS workspace_task_datasets")
        client = reopen(config)

    headers, draft = open_editor(client)
    draft["root"] = str(alternate)
    draft["tasks"][0].update(name="Renamed", ratings=[])
    preview = preview_edit(client, headers, draft)
    assert client.post("/api/builder/save", headers=headers, json={"token":preview["token"]}).status_code == 200

    # Create the replacement while still on the other dataset, then restore the original root and name.
    client = reopen(config)
    headers, draft = open_editor(client)
    replacement = {"name":"Quality", "type":"text", "choices":[{"label":"Good"}, {"label":"Excellent"}]}
    draft["tasks"][0]["ratings"].append(replacement)
    preview = preview_edit(client, headers, draft)
    assert list(yaml.safe_load(preview["yaml"])["tasks"]["Renamed"]["ratings"]) == ["quality_2"]
    assert client.post("/api/builder/save", headers=headers, json={"token":preview["token"]}).status_code == 200
    headers, draft = open_editor(client)
    draft["tasks"][0]["name"] = "Anatomy"
    draft["root"] = str(root)
    preview = preview_edit(client, headers, draft)
    assert client.post("/api/builder/save", headers=headers, json={"token":preview["token"]}).status_code == 200
    assert client.get(context).json["record"]["ratings"] == original
    assert list(yaml.safe_load(config.read_text())["tasks"]["Anatomy"]["ratings"]) == ["quality_2"]

    # The same task name in a separate workspace and dataset must not inherit this reservation.
    unrelated = tmp_path / "another.yaml"
    document["dataset"]["root"] = str(alternate)
    document["tasks"]["Anatomy"].pop("ratings")
    unrelated.write_text(yaml.safe_dump(document, sort_keys=False))
    client = reopen(unrelated)
    headers, draft = open_editor(client)
    draft["tasks"][0]["ratings"].append(replacement)
    preview = preview_edit(client, headers, draft)
    assert list(yaml.safe_load(preview["yaml"])["tasks"]["Anatomy"]["ratings"]) == ["quality"]


def test_legacy_table_changes_preserve_group_settings_and_reject_invalid_mappings(editable_workspace):
    root, config, document, builder, client = editable_workspace
    headers, draft = open_editor(client)
    legacy = draft["legacy_metadata"]
    assert legacy["headers"] == ["subject", "session", "score", "site"]
    (root / "alternate.csv").write_text("pid,session,score,site\n001,A,3,B\n")
    legacy["file"] = "alternate.csv"
    assert client.post("/api/builder/preview", headers=headers, json=draft).status_code == 422
    legacy["subject_column"] = "pid"
    updated = yaml.safe_load(preview_edit(client, headers, draft)["yaml"])
    assert updated["metadata"]["file"] == "alternate.csv"
    assert updated["metadata"]["subject_column"] == "pid"
    assert updated["group_qc"] == document["group_qc"]
    assert updated["tasks"] == document["tasks"]
    draft["metadata"] = [{"name":"Participants", "file":"quality.csv", "subject_column":"subject"}]
    response = client.post("/api/builder/preview", headers=headers, json=draft)
    assert response.status_code == 422 and "legacy shared metadata" in response.json["error"]
    assert yaml.safe_load(config.read_text()) == document


@pytest.mark.parametrize("shared", [False, True])
def test_edit_rechecks_legacy_table_in_different_dataset(tmp_path, shared):
    first, second = tmp_path / "dataset", tmp_path / "other"
    for root in (first, second):
        create_dataset(root)
    (first / "qc.csv").write_text("id,score\n001,3\n")
    task = {"images":{"raw":{"name":"Raw", "path":RAW}}}
    document = {"dataset":{"root":"dataset"}, "tasks":{"Anatomy":task}}
    target = document if shared else task
    target["metadata"] = {"file":"qc.csv", "subject_column":"id", "columns":["score"]}
    config = tmp_path / "workspace.yaml"
    config.write_text(yaml.safe_dump(document))
    state, cache = tmp_path / "state", tmp_path / "cache"
    client = Client(WorkspaceBuilder(first, state, cache, active=create_app(config, None, state, cache)), Response)
    headers, draft = open_editor(client)
    draft["root"] = str(second)
    result = client.post("/api/builder/preview", headers=headers, json=draft)
    assert result.status_code == 422 and "qc.csv" in result.json["error"]
    (second / "qc.csv").write_text("id,site\n001,A\n")
    result = client.post("/api/builder/preview", headers=headers, json=draft)
    assert result.status_code == 422 and "score" in result.json["error"]
    assert yaml.safe_load(config.read_text()) == document
    (second / "qc.csv").write_text("id,score\n001,7\n")
    preview = preview_edit(client, headers, draft)
    assert client.post("/api/builder/save", headers=headers, json={"token":preview["token"]}).status_code == 200
    assert client.get("/api/workspace").json["tasks"][0]["cases"][0]["meta"] == {"score":"7"}


def test_edit_legacy_task_table_alongside_named_tables_retains_columns(tmp_path):
    create_dataset(tmp_path)
    (tmp_path / "legacy.csv").write_text("subject,session,score\n001,A,5\n")
    (tmp_path / "participants.csv").write_text("id,age\n001,20\n")
    doc = {"tasks":{"Anatomy":{
        "images":{"raw":{"name":"Raw", "path":RAW}},
        "metadata":{"file":"legacy.csv", "columns":["score"], "subject_column":"subject", "session_column":"session"},
    }}, "metadata":{"Participants":{"file":"participants.csv", "subject_column":"id"}}}
    config = tmp_path / "workspace.yaml"
    config.write_text(yaml.safe_dump(doc))
    state, cache = tmp_path / "state", tmp_path / "cache"
    builder = WorkspaceBuilder(tmp_path, state, cache, active=create_app(config, None, state, cache))
    client = Client(builder, Response)
    headers, draft = open_editor(client)
    legacy = draft["tasks"][0]["legacy_metadata"]
    assert legacy["headers"] == ["subject", "session", "score"]
    prior = preview_edit(client, headers, draft)
    legacy.update(file="participants.csv", subject_column="id", session_column="")
    failed = client.post("/api/builder/preview", headers=headers, json=draft)
    assert failed.status_code == 422 and "score" in failed.json["error"]
    assert client.post("/api/builder/save", headers=headers, json={"token":prior["token"]}).status_code == 409
    (tmp_path / "new.csv").write_text("id,score\n001,5\n")
    legacy["file"] = "new.csv"
    updated = yaml.safe_load(preview_edit(client, headers, draft)["yaml"])
    assert updated["tasks"]["Anatomy"]["metadata"] == {"file":"new.csv", "columns":["score"], "subject_column":"id"}
    assert updated["metadata"] == doc["metadata"]
    assert yaml.safe_load(config.read_text()) == doc


@pytest.mark.parametrize("field, entry", [
    ("files", {"key":"1", "name":"Scan", "path":RAW, "kind":["image"]}),
    ("files", {"key":"1", "name":"Figure", "path":FIGURE, "kind":{"type":"figure"}}),
    ("metadata", {"file":"table.csv", "name":"Quality", "subject_column":"absent"}),
    ("metadata", {"file":"table.csv", "name":"Quality", "subject_column":"id", "session_column":"id"}),
    ("metadata", {"file":"table.csv", "name":"Quality", "subject_column":"id", "tasks":[]}),
    ("metadata", {"file":"table.csv", "name":"Quality", "subject_column":"id", "details":[{"column":"absent"}]}),
    ("metrics", {"name":"Missing input", "type":"overlap", "image":"1", "second":"3"}),
    ("metrics", {"name":"Repeated input", "type":"correlation", "image":"1", "second":"1"}),
    ("metrics", {"name":"Unsupported mask", "type":"mask", "image":"1", "mask":"2"}),
    ("ratings", {"name":"Invalid score", "type":"score", "choices":[{"score":"nan"}]}),
    ("ratings", {"name":"Underflow", "type":"score", "choices":[{"score":"1e-400"}]}),
    ("ratings", {"name":"Not JSON safe", "type":"score", "choices":[{"score":"1152921504606846976"}]}),
    ("ratings", {"name":"Ambiguous", "type":"text", "choices":[{"label":"Poor"}, {"label":" Poor "}]}),
    ("ratings", {"name":"Invalid scale", "type":"score", "choices":[{"score":"1"}, {"score":"1.0"}]}),
    ("ratings", {"name":"Invalid label", "type":"pair", "choices":[{"score":"0"}]}),
    ("ratings", {"name":"Reused ID", "id":"stolen", "type":"text", "choices":[{"label":"New"}]}),
])
def test_builder_invalid_optional_fields_block_preview(tmp_path, field, entry):
    create_dataset(tmp_path)
    (tmp_path / "table.csv").write_text("id,score\n001,3\n")
    builder = WorkspaceBuilder(tmp_path, tmp_path / "state", tmp_path / "cache")
    client = Client(builder, Response)
    draft = definitions(tmp_path)
    target = draft if field == "metadata" else draft["tasks"][0]
    target[field] = [entry]
    response = client.post("/api/builder/preview", headers={"X-VoxelQC-Builder":builder.token}, json=draft)
    assert response.status_code == 422, response.text
    assert builder.preview is None


def test_returning_to_an_earlier_dataset_respects_its_recorded_scale(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    for root in (first, second):
        create_dataset(root)
    state, cache, config = tmp_path / "state", tmp_path / "cache", tmp_path / "workspace.yaml"
    task = {"images":{"raw":{"name":"Raw", "path":RAW}},
            "ratings":{"quality":{"name":"Head motion", "choices":[0, 1, 2]}}}
    config.write_text(yaml.safe_dump({"dataset":{"root":str(first)}, "tasks":{"Review":task}}))
    builder = WorkspaceBuilder(first, state, cache, active=create_app(config, None, state, cache))
    client = Client(builder, Response)

    def score(value):
        case = client.get("/api/workspace").json["tasks"][0]["cases"][0]["id"]
        url = f"/api/review/{case}"
        revision = client.get(url + "/context").json["revision"]
        assert client.put(url, json={"ratings":{"quality":{"score":value}}, "review_revision":revision}).status_code == 200

    def switch(headers, draft):
        preview = preview_edit(client, headers, draft)
        assert client.post("/api/builder/save", headers=headers, json={"token":preview["token"]}).status_code == 200

    score(1)
    headers, draft = open_editor(client)
    draft["root"] = str(second)
    switch(headers, draft)
    headers, draft = open_editor(client)
    draft["tasks"][0]["ratings"][0].update(name="Signal loss", choices=[{"score":str(i)} for i in (1, 2, 3)])
    switch(headers, draft)  # An intentional edit in the new dataset is still allowed.
    score(2)
    headers, draft = open_editor(client)
    draft["root"] = str(first)
    rejected = client.post("/api/builder/preview", headers=headers, json=draft)
    assert rejected.status_code == 422 and "criterion ID 'quality'" in rejected.json["error"]
    draft["tasks"][0]["ratings"][0].update(name="Head motion", choices=[{"score":str(i)} for i in (0, 1, 2)])
    switch(headers, draft)
    reopened = create_app(config, None, state, cache).test_client()
    assert reopened.get("/api/workspace").json["tasks"][0]["options"]["ratings"][0]["name"] == "Head motion"
    assert next(csv.DictReader(io.StringIO(reopened.get("/api/export.csv").text)))["rating.quality.score"] == "1"


@pytest.mark.parametrize("stage", ["before edit", "before preview", "before save"])
def test_editor_refuses_replacement_review_database(editable_workspace, tmp_path, stage):
    root, config, _, builder, client = editable_workspace
    before = config.read_bytes()
    db = builder.state / "reviews.sqlite"
    other = tmp_path / "other.sqlite"
    with closing(sqlite3.connect(db)) as con, closing(sqlite3.connect(other)) as dest:
        con.backup(dest)
    if stage != "before edit":
        headers, draft = open_editor(client)
        draft["tasks"][0]["files"][0]["name"] = "Changed"
        if stage == "before save":
            preview = preview_edit(client, headers, draft)
    other.replace(db)
    if stage == "before edit":
        response = client.get("/workspace/edit")
    elif stage == "before preview":
        response = client.post("/api/builder/preview", headers=headers, json=draft)
    else:
        response = client.post("/api/builder/save", headers=headers, json={"token":preview["token"]})
    assert response.status_code == 409
    assert "database" in response.json["error"]
    assert config.read_bytes() == before
