"""Diagnostics must describe the links already used by review and export."""
import csv
import io
import json

import pytest
import yaml
from werkzeug.test import Client
from werkzeug.wrappers import Response

from test_workspace_builder import open_editor, preview_edit
from voxelqc.server import create_app
from voxelqc.workspace_builder import WorkspaceBuilder, preview_catalog, preview_signature


def workspace(root, tasks, paths=(), *, inventory=False):
    config = root / "workspace.yaml"
    document = {"tasks": tasks}
    if inventory:
        (root / "files.txt").write_text("\n".join(reversed(paths)))
        document["dataset"] = {"inventory": "files.txt"}
    else:
        for relative in paths:
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
    config.write_text(yaml.safe_dump(document, sort_keys=False))
    app = create_app(config, root, root / "state", root / "cache")
    client = app.test_client()
    payload = client.get("/api/workspace").json
    preview = preview_catalog(document, root)
    assert payload["input_matches"] == json.loads(json.dumps(preview.input_matches))
    return payload, client


def test_flag_rows_and_distinct_cases_per_task(tmp_path):
    (tmp_path / "flags.csv").write_text(
        "subject,session,run,reason,note\n"
        "001,,,All visits,Keep this out of examples\n"
        "001,A,01,Exact\n"
        "001,A,01,Exact\n"
        "001,,01,Run\n"
        "001,A,,Visit\n"
        "001,A,1,Leading zero\n"
        "1,,,Other subject\n"
        "001, ,01,Literal space\n")
    paths = ["001/A/01/x.png", "001/A/02/x.png", "001/B/01/x.png", "002/A/01/x.png",
             "002/y.png"]
    tasks = {name: {"figures": [{"path": path}], "flag_list": "flags.csv"} for name, path in [
        ("Runs", "{subject}/{session}/{run}/x.png"), ("Other", "{subject}/y.png"),
        ("Empty", "{subject}/absent.png")]}
    result, client = workspace(tmp_path, tasks, paths)
    flags = result["input_matches"]["Runs"]["flags"]
    assert flags["total"] == 8
    assert (flags["matched"], flags["unmatched"], flags["multiple"], flags["linked"]) == (5, 3, 3, 3)
    assert {tuple(row["key"]): row["cases"] for row in flags["examples"]} == {
        ("001", "", ""): 3, ("001", "", "01"): 2, ("001", "A", ""): 2,
        ("001", "A", "1"): 0, ("1", "", ""): 0, ("001", " ", "01"): 0}
    assert "Keep this out" not in json.dumps(flags)
    for name in ("Other", "Empty"):
        other = result["input_matches"][name]["flags"]
        assert (other["matched"], other["unmatched"], other["multiple"], other["linked"]) == (0, 8, 0, 0)
        assert len(other["examples"]) == 3
    rows = result["pipeline_flags"][result["tasks"][0]["cases"][0]["id"]]
    assert [row["reason"] for row in rows] == ["All visits", "Exact", "Exact", "Run", "Visit"]
    assert result["reviews"] == {}
    exported = list(csv.DictReader(io.StringIO(client.get("/api/export.csv").text)))
    assert sum(row["pipeline_flagged"] == "true" for row in exported) == 3
    assert json.loads(exported[0]["pipeline_flags"]) == rows


@pytest.mark.parametrize("inventory", [True, False])
def test_discovered_sources_match_actual_case_links_with_shared_and_exact_files(tmp_path, inventory):
    tasks = {"Runs": {
        "images": {"figure_1": {"name": "BOLD", "path": "{subject}/{session}/{run}/bold.nii"},
                   "other": {"name": "Other", "path": "{subject}/{session}/{run}/other.nii"}},
        "figures": [{"name": "Carpet", "path": ["{subject}/carpet.png", "{subject}/{session}/{run}/carpet.png"]},
                    {"name": "Absent", "path": "{subject}/missing.svg"}],
        "timeline": {"figure_1": {"file": ["{subject}/{session}/{run}/motion.tsv", "{subject}/motion.tsv"],
                                  "traces": [{"column": "movement"}]}}}}
    paths = ["001/A/01/bold.nii", "001/A/02/bold.nii", "001/B/01/bold.nii", "002/B/01/other.nii",
             "001/carpet.png", "001/A/02/carpet.png", "999/carpet.png", "not-configured.jpg",
             "001/A/01/motion.tsv", "001/A/1/motion.tsv", "001/motion.tsv", "002/B/01/motion.tsv"]
    result, _ = workspace(tmp_path, tasks, paths, inventory=inventory)
    assert len(result["tasks"][0]["cases"]) == 4
    assert len(result["filenames"]) == 7
    carpet, absent, motion = result["input_matches"]["Runs"]["reports"]
    assert (carpet["name"], carpet["matched"], carpet["missing"], carpet["linked"],
            carpet["shared"], carpet["unlinked"]) == ("Carpet", 3, 1, 2, 1, 1)
    assert carpet["missing_examples"] == [["002", "B", "01"]]
    assert carpet["unlinked_examples"] == ["999/carpet.png"]
    assert (absent["matched"], absent["missing"], absent["unlinked"]) == (0, 4, 0)
    assert len(absent["missing_examples"]) == 3
    assert (motion["name"], motion["kind"], motion["matched"], motion["missing"],
            motion["without_image"], motion["unlinked"]) == ("BOLD", "timeline", 1, 3, 1, 3)
    assert motion["unlinked_examples"] == ["001/A/1/motion.tsv", "001/motion.tsv", "002/B/01/motion.tsv"]


def test_figure_only_task_uses_actual_cases_and_blank_flag_list(tmp_path):
    (tmp_path / "empty.tsv").write_text("subject\n")
    tasks = {"Reports": {"figures": [{"path": "{subject}/qc.png"}, {"path": "{subject}/detail.svg"}],
                         "flag_list": "empty.tsv"}}
    result, _ = workspace(tmp_path, tasks, ["001/qc.png", "002/detail.svg", "003/unrelated.nii"])
    summary = result["input_matches"]["Reports"]
    assert summary["flags"]["total"] == 0 and not summary["flags"]["examples"]
    assert [(row["matched"], row["missing"], row["unlinked"]) for row in summary["reports"]] == [
        (1, 1, 0), (1, 1, 0)]


def test_ambiguous_sources_are_unavailable_without_guessing_file_counts(tmp_path):
    tasks = {"Review": {
        "images": {"raw": {"name": "Raw", "path": "{subject}/raw.nii"}},
        "figures": [{"path": ["{subject}/first.png", "{subject}/second.png"]}],
        "timeline": {"raw": {"file": ["{subject}/one.csv", "{subject}/two.csv"],
                             "traces": [{"column": "fd"}]}}}}
    result, _ = workspace(tmp_path, tasks, ["001/raw.nii", "001/first.png", "001/second.png",
                                            "001/one.csv", "001/two.csv"])
    assert len(result["warnings"]) == 2
    for report in result["input_matches"]["Review"]["reports"]:
        assert report["missing"] == 1
        assert report["unlinked"] is None
        assert not report["unlinked_examples"]


def test_external_reference_and_linked_report_folder_keep_dataset_relative_examples(tmp_path):
    dataset = tmp_path / "dataset"
    dataset.mkdir()
    external = tmp_path / "external reports"
    for subject in ("001", "002", "999"):
        directory = external / subject
        directory.mkdir(parents=True)
        (directory / "report.svg").touch()
        (directory / "motion.tsv").touch()
    (dataset / "alias").symlink_to(external, target_is_directory=True)
    tasks = {"Review": {
        "images": {"raw": {"name": "Raw", "path": "{subject}/raw.nii"},
                   "other": {"name": "Other", "path": "{subject}/other.nii"},
                   "template": {"name": "MNI", "reference": "mni152-2009c-asym-2mm"}},
        "figures": [{"path": "alias/{subject}/report.svg"}],
        "timeline": {"raw": {"file": "alias/{subject}/motion.tsv", "traces": [{"column": "fd"}]}}}}
    result, _ = workspace(dataset, tasks, ["001/raw.nii", "002/other.nii"])
    cases = result["tasks"][0]["cases"]
    assert [case["key"][0] for case in cases] == ["001", "002"]
    assert "raw" not in cases[1]["assets"] and "template" in cases[1]["assets"]
    assert cases[1]["figures"] and "timelines" not in cases[1]
    report, motion = result["input_matches"]["Review"]["reports"]
    assert report["matched"] == 2 and report["unlinked_examples"] == ["alias/999/report.svg"]
    assert motion["matched"] == motion["without_image"] == 1
    assert motion["missing_examples"] == [["002", "", ""]]
    assert motion["unlinked_examples"] == ["alias/002/motion.tsv", "alias/999/motion.tsv"]
    assert str(tmp_path) not in json.dumps(result["input_matches"])


def timeline_task(paths):
    return {"images": {"raw": {"name": "Raw", "path": "{subject}/raw.nii"}},
            "figures": [{"path": "{subject}/plot.png"}],
            "timeline": {"raw": {"file": paths, "traces": [{"column": "fd"}]}},
            "flag_list": "flags.csv"}


@pytest.mark.parametrize("change", ["unlinked", "ambiguous", "flags"])
def test_builder_rechecks_preview_links_before_save(tmp_path, change):
    for subject in ("001", "002"):
        folder = tmp_path / subject
        folder.mkdir()
        (folder / "raw.nii").touch()
        (folder / "plot.png").touch()
        (folder / "motion.tsv").write_text("fd\n1\n2\n3\n")
    flags = tmp_path / "flags.csv"
    flags.write_text("subject\n001\n")
    path = "{subject}/motion.tsv"
    # The second task keeps both motion files in the asset list even if the
    # first task can no longer assign them to its own cases.
    tasks = {"Functional": timeline_task([path, "{subject}/backup.tsv"]), "Second": timeline_task(path)}
    config = tmp_path / "workspace.yaml"
    original = yaml.safe_dump({"tasks": tasks}, sort_keys=False)
    config.write_text(original)
    state, cache = tmp_path / "state", tmp_path / "cache"
    builder = WorkspaceBuilder(tmp_path, state, cache, active=create_app(config, tmp_path, state, cache))
    client = Client(builder, Response)
    headers, draft = open_editor(client)
    preview = preview_edit(client, headers, draft)
    figure, timeline = preview["input_matches"]["Functional"]["reports"]
    assert figure["unlinked"] == 0 and timeline["matched"] == 2
    if change == "unlinked":
        (tmp_path / "003").mkdir()
        (tmp_path / "003/plot.png").touch()
    elif change == "ambiguous":
        (tmp_path / "001/backup.tsv").write_text("fd\n2\n3\n4\n")
    else:
        flags.write_text("subject\n002\n")
    stale = client.post("/api/builder/save", headers=headers, json={"token": preview["token"]})
    assert stale.status_code == 409
    assert "Preview" in stale.json["error"]
    assert config.read_text() == original
    refreshed = preview_edit(client, headers, draft)
    figure, timeline = refreshed["input_matches"]["Functional"]["reports"]
    assert figure["unlinked"] == (1 if change == "unlinked" else 0)
    assert timeline["matched"] == (0 if change == "ambiguous" else 2)
    assert refreshed["input_matches"]["Second"]["reports"][1]["matched"] == 2
    saved = client.post("/api/builder/save", headers=headers, json={"token": refreshed["token"]})
    assert saved.status_code == 200, saved.text
    result = client.get("/api/workspace").json
    assert result["input_matches"] == refreshed["input_matches"]
    assert {entries[0]["subject"] for entries in result["pipeline_flags"].values()} == {
        "002" if change == "flags" else "001"}


def test_preview_binds_each_timeline_to_its_task_even_with_equal_counts(tmp_path):
    (tmp_path / "flags.csv").write_text("subject\n")
    folder = tmp_path / "001"
    folder.mkdir()
    (folder / "raw.nii").touch()
    for name in ("first", "second"):
        (folder / f"{name}.tsv").write_text("fd\n1\n2\n")

    def preview(first, second):
        return preview_catalog({"tasks": {"A": timeline_task(first), "B": timeline_task(second)}}, tmp_path)

    paths = ["{subject}/first.tsv", "{subject}/second.tsv"]
    original, swapped = preview(*paths), preview(*reversed(paths))
    assert original.assets == swapped.assets
    assert original.input_matches == swapped.input_matches
    assert preview_signature(original) != preview_signature(swapped)
