import csv
import gzip
import io
import json
import shutil
import time
from pathlib import Path
from threading import Event

import nibabel as nib
import numpy as np
import pytest

from voxelqc.metric_jobs import MetricJobs
from voxelqc.server import create_app


def save(path, values):
    path.parent.mkdir(parents=True, exist_ok=True)
    image = nib.Nifti1Image(np.asarray(values, dtype=np.float32), np.diag([2., 2., 2., 1.]))
    image.header.set_xyzt_units("mm")
    image.set_sform(image.affine, 1)
    image.set_qform(image.affine, 1)
    nib.save(image, path)


@pytest.fixture
def metric_workspace(tmp_path):
    config = tmp_path / "workspace.yaml"
    config.write_text('''metadata:
  file: metadata.csv
  subject_column: id
  session_column: visit
  run_column: scan
tasks:
  MRI:
    images:
      raw: {name: Raw scan, path: "{subject}/{session}/{run}/raw.nii.gz"}
      mask: {name: Mask, path: "{subject}/{session}/{run}/mask.nii.gz"}
    metrics:
      Intensity: {type: image, image: raw}
      Coverage: {type: mask, image: mask}
''')
    (tmp_path / "metadata.csv").write_text("id,visit,scan,site\n001,A,01,East\n001,A,02,East\n010,B,01,West\n")
    for case, scale in (("001/A/01", 1), ("001/A/02", 2), ("010/B/01", 3)):
        folder = tmp_path / case
        save(folder / "raw.nii.gz", np.arange(8).reshape((2, 2, 2)) * scale)
        if scale != 2:
            save(folder / "mask.nii.gz", np.ones((2, 2, 2)))
    return config, tmp_path / "state", tmp_path / "cache"


def wait_for_table(client, url, state="ready"):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        response = client.get(url)
        status = response.json["generated"]["state"]
        if status == state:
            return response
        if status == "failed" and state != "failed":
            pytest.fail(str(response.json))
        time.sleep(.02)
    pytest.fail(f"Metric table did not reach {state}: {response.json}")


def test_template_reinstall_preserves_queue_and_metrics_until_content_changes(tmp_path, monkeypatch):
    from voxelqc.reference_data import REFERENCE_FILES
    key = "mni152-2009c-asym-2mm"
    first = tmp_path / "first.nii.gz"
    second = tmp_path / "second.nii.gz"
    data = np.arange(8).reshape(2, 2, 2)
    save(first, data)
    save(tmp_path / "001/scan.nii.gz", data)
    shutil.copyfile(first, second)
    config = tmp_path / "workspace.yaml"
    (tmp_path / "info.csv").write_text("id,score\n001,5\n")
    config.write_text('''metadata:
  file: info.csv
  subject_column: id
tasks:
  Registration:
    images:
      template: {name: Template, reference: mni152-2009c-asym-2mm}
      scan: {name: Scan, path: "{subject}/scan.nii.gz"}
    metrics:
      Similarity: {type: correlation, images: [scan, template]}
''')

    def open_with(template):
        monkeypatch.setitem(REFERENCE_FILES, key, template)
        return create_app(config, None, tmp_path / "state", tmp_path / "cache").test_client()

    original = open_with(first)
    name = original.get("/api/workspace").json["generated_metric_tables"]["Registration"]
    generated = "/api/group/table?task=" + name
    imported = "/api/group/table?task=Registration"
    assert original.post("/api/metrics/job", json={"task": name, "action": "start"}).status_code == 200
    table = wait_for_table(original, generated).json
    case = table["rows"][0]["case_id"]
    assert float(table["rows"][0]["values"]["Similarity / pearson_r"]) == pytest.approx(1)
    queue = original.get(imported).json["table_revision"]
    relocated = open_with(second)
    assert relocated.get(imported).json["table_revision"] == queue
    assert relocated.get(generated).json["table_revision"] == table["table_revision"]
    assert relocated.get("/api/metrics/case/" + case).json["source_revisions"]["template"] == (
        relocated.get("/api/geometry/" + case).json["headers"]["template"]["source_revision"])
    save(second, -data)
    assert relocated.get(imported).json["table_revision"] != queue
    assert relocated.get(generated).json["generated"]["state"] == "stale"


def test_metrics_link_exact_cases_cache_and_export(metric_workspace, monkeypatch):
    import voxelqc.metric_jobs as jobs
    config, state, cache = metric_workspace
    app = create_app(config, None, state, cache)
    client = app.test_client()
    manifest = client.get("/api/workspace").json
    name = manifest["generated_metric_tables"]["MRI"]
    task, = manifest["tasks"]
    assert name in manifest["group_tables"]
    assert "Intensity / mean" in task["generated_metric_columns"]
    case_urls = ["/api/metrics/case/" + case["id"] for case in task["cases"]]
    assert client.get(case_urls[0]).json["state"] == "idle"
    assert all("Intensity / mean" not in case["meta"] for case in task["cases"])
    url = "/api/group/table?task=" + name
    assert client.get(url).status_code == 202
    assert app.extensions["metric_jobs"].cache.generated == 0
    assert client.post("/api/metrics/job", json={"task":name, "action":"start"}).status_code == 200
    response = wait_for_table(client, url)
    assert response.status_code == 200
    table = response.json
    assert table["generated"]["unavailable"] == 1
    assert "Intensity / mean" in table["numeric_fields"]
    assert "Coverage / volume" in table["numeric_fields"]
    mapped = {(row["values"]["subject"], row["values"]["session"], row["values"]["run"]):row for row in table["rows"]}
    for case in task["cases"]:
        row = mapped[tuple(case["key"])]
        assert row["case_id"] == case["id"]
        assert row["values"]["site"] == case["meta"]["site"]
    assert float(mapped[("001", "A", "01")]["values"]["Intensity / mean"]) == pytest.approx(3.5)
    assert "Missing images: mask" in mapped[("001", "A", "02")]["values"]["Coverage / status"]
    assert float(mapped[("010", "B", "01")]["values"]["Coverage / volume"]) == pytest.approx(.064)
    assert app.extensions["metric_jobs"].cache.generated == 5

    cases = client.get("/api/workspace").json["tasks"][0]["cases"]
    assert cases[0]["meta"]["Intensity / mean"] == "3.5"
    assert cases[0]["meta"]["site"] == "East"
    current = client.get(case_urls[0]).json
    assert current["state"] == "ready" and current["values"]["Intensity / mean"] == "3.5"
    assert "site" not in current["values"]
    assert current["review_revision"] == client.get("/api/review/" + cases[0]["id"] + "/context").json["revision"]
    assert current["source_revisions"]["raw"] == client.get("/api/geometry/" + cases[0]["id"]).json["headers"]["raw"]["source_revision"]
    chart_link = {"case":cases[1]["id"], "metric_task":name, "metric_revision":current["revision"]}
    redirect = client.get("/", query_string=chart_link)
    assert redirect.status_code == 302 and "metric_revision" not in redirect.location
    query = {"task":name}
    exported = list(csv.DictReader(io.StringIO(client.get("/api/metrics/export.csv", query_string=query).text)))
    assert exported[0]["case_id"] == cases[0]["id"]
    provenance = client.get("/api/metrics/provenance.json", query_string=query).json
    assert Path(provenance["inputs"][0]["sources"]["raw"][0]).as_posix().endswith("001/A/01/raw.nii.gz")
    assert provenance["rows"][0]["source_revision"] == exported[0]["source_revision"]
    queue_query = {**query, "table_key":table["table_key"], "table_revision":table["table_revision"]}
    assert client.get("/api/group/queue", query_string=queue_query).status_code == 200

    # The persisted ready table is usable on restart without reading voxels again.
    called = []
    original = jobs.calculate_metrics
    monkeypatch.setattr(jobs, "calculate_metrics", lambda *args: (called.append(args[0]["type"]), original(*args))[1])
    app = create_app(config, None, state, cache)
    client = app.test_client()
    assert client.get(url).json["table_revision"] == table["table_revision"]
    save(config.parent / "001/A/02/raw.nii.gz", np.full((2, 2, 2), 50))
    # Case navigation detects replacements before the Group QC page is opened.
    assert client.get(case_urls[1]).json["state"] == "stale"
    assert client.get(case_urls[0]).json["state"] == "stale"
    assert client.get("/api/metrics/status", query_string=query).json["state"] == "stale"
    assert client.get(url).json["generated"]["state"] == "stale"
    assert client.get("/", query_string=chart_link).status_code == 404
    assert client.get("/api/group/queue", query_string=queue_query).status_code == 409
    assert client.get("/api/metrics/export.csv", query_string=query).status_code == 409
    client.post("/api/metrics/job", json={"task":name, "action":"start"})
    new_table = wait_for_table(client, url).json
    assert new_table["table_revision"] != table["table_revision"]
    assert called == ["image", "mask"]
    assert new_table["rows"][1]["values"]["Intensity / mean"] == "50.0"
    assert client.get(case_urls[1]).json["values"]["Intensity / mean"] == "50.0"
    assert client.get("/api/metrics/export.csv", query_string={**query, "revision":current["revision"]}).status_code == 409


@pytest.mark.parametrize("field, value, detail", [
    ("compressed", None, "compressed volume"),
    ("truncated", None, "raw.nii.gz"),
    ("xyzt_units", 255, "xyzt_units"),
    ("xyzt_units", 58, "xyzt_units"),  # valid spatial units, invalid temporal units
    ("datatype", 443, "443"),
    ("mgh_type", 23, "23"),
    ("vox_offset", np.inf, "invalid image header"),
    ("srow_x", [1e20, 1e30, 0, 0], "Invalid spatial transform"),
    ("dim", [3, 0, 2, 2, 1, 1, 1, 1], "dimensions"),
])
def test_malformed_header_isolated_to_affected_measurements_and_image(metric_workspace, field, value, detail):
    config, state, cache = metric_workspace
    config.write_text(config.read_text() + "    ratings:\n      quality: {choices: [Good, Poor]}\n")
    path = config.parent / "001/A/01/raw.nii.gz"
    data = gzip.decompress(path.read_bytes())
    if field == "mgh_type":
        config.write_text(config.read_text().replace(
            '"{subject}/{session}/{run}/raw.nii.gz"',
            '["{subject}/{session}/{run}/raw.nii.gz", "{subject}/{session}/{run}/raw.mgz"]'))
        path.unlink()
        path = path.with_name("raw.mgz")
        nib.save(nib.MGHImage(np.ones((2, 2, 2), dtype=np.float32), np.eye(4)), path)
        data = bytearray(gzip.decompress(path.read_bytes()))
        np.frombuffer(data, dtype=nib.freesurfer.mghformat.header_dtype, count=1)["type"] = value
        path.write_bytes(gzip.compress(data))
    elif field == "compressed":
        # Invalid block type before NiBabel can even inspect the NIfTI header.
        compressed = bytearray(gzip.compress(data))
        compressed[10] |= 6
        path.write_bytes(compressed)
    elif field == "truncated":
        path.write_bytes(gzip.compress(data)[:13])
    else:
        data = bytearray(data)
        np.frombuffer(data, dtype=nib.Nifti1Header.template_dtype, count=1)[field] = value
        path.write_bytes(gzip.compress(data))

    client = create_app(config, None, state, cache).test_client()
    manifest = client.get("/api/workspace").json
    name = manifest["generated_metric_tables"]["MRI"]
    case = manifest["tasks"][0]["cases"][0]
    assert client.post("/api/metrics/job", json={"task":name, "action":"start"}).status_code == 200
    table = wait_for_table(client, "/api/group/table?task=" + name).json
    assert table["generated"]["completed"] == 3
    assert table["generated"]["unavailable"] == 2  # one missing mask and one malformed scan
    assert table["rows"][-1]["values"]["Intensity / mean"] == "10.5"
    affected = next(row["values"] for row in table["rows"] if row["case_id"] == case["id"])
    assert affected["Intensity / mean"] == ""
    assert affected["Intensity / status"].startswith("Unavailable")
    assert detail in affected["Intensity / status"]
    assert affected["Coverage / voxels"] == "8"

    geometry = client.get("/api/geometry/" + case["id"])
    assert geometry.status_code == 200
    assert set(geometry.json["headers"]) == {"mask"}
    assert detail in geometry.json["errors"]["raw"]
    # The Interactive viewer requests a converted volume for FreeSurfer files.
    asset = client.get(f"/api/volume/{case['id']}/image/raw.nii.gz" if path.suffix == ".mgz" else
                       f"/api/assets/{case['assets']['raw']}/{path.name}")
    assert asset.status_code == 422 and detail in asset.json["error"]
    review = "/api/review/" + case["id"]
    rating = {"ratings":{"quality":{"label":"Good"}}, "review_revision":geometry.json["review_revision"]}
    rejected = client.put(review, json=rating)
    assert rejected.status_code == 422 and detail in rejected.json["error"]
    assert client.get(review + "/context").json["record"] is None


def test_old_metric_version_invalidates_table_and_per_image_cache(metric_workspace, monkeypatch):
    import voxelqc.metric_jobs as jobs

    config, state, cache = metric_workspace
    with monkeypatch.context() as previous:
        previous.setattr(jobs, "METRIC_VERSION", 1)
        app = create_app(config, None, state, cache)
        client = app.test_client()
        name, = app.extensions["metric_jobs"].plans
        url = "/api/group/table?task=" + name
        request = {"task":name, "action":"start"}
        client.post("/api/metrics/job", json=request)
        old = wait_for_table(client, url).json
        cached = app.extensions["metric_jobs"].cache.generated

    app = create_app(config, None, state, cache)
    client = app.test_client()
    assert client.get(url).json["generated"]["state"] == "stale"
    client.post("/api/metrics/job", json=request)
    updated = wait_for_table(client, url).json
    assert old["generated"]["revision"] != updated["generated"]["revision"]
    assert app.extensions["metric_jobs"].cache.generated == cached > 0


def test_cancel_does_not_publish_partial_table(metric_workspace, monkeypatch):
    config, state, cache = metric_workspace
    app = create_app(config, None, state, cache)
    original = MetricJobs.measurement
    entered, release = Event(), Event()

    def blocked(self, spec, paths, revisions, check):
        entered.set()
        assert release.wait(5)
        check()
        return original(self, spec, paths, revisions, check)

    monkeypatch.setattr(MetricJobs, "measurement", blocked)
    client = app.test_client()
    name, = app.extensions["metric_jobs"].plans
    url = "/api/group/table?task=" + name
    try:
        client.post("/api/metrics/job", json={"task":name, "action":"start"})
        assert entered.wait(5)
        assert client.post("/api/metrics/job", json={"task":name, "action":"cancel"}).json["state"] == "cancelling"
        release.set()
        assert wait_for_table(client, url, "cancelled").status_code == 202
    finally:
        release.set()
    assert client.get("/api/metrics/export.csv", query_string={"task":name}).status_code == 409
    client.post("/api/metrics/job", json={"task":name, "action":"start"})
    assert wait_for_table(client, url).status_code == 200


def test_cached_measurements_and_table_cannot_be_relabelled(metric_workspace):
    config, state, cache = metric_workspace
    app = create_app(config, None, state, cache)
    client = app.test_client()
    jobs = app.extensions["metric_jobs"]
    name, = jobs.plans
    url = "/api/group/table?task=" + name
    client.post("/api/metrics/job", json={"task":name, "action":"start"})
    table = wait_for_table(client, url).json
    first = next(row for row in table["rows"] if row["values"]["subject"] == "001" and row["values"]["run"] == "01")
    assert first["values"]["Intensity / mean"] == "3.5"
    plan = jobs.plans[name]
    stored = json.loads(plan.path.read_text())
    stored["rows"][0]["values"]["Intensity / mean"] = "999"
    plan.path.write_text(json.dumps(stored))
    assert client.get(url).status_code == 202
    assert client.get("/api/metrics/export.csv", query_string={"task":name}).status_code == 409

    values = {}
    for path in jobs.cache.root.glob("*.json"):
        result = json.loads(path.read_text())["values"]
        if "mean" in result:
            values[result["mean"]] = path
    for suffix in ("", ".sha256"):
        shutil.copyfile(str(values[7.0]) + suffix, str(values[3.5]) + suffix)
    client.post("/api/metrics/job", json={"task":name, "action":"start"})
    restored = wait_for_table(client, url).json
    assert next(row for row in restored["rows"] if row["case_id"] == first["case_id"])["values"]["Intensity / mean"] == "3.5"


def test_generated_metrics_for_a_fixed_image_link_to_inspection_only(tmp_path):
    save(tmp_path / "contrast.nii", np.arange(8).reshape((2, 2, 2)))
    config = tmp_path / "workspace.yaml"
    config.write_text('''tasks:
  Analysis:
    images:
      raw: {name: Contrast, path: contrast.nii}
    metrics:
      Intensity: {type: image, image: raw}
''')
    client = create_app(config, None, tmp_path / "state", tmp_path / "cache").test_client()
    workspace = client.get("/api/workspace").json
    task, = workspace["tasks"]
    assert task["scope"] == "direct"
    name = workspace["generated_metric_tables"]["Analysis"]
    client.post("/api/metrics/job", json={"task":name, "action":"start"})
    row, = wait_for_table(client, "/api/group/table?task=" + name).json["rows"]
    assert row["case_id"] == task["cases"][0]["id"]
    assert row["reviewable"] is False
    assert row["values"]["Intensity / mean"] == "3.5"
    assert client.get("/", query_string={"case":row["case_id"]}).status_code == 200


def test_csv_downloads_escape_formula_like_text_without_changing_source_values(metric_workspace):
    config, state, cache = metric_workspace
    with (config.parent / "metadata.csv").open("w", newline="") as stream:
        csv.writer(stream).writerows([
            ["id", "visit", "scan", "=Site", "Signed", "Other"],
            ["001", "A", "01", "=1+1", "-2.5", "  ＝2+2"],
            ["001", "A", "02", "West", "+3e1", "@site"],
            ["010", "B", "01", "East", "0", "normal"],
        ])
    client = create_app(config, None, state, cache).test_client()
    workspace = client.get("/api/workspace").json
    name = workspace["generated_metric_tables"]["MRI"]
    case = workspace["tasks"][0]["cases"][0]
    assert client.post("/api/metrics/job", json={"task":name, "action":"start"}).status_code == 200
    table = wait_for_table(client, "/api/group/table?task=" + name).json
    assert table["rows"][0]["values"]["=Site"] == "=1+1"
    query = {"task":name}
    exported = list(csv.DictReader(io.StringIO(client.get("/api/metrics/export.csv", query_string=query).text)))
    assert exported[0]["'=Site"] == "'=1+1"
    assert exported[0]["Signed"] == "-2.5" and exported[1]["Signed"] == "+3e1"
    assert exported[0]["Other"] == "'  ＝2+2"
    assert exported[1]["Other"] == "'@site"
    provenance = client.get("/api/metrics/provenance.json", query_string=query).json
    assert provenance["rows"][0]["values"]["=Site"] == "=1+1"

    review = "/api/review/" + case["id"]
    revision = client.get(review + "/context").json["revision"]
    assert client.put(review, json={"status":"Flagged", "reason":"@issue", "notes":"=1+1",
                                    "review_revision":revision}).status_code == 200
    assert client.get("/api/workspace").json["reviews"][case["id"]]["notes"] == "=1+1"
    row = next(csv.DictReader(io.StringIO(client.get("/api/export.csv").text)))
    assert row["reason"] == "'@issue" and row["notes"] == "'=1+1"
    save(config.parent / "001/A/01/raw.nii.gz", np.full((2, 2, 2), 9))
    history = next(csv.DictReader(io.StringIO(client.get("/api/review-history.csv").text)))
    assert history["case_id"] == case["id"] and history["notes"] == "'=1+1"


def test_csv_header_escaping_preserves_distinct_columns(metric_workspace):
    config, state, cache = metric_workspace
    (config.parent / "metadata.csv").write_text(
        "id,visit,scan,=Site,'=Site,''=Site\n001,A,01,East,West,South\n")
    client = create_app(config, None, state, cache).test_client()
    name = client.get("/api/workspace").json["generated_metric_tables"]["MRI"]
    client.post("/api/metrics/job", json={"task": name, "action": "start"})
    table = wait_for_table(client, "/api/group/table?task=" + name).json
    assert table["rows"][0]["values"]["=Site"] == "East"
    csv_text = client.get("/api/metrics/export.csv", query_string={"task": name}).text
    rows = csv.DictReader(io.StringIO(csv_text))
    assert len(rows.fieldnames) == len(set(rows.fieldnames))
    row = next(rows)
    assert [row[k] for k in ("'''=Site", "'=Site", "''=Site")] == ["East", "West", "South"]


def test_generated_revision_identifies_published_outcome_not_only_inputs(metric_workspace):
    config, state, cache = metric_workspace
    app = create_app(config, None, state, cache)
    client = app.test_client()
    jobs = app.extensions["metric_jobs"]
    name, = jobs.plans
    url = "/api/group/table?task=" + name

    def compute():
        assert client.post("/api/metrics/job", json={"task":name, "action":"start"}).status_code == 200
        table = wait_for_table(client, url).json
        revision = table["generated"]["revision"]
        case = table["rows"][0]["case_id"]
        assert client.get("/api/metrics/case/" + case).json["revision"] == revision
        return revision, table["rows"][0]["values"]["Intensity / mean"]

    good, mean = compute()
    assert mean == "3.5"
    assert compute() == (good, mean)
    # Keep the table directory writable. Only measurement lookups fail.
    values = jobs.cache.root
    previous = values.with_suffix(".old")
    values.rename(previous)
    values.write_text("blocked")
    failed, mean = compute()
    assert mean == ""
    assert failed != good
    for path in ("export.csv", "provenance.json"):
        assert client.get("/api/metrics/" + path, query_string={"task":name, "revision":good}).status_code == 409
    values.unlink()
    previous.rename(values)
    assert compute() == (good, "3.5")
    restarted = create_app(config, None, state, cache).test_client()
    for path in ("export.csv", "provenance.json"):
        assert restarted.get("/api/metrics/" + path, query_string={"task":name, "revision":failed}).status_code == 409


def test_csv_signed_missing_measurements_preserve_literal_text_and_provenance(metric_workspace):
    config, state, cache = metric_workspace
    (config.parent / "metadata.csv").write_text(
        "id,visit,scan,SNR,site,source_id,FD\n001,A,01,+NaN,+NaN,-inf,+3e1\n"
        "001,A,02,-INFINITY,'-NaN,AA,-2.5\n010,B,01,2.5,East,BB,0\n")
    client = create_app(config, None, state, cache).test_client()
    task = client.get("/api/workspace").json["generated_metric_tables"]["MRI"]
    assert client.post("/api/metrics/job", json={"task":task, "action":"start"}).status_code == 200
    wait_for_table(client, "/api/group/table?task=" + task)
    query = {"task":task}
    rows = list(csv.DictReader(io.StringIO(client.get("/api/metrics/export.csv", query_string=query).text)))
    assert [row["SNR"] for row in rows] == ["NA", "NA", "2.5"]
    assert [row["site"] for row in rows] == ["'+NaN", "'-NaN", "East"]
    assert [row["FD"] for row in rows] == ["+3e1", "-2.5", "0"]
    assert rows[0]["source_id"] == "'-inf"
    provenance = client.get("/api/metrics/provenance.json", query_string=query).json
    assert [row["values"]["SNR"] for row in provenance["rows"]] == ["+NaN", "-INFINITY", "2.5"]
