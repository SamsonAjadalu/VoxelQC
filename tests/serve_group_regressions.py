"""Create synthetic scans and serve one disposable workspace for Group QC browser tests."""
import sys
from pathlib import Path

import nibabel as nib
import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from voxelqc.__main__ import main


def masks(root):
    for index, spacing in enumerate((1., 2., 2.5)):
        side = int(20 / spacing)
        grid = np.diag([-spacing, spacing, spacing, 1.])
        for position in range(3):
            subject = f"{'ABC'[index]}{position + 1}"
            values = np.ones((side, side, side), dtype=np.uint8)
            for image, data in (("mask", values), ("raw", values * (index * 3 + position + 1))):
                volume = nib.Nifti2Image(data, grid)
                volume.header.set_xyzt_units("mm")
                volume.set_qform(grid, 1)
                volume.set_sform(grid, 1)
                nib.save(volume, root / f"{subject}-{image}.nii")


if __name__ == "__main__":
    workspace = Path(sys.argv[1])
    folder = workspace.parent
    if sys.argv[2] == "masks":
        masks(folder)
    elif sys.argv[2] == "runs":
        for subject in "ABCDEFG":
            for run in range(1, 7 if subject == "A" else 2):
                path = folder / f"{subject}-{run}.nii"
                if not path.exists():
                    nib.save(nib.Nifti1Image(np.ones((3, 3, 3)), np.eye(4)), path)
    elif sys.argv[2] == "signed":
        for index in range(22):
            Image.new("RGB", (16, 16), (index, 0, 0)).save(folder / f"P{index}.png")
    elif sys.argv[2] == "legacy":
        for name in ("A-1", "A-2", "B-1"):
            Image.new("RGB", (16, 16), "blue").save(folder / f"{name}.png")
    else:
        for name, color in (("a", "red"), ("b", "blue")):
            Image.new("RGB", (16, 16), color).save(folder / f"{name}.png")
            if sys.argv[2] == "paired":
                nib.save(nib.Nifti1Image(np.ones((3, 3, 3)), np.eye(4)), folder / f"{name}.nii")
    sys.argv = ["voxelqc", str(workspace), "--state", str(folder / "state"), "--cache", str(folder / "cache"),
                "--port", "0"]
    main()
