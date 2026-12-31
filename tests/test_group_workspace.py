import csv
import io
import json
import os
import sqlite3

import nibabel as nib
import numpy as np
import pytest
from PIL import Image

from voxelqc.catalog import digest, version
from voxelqc.group_table import GroupTable
from voxelqc.group_workspace import observation_keys
from voxelqc.server import create_app, review_source
from review_client import put_current_review


def client_for(path, root=None):
    return create_app(path, root, path.parent / "state", path.parent / "cache").test_client()


def write_rows(path, rows):
    with path.open("w", newline="") as stream:
        csv.writer(stream).writerows(rows)


def test_stale_links_render_the_api_explanation_with_one_full_stop(tmp_path):
    Image.new("L", (2, 2)).save(tmp_path / "scan.png")
    path = tmp_path / "observations.csv"
    write_rows(path, [["subject", "image"], ["001", "scan.png"]])
    client = client_for(path)
    case = client.get("/api/group/table").json["rows"][0]["case_id"]
    for query in ({"case":case, "workspace_instance":"old"},
                  {"case":case, "review_queue":"saved", "queue_revision":"old"},
                  {"case":"missing"}):
        api = client.get("/", query_string=query)
        page = client.get("/", query_string=query, headers={"Accept":"text/html"})
        assert api.status_code == page.status_code == 404
        message = api.json["error"].removesuffix(".")
        assert f"<p>{message}.</p>" in page.text


@pytest.mark.parametrize("headers", [("subject", "Subject"), ("observation_id", "Observation_ID")])
def test_standalone_rejects_ambiguous_identity_headers(tmp_path, headers):
    Image.new("RGB", (3, 3)).save(tmp_path / "scan.png")
    config = tmp_path / "scores.csv"
    write_rows(config, [[*headers, "image"], ["A", "B", "scan.png"]])
    with pytest.raises(ValueError, match="Ambiguous identity columns"):
        client_for(config)


@pytest.mark.parametrize("column", ["MRN", "scan_index", "image_index", "anonymous", "participant_id", "subject"])
def test_standalone_review_follows_the_displayed_identifier_not_the_score(tmp_path, column):
    Image.new("L", (2, 2)).save(tmp_path / "shared.png")
    path = tmp_path / "observations.csv"

    def open_table(identifier, score):
        write_rows(path, [[column, "image", "score", "thermal_index"], [identifier, "shared.png", score, score]])
        client = client_for(path)
        table = client.get("/api/group/table").json
        return client, table["rows"][0]

    first, row = open_table("001", "3.2")
    original = row["case_id"]
    assert put_current_review(first, "/api/review/" + original, json={"status": "Passed"}).status_code == 200
    unchanged, rescored = open_table("001", "5.0")
    assert (rescored["case_id"], rescored["row_key"]) == (original, row["row_key"])
    assert unchanged.get("/api/workspace").json["reviews"][original]["status"] == "Passed"
    fresh, changed = open_table("002", "5.0")
    assert changed["case_id"] != original and changed["row_key"] != row["row_key"]
    assert fresh.get("/?case=" + original).status_code == 404
    assert fresh.get("/api/workspace").json["reviews"] == {}
    table = fresh.get("/api/group/table").json
    assert table["review_history_available"]
    query = {key: table[key] for key in ("table_key", "table_revision")}
    assert fresh.get("/api/group/queue", query_string={**query, "reviews":"1"}).json["reviews"] == {}
    record, = csv.DictReader(io.StringIO(fresh.get("/api/export.csv").text))
    assert (record["subject"], record["status"]) == ("002", "Unreviewed")
    old, = csv.DictReader(io.StringIO(fresh.get("/api/review-history.csv").text))
    assert (old["case_id"], old["subject"], old["status"]) == (original, "001", "Passed")


def test_legacy_review_missing_the_original_mrn_is_archived_without_guessing(tmp_path):
    Image.new("L", (2, 2)).save(tmp_path / "shared.png")
    path = tmp_path / "observations.csv"
    write_rows(path, [["MRN", "image", "score"], ["002", "shared.png", "4.3"]])
    client = client_for(path)
    row, = client.get("/api/group/table").json["rows"]
    review = client.get("/api/review/" + row["case_id"] + "/context").json
    namespace = digest((str(path), str(tmp_path)))
    # The older hash identified the image alone, omitting the displayed MRN.
    previous = digest(("observation", {}, {"image":"shared.png"}))[:24]
    old = digest(("Review images", previous))[:24]
    with sqlite3.connect(tmp_path / "state/reviews.sqlite") as con:
        con.execute("INSERT INTO review_versions VALUES(?,?,?,?)", (namespace, old, review["revision"],
                    json.dumps(dict(status="Passed", reason="", notes="Prior review"))))
    reopened = client_for(path)
    assert reopened.get("/api/workspace").json["reviews"] == {}
    assert reopened.get("/?case=" + old).status_code == 404
    assert reopened.get("/api/group/table").json["review_history_available"]
    history, = csv.DictReader(io.StringIO(reopened.get("/api/review-history.csv").text))
    assert (history["case_id"], history["subject"], history["notes"]) == (old, "", "Prior review")


@pytest.mark.parametrize("with_subject", [False, True])
def test_standalone_scan_identity_survives_integer_motion_index(tmp_path, with_subject):
    Image.new("L", (2, 2)).save(tmp_path / "scan.png")
    path = tmp_path / "observations.csv"
    ids = {"subject": "P", "session": "A"} if with_subject else {}

    def current(scan, motion):
        write_rows(path, [[*ids, "motion_index", "scan_index", "image"],
                          [*ids.values(), motion, scan, "scan.png"]])
        client = client_for(path)
        return client, client.get("/api/group/table").json["rows"][0]

    client, row = current("001", "3.2")
    url = "/api/review/" + row["case_id"]
    assert put_current_review(client, url, json={"status": "Passed"}).status_code == 200
    for score in ("5.0", "6"):
        rescored, same = current("001", score)
        assert (same["case_id"], same["row_key"]) == (row["case_id"], row["row_key"])
        assert rescored.get("/api/workspace").json["reviews"][row["case_id"]]["status"] == "Passed"
    replaced, other = current("002", "6")
    assert other["case_id"] != row["case_id"] and other["row_key"] != row["row_key"]
    assert replaced.get("/api/workspace").json["reviews"] == {}


def test_inferred_padded_ids_outrank_integer_index_measurements(tmp_path):
    Image.new("L", (2, 2)).save(tmp_path / "scan.png")
    path = tmp_path / "observations.csv"

    def current(score, *ids):
        write_rows(path, [["motion_index", "anonymous", "image"],
                          *[[score, identity, "scan.png"] for identity in ids]])
        client = client_for(path)
        table = client.get("/api/group/table").json
        assert table["fields"][0]["kind"] == "metric"
        return client, [row["case_id"] for row in table["rows"]]

    first, (one, two) = current("3.2", "001", "002")
    assert put_current_review(first, "/api/review/" + one, json={"status": "Passed"}).status_code == 200
    reopened, cases = current("5.0", "002", "001")
    assert cases == [two, one]
    rows = csv.DictReader(io.StringIO(reopened.get("/api/export.csv").text))
    assert {r["subject"]: r["status"] for r in rows} == {"001": "Passed", "002": "Unreviewed"}
    replaced, cases = current("5.0", "002", "003")
    assert cases[0] == two and cases[1] != one
    assert replaced.get("/api/workspace").json["reviews"] == {}


@pytest.mark.parametrize(("columns", "expected"), [
    ({"local_index": "24"}, "24"),
    ({"local_index": "24", "anonymous": "007", "patient_id": "58"}, "58"),
])
def test_standalone_named_id_and_sole_integer_index(tmp_path, columns, expected):
    Image.new("L", (2, 2)).save(tmp_path / "scan.png")
    path = tmp_path / "observations.csv"
    write_rows(path, [[*columns, "score", "image"], [*columns.values(), "3.2", "scan.png"]])
    record, = csv.DictReader(io.StringIO(client_for(path).get("/api/export.csv").text))
    assert record["subject"] == expected


def test_explicit_observation_cannot_hide_a_changed_scan_index(tmp_path):
    Image.new("L", (2, 2)).save(tmp_path / "scan.png")
    table = tmp_path / "observations.csv"

    def current(index, score):
        write_rows(table, [["observation_id", "subject", "scan_index", "score", "image"],
                           ["obs", "001", index, score, "scan.png"]])
        return client_for(table).get("/api/group/table").json["rows"][0]["case_id"]

    original = current("01", "007")
    assert current("01", "3.3") == original
    assert current("02", "3.3") != original


def test_review_queue_rejects_a_changed_table_after_restart(tmp_path):
    Image.new("RGB", (3, 3)).save(tmp_path / "scan.png")
    config = tmp_path / "scores.csv"
    fields = ["observation_id", "score", "image"]
    write_rows(config, [fields, ["first", 1, "scan.png"]])
    original = client_for(config)
    table = original.get("/api/group/table").json
    params = {key: table[key] for key in ("workspace_key", "table_key", "table_revision")}
    assert original.get("/api/group/queue", query_string=params).status_code == 200
    case = table["rows"][0]["case_id"]
    review = "/api/review/" + case
    revision = original.get(review + "/context").json["revision"]
    queue = {"case": case, "review_queue": "example", "queue_revision": table["table_revision"],
             "workspace_key": table["workspace_key"]}
    assert original.get("/", query_string=queue).status_code == 200
    write_rows(config, [fields, ["first", 21, "scan.png"]])
    queued_pass = {"status": "Passed", "review_revision": revision, "queue_revision": table["table_revision"]}
    assert original.put(review, json=queued_pass).status_code == 409
    restarted = client_for(config)
    changed = restarted.get("/api/group/table").json
    assert changed["table_key"] == table["table_key"]
    assert changed["rows"][0]["case_id"] == case
    assert restarted.get("/", query_string=queue).status_code == 404
    assert restarted.put(review, json=queued_pass).status_code == 409
    for mode in ({}, {"reviews": "1"}):
        rejected = restarted.get("/api/group/queue", query_string={**params, **mode})
        assert rejected.status_code == 409
        assert "data table changed" in rejected.json["error"]
    assert restarted.get("/api/group/queue", query_string={**params, "table_revision": changed["table_revision"]}).status_code == 200


def test_csv_opens_exact_assets_and_keeps_rows_without_images(tmp_path):
    root = tmp_path / "assets"
    root.mkdir()
    for name in ("one space.jpg", "two.jpg"):
        Image.new("RGB", (4, 4), color="red").save(root / name)
    volume = nib.Nifti1Image(np.ones((6, 6, 6), dtype=np.float32), np.eye(4))
    nib.save(volume, root / "scan.nii.gz")
    (root / "escape.jpg").symlink_to(tmp_path / "outside.jpg")
    Image.new("RGB", (2, 2)).save(tmp_path / "outside.jpg")
    table = tmp_path / "scores.csv"
    header = ["participant_id", "variant", "score", "x", "picture", "scan"]
    data = [
        ["001", "a", 3, 8, "one space.jpg", "scan.nii.gz"],
        ["001", "b", 9, 2, "two.jpg", ""],
        ["002", "a", 8, 2, "absent.jpg", ""],
        ["003", "c", 9, 7, "escape.jpg", ""],
        ["004", "a", "", 4, "../outside.jpg", ""],
    ]
    write_rows(table, [header, *data])
    client = client_for(table, root)
    assert b'group.js' in client.get("/").data
    group = client.get("/api/group/table").get_json()
    assert group["source_file"] == str(table) and group["config_file"] is None
    assert [f["name"] for f in group["fields"]] == header
    rows = group["rows"]
    assert len(rows) == 5
    assert all(r["case_id"] is None and r["preview"] is None for r in rows[2:])
    first, second = rows[:2]
    assert first["case_id"] != second["case_id"]
    # The primary volume link remains available, but the figure has its own
    # decision and must be eligible for the same row's review queue.
    primary, figure = first["cases"]
    assert (primary["task"], primary["id"]) == ("Volume · scan", first["case_id"])
    assert figure["task"] == "Review images" and figure["id"] != second["case_id"]
    assert [case["id"] for case in second["cases"]] == [second["case_id"]]
    assert not any(row["cases"] for row in rows[2:])
    context = "/api/review/" + figure["id"] + "/context"
    revision = {"queue_revision": group["table_revision"]}
    assert client.get(context, query_string=revision).status_code == 200
    assert client.get(first["preview"]).data == (root / "one space.jpg").read_bytes()
    assert client.get("/api/geometry/" + first["case_id"]).json["headers"]["underlay"]["shape"] == [6, 6, 6]
    assert b'app.js' in client.get("/?case=" + second["case_id"]).data
    assert client.get("/?case=obsolete").status_code == 404
    assert put_current_review(client, "/api/review/" + second["case_id"], json={"status": "Passed"}).status_code == 200
    export = list(csv.DictReader(io.StringIO(client.get("/api/export.csv").get_data(as_text=True))))
    passed, = [record for record in export if record["status"] == "Passed"]
    assert (passed["table_row"], passed["case_id"], passed["source_table"]) == ("2", second["case_id"], table.name)
    Image.new("RGB", (6, 6), color="blue").save(root / "one space.jpg")
    assert client.get(context, query_string=revision).status_code == 409
    assert client.get("/api/group/table").json["table_revision"] != group["table_revision"]
    # A changed measurement and reordered input keep reviews attached to unique resources.
    data[1][2] = 10
    write_rows(table, [header, *reversed(data)])
    restarted = client_for(table, root)
    assert restarted.get("/api/group/table").json["rows"][-2]["case_id"] == second["case_id"]
    assert restarted.get("/api/workspace").json["reviews"][second["case_id"]]["status"] == "Passed"


def test_standalone_preserves_literal_paths_and_distinct_whitespace_observation_ids(tmp_path):
    red, blue = tmp_path / "image.png", tmp_path / " image.png"
    Image.new("RGB", (4, 4), "red").save(red)
    Image.new("RGB", (4, 4), "blue").save(blue)
    config = tmp_path / "scores.csv"
    header = ["observation_id", "participant_id", "image", "score"]
    first, second = ["obs", "001", red.name, "1"], ["obs ", "002", blue.name, "2"]
    write_rows(config, [header, first, second])
    client = client_for(config)
    rows = client.get("/api/group/table").json["rows"]
    assert all(row["case_id"] for row in rows)
    assert rows[0]["case_id"] != rows[1]["case_id"]
    assert client.get(rows[0]["preview"]).data == red.read_bytes()
    assert client.get(rows[1]["preview"]).data == blue.read_bytes()

    # Simulate a decision from a build which resolved the leading-space path to red.
    old_anchor = observation_keys(GroupTable(config), root=tmp_path, legacy_whitespace=True)[0][1]
    old_case = digest(("Review images", old_anchor[:24]))[:24]
    assert old_case != rows[1]["case_id"]
    revision = review_source({"kind":"figure", "scope":"case", "options":{}}, {"figure_1":red})
    with sqlite3.connect(tmp_path / "state/reviews.sqlite") as con:
        con.execute("INSERT INTO review_versions VALUES(?,?,?,?)", (
            digest((str(config), str(tmp_path))), old_case, revision,
            json.dumps({"status":"Passed", "reason":"", "notes":"Old red image"})))
    reopened = client_for(config)
    assert reopened.get("/api/workspace").json["reviews"] == {}
    assert reopened.get("/?case=" + old_case).status_code == 404
    assert "Old red image" in reopened.get("/api/review-history.csv").text
    assert put_current_review(reopened, "/api/review/" + rows[1]["case_id"], json={"status":"Flagged"}).status_code == 200
    second[-1] = "3"
    write_rows(config, [header, second, first])
    reopened = client_for(config)
    assert reopened.get("/api/group/table").json["rows"][0]["case_id"] == rows[1]["case_id"]
    assert reopened.get("/api/workspace").json["reviews"][rows[1]["case_id"]]["status"] == "Flagged"


def test_workspace_metadata_flags_and_group_links_preserve_exact_identifier_whitespace(tmp_path):
    keys = [("Study X", "Visit A", "01"), ("Study X ", "Visit A", "01"),
            ("Study X", "Visit A ", "01"), ("Study X", "Visit A", "01 ")]
    # Keep whitespace inside the ID without ending a Windows folder in a space.
    for subject, session, run in keys:
        scan = tmp_path / f"{subject}_id" / f"{session}_visit" / f"{run}_run" / "scan.nii"
        scan.parent.mkdir(parents=True, exist_ok=True)
        nib.save(nib.Nifti1Image(np.ones((3, 3, 3)), np.eye(4)), scan)
    metadata = ["subject", "session", "run", "score"]
    write_rows(tmp_path / "qc.csv", [metadata, *([*key, i + 10] for i, key in enumerate(keys))])
    write_rows(tmp_path / "flags.csv", [["subject", "session", "run", "reason"], [*keys[-1], "Motion"]])
    config = tmp_path / "review.yaml"
    config.write_text('''metadata:
  file: qc.csv
  subject_column: subject
  session_column: session
  run_column: run
tasks:
  Review:
    images:
      scan: {name: Scan, path: "{subject}_id/{session}_visit/{run}_run/scan.nii"}
    flag_list: flags.csv
''')
    client = client_for(config)
    workspace = client.get("/api/workspace").json
    cases = {tuple(case["key"]):case for case in workspace["tasks"][0]["cases"]}
    assert len(cases) == len(keys)
    assert {key:case["meta"]["score"] for key, case in cases.items()} == {key:str(i + 10) for i, key in enumerate(keys)}
    assert set(workspace["pipeline_flags"]) == {cases[keys[-1]]["id"]}
    table = client.get("/api/group/table?task=Review").json
    assert [row["case_id"] for row in table["rows"]] == [cases[key]["id"] for key in keys]


def test_legacy_shared_table_preserves_each_task_and_respects_single_task_presets(tmp_path):
    for path in ("raw/001.png", "raw/002.png", "mask/001.png", "other/002.png"):
        image = tmp_path / path
        image.parent.mkdir(exist_ok=True)
        Image.new("L", (2, 2)).save(image)
    write_rows(tmp_path / "scores.csv", [["sid", "different", "score"], ["001", "002", "2.2"],
                                        ["002", "001", "3.7"], ["003", "003", "4.1"]])
    config = tmp_path / "review.yaml"
    config.write_text('''tasks:
  Raw MRI:
    figures: [{path: "raw/{subject}.png"}]
    metadata: {file: scores.csv, subject_column: sid}
  Brain Mask:
    figures: [{path: "mask/{subject}.png"}]
    metadata: {file: scores.csv, subject_column: sid}
  Other:
    figures: [{path: "other/{subject}.png"}]
    metadata: {file: scores.csv, subject_column: different}
''')
    client = client_for(config)
    model = client.get("/api/workspace").json
    assert model["group_table_for_task"] == {name:name for name in ("Raw MRI", "Brain Mask", "Other")}
    masks = client.get("/api/group/table?task=Brain+Mask").json
    assert masks["active_table"] == "Brain Mask" and masks["table_choices"] == ["Raw MRI", "Brain Mask", "Other"]
    both, raw, missing = masks["rows"]
    assert [c["task"] for c in both["cases"]] == ["Raw MRI", "Brain Mask"]
    assert both["case_id"] is None and raw["case_id"] is None
    assert [c["task"] for c in raw["cases"]] == ["Raw MRI"] and not missing["cases"]
    raw_table = client.get("/api/group/table?task=Raw+MRI").json
    assert raw_table["rows"][1]["case_id"] == raw["cases"][0]["id"]
    queue = {"queue_task":"Brain Mask", "queue_revision":masks["table_revision"]}
    for case in both["cases"]:
        assert client.get("/api/review/" + case["id"] + "/context", query_string=queue).status_code == 200
    other = client.get("/api/group/table?task=Other").json["rows"][0]["case_id"]
    assert client.get("/api/review/" + other + "/context", query_string=queue).status_code == 409
    Image.new("L", (3, 3)).save(tmp_path / "mask/001.png")
    assert client.get("/api/review/" + both["cases"][1]["id"] + "/context", query_string=queue).status_code == 409
    assert client.get("/api/group/table?task=Brain+Mask").json["table_revision"] != masks["table_revision"]

    with config.open("a") as out:
        out.write("group_qc:\n  Raw measurements: {case_task: Raw MRI}\n")
    client = client_for(config)
    mapping = client.get("/api/workspace").json["group_table_for_task"]
    assert mapping["Raw MRI"] == "Raw measurements" and mapping["Brain Mask"] == "Brain Mask"
    scoped = client.get("/api/group/table?task=Raw+measurements").json
    assert scoped["rows"][0]["case_id"] == both["cases"][0]["id"]
    assert "cases" not in scoped["rows"][0]
    assert client.get("/api/group/table?task=Raw+MRI").json["rows"] == scoped["rows"]


def test_named_group_tables_inherit_or_override_scan_metadata(tmp_path):
    for path in ("a/day/01.png", "a/day/02.png", "a.png"):
        image = tmp_path / path
        image.parent.mkdir(parents=True, exist_ok=True)
        Image.new("L", (2, 2)).save(image)
    write_rows(tmp_path / "overall.csv", [["participant", "rating"], ["a", "8"]])
    write_rows(tmp_path / "runs.csv", [
        ["participant", "visit", "volume", "snr", "motion"],
        ["a", "day", "01", 10, 0.55], ["a", "day", "02", 13, 0.8], ["b", "day", "01", 12, 0.4],
    ])
    write_rows(tmp_path / "selected.csv", [
        ["id", "visit", "run", "score", "method", "mean_signal"],
        ["a", "day", "02", 4, "method A", "0,25"],
        ["b", "day", "03", "", "method B", "Failed"],
    ])
    config = tmp_path / "workspace.yaml"
    config.write_text('''metadata:
  file: overall.csv
  subject_column: participant
tasks:
  Runs:
    figures:
      - path: "{subject}/{session}/{run}.png"
    metadata:
      file: runs.csv
      subject_column: participant
      session_column: visit
      run_column: volume
  Overview:
    figures:
      - path: "{subject}.png"
group_qc:
  Run measurements:
    case_task: Runs
  Overall measurements:
    case_task: Overview
  Selected measurements:
    case_task: Runs
    metadata: {file: selected.csv, subject_column: id, session_column: visit, run_column: run}
    plots:
      - {column: score, name: Reviewer score}
      - {column: mean_signal, name: Mean signal}
    group_by: method
''')
    client = client_for(config)
    model = client.get("/api/workspace").json
    tasks = {task["name"]: task for task in model["tasks"]}
    first, second = tasks["Runs"]["cases"]
    overall, = tasks["Overview"]["cases"]

    def table(name):
        return client.get("/api/group/table", query_string={"task": name}).json

    runs = table("Run measurements")
    assert runs["source_file"] == str(tmp_path / "runs.csv")
    assert [row["case_id"] for row in runs["rows"]] == [first["id"], second["id"], None]
    assert runs["defaults"]["metrics"] == []
    assert {"snr", "motion"} <= set(runs["numeric_fields"])
    assert runs["table_choices"] == ["Run measurements", "Overall measurements", "Selected measurements"]
    assert table("Overall measurements")["rows"][0]["case_id"] == overall["id"]
    selected = table("Selected measurements")
    assert selected["rows"][0]["case_id"] == second["id"]
    assert selected["comma_decimal_fields"] == ["mean_signal"]
    assert selected["defaults"] == {
        "metrics": ["score", "mean_signal"],
        "metric_labels": {"score": "Reviewer score", "mean_signal": "Mean signal"},
        "group_by": "method",
    }


def test_workspace_group_includes_unmatched_and_ambiguous_rows(tmp_path):
    table = tmp_path / "qc.csv"
    header = ["barcode", "batch", "measure", "second"]
    write_rows(table, [header, ["a", "10", 1, 8], ["b", "10", 4, 2], ["b", "20", 3, 1],
                       ["c", "10", 9, 3], ["d", "20", 2, 7]])
    for name in ("a", "b", "c"):
        Image.new("L", (2, 2)).save(tmp_path / f"{name}.png")
    config = tmp_path / "workspace.yaml"
    config.write_text('''tasks:
  Review:
    figures:
      - path: "{subject}.png"
  Measurements:
    scope: cohort
    case_task: Review
    metadata:
      file: qc.csv
      subject_column: barcode
    plots:
      - column: measure
        name: Reviewer score
        unit: points
        description: Score assigned during visual review.
    group_by: batch
''')
    client = client_for(config)
    redirect = client.get("/group?mode=pca&metric=measure&metric=second")
    assert redirect.status_code == 302
    assert redirect.location == "/group?mode=pca&metric=measure&metric=second&task=Measurements"
    p = client.get("/api/group/table?task=Measurements").json
    assert p["source_file"] == str(table) and p["config_file"] == str(config)
    assert p["fields"][0] == {"name": "barcode", "kind": "identifier"}
    assert p["defaults"] == {
        "metrics": ["measure"], "metric_labels": {"measure": "Reviewer score"}, "group_by": "batch",
        "metric_help": {"measure": {"unit": "points", "description": "Score assigned during visual review."}},
    }
    assert [r["case_id"] is not None for r in p["rows"]] == [True, False, False, True, False]
    result = client.get("/api/group/pca?task=Measurements&column=measure&column=second").json
    assert [p["row"] for p in result["points"]] == list(range(5))
    assert client.get("/api/group/pca?task=Measurements&column=missing").status_code == 400
    assert client.get("/api/group/table?task=unknown").status_code == 404


def test_table_without_ids_or_images_needs_no_workspace(tmp_path):
    table = tmp_path / "stats.TSV"
    table.write_text("measurement A\tmeasurement B\n1\t9\n2\t4\n3\t7\n")
    client = client_for(table)
    group = client.get("/api/group/table").json
    assert group["numeric_fields"] == ["measurement A", "measurement B"]
    assert all(row["case_id"] is None for row in group["rows"])
    assert client.get("/api/group/pca?column=measurement+A&column=measurement+B").status_code == 200

def test_group_address_returns_to_case_workspace_when_no_table_exists(tmp_path):
    config = tmp_path / "scans.yaml"
    config.write_text('tasks:\n  Images:\n    figures:\n      - path: "{subject}.png"\n')
    client = client_for(config)
    response = client.get("/group")
    assert response.status_code == 302
    assert response.location == "/"


def review_cases(client):
    return {row["values"]["pipeline"]: row
            for row in client.get("/api/group/table").json["rows"]}


def test_standalone_review_and_bookmark_survive_append_sort_and_score_edit(tmp_path):
    Image.new("L", (2, 2)).save(tmp_path / "shared.png")
    table = tmp_path / "scores.csv"
    header = ["participant_id", "pipeline", "score", "image"]
    alpha = ["001", "alpha", "007", "shared.png"]
    beta = ["001", "beta", 6.2, "shared.png"]
    write_rows(table, [header, alpha])
    client = client_for(table)
    original = review_cases(client)["alpha"]
    assert put_current_review(client, "/api/review/" + original["case_id"], json={"status": "Passed"}).status_code == 200

    alpha[2] = 4.2
    write_rows(table, [header, beta, alpha])
    restarted = client_for(table)
    rows = review_cases(restarted)
    assert rows["alpha"]["case_id"] == original["case_id"]
    assert rows["alpha"]["row_key"] == original["row_key"]
    assert rows["beta"]["case_id"] not in (None, original["case_id"])
    records = restarted.get("/api/workspace").json["reviews"]
    assert records[original["case_id"]]["status"] == "Passed"
    assert rows["beta"]["case_id"] not in records


def test_figure_review_survives_another_observation_adding_a_path_column(tmp_path):
    for name in ("a", "b", "c"):
        Image.new("L", (3, 3)).save(tmp_path / f"{name}.png")
    table = tmp_path / "scores.csv"
    header = ["observation_id", "subject", "optional", "axial", "sagittal"]
    alpha = ["A", "001", "", "a.png", "c.png"]
    beta = ["B", "002", "b.png", "", ""]
    write_rows(table, [header, alpha])
    client = client_for(table)
    row, = client.get("/api/group/table").json["rows"]
    url = "/api/review/" + row["case_id"]
    revision = client.get(url + "/context").json["revision"]
    passed = dict(status="Passed", review_revision=revision, operation_id="lost-reply")
    assert client.put(url, json=passed).status_code == 200

    write_rows(table, [header, alpha, beta])
    reopened = client_for(table)
    context = reopened.get(url + "/context").json
    assert context["revision"] == revision
    assert context["record"]["status"] == "Passed" and not context["previous"]
    assert reopened.put(url, json=passed).status_code == 200
    exported = csv.DictReader(io.StringIO(reopened.get("/api/export.csv").text))
    assert [(r["subject"], r["status"]) for r in exported] == [("001", "Passed"), ("002", "Unreviewed")]

    Image.new("L", (3, 3), 1).save(tmp_path / "c.png")
    assert reopened.put(url, json=passed).status_code == 409
    assert reopened.get(url + "/context").json["record"] is None
    history, = csv.DictReader(io.StringIO(reopened.get("/api/review-history.csv").text))
    assert (history["subject"], history["status"]) == ("001", "Passed")


def test_sparse_table_figure_upgrade_requires_the_original_inputs(tmp_path):
    for name in ("a", "b", "c"):
        Image.new("L", (3, 3)).save(tmp_path / f"{name}.png")
    table = tmp_path / "scores.csv"
    header = ["observation_id", "optional", "axial"]
    alpha, beta, other = ["A", "", "a.png"], ["B", "", "b.png"], ["C", "c.png", ""]
    write_rows(table, [header, alpha, beta, other])
    first = client_for(table)
    rows = first.get("/api/group/table").json["rows"]
    # Earlier versions used the column index among all table-wide paths.
    namespace = digest((str(table), str(tmp_path)))
    with sqlite3.connect(tmp_path / "state/reviews.sqlite") as con:
        catalog = first.application.extensions["catalog"]
        old_manifest = digest(sorted((case, sorted(item["assets"].items()))
                                     for case, (_, item) in catalog.cases.items()))
        con.execute("UPDATE table_review_sources SET revision=? WHERE dataset=?", (old_manifest, namespace))
        for row, name in zip(rows, ("a.png", "b.png")):
            source = tmp_path / name
            # Simulate the old column numbering using this platform's file stamp.
            stamp = version(source)
            old = digest(("figure_2", [("figure_2", stamp)]))
            con.execute("INSERT INTO review_versions VALUES(?,?,?,?)", (namespace, row["case_id"], old,
                        json.dumps(dict(status="Flagged", reason="Other", notes=name))))
    Image.new("L", (3, 3), 1).save(tmp_path / "b.png")
    for data in ([alpha, beta, other], [beta, alpha]):
        write_rows(table, [header, *data])
        reopened = client_for(table)
        assert reopened.application.extensions["catalog"].review_generation > catalog.review_generation
        saved = reopened.get("/api/workspace").json["reviews"]
        assert saved == {rows[0]["case_id"]: dict(status="Flagged", reason="Other", notes="a.png")}
        history, = csv.DictReader(io.StringIO(reopened.get("/api/review-history.csv").text))
        assert history["notes"] == "b.png"


def test_sparse_upgrade_never_revives_a_conflicting_review_after_clear(tmp_path):
    image = tmp_path / "a.png"
    Image.new("L", (3, 3)).save(image)
    table = tmp_path / "scores.csv"
    header = ["observation_id", "optional", "axial"]
    alpha, beta = ["A", "", "a.png"], ["B", "a.png", ""]
    write_rows(table, [header, alpha, beta])
    first = client_for(table)
    case = first.get("/api/group/table").json["rows"][0]["case_id"]
    url = "/api/review/" + case
    namespace = digest((str(table), str(tmp_path)))
    with sqlite3.connect(tmp_path / "state/reviews.sqlite") as con:
        for role, status in (("figure_1", "Passed"), ("figure_2", "Flagged")):
            revision = review_source({"kind":"figure", "paths":{role:None}}, {role:image})
            con.execute("INSERT INTO review_versions VALUES(?,?,?,?)", (namespace, case, revision,
                        json.dumps(dict(status=status, reason="", notes=""))))
    client = client_for(table)
    assert client.get(url + "/context").json["record"]["status"] == "Flagged"
    assert put_current_review(client, url, json={"status":"Unreviewed"}).status_code == 200
    for data in ([alpha, beta], [alpha]):
        write_rows(table, [header, *data])
        reopened = client_for(table)
        assert reopened.get(url + "/context").json["record"] is None
        old, = csv.DictReader(io.StringIO(reopened.get("/api/review-history.csv").text))
        assert old["status"] == "Passed"


def test_unknown_legacy_figure_layout_cannot_displace_a_new_review(tmp_path):
    image = tmp_path / "a.png"
    Image.new("L", (3, 3)).save(image)
    table = tmp_path / "scores.csv"
    header = ["observation_id", "optional", "axial"]
    alpha, beta = ["A", "", "a.png"], ["B", "a.png", ""]
    write_rows(table, [header, alpha])
    first = client_for(table)
    case = first.get("/api/group/table").json["rows"][0]["case_id"]
    url = "/api/review/" + case
    namespace = digest((str(table), str(tmp_path)))
    with sqlite3.connect(tmp_path / "state/reviews.sqlite") as con:
        old = review_source({"kind":"figure", "paths":{"figure_2":None}}, {"figure_2":image})
        con.execute("INSERT INTO review_versions VALUES(?,?,?,?)", (namespace, case, old,
                    json.dumps(dict(status="Passed", reason="", notes=""))))
    client = client_for(table)
    assert client.get(url + "/context").json["record"] is None
    assert put_current_review(client, url, json={"status":"Flagged"}).status_code == 200
    write_rows(table, [header, alpha, beta])
    reopened = client_for(table)
    assert reopened.get(url + "/context").json["record"]["status"] == "Flagged"
    assert put_current_review(reopened, url, json={"status":"Unreviewed"}).status_code == 200
    assert client_for(table).get(url + "/context").json["record"] is None


def legacy_fixture(tmp_path, both=False):
    Image.new("L", (2, 2)).save(tmp_path / "shared.png")
    table = tmp_path / "scores.csv"
    header = ["participant_id", "pipeline", "score", "image"]
    alpha = ["001", "alpha", "3.1", "shared.png"]
    beta = ["001", "beta", "6.2", "shared.png"]
    write_rows(table, [header, alpha, *([beta] if both else [])])
    state = tmp_path / "state"
    state.mkdir()
    namespace = digest((str(table), str(tmp_path)))
    base = digest((("001", "", ""), {"image": "shared.png"}))
    legacy_id = digest(("Review images", base))[:24]
    with sqlite3.connect(state / "reviews.sqlite") as con:
        con.execute("""CREATE TABLE reviews (dataset TEXT, id TEXT, status TEXT,
                    reason TEXT, notes TEXT, PRIMARY KEY(dataset,id))""")
        con.execute("INSERT INTO reviews VALUES(?,?,?,?,?)",
                    (namespace, legacy_id, "Flagged", "Look again", "Original decision"))
        if both:
            salted = digest((digest((base, dict(zip(header, beta, strict=True)))), 1))
            beta_id = digest(("Review images", salted))[:24]
            con.execute("INSERT INTO reviews VALUES(?,?,?,?,?)",
                        (namespace, beta_id, "Passed", "", ""))
    return table, header, alpha, beta, legacy_id


def test_migrates_attributable_legacy_review_and_redirects_old_case_link(tmp_path):
    table, header, alpha, beta, old = legacy_fixture(tmp_path)
    client = client_for(table)
    current = review_cases(client)["alpha"]["case_id"]
    assert current != old
    assert client.get("/?case=" + old).location == "/?case=" + current
    assert current not in client.get("/api/workspace").json["reviews"]
    assert client.get("/api/review/" + current + "/context").json["previous"]
    assert "Unknown,Flagged,Look again,Original decision" in client.get("/api/review-history.csv").text

    alpha[2] = "4.2"
    write_rows(table, [header, beta, alpha])
    restarted = client_for(table)
    assert review_cases(restarted)["alpha"]["case_id"] == current
    assert current not in restarted.get("/api/workspace").json["reviews"]
    assert restarted.put("/api/review/" + current, json={"status": "Unreviewed"}).status_code == 200
    assert "Original decision" in client_for(table).get("/api/review-history.csv").text


def test_ambiguous_legacy_review_stays_held_when_a_row_is_removed(tmp_path):
    table, header, alpha, beta, old = legacy_fixture(tmp_path, both=True)
    client = client_for(table)
    rows = review_cases(client)
    records = client.get("/api/workspace").json["reviews"]
    assert rows["alpha"]["case_id"] not in records
    assert rows["beta"]["case_id"] not in records
    assert "Unknown,Passed" in client.get("/api/review-history.csv").text
    assert client.get("/?case=" + old).status_code == 404
    assert "1 saved table review" in client.get("/api/group/table").json["review_messages"][0]

    write_rows(table, [header, alpha])
    restarted = client_for(table)
    assert review_cases(restarted)["alpha"]["case_id"] not in restarted.get("/api/workspace").json["reviews"]
    assert restarted.get("/?case=" + old).status_code == 404
    with sqlite3.connect(tmp_path / "state/reviews.sqlite") as con:
        assert con.execute("SELECT notes FROM held_table_reviews WHERE id=?", (old,)).fetchone() == ("Original decision",)


def test_colliding_observation_ids_allow_plots_but_hold_existing_review(tmp_path):
    Image.new("L", (2, 2)).save(tmp_path / "shared.png")
    table = tmp_path / "scores.csv"
    header = ["observation_id", "pipeline", "score", "image"]
    alpha = ["first", "alpha", 3.1, "shared.png"]
    beta = ["first", "beta", 6.2, "shared.png"]
    write_rows(table, [header, alpha])
    client = client_for(table)
    first = review_cases(client)["alpha"]["case_id"]
    assert put_current_review(client, "/api/review/" + first, json={"status": "Passed"}).status_code == 200
    write_rows(table, [header, alpha, beta])
    collided = client_for(table)
    payload = collided.get("/api/group/table").json
    assert [row["case_id"] for row in payload["rows"]] == [None, None]
    assert all(row["preview"] and row["row_key"] for row in payload["rows"])
    assert "Add a unique observation_id" in payload["review_messages"][0]
    assert collided.get("/?case=" + first).status_code == 404

    write_rows(table, [header, beta])
    remaining = client_for(table)
    current = review_cases(remaining)["beta"]["case_id"]
    assert current != first
    assert remaining.get("/?case=" + first).status_code == 404
    assert current not in remaining.get("/api/workspace").json["reviews"]
    assert "1 saved table review" in remaining.get("/api/group/table").json["review_messages"][0]

    write_rows(table, [header, alpha])
    restored = client_for(table)
    assert review_cases(restored)["alpha"]["case_id"] == first
    assert restored.get("/api/workspace").json["reviews"][first]["status"] == "Passed"


def test_conflicting_legacy_decisions_are_held_without_overwrite(tmp_path):
    table, header, alpha, _, old = legacy_fixture(tmp_path)
    namespace = digest((str(table), str(tmp_path)))
    base = digest((("001", "", ""), {"image": "shared.png"}))
    snapshot = digest((base, dict(zip(header, alpha, strict=True))))
    alternate = digest(("Review images", digest((snapshot, 1))))[:24]
    with sqlite3.connect(tmp_path / "state/reviews.sqlite") as con:
        con.execute("INSERT INTO reviews VALUES(?,?,?,?,?)", (namespace, alternate, "Passed", "", ""))
    client = client_for(table)
    current = review_cases(client)["alpha"]["case_id"]
    assert current not in client.get("/api/workspace").json["reviews"]
    for legacy in (old, alternate):
        assert client.get("/?case=" + legacy).status_code == 404
    with sqlite3.connect(tmp_path / "state/reviews.sqlite") as con:
        assert con.execute("SELECT status FROM held_table_reviews ORDER BY status").fetchall() == [("Flagged",), ("Passed",)]
    assert client.put("/api/review/" + current, json={"status": "Flagged", "notes": "New review"}).status_code == 200
    assert client_for(table).get("/api/workspace").json["reviews"][current]["notes"] == "New review"


def test_reused_explicit_id_different_scan_does_not_inherit_review_or_bookmark(tmp_path):
    for filename in ("alpha.png", "beta.png"):
        Image.new("L", (2, 2)).save(tmp_path / filename)
    table = tmp_path / "scores.csv"
    header = ["observation_id", "participant_id", "pipeline", "score", "image"]
    write_rows(table, [header, ["first", "A", "base", 3.1, "alpha.png"]])
    original = client_for(table)
    first = review_cases(original)["base"]
    assert put_current_review(original, "/api/review/" + first["case_id"], json={"status": "Passed"}).status_code == 200

    write_rows(table, [header, ["first", "B", "base", 6.2, "beta.png"]])
    updated = client_for(table)
    second = review_cases(updated)["base"]
    assert second["row_key"] != first["row_key"]
    assert second["case_id"] not in updated.get("/api/workspace").json["reviews"]
    assert updated.get("/?case=" + first["case_id"]).status_code == 404
    log = updated.get("/api/group/table").json["review_messages"]
    assert "1 saved table review" in log[0]


@pytest.mark.parametrize("column", ["image", "scan"])
def test_equivalent_image_paths_preserve_case_and_bookmark(tmp_path, column):
    Image.new("L", (2, 2)).save(tmp_path / "scan.png")
    (tmp_path / "linked.png").symlink_to("scan.png")
    table = tmp_path / "scores.csv"
    header = ["participant_id", "pipeline", "score", column]
    write_rows(table, [header, ["A", "base", 3.1, "scan.png"]])
    client = client_for(table)
    row = review_cases(client)["base"]
    assert put_current_review(client, "/api/review/" + row["case_id"], json={"status": "Passed"}).status_code == 200
    for path in ("./scan.png", "linked.png", str(tmp_path / "scan.png")):
        write_rows(table, [header, ["A", "base", 6.2, path]])
        restarted = client_for(table)
        updated = review_cases(restarted)["base"]
        assert updated["case_id"] == row["case_id"]
        assert updated["row_key"] == row["row_key"]
        assert restarted.get("/api/workspace").json["reviews"][row["case_id"]]["status"] == "Passed"


def test_scan_path_upgrade_keeps_existing_review_and_protects_replacements(tmp_path):
    path = tmp_path / "s.nii"
    nib.save(nib.Nifti1Image(np.ones((3, 3, 3)), np.eye(4)), path)
    table = tmp_path / "scores.csv"
    table.write_text("observation_id,subject,scan\no1,001,./s.nii\n")
    client = client_for(table)
    old_key = digest(("observation_id", "o1", {"subject":"001", "scan":"./s.nii"}, {"scan":"s.nii"}))
    old_id = digest(("Volume · scan", old_key[:24]))[:24]
    case = client.get("/api/group/table").json["rows"][0]["case_id"]
    assert put_current_review(client, "/api/review/" + case, json={"status":"Passed"}).status_code == 200
    with sqlite3.connect(tmp_path / "state/reviews.sqlite") as con:
        for name in ("review_versions", "review_case_identities"):
            con.execute(f"UPDATE {name} SET id=? WHERE id=?", (old_id, case))
    reopened = client_for(table)
    assert reopened.get("/api/workspace").json["reviews"][case]["status"] == "Passed"
    table.write_text("observation_id,subject,scan\no1,001,s.nii\n")
    assert client_for(table).get("/api/workspace").json["reviews"][case]["status"] == "Passed"
    nib.save(nib.Nifti1Image(np.zeros((3, 3, 3)), np.eye(4)), path)
    replaced = client_for(table)
    assert not replaced.get("/api/workspace").json["reviews"]
    assert replaced.get(f"/api/review/{case}/context").json["previous"]


def test_scan_path_aliases_cannot_separate_duplicate_observations(tmp_path):
    nib.save(nib.Nifti1Image(np.ones((3, 3, 3)), np.eye(4)), tmp_path / "s.nii")
    table = tmp_path / "scores.csv"
    table.write_text("subject,scan,qc\n001,s.nii,1\n001,./s.nii,2\n")
    client = client_for(table)
    data = client.get("/api/group/table").json
    assert [row["case_id"] for row in data["rows"]] == [None, None]
    assert "share an observation identity" in data["review_messages"][0]


def test_former_scan_alias_collision_stays_retired_after_normalizing_path(tmp_path):
    Image.new("RGB", (4, 4)).save(tmp_path / "a.png")
    table = tmp_path / "scores.csv"
    table.write_text("subject,scan,score\n001,./a.png,1\n")
    client_for(table)
    old = digest(("observation", {"subject":"001", "scan":"./a.png"}, {"scan":"a.png"}))
    with sqlite3.connect(tmp_path / "state/reviews.sqlite") as con:
        con.execute("INSERT INTO table_review_collisions VALUES(?,?,?)",
                    (digest((str(table), str(tmp_path))), "observation", old))
    for path in ("./a.png", "a.png"):
        table.write_text(f"subject,scan,score\n001,{path},1\n")
        row, = client_for(table).get("/api/group/table").json["rows"]
        assert row["case_id"] is None


def test_stale_catalog_cannot_save_or_export_when_case_set_changes(tmp_path):
    Image.new("L", (2, 2)).save(tmp_path / "scan.png")
    table = tmp_path / "scores.csv"
    header = ["participant_id", "pipeline", "score", "image"]
    original = ["A", "base", 3.1, "scan.png"]
    write_rows(table, [header, original])
    first, same = client_for(table), client_for(table)
    row = review_cases(first)["base"]
    url = "/api/review/" + row["case_id"]
    assert put_current_review(first, url, json={"status": "Passed"}).status_code == 200
    assert same.get("/api/export.csv").status_code == 200

    duplicate = [*original]
    duplicate[2] = 6.2
    write_rows(table, [header, original, duplicate])
    collided = client_for(table)
    assert first.put(url, json={"status": "Flagged", "notes": "stale"}).status_code == 409
    assert same.get("/api/export.csv").status_code == 409
    assert review_cases(collided)["base"]["case_id"] is None

    write_rows(table, [header, duplicate])
    remaining = client_for(table)
    current = review_cases(remaining)["base"]
    assert first.put(url, json={"status": "Flagged", "notes": "stale again"}).status_code == 409
    assert current["case_id"] is None
    assert current["row_key"] != row["row_key"]
    assert remaining.get("/?case=" + row["case_id"]).status_code == 404
    messages = remaining.get("/api/group/table").json["review_messages"]
    assert any("previously shared" in text for text in messages)
    assert any("1 saved table review" in text for text in messages)

    write_rows(table, [["observation_id", *header], ["new-id", *duplicate]])
    identified = client_for(table)
    fresh_id = review_cases(identified)["base"]["case_id"]
    assert fresh_id != row["case_id"]
    assert identified.put("/api/review/" + fresh_id, json={"status": "Flagged", "notes": "fresh"}).status_code == 200


def test_standalone_reorder_and_score_edits_invalidate_open_snapshot(tmp_path):
    for name in ("alpha.png", "beta.png"):
        Image.new("L", (2, 2)).save(tmp_path / name)
    table = tmp_path / "scores.csv"
    header = ["observation_id", "subject", "image", "score"]
    a, b = ["a", "A", "alpha.png", "1"], ["b", "B", "beta.png", "2"]
    write_rows(table, [header, a, b])
    original = client_for(table)
    case = original.get("/api/group/table").json["rows"][0]["case_id"]
    url = "/api/review/" + case
    assert put_current_review(original, url, json={"status":"Passed"}).status_code == 200
    previous = table.stat()
    write_rows(table, [header, b, a])
    os.utime(table, ns=(previous.st_atime_ns, previous.st_mtime_ns))
    for endpoint in ("/api/workspace", "/api/group/table", "/api/export.csv", url + "/context"):
        assert original.get(endpoint).status_code == 409
    assert original.put(url, json={"status":"Flagged"}).status_code == 409
    restarted = client_for(table)
    assert restarted.get("/api/workspace").json["reviews"][case]["status"] == "Passed"
    export = list(csv.DictReader(io.StringIO(restarted.get("/api/export.csv").text)))
    assert next(row for row in export if row["case_id"] == case)["table_row"] == "2"


def test_configured_metadata_and_flag_changes_never_mix_table_and_case_snapshots(tmp_path):
    for subject in ("A", "B"):
        Image.new("L", (2, 2)).save(tmp_path / f"{subject}.png")
    metadata, flags = tmp_path / "qc.csv", tmp_path / "flags.csv"
    write_rows(metadata, [["subject", "score"], ["A", "1"], ["B", "2"]])
    write_rows(flags, [["subject"], ["A"]])
    config = tmp_path / "workspace.yaml"
    config.write_text('''metadata: {file: qc.csv, subject_column: subject}
tasks:
  Review:
    figures:
      - {path: "{subject}.png"}
    flag_list: flags.csv
''')
    old = client_for(config)
    model = old.get("/api/workspace").json
    a, b = model["tasks"][0]["cases"]
    assert a["meta"]["score"] == "1" and set(model["pipeline_flags"]) == {a["id"]}
    write_rows(metadata, [["subject", "score"], ["A", "9"], ["B", "8"]])
    # Even a Group QC table which was not accessed before the edit must refuse
    # to mix a new table with the older case metadata.
    assert old.get("/api/group/table?task=Review").status_code == 409
    assert old.get("/api/workspace").status_code == 409
    recent = client_for(config)
    write_rows(flags, [["subject"], ["B"]])
    assert recent.get("/api/export.csv").status_code == 409
    assert recent.put("/api/review/" + a["id"], json={"status":"Flagged"}).status_code == 409
    refreshed = client_for(config).get("/api/workspace").json
    assert refreshed["tasks"][0]["cases"][0]["meta"]["score"] == "9"
    assert set(refreshed["pipeline_flags"]) == {b["id"]}


def test_standalone_symlink_retarget_requires_new_case_identity(tmp_path):
    red, blue, link = (tmp_path / name for name in ("red.png", "blue.png", "current.png"))
    Image.new("RGB", (2, 2), "red").save(red)
    Image.new("RGB", (2, 2), "blue").save(blue)
    link.symlink_to(red.name)
    table = tmp_path / "scores.csv"
    write_rows(table, [["observation_id", "subject", "image"], ["row", "A", link.name]])
    old = client_for(table)
    row = old.get("/api/group/table").json["rows"][0]
    url = "/api/review/" + row["case_id"]
    assert old.get(row["preview"]).data == red.read_bytes()
    assert put_current_review(old, url, json={"status":"Passed"}).status_code == 200
    link.unlink()
    link.symlink_to(blue.name)
    for endpoint in (row["preview"], url + "/context", "/api/group/table", "/api/export.csv"):
        assert old.get(endpoint).status_code == 409
    assert old.put(url, json={"status":"Flagged"}).status_code == 409
    fresh = client_for(table)
    new = fresh.get("/api/group/table").json["rows"][0]
    assert new["case_id"] != row["case_id"]
    assert fresh.get(new["preview"]).data == blue.read_bytes()
    assert fresh.get("/api/workspace").json["reviews"] == {}
    assert row["case_id"] in fresh.get("/api/review-history.csv").text


def test_observation_id_only_legacy_record_is_not_attributed_to_reused_id(tmp_path):
    Image.new("RGB", (2, 2), "blue").save(tmp_path / "blue.png")
    table = tmp_path / "scores.csv"
    write_rows(table, [["observation_id", "subject", "image"], ["old-key", "B", "blue.png"]])
    state = tmp_path / "state"
    state.mkdir()
    old_case = digest(("Review images", digest(("observation_id", "old-key"))[:24]))[:24]
    with sqlite3.connect(state / "reviews.sqlite") as con:
        con.execute("""CREATE TABLE reviews (dataset TEXT, id TEXT, status TEXT, reason TEXT, notes TEXT,
                    PRIMARY KEY(dataset,id))""")
        con.execute("INSERT INTO reviews VALUES(?,?,?,?,?)", (digest((str(table), str(tmp_path))), old_case,
                    "Flagged", "Motion", "Earlier acquisition A"))
    client = client_for(table)
    row = client.get("/api/group/table").json["rows"][0]
    assert row["case_id"] != old_case
    assert client.get("/?case=" + old_case).status_code == 404
    assert client.get("/api/workspace").json["reviews"] == {}
    history, = list(csv.DictReader(io.StringIO(client.get("/api/review-history.csv").text)))
    assert (history["case_id"], history["subject"], history["notes"]) == (old_case, "", "Earlier acquisition A")


def test_generation_stays_distinct_when_identical_case_set_returns(tmp_path):
    Image.new("L", (2, 2)).save(tmp_path / "scan.png")
    table = tmp_path / "scores.csv"
    header = ["participant_id", "pipeline", "score", "image"]
    original = ["A", "base", 3.1, "scan.png"]
    added = ["B", "base", 9.2, "scan.png"]
    write_rows(table, [header, original])
    first = client_for(table)
    url = "/api/review/" + review_cases(first)["base"]["case_id"]
    assert put_current_review(first, url, json={"status": "Passed"}).status_code == 200
    write_rows(table, [header, original, added])
    client_for(table)
    write_rows(table, [header, original])
    current = client_for(table)
    assert first.put(url, json={"status": "Flagged"}).status_code == 409
    assert current.put(url, json={"status": "Flagged"}).status_code == 200


def test_pca_declines_stale_row_positions_after_an_input_restart(tmp_path):
    path = tmp_path / "scores.csv"
    columns = ["participant_id", "first", "second"]
    rows = [["alpha", 1, 2], ["beta", 2, 9], ["gamma", 5, 1], ["delta", 9, 4]]
    write_rows(path, [columns, *rows])
    original = client_for(path)
    revision = original.get("/api/group/table").json["table_revision"]
    query = {"column": ["first", "second"], "table_revision": revision}
    assert original.get("/api/group/pca", query_string=query).status_code == 200

    write_rows(path, [columns, *reversed(rows)])
    restarted = client_for(path)
    stale = restarted.get("/api/group/pca", query_string=query)
    assert stale.status_code == 409
    assert "Reload Group QC" in stale.json["error"]
    query["table_revision"] = restarted.get("/api/group/table").json["table_revision"]
    assert restarted.get("/api/group/pca", query_string=query).status_code == 200


@pytest.mark.parametrize("inferred", [False, True])
def test_history_uses_the_label_at_each_review_even_after_a_clear_and_reorder(tmp_path, inferred):
    for name in ("a", "b"):
        Image.new("RGB", (3, 3), "red").save(tmp_path / f"{name}.png")
    table = tmp_path / "scores.csv"

    def reopen(reverse):
        columns = ["specimen_id", "patient_id"] if inferred else []
        if reverse:
            columns.reverse()
        data = [{"specimen_id":"Tube" + name, "patient_id":"Patient" + name, "image":name + ".png"}
                for name in ("ba" if reverse else "ab")]
        header = [*columns, "image"]
        write_rows(table, [header, *[[row[key] for key in header] for row in data]])
        return client_for(table)

    client = reopen(False)
    case = client.get("/api/group/table").json["rows"][0]["case_id"]
    url = "/api/review/" + case
    assert put_current_review(client, url, json={"status":"Flagged"}).status_code == 200
    assert put_current_review(client, url, json={"status":"Unreviewed"}).status_code == 200
    assert client.get(url + "/context").json["record"] is None
    labels = []
    for reverse, color in ((True, "blue"), (False, "green")):
        client = reopen(reverse)
        note = "review " + str(len(labels) + 1)
        assert put_current_review(client, url, json={"status":"Flagged", "notes":note}).status_code == 200
        active = next(row for row in csv.DictReader(io.StringIO(client.get("/api/export.csv").text))
                      if row["case_id"] == case)
        labels.append((active["subject"], note))
        Image.new("RGB", (3, 3), color).save(tmp_path / "a.png")
    assert [label for label, _ in labels] == (["Patienta", "Tubea"] if inferred else ["Row 2", "Row 1"])
    client = client_for(table)
    assert client.get(url + "/context").json["record"] is None
    history = csv.DictReader(io.StringIO(client.get("/api/review-history.csv").text))
    assert sorted((row["subject"], row["notes"]) for row in history if row["case_id"] == case) == sorted(labels)


def test_legacy_table_history_keeps_a_review_without_guessing_a_display_label(tmp_path):
    image, table = tmp_path / "scan.png", tmp_path / "results.csv"
    Image.new("RGB", (3, 3), "red").save(image)
    write_rows(table, [["image"], [image.name]])
    client = client_for(table)
    case = client.get("/api/group/table").json["rows"][0]["case_id"]
    assert put_current_review(client, "/api/review/" + case, json={"status":"Flagged", "notes":"Old"}).status_code == 200
    with sqlite3.connect(tmp_path / "state/reviews.sqlite") as con:
        # Pre-upgrade stores only know the label on the first write, which might have been cleared.
        con.execute("DROP TABLE IF EXISTS table_review_labels")
        con.execute("UPDATE review_case_identities SET subject='Row 7'")
    Image.new("RGB", (3, 3), "blue").save(image)
    history, = csv.DictReader(io.StringIO(client_for(table).get("/api/review-history.csv").text))
    assert (history["case_id"], history["task"], history["subject"], history["notes"]) == (case, "Review images", "", "Old")


@pytest.mark.parametrize("mode", ["workspace", "task", "preset"])
def test_single_task_legacy_table_links_all_runs_for_unambiguous_keys(tmp_path, mode):
    for path in ("A/1.png", "A/2.png", "B/1.png", "C/1.png"):
        target = tmp_path / path
        target.parent.mkdir(exist_ok=True)
        Image.new("L", (3, 3)).save(target)
    (tmp_path / "scores.csv").write_text("id,score\nA,9\nB,4\nC,3\nC,7\n,1\n")
    config = tmp_path / "workspace.yaml"
    task = 'tasks:\n  Images:\n    figures: [{path: "{subject}/{run}.png"}]\n'
    metadata = 'metadata: {file: scores.csv, subject_column: id}\n'
    if mode == "task":
        task += "    " + metadata
    else:
        task = metadata + task
    if mode == "preset":
        task += "group_qc:\n  Scores: {case_task: Images}\n"
    config.write_text(task)
    client = client_for(config)
    name = "Scores" if mode == "preset" else "Images"
    table = client.get("/api/group/table", query_string={"task":name}).json
    first, second, *unresolved = table["rows"]
    assert first["case_id"] is None
    assert [item["run"] for item in first.get("cases", [])] == ["1", "2"]
    assert second["case_id"] == second["cases"][0]["id"]
    assert all(not row["case_id"] and not row["cases"] for row in unresolved)
    query = {"queue_task":name, "queue_revision":table["table_revision"]}
    for case in client.get("/api/workspace").json["tasks"][0]["cases"]:
        response = client.get("/api/review/" + case["id"] + "/context", query_string=query)
        assert response.status_code == (409 if case["key"][0] == "C" else 200)


def test_workspace_export_keeps_stable_case_ids_across_spreadsheet_escaping(tmp_path):
    for subject in ("@site17", "'@site17", "''@site17"):
        Image.new("L", (3, 3)).save(tmp_path / (subject + ".png"))
    config = tmp_path / "workspace.yaml"
    config.write_text('tasks:\n  Images:\n    figures: [{path: "{subject}.png"}]\n')
    client = client_for(config)
    cases = client.get("/api/workspace").json["tasks"][0]["cases"]
    assert len(cases) == 3
    expected = {}
    for case, status in zip(cases, ["Flagged", "Passed", "Unreviewed"], strict=True):
        result = put_current_review(client, "/api/review/" + case["id"], json={"status":status})
        assert result.status_code == 200
        expected[case["id"]] = status
    exported = list(csv.DictReader(io.StringIO(client_for(config).get("/api/export.csv").text)))
    assert len(exported) == 3 and all(row["subject"].startswith("'") for row in exported)
    assert {row.get("case_id"):row["status"] for row in exported} == expected
