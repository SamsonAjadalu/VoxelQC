"""Offline recovery at the boundaries between local paths, staging and Slurm."""
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from serve_named_metadata import create_workspace
from test_remote import FakeConnection, workspace
from test_saved_queue import entry, load, start, table
from voxelqc import __main__ as cli, remote
from voxelqc.remote_config import remote_settings
from voxelqc.server import create_app
from voxelqc.state import default_state


@pytest.mark.parametrize("directory", [True, False])
def test_sign_in_cannot_redirect_history(tmp_path, monkeypatch, directory):
    for name in ("Dose", "Motion"):
        folder = tmp_path / name
        folder.mkdir()
        (folder / "w.yaml").write_text(yaml.safe_dump(workspace()))
    link = tmp_path / ("current" if directory else "current.yaml")
    suffix = "" if directory else "w.yaml"
    link.symlink_to(tmp_path / "Dose" / suffix)
    source = link / "w.yaml" if directory else link
    selected = []

    def sign_in(settings, config, path, **kwargs):
        link.unlink()
        link.symlink_to(tmp_path / "Motion" / suffix)
        selected.append(path.resolve())

    monkeypatch.setattr(remote, "launch_remote", sign_in)
    monkeypatch.setattr(sys, "argv", ["voxelqc", str(source)])
    cli.main()
    assert selected == [tmp_path / "Dose/w.yaml"]


class Shell:
    def shell(self, script):
        return subprocess.run(["bash", "-c", script], text=True, capture_output=True, check=True)


def test_inaccessible_history_is_not_absent(tmp_path):
    settings = remote_settings({**workspace()["remote"], "work_dir": str(tmp_path / "scratch")})
    source = tmp_path / "w.yaml"
    layout = remote.RemoteLayout(tmp_path, settings.version, source, str(tmp_path) + "/", "",
                                 work_dir=settings.work_dir)
    history = Path(layout.state)
    history.mkdir(parents=True)
    (history / "reviews.sqlite").touch()
    history.chmod(0o600)
    try:
        if os.access(history, os.X_OK):
            pytest.skip("Filesystem permits traversal")
        with pytest.raises(subprocess.CalledProcessError):
            remote.workspace_layout(Shell(), tmp_path, settings, source, str(tmp_path), "")
    finally:
        history.chmod(0o700)
    assert remote.workspace_layout(Shell(), tmp_path, settings, source, str(tmp_path), "").state == history


def test_legacy_history_access_errors_propagate(tmp_path, monkeypatch):
    legacy = tmp_path / ".local/share/neuroqc/reviews.sqlite"
    legacy.parent.mkdir(parents=True)
    legacy.touch()
    stat = Path.stat

    def denied(path, *args, **kwargs):
        if path == legacy:
            raise PermissionError("History inaccessible")
        return stat(path, *args, **kwargs)

    # Newer pathlib implementations collapse permission failures to False.
    monkeypatch.setattr(Path, "stat", denied)
    monkeypatch.setattr(Path, "is_file", lambda p: False)
    with pytest.raises(PermissionError):
        default_state(tmp_path)
    assert not (tmp_path / ".local/share/voxelqc").exists()


@pytest.mark.parametrize("event", ["late", "unknown", "ambiguous", "cancel_failed"])
def test_interrupted_scheduler_cleanup(tmp_path, event, monkeypatch, capsys):
    layout = remote.RemoteLayout(tmp_path, "0.2.0", tmp_path / "w.yaml", "/data", "", work_dir=tmp_path)
    monkeypatch.setattr(remote.time, "sleep", lambda _: None)
    calls = []

    class Scheduler:
        def run(self, args, **kwargs):
            calls.append(args)
            if args[0] == "scancel":
                if event == "cancel_failed":
                    return FakeConnection.result("", "Controller timeout", 1)
            if "--format=%A|%j" in args:
                assert "--user=reviewer" in args and f"--name={layout.job_name}" in args
                if event == "ambiguous":
                    return FakeConnection.result(f"8121|{layout.job_name}\n8122|{layout.job_name}")
                if event == "late" and len(calls) > 1:
                    return FakeConnection.result(f"8121|{layout.job_name}\n")
            return FakeConnection.result()

    known = "6104" if event == "cancel_failed" else None
    remote.cleanup(Scheduler(), layout, "reviewer", known, True)
    out, err = capsys.readouterr()
    assert calls[-1][0] == "rm"
    cancels = [c[1] for c in calls if c[0] == "scancel"]
    if event == "late":
        assert cancels == ["8121"]
    else:
        assert cancels == (["6104"] if known else [])
        assert (known or layout.job_name) in err and "confirm" in err
        assert "no longer" not in out


def test_immutable_remote_stages_keep_one_logical_queue(tmp_path):
    source = create_workspace(tmp_path)
    data = yaml.safe_load(source.read_text())
    data["dataset"] = {"root":str(tmp_path)}

    def open_stage(reverse, path=source):
        contents = yaml.safe_dump(data, sort_keys=reverse)
        layout = remote.RemoteLayout(tmp_path, "0.2.0", path, str(tmp_path), contents, work_dir=tmp_path)
        staged = Path(layout.config)
        staged.parent.mkdir(parents=True, exist_ok=True)
        if not staged.exists():
            staged.write_text(contents)
        client = create_app(staged, None, layout.state, layout.cache).test_client()
        return client, table(client, "Participants")

    client, view = open_stage(False)
    first = start(client, view, [entry(view, 0)]).json["queue"]
    client, reordered = open_stage(True)
    second = start(client, reordered, [entry(reordered, 1)]).json["queue"]
    assert second != first
    assert load(*open_stage(False)) == second
    assert load(*open_stage(True, tmp_path / "other.yaml")) is None


def test_concurrent_stages_cannot_submit_retired_ratings(tmp_path):
    source = create_workspace(tmp_path)
    data = yaml.safe_load(source.read_text())
    data["dataset"] = {"root": str(tmp_path)}

    def open_stage(choices):
        data["tasks"]["Anatomy"]["ratings"] = {"motion": {"name": "Motion", "choices": choices}}
        contents = yaml.safe_dump(data)
        layout = remote.RemoteLayout(tmp_path, "0.2.0", source, str(tmp_path), contents, work_dir=tmp_path)
        staged = Path(layout.config)
        staged.parent.mkdir(parents=True, exist_ok=True)
        if not staged.exists():
            staged.write_text(contents)
        client = create_app(staged, None, layout.state, layout.cache).test_client()
        workspace = client.get("/api/workspace").json
        url = "/api/review/" + workspace["tasks"][0]["cases"][0]["id"]
        revision = client.get(url + "/context").json["revision"]
        headers = {"X-VoxelQC-Workspace": workspace["workspace_key"],
                   "X-VoxelQC-Source-Snapshot": workspace["source_snapshot"], "Sec-Fetch-Site":"same-origin"}

        def rate(score):
            return client.put(url, headers=headers, json={
                "review_revision": revision, "ratings": {"motion": {"score":score}}})

        return client, url, rate

    older, _, rate_old = open_stage([0, 1])
    open_stage([0, 1])
    assert rate_old(0).status_code == 200
    current, url, rate_new = open_stage([10, 20])
    assert rate_new(1).status_code == 422
    assert rate_old(1).status_code == 409
    for endpoint in (url + "/context", "/api/export.csv", "/api/review-history.csv", "/api/workspace"):
        assert older.get(endpoint).status_code == 409
    assert current.get(url + "/context").json["record"]["ratings"]["motion"]["score"] == 0
    assert rate_new(20).status_code == 200
    reopened, _, _ = open_stage([10, 20])
    assert reopened.get(url + "/context").json["record"]["ratings"]["motion"]["score"] == 20
