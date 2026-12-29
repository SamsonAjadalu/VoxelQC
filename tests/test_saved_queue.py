"""A started queue belongs to the workspace and review store, independent of a browser tab."""
import sqlite3
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from review_client import put_current_review
from serve_named_metadata import create_workspace
from test_metric_jobs import save
from test_named_metadata import measure, open_workspace, table
from voxelqc.remote import RemoteLayout
from voxelqc.server import create_app


URL = "/api/group/saved-queue"


def headers(view):
    return {"X-VoxelQC-Workspace": view["workspace_key"]}


def entry(view, index, scan=0):
    row = view["rows"][index]
    case = row["cases"][scan]["id"] if "cases" in row else row["case_id"]
    return {"id": case, "key": row["row_key"], "row": index}


def start(client, view, entries, **options):
    data = {key: view[key] for key in ("table_key", "table_revision")}
    query = {"task": view["name"]} if view["workspace"] else {}
    return client.post(URL, headers=headers(view), query_string=query, json={**data, "entries": entries, **options})


def load(client, view):
    result = client.get(URL, headers=headers(view))
    assert result.status_code == 200, result.text
    assert "no-store" in result.headers["Cache-Control"]
    return result.json["queue"]


def test_mixed_task_subset_restores_in_order_with_current_decisions_only(tmp_path):
    config = create_workspace(tmp_path)
    client = open_workspace(tmp_path, config)
    view = table(client, "Participants")
    assert load(client, view) is None
    entries = [entry(view, 1), entry(view, 0, 4), entry(view, 0, 0)]
    response = start(client, view, entries)
    assert response.status_code == 200, response.text
    queue = response.json["queue"]
    assert queue == {"entries": entries, "token": queue["token"], "name": "Participants", "task": "Participants",
                     "table_key": view["table_key"], "table_revision": view["table_revision"], "reviews": {}}
    assert queue["token"]
    other = open_workspace(tmp_path, config, "new-cache")
    assert load(other, view) == queue
    first, second, excluded = entries[0]["id"], entries[1]["id"], entry(view, 0, 1)["id"]
    for case, status in [(first, "Passed"), (second, "Flagged"), (excluded, "Flagged")]:
        result = put_current_review(other, "/api/review/" + case, json={"status": status, "notes": "Private"})
        assert result.status_code == 200
    assert load(client, view) == {**queue, "reviews": {first: {"status": "Passed"}, second: {"status": "Flagged"}}}
    changed = start(client, view, entries, unreviewed_only=True)
    assert changed.status_code == 422 and "review" in changed.json["error"].lower()
    assert load(other, view)["token"] == queue["token"]
    assert put_current_review(other, "/api/review/" + first, json={"status": "Unreviewed"}).status_code == 200
    # A status-only correction retains the private note, but the case is unfinished.
    assert load(client, view)["reviews"] == {first: {"status": "Unreviewed"}, second: {"status": "Flagged"}}
    replacement = start(other, view, entries[::2], unreviewed_only=True).json["queue"]
    assert replacement["entries"] == entries[::2] and replacement["token"] != queue["token"]
    assert client.delete(URL, headers=headers(view), json={"token": queue["token"]}).status_code == 409
    assert load(client, view) == replacement
    assert client.delete(URL, headers=headers(view), json={"token": replacement["token"]}).json == {"queue": None}
    assert load(other, view) is None
    assert other.get("/api/review/" + second + "/context").json["record"]["notes"] == "Private"


def test_standalone_large_queue_and_workspace_guards(tmp_path):
    Image.new("L", (2, 2)).save(tmp_path / "image.png")
    config = tmp_path / "scores.csv"
    config.write_text("subject,image\n" + "".join(f"{i:05},image.png\n" for i in range(950)))
    client = open_workspace(tmp_path, config)
    view = client.get("/api/group/table").json
    entries = [entry(view, i) for i in reversed(range(len(view["rows"])))]
    queue = start(client, view, entries).json["queue"]
    assert queue["name"] == "scores.csv" and queue["task"] == ""
    assert load(open_workspace(tmp_path, config), view)["entries"] == entries
    alternate = tmp_path / "another.csv"
    alternate.write_text(config.read_text())
    for other in (open_workspace(tmp_path, alternate),
                  create_app(config, None, tmp_path / "other-state", tmp_path / "cache").test_client()):
        assert load(other, other.get("/api/workspace").json) is None
        for method in ["GET", "POST", "DELETE"]:
            assert other.open(URL, method=method, headers=headers(view)).status_code == 409
            assert client.open(URL, method=method).status_code == 409
    client.application.config["WORKSPACE_INSTANCE"] = "fresh"
    guarded = {**headers(view), "X-VoxelQC-Workspace-Instance": "old"}
    for method in ["GET", "POST", "DELETE"]:
        assert client.open(URL, method=method, headers=guarded).status_code == 409
    assert client.get(URL, headers={**headers(view), "X-VoxelQC-Workspace-Instance": "fresh"}).json["queue"] == queue


def test_invalid_or_unlinked_cases_cannot_replace_a_saved_queue(tmp_path):
    client = open_workspace(tmp_path, create_workspace(tmp_path))
    view = table(client, "Anatomical QC")
    case = entry(view, 0)
    queue = start(client, view, [case]).json["queue"]
    for entries in (None, {}, [], [None], [case, case], [{**case, "row": False}], [{**case, "row": -1}],
                    [{**case, "id": []}], [{**case, "key": None}], [{**case, "notes": "extra field"}]):
        assert start(client, view, entries).status_code == 400
    assert start(client, view, [case], unreviewed_only=1).status_code == 400
    outside = entry(table(client, "Functional QC"), 0)
    for invalid in ({**case, "row": 1000}, {**case, "id": outside["id"]}, {**case, "key": entry(view, 1)["key"]},
                    {**entry(view, 1), "id": case["id"]}):
        assert start(client, view, [invalid]).status_code == 409
    for key in ("table_key", "table_revision"):
        assert start(client, view, [case], **{key: "0" * 24}).status_code == 409
    assert load(client, view) == queue
    with sqlite3.connect(tmp_path / "state/reviews.sqlite") as con:
        con.execute("UPDATE saved_review_queues SET entries='not-json'")
    assert load(client, view) == {"token": queue["token"], "name": view["name"], "stale": True}
    assert client.delete(URL, headers=headers(view), json={"token": queue["token"]}).status_code == 200


@pytest.mark.parametrize("change", ["csv", "scan", "underlay"])
def test_changed_inputs_refuse_resume_and_stale_queue_can_be_cleared(tmp_path, change):
    config = create_workspace(tmp_path)
    client = open_workspace(tmp_path, config)
    view = table(client, "Participants")
    entries = [entry(view, 0)]
    queue = start(client, view, entries).json["queue"]
    if change == "scan":
        save(tmp_path / "001/01/anat/01/t1.nii.gz", np.ones((4, 4, 4)))
        assert load(client, view)["stale"]
    elif change == "csv":
        path = tmp_path / "participants.csv"
        path.write_text(path.read_text().replace("North,31", "North,99"))
    else:
        config.write_text(config.read_text().replace("default_underlay: t1", "default_underlay: mask"))
    assert start(client, view, entries).status_code == 409
    reopened = open_workspace(tmp_path, config)
    assert load(reopened, view) == {"token": queue["token"], "name": "Participants", "stale": True}
    # A tab can present its old table directly to a restarted server, without
    # ever reading the saved queue card or its stale indication.
    fresh = table(reopened, "Participants")
    check = {"task": "Participants", "table_key": view["table_key"], "table_revision": view["table_revision"]}
    review = "/api/review/" + entries[0]["id"]
    context = review + "/context"
    link = {"queue_task": "Participants", "queue_revision": view["table_revision"]}
    rejected = [reopened.get("/api/group/queue", query_string=check),
                reopened.get(context, query_string=link),
                start(reopened, view, entries, unreviewed_only=True)]
    assert [response.status_code for response in rejected] == [409, 409, 409]
    assert put_current_review(reopened, review, json={**link, "status": "Flagged"}).status_code == 409
    assert reopened.get("/", query_string={**link, "review_queue": "old", "case": entries[0]["id"]}).status_code == 404
    assert fresh["table_revision"] != view["table_revision"]
    assert fresh["table_key"] == view["table_key"]
    assert reopened.get(context, query_string={**link, "queue_revision": fresh["table_revision"]}).status_code == 200
    assert reopened.delete(URL, headers=headers(view), json={"token": queue["token"]}).status_code == 200
    assert load(reopened, view) is None


@pytest.mark.parametrize("name", ["Anatomy", "Functional QC"])
def test_identical_generated_queue_recovers_after_cache_relocation(tmp_path, name):
    config = create_workspace(tmp_path)
    client = open_workspace(tmp_path, config)
    view = measure(client, name)
    queue = start(client, view, [entry(view, 0)]).json["queue"]
    reopened = open_workspace(tmp_path, config, "new-cache")
    assert load(reopened, view)["stale"]
    fresh = measure(reopened, name)
    assert fresh["table_key"] == view["table_key"]
    assert fresh["rows"] == view["rows"]
    assert fresh["generated"]["revision"] == view["generated"]["revision"]
    assert fresh["table_revision"] == view["table_revision"]
    assert load(reopened, view) == queue


@pytest.mark.parametrize("name", ["Anatomy", "Functional QC"])
def test_remote_job_relaunch_restores_generated_queue_with_same_state(tmp_path, name):
    source = create_workspace(tmp_path)
    contents = f"dataset:\n  root: '{tmp_path}'\n" + source.read_text()

    def launch():
        layout = RemoteLayout(tmp_path / "home", "0.2.0", source, str(tmp_path), contents, work_dir=tmp_path / "scratch")
        path = Path(layout.config)
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_text(contents)
        return create_app(path, None, layout.state, layout.cache).test_client()

    client = launch()
    view = measure(client, name)
    entries = [entry(view, 1), entry(view, 0)]
    queue = start(client, view, entries).json["queue"]
    reopened = launch()
    assert load(reopened, view) == queue
    for item in entries:
        context = reopened.get("/api/review/" + item["id"] + "/context",
                               query_string={"queue_task": name, "queue_revision": queue["table_revision"]})
        assert context.status_code == 200
    target = "001/01/anat/01/mask.nii.gz" if name == "Anatomy" else "001/01/func/01/bold.nii.gz"
    save(tmp_path / target, np.ones((4, 4, 4)))
    assert start(reopened, view, entries).status_code == 409
    assert load(launch(), view) == {"token": queue["token"], "name": name, "stale": True}


def test_queue_validation_does_not_resurrect_a_replaced_selection(tmp_path, monkeypatch):
    from voxelqc.group_workspace import GroupExplorer

    config = create_workspace(tmp_path)
    client = open_workspace(tmp_path, config)
    other = open_workspace(tmp_path, config)
    view = table(client, "Participants")
    old = start(client, view, [entry(view, 0)]).json["queue"]
    original = GroupExplorer.queued_images
    newer = []

    def switch(source, *args):
        result = original(source, *args)
        if source.catalog is client.application.extensions["catalog"]:
            newer.append(start(other, view, [entry(view, 1)]).json["queue"])
        return result

    with monkeypatch.context() as patch:
        patch.setattr(GroupExplorer, "queued_images", switch)
        assert client.get(URL, headers=headers(view)).status_code == 409
    assert load(client, view) == newer[0]
    assert client.delete(URL, headers=headers(view), json={"token": old["token"]}).status_code == 409


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_scan_replaced_during_validation_cannot_resume_or_replace_queue(tmp_path, monkeypatch, method):
    from voxelqc.group_workspace import GroupExplorer

    config = create_workspace(tmp_path)
    client = open_workspace(tmp_path, config)
    view = table(client, "Participants")
    old = start(client, view, [entry(view, 1)]).json["queue"]
    original = GroupExplorer.queued_images

    def switch(source, *args):
        result = original(source, *args)
        save(tmp_path / "001/01/anat/01/t1.nii.gz", np.ones((4, 4, 4)))
        return result

    with monkeypatch.context() as patch:
        patch.setattr(GroupExplorer, "queued_images", switch)
        if method == "GET":
            assert load(client, view) == {"token": old["token"], "name": view["name"], "stale": True}
        else:
            assert start(client, view, [entry(view, 0)]).status_code == 409
    assert load(client, view) == {"token": old["token"], "name": view["name"], "stale": True}


def test_malformed_requests_do_not_overwrite_queue(tmp_path):
    client = open_workspace(tmp_path, create_workspace(tmp_path))
    view = table(client, "Participants")
    queue = start(client, view, [entry(view, 0)]).json["queue"]
    for method in ("POST", "DELETE"):
        for data, status in [(b"[" * 1500 + b"]" * 1500, 400), (b"[" * 65537, 413)]:
            result = client.open(URL, method=method, headers=headers(view), data=data, content_type="application/json")
            assert result.status_code == status
    assert client.delete(URL, headers=headers(view), json={"token": "\ud800"}).status_code == 400
    assert load(client, view) == queue


def test_only_an_existing_fingerprinted_queue_can_use_the_previous_table_key(tmp_path, monkeypatch):
    from voxelqc.group_workspace import GroupExplorer

    config = create_workspace(tmp_path)
    with monkeypatch.context() as patch:
        patch.setattr(GroupExplorer, "table_key", property(lambda source: source.snapshot_key))
        client = open_workspace(tmp_path, config)
        old = table(client, "Participants")
        entries = [entry(old, 0)]
        saved = start(client, old, entries).json["queue"]
    client = open_workspace(tmp_path, config)
    view = table(client, "Participants")
    assert view["table_key"] != old["table_key"]
    assert start(client, old, entries).status_code == 409
    assert load(client, view) == {**saved, "table_key": view["table_key"]}
    people = tmp_path / "participants.csv"
    people.write_text(people.read_text().replace("North,31", "North,41"))
    assert load(open_workspace(tmp_path, config), view)["stale"]
