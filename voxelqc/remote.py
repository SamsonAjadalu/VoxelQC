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

from .catalog import resolve_path
from .config import read_workspace_options
from .remote_config import remote_document, remote_settings
from .remote_transport import TLSRelay, check_viewer, client_tls, loopback_listener, make_credentials
from .workspace_yaml import mapping, yaml_document


class RemoteError(RuntimeError):
    pass


class JobEnded(RemoteError):
    """The scheduler reported a terminal state for this specific allocation."""


QUEUE_RETRY_DELAY = 3
QUEUE_ATTEMPTS = 3


@contextmanager
def stop_signals():
    """Treat a terminal or process shutdown like Ctrl+C during a remote launch."""
    previous = {}

    def stop(signum, frame):
        raise KeyboardInterrupt

    if threading.current_thread() is threading.main_thread():
        for signum in (signal.SIGTERM, getattr(signal, "SIGHUP", None)):
            if signum is None:
                continue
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


def check_tools():
    if sys.platform == "win32":
        if shutil.which("wsl.exe"):
            probe = subprocess.run(["wsl.exe", "--exec", "sh", "-c",
                                    "command -v ssh && command -v openssl && command -v mktemp"],
                                   capture_output=True, timeout=25, check=False)
            if probe.returncode == 0:
                return
        raise RemoteError("Remote review on Windows requires WSL 2 with OpenSSH and OpenSSL. "
                          "Check your default distribution with wsl ssh -V and wsl openssl version.")
    if not shutil.which("ssh") or not shutil.which("openssl"):
        raise RemoteError("Remote workspaces require the OpenSSH and OpenSSL command-line tools.")


class SSHConnection:
    """One dedicated OpenSSH master; the user's SSH configuration handles sign-in."""

    def __init__(self, host, control_path):
        self.host, self.control_path = host, control_path
        self.local_control_path = control_path
        self.client = ["ssh"]
        self.wsl_dir = None

    def _prepare_windows(self):
        # A multiplexing socket needs a Linux filesystem. Only use the default
        # WSL distribution for OpenSSH. The CLI, browser and state stay native.
        prefix = ["wsl.exe", "--exec"]
        allocated = subprocess.run([*prefix, "mktemp", "-d", "/tmp/vq-ssh-XXXXXXXXXX"],
                                   capture_output=True, text=True, encoding="utf-8", timeout=30, check=True)
        directory = allocated.stdout.strip()
        if not re.fullmatch(r"/tmp/vq-ssh-[a-zA-Z0-9]{10}", directory):
            raise RemoteError("WSL could not create a private SSH control directory.")
        self.wsl_dir = directory
        self.control_path = PurePosixPath(directory) / "control"
        self.client = [*prefix, "ssh"]

    def _has_control(self):
        if self.wsl_dir:
            return subprocess.run(["wsl.exe", "--exec", "test", "-S", str(self.control_path)],
                                  timeout=15, check=False).returncode == 0
        return self.control_path.exists()

    def start(self):
        if sys.platform == "win32":
            self._prepare_windows()
        result = subprocess.run([*self.client, "-M", "-N", "-f", "-S", str(self.control_path),
                                 "-o", "ControlMaster=yes", "-o", "ControlPersist=no",
                                 "-o", "ClearAllForwardings=yes", "-o", "ServerAliveInterval=15",
                                 "-o", "ServerAliveCountMax=3", self.host], check=False)
        if result.returncode:
            raise RemoteError(f"SSH sign-in to {self.host} failed (exit {result.returncode}).")

    def run(self, arguments, *, data=None, timeout=45, allow_failure=False, live=False):
        command = [*self.client, "-S", str(self.control_path), "-o", "ControlMaster=no",
                   "-o", "BatchMode=yes", "-T", self.host, shlex.join(map(str, arguments))]
        try:
            # Text mode converts script input to CRLF on Windows, corrupting
            # the staged Linux worker and its session certificates.
            result = subprocess.run(command, input=data.encode("utf-8") if data is not None else None,
                                    stdin=subprocess.DEVNULL if data is None else None,
                                    capture_output=not live, timeout=timeout, check=False)
            if not live:
                result.stdout = result.stdout.decode("utf-8")
                result.stderr = result.stderr.decode("utf-8")
        except subprocess.TimeoutExpired as exc:
            raise RemoteError(f"SSH command timed out: {arguments[0]}") from exc
        except UnicodeError as exc:
            # Never guess a path or job identifier from damaged output. Use
            # the normal SSH failure path so cleanup and recovery still run.
            raise RemoteError(f"Cannot decode SSH command output: {arguments[0]}") from exc
        if result.returncode and not allow_failure:
            raise RemoteError(f"Remote command failed ({arguments[0]}): {command_error(result)}")
        return result

    def shell(self, script, **kwargs):
        return self.run(["bash", "-lc", script], **kwargs)

    def control(self, action, *arguments):
        return subprocess.run([*self.client, "-S", str(self.control_path), "-o", "ControlMaster=no",
                               "-o", "ExitOnForwardFailure=yes", "-O", action, *arguments, self.host],
                              text=True, encoding="utf-8", errors="replace", capture_output=True, timeout=30, check=False)

    def forward(self, address, remote_port):
        for _ in range(3):
            with loopback_listener(0) as listener:
                port = listener.getsockname()[1]
            result = self.control("forward", "-L", f"127.0.0.1:{port}:{address}:{remote_port}")
            if result.returncode == 0:
                return port
        raise RemoteError("SSH could not establish the private port forward: " + command_error(result))

    def alive(self):
        return self._has_control() and self.control("check").returncode == 0

    def close(self):
        try:
            if self._has_control():
                result = self.control("exit")
                if result.returncode and self._has_control():
                    print(f"Could not close the SSH control connection: {command_error(result)}", file=sys.stderr)
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"Could not close the SSH control connection: {exc}", file=sys.stderr)
        finally:
            if self.wsl_dir:
                # Remove only our empty directory. Never unlink an active master.
                directory = self.wsl_dir
                self.wsl_dir = None
                self.control_path = self.local_control_path
                self.client = ["ssh"]
                try:
                    result = subprocess.run(["wsl.exe", "--exec", "rmdir", "--", directory],
                                            check=False, timeout=15, capture_output=True)
                    if result.returncode:
                        print(f"Could not remove the SSH control directory {directory}.", file=sys.stderr)
                except (OSError, subprocess.SubprocessError) as exc:
                    print(f"Could not remove the SSH control directory: {exc}", file=sys.stderr)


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
    def __init__(self, home, version, source, dataset, contents, session_id=None, *, work_dir):
        self.session_id = session_id or uuid.uuid4().hex
        self.job_name = "voxelqc-" + self.session_id[:20]
        self.base = home / ".local/share/voxelqc/remote"
        self.environment = self.base / "environments" / version
        self.source = resolve_path(source)
        identity = sha(str(self.source) + "\n" + dataset)[:24]
        # The staged YAML and its permanent copy must share a filesystem for atomic linking.
        self.work_dir = PurePosixPath(work_dir)
        self.private = self.work_dir / ".voxelqc"
        workspace = self.private / "workspaces" / identity
        self.config = workspace / "configs" / (sha(contents) + ".yaml")
        self.state = workspace / "state"
        self.cache = self.private / "cache" / identity
        self.session = self.private / "sessions" / self.session_id
        self.log = self.session / "server.log"
        self.job_file = self.session / "job-id"
        self.ready = self.session / "ready.json"


def workspace_layout(ssh, home, settings, source, dataset, contents):
    """Keep prior review databases reachable when a dataset path gains or loses a slash."""
    normalized = str(PurePosixPath(dataset))
    candidates = dict.fromkeys((dataset, normalized, normalized.rstrip("/") + "/"))
    layouts = {path: RemoteLayout(home, settings.version, source, path, contents, work_dir=settings.work_dir)
               for path in candidates}
    # Check existing histories in the same read-only call as the dataset preflight.
    script = (f"test -d {q(dataset)} && test -r {q(dataset)} && test -x {q(dataset)} || "
              f"{{ printf 'Dataset folder is unavailable: %s\\n' {q(dataset)} >&2; exit 1; }}\n")
    # test -f alone also returns false for inaccessible databases. Distinguish
    # an absent history from a failed lookup before choosing any alternative.
    script += load_module(settings) + "if command -v python3.12 >/dev/null 2>&1; then py=python3.12; else py=python3; fi\n"
    probe = """import os, stat, sys
for identity, path in zip(sys.argv[1::2], sys.argv[2::2]):
    try:
        info = os.stat(path)
    except FileNotFoundError:
        if os.path.islink(path):
            raise
        continue
    if not stat.S_ISREG(info.st_mode) or not os.access(path, os.R_OK):
        sys.exit("Review history is inaccessible: " + path)
    print("VOXELQC_HISTORY=" + identity)
"""
    arguments = [str(value) for layout in layouts.values()
                 for value in (layout.state.parent.name, layout.state / "reviews.sqlite")]
    script += '"$py" -IB -c ' + q(probe) + ' ' + shlex.join(arguments) + '\n'
    lines = set(ssh.shell(script).stdout.splitlines())
    histories = [path for path, layout in layouts.items() if f"VOXELQC_HISTORY={layout.state.parent.name}" in lines]
    if len(histories) == 1:
        return layouts[histories[0]]
    if histories:
        if dataset not in histories:
            raise RemoteError("Multiple review histories exist. Use the original dataset.root spelling: "
                              + " or ".join(map(repr, histories)))
        print("Multiple review histories exist. Using the exact dataset.root spelling. "
              "Other histories remain separate.", file=sys.stderr, flush=True)
        return layouts[dataset]
    return layouts[normalized]


def load_module(settings):
    if settings.python_module is None:
        return ""
    return f"if type module >/dev/null 2>&1; then module load {q(settings.python_module)}; fi\n"


def environment_check(settings, layout):
    python = q(layout.environment / "bin/python")
    # Check the installed wheel's own manifest. A module import and pip check
    # alone both succeed if a browser asset was lost during installation.
    # Distribution.files can omit paths that no longer exist. Read RECORD
    # directly so losing even a non-entrypoint module triggers repair.
    code = """from base64 import urlsafe_b64encode
from csv import reader
from hashlib import sha256
from importlib.metadata import distribution
from io import StringIO
from pathlib import Path
import sys

dist = distribution("voxelqc")
root = Path(dist.locate_file("voxelqc")).resolve()
if dist.version != sys.argv[1] or not root.is_relative_to(Path(sys.prefix).resolve()):
    sys.exit(1)
files = {name: (digest, size) for name, digest, size in reader(StringIO(dist.read_text("RECORD") or ""))}
for name in ("server.py", "static/index.html", "static/app.js", "static/volume.bundle.js"):
    if "voxelqc/" + name not in files:
        sys.exit(1)
assets = ("voxelqc/static/", "voxelqc/templates/", "voxelqc/references/")
for name, (digest, size) in files.items():
    if name.startswith(assets) or (name.startswith("voxelqc/") and name.endswith(".py")):
        path = dist.locate_file(name)
        if not path.is_file() or not path.resolve().is_relative_to(root) or str(path.stat().st_size) != size:
            sys.exit(1)
        actual = urlsafe_b64encode(sha256(path.read_bytes()).digest()).decode().rstrip("=")
        if digest != "sha256=" + actual:
            sys.exit(1)
from voxelqc.server import create_app
"""
    return (f"{python} -IB -c {q(code)} {q(settings.version)} >/dev/null 2>&1 && "
            f"{python} -IB -m pip --disable-pip-version-check check >/dev/null 2>&1")


def environment_ready(ssh, settings, layout):
    python = q(layout.environment / "bin/python")
    script = (f"set -e\nif [ -L {q(layout.environment)} ] || [ ! -x {python} ]; then "
              "printf 'VOXELQC_ENV=missing\\n'; exit 0; fi\n"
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
if command -v python3.12 >/dev/null 2>&1; then py=python3.12; else py=python3; fi
"$py" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else "Python 3.12 or later is required")'
env={env}
sources=()
if [ -e "$env" ] && [ ! -d "$env" ]; then
    echo "The dedicated environment path is not a directory." >&2; exit 1
fi
repair=$(mktemp -d {parent}/.repair-XXXXXXXX)
restore() {{
    if [ -d "$repair/previous" ]; then
        if [ -e "$env" ]; then mv -- "$env" "$repair/failed"; fi
        mv -- "$repair/previous" "$env"
    fi
    rm -rf -- "$repair/bootstrap" "$repair/wheels" "$repair/failed"
    rmdir -- "$repair"
}}
trap restore EXIT
if [ -e "$env" ]; then
    # Resolve wheels using a fresh pip before touching the broken interpreter.
    # Build at the final absolute path so console scripts remain executable.
    "$py" -m venv "$repair/bootstrap"
    "$repair/bootstrap/bin/python" -IB -m pip download --no-input --only-binary=:all: --dest "$repair/wheels" {q("voxelqc==" + settings.version)}
    mv -- "$env" "$repair/previous"
    sources=(--no-index --find-links "$repair/wheels")
fi
"$py" -m venv "$env"
{python} -IB -m pip install --no-input --only-binary=:all: "${{sources[@]}}" {q("voxelqc==" + settings.version)}
{python} -IB -m pip check
{python} -IB -c 'from voxelqc.server import create_app'
if ! ( {environment_check(settings, layout)} ); then echo "The installed VoxelQC package is incomplete." >&2; exit 1; fi
trap - EXIT
rm -rf -- "$repair/bootstrap" "$repair/wheels"
if [ -d "$repair/previous" ]; then
    printf 'Previous installation retained at %s\\n' "$repair/previous"
else
    rmdir -- "$repair"
fi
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


def work_dir_check(layout, *, login):
    """Check each directory before descending into it, then exercise real writes."""
    node = "login" if login else "compute"
    # Cluster mount aliases above work_dir are fine. From work_dir down, require
    # owned directories and check the same paths on the compute node.
    workspace = layout.state.parent
    directories = [layout.work_dir, layout.private, workspace.parent, workspace, layout.config.parent,
                   layout.state, layout.cache.parent, layout.cache, layout.session.parent, layout.session]
    script = f"""set -e
umask 077
work_dir_error() {{
    printf 'Cannot use remote.work_dir %s on the {node} node (%s). Check %s.\\n' {q(layout.work_dir)} "$(hostname)" "$dir" >&2
    printf 'Choose a private directory writable from both login and compute nodes. Use directories you own without symlinks. Only you may write to work_dir or access its .voxelqc directories.\\n' >&2
    exit 1
}}
for dir in {' '.join(map(q, directories))}; do
    [[ ! -L "$dir" ]] || work_dir_error
"""
    if login:
        script += f"""    if [[ "$dir" == {q(layout.session)} ]]; then
        mkdir -- "$dir" || work_dir_error
    elif [[ ! -d "$dir" ]]; then
        mkdir -p -- "$dir" || work_dir_error
    fi
"""
    paths = [layout.work_dir, layout.state, layout.cache, layout.session]
    return script + f"""    [[ -d "$dir" && -O "$dir" ]] || work_dir_error
    # GNU stat on Linux, BSD stat on macOS.
    mode=$(stat -c %a -- "$dir" 2>/dev/null || stat -f %Lp -- "$dir") || work_dir_error
    forbidden=0077
    if [[ "$dir" == {q(layout.work_dir)} ]]; then forbidden=0022; fi
    (( (8#$mode & forbidden) == 0 )) || work_dir_error
done
for dir in {' '.join(map(q, paths))}; do
    probe=$(mktemp "$dir/.voxelqc-write-XXXXXXXX") || work_dir_error
    if ! printf 'test\\n' > "$probe"; then
        rm -f -- "$probe" || true
        work_dir_error
    fi
    rm -- "$probe" || work_dir_error
done
"""


def batch_script(settings, layout):
    # Match the isolated preflight even when Slurm inherits another checkout on PYTHONPATH.
    return ("#!/bin/bash\n" + work_dir_check(layout, login=False) + load_module(settings) +
            'export PYTHONDONTWRITEBYTECODE=1\n'
            'export OMP_NUM_THREADS="$SLURM_CPUS_PER_TASK" OPENBLAS_NUM_THREADS="$SLURM_CPUS_PER_TASK"\n'
            'export MKL_NUM_THREADS="$SLURM_CPUS_PER_TASK"\n' +
            "exec " + shlex.join(map(str, [layout.environment / "bin/python", "-IB", layout.session / "worker.py",
                                          layout.config, layout.state, layout.cache, layout.session])) + "\n")


def stage(ssh, settings, layout, contents, credentials):
    ssh.shell(work_dir_check(layout, login=True))

    def upload(path, data):
        ssh.shell(f"set -e; umask 077; set -o noclobber; cat > {q(layout.session / path)}", data=data, timeout=60)

    upload("workspace.yaml", contents)
    staged, permanent = q(layout.session / "workspace.yaml"), q(layout.config)
    ssh.shell(f"set -e; if ! ln -- {staged} {permanent} 2>/dev/null; then cmp -s -- {staged} {permanent}; fi; rm -- {staged}")
    upload("worker.py", Path(__file__).with_name("remote_worker.py").read_text(encoding="utf-8"))
    upload("batch.sh", batch_script(settings, layout))
    try:
        for name in ("ca.pem", "server.pem", "server.key"):
            upload(name, (credentials / name).read_text(encoding="utf-8"))
    except BaseException:
        remove_credentials(ssh, layout)
        raise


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
    response = ssh.shell(f"set -e; umask 077; {shlex.join(args)} > {q(layout.job_file)}; "
                         f"printf '\\nVOXELQC_JOB='; cat -- {q(layout.job_file)}; printf '\\n'")
    return job_id_from(marked_value(response.stdout, "VOXELQC_JOB"))


def queue_status(ssh, job):
    response = ssh.run(["squeue", "--noheader", f"--jobs={job}", "--format=%T|%N|%R"],
                       allow_failure=True, timeout=15)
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


def job_failure(ssh, job, layout, state=None, *, retry_unknown=False):
    # An empty queue is also possible while accounting is lagging or unavailable.
    terminal = {"TIMEOUT", "CANCELLED", "FAILED", "COMPLETED", "OUT_OF_MEMORY", "BOOT_FAIL",
                "DEADLINE", "NODE_FAIL", "PREEMPTED", "REVOKED"}
    diagnostic = ""
    if state not in terminal:
        try:
            result = ssh.run(["sacct", "-n", "-X", "-P", "-j", job, "--format=JobIDRaw,State,ExitCode"],
                             allow_failure=True, timeout=15)
            records = [row.split("|") for row in result.stdout.splitlines() if row.startswith(job + "|")]
            if result.returncode:
                diagnostic = f" Could not read Slurm accounting: {command_error(result)}"
            elif len(records) == 1 and records[0][1].strip():
                state = records[0][1].strip().split()[0]
                if len(records[0]) >= 3 and records[0][2]:
                    diagnostic = f" Exit code: {records[0][2]}."
        except (OSError, RemoteError, subprocess.SubprocessError) as exc:
            diagnostic = f" Could not read Slurm accounting: {exc}"
    if state in terminal:
        error = JobEnded
        event = "timed out" if state == "TIMEOUT" else "ended"
        message = f"Slurm confirmed that job {job} {event} ({state})."
    elif retry_unknown:
        # A missing queue entry can be temporary. Defer log retrieval until we stop.
        return None
    else:
        error = RemoteError
        message = f"Lost contact with job {job}. Slurm has not confirmed that the job ended."
        if state:
            message += f" Last reported state: {state}."
    try:
        log = job_log(ssh, layout)
    except (OSError, RemoteError, subprocess.SubprocessError) as exc:
        log = f"Could not read the job log: {exc}"
    if not log:
        # Slurm itself opens the output file before the compute-side probe runs.
        log = (f"No job log available. Check remote.work_dir {layout.work_dir} on the compute node. "
               "Choose a private directory writable from both login and compute nodes.")
    return error(f"{message}{diagnostic}\nLog: {layout.log}\n{log}")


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


def require_ssh(ssh, job):
    try:
        if not ssh.alive():
            raise RemoteError("The SSH connection was lost.")
    except (OSError, RemoteError, subprocess.SubprocessError) as exc:
        raise RemoteError(f"Lost contact with job {job}. Slurm has not confirmed that the job ended. {exc}") from exc


def check_session(ssh, layout, job, *, attempt=1, waiting=False):
    """Run one poll. Return None only when the caller should schedule a retry."""
    require_ssh(ssh, job)
    query_error = None
    try:
        info = queue_status(ssh, job)
    except (OSError, RemoteError, subprocess.SubprocessError) as exc:
        info, query_error = None, exc
    if info is None:
        require_ssh(ssh, job)
        # Consult accounting immediately for a disappeared job and once if squeue stays down.
        if attempt >= QUEUE_ATTEMPTS:
            failure = job_failure(ssh, job, layout)
            if isinstance(failure, JobEnded) or query_error is None:
                raise failure
            raise RemoteError(f"{failure}\nSlurm status failed after {attempt} attempts: {query_error}") from query_error
        if query_error is None and (failure := job_failure(ssh, job, layout, retry_unknown=True)):
            raise failure
        detail = query_error or "no queue entry"
        print(f"Could not check Slurm job {job} ({detail}). Retrying in {QUEUE_RETRY_DELAY} seconds "
              f"(attempt {attempt + 1} of {QUEUE_ATTEMPTS}).", file=sys.stderr, flush=True)
        return None
    allowed = {"RUNNING", "SUSPENDED"}
    if waiting:
        allowed.update({"PENDING", "CONFIGURING", "RESIZING"})
    if info[0] not in allowed:
        raise job_failure(ssh, job, layout, info[0])
    if attempt > 1:
        print(f"Slurm status restored for job {job}: {info[0]}.", flush=True)
    return info


def wait_ready(ssh, layout, job):
    previous, previous_log, last_report = None, None, 0
    attempt = 1
    while True:
        info = check_session(ssh, layout, job, attempt=attempt, waiting=True)
        if info is None:
            attempt += 1
            time.sleep(QUEUE_RETRY_DELAY)
            continue
        attempt = 1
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
        time.sleep(3)


def recover_job(ssh, layout, user):
    # An interrupted submit may leave a partial job-id file. Confirm ownership
    # and the unique session name with Slurm before requesting cancellation.
    response = ssh.run(["squeue", "--noheader", f"--user={user}", f"--name={layout.job_name}", "--format=%A|%j"])
    return job_id_from("\n".join(line.split("|", 1)[0] for line in response.stdout.splitlines()
                                 if line.endswith("|" + layout.job_name)), optional=True)


def cleanup(ssh, layout, user, job, attempted):
    if attempted:
        try:
            # Lost sbatch acknowledgement can precede acceptance. A missing
            # job is inconclusive even after a few bounded recovery probes.
            for delay in (0, 1, 2, 4):
                if job:
                    break
                if delay:
                    time.sleep(delay)
                job = recover_job(ssh, layout, user)
            if job is not None:
                result = ssh.run(["scancel", job], allow_failure=True)
                if result.returncode:
                    raise RemoteError(command_error(result))
                deadline = time.monotonic() + 20
                while (status := queue_status(ssh, job)) is not None and time.monotonic() < deadline:
                    time.sleep(2)
                if status is None:
                    print(f"Slurm job {job} is no longer in the queue.", flush=True)
                else:
                    print(f"Cancellation requested for Slurm job {job}; its last state was {status[0]}.", flush=True)
            else:
                raise RemoteError("Submission acknowledgement was lost. Check squeue for this session.")
        except (OSError, RemoteError, subprocess.TimeoutExpired) as exc:
            identifier = job or layout.job_name
            print(f"Could not confirm cancellation of Slurm job {identifier}: {exc}", file=sys.stderr, flush=True)
    remove_credentials(ssh, layout)


def remove_credentials(ssh, layout):
    try:
        ssh.run(["rm", "-f", "--", *(layout.session / name for name in ("server.key", "server.pem", "ca.pem"))])
    except (OSError, RemoteError) as exc:
        print(f"Could not remove the private session credentials at {layout.session}: {exc}", file=sys.stderr, flush=True)


async def monitor_session(ssh, layout, job):
    # Keep the relay serving browser requests and let Ctrl+C interrupt retry delays.
    attempt = 1
    while True:
        await asyncio.sleep(15 if attempt == 1 else QUEUE_RETRY_DELAY)
        info = await asyncio.to_thread(check_session, ssh, layout, job, attempt=attempt)
        attempt = attempt + 1 if info is None else 1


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
        await monitor_session(ssh, layout, job)


def recovery_command(source, root, port, program=("voxelqc",)):
    command = [*program, str(source)]
    if root is not None:
        command.extend(["--root", str(root)])
    if port is not None:
        command.extend(["--port", str(port)])
    return command


def staged_workspace(document, root):
    backend = remote_document(document, root)
    # Keep the exact spelling to select legacy histories, but give equivalent
    # roots the same staged config path (part of the saved queue's identity).
    dataset = backend["dataset"]["root"]
    backend["dataset"]["root"] = str(PurePosixPath(dataset))
    return dataset, yaml.safe_dump(backend, sort_keys=False, allow_unicode=True)


def recovery_instruction(source, command, settings, root, staged):
    try:
        unchanged = resolve_path(source) == source and source.is_file()
        if unchanged:
            # An editor can replace a regular YAML file without changing its
            # path. Compare the effective launch, including any CLI root override.
            current = mapping(yaml_document(source), "workspace")
            unchanged = (remote_settings(current.get("remote")) == settings
                         and staged_workspace(current, root) == staged)
    except (OSError, ValueError, RecursionError, yaml.YAMLError):
        unchanged = False
    if not unchanged:
        return f"Restore the original workspace YAML at {source} before relaunching."
    if source.suffix.lower() not in {".yaml", ".yml"}:
        return f"Use a .yaml or .yml shortcut pointing to the original workspace {source}."
    invocation = subprocess.list2cmdline(command) if sys.platform == "win32" else shlex.join(command)
    return f"From the same local directory, run\n  {invocation}"


def launch_remote(settings, document, source, *, root=None, port=None, ask=input, command=None):
    # The CLI pins the path before parsing the document. Never substitute a
    # newer target for that path, even if it changed before SSH started.
    if command is None:
        source = resolve_path(source)
        command = recovery_command(source, root, port)
    elif resolve_path(source) != source:
        raise RemoteError(f"The workspace path changed after opening the YAML. Restore the original path: {source}")
    dataset, contents = staged_workspace(document, root)
    check_tools()
    port = settings.local_port if port is None else port
    with stop_signals(), tempfile.TemporaryDirectory(prefix="vq-remote-", dir=None if sys.platform == "win32" else "/tmp") as folder, loopback_listener(port) as listener:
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
            layout = workspace_layout(ssh, home, settings, source, dataset, contents)
            if layout.source != source:
                raise RemoteError(f"The workspace path changed during sign-in. Restore the original path: {source}")
            print(f"Remote review state: {layout.state}", flush=True)
            if not ensure_environment(ssh, settings, layout, ask):
                return
            stage(ssh, settings, layout, contents, credentials)
            staged = True
            attempted = True
            job = submit(ssh, settings, layout)
            print(f"Submitted Slurm job {job}. Log: {layout.log}", flush=True)
            details = wait_ready(ssh, layout, job)
            tunnel_port = ssh.forward(details["address"], details["port"])
            asyncio.run(serve_session(ssh, layout, job, details, listener, tunnel_port, client_tls(credentials)))
        except KeyboardInterrupt:
            print("\nStopping remote workspace…", flush=True)
        except (OSError, RemoteError, subprocess.SubprocessError) as exc:
            if not job:
                raise
            if isinstance(exc, JobEnded):
                attempted = False  # Remove credentials without trying to cancel a finished allocation.
            raise RemoteError(
                f"{exc}\nCopy pending notes before closing any open viewer tab.\n"
                f"Reopen the same YAML with dataset root {dataset} and remote.work_dir {layout.work_dir}.\n"
                f"{recovery_instruction(source, command, settings, root, (dataset, contents))}\n"
                "Use the new browser link. Only reviews that reached the server can be restored."
            ) from exc
        finally:
            try:
                if staged:
                    cleanup(ssh, layout, user, job, attempted)
            finally:
                ssh.close()
