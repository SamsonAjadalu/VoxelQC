"""Generate deterministic inputs outside the repository; never overwrite an existing dataset."""
import argparse
from pathlib import Path

import nibabel as nib
import numpy as np
from PIL import Image


def generate(root):
    root.mkdir(parents=True, exist_ok=False)
    qc = root / "qc"
    qc.mkdir()
    grid = np.indices((31, 29, 25))
    x, y, z = grid
    brain = ((x-15)/12)**2 + ((y-14)/11)**2 + ((z-12)/10)**2 < 1
    base = np.where(brain, 25 + 2*x + y + z, 0).astype("float32")
    base[20, 12, 15] = 255
    overlay = np.zeros_like(base)
    overlay[19:22, 11:14, 14:17] = 4
    overlay[9:12, 15:18, 8:11] = -3
    affine = np.array([[-2,0,0,30], [0,2,0,-28], [0,0,2,-24], [0,0,0,1]], dtype=float)
    def volume(path, data, transform, space=1):
        im = nib.Nifti1Image(data, transform)
        im.header.set_xyzt_units("mm")
        im.set_qform(transform,space)
        im.set_sform(transform,space)
        nib.save(im,path)
    for path in ("001/visit-A","001/visit-B","010/visit-A","002"):
        folder = root / path
        folder.mkdir(parents=True)
        volume(folder / "anat.nii.gz", base, affine)
        if path != "001/visit-A":
            continue
        volume(folder / "signed.nii", overlay, affine)
        volume(folder / "mask.nii.gz", brain.astype("uint8"), affine)
        shifted = affine.copy()
        shifted[0,3] += 18
        volume(folder / "shifted.nii.gz", base, shifted, space=4)
    svg = '<svg xmlns="http://www.w3.org/2000/svg" width="320" height="120" viewBox="0 0 320 120"><rect width="320" height="120" fill="#151719"/><path fill="none" stroke="#a7d6dd" stroke-width="3" d="M0 70 L65 40 100 56 140 16 186 90 240 47 320 53"/></svg>'
    (qc / "cohort.svg").write_text(svg)
    rows = ["subject\tsession\trun\tmean_signal\tdisplacement"]
    for i,(subject,session,run) in enumerate([("001","visit-A","01"),("001","visit-A","02"),("001","visit-B","01"),("010","visit-A","01"),("020","","01")]):
        folder = root / subject / session / "func" / run
        folder.mkdir(parents=True)
        img = Image.fromarray(np.tile((np.arange(192) * (3+i) % 256).astype("uint8"),(92,1)))
        img.save(folder / "carpet.png")
        if session:
            (folder / "motion.svg").write_text(svg)
        if i == 0:
            img.convert("RGB").save(root / subject / session / "mosaic.jpg")
        if not session:
            continue
        rows.append("\t".join((subject, session, run, f"{76.5-i*4:.2f}", f"{0.15+i*0.4:.2f}")))
    (qc / "run_metrics.tsv").write_text("\n".join(rows)+"\n")
    (qc / "participants.csv").write_text("id,site,expert_rating\n001,East,Pass\n002,West,Artifact\n010,East,Pass\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("directory",type=Path)
    generate(p.parse_args().directory)
