"""Disposable CLI workspace with two identical basenames and overlapping flags."""
import sys
from pathlib import Path

import nibabel as nib
import numpy as np
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from voxelqc.__main__ import main

root = Path(sys.argv[1])
mode = sys.argv[2]
images = {}
for layer in ("raw", "processed"):
    for subject in ("001", "002", "003"):
        if (layer, subject) in {("raw", "003"), ("processed", "002")}:
            continue
        folder = root / layer / ("sub-" + subject)
        folder.mkdir(parents=True)
        nib.save(nib.Nifti1Image(np.arange(512, dtype=np.int16).reshape(8, 8, 8), np.eye(4)), folder / "T1.nii")
    images[layer] = {"name": layer, "path":layer + "/sub-{subject}/T1.nii"}

if mode == "new":
    args = ["--root", str(root)]
else:
    config = root / "review.yaml"
    layers = ["raw", "processed"] if mode == "raw" else ["processed", "raw"]
    task = {"images":images, "default_underlay":None, "default_overlays":layers, "default_display":"grid"}
    if mode == "flags":
        for visit in ("01", "02"):
            for run in ("01", "02"):
                folder = root / "001" / visit / run
                folder.mkdir(parents=True)
                (folder / "scan.nii").write_bytes((root / "raw/sub-001/T1.nii").read_bytes())
        (root / "flags.csv").write_text("subject,session,run,reason\n001,01,,Motion\n001,,01,Marker\n")
        task = {"images":{"scan":{"name":"T1", "path":"{subject}/{session}/{run}/scan.nii"}},
                "flag_list":"flags.csv"}
    config.write_text(yaml.safe_dump({"tasks":{"QC":task}}, sort_keys=False))
    args = [str(config)]
sys.argv = ["voxelqc", *args, "--state", str(root/"state"), "--cache", str(root/"cache"), "--port", "0"]
main()
