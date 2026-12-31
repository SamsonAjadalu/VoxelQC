import csv
import io
import json
import shutil
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier

import nibabel as nib
import numpy as np
from PIL import Image

from voxelqc.server import create_app
from review_client import put_current_review


def standalone_review(tmp_path):
    Image.new("RGB", (2, 2), "red").save(tmp_path / "a.png")
    table = tmp_path / "group.csv"
    table.write_text("subject,image\n001,a.png\n")
    client = create_app(table, None, tmp_path / "state", tmp_path / "cache").test_client()
    case, = client.get("/api/workspace").json["tasks"][0]["cases"]
    return client, "/api/review/" + case["id"]


def test_review_queue_rejects_malformed_identifiers_without_saving(tmp_path):
    client, url = standalone_review(tmp_path)
    queue = client.get("/api/group/table").json["table_revision"]
    for task, revision in [(["Merged"], queue), ({"task": "Merged"}, queue), ([], queue), ("", [queue])]:
        response = client.put(url, json={"status": "Flagged", "queue_task": task, "queue_revision": revision})
        assert response.status_code == 400 and response.json["error"]
        assert client.get(url + "/context").json["record"] is None
    assert client.put(url, json={"status": "Flagged", "queue_task": "", "queue_revision": queue}).status_code == 200


def test_review_text_rejects_unpaired_surrogates_and_exports_valid_unicode(tmp_path):
    client, url = standalone_review(tmp_path)
    flag = {"status": "Flagged", "reason": "動き", "notes": "🧠, reçu\n第2行"}
    saved = client.put(url, json=flag)
    assert saved.status_code == 200 and saved.json == flag
    for field, text in (("notes", "bad\ud800"), ("reason", "\udfff")):
        rejected = client.put(url, json={**flag, field: text})
        assert rejected.status_code == 400 and rejected.json["error"]
        assert client.get(url + "/context").json["record"] == flag
    row, = csv.DictReader(io.StringIO(client.get("/api/export.csv").text))
    assert {key: row[key] for key in flag} == flag


def test_unpaired_surrogates_in_old_reviews_do_not_block_current_or_history_csv(tmp_path):
    client, url = standalone_review(tmp_path)
    assert client.put(url, json={"status": "Flagged"}).status_code == 200
    # Earlier builds could store unpaired UTF-16 code units as JSON escapes.
    raw = json.dumps({"status": "Flagged", "reason": "🧠\udfff", "notes": "=old\ud800\n測定"})
    with closing(sqlite3.connect(tmp_path / "state" / "reviews.sqlite")) as con:
        with con:
            con.execute("UPDATE review_versions SET record=?", (raw,))
        for endpoint in ("/api/export.csv", "/api/review-history.csv"):
            if endpoint == "/api/review-history.csv":
                Image.new("RGB", (2, 2), "blue").save(tmp_path / "a.png")
            response = client.get(endpoint)
            assert response.status_code == 200
            row, = csv.DictReader(io.StringIO(response.text))
            assert row["reason"] == "🧠\\udfff" and row["notes"] == "'=old\\ud800\n測定"
            assert con.execute("SELECT record FROM review_versions").fetchall() == [(raw,)]


def test_conditional_save_can_correct_an_old_unpaired_surrogate_and_retry(tmp_path):
    client, url = standalone_review(tmp_path)
    assert client.put(url, json={"status": "Flagged"}).status_code == 200
    legacy = {"status": "Flagged", "reason": "Other", "notes": "bad\ud800"}
    with closing(sqlite3.connect(tmp_path / "state" / "reviews.sqlite")) as con, con:
        con.execute("UPDATE review_versions SET record=?", (json.dumps(legacy),))
    context = client.get(url + "/context").json
    assert context["record"] == legacy
    corrected = {**legacy, "notes": "corrected 🧠"}
    update = {**corrected, "expected": context["record"], "operation_id": "repair",
              "review_revision": context["revision"]}
    for _ in range(2):
        response = client.put(url, json=update)
        assert response.status_code == 200 and response.json == corrected
    assert client.get(url + "/context").json["record"] == corrected
    changed = {**update, "expected": {**legacy, "notes": "bad\\ud800"}}
    assert client.put(url, json=changed).status_code == 409


def test_reviews_reject_a_stale_browser_workspace_and_allow_its_own_restart(data, tmp_path):
    config = Path(__file__).parent / "fixtures/workspace.yaml"
    state = tmp_path / "state"
    cache = tmp_path / "cache"
    original = create_app(config, data, state, cache).test_client()
    snapshot = original.get("/api/workspace").json
    case = snapshot["tasks"][0]["cases"][0]["id"]
    copied = shutil.copytree(data, tmp_path / "different-dataset")
    replacement = create_app(config, copied, state, cache).test_client()
    assert replacement.get("/api/workspace").json["tasks"][0]["cases"][0]["id"] == case
    scope = {"X-VoxelQC-Workspace": snapshot["workspace_key"],
             "X-VoxelQC-Source-Snapshot": snapshot["source_snapshot"], "Sec-Fetch-Site": "same-origin"}
    review = "/api/review/" + case
    attempted = replacement.put(review, headers=scope, json={"status": "Passed"})
    assert attempted.status_code == 409
    assert "different workspace" in attempted.json["error"]
    for url in ("/api/workspace", "/api/export.csv", "/api/geometry/" + case, "/api/group/table?task=Group+QC"):
        assert replacement.get(url, headers=scope).status_code == 409
    unscoped = {"Sec-Fetch-Site": "same-origin"}
    assert replacement.put(review, headers=unscoped, json={"status": "Passed"}).status_code == 409
    for url in ("/api/workspace", "/api/export.csv", "/api/geometry/" + case,
                "/api/timeline/" + case + "/underlay", "/api/volume/" + case + "/underlay/frame/0.nii"):
        assert replacement.get(url, headers=unscoped).status_code == 409
    assert replacement.get("/api/geometry/" + case, headers={"Referer": "http://localhost/"}).status_code == 409
    assert replacement.get("/api/workspace", headers={**unscoped, "X-VoxelQC-Bootstrap": "1"}).status_code == 200
    assert case not in replacement.get("/api/workspace").json["reviews"]
    restarted = create_app(config, data, state, cache).test_client()
    revision = original.get(review + "/context", headers=scope).json["revision"]
    assert restarted.put(review, headers=scope, json={"status": "Passed", "review_revision": revision}).status_code == 200
    assert restarted.get("/api/export.csv", headers=scope).status_code == 200


def test_reviewer_state_is_part_of_the_browser_workspace(tmp_path):
    original, url = standalone_review(tmp_path)
    model = original.get("/api/workspace").json
    headers = {"X-VoxelQC-Workspace": model["workspace_key"],
             "X-VoxelQC-Source-Snapshot": model["source_snapshot"], "Sec-Fetch-Site":"same-origin"}
    revision = original.get(url + "/context", headers=headers).json["revision"]
    edit = {"status":"Flagged", "notes":"First reviewer", "review_revision":revision}
    table = tmp_path / "group.csv"
    other = create_app(table, None, tmp_path / "other", tmp_path / "cache").test_client()
    assert other.put(url, headers=headers, json=edit).status_code == 409
    assert other.get("/api/group/table", headers=headers).status_code == 409
    assert other.get("/api/export.csv", headers=headers).status_code == 409
    assert other.get(url + "/context").json["record"] is None
    alias = tmp_path / "same"
    alias.symlink_to(tmp_path / "state", target_is_directory=True)
    resumed = create_app(table, None, alias, tmp_path / "new-cache").test_client()
    assert resumed.get("/api/group/table").json["workspace_key"] == model["workspace_key"]
    assert resumed.put(url, headers=headers, json=edit).status_code == 200
    assert original.get(url + "/context").json["record"]["notes"] == "First reviewer"
    assert other.get(url + "/context").json["record"] is None


def test_conditional_review_writes_are_atomic_and_retriable(data, tmp_path):
    config = Path(__file__).parent / "fixtures/workspace.yaml"
    app = create_app(config, data, tmp_path / "reviews", tmp_path / "cache")
    case = app.extensions["catalog"].tasks["Anatomy"]["cases"][0]["id"]
    url = "/api/review/" + case
    unreviewed = dict(status="Unreviewed", reason="", notes="")
    records = [dict(status="Flagged", reason="Other", notes=note) for note in ("first", "second")]
    together = Barrier(2)

    def write(record):
        with app.test_client() as client:
            together.wait(timeout=5)
            return client.put(url, json={**record, "expected": unreviewed})

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(write, records))
    assert sorted(response.status_code for response in responses) == [200, 409]
    saved = next(response.json for response in responses if response.status_code == 200)
    assert next(response.json["current"] for response in responses if response.status_code == 409) == saved

    with app.test_client() as client:
        assert client.get("/api/workspace").json["reviews"][case] == saved
        # A lost successful response can be retried without raising a false conflict.
        assert client.put(url, json={**saved, "expected": unreviewed}).status_code == 200
        other = next(record for record in records if record != saved)
        assert client.put(url, json={**unreviewed, "expected": other}).status_code == 409
        assert client.put(url, json={**unreviewed, "expected": saved}).status_code == 200
        stale = client.put(url, json={**other, "expected": saved})
        assert stale.status_code == 409
        assert stale.json["current"] == unreviewed
        assert case not in client.get("/api/workspace").json["reviews"]

        # Each note fits the existing review limit even when the pair exceeds 64 KiB.
        long_note = dict(status="Flagged", reason="Other", notes="注" * 12000)
        edited = {**long_note, "notes": "記" * 12000}
        for body in (long_note, {**edited, "expected": long_note}):
            response = client.put(url, data=json.dumps(body, ensure_ascii=False).encode(),
                                  content_type="application/json")
            assert response.status_code == 200
        assert client.get("/api/workspace").json["reviews"][case] == edited


def test_same_path_replacement_needs_review_and_keeps_the_prior_pass(tmp_path):
    image = tmp_path / "001.png"
    Image.new("RGB", (2, 2), "red").save(image)
    table = tmp_path / "group.csv"
    table.write_text("subject,image,quality\n001,001.png,2\n")
    def session():
        return create_app(table, None, tmp_path / "state", tmp_path / "cache").test_client()

    original = session()
    model = original.get("/api/workspace").json
    case = model["tasks"][0]["cases"][0]["id"]
    url = "/api/review/" + case
    scope = {"X-VoxelQC-Workspace": model["workspace_key"],
             "X-VoxelQC-Source-Snapshot": model["source_snapshot"], "Sec-Fetch-Site": "same-origin"}
    revision = original.get(url + "/context", headers=scope).json["revision"]
    passed = {"status": "Passed", "review_revision": revision}
    assert original.put(url, headers=scope, json=passed).status_code == 200

    Image.new("RGB", (2, 2), "blue").save(image)
    restarted = session()
    for client in (original, restarted):
        assert client.put(url, headers=scope, json=passed).status_code == 409
        assert client.put(url, json={"status": "Passed"}).status_code == 409
        assert case not in client.get("/api/workspace").json["reviews"]
        current = client.get(url + "/context", headers=scope).json
        assert current["revision"] != revision and current["previous"]
        export = list(csv.DictReader(io.StringIO(client.get("/api/export.csv").text)))
        assert [row["status"] for row in export] == ["Unreviewed"]
        queued = client.get("/api/group/table").json
        params = {key: queued[key] for key in ("table_key", "table_revision")}
        assert client.get("/api/group/queue", query_string={**params, "reviews": "1"}).json["reviews"] == {}

    history = list(csv.DictReader(io.StringIO(restarted.get("/api/review-history.csv").text)))
    assert [(row["case_id"], row["input_revision"], row["status"]) for row in history] == [(case, revision, "Passed")]


def test_changed_yaml_and_missing_required_image_do_not_accept_a_pass(data, tmp_path):
    dataset = shutil.copytree(data, tmp_path / "dataset")
    config = tmp_path / "config.yaml"
    names = sorted(dataset.glob("**/*.nii.gz"))
    first = next(path for path in names if path.name == "anat.nii.gz")
    alternate = first.with_name("review-alternate.nii.gz")
    alternate.write_bytes(first.read_bytes())
    # Use the known test subject directory and an independent named companion.
    subject = first.relative_to(dataset).parts[0]
    first_path = first.relative_to(dataset).as_posix().replace(subject, "{subject}", 1)
    second_path = alternate.relative_to(dataset).as_posix().replace(subject, "{subject}", 1)
    source = f'''tasks:
  Anatomy:
    images:
      primary: {{name: Required, path: "{first_path}"}}
      companion: {{name: Optional, path: "{second_path}"}}
    default_overlays: [companion]
'''
    config.write_text(source)
    def session():
        return create_app(config, dataset, tmp_path / "state", tmp_path / "cache").test_client()

    original = session()
    manifest = original.get("/api/workspace").json
    assert manifest["review_coverage"]["Anatomy"]["required_roles"] == ["primary"]
    assert manifest["review_coverage"]["Anatomy"]["discovered"] > 0
    case = next(c for c in manifest["tasks"][0]["cases"] if c["key"][0] == subject)
    url = "/api/review/" + case["id"]
    assert put_current_review(original, url, json={"status": "Passed"}).status_code == 200
    config.write_text(source.replace(first_path, first_path.replace("anat.nii.gz", "missing.nii.gz")))
    restarted = session()
    assert restarted.get("/api/workspace").json["review_coverage"]["Anatomy"] == {
        "required_roles": ["primary"], "discovered": 0,
    }
    assert original.put(url, json={"status": "Passed"}).status_code == 409
    assert restarted.get(url + "/context").json["previous"] is True
    assert put_current_review(restarted, url, json={"status": "Passed"}).status_code == 422
    assert restarted.put(url, json={"status": "Flagged", "notes": "Required image is missing"}).status_code == 200


def test_case_removal_retires_old_server_and_an_empty_frame_cannot_pass(tmp_path):
    review_path = tmp_path / "001.nii.gz"
    values = np.ones((2, 2, 2, 2), dtype=np.float32)
    values[..., 0] = np.nan
    nib.save(nib.Nifti1Image(values, np.eye(4)), review_path)
    config = tmp_path / "workspace.yaml"
    config.write_text('''tasks:
  Series:
    images:
      measured: {name: Series, path: "{subject}.nii.gz"}
''')

    def session():
        return create_app(config, None, tmp_path / "state", tmp_path / "cache").test_client()

    first = session()
    case, = first.get("/api/workspace").json["tasks"][0]["cases"]
    url = "/api/review/" + case["id"]
    revision = first.get(url + "/context").json["revision"]
    passed = {"status": "Passed", "review_revision": revision}
    bad = first.put(url, json={**passed, "review_frame": 1})
    assert bad.status_code == 422 and "no finite voxels" in bad.json["error"]
    assert first.put(url, json={**passed, "review_frame": 2}).status_code == 200

    review_path.unlink()
    new = session()
    assert first.put(url, json={"status": "Flagged"}).status_code == 409
    assert first.get("/api/export.csv").status_code == 409
    assert new.get("/api/workspace").json["tasks"][0]["cases"] == []
    assert revision in new.get("/api/review-history.csv").text


def test_scaled_integer_image_must_be_readable_to_pass(tmp_path):
    config = tmp_path / "workspace.yaml"
    config.write_text('''tasks:
  Review:
    images:
      target: {name: T1, path: "{subject}.nii"}
''')
    for subject, slope in (("bad", 1e308), ("good", 2.0)):
        image = nib.Nifti2Image(np.full((4, 4, 4), 4, dtype=np.int16), np.eye(4))
        image.set_sform(np.eye(4), code=1)
        image.header.set_slope_inter(slope, 0)
        nib.save(image, tmp_path / f"{subject}.nii")
    client = create_app(config, None, tmp_path / "state", tmp_path / "cache").test_client()
    cases = {case["key"][0]: case["id"] for case in client.get("/api/workspace").json["tasks"][0]["cases"]}
    bad = "/api/review/" + cases["bad"]
    good = "/api/review/" + cases["good"]
    broken_mosaic = client.get(f"/api/mosaic/{cases['bad']}/underlay.png", query_string={"layers": '["target"]'})
    assert broken_mosaic.status_code == 422
    assert put_current_review(client, bad, json={"status": "Passed"}).status_code == 422
    assert put_current_review(client, bad, json={"status": "Flagged"}).status_code == 200
    assert put_current_review(client, good, json={"status": "Passed"}).status_code == 200


def test_retry_receipt_survives_restart_clear_and_later_edit(tmp_path):
    Image.new("RGB", (2, 2), "red").save(tmp_path / "a.png")
    table = tmp_path / "reviews.csv"
    table.write_text("subject,session,run,image\n001,02,3,a.png\n")

    def open_table():
        return create_app(table, None, tmp_path / "state", tmp_path / "cache").test_client()

    client = open_table()
    case, = client.get("/api/workspace").json["tasks"][0]["cases"]
    url = "/api/review/" + case["id"]
    revision = client.get(url + "/context").json["revision"]
    initial = dict(status="Unreviewed", reason="", notes="")
    passed = dict(status="Passed", review_revision=revision, operation_id="first", expected=initial)
    saved = client.put(url, json=passed)
    assert saved.status_code == 200
    clear = dict(status="Unreviewed", review_revision=revision, operation_id="second", expected=saved.json)
    assert client.put(url, json=clear).json == initial
    reopened = open_table()
    assert reopened.put(url, json=passed).json == initial
    assert reopened.get(url + "/context").json["record"] is None
    assert reopened.put(url, json={**passed, "status":"Flagged"}).status_code == 409
    assert reopened.put(url, json={**passed, "operation_id":None}).status_code == 400
    assert reopened.put(url, json={**passed, "operation_id":"third"}).json == saved.json
    assert reopened.put(url, json=clear).json == saved.json
    correction = reopened.put(url, json=dict(status="Flagged", notes="Later decision")).json
    assert reopened.put(url, json=passed).json == correction
    assert reopened.get(url + "/context").json["record"] == correction

    # A standalone table can lose all its case links. Keep the original
    # attributed record downloadable without requiring a current review.
    table.write_text("subject,session,run,image\n002,01,1,unavailable.png\n")
    removed = open_table()
    assert removed.get("/api/workspace").json["review_history_available"]
    assert removed.get("/api/group/table").json["review_history_available"]
    history, = list(csv.DictReader(io.StringIO(removed.get("/api/review-history.csv").text)))
    assert (history["task"], history["subject"], history["session"], history["run"], history["notes"]) == (
        "Review images", "001", "02", "3", "Later decision")


def test_dismiss_and_late_review_are_ordered_across_restarts(tmp_path):
    client, url = standalone_review(tmp_path)
    revision = client.get(url + "/context").json["revision"]
    change = dict(status="Passed", review_revision=revision, operation_id="late")
    dismiss = url + "/dismiss"
    assert client.post(dismiss, json={"status": "Passed", "review_revision": revision}).status_code == 400
    assert client.post(dismiss, json={**change, "review_revision": "stale"}).status_code == 409
    dismissed = client.post(dismiss, json=change)
    assert dismissed.status_code == 200
    assert not dismissed.json["committed"]
    assert dismissed.json["record"]["status"] == "Unreviewed"
    reopened = create_app(tmp_path / "group.csv", None, tmp_path / "state", tmp_path / "cache").test_client()
    assert reopened.put(url, json=change).status_code == 409
    assert reopened.post(dismiss, json=change).json == dismissed.json
    assert reopened.get(url + "/context").json["record"] is None
    confirmed = {**change, "operation_id":"early"}
    assert reopened.put(url, json=confirmed).status_code == 200
    assert reopened.post(dismiss, json={**confirmed, "status":"Flagged"}).status_code == 409
    assert reopened.put(url, json=dict(status="Flagged", notes="Newer note")).status_code == 200
    settled = reopened.post(dismiss, json=confirmed).json
    assert settled["committed"]
    assert settled["record"]["notes"] == "Newer note"
    assert settled["generation"] == reopened.get(url + "/context").json["generation"]


def test_open_viewer_rejects_replaced_or_missing_review_database(tmp_path):
    client, url = standalone_review(tmp_path)
    db = tmp_path / "state" / "reviews.sqlite"
    backup = tmp_path / "backup.sqlite"
    with closing(sqlite3.connect(db)) as con, closing(sqlite3.connect(backup)) as dest:
        con.backup(dest)
    assert client.put(url, json={"status":"Flagged", "notes":"current"}).status_code == 200
    original = db.rename(tmp_path / "original.sqlite")
    backup.replace(db)
    # The backup has the same workspace, cases and schema as the active file.
    for response in (client.get("/api/export.csv"), client.get(url + "/context"),
                     client.put(url, json={"status":"Flagged", "notes":"wrong history"})):
        assert response.status_code == 409
        assert "database" in response.json["error"]
    with closing(sqlite3.connect(db)) as con:
        assert con.execute("SELECT count(*) FROM review_versions").fetchone() == (0,)
    db.unlink()
    assert client.get("/api/workspace").status_code == 409
    assert not db.exists()
    original.replace(db)
    assert client.get(url + "/context").json["record"]["notes"] == "current"


def test_save_cannot_confirm_a_commit_in_a_displaced_database(tmp_path, monkeypatch):
    client, url = standalone_review(tmp_path)
    db = tmp_path / "state" / "reviews.sqlite"
    backup, original = tmp_path / "backup.sqlite", tmp_path / "original.sqlite"
    connect = sqlite3.connect
    with closing(connect(db)) as con, closing(connect(backup)) as dest:
        con.backup(dest)

    class ReplaceDuringSave(sqlite3.Connection):
        def close(self):
            wrote = self.total_changes
            super().close()
            # Displace the committed file before the request can confirm it.
            # Doing this on close also works where open files cannot be moved.
            if wrote:
                db.rename(original)
                backup.replace(db)

    monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: connect(*a, factory=ReplaceDuringSave, **kw))
    response = client.put(url, json={"status":"Flagged", "notes":"original only"})
    for path, count in ((original, 1), (db, 0)):
        assert path.is_file()
        with closing(connect(path)) as con:
            assert con.execute("SELECT count(*) FROM review_versions").fetchone() == (count,)
    assert response.status_code == 409
    assert "database" in response.json["error"]


def test_old_tab_cannot_use_a_restarted_worker_with_different_review_history(tmp_path):
    client, url = standalone_review(tmp_path)
    state = tmp_path / "state"
    db = state / "reviews.sqlite"
    backup = tmp_path / "before.sqlite"
    with closing(sqlite3.connect(db)) as con, closing(sqlite3.connect(backup)) as dest:
        con.backup(dest)
    model = client.get("/api/workspace").json
    headers = {"X-VoxelQC-Workspace": model["workspace_key"],
               "X-VoxelQC-Source-Snapshot": model["source_snapshot"], "Sec-Fetch-Site": "same-origin"}
    revision = client.get(url + "/context", headers=headers).json["revision"]
    edit = dict(status="Flagged", notes="original", review_revision=revision)
    assert client.put(url, headers=headers, json=edit).status_code == 200

    def restart():
        return create_app(tmp_path / "group.csv", None, state, tmp_path / "other-cache").test_client()

    # An ordinary restart after a save must still accept this tab.
    assert restart().get(url + "/context", headers=headers).json["record"]["notes"] == "original"
    original = db.rename(tmp_path / "original.sqlite")
    backup.replace(db)
    for name in ("restored", "fresh"):
        if name == "fresh":
            # Reuse the original file identity for a new empty history.
            original.replace(db)
            db.write_bytes(b"")
        reopened = restart()
        assert reopened.get(url + "/context").json["record"] is None
        assert reopened.get(url + "/context", headers=headers).status_code == 409
        assert reopened.put(url, headers=headers, json=edit).status_code == 409
        assert reopened.get(url + "/context").json["record"] is None


def test_in_place_review_restore_refuses_a_tab_that_saw_later_decisions(tmp_path):
    client, url = standalone_review(tmp_path)
    db = tmp_path / "state" / "reviews.sqlite"
    backup = tmp_path / "before.sqlite"
    with closing(sqlite3.connect(db)) as con, closing(sqlite3.connect(backup)) as dest:
        con.backup(dest)
    model = client.get("/api/workspace").json
    assert client.put(url, json={"status":"Flagged"}).status_code == 200
    context = client.get(url + "/context").json
    headers = {"X-VoxelQC-Workspace": model["workspace_key"],
               "X-VoxelQC-Source-Snapshot": model["source_snapshot"],
               "X-VoxelQC-Review-Generation": str(context["generation"])}
    assert client.get(url + "/context", headers=headers).status_code == 200
    inode = db.stat().st_ino
    with closing(sqlite3.connect(backup)) as source, closing(sqlite3.connect(db)) as dest:
        source.backup(dest)
    assert db.stat().st_ino == inode
    restored = create_app(tmp_path / "group.csv", None, db.parent, tmp_path / "cache").test_client()
    assert restored.get("/api/workspace").json["source_snapshot"] == model["source_snapshot"]
    assert restored.get(url + "/context", headers=headers).status_code == 409
    change = dict(status="Passed", operation_id="stale", review_revision=context["revision"])
    assert restored.put(url, headers=headers, json=change).status_code == 409
    assert restored.post(url + "/dismiss", headers=headers, json=change).status_code == 409
    assert restored.get(url + "/context").json["record"] is None
    assert restored.put(url, json=change).status_code == 200
