import asyncio
import json
import shlex
import signal
import socket
import ssl
import subprocess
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
        "remote":{"host":"reviewer@narval.alliancecan.ca", "version":"0.1.1", "account":"def-lab"},
        "tasks":{"Review":{"images":{"t1":{"name":"T1", "path":"{subject}/anat.nii.gz"}}}}
    }


@pytest.mark.parametrize("overrides", [
    {"host":"-oProxyCommand=bad"}, {"host":"user@host; bad"}, {"version":">=0.1.1"},
    {"local_port":True}, {"local_port":65536}, {"cpus":0}, {"memory":"4G; bad"},
    {"work_dir":"relative"}, {"work_dir":"/data/../wrong"}, {"work_dir":"/scratch/%j"},
    {"time":"0:00:00"}, {"enabled":"yes"}, {"password":"secret"},
])
def test_remote_configuration_rejects_invalid_settings(overrides):
    with pytest.raises(ValueError):
        remote_settings({**workspace()["remote"], **overrides})


def test_remote_configuration_disabled_and_backend_paths(tmp_path):
    document = workspace()
    settings = remote_settings(document["remote"])
    assert settings == RemoteSettings("reviewer@narval.alliancecan.ca", "0.1.1", account="def-lab")
    assert remote_settings(False) is None and remote_settings({"enabled":False}) is None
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


def test_cli_remote_dispatches_before_touching_local_state(tmp_path, monkeypatch):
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
    assert kwargs == {"root":None, "port":8899}


class FakeCluster:
    """Exercise the real launcher decisions without authenticating to a cluster."""

    def __init__(self):
        self.commands = []
        self.connections = []
        self.installed = False
        self.fail_submit = False
        self.fail_job = False
        self.queued = False
        self.job = "12345"
        self.queue_reads = 0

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
        if script.find("sbatch --parsable") >= 0:
            c.queued = True
            c.queue_reads = 0
            if c.fail_submit:
                raise remote.RemoteError("SSH interrupted during submit")
            return self.result(c.job + ";narval\n")
        if "VOXELQC_READY=" in script:
            return self.result("VOXELQC_READY=" + json.dumps(
                {"job_id":c.job, "node":"nc123", "address":"10.20.0.2", "port":41321}))
        if "tail -n" in script:
            return self.result("Error opening workspace\n" if c.fail_job else "Finding workspace files…")
        if "job-id" in script and "cat" in script and c.queued:
            return self.result(c.job + "\n")
        return self.result()

    def run(self, arguments, **kwargs):
        c = self.cluster
        args = list(map(str, arguments))
        c.commands.append(("run", args, kwargs))
        if args[0] == "squeue":
            c.queue_reads += 1
            if not c.queued:
                return self.result()
            if c.fail_job:
                return self.result("FAILED|nc123|NonZeroExitCode\n")
            return self.result("PENDING||Priority\n" if c.queue_reads == 1 else "RUNNING|nc123|nc123\n")
        if args[0] == "sacct":
            return self.result(c.job + "|FAILED|1:0\n")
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
    submit = next(cmd for kind, cmd, *_ in cluster.commands if kind == "shell" and "sbatch --parsable" in cmd)
    assert "--mem=8G" in submit and f"--output={layout.log}" in submit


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
                                  document["dataset"]["root"], "changed YAML")
    assert changed.state == layout.state and changed.config != layout.config
    second_user = remote.RemoteLayout(PurePosixPath("/home/other"), settings.version, source,
                                     document["dataset"]["root"], config_upload)
    assert second_user.state != layout.state and str(second_user.state).startswith("/home/other/")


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
    assert any(command[0] == "run" and command[1] == ["scancel", cluster.job] for command in cluster.commands)


def test_openssh_commands_keep_authentication_and_forwarding_local(tmp_path, monkeypatch):
    commands = []
    control = tmp_path / "socket"
    control.touch()

    def run(command, **kwargs):
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, "", "")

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
                                 "/project/data", "yaml")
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


def test_stage_scripts_create_private_and_stable_files_with_spaces(tmp_path):
    class LocalShell:
        def shell(self, script, **kwargs):
            result = subprocess.run(["bash", "-c", script], input=kwargs.get("data"),
                                    text=True, capture_output=True)
            assert result.returncode == 0, result.stderr
            return result

    home = tmp_path / "cluster home"
    home.mkdir()
    credentials = tmp_path / "credentials"
    credentials.mkdir()
    for name in ("ca.pem", "server.pem", "server.key"):
        (credentials / name).write_text("test certificate")
    contents = yaml.safe_dump(remote_document(workspace()))
    settings = remote_settings(workspace()["remote"])
    source = tmp_path / "my workspace.yaml"
    ssh = LocalShell()
    first = remote.RemoteLayout(home, settings.version, source, "/project/approved data", contents)
    remote.stage(ssh, settings, first, contents, credentials)
    stamp = first.config.stat().st_mtime_ns
    assert first.config.read_text() == contents
    assert first.config.stat().st_mode & 0o777 == 0o600
    assert first.session.stat().st_mode & 0o777 == 0o700
    assert not (first.session / "workspace.yaml").exists()
    second = remote.RemoteLayout(home, settings.version, source, "/project/approved data", contents)
    remote.stage(ssh, settings, second, contents, credentials)
    assert first.config == second.config and second.config.stat().st_mtime_ns == stamp
    assert (second.session / "server.key").stat().st_mode & 0o777 == 0o600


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
