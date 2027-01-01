"""Run with the Python interpreter from a clean wheel installation, using -I."""

import hashlib
import io
import json
from importlib.metadata import distribution
from importlib.resources import files
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from urllib.request import urlopen

import nibabel as nib
import numpy as np
from PIL import Image

from voxelqc import mosaic
from voxelqc.server import create_app


def main():
    assert Path(mosaic.__file__).is_relative_to(Path(sys.prefix))
    metadata = distribution("voxelqc").metadata
    assert "Documentation, https://voxelqc.readthedocs.io/" in metadata.get_all("Project-URL", [])
    assert metadata["License-Expression"] == (
        "Apache-2.0 AND (Apache-2.0 WITH LLVM-exception) AND BSD-2-Clause "
        "AND BSD-3-Clause AND ISC AND LicenseRef-HPND-MNI AND MIT AND Zlib"
    )
    assert set(metadata.get_all("License-File") or ()) == {
        "LICENSE", "THIRD-PARTY-NOTICES.txt", "voxelqc/references/LICENSE-MNI152.txt",
    }
    cli = Path(sys.executable).with_name("voxelqc.exe" if sys.platform == "win32" else "voxelqc")
    with TemporaryDirectory() as directory:
        root = Path(directory)
        subprocess.run([cli, "--help"], cwd=root, check=True, stdout=subprocess.DEVNULL)
        guide = files("voxelqc").joinpath("docs", "review.md").resolve()
        lines = subprocess.check_output([cli, "--docs"], cwd=root, text=True).splitlines()
        assert lines == ["Documentation: https://voxelqc.readthedocs.io/", f"Offline review guide: {guide}"]
        doc_root = Path(guide).parent
        assert doc_root.is_relative_to(Path(sys.prefix).resolve())
        # PyPI renders the wheel description without a repository base for relative links.
        readme = metadata.get_payload()
        for name in ("configuration.md", "workspace-builder.md", "review.md", "development.md"):
            assert (doc_root / name).is_file()
            link = f"https://github.com/SamsonAjadalu/VoxelQC/blob/v{metadata['Version']}/docs/{name}"
            assert f"]({link})" in readme, f"Missing release guide link: {link}"
        assert (doc_root / "images" / "overlay-review.png").is_file()
        assert (doc_root / "images" / "bundled-demo.png").is_file()
        config = root / "workspace.yaml"
        config.write_bytes(files("voxelqc").joinpath("examples", "workspace.yaml").read_bytes())
        subject = root / "scans" / "001"
        subject.mkdir(parents=True)
        volume = nib.Nifti1Image(np.arange(1000, dtype=np.float32).reshape(10, 10, 10), np.eye(4))
        volume.header.set_xyzt_units("mm")
        nib.save(volume, subject / "anat.nii.gz")
        client = create_app(config, None, root / "state", root / "cache").test_client()
        for url in ("/", "/static/app.js", "/static/case-viewport.js", "/static/http.js",
                    "/static/style.css", "/static/volume.bundle.js", "/static/timeline.js",
                    "/static/image-comparison.js", "/static/group-review-queue.js", "/static/display-scale.js"):
            assert client.get(url).status_code == 200, url
        task, = client.get("/api/workspace").json["tasks"]
        case, = task["cases"]
        assert case["key"] == ["001", "", ""]
        response = client.get(f"/api/mosaic/{case['id']}/underlay.png", query_string={"layers": '["t1"]'})
        with response:
            assert response.status_code == 200, response.data
            with Image.open(io.BytesIO(response.data)) as png:
                assert png.format == "PNG"
                png.verify()
        series = nib.Nifti1Image(np.stack([np.asanyarray(volume.dataobj)] * 3, axis=-1), np.eye(4))
        series.header.set_xyzt_units("mm", "sec")
        nib.save(series, subject / "bold.nii.gz")
        (subject / "motion.tsv").write_text("motion\n0.1\n1.5\n0.2\n")
        with config.open("a") as workspace:
            workspace.write('''
  Functional review:
    images:
      bold: {name: BOLD, path: "{subject}/bold.nii.gz"}
    timeline:
      bold:
        file: "{subject}/motion.tsv"
        traces: [{column: motion}]
''')
        updated = create_app(config, None, root / "state", root / "cache").test_client()
        run = updated.get("/api/workspace").json["tasks"][1]["cases"][0]["id"]
        assert updated.get(f"/api/timeline/{run}/bold").json["traces"][0]["values"] == [0.1, 1.5, 0.2]
        assert updated.get(f"/api/volume/{run}/image/bold/voxel/4/4/4").json["values"] == [444, 444, 444]
        stamp = updated.get(f"/api/geometry/{run}").json["headers"]["bold"]["interactive_revision"]
        evidence = dict(display="underlay", frames={"bold": 2}, sources={"bold": stamp},
                        positions={"underlay": [4, 4, 4]}, mask=False, settings={}, zoom=1,
                        cameras={"underlay": {"pan": [0, 0, 0], "sliceType": 0, "azimuth": 0, "elevation": 0}},
                        layers={"underlay": "bold", "overlays": [], "comparison": None,
                                "selected": "bold", "settings": {}})
        assert updated.put(f"/api/review/{run}", json={"status": "Flagged", "evidence": evidence}).json["evidence"] == evidence
        measurements = root / "measurements.csv"
        measurements.write_text("specimen,first,second,image\na,2,4,scans/001/anat.nii.gz\nb,3,1,\nc,8,3,\n")
        table = create_app(measurements, None, root / "state", root / "cache").test_client()
        assert b"group.js" in table.get("/").data
        for url in ("/group", "/static/group.js", "/static/group-row-picker.js", "/static/group.css",
                    "/static/group-queue-controls.js", "/static/group-cases.js", "/static/group-preferences.js",
                    "/static/group-queue-preview.js", "/static/group-table.js", "/static/group-csv.js",
                    "/static/workspace-builder.js", "/static/workspace-builder.css"):
            assert table.get(url).status_code == 200, url
        case_id = table.get("/api/group/table").json["rows"][0]["case_id"]
        assert table.get(f"/api/geometry/{case_id}").json["headers"]["underlay"]["shape"] == [10, 10, 10]
        scores = table.get("/api/group/pca?column=first&column=second").json["points"]
        assert len(scores) == 3
        check_demo(cli, root)
    print("Installed CLI, demo, viewer assets, mosaics, timeline, flag evidence and Group QC passed.")


def check_demo(cli, root):
    log = root / "demo-startup.log"
    with log.open("w") as output, subprocess.Popen([cli, "--demo", "--port", "0",
            "--state", root / "demo-state", "--cache", root / "demo-cache"], cwd=root,
            stdout=subprocess.DEVNULL, stderr=output, text=True) as demo:
        try:
            deadline = monotonic() + 30
            while monotonic() < deadline and demo.poll() is None:
                lines = log.read_text().splitlines()
                if address := next((line for line in lines if line.startswith("Running on ")), None):
                    origin = address.split()[2]
                    break
                sleep(0.05)
            else:
                raise AssertionError(f"The installed demo did not start: {log.read_text()}")
            with urlopen(origin + "/api/workspace", timeout=10) as response:
                workspace = json.load(response)
            reference, synthetic = workspace["tasks"][:2]
            assert reference["scope"] == "direct" and len(synthetic["cases"]) == 2
            assets = reference["cases"][0]["assets"]
            for role, wanted in {
                "t1": "e7e3fbdd4ea56da4bfb0eed3aaab6cf0b689b3dee7a22cf02bad19b5cf7c4a4f",
                "mask": "b9c0c51465ed3a8aac2878923ca3fde123d100ee1e4ac05d127f5e16803722b2",
            }.items():
                asset = assets[role]
                with urlopen(f"{origin}/api/assets/{asset}/{workspace['filenames'][asset]}", timeout=10) as response:
                    assert hashlib.sha256(response.read()).hexdigest() == wanted
            with urlopen(origin + "/api/group/table?task=Demo+measurements", timeout=10) as response:
                rows = json.load(response)["rows"]
            assert [row["case_id"] for row in rows] == [case["id"] for case in synthetic["cases"]]
        finally:
            demo.terminate()
            demo.wait(timeout=10)


if __name__ == "__main__":
    main()
