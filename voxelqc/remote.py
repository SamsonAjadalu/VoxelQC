"""Launch a pinned VoxelQC workspace in a private Slurm session over SSH."""

import asyncio
import hashlib
import ipaddress
import json
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import webbrowser
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

import yaml

from .config import read_workspace_options
from .remote_config import remote_document
from .remote_transport import TLSRelay, check_viewer, client_tls, loopback_listener, make_credentials


class RemoteError(RuntimeError):
    pass


@contextmanager
def stop_signals():
    """Treat a terminal or process shutdown like Ctrl+C during a remote launch."""
    previous = {}

    def stop(signum, frame):
        raise KeyboardInterrupt

    if threading.current_thread() is threading.main_thread():
        for signum in (signal.SIGTERM, signal.SIGHUP):
            previous[signum] = signal.signal(signum, stop)
    try:
        yield
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def q(value):
    return shlex.quote(str(value))


def command_error(result):
    return (result.stderr or result.stdout or f"exit status {result.returncode}").strip()


class SSHConnection:
    """One dedicated OpenSSH master; the user's SSH configuration handles sign-in."""

    def __init__(self, host, control_path):
        self.host, self.control_path = host, control_path

    def start(self):
        result = subprocess.run(["ssh", "-M", "-N", "-f", "-S", str(self.control_path),
                                 "-o", "ControlMaster=yes", "-o", "ControlPersist=no",
                                 "-o", "ClearAllForwardings=yes", "-o", "ServerAliveInterval=15",
                                 "-o", "ServerAliveCountMax=3", self.host], check=False)
        if result.returncode:
            raise RemoteError(f"SSH sign-in to {self.host} failed (exit {result.returncode}).")

    def run(self, arguments, *, data=None, timeout=45, allow_failure=False, live=False):
        command = ["ssh", "-S", str(self.control_path), "-o", "ControlMaster=no",
                   "-o", "BatchMode=yes", "-T", self.host, shlex.join(map(str, arguments))]
        try:
            result = subprocess.run(command, input=data, stdin=subprocess.DEVNULL if data is None else None,
                                    text=True, capture_output=not live,
                                    timeout=timeout, check=False)
        except subprocess.TimeoutExpired as exc:
            raise RemoteError(f"SSH command timed out: {arguments[0]}") from exc
        if result.returncode and not allow_failure:
            raise RemoteError(f"Remote command failed ({arguments[0]}): {command_error(result)}")
        return result

    def shell(self, script, **kwargs):
        return self.run(["bash", "-lc", script], **kwargs)

    def control(self, action, *arguments):
        return subprocess.run(["ssh", "-S", str(self.control_path), "-o", "ControlMaster=no",
                               "-o", "ExitOnForwardFailure=yes", "-O", action, *arguments, self.host],
                              text=True, capture_output=True, timeout=30, check=False)

    def forward(self, address, remote_port):
        for _ in range(3):
            with loopback_listener(0) as listener:
                port = listener.getsockname()[1]
            result = self.control("forward", "-L", f"127.0.0.1:{port}:{address}:{remote_port}")
            if result.returncode == 0:
                return port
        raise RemoteError("SSH could not establish the private port forward: " + command_error(result))

    def alive(self):
        return self.control_path.exists() and self.control("check").returncode == 0

    def close(self):
        if self.control_path.exists():
            try:
                result = self.control("exit")
                if result.returncode and self.control_path.exists():
                    print(f"Could not close the SSH control connection: {command_error(result)}", file=sys.stderr)
            except (OSError, subprocess.SubprocessError) as exc:
                print(f"Could not close the SSH control connection: {exc}", file=sys.stderr)


def marked_value(output, key):
    prefix = key + "="
    values = [line[len(prefix):] for line in output.splitlines() if line.startswith(prefix)]
    if len(values) != 1:
        raise RemoteError(f"Unexpected cluster response while reading {key}.")
    return values[0]


def remote_identity(ssh):
    response = ssh.shell('printf "VOXELQC_HOME=%s\nVOXELQC_USER=%s\n" "$HOME" "$(id -un)"').stdout
    home = PurePosixPath(marked_value(response, "VOXELQC_HOME"))
    user = marked_value(response, "VOXELQC_USER")
    if not home.is_absolute() or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", user):
        raise RemoteError("Could not identify the reviewer's cluster home and username.")
    return home, user


def sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


class RemoteLayout:
    def __init__(self, home, version, source, dataset, contents, session_id=None, *, work_dir=None):
        self.session_id = session_id or uuid.uuid4().hex
        self.job_name = "voxelqc-" + self.session_id[:20]
        self.base = home / ".local/share/voxelqc/remote"
        self.environment = self.base / "environments" / version
        identity = sha(str(source.resolve()) + "\n" + dataset)[:24]
        # The staged YAML and its permanent copy must share a filesystem for atomic linking.
        writable = PurePosixPath(work_dir) / ".voxelqc" if work_dir else self.base
        workspace = writable / "workspaces" / identity
        self.config = workspace / "configs" / (sha(contents) + ".yaml")
        self.state = workspace / "state"
        cache = writable / "cache" if work_dir else home / ".cache/voxelqc/remote"
        self.cache = cache / identity
        self.session = writable / "sessions" / self.session_id
        self.log = self.session / "server.log"
        self.job_file = self.session / "job-id"
        self.ready = self.session / "ready.json"


def load_module(settings):
    if settings.python_module is None:
        return ""
    return f"if type module >/dev/null 2>&1; then module load {q(settings.python_module)}; fi\n"


def environment_check(settings, layout):
    python = q(layout.environment / "bin/python")
    code = ("import sys; from importlib.metadata import version; from importlib.util import find_spec; "
            f"sys.exit(0 if version('voxelqc') == {settings.version!r} and find_spec('voxelqc.server') else 1)")
    return (f"{python} -B -c {q(code)} >/dev/null 2>&1 && "
            f"{python} -B -m pip --disable-pip-version-check check >/dev/null 2>&1")


def environment_ready(ssh, settings, layout):
    python = q(layout.environment / "bin/python")
    script = (f"set -e\nif [ ! -x {python} ]; then printf 'VOXELQC_ENV=missing\\n'; exit 0; fi\n"
              "export PYTHONDONTWRITEBYTECODE=1 PIP_DISABLE_PIP_VERSION_CHECK=1\n" + load_module(settings) +
              f"if {environment_check(settings, layout)}; then printf 'VOXELQC_ENV=ready\\n'; "
              "else printf 'VOXELQC_ENV=missing\\n'; fi")
    return marked_value(ssh.shell(script).stdout, "VOXELQC_ENV") == "ready"


def install_environment(ssh, settings, layout):
    env, parent = q(layout.environment), q(layout.environment.parent)
    python = q(layout.environment / "bin/python")
    lock = q(layout.environment.parent / ("." + settings.version + ".lock"))
    script = f"""set -e
umask 077
export PYTHONDONTWRITEBYTECODE=1 PIP_DISABLE_PIP_VERSION_CHECK=1
mkdir -p -- {parent}
exec 9>{lock}
flock 9
if [ -L {env} ]; then printf 'The dedicated environment path is a symbolic link.\\n' >&2; exit 1; fi
{load_module(settings)}
if {environment_check(settings, layout)}; then exit 0; fi
if [ ! -x {python} ]; then
    if command -v python3.12 >/dev/null 2>&1; then py=python3.12; else py=python3; fi
    "$py" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else "Python 3.12 or later is required")'
    "$py" -m venv {env}
fi
{python} -m pip install --no-input --only-binary=:all: --upgrade --force-reinstall {q("voxelqc==" + settings.version)}
{python} -m pip check
{python} -B -c 'from voxelqc.server import create_app'
"""
    ssh.shell(script, timeout=1800, live=True)
    if not environment_ready(ssh, settings, layout):
        raise RemoteError(f"Could not verify VoxelQC {settings.version} in {layout.environment}.")


def ensure_environment(ssh, settings, layout, ask=input):
    if environment_ready(ssh, settings, layout):
        print(f"Using VoxelQC {settings.version} in {layout.environment}", flush=True)
        return True
    print(f"VoxelQC {settings.version} is missing or incomplete at {layout.environment}", flush=True)
    try:
        approved = ask(f"Install VoxelQC {settings.version} at {layout.environment}? [y/N] ")
    except EOFError:
        approved = ""
    if approved.strip().lower() not in {"y", "yes"}:
        print("Remote launch cancelled before installing or staging files.", flush=True)
        return False
    print("Installing and verifying the pinned Linux package…", flush=True)
    install_environment(ssh, settings, layout)
    return True


def batch_script(settings, layout):
    return ("#!/bin/bash\nset -e\numask 077\n" + load_module(settings) +
            'export PYTHONDONTWRITEBYTECODE=1\n'
            'export OMP_NUM_THREADS="$SLURM_CPUS_PER_TASK" OPENBLAS_NUM_THREADS="$SLURM_CPUS_PER_TASK"\n'
            'export MKL_NUM_THREADS="$SLURM_CPUS_PER_TASK"\n' +
            "exec " + shlex.join(map(str, [layout.environment / "bin/python", "-B", layout.session / "worker.py",
                                          layout.config, layout.state, layout.cache, layout.session])) + "\n")


def stage(ssh, settings, layout, contents, credentials):
    directories = [layout.config.parent, layout.state, layout.cache, layout.session.parent]
    ssh.shell("set -e; umask 077; mkdir -p -- " + " ".join(map(q, directories)) +
              "; mkdir -- " + q(layout.session))

    def upload(path, data):
        ssh.shell(f"set -e; umask 077; set -o noclobber; cat > {q(layout.session / path)}", data=data, timeout=60)

    upload("workspace.yaml", contents)
    staged, permanent = q(layout.session / "workspace.yaml"), q(layout.config)
    ssh.shell(f"set -e; if ! ln -- {staged} {permanent} 2>/dev/null; then cmp -s -- {staged} {permanent}; fi; rm -- {staged}")
    upload("worker.py", Path(__file__).with_name("remote_worker.py").read_text(encoding="utf-8"))
    upload("batch.sh", batch_script(settings, layout))
    for name in ("ca.pem", "server.pem", "server.key"):
        upload(name, (credentials / name).read_text(encoding="utf-8"))


def job_id_from(output, *, optional=False):
    ids = [match[1] for line in output.splitlines()
           if (match := re.fullmatch(r"(\d+)(?:;[A-Za-z0-9_.-]+)?", line.strip()))]
    if not ids and optional:
        return None
    if len(ids) != 1:
        raise RemoteError("Slurm did not return a unique job ID.")
    return ids[0]


def submit(ssh, settings, layout):
    args = ["sbatch", "--parsable", "--nodes=1", "--ntasks=1", f"--cpus-per-task={settings.cpus}",
            f"--time={settings.time}", f"--job-name={layout.job_name}",
            "--no-requeue", f"--chdir={layout.session}", f"--output={layout.log}", f"--error={layout.log}"]
    if settings.memory:
        args.append(f"--mem={settings.memory}")
    if settings.account:
        args.append(f"--account={settings.account}")
    args.append(str(layout.session / "batch.sh"))
    response = ssh.shell(f"set -e; umask 077; {shlex.join(args)} > {q(layout.job_file)}; cat -- {q(layout.job_file)}")
    return job_id_from(response.stdout)


def queue_status(ssh, job):
    response = ssh.run(["squeue", "--noheader", f"--jobs={job}", "--format=%T|%N|%R"], allow_failure=True)
    if response.returncode:
        if "Invalid job id" in response.stderr:
            return None
        raise RemoteError("Could not query Slurm: " + command_error(response))
    records = [line.strip().split("|", 2) for line in response.stdout.splitlines() if line.count("|") == 2]
    if not records:
        return None
    if len(records) != 1:
        raise RemoteError(f"Unexpected Slurm status for job {job}.")
    return tuple(records[0])


def job_log(ssh, layout, lines=20):
    return ssh.shell(f"if [ -f {q(layout.log)} ]; then tail -n {lines} -- {q(layout.log)}; fi").stdout.strip()


def job_failure(ssh, job, layout, state=None):
    accounting = ssh.run(["sacct", "-n", "-X", "-P", "-j", job, "--format=JobIDRaw,State,ExitCode"], allow_failure=True)
    records = [row for row in accounting.stdout.splitlines() if row.split("|", 1)[0] == job]
    status = state or ("; ".join(records) if records else "no longer in the Slurm queue")
    log = job_log(ssh, layout)
    return RemoteError(f"Slurm job {job}: {status}.\nLog: {layout.log}" + (f"\n{log}" if log else ""))


def ready_details(ssh, layout, job, node):
    response = ssh.shell(f"if [ -f {q(layout.ready)} ]; then printf 'VOXELQC_READY='; cat -- {q(layout.ready)}; printf '\\n'; fi")
    if not any(line.startswith("VOXELQC_READY=") for line in response.stdout.splitlines()):
        return None
    try:
        data = json.loads(marked_value(response.stdout, "VOXELQC_READY"))
        address = ipaddress.IPv4Address(data["address"])
        valid = (data["job_id"] == job and data["node"] == node and type(data["port"]) is int and
                 0 < data["port"] <= 65535 and not (address.is_loopback or address.is_unspecified or address.is_link_local))
        if valid:
            return data
    except (KeyError, TypeError, ValueError):
        pass
    raise RemoteError(f"Unexpected readiness information for job {job}.")


def wait_ready(ssh, layout, job):
    previous, previous_log, last_report = None, None, 0
    while True:
        info = queue_status(ssh, job)
        if info is None:
            raise job_failure(ssh, job, layout)
        state, node, reason = info
        now = time.monotonic()
        if info != previous or now - last_report >= 30:
            print(f"Slurm job {job}: {state} · {reason or node}", flush=True)
            previous, last_report = info, now
        if state == "RUNNING":
            if details := ready_details(ssh, layout, job, node):
                return details
            log = job_log(ssh, layout, 4)
            latest = log.splitlines()[-1] if log else None
            if latest and latest != previous_log:
                print(latest, flush=True)
                previous_log = latest
        elif state not in {"PENDING", "CONFIGURING", "SUSPENDED", "RESIZING"}:
            raise job_failure(ssh, job, layout, state)
        time.sleep(3)


def recover_job(ssh, layout, user):
    response = ssh.shell(f"if [ -f {q(layout.job_file)} ]; then cat -- {q(layout.job_file)}; fi")
    if job := job_id_from(response.stdout, optional=True):
        return job
    response = ssh.run(["squeue", "--noheader", f"--user={user}", f"--name={layout.job_name}", "--format=%A|%j"])
    return job_id_from("\n".join(line.split("|", 1)[0] for line in response.stdout.splitlines()
                                 if line.endswith("|" + layout.job_name)), optional=True)


def cleanup(ssh, layout, user, job, attempted):
    if attempted:
        try:
            job = job or recover_job(ssh, layout, user)
            if job is not None:
                result = ssh.run(["scancel", job], allow_failure=True)
                if result.returncode and "Invalid job id" not in result.stderr and queue_status(ssh, job) is not None:
                    raise RemoteError(command_error(result))
                deadline = time.monotonic() + 20
                while (status := queue_status(ssh, job)) is not None and time.monotonic() < deadline:
                    time.sleep(2)
                if status is None:
                    print(f"Stopped Slurm job {job}.", flush=True)
                else:
                    print(f"Cancellation requested for Slurm job {job}; its last state was {status[0]}.", flush=True)
            else:
                print(f"No active Slurm job found for session {layout.job_name}.", flush=True)
        except (OSError, RemoteError, subprocess.TimeoutExpired) as exc:
            identifier = job or layout.job_name
            print(f"Could not confirm cancellation of Slurm job {identifier}: {exc}", file=sys.stderr, flush=True)
    try:
        ssh.run(["rm", "-f", "--", *(layout.session / name for name in ("server.key", "server.pem", "ca.pem"))])
    except (OSError, RemoteError) as exc:
        print(f"Could not remove the private session credentials at {layout.session}: {exc}", file=sys.stderr, flush=True)


async def serve_session(ssh, layout, job, details, listener, tunnel_port, context):
    relay = TLSRelay(tunnel_port, context)
    async with await asyncio.start_server(relay.handle, sock=listener) as server:
        port = server.sockets[0].getsockname()[1]
        try:
            await check_viewer(port)
        except (OSError, TimeoutError) as exc:
            raise RemoteError(f"Could not reach the authenticated VoxelQC server: {relay.last_error or exc}") from exc
        url = f"http://127.0.0.1:{port}"
        print(f"Running on {url} · Slurm job {job} on {details['node']}", flush=True)
        print("Press Ctrl+C to stop the reviewer session.", flush=True)
        try:
            webbrowser.open(url)
        except webbrowser.Error:
            pass
        while True:
            await asyncio.sleep(15)
            if not await asyncio.to_thread(ssh.alive):
                raise RemoteError(f"The SSH connection for Slurm job {job} was lost.")
            info = await asyncio.to_thread(queue_status, ssh, job)
            if info is None or info[0] not in {"RUNNING", "SUSPENDED"}:
                raise await asyncio.to_thread(job_failure, ssh, job, layout, info[0] if info else None)


def launch_remote(settings, document, source, *, root=None, port=None, ask=input):
    backend = remote_document(document, root)
    contents = yaml.safe_dump(backend, sort_keys=False, allow_unicode=True)
    if not shutil.which("ssh") or not shutil.which("openssl"):
        raise RemoteError("Remote workspaces require the OpenSSH and OpenSSL command-line tools.")
    port = settings.local_port if port is None else port
    with stop_signals(), tempfile.TemporaryDirectory(prefix="vq-remote-", dir="/tmp") as folder, loopback_listener(port) as listener:
        local = Path(folder)
        checked = local / "workspace.yaml"
        checked.write_text(contents, encoding="utf-8")
        read_workspace_options(checked)
        credentials = local / "credentials"
        make_credentials(credentials)
        ssh = SSHConnection(settings.host, local / "control")
        layout, user, job, staged, attempted = None, None, None, False, False
        try:
            print(f"Connecting to {settings.host}…", flush=True)
            ssh.start()
            home, user = remote_identity(ssh)
            dataset = backend["dataset"]["root"]
            ssh.shell(f"test -d {q(dataset)} && test -r {q(dataset)} && test -x {q(dataset)} || "
                      f"{{ printf 'Dataset folder is unavailable: %s\\n' {q(dataset)} >&2; exit 1; }}")
            layout = RemoteLayout(home, settings.version, source, dataset, contents, work_dir=settings.work_dir)
            if settings.work_dir:
                print(f"Remote review state: {layout.state}", flush=True)
            if not ensure_environment(ssh, settings, layout, ask):
                return
            staged = True
            stage(ssh, settings, layout, contents, credentials)
            attempted = True
            job = submit(ssh, settings, layout)
            print(f"Submitted Slurm job {job}. Log: {layout.log}", flush=True)
            details = wait_ready(ssh, layout, job)
            tunnel_port = ssh.forward(details["address"], details["port"])
            asyncio.run(serve_session(ssh, layout, job, details, listener, tunnel_port, client_tls(credentials)))
        except KeyboardInterrupt:
            print("\nStopping remote workspace…", flush=True)
        finally:
            try:
                if staged:
                    cleanup(ssh, layout, user, job, attempted)
            finally:
                ssh.close()
