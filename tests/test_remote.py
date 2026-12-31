import asyncio
import json
import shlex
import signal
import socket
import ssl
import subprocess
import sys
from pathlib import Path, PurePosixPath
from threading import Thread
from urllib.request import ProxyHandler, Request, build_opener

import pytest
import yaml
from werkzeug.serving import make_server

from voxelqc import __main__ as cli
from voxelqc import remote
from voxelqc.config import read_workspace_options
from voxelqc.remote_config import RemoteSettings, remote_document, remote_settings
from voxelqc.remote_transport import TLSRelay, check_viewer, client_tls, loopback_listener, make_credentials
from voxelqc.remote_worker import server_tls
from voxelqc.server import create_app


def workspace():
    return {
        "dataset":{"root":"/project/approved data"},
        "remote":{"host":"reviewer@narval.alliancecan.ca", "version":"0.1.1", "account":"def-lab",
                  "work_dir":"/scratch/reviewer/voxelqc"},
        "tasks":{"Review":{"images":{"t1":{"name":"T1", "path":"{subject}/anat.nii.gz"}}}}
    }


@pytest.mark.parametrize("overrides", [
    {"host":"-oProxyCommand=bad"}, {"host":"user@host; bad"}, {"version":">=0.1.1"},
    {"local_port":True}, {"local_port":65536}, {"cpus":0}, {"memory":"4G; bad"},
    {"work_dir":"relative"}, {"work_dir":"/data/../wrong"}, {"work_dir":"/scratch/%j"},
    {"work_dir":"//shared"}, {"work_dir":"/."}, {"work_dir":"/scratch/bad\npath"}, {"work_dir":42},
    {"time":"0:00:00"}, {"enabled":"yes"}, {"password":"secret"},
])
def test_remote_configuration_rejects_invalid_settings(overrides):
    with pytest.raises(ValueError):
        remote_settings({**workspace()["remote"], **overrides})


@pytest.mark.parametrize("overrides", [{}, {"work_dir":None}, {"work_dir":""}, {"work_dir":"   "}])
def test_work_dir_required_before_connecting(tmp_path, monkeypatch, capsys, overrides):
    document = workspace()
    document["remote"].pop("work_dir")
    document["remote"].update(overrides)
    source = tmp_path / "workspace.yaml"
    source.write_text(yaml.safe_dump(document))
    monkeypatch.setattr(remote, "launch_remote", lambda *a, **kw: pytest.fail("Started a remote launch"))
    monkeypatch.setattr("sys.argv", ["voxelqc", str(source)])
    with pytest.raises(SystemExit) as stopped:
        cli.main()
    assert stopped.value.code == 2
    error = capsys.readouterr().err
    assert "remote.work_dir" in error and "work_dir: /scratch/your-username/voxelqc" in error


def test_remote_configuration_disabled_and_backend_paths(tmp_path):
    document = workspace()
    settings = remote_settings(document["remote"])
    assert settings == RemoteSettings("reviewer@narval.alliancecan.ca", "0.1.1", "/scratch/reviewer/voxelqc", account="def-lab")
    assert remote_settings(None) is None and remote_settings(False) is None and remote_settings({"enabled":False}) is None
    backend = remote_document(document)
    assert "remote" not in backend and document["remote"]["version"] == "0.1.1"
    assert remote_document(document, "/scratch/another dataset")["dataset"]["root"] == "/scratch/another dataset"
    for path in ("relative", "~/shared", "/project/../outside", "/project/data\n"):
        with pytest.raises(ValueError, match="absolute dataset.root"):
            remote_document(document, path)
    path = tmp_path / "workspace.yaml"
    path.write_text(yaml.safe_dump({**document, "remote":{"enabled":False}}))
    assert read_workspace_options(path)[0]["root"] == "/project/approved data"
    path.write_text(yaml.safe_dump(document))
    with pytest.raises(ValueError, match="VoxelQC command"):
        read_workspace_options(path)


@pytest.mark.parametrize("platform", [sys.platform, "win32"])
def test_cli_remote_dispatches_before_touching_local_state(tmp_path, monkeypatch, platform):
    monkeypatch.setattr(sys, "platform", platform)
    path = tmp_path / "workspace.yaml"
    path.write_text(yaml.safe_dump(workspace()))
    calls = []
    monkeypatch.setattr(remote, "launch_remote", lambda *args, **kwargs: calls.append((args, kwargs)))
    monkeypatch.setattr(cli, "default_state", lambda *args: pytest.fail("Local review state was accessed"))
    monkeypatch.setattr("sys.argv", ["voxelqc", str(path), "--port", "8899"])
    cli.main()
    (args, kwargs), = calls
    assert args[0].host == "reviewer@narval.alliancecan.ca"
    assert args[1] == workspace() and args[2] == path
    assert kwargs == {"root":None, "port":8899, "command":["voxelqc", str(path), "--port", "8899"]}


class FakeCluster:
    """Exercise the real launcher decisions without authenticating to a cluster."""

    def __init__(self):
        self.commands = []
        self.connections = []
        self.installed = False
        self.fail_submit = False
        self.fail_job = False
        self.fail_login_probe = False
        self.queued = False
        self.job = "12345"
        self.queue_reads = 0
        self.queue_replies = []
        self.accounting_state = "FAILED"

    def connect(self, host, socket_path):
        connection = FakeConnection(self, host)
        self.connections.append(connection)
        return connection


class FakeConnection:
    def __init__(self, cluster, host):
        self.cluster, self.host = cluster, host
        self.closed = False

    def start(self):
        self.cluster.commands.append(("login", self.host))

    def close(self):
        self.closed = True

    def alive(self):
        return not self.closed

    @staticmethod
    def result(stdout="", stderr="", code=0):
        return subprocess.CompletedProcess([], code, stdout, stderr)

    def shell(self, script, **kwargs):
        c = self.cluster
        c.commands.append(("shell", script, kwargs))
        if "VOXELQC_HOME=" in script:
            return self.result("VOXELQC_HOME=/home/reviewer\nVOXELQC_USER=reviewer\n")
        if "VOXELQC_ENV=" in script:
            return self.result("VOXELQC_ENV=" + ("ready" if c.installed else "missing"))
        if "pip install" in script:
            c.installed = True
        if c.fail_login_probe and "work_dir_error()" in script:
            raise remote.RemoteError("Cannot use remote.work_dir /scratch/reviewer/voxelqc on the login node.")
        if script.find("sbatch --parsable") >= 0:
            c.queued = True
            c.queue_reads = 0
            if c.fail_submit:
                raise remote.RemoteError("SSH interrupted during submit")
            assert "VOXELQC_JOB=" in script
            return self.result("VOXELQC_JOB=" + c.job + ";narval\n")
        if "VOXELQC_READY=" in script:
            return self.result("VOXELQC_READY=" + json.dumps(
                {"job_id":c.job, "node":"nc123", "address":"10.20.0.2", "port":41321}))
        if "tail -n" in script:
            return self.result("Error opening workspace\n" if c.fail_job else "Finding workspace files…")
        return self.result()

    def run(self, arguments, **kwargs):
        c = self.cluster
        args = list(map(str, arguments))
        c.commands.append(("run", args, kwargs))
        if args[0] == "squeue":
            c.queue_reads += 1
            if not c.queued:
                return self.result()
            if "--format=%A|%j" in args:
                assert "--user=reviewer" in args
                name = next(arg.split("=", 1)[1] for arg in args if arg.startswith("--name="))
                return self.result(f"{c.job}|{name}\n")
            if c.queue_replies:
                reply = c.queue_replies.pop(0)
                if isinstance(reply, Exception):
                    raise reply
                return reply
            if c.fail_job:
                c.queued = False
                return self.result("FAILED|nc123|NonZeroExitCode\n")
            return self.result("PENDING||Priority\n" if c.queue_reads == 1 else "RUNNING|nc123|nc123\n")
        if args[0] == "sacct":
            return self.result(f"{c.job}|{c.accounting_state}|1:0\n")
        if args[0] == "scancel":
            assert args == ["scancel", c.job]
            c.queued = False
        return self.result()

    def forward(self, address, port):
        self.cluster.commands.append(("forward", address, port))
        return 46666


@pytest.fixture
def fake_launcher(monkeypatch):
    cluster, served = FakeCluster(), []
    monkeypatch.setattr(remote, "SSHConnection", cluster.connect)
    monkeypatch.setattr(remote.time, "sleep", lambda _: None)

    def credentials(directory):
        directory.mkdir()
        for name in ("ca.pem", "server.pem", "server.key", "client.key"):
            (directory / name).write_text("test identity " + name)

    async def serve(connection, layout, job, details, listener, tunnel_port, context):
        assert listener.getsockname()[0] == "127.0.0.1"
        assert job == cluster.job and details["node"] == "nc123" and tunnel_port == 46666
        served.append(layout)

    monkeypatch.setattr(remote, "make_credentials", credentials)
    monkeypatch.setattr(remote, "client_tls", lambda _: None)
    monkeypatch.setattr(remote, "serve_session", serve)
    return cluster, served


def test_compute_writable_directory_and_explicit_memory(tmp_path, fake_launcher):
    cluster, served = fake_launcher
    document = workspace()
    document["remote"].update(work_dir="/scratch/reviewer", memory="8G")
    settings = remote_settings(document["remote"])
    remote.launch_remote(settings, document, tmp_path / "workspace.yaml", ask=lambda _: "yes")
    layout, = served
    for path in (layout.state, layout.session, layout.cache, layout.config, layout.log):
        assert path.is_relative_to("/scratch/reviewer/.voxelqc")
    assert layout.environment.is_relative_to("/home/reviewer")
    login_probe = next(i for i, cmd in enumerate(cluster.commands) if "on the login node" in cmd[1])
    assert login_probe < next(i for i, cmd in enumerate(cluster.commands) if "sbatch --parsable" in cmd[1])
    submit = next(cmd for kind, cmd, *_ in cluster.commands if kind == "shell" and "sbatch --parsable" in cmd)
    assert "--mem=8G" in submit and f"--output={layout.log}" in submit


def test_unwritable_login_directory_prevents_submission(tmp_path, fake_launcher):
    cluster, served = fake_launcher
    cluster.installed = cluster.fail_login_probe = True
    document = workspace()
    with pytest.raises(remote.RemoteError, match="login node"):
        remote.launch_remote(remote_settings(document["remote"]), document, tmp_path / "workspace.yaml")
    assert not any(command[0] == "shell" and "sbatch" in command[1] for command in cluster.commands)
    assert not any(command[0] == "run" and command[1][0] == "rm" for command in cluster.commands)
    assert not served and cluster.connections[-1].closed


def test_interrupted_credential_upload_cleans_up_only_the_staged_session(tmp_path, fake_launcher, monkeypatch):
    cluster, served = fake_launcher
    cluster.installed = True
    shell = FakeConnection.shell

    def interrupt(self, script, **kwargs):
        if script.endswith("/server.key"):
            raise remote.RemoteError("Upload interrupted")
        return shell(self, script, **kwargs)

    monkeypatch.setattr(FakeConnection, "shell", interrupt)
    document = workspace()
    with pytest.raises(remote.RemoteError, match="Upload interrupted"):
        remote.launch_remote(remote_settings(document["remote"]), document, tmp_path / "workspace.yaml")
    (removed,) = [command[1] for command in cluster.commands if command[0] == "run"]
    assert removed[:3] == ["rm", "-f", "--"]
    assert [Path(path).name for path in removed[3:]] == ["server.key", "server.pem", "ca.pem"]
    assert not served and not cluster.queued and cluster.connections[-1].closed


@pytest.mark.parametrize("node", ["login", "compute"])
def test_real_write_probes_report_node_path_and_remedy(tmp_path, node):
    work_dir = tmp_path / "reviewer's workspace"
    settings = remote_settings(workspace()["remote"])
    layout = remote.RemoteLayout(tmp_path / "home", settings.version, tmp_path / "workspace.yaml",
                                 "/project/data", "yaml", work_dir=work_dir)
    login = remote.work_dir_check(layout, login=True)
    if node == "login":
        work_dir.write_text("existing file")
        script = login
    else:
        subprocess.run(["bash", "-c", login], check=True)
        # The login node sees a usable state directory. The compute mount does not.
        Path(layout.state).rmdir()
        Path(layout.state).write_text("unavailable mount")
        script = remote.batch_script(settings, layout)
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    assert result.returncode != 0 and f"on the {node} node" in result.stderr
    assert str(work_dir) in result.stderr and "writable from both login and compute nodes" in result.stderr
    assert not list(tmp_path.rglob(".voxelqc-write-*"))
    assert not Path(layout.ready).exists()


@pytest.mark.parametrize("node", ["login", "compute"])
@pytest.mark.parametrize("directory,mode", [
    ("work_dir", 0o775), ("work_dir", 0o702), ("work_dir", None),
    ("private", 0o755), ("private", None), ("workspaces", None),
    ("workspace", 0o710), ("configs", 0o704), ("state", None),
    ("cache_parent", 0o740), ("cache", None), ("sessions", None),
])
def test_reject_unsafe_work_directories_before_writing(tmp_path, node, directory, mode):
    layout = remote.RemoteLayout(tmp_path / "home", "0.1.1", tmp_path / "workspace.yaml",
                                 "/project/data", "yaml", work_dir=tmp_path / "reviewer's folder")
    paths = dict(work_dir=layout.work_dir, private=layout.private, workspaces=layout.state.parent.parent,
                 workspace=layout.state.parent, configs=layout.config.parent, state=layout.state,
                 cache_parent=layout.cache.parent, cache=layout.cache, sessions=layout.session.parent)
    path = Path(paths[directory])
    if node == "compute":
        subprocess.run(["bash", "-c", remote.work_dir_check(layout, login=True)], check=True)
    else:
        for parent in reversed(path.parents):
            if parent.is_relative_to(layout.work_dir):
                parent.mkdir(mode=0o700)
    if mode is None:
        target = tmp_path / "other"
        if path.exists():
            path.rename(target)
        else:
            target.mkdir(mode=0o700)
        path.symlink_to(target)
    else:
        path.mkdir(exist_ok=True)
        path.chmod(mode)
    before = set(path.rglob("*"))
    script = remote.work_dir_check(layout, login=node == "login")
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    assert result.returncode != 0 and f"on the {node} node" in result.stderr
    assert str(path) in result.stderr and "writable from both login and compute nodes" in result.stderr
    if mode is None:
        assert path.is_symlink()
    else:
        assert path.stat().st_mode & 0o777 == mode
    assert set(path.rglob("*")) == before


def test_work_directory_allows_readable_parent_and_cluster_mount_alias(tmp_path):
    mount = tmp_path / "cluster"
    mount.mkdir()
    alias = tmp_path / "scratch"
    alias.symlink_to(mount)
    work_dir = alias / "reviewer"
    work_dir.mkdir()
    work_dir.chmod(0o755)
    layout = remote.RemoteLayout(tmp_path / "home", "0.1.1", tmp_path / "workspace.yaml",
                                 "/project/data", "yaml", work_dir=work_dir)
    for login in (True, False):
        subprocess.run(["bash", "-c", remote.work_dir_check(layout, login=login)], check=True)
    assert work_dir.stat().st_mode & 0o777 == 0o755
    assert Path(layout.private).stat().st_mode & 0o777 == 0o700


def test_decline_then_install_and_reuse_private_workspace(tmp_path, fake_launcher, capsys):
    cluster, served = fake_launcher
    document = workspace()
    settings = remote_settings(document["remote"])
    source = tmp_path / "local.yaml"
    source.write_text(yaml.safe_dump(document))
    remote.launch_remote(settings, document, source, ask=lambda prompt: "No")
    assert len(cluster.commands) == 4   # login, home, dataset permissions, read-only environment probe
    assert not cluster.installed and not served
    assert cluster.connections[0].closed
    assert "before installing or staging" in capsys.readouterr().out

    cluster.commands.clear()
    prompts = []
    remote.launch_remote(settings, document, source, ask=lambda prompt: prompts.append(prompt) or "yes")
    assert len(prompts) == 1 and cluster.installed
    assert len(served) == 1 and cluster.connections[-1].closed and not cluster.queued
    layout = served[0]
    assert "/home/reviewer/.local/share/voxelqc/remote/environments/0.1.1" in prompts[0]
    uploads = [(command[1], command[2]["data"]) for command in cluster.commands
               if command[0] == "shell" and "data" in command[2]]
    assert len(uploads) == 6
    config_upload = next(content for script, content in uploads if script.endswith("workspace.yaml"))
    assert yaml.safe_load(config_upload) == remote_document(document)
    assert not any(script.endswith("client.key") for script, _ in uploads)
    batch = next(content for script, content in uploads if script.endswith("batch.sh"))
    assert str(layout.environment / "bin/python") in batch and str(layout.state) in batch
    assert "exec" in batch and "remote_worker" not in batch
    assert subprocess.run(["bash", "-n"], input=batch, text=True, capture_output=True).returncode == 0
    submit = next(command[1] for command in cluster.commands if command[0] == "shell" and "sbatch --parsable" in command[1])
    assert "--mem=" not in submit
    assert "--account=def-lab" in submit and "--cpus-per-task=2" in submit
    assert ("forward", "10.20.0.2", 41321) in cluster.commands
    assert any(command[0] == "run" and command[1] == ["scancel", cluster.job] for command in cluster.commands)

    cluster.commands.clear()
    remote.launch_remote(settings, document, source, ask=lambda prompt: pytest.fail("Reused package prompted again"))
    assert not any(command[0] == "shell" and "pip install" in command[1] for command in cluster.commands)
    later = served[1]
    assert later.session != layout.session and later.config == layout.config and later.state == layout.state
    changed = remote.RemoteLayout(PurePosixPath("/home/reviewer"), settings.version, source,
                                  document["dataset"]["root"], "changed YAML", work_dir=settings.work_dir)
    assert changed.state == layout.state and changed.config != layout.config
    second_user = remote.RemoteLayout(PurePosixPath("/home/other"), settings.version, source,
                                     document["dataset"]["root"], config_upload, work_dir="/scratch/other/voxelqc")
    assert second_user.state != layout.state and str(second_user.state).startswith("/scratch/other/voxelqc/")
    assert second_user.environment.is_relative_to("/home/other/")


def test_remote_queue_workspace_is_stable_across_root_aliases(tmp_path, fake_launcher):
    cluster, served = fake_launcher
    cluster.installed = True
    document = workspace()
    source = tmp_path / "workspace.yaml"
    source.write_text(yaml.safe_dump(document))
    settings = remote_settings(document["remote"])
    base = document["dataset"]["root"]
    for path in (None, base + "/", base + "/./"):
        remote.launch_remote(settings, document, source, root=path)
    # The saved queue's key includes the staged config path as well as the state.
    assert len(served) == 3
    assert len({layout.state for layout in served}) == 1
    assert len({layout.config for layout in served}) == 1
    assert document["dataset"]["root"] == base


@pytest.mark.parametrize("lost_submission", [False, True])
def test_remote_failure_cancels_only_its_own_slurm_job(tmp_path, fake_launcher, lost_submission):
    cluster, served = fake_launcher
    cluster.installed = True
    cluster.fail_submit, cluster.fail_job = lost_submission, not lost_submission
    document = workspace()
    source = tmp_path / "workspace.yaml"
    source.write_text(yaml.safe_dump(document))
    with pytest.raises(remote.RemoteError, match="SSH interrupted" if lost_submission else "FAILED"):
        remote.launch_remote(remote_settings(document["remote"]), document, source)
    assert not served and not cluster.queued and cluster.connections[-1].closed
    cancelled = [command[1] for command in cluster.commands if command[0] == "run" and command[1][0] == "scancel"]
    assert cancelled == ([["scancel", cluster.job]] if lost_submission else [])


def test_numeric_login_banner_cannot_choose_a_slurm_job(tmp_path):
    layout = remote.RemoteLayout(tmp_path, "1.0", tmp_path / "w.yaml", "/data", "yaml",
                                 work_dir=tmp_path / "reviewer's files")
    Path(layout.session).mkdir(parents=True)

    class Login:
        def shell(self, script):
            # Reproduce cluster output without invoking a real scheduler.
            return subprocess.run(["bash", "-c", "echo 730; sbatch() { echo '555;cluster'; }; " + script],
                                  text=True, capture_output=True, check=True)

        def run(self, args):
            assert args == ["squeue", "--noheader", "--user=reviewer", f"--name={layout.job_name}", "--format=%A|%j"]
            return FakeConnection.result(f"730\n456|other\n555|{layout.job_name}\n")

    ssh = Login()
    assert remote.recover_job(ssh, layout, "reviewer") == "555"
    assert remote.submit(ssh, remote_settings(workspace()["remote"]), layout) == "555"


def test_startup_retries_queue_errors_without_resubmitting(tmp_path, fake_launcher, monkeypatch, capsys):
    cluster, served = fake_launcher
    cluster.installed = True
    cluster.accounting_state = "RUNNING"
    unavailable = FakeConnection.result(stderr="Controller busy", code=1)
    cluster.queue_replies = [unavailable, FakeConnection.result("PENDING||Priority\n"),
                             remote.RemoteError("SSH command timed out: squeue"), FakeConnection.result(),
                             FakeConnection.result("RUNNING|nc123|nc123\n")]
    sleeps = []
    monkeypatch.setattr(remote.time, "sleep", sleeps.append)
    document = workspace()
    remote.launch_remote(remote_settings(document["remote"]), document, tmp_path / "workspace.yaml")
    assert sleeps == [3, 3, 3, 3]  # Retry, normal pending poll, two retries after the successful poll.
    assert len(served) == 1 and not cluster.queue_replies
    assert sum(cmd[0] == "shell" and "sbatch --parsable" in cmd[1] for cmd in cluster.commands) == 1
    assert sum(cmd[0] == "run" and cmd[1][0] == "sacct" for cmd in cluster.commands) == 1
    messages = capsys.readouterr()
    assert messages.err.count("Retrying in 3 seconds") == 3
    assert messages.out.count("Slurm status restored for job 12345") == 2


def test_live_session_retries_then_stops_on_confirmed_timeout(tmp_path, fake_launcher, monkeypatch):
    cluster, _ = fake_launcher
    cluster.installed = True
    cluster.accounting_state = "RUNNING"
    delays = []

    async def sleep(seconds):
        delays.append(seconds)
        assert len(delays) <= 6

    async def monitor(connection, layout, job, *args):
        unavailable = connection.result(stderr="Controller busy", code=1)
        cluster.queue_replies = [connection.result(), connection.result("RUNNING|nc123|nc123\n"),
                                 unavailable, unavailable, connection.result("SUSPENDED|nc123|nc123\n"),
                                 connection.result("TIMEOUT|nc123|TimeLimit\n")]
        monkeypatch.setattr(remote.asyncio, "sleep", sleep)
        await remote.monitor_session(connection, layout, job)

    monkeypatch.setattr(remote, "serve_session", monitor)
    document = workspace()
    with pytest.raises(remote.RemoteError, match="Slurm confirmed that job 12345 timed out"):
        remote.launch_remote(remote_settings(document["remote"]), document, tmp_path / "workspace.yaml")
    assert delays == [15, 3, 15, 3, 3, 15]
    commands = [cmd[1][0] for cmd in cluster.commands if cmd[0] == "run"]
    assert commands.count("sacct") == 1 and "scancel" not in commands


def test_monitor_can_be_stopped_during_retry_delay(fake_launcher, monkeypatch):
    cluster, _ = fake_launcher
    connection = cluster.connect("example", None)
    cluster.queued = True
    cluster.queue_replies = [connection.result(stderr="Controller busy", code=1)]

    async def exercise():
        retry = asyncio.Event()

        async def sleep(seconds):
            if seconds == 3:
                retry.set()
                await asyncio.Event().wait()

        monkeypatch.setattr(remote.asyncio, "sleep", sleep)
        monitor = asyncio.create_task(remote.monitor_session(connection, None, cluster.job))
        await asyncio.wait_for(retry.wait(), timeout=3)
        monitor.cancel()
        with pytest.raises(asyncio.CancelledError):
            await monitor

    asyncio.run(exercise())
    assert cluster.queue_reads == 1


@pytest.mark.parametrize("phase", ["startup", "monitor"])
@pytest.mark.parametrize("accounting", ["RUNNING", "TIMEOUT"])
def test_persistent_queue_errors_are_bounded_and_check_accounting(
        tmp_path, fake_launcher, monkeypatch, phase, accounting):
    cluster, _ = fake_launcher
    cluster.installed = True
    cluster.accounting_state = accounting
    unavailable = FakeConnection.result(stderr="Controller unavailable", code=1)
    delays = []

    async def sleep(seconds):
        delays.append(seconds)
        assert len(delays) <= 3

    async def monitor(connection, layout, job, *args):
        assert phase == "monitor"
        cluster.queue_replies = [unavailable] * 4
        monkeypatch.setattr(remote.asyncio, "sleep", sleep)
        await remote.monitor_session(connection, layout, job)

    if phase == "startup":
        cluster.queue_replies = [unavailable] * 4
        monkeypatch.setattr(remote.time, "sleep", delays.append)
    monkeypatch.setattr(remote, "serve_session", monitor)
    document = workspace()
    with pytest.raises(remote.RemoteError) as stopped:
        remote.launch_remote(remote_settings(document["remote"]), document, tmp_path / "workspace.yaml")
    assert delays == ([3, 3] if phase == "startup" else [15, 3, 3])
    assert cluster.queue_replies == [unavailable]
    commands = [cmd[1][0] for cmd in cluster.commands if cmd[0] == "run"]
    assert commands.count("sacct") == 1 and commands[-1] == "rm"
    assert "Reopen the same YAML" in str(stopped.value)
    if accounting == "TIMEOUT":
        assert "Slurm confirmed that job 12345 timed out" in str(stopped.value)
        assert "scancel" not in commands
    else:
        assert "Slurm status failed after 3 attempts" in str(stopped.value)
        assert "Controller unavailable" in str(stopped.value)
        assert "has not confirmed" in str(stopped.value)
        assert commands.count("scancel") == 1


@pytest.mark.parametrize("phase", ["startup", "monitor"])
def test_ssh_loss_during_queue_check_skips_retries(fake_launcher, monkeypatch, phase):
    cluster, _ = fake_launcher
    connection = cluster.connect("example", None)
    cluster.queued = True
    delays = []

    def disconnect(arguments, **kwargs):
        assert arguments[0] == "squeue"
        connection.close()
        return connection.result(stderr="Connection closed", code=255)

    async def sleep(seconds):
        delays.append(seconds)

    monkeypatch.setattr(connection, "run", disconnect)
    monkeypatch.setattr(remote.time, "sleep", delays.append)
    monkeypatch.setattr(remote.asyncio, "sleep", sleep)
    with pytest.raises(remote.RemoteError, match="The SSH connection was lost"):
        if phase == "startup":
            remote.wait_ready(connection, None, cluster.job)
        else:
            asyncio.run(remote.monitor_session(connection, None, cluster.job))
    assert delays == ([] if phase == "startup" else [15])


@pytest.mark.parametrize("outcome", ["disconnected", "accounting_missing", "accounting_failed", "timeout",
                                     "completing", "queue_timeout"])
def test_session_recovery_distinguishes_contact_loss_and_confirmed_timeout(
        tmp_path, fake_launcher, monkeypatch, capsys, outcome):
    cluster, _ = fake_launcher
    cluster.installed = True
    source = tmp_path / "reviewer's workspace.yaml"
    source.write_text(yaml.safe_dump(workspace()))
    argv = ["voxelqc", "--port", "0", str(source), "--root", "/project/new scans"]
    relaunch = argv
    if outcome == "timeout":
        argv[0] = "/checkout/voxelqc/__main__.py"
        relaunch = [sys.executable, "-m", "voxelqc", *argv[1:]]
    monkeypatch.setattr("sys.argv", argv)

    async def monitor(connection, layout, job, *args):
        if outcome == "disconnected":
            connection.close()
        else:
            cluster.queued = False
            if outcome == "queue_timeout":
                monkeypatch.setattr(remote, "queue_status", lambda *a: ("TIMEOUT", "nc123", "TimeLimit"))
            else:
                if outcome == "completing":
                    monkeypatch.setattr(remote, "queue_status", lambda *a: ("COMPLETING", "nc123", "nc123"))
                run = connection.run

                def accounting(arguments, **kwargs):
                    if arguments[0] == "sacct":
                        if outcome == "accounting_failed":
                            return connection.result(job + "|TIMEOUT|0:0\n", "Accounting unavailable", 1)
                        rows = "999|TIMEOUT|1:0\n" + (job + "|TIMEOUT|0:0\n" if outcome != "accounting_missing" else "")
                        return connection.result(rows)
                    return run(arguments, **kwargs)

                monkeypatch.setattr(connection, "run", accounting)
        waits = []

        async def sleep(seconds):
            waits.append(seconds)
            assert len(waits) <= 3

        monkeypatch.setattr(remote.asyncio, "sleep", sleep)
        await remote.monitor_session(connection, layout, job)

    monkeypatch.setattr(remote, "serve_session", monitor)
    with pytest.raises(SystemExit) as stopped:
        cli.main()
    assert stopped.value.code == 2 and cluster.connections[-1].closed
    error = capsys.readouterr().err
    if outcome in {"timeout", "queue_timeout", "completing"}:
        assert "Slurm confirmed that job 12345 timed out (TIMEOUT)" in error
        assert not any(command[0] == "run" and command[1][0] == "scancel" for command in cluster.commands)
    else:
        assert "Lost contact" in error and "has not confirmed" in error and "timed out" not in error
    assert shlex.join(relaunch) in error
    assert "/project/new scans" in error and "/scratch/reviewer/voxelqc" in error
    assert "Copy pending notes" in error and "Only reviews that reached the server" in error


@pytest.mark.parametrize("directory", [False, True])
@pytest.mark.parametrize("invocation", ["console", "module", "root_equals"])
def test_recovery_command_reopens_original_history_after_shortcut_moves(
        tmp_path, fake_launcher, monkeypatch, capsys, directory, invocation):
    cluster, served = fake_launcher
    cluster.installed = True
    for folder in ("reviewer's first", "second"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "study.yaml").write_text(yaml.safe_dump(workspace()))
    original = tmp_path / "reviewer's first/study.yaml"
    other = tmp_path / "second/study.yaml"
    shortcut = tmp_path / ("current" if directory else "current.yaml")
    shortcut.symlink_to(original.parent if directory else original)
    monkeypatch.chdir(tmp_path)
    alias = "current/study.yaml" if directory else "current.yaml"
    root = "/project/reviewer's scans/"
    command = ["voxelqc", alias, "--port", "0"]
    if invocation == "module":
        command = ["/checkout/voxelqc/__main__.py", "--root", root, "--port", "0", alias]
    elif invocation == "root_equals":
        command = ["voxelqc", "--root=" + root, "--port=0", "--", alias]

    async def disconnect(ssh, layout, *args):
        served.append(layout)
        if len(served) == 1:
            shortcut.unlink()
            shortcut.symlink_to(other.parent if directory else other)
            raise remote.RemoteError("SSH disconnected")

    monkeypatch.setattr(remote, "serve_session", disconnect)
    monkeypatch.setattr(sys, "argv", command)
    with pytest.raises(SystemExit) as stopped:
        cli.main()
    assert stopped.value.code == 2
    error = capsys.readouterr().err
    retry = shlex.split(error.split("From the same local directory, run\n  ")[1].splitlines()[0])
    if invocation == "module":
        assert retry[:3] == [sys.executable, "-m", "voxelqc"]
        retry = [command[0], *retry[3:]]
    else:
        assert retry[0] == "voxelqc"
    monkeypatch.setattr(sys, "argv", retry)
    cli.main()
    monkeypatch.setattr(sys, "argv", command)
    cli.main()
    first, recovered, redirected = served
    assert recovered.state == first.state != redirected.state
    assert recovered.config == first.config
    assert str(original) in retry
    assert "--port" in retry and retry[retry.index("--port") + 1] == "0"
    if invocation != "console":
        assert "--root" in retry and retry[retry.index("--root") + 1] == root


@pytest.mark.parametrize("redirect", [False, True])
def test_no_misdirected_recovery_command_when_original_cannot_be_launched(
        tmp_path, fake_launcher, monkeypatch, capsys, redirect):
    cluster, _ = fake_launcher
    cluster.installed = True
    source = tmp_path / ("first.yaml" if redirect else "first.config")
    source.write_text(yaml.safe_dump(workspace()))
    shortcut = tmp_path / "current.yaml"
    shortcut.symlink_to(source)

    async def disconnect(*args):
        if redirect:
            source.rename(tmp_path / "original.yaml")
            other = tmp_path / "second.yaml"
            other.write_text(yaml.safe_dump(workspace()))
            source.symlink_to(other)
        else:
            shortcut.unlink()
        raise remote.RemoteError("SSH disconnected")

    monkeypatch.setattr(remote, "serve_session", disconnect)
    monkeypatch.setattr(sys, "argv", ["voxelqc", str(shortcut)])
    with pytest.raises(SystemExit) as stopped:
        cli.main()
    assert stopped.value.code == 2
    error = capsys.readouterr().err
    assert "SSH disconnected" in error and str(source) in error
    assert "From the same local directory, run" not in error
    assert cluster.connections[-1].closed and not cluster.queued


@pytest.mark.parametrize("edit", ["work_dir", "host", "disabled", "root", "task", "malformed", "missing",
                                  "formatting", "overridden_root"])
def test_recovery_after_replacing_yaml_at_the_same_path(
        tmp_path, fake_launcher, monkeypatch, capsys, edit):
    cluster, served = fake_launcher
    cluster.installed = True
    source = tmp_path / "study.yaml"
    document = workspace()
    source.write_text(yaml.safe_dump(document))
    command = ["voxelqc", str(source)]
    if edit == "overridden_root":
        command.extend(["--root", "/project/override/"])

    async def disconnect(connection, layout, *args):
        served.append(layout)
        if len(served) > 1:
            return
        if edit == "work_dir":
            document["remote"]["work_dir"] = "/scratch/another"
        elif edit == "host":
            document["remote"]["host"] = "other-cluster"
        elif edit == "disabled":
            document["remote"] = False
        elif edit in {"root", "overridden_root"}:
            document["dataset"]["root"] = "/project/another"
        elif edit == "task":
            document["tasks"]["Second review"] = document["tasks"].pop("Review")
        if edit == "missing":
            source.unlink()
        else:
            replacement = tmp_path / "new.yaml"
            replacement.write_text("remote: [" if edit == "malformed" else
                                   "# Edited\n" + yaml.safe_dump(document, default_flow_style=True))
            replacement.replace(source)
        raise remote.RemoteError("SSH disconnected")

    monkeypatch.setattr(remote, "serve_session", disconnect)
    monkeypatch.setattr(sys, "argv", command)
    with pytest.raises(SystemExit) as stopped:
        cli.main()
    assert stopped.value.code == 2
    error = capsys.readouterr().err
    assert "SSH disconnected" in error and "Copy pending notes" in error
    assert cluster.connections[-1].closed and not cluster.queued
    marker = "From the same local directory, run\n  "
    if edit in {"formatting", "overridden_root"}:
        retry = shlex.split(error.split(marker)[1].splitlines()[0])
        monkeypatch.setattr(sys, "argv", retry)
        cli.main()
        first, recovered = served
        assert (first.state, first.config) == (recovered.state, recovered.config)
    else:
        assert marker not in error
        assert "Restore the original workspace" in error and str(source) in error


@pytest.mark.parametrize("timing", ["after_parsing", "during_sign_in"])
def test_direct_path_redirected_at_launch_cannot_select_another_history(
        tmp_path, fake_launcher, monkeypatch, capsys, timing):
    from voxelqc import workspace_yaml

    cluster, served = fake_launcher
    cluster.installed = True
    first, second = tmp_path / "first.yaml", tmp_path / "second.yaml"
    for path in (first, second):
        path.write_text(yaml.safe_dump(workspace()))

    def redirect():
        first.rename(tmp_path / "original.yaml")
        first.symlink_to(second)

    parse = workspace_yaml.yaml_document

    def read_then_redirect(path):
        data = parse(path)
        if path == first:
            redirect()
        return data

    if timing == "after_parsing":
        monkeypatch.setattr(workspace_yaml, "yaml_document", read_then_redirect)
    else:
        monkeypatch.setattr(FakeConnection, "start", lambda self: redirect())
    monkeypatch.setattr(sys, "argv", ["voxelqc", str(first)])
    with pytest.raises(SystemExit) as stopped:
        cli.main()
    assert stopped.value.code == 2 and "workspace path changed" in capsys.readouterr().err
    assert not served and all(ssh.closed for ssh in cluster.connections)
    assert not any(cmd[0] == "shell" and "sbatch" in cmd[1] for cmd in cluster.commands)


def test_unreadable_remote_diagnostics_keep_terminal_status_and_cleanup(tmp_path, monkeypatch):
    connection = remote.SSHConnection("test.invalid", tmp_path / "socket")
    layout = remote.RemoteLayout(tmp_path, "1.0", tmp_path / "w.yaml", "/data", "yaml",
                                 work_dir=tmp_path)
    commands = []

    def run(command, **kwargs):
        arguments = shlex.split(command[-1])
        commands.append(arguments)
        if arguments[0] in {"scancel", "bash"}:
            raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")
        return subprocess.CompletedProcess(command, 0, b"", b"")

    monkeypatch.setattr(remote.subprocess, "run", run)
    failure = remote.job_failure(connection, "555", layout, "FAILED")
    assert isinstance(failure, remote.JobEnded)
    assert "FAILED" in str(failure) and "Could not read the job log" in str(failure)
    remote.cleanup(connection, layout, "user", "555", attempted=True)
    assert commands[-1][:3] == ["rm", "-f", "--"]
    assert [Path(path).name for path in commands[-1][3:]] == ["server.key", "server.pem", "ca.pem"]


def test_openssh_commands_keep_authentication_and_forwarding_local(tmp_path, monkeypatch):
    commands = []
    control = tmp_path / "socket"
    control.touch()

    def run(command, **kwargs):
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, b"", b"")

    monkeypatch.setattr(remote.subprocess, "run", run)
    connection = remote.SSHConnection("user@narval.alliancecan.ca", control)
    connection.start()
    assert "-f" in commands[-1] and "BatchMode=yes" not in commands[-1]
    assert "StrictHostKeyChecking=no" not in commands[-1]
    connection.run(["cat", "/project/path with spaces"])
    assert shlex.split(commands[-1][-1]) == ["cat", "/project/path with spaces"]
    assert "BatchMode=yes" in commands[-1]
    port = connection.forward("10.20.0.2", 12345)
    assert f"127.0.0.1:{port}:10.20.0.2:12345" in commands[-1]
    assert "-O" in commands[-1] and "forward" in commands[-1]
    connection.close()
    assert "exit" in commands[-1]


def test_terminal_shutdown_has_the_same_cleanup_path_as_interrupt():
    previous = signal.getsignal(signal.SIGTERM)
    with remote.stop_signals():
        with pytest.raises(KeyboardInterrupt):
            signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
    assert signal.getsignal(signal.SIGTERM) == previous


@pytest.mark.parametrize("change", [
    {"job_id":"321"}, {"node":"nc456"}, {"port":0}, {"address":"127.0.0.1"},
])
def test_launcher_rejects_readiness_for_another_job_or_invalid_endpoint(tmp_path, change):
    class ReadyFile:
        def shell(self, script):
            data = {"job_id":"123", "node":"nc123", "address":"10.0.0.1", "port":45678, **change}
            return subprocess.CompletedProcess([], 0, "VOXELQC_READY=" + json.dumps(data), "")

    layout = remote.RemoteLayout(PurePosixPath("/home/user"), "0.1.1", tmp_path / "workspace.yaml",
                                 "/project/data", "yaml", work_dir="/scratch/user")
    with pytest.raises(remote.RemoteError, match="Unexpected readiness"):
        remote.ready_details(ReadyFile(), layout, "123", "nc123")


def test_busy_preferred_port_is_reported_before_connecting(tmp_path, monkeypatch):
    document = workspace()
    path = tmp_path / "workspace.yaml"
    path.write_text(yaml.safe_dump(document))
    monkeypatch.setattr(remote, "SSHConnection", lambda *args: pytest.fail("Connected before reserving the port"))
    with loopback_listener(0) as occupied:
        with pytest.raises(OSError):
            remote.launch_remote(remote_settings(document["remote"]), document, path, port=occupied.getsockname()[1])


class LocalShell:
    def shell(self, script, **kwargs):
        result = subprocess.run(["bash", "-c", script], input=kwargs.get("data"),
                                text=True, capture_output=True)
        assert result.returncode == 0, result.stderr
        return result


def test_dataset_spelling_preserves_existing_review_history(tmp_path, capsys, monkeypatch):
    home = tmp_path / "home"
    data = tmp_path / "reviewer's scans"
    data.mkdir()
    settings = remote_settings({**workspace()["remote"], "work_dir": str(tmp_path / "work")})
    source = tmp_path / "workspace.yaml"

    def locate(path):
        return remote.workspace_layout(LocalShell(), home, settings, source, path, "yaml").state

    base = str(data)
    state = locate(base)
    assert locate(base + "/") == locate(base + "/./") == state
    assert not Path(settings.work_dir).exists()
    # A pre-existing slash-based database must still be found, without moving it.
    legacy = remote.RemoteLayout(home, settings.version, source, base + "/", "yaml",
                                work_dir=settings.work_dir).state
    assert state != legacy
    legacy_file = Path(legacy) / "reviews.sqlite"
    legacy_file.parent.mkdir(parents=True)
    legacy_file.write_bytes(b"old history")
    assert locate(base) == locate(base + "/") == legacy
    # Do not silently combine histories if an earlier version already made both.
    current_file = Path(state) / "reviews.sqlite"
    current_file.parent.mkdir(parents=True)
    current_file.write_bytes(b"other history")
    assert locate(base) == state
    assert locate(base + "/") == legacy
    assert "Multiple review histories" in capsys.readouterr().err
    with pytest.raises(remote.RemoteError, match="original dataset.root spelling"):
        locate(base + "/./")
    # A CLI override must select exactly the same history as the YAML path,
    # including a trailing slash that pathlib would otherwise remove.
    document = workspace()
    document["dataset"]["root"] = base + "/"
    source.write_text(yaml.safe_dump(document))
    selected = []

    def launch(settings, document, source, *, root, **kwargs):
        selected.append(locate(remote_document(document, root)["dataset"]["root"]))

    monkeypatch.setattr(remote, "launch_remote", launch)
    for args in ([], ["--root", base], ["--root", base + "/"], ["--root=" + base + "/"]):
        monkeypatch.setattr(sys, "argv", ["voxelqc", str(source), *args])
        cli.main()
    assert selected == [legacy, state, legacy, legacy]
    assert legacy_file.read_bytes() == b"old history" and current_file.read_bytes() == b"other history"
    assert locate(str(tmp_path)) not in (state, legacy)


@pytest.fixture
def stage_credentials(tmp_path):
    credentials = tmp_path / "credentials"
    credentials.mkdir()
    for name in ("ca.pem", "server.pem", "server.key"):
        (credentials / name).write_text("test certificate")
    return credentials


def test_stage_scripts_create_private_and_stable_files_with_spaces(tmp_path, stage_credentials):
    home = tmp_path / "cluster home"
    home.mkdir()
    contents = yaml.safe_dump(remote_document(workspace()))
    settings = remote_settings(workspace()["remote"])
    source = tmp_path / "my workspace.yaml"
    ssh = LocalShell()
    work_dir = tmp_path / "reviewer's workspace"
    first = remote.RemoteLayout(home, settings.version, source, "/project/approved data", contents, work_dir=work_dir)
    remote.stage(ssh, settings, first, contents, stage_credentials)
    stamp = Path(first.config).stat().st_mtime_ns
    assert Path(first.config).read_text() == contents
    assert Path(first.config).stat().st_mode & 0o777 == 0o600
    assert Path(first.session).stat().st_mode & 0o777 == 0o700
    assert not Path(first.session, "workspace.yaml").exists()
    ssh.shell(remote.work_dir_check(first, login=False))
    assert not list(work_dir.rglob(".voxelqc-write-*"))
    second = remote.RemoteLayout(home, settings.version, source, "/project/approved data", contents, work_dir=work_dir)
    remote.stage(ssh, settings, second, contents, stage_credentials)
    assert first.config == second.config and Path(second.config).stat().st_mtime_ns == stamp
    assert Path(second.session, "server.key").stat().st_mode & 0o777 == 0o600


def test_reviewers_relaunch_same_dataset_with_separate_review_state(data, tmp_path, stage_credentials):
    document = workspace()
    document["tasks"]["Review"]["images"]["t1"]["path"] = "{subject}/{session}/anat.nii.gz"
    source = tmp_path / "workspace.yaml"
    contents = yaml.safe_dump(remote_document(document, root=data))

    def launch(user):
        settings = remote_settings({**document["remote"], "work_dir":str(tmp_path / "scratch" / user)})
        layout = remote.RemoteLayout(tmp_path / "home" / user, settings.version, source, str(data), contents,
                                     work_dir=settings.work_dir)
        remote.stage(LocalShell(), settings, layout, contents, stage_credentials)
        return create_app(Path(layout.config), None, Path(layout.state), Path(layout.cache)).test_client()

    first = launch("alice")
    case = first.get("/api/workspace").json["tasks"][0]["cases"][0]["id"]
    url = "/api/review/" + case
    revision = first.get(url + "/context").json["revision"]
    flagged = {"status":"Flagged", "reason":"Other", "notes":"Check the inferior slices."}
    assert first.put(url, json={**flagged, "review_revision":revision}).json == flagged
    other = launch("bob")
    assert case not in other.get("/api/workspace").json["reviews"]
    assert other.put(url, json={"status":"Passed", "review_revision":revision}).status_code == 200
    assert launch("alice").get("/api/workspace").json["reviews"][case] == flagged
    assert launch("bob").get("/api/workspace").json["reviews"][case]["status"] == "Passed"


def test_authenticated_transport_serves_real_mri_and_saves_review(data, tmp_path):
    credentials = tmp_path / "certs"
    make_credentials(credentials)
    config = tmp_path / "workspace.yaml"
    config.write_text('tasks:\n  Anatomy:\n    images:\n      t1: {name: T1, path: "{subject}/{session}/anat.nii.gz"}\n')
    app = create_app(config, data, tmp_path / "review", tmp_path / "cache")
    server = make_server("127.0.0.1", 0, app, threaded=True, ssl_context=server_tls(credentials))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()

    async def exercise():
        relay = TLSRelay(server.port, client_tls(credentials))
        with loopback_listener(0) as listener:
            async with await asyncio.start_server(relay.handle, sock=listener) as local:
                port = local.sockets[0].getsockname()[1]
                await check_viewer(port)

                def inspect():
                    opener = build_opener(ProxyHandler({}))
                    url = f"http://127.0.0.1:{port}"

                    def get(path):
                        with opener.open(url + path, timeout=10) as response:
                            return response.read()

                    manifest = json.loads(get("/api/workspace"))
                    item = manifest["tasks"][0]["cases"][0]
                    path = "/api/assets/" + item["assets"]["t1"] + "/" + manifest["filenames"][item["assets"]["t1"]]
                    assert get(path).startswith(b"\x1f\x8b")
                    review = "/api/review/" + item["id"]
                    revision = json.loads(get(review + "/context"))["revision"]
                    request = Request(url + review, method="PUT", headers={"Content-Type":"application/json"},
                                      data=json.dumps({"status":"Passed", "review_revision":revision}).encode())
                    with opener.open(request, timeout=10) as response:
                        assert json.load(response)["status"] == "Passed"
                    assert json.loads(get("/api/workspace"))["reviews"][item["id"]]["status"] == "Passed"

                await asyncio.to_thread(inspect)

    try:
        asyncio.run(exercise())
        # A connection that trusts the server but has no session client key
        # cannot issue a request to the compute endpoint.
        context = ssl.create_default_context(cafile=credentials / "ca.pem")
        with pytest.raises((ssl.SSLError, ConnectionError)):
            with socket.create_connection(("127.0.0.1", server.port), timeout=5) as raw:
                with context.wrap_socket(raw, server_hostname="localhost") as client:
                    client.sendall(b"GET / HTTP/1.1\r\nHost: localhost\r\n\r\n")
                    if not client.recv(100):
                        raise ConnectionError("Server rejected the unauthenticated handshake")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
