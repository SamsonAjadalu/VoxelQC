"""Exercise the actual cluster installation script without a scheduler or network."""

import base64
import csv
import hashlib
import io
import os
import subprocess
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from voxelqc import remote
from voxelqc.remote_config import RemoteSettings


def viewer_wheel(directory, *, incomplete=False):
    # Tiny local test distribution, so even recovery from a missing pip is exercised.
    info = "voxelqc-1.0.dist-info"
    files = {
        "voxelqc/__init__.py": "",
        "voxelqc/server.py": "import viewer_dependency\ndef create_app(): pass",
        "viewer_dependency.py": "# outside the VoxelQC source manifest",
        "voxelqc/templates/case-unavailable.html": "page",
        "voxelqc/references/template.nii.gz": "atlas",
        f"{info}/WHEEL": "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        f"{info}/METADATA": "Metadata-Version: 2.1\nName: voxelqc\nVersion: 1.0\n",
    }
    for name in ("app.js", "index.html", "volume.bundle.js", "group.js", "style.css"):
        files[f"voxelqc/static/{name}"] = "asset"
    if incomplete:
        del files["voxelqc/static/app.js"]
    record = io.StringIO()
    writer = csv.writer(record)
    for name, content in files.items():
        digest = base64.urlsafe_b64encode(hashlib.sha256(content.encode()).digest()).decode().rstrip("=")
        writer.writerow([name, "sha256=" + digest, len(content)])
    writer.writerow([f"{info}/RECORD", "", ""])
    with zipfile.ZipFile(directory / "voxelqc-1.0-py3-none-any.whl", "w") as wheel:
        for name, content in files.items():
            wheel.writestr(name, content)
        wheel.writestr(f"{info}/RECORD", record.getvalue())


class LocalShell:
    def __init__(self, root):
        self.root = root
        self.wheels = root / "wheels"
        self.wheels.mkdir()

    def shell(self, script, **kwargs):
        # macOS lacks the flock command. This test runs only one installer.
        result = subprocess.run(
            ["bash", "-c", "flock() { true; }\n" + script], cwd=self.root,
            env={**os.environ, "PATH": str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"],
                 "PIP_NO_INDEX":"1", "PIP_FIND_LINKS":str(self.wheels), "PIP_NO_CACHE_DIR":"1"},
            text=True, capture_output=True, timeout=90)
        if result.returncode:
            raise remote.RemoteError(result.stderr)
        return result


def test_batch_worker_imports_the_verified_version_despite_cluster_pythonpath(tmp_path, monkeypatch):
    shell = LocalShell(tmp_path)
    viewer_wheel(shell.wheels)
    settings = RemoteSettings("localhost", "1.0", str(tmp_path / "work"), python_module=None)
    layout = remote.RemoteLayout(tmp_path, "1.0", tmp_path / "review.yaml", "/data", "",
                                 work_dir=settings.work_dir)
    remote.install_environment(shell, settings, layout)
    # A different installation can be on the submitter's exported Python path.
    previous = tmp_path / "previous" / "voxelqc"
    previous.mkdir(parents=True)
    (previous / "__init__.py").write_text("")
    monkeypatch.setenv("PYTHONPATH", str(previous.parent))
    monkeypatch.setenv("SLURM_CPUS_PER_TASK", "1")
    assert remote.environment_ready(shell, settings, layout)
    shell.shell(remote.work_dir_check(layout, login=True))
    Path(layout.session / "worker.py").write_text("import voxelqc\nprint(voxelqc.__file__)\n")
    loaded = shell.shell(remote.batch_script(settings, layout)).stdout.strip()
    assert Path(loaded).resolve().is_relative_to(Path(layout.environment).resolve())


def test_repair_missing_pip_and_missing_or_truncated_assets(tmp_path):
    shell = LocalShell(tmp_path)
    viewer_wheel(shell.wheels)
    settings = RemoteSettings("localhost", "1.0", str(tmp_path), python_module=None)
    env = tmp_path / "reviewer's home" / "1.0"
    layout = SimpleNamespace(environment=env)
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(env)], check=True)
    assert not remote.environment_ready(shell, settings, layout)
    remote.install_environment(shell, settings, layout)
    assert remote.environment_ready(shell, settings, layout)
    app = next(env.glob("lib/python*/site-packages/voxelqc/static/app.js"))
    dependency = app.parents[2] / "viewer_dependency.py"
    data = dependency.read_bytes()
    dependency.unlink()
    assert not remote.environment_ready(shell, settings, layout)
    assert not remote.ensure_environment(shell, settings, layout, ask=lambda _: "no")
    dependency.write_bytes(data)
    assert remote.environment_ready(shell, settings, layout)
    for path in ("references/template.nii.gz", "templates/case-unavailable.html"):
        asset = app.parents[1] / path
        original = asset.read_bytes()
        asset.write_bytes(b"?" * len(original))
        assert not remote.environment_ready(shell, settings, layout)
        asset.unlink()
        assert not remote.environment_ready(shell, settings, layout)
        asset.write_bytes(original)
    assert remote.environment_ready(shell, settings, layout)
    # Some Python versions hide missing files in Distribution.files. The
    # installed RECORD must still catch losses outside the core asset list.
    other = app.with_name("group.js")
    other.unlink()
    assert not remote.environment_ready(shell, settings, layout)
    other.write_text("asset")
    assert remote.environment_ready(shell, settings, layout)
    app.write_text("wrong")
    assert not remote.environment_ready(shell, settings, layout)
    app.write_text("a")
    assert not remote.environment_ready(shell, settings, layout)
    app.unlink()
    assert not remote.environment_ready(shell, settings, layout)
    # A failed repair must leave the original environment and review state intact.
    saved = tmp_path / "reviews.sqlite"
    saved.write_bytes(b"review state")
    original = (env / "pyvenv.cfg").read_bytes()
    shell.wheels.rename(tmp_path / "offline")
    with pytest.raises(remote.RemoteError):
        remote.install_environment(shell, settings, layout)
    assert (env / "pyvenv.cfg").read_bytes() == original
    (tmp_path / "offline").rename(shell.wheels)
    # Even if installation succeeds but final verification fails, restore
    # the prior directory instead of leaving a half-installed replacement.
    marker = env / "prior"
    marker.touch()
    viewer_wheel(shell.wheels, incomplete=True)
    with pytest.raises(remote.RemoteError, match="incomplete"):
        remote.install_environment(shell, settings, layout)
    assert marker.exists() and not app.exists()
    viewer_wheel(shell.wheels)
    remote.install_environment(shell, settings, layout)
    assert app.read_text() == "asset"
    assert remote.environment_ready(shell, settings, layout)
    assert saved.read_bytes() == b"review state"
    assert not env.stat().st_mode & 0o077
