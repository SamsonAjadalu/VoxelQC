import os
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image

from voxelqc import __main__ as cli
from voxelqc.server import create_app


def test_windows_local_review_reports_remote_requirement(tmp_path, monkeypatch, capsys):
    config = tmp_path / "cluster.yaml"
    config.write_text("remote: {host: user@cluster, version: 0.2.0, work_dir: /scratch/user/qc}")
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "argv", ["voxelqc", str(config)])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 2
    assert "Launch remote workspaces from macOS or Linux" in capsys.readouterr().err


def test_cli_checks_missing_builder_folder_before_loading_plotting_fonts(tmp_path):
    # A first-time font scan can take many seconds on a workstation. Check the
    # import boundary in a fresh interpreter instead of timing the machine.
    result = subprocess.run(
        [sys.executable, "-c", """
import sys
from voxelqc.__main__ import main
try:
    main()
finally:
    print("fonts loaded:", "matplotlib.font_manager" in sys.modules)
""", "--root", str(tmp_path / "absent")],
        capture_output=True, text=True,
    )
    assert result.returncode == 2 and "Folder does not exist" in result.stderr
    assert "fonts loaded: False" in result.stdout


@pytest.mark.parametrize("args", [
    ["--root", "circular"], ["table.csv", "--root", "circular"], ["task.yaml"],
    ["table.csv", "--cache", "circular"], ["--root", "~voxelqc-user-that-does-not-exist/data"],
])
def test_cli_invalid_local_paths_are_reported_without_a_traceback(tmp_path, monkeypatch, capsys, args):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "circular").symlink_to("circular", target_is_directory=True)
    (tmp_path / "table.csv").write_text("subject,score\n001,2\n")
    (tmp_path / "task.yaml").write_text(
        'dataset: {root: circular}\ntasks: {A: {figures: [{path: "{subject}/image.png"}]}}\n')
    monkeypatch.setattr(sys, "argv", ["voxelqc", "--state", "state", *args])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 2
    error = capsys.readouterr().err
    assert "VoxelQC:" in error and "Traceback" not in error


@pytest.mark.parametrize("port", ["-1", "65536"])
def test_cli_reports_invalid_port_before_discovery(monkeypatch, capsys, port):
    monkeypatch.setattr("sys.argv", ["voxelqc", "workspace.yaml", "--port", port])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 2
    stdout, stderr = capsys.readouterr()
    assert "Finding workspace files" not in stdout
    assert "port must be an integer from 0 to 65535" in stderr


@pytest.mark.parametrize("installed", [True, False])
def test_docs_points_to_the_review_guide_even_under_a_long_prefix(tmp_path, monkeypatch, capsys, installed):
    prefix = tmp_path / ("long install path " * 5).strip()
    docs = prefix / "voxelqc" / "docs" if installed else prefix / "docs"
    docs.mkdir(parents=True)
    guide = docs / "review.md"
    guide.write_text("# Review guide")
    monkeypatch.setattr(cli, "__file__", str(prefix / "voxelqc" / "__main__.py"))
    monkeypatch.setattr("sys.argv", ["voxelqc", "--docs"])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 0
    stdout, stderr = capsys.readouterr()
    assert stdout.splitlines() == ["Documentation: https://voxelqc.readthedocs.io/", f"Offline review guide: {guide.resolve()}"]
    assert stderr == ""


def test_relative_cache_serves_mosaic_and_masked_volume(data, tmp_path, monkeypatch):
    config = Path(__file__).parent / "fixtures" / "workspace.ini"
    monkeypatch.chdir(tmp_path)
    client = create_app(config, data, Path("state"), Path("cache")).test_client()
    tasks = client.get("/api/workspace").json["tasks"]
    case = next(task for task in tasks if task["name"] == "Statistical map")["cases"][0]["id"]
    mosaic = client.get(f"/api/mosaic/{case}/underlay.png")
    volume = client.get(f"/api/volume/{case}/masked.nii.gz")
    assert mosaic.status_code == 200 and mosaic.data.startswith(b"\x89PNG")
    assert volume.status_code == 200 and volume.data.startswith(b"\x1f\x8b")
    assert (tmp_path / "cache").is_dir()


def test_updated_figure_invalidates_etag_with_same_size_and_mtime(tmp_path):
    image = tmp_path / "001.png"
    Image.new("RGB", (4, 3), "red").save(image, compress_level=0)
    saved = image.stat()
    config = tmp_path / "workspace.yaml"
    config.write_text('tasks:\n  Figures:\n    figures:\n      - path: "{subject}.png"\n')

    def client():
        return create_app(config, None, tmp_path / "state", tmp_path / "cache").test_client()

    before = client()
    case = before.get("/api/workspace").json["tasks"][0]["cases"][0]
    url = f"/api/assets/{case['assets']['figure_1']}/{image.name}"
    first = before.get(url)
    etag = {"If-None-Match": first.headers["ETag"]}
    assert before.get(url, headers=etag).status_code == 304

    replacement = tmp_path / "replacement.png"
    Image.new("RGB", (4, 3), "blue").save(replacement, compress_level=0)
    os.utime(replacement, ns=(saved.st_atime_ns, saved.st_mtime_ns))
    replacement.replace(image)
    assert image.stat().st_size == saved.st_size and image.stat().st_mtime_ns == saved.st_mtime_ns
    updated = client().get(url, headers=etag)
    assert updated.status_code == 200 and updated.data == image.read_bytes() != first.data
