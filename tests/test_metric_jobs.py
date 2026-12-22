import csv
import io
import time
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
            pytest.fail(response.json)
        time.sleep(.02)
    pytest.fail(f"Metric table did not reach {state}: {response.json}")


def test_metrics_link_exact_cases_cache_and_export(metric_workspace, monkeypatch):
    import voxelqc.metric_jobs as jobs
    config, state, cache = metric_workspace
    app = create_app(config, None, state, cache)
    client = app.test_client()
    manifest = client.get("/api/workspace").json
    name = manifest["generated_metric_tables"]["MRI"]
    task, = manifest["tasks"]
    assert name in manifest["group_tables"]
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
    query = {"task":name}
    exported = list(csv.DictReader(io.StringIO(client.get("/api/metrics/export.csv", query_string=query).text)))
    assert exported[0]["case_id"] == cases[0]["id"]
    provenance = client.get("/api/metrics/provenance.json", query_string=query).json
    assert provenance["inputs"][0]["sources"]["raw"][0].endswith("001/A/01/raw.nii.gz")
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
    assert client.get(url).json["generated"]["state"] == "stale"
    assert client.get("/api/group/queue", query_string=queue_query).status_code == 409
    assert client.get("/api/metrics/export.csv", query_string=query).status_code == 409
    client.post("/api/metrics/job", json={"task":name, "action":"start"})
    new_table = wait_for_table(client, url).json
    assert new_table["table_revision"] != table["table_revision"]
    assert called == ["image", "mask"]
    assert new_table["rows"][1]["values"]["Intensity / mean"] == "50.0"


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
