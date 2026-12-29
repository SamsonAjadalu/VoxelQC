"""Case, visit and participant identity across imported tables and computed QC."""
import csv
import io
import re
from pathlib import Path

import numpy as np
import pytest
import yaml

from review_client import put_current_review
from serve_named_metadata import create_workspace
from test_metric_jobs import save, wait_for_table
from voxelqc.catalog import Catalog
from voxelqc.server import create_app


def open_workspace(root, config, cache="cache"):
    return create_app(config, None, root / "state", root / cache).test_client()


def table(client, name):
    response = client.get("/api/group/table", query_string={"task": name})
    assert response.status_code == 200, response.text
    return response.json


def measure(client, name):
    response = client.post("/api/metrics/job", json={"task": name, "action": "start"})
    assert response.status_code == 200, response.text
    return wait_for_table(client, "/api/group/table?task=" + name).json


def export(client, name):
    response = client.get("/api/metrics/export.csv", query_string={"task": name})
    assert response.status_code == 200
    return list(csv.DictReader(io.StringIO(response.text)))


@pytest.mark.parametrize("csv_id", ["kelvin", "\u212aelvin", " Kelvin "])
def test_named_metadata_reports_a_near_match_once_without_linking_it(tmp_path, csv_id):
    for subject in ("Kelvin", "001"):
        save(tmp_path / subject / "t1.nii.gz", np.ones((4, 4, 4)))
    (tmp_path / "people.csv").write_text(f"subject,site\n{csv_id},East\n001,West\n")
    task = {"images":{"t1":{"name":"Raw", "path":"{subject}/t1.nii.gz"}}}
    config = tmp_path / "workspace.yaml"
    config.write_text(yaml.safe_dump({
        "tasks":{"Anatomy":task, "Comparison":task},
        "metadata":{"Study":{"file":"people.csv", "subject_column":"subject"}},
    }))
    workspace = open_workspace(tmp_path, config).get("/api/workspace").json
    warnings = [line for line in workspace["warnings"] if "Unicode spelling" in line]
    assert len(warnings) == 1
    assert all(label in warnings[0] for label in ("Study", "people.csv", csv_id, "Kelvin"))
    for task in workspace["tasks"]:
        values = {case["key"][0]:case["meta"] for case in task["cases"]}
        assert not values["Kelvin"] and list(values["001"].values()) == ["West"]


def test_unmatched_reference_alternative_does_not_create_a_scan_or_measurement(tmp_path):
    volume = np.ones((4, 4, 4))
    for subject, visit in (("001", "A"), ("001", "B"), ("010", "A")):
        save(tmp_path / subject / visit / "t1.nii.gz", volume)
    save(tmp_path / "001/ref.nii.gz", volume)
    (tmp_path / "people.csv").write_text("subject,site\n001,East\n010,West\n")
    (tmp_path / "visits.csv").write_text("subject,visit,score\n001,A,1\n001,B,2\n010,A,3\n")
    config = tmp_path / "workspace.yaml"
    reference = {"name":"Reference", "path":"{subject}/ref.nii.gz"}
    scan = {"name":"Raw scan", "path":"{subject}/{session}/t1.nii.gz"}
    task = {"images":{"t1":scan, "ref":reference}, "metrics":{"T1":{"type":"image", "image":"t1"}}}
    metadata = {"People":{"file":"people.csv", "subject_column":"subject"},
                "Visits":{"file":"visits.csv", "subject_column":"subject", "session_column":"visit"}}
    document = {"tasks":{"Anatomy":task}, "metadata":metadata}
    config.write_text(yaml.safe_dump(document))
    original = table(open_workspace(tmp_path, config), "People")
    reference["path"] = [reference["path"], "{subject}/alternative.nii.gz"]
    config.write_text(yaml.safe_dump(document))
    reopened = open_workspace(tmp_path, config)
    assert table(reopened, "People")["rows"] == original["rows"]
    assert len(measure(reopened, "Visits")["rows"]) == 3
    rows = export(reopened, "Visits")
    assert [(r["subject"], r["visit"]) for r in rows] == [("001", "A"), ("001", "B"), ("010", "A")]
    assert all(r["T1 / status"] == "Available" for r in rows)


def test_six_scan_configuration_guide_is_runnable(tmp_path):
    guide = (Path(__file__).resolve().parents[1] / "docs/configuration.md").read_text()
    example = guide.split("### Example with two visits and six scans", 1)[1].split("\n### ", 1)[0]
    config = tmp_path / "workspace.yaml"
    config.write_text(example.split("```yaml\n", 1)[1].split("```", 1)[0])
    for filename, rows in re.findall(r"`(\w+\.csv)`\*\*\n\n```csv\n(.*?)```", example, re.S):
        (tmp_path / filename).write_text(rows)
    volume = np.arange(64).reshape((4, 4, 4))
    for visit in ("01", "02"):
        folder = tmp_path / "001" / visit
        save(folder / "anat/01/t1.nii.gz", volume)
        save(folder / "anat/01/mask.nii.gz", volume > 5)
        for run in ("01", "02"):
            save(folder / f"func/{run}/bold.nii.gz", volume[..., None] + np.arange(4))

    client = open_workspace(tmp_path, config)
    participants = table(client, "Participants")
    assert participants["table_choices"] == ["Participants", "Anatomical QC", "Anatomy", "Functional QC"]
    person, = participants["rows"]
    assert len(person["cases"]) == 6
    assert len(table(client, "Anatomical QC")["rows"]) == 2
    assert len(measure(client, "Anatomy")["rows"]) == 2
    runs = measure(client, "Functional QC")["rows"]
    assert len(runs) == 4 and all(row["values"]["Temporal / mean_tsnr"] for row in runs)
    high_motion = [row["cases"][0] for row in runs if float(row["values"]["mean_fd"]) >= 0.5]
    assert [(c["subject"], c["session"], c["run"]) for c in high_motion] == [
        ("001", "01", "02"), ("001", "02", "02")]


def test_originals_remain_plottable_with_shared_details_and_exact_links(tmp_path):
    path = create_workspace(tmp_path)
    client = open_workspace(tmp_path, path)
    workspace = client.get("/api/workspace").json
    assert sum("Duplicate key" in warning for warning in workspace["warnings"]) == 2
    assert workspace["generated_metric_tables"] == {"Anatomy": "Anatomy", "Functional": "Functional QC"}
    assert workspace["group_table_for_task"] == workspace["generated_metric_tables"]
    people = table(client, "Participants")
    assert people["table_choices"] == ["Participants", "Anatomical QC", "Anatomy", "Functional QC"]
    assert people["row_unit"] == "participant"
    subject, second, conflict, unused = people["rows"]
    assert subject["values"]["participant_id"] == "001"
    assert subject["case_id"] is None and len(subject["cases"]) == 6
    assert [c["task"] for c in subject["cases"]] == ["Anatomy"] * 2 + ["Functional"] * 4
    assert len({c["id"] for c in subject["cases"]}) == 6
    assert conflict["values"]["age"] == "" and conflict["values"]["site"] == ""
    assert conflict["match_status"] == "Duplicate key" and conflict["cases"] == []
    assert unused["values"]["participant_id"] == "1" and unused["cases"] == []
    assert people["match_summary"]["duplicates"] == 2 and people["match_summary"]["unused"] == 1
    visits = table(client, "Anatomical QC")
    assert visits["row_unit"] == "visit" and len(visits["rows"]) == 3
    assert visits["rows"][0]["case_id"] == subject["cases"][0]["id"]
    repeat = visits["rows"][2]
    assert repeat["values"]["expert_rating"] == "4"
    assert [c["run"] for c in repeat["cases"]] == ["01", "02"]
    assert all(c["task"] == "Anatomy" for c in repeat["cases"])
    scans = measure(client, "Anatomy")
    assert scans["participant_count"] == 2 and len(scans["rows"]) == 4
    assert [r["values"]["expert_rating"] for r in scans["rows"]] == ["2", "3", "4", "4"]
    assert scans["defaults"]["metric_labels"]["expert_rating"] == "Expert rating (visit)"
    assert scans["defaults"]["metric_help"]["expert_rating"]["source"] == "Anatomical QC"
    assert all(r["values"]["Brain mask / volume"] for r in scans["rows"])
    other_cache = measure(open_workspace(tmp_path, path, "new-cache"), "Anatomy")
    assert other_cache["table_key"] == scans["table_key"]
    assert other_cache["source_file"] != scans["source_file"]
    assert table(client, "Anatomical QC") == visits
    assert table(client, "Participants") == people
    # Changing the number of acquisitions cannot change the dropdown or multiply visit statistics.
    save(tmp_path / "001/02/anat/02/t1.nii.gz", np.ones((4, 4, 4)))
    reopened = open_workspace(tmp_path, path)
    new_people = table(reopened, "Participants")
    assert new_people["table_choices"] == people["table_choices"]
    assert len(new_people["rows"][0]["cases"]) == 7
    assert new_people["table_revision"] != people["table_revision"]
    assert new_people["rows"][0]["row_key"] == subject["row_key"]
    assert len(table(reopened, "Anatomical QC")["rows"]) == 3
    assert len(measure(reopened, "Anatomy")["rows"]) == 5


def test_replacing_one_scan_path_invalidates_a_participant_queue(tmp_path):
    config = create_workspace(tmp_path)
    before = table(open_workspace(tmp_path, config), "Participants")
    for image in tmp_path.glob("*/*/anat/*/t1.nii.gz"):
        save(image.with_name("other.nii.gz"), np.ones((4, 4, 4)))
    config.write_text(config.read_text().replace("t1.nii.gz", "other.nii.gz"))
    reopened = open_workspace(tmp_path, config)
    after = table(reopened, "Participants")
    assert before["rows"] == after["rows"]
    assert before["table_key"] == after["table_key"]
    assert before["table_revision"] != after["table_revision"]
    query = {"task": "Participants", "table_key": before["table_key"], "table_revision": before["table_revision"]}
    assert reopened.get("/api/group/queue", query_string=query).status_code == 409


@pytest.mark.parametrize("name", ["Participants", "Anatomy"])
def test_queue_detects_in_place_replacement_without_blocking_an_unchanged_scan(tmp_path, name):
    config = create_workspace(tmp_path)
    client = open_workspace(tmp_path, config)
    # Anatomy measures masks only. A new T1 affects review but leaves the measurements current.
    before = table(client, name) if name == "Participants" else measure(client, name)
    query = {"task": name, "table_key": before["table_key"], "table_revision": before["table_revision"]}
    queue = {"queue_task": name, "queue_revision": before["table_revision"]}
    first, second = [case["id"] for row in before["rows"] for case in row["cases"]][:2]
    review = f"/api/review/{first}"
    context = review + "/context"
    link = {"case": first, "review_queue": "saved", **queue}
    assert client.get("/", query_string=link).status_code == 200
    assert client.get(context, query_string=queue).status_code == 200
    assert put_current_review(client, review, json={"status": "Passed", **queue}).status_code == 200
    assert table(client, name)["table_revision"] == before["table_revision"]

    # A scan can change while the case viewer is already on another queue item.
    save(tmp_path / "001/01/anat/01/t1.nii.gz", np.full((4, 4, 4), 9))
    assert client.get(context, query_string=queue).status_code == 409
    assert client.get("/api/group/queue", query_string=query).status_code == 409
    assert put_current_review(client, f"/api/review/{second}", json={"status": "Passed", **queue}).status_code == 200
    for session in (client, open_workspace(tmp_path, config)):
        assert session.get("/", query_string=link).status_code == 404
        assert session.get("/api/group/queue", query_string=query).status_code == 409
        assert session.get("/api/group/queue", query_string={**query, "reviews": 1}).status_code == 409
        assert put_current_review(session, review, json={"status": "Passed", **queue}).status_code == 409
        fresh = table(session, name)
        assert fresh["rows"] == before["rows"]
        assert fresh["table_revision"] != before["table_revision"]
        refreshed = session.get("/api/group/queue", query_string={
            **query, "table_revision": fresh["table_revision"], "reviews": 1})
        assert refreshed.status_code == 200
        assert first not in refreshed.json["reviews"] and refreshed.json["reviews"][second]["status"] == "Passed"
        assert session.get(context, query_string={**queue, "queue_revision": fresh["table_revision"]}).status_code == 200


def test_queue_rejects_a_case_outside_its_table(tmp_path):
    config = create_workspace(tmp_path)
    client = open_workspace(tmp_path, config)
    anatomy = table(client, "Anatomical QC")
    other = table(client, "Functional QC")["rows"][0]["case_id"]
    queue = {"queue_task": "Anatomical QC", "queue_revision": anatomy["table_revision"]}
    assert client.get("/", query_string={"case": other, "review_queue": "saved", **queue}).status_code == 404
    assert client.get(f"/api/review/{other}/context", query_string=queue).status_code == 409
    assert put_current_review(client, f"/api/review/{other}", json={"status": "Passed", **queue}).status_code == 409


def test_combined_runs_keep_both_sides_and_block_ambiguous_keys(tmp_path):
    path = create_workspace(tmp_path)
    original = (tmp_path / "functional.tsv").read_bytes()
    client = open_workspace(tmp_path, path)
    name = "Functional QC"
    before = table(client, name)
    assert before["generated"]["state"] == "idle"
    query = {"task": name, "table_key": before["table_key"], "table_revision": before["table_revision"]}
    assert client.get("/api/group/queue", query_string=query).status_code == 200
    measured = measure(client, name)
    assert measured["row_unit"] == "run" and measured["participant_count"] == 3
    assert measured["table_key"] == before["table_key"]
    assert measured["table_revision"] != before["table_revision"]
    assert client.get("/api/group/queue", query_string=query).status_code == 409
    assert [r["row_key"] for r in measured["rows"]] == [r["row_key"] for r in before["rows"]]
    assert measured["defaults"]["metric_labels"]["mean_fd"] == "Mean motion"
    assert measured["defaults"]["metric_help"]["mean_fd"]["unit"] == "mm"
    assert measured["defaults"]["metric_help"]["Temporal / mean_tsnr"]["source"] == "Generated"
    assert len(measured["rows"]) == 7
    first, *_, missing, conflict, extra = measured["rows"]
    assert first["values"]["site"] == "North"
    assert first["values"]["mean_fd"] == "0.1" and first["values"]["Temporal / mean_tsnr"]
    assert missing["match_status"] == "Scan missing" and missing["case_id"] is None
    assert missing["values"]["mean_fd"] == "0.3" and not missing["values"]["Temporal / mean_tsnr"]
    assert extra["match_status"] == "No CSV match" and extra["case_id"]
    assert extra["values"]["Temporal / mean_tsnr"] and not extra["values"]["mean_fd"]
    assert conflict["match_status"] == "Duplicate key" and not conflict["values"]["mean_fd"]
    assert conflict["values"]["Temporal / mean_tsnr"]
    assert conflict["cases"] == [] and not conflict["case_id"]
    assert [f["name"] for f in measured["fields"]][:4] == ["participant_id", "visit", "run", "mean_fd"]
    exported = export(client, name)
    assert len(exported) == len(measured["rows"])
    tasks = client.get("/api/workspace").json["tasks"]
    scans = next(t for t in tasks if t["name"] == "Functional")["cases"]
    assert {r["case_id"] for r in exported if r["case_id"]} == {c["id"] for c in scans}
    for row, csv_row in zip(measured["rows"], exported, strict=True):
        assert csv_row["match_status"] == row["match_status"]
        if row is conflict:
            assert csv_row["source_revision"]
            assert csv_row["case_id"] == next(c["id"] for c in scans if c["key"] == ["020", "01", "01"])
            # The metric belongs to a real scan, but the disputed CSV row
            # cannot put it in this table's queue.
            queue = {"queue_task": name, "queue_revision": measured["table_revision"]}
            assert client.get(f"/api/review/{csv_row['case_id']}/context", query_string=queue).status_code == 409
        else:
            assert csv_row["case_id"] == (row["case_id"] or "")
        assert row["values"].items() <= csv_row.items()
    assert original == (tmp_path / "functional.tsv").read_bytes()
    assert table(open_workspace(tmp_path, path), name)["table_revision"] == measured["table_revision"]
    (tmp_path / "participants.csv").write_text("participant_id,age\n001,99\n")
    assert client.get("/api/group/table", query_string={"task": name}).status_code == 409
    assert client.get("/api/metrics/export.csv", query_string={"task": name}).status_code == 409
    restarted = open_workspace(tmp_path, path)
    assert table(restarted, name)["generated"]["state"] == "stale"
    assert measure(restarted, name)["rows"][0]["values"]["age"] == "99"


@pytest.mark.parametrize(("paths", "files", "expected"), [
    (["{subject}.nii"], ["001.nii"], ["subject"]),
    (["{subject}/{run}.nii"], ["001/02.nii"], ["subject", "run"]),
    (["{subject}/{session}.nii"], ["001/01.nii"], ["subject", "session"]),
    (["{subject}.nii", "{subject}/{session}/{run}.nii"], ["001.nii", "002/A/B.nii"],
     ["subject", "session", "run"]),
    (["reference.nii"], ["reference.nii"], []),
])
def test_generated_identity_schema_follows_config_and_csv(tmp_path, paths, files, expected):
    config = tmp_path / "workspace.yaml"
    config.write_text(yaml.safe_dump({"tasks": {"Test": {
        "images": {"scan": {"name": "Scan", "path": paths}},
        "metrics": {"Image": {"type": "image", "image": "scan"}},
    }}}))
    for scan in files:
        save(tmp_path / scan, np.ones((4, 4, 4)))
    client = open_workspace(tmp_path, config)
    name = client.get("/api/workspace").json["generated_metric_tables"]["Test"]
    result = measure(client, name)
    assert [f["name"] for f in result["fields"] if f["kind"] == "identifier"] == expected
    rows = export(client, name)
    assert [f for f in rows[0] if f in ("subject", "session", "run")] == expected
    assert len(rows) == len(files)
    assert rows[0]["case_id"] == result["rows"][0]["case_id"]
    if len(files) > 1:
        assert rows[0]["session"] == rows[0]["run"] == ""
        assert rows[1]["session"] == "A" and rows[1]["run"] == "B"


@pytest.mark.parametrize(("change", "error"), [
    ({"tasks": ["Typo"]}, "case-review tasks"),
    ({"tasks": []}, "nonempty list"),
    ({"run_column": "participant_id"}, "distinct identifier"),
    ({"run_column": "typo"}, "missing from the table"),
    ({"file": "../outside.csv"}, "dataset-relative"),
    ({"columns": ["site"]}, "unexpected keys"),
    ({"metric_details": {"unknown": {"unit": "mm"}}}, "missing from the table"),
    ({"metric_details": {"site": {"title": "Hospital"}}}, "unexpected keys"),
])
def test_named_tables_reject_invalid_definitions(tmp_path, change, error):
    config = create_workspace(tmp_path)
    doc = yaml.safe_load(config.read_text())
    doc["metadata"]["Participants"].update(change)
    config.write_text(yaml.safe_dump(doc))
    with pytest.raises(ValueError, match=error):
        Catalog(config)


def test_shared_visit_attributes_do_not_override_same_named_run_metrics(tmp_path):
    config = create_workspace(tmp_path)
    (tmp_path / "participants.csv").write_text("participant_id,mean_fd,site\n001,10,East\n")
    with (tmp_path / "functional.tsv").open("a") as file:
        file.write("001\t\t01\t99\n")
    client = open_workspace(tmp_path, config)
    workspace = client.get("/api/workspace").json
    task = next(t for t in workspace["tasks"] if t["name"] == "Functional")
    assert task["cases"][0]["meta"]["mean_fd"] == "10"
    assert task["cases"][0]["meta"]["Functional QC / mean_fd"] == "0.1"
    combined = measure(client, "Functional QC")
    assert combined["rows"][0]["values"]["mean_fd"] == "0.1"
    assert combined["rows"][0]["values"]["Metadata / mean_fd"] == "10"
    assert combined["match_summary"]["incomplete"] == 1
    incomplete = next(r for r in combined["rows"] if r["match_status"] == "Incomplete key")
    assert not incomplete["cases"] and not incomplete["values"]["mean_fd"]


@pytest.mark.parametrize(("joined", "legacy"), [(False, False), (True, False), (False, True)])
def test_inherited_missing_markers_follow_source_rows_not_run_counts(tmp_path, joined, legacy):
    (tmp_path / "participants.csv").write_text(
        "id,score,site\n001,failed,1\n002,102,East\n003,88,West\n004,NaN,NA\n"
        "005,N/A,NA\n006,,North\n007,145,South\n")
    source = {"file":"participants.csv", "subject_column":"id"}
    metadata = source if legacy else {"Participants":source}
    if joined:
        metadata["Runs"] = {"file":"runs.csv", "subject_column":"id", "run_column":"run"}
    task = {"images":{"scan":{"name":"Raw", "path":"{subject}/{run}.nii"}},
            "metrics":{"Signal":{"type":"image", "image":"scan"}}}
    config = tmp_path / "workspace.yaml"
    config.write_text(yaml.safe_dump({"tasks":{"MRI":task}, "metadata":metadata}))
    runs = []
    for i in range(1, 8):
        runs.append((f"{i:03}", "1"))
    for count in (1, 6):
        runs.extend(("001", str(i)) for i in range(2, count+1))
        for subject, run in runs:
            save(tmp_path / subject / f"{run}.nii", np.ones((3, 3, 3)))
        (tmp_path / "runs.csv").write_text("id,run,score\n" + "".join(f"{a},{b},1\n" for a,b in runs))
        client = open_workspace(tmp_path, config)
        name = client.get("/api/workspace").json["generated_metric_tables"]["MRI"]
        views = [table(client, name)] if joined else []
        views.append(measure(client, name))
        views.append(table(open_workspace(tmp_path, config), name))
        for view in views:
            schema = {col["name"]:col for col in view["fields"]}
            score = next(k for k in schema if k.endswith("score") and (not joined or k != "score"))
            assert schema[score].get("numeric_markers") is True
            assert not schema["site"].get("numeric_markers")
            assert [row["cases"][0]["subject"] for row in view["rows"]
                    if row["values"][score] in ("NaN", "N/A", "")] == ["004", "005", "006"]
            assert [row["cases"][0]["subject"] for row in view["rows"]
                    if row["values"]["site"] == "NA"] == ["004", "005"]


@pytest.mark.parametrize("order", [("Cohort", "Runs"), ("Runs", "Cohort")])
def test_joined_metric_export_and_provenance_use_one_source_map(tmp_path, order):
    for subject in ("P01", "P02"):
        save(tmp_path / f"{subject}/1.nii", np.ones((2, 2, 2)))
    (tmp_path / "people.csv").write_text("id,motion\nP01,0.1\nP02,0.9\n")
    (tmp_path / "runs.csv").write_text("id,run,motion\nP01,1,0.9\nP02,1,0.1\n")
    tables = {"Cohort":{"file":"people.csv", "subject_column":"id"},
              "Runs":{"file":"runs.csv", "subject_column":"id", "run_column":"run"}}
    config = tmp_path / "workspace.yaml"
    task = {"images":{"scan":{"name":"Raw", "path":"{subject}/{run}.nii"}},
            "metrics":{"Signal":{"type":"image", "image":"scan"}}}
    config.write_text(yaml.safe_dump({"tasks":{"MRI":task}, "metadata":{k:tables[k] for k in order}}, sort_keys=False))
    client = open_workspace(tmp_path, config)
    measured = measure(client, "Runs")
    rows = export(client, "Runs")
    manifest = client.get("/api/metrics/provenance.json", query_string={"task":"Runs"}).json
    for chart, csv_row, record in zip(measured["rows"], rows, manifest["rows"], strict=True):
        assert chart["case_id"] == csv_row["case_id"] == record["case_id"]
        assert record["values"]["motion"] == csv_row["motion"] == chart["values"]["motion"]
        assert chart["values"].items() <= record["values"].items()
    motions = {definition["source"]:key for key, definition in manifest["field_sources"].items()
               if definition["column"] == "motion"}
    assert set(motions) == {"Cohort", "Runs"}
    assert motions["Runs"] == "motion"
    assert [row[motions["Cohort"]] for row in rows] == ["0.1", "0.9"]


def test_table_bookmark_tracks_the_identifier_mapping_even_in_one_file(tmp_path):
    config = create_workspace(tmp_path)
    people = tmp_path / "participants.csv"
    people.write_text("participant_id,other_id,age\n001,010,31\n010,001,42\n")
    original = table(open_workspace(tmp_path, config), "Participants")
    config.write_text(config.read_text().replace("subject_column: participant_id", "subject_column: other_id", 1))
    remapped = table(open_workspace(tmp_path, config), "Participants")
    assert remapped["table_key"] != original["table_key"]


def test_generated_bookmark_tracks_the_input_pattern_not_the_display_label(tmp_path):
    config = create_workspace(tmp_path)
    original = measure(open_workspace(tmp_path, config), "Anatomy")
    config.write_text(config.read_text().replace("name: Brain mask", "name: Extracted brain"))
    assert measure(open_workspace(tmp_path, config), "Anatomy")["table_key"] == original["table_key"]
    for mask in tmp_path.glob("*/*/anat/*/mask.nii.gz"):
        mask.with_name("processed.nii.gz").write_bytes(mask.read_bytes())
    config.write_text(config.read_text().replace("/mask.nii.gz", "/processed.nii.gz"))
    changed = measure(open_workspace(tmp_path, config), "Anatomy")
    assert changed["table_key"] != original["table_key"]
