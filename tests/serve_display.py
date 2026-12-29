"""Synthetic MRI phantoms and two configurations sharing only disposable review state."""
from pathlib import Path
import sys
from threading import Thread

import nibabel as nib
import numpy as np
from werkzeug.serving import make_server
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from voxelqc.server import create_app


def fixtures(root):
    tasks = {}

    def save(name, values, affine=np.eye(4), *, label=False, version=1, endian="<", scaling=None, invalid=False):
        kind = nib.Nifti1Image if version == 1 else nib.Nifti2Image
        header = kind.header_class(endianness=endian)
        header.set_data_dtype(values.dtype)
        image = kind(values, affine, header)
        image.set_sform(affine, 1)
        image.set_qform(None, 0)
        image.header.set_xyzt_units("mm", "msec")
        if values.ndim == 4:
            image.header["pixdim"][4] = 800
        if invalid:
            image.header["pixdim"][2] = np.nan
        if label:
            image.header.set_intent("label")
        if scaling:
            image.header["scl_slope"], image.header["scl_inter"] = scaling
        nib.save(image, root / (name + ".nii"))

    def task(name, base, overlay=None, **options):
        # Single-case tasks still exercise case review and saved evidence.
        if "{subject}" not in base and (not overlay or "{subject}" not in overlay):
            single = root / (base + "-01.nii")
            if not single.exists():
                single.write_bytes((root / (base + ".nii")).read_bytes())
            base += "-{subject}"
        images = dict(t1=dict(name="T1", path=base + ".nii"))
        if overlay:
            images["map"] = dict(name="Map", path=overlay + ".nii")
            options.setdefault("default_overlays", ["map"])
            options.setdefault("overlay_alpha", 1)
        tasks[name] = dict(images=images, default_mode="interactive", n_slices=3, dpi=72) | options

    for name, count in (("Peaks", 1201), ("Sparse", 17)):
        signal = np.full(count, 10, dtype=np.float32)
        if name == "Peaks":
            signal[[100, 600, 1100]] = 95
        else:
            signal[:] = np.nan
            signal[[4, 8, 12]] = (1, 15, 3)
        save(name, np.broadcast_to(signal, (5, 5, 5, count)))
        (root / f"{name}-01.tsv").write_text("signal\tmarker\n" + "".join(
            f"{value}\t{int(value == 15)}\n" if np.isfinite(value) else "NA\t0\n" for value in signal))
        task(name, name, underlay_vmin=0, underlay_vmax=100,
             timeline=dict(t1=dict(file=name + "-{subject}.tsv",
                                   traces=[dict(column="signal"), dict(column="marker", kind="marker")])))

    x, y, z = np.indices((65, 49, 41))
    inside = ((x - 32) / 30)**2 + ((y - 24) / 22)**2 + ((z - 20) / 18)**2 <= 1
    core = (x - 32)**2 + (y - 24)**2 + (z - 20)**2 <= 7**2
    anatomy = np.where(inside, 70 + (x + y + z) % 70, 0).astype(np.float32)
    anatomy[(x - 19)**2 + (y - 24)**2 + (z - 20)**2 <= 4**2] = 255
    limits = dict(underlay_vmin=0, underlay_vmax=255)
    for name, value in (("Zero", 0), ("Missing", np.nan), ("Positive", np.inf), ("Negative", -np.inf)):
        save(name, np.where(core, value, anatomy), version=2)
        task(name, name, **limits)
        exterior = ~inside
        if name == "Positive":
            exterior &= (z >= 16) & (z <= 25)
        save(name + "Shell", np.where(exterior, value, anatomy))
        task(name + " shell", name + "Shell")
    save("brain", anatomy)
    save("mask", (inside & (x > 10) & (x < 54) & (y > 9) & (y < 39) & (z > 6) & (z < 34)).astype(np.uint8))
    task("Brain", "brain", **limits)
    # A smaller support than the anatomy gives the mask a different automatic
    # slice schedule unless both panes explicitly share a reference.
    save("small-01", (core & (z > 20)).astype(np.uint8))
    save("paired-01", anatomy)
    save("paired-02", anatomy)
    for name, display in (("Named pair", "side_by_side"), ("Independent grid", "grid")):
        task(name, "paired-{subject}", "small-{subject}", default_display=display,
             default_mode="mosaic", n_slices=27, **limits)
        tasks[name]["images"]["extra"] = dict(name="Extra", path="mask.nii")
    task("Missing base", "paired-{subject}", "mask", default_display="side_by_side",
         default_mode="mosaic", default_underlay="required")
    tasks["Missing base"]["images"]["required"] = dict(name="Required", path="small-{subject}.nii")
    # NIfTI-1 stores the slope as float32. 100 * float32(.01) is below
    # one in physical units but rounds to one in a float32 display texture.
    shell = np.where(core, 200, np.where(inside, 100, 0)).astype(np.int16)
    save("exact", shell / 100)
    save("scaled", shell, scaling=(.01, 0))
    save("series", np.stack([shell, shell + (shell == 100)], axis=-1), scaling=(.01, 0))
    for name in ("exact", "scaled", "series"):
        task("Cutoff " + name, "brain", name, vmin=1, vmax=2, **limits)
    block = np.maximum.reduce([np.abs(x-32), np.abs(y-24), np.abs(z-20)])
    save("tissue", np.where(block <= 9, np.where(x < 30, 140, 220), 70).astype(np.int16))
    save("cube", (block <= 15).astype(np.uint8))
    task("Tissue", "tissue", **limits)
    task("Outline", "tissue", "cube", vmin=0, vmax=1, **limits)
    save("all", np.full(x.shape, 50, dtype=np.int16))
    for mode in ("mosaic", "interactive"):
        for name, display, overlays in (("base", "underlay", []), ("explicit", "underlay", ["map"]),
                                        ("combined", "combined", ["map"])):
            task(mode + " " + name, "brain", "all", default_mode=mode, default_underlay="t1",
                 default_display=display, default_overlays=overlays, vmin=0, vmax=100, **limits)
    for alpha in ("implicit", "zero"):
        task("Required " + alpha, "mask", "brain", images=dict(
             seg=dict(name="ROI", path="mask-{subject}.nii"), t1=dict(name="T1", path="brain.nii")),
             default_mode="mosaic", default_underlay=None, default_overlays=["seg"],
             ratings=dict(coverage=dict(choices=[1, 2, 3])), vmin=0, vmax=1, **limits)
        del tasks["Required " + alpha]["overlay_alpha"]
    tasks["Required zero"]["overlay_alpha"] = 0

    parcels = np.where(inside, np.where(x < 24, 1001, 2001), 0).astype(np.int16)
    for name, label in (("Label", True), ("Scalar", False)):
        for case, values in (("01", parcels), ("02", np.where(inside, 3002 - parcels, 0))):
            save(name + case, values, label=label)
        task(name, "brain", name + "{subject}", vmin=0, vmax=2200, **limits)
    crop = np.ones((17, 17, 17), dtype=np.uint8)
    padded = np.zeros(x.shape, dtype=np.uint8)
    padded[8:25, 16:33, 12:29] = crop
    offset = np.eye(4)
    offset[:3, 3] = (8, 16, 12)
    for version in (1, 2):
        save("crop" + str(version), crop, offset, label=True, version=version)
        task(f"Crop {version}", "brain", "crop" + str(version), vmin=0, vmax=10, **limits)
    save("padded", padded, label=True)
    task("Padded", "brain", "padded", vmin=0, vmax=10, **limits)

    bands = np.where(inside, np.select([x < 20, x < 31, x < 42], [.5, 1., 1.5], 2.), 0)
    for name, scale in (("SI", 1e-9), ("Small", 1e-6), ("Limit", 5e-6), ("Converted", 1e-3)):
        for case, values in (("01", bands), ("02", np.where((x-26)**2+(y-24)**2+(z-20)**2 <= 16, 2, bands))):
            save(name + case, (values * scale).astype(np.float32))
        task(name, name + "{subject}", underlay_vmin=0, underlay_vmax=2*scale)
        task(name + " auto", name + "{subject}")
        task(name + " overlay", "brain", name + "{subject}", vmin=0, vmax=2*scale, **limits)

    slabs = np.array([-6, -2, -1, 0, 1, 2, 6, 4], dtype=np.int16)[np.minimum(7, x // 8)]
    save("slabs", np.stack([slabs, -slabs], axis=-1))
    task("Signed", "brain", "slabs", signed_overlay=True, signed_threshold=2, signed_max=6, **limits)

    spacing = np.diag([1., 3., 2., 1.])
    spacing[:3, 3] = (-31, -30, -30)
    i, j, k = np.indices((63, 21, 31))
    sphere = ((i - 31)**2 + (3*j - 30)**2 + (2*k - 30)**2 <= 24**2).astype(np.uint8)
    for version in (1, 2):
        for name, invalid in (("Good", False), ("Invalid", True)):
            key = name + str(version)
            save(key, sphere, spacing, invalid=invalid, version=version)
            task(key, key, underlay_vmin=0, underlay_vmax=1)
        for suffix, endian in (("LE", "<"), ("BE", ">")):
            for name, slope in (("Disabled", 0), ("Active", -2)):
                key = name + str(version) + suffix
                save(key, np.full(x.shape, 5 if slope else 0, dtype=np.int16), version=version, endian=endian, scaling=(slope, 100))
                task(key, "brain", key, vmin=0, vmax=100, **limits)
    for degrees in (5, 32):
        angle = np.deg2rad(degrees)
        fine = np.eye(4)
        fine[:2, :2] = [[np.cos(angle), -np.sin(angle)], [np.sin(angle), np.cos(angle)]]
        coarse = fine @ np.diag([2, 2, 2, 1])
        labels = np.arange(1, 1251, dtype=np.float32).reshape((25, 25, 2))
        fine_labels = labels[np.ix_(*(np.minimum((np.arange(2*n) + 1) // 2, n-1) for n in labels.shape))]
        # Extend one field past the high face, including additional integer
        # texture coordinates. Out-of-bounds ties must stay transparent.
        if degrees == 32:
            fine_labels = np.pad(fine_labels, [(0, 4), (0, 4), (0, 0)])
        save(f"fine{degrees}", np.full(fine_labels.shape, 60, dtype=np.int16), fine)
        for name, values, affine in (("Native", labels, coarse), ("Reference", fine_labels, fine)):
            save(name + str(degrees), values, affine)
            task(name + str(degrees), f"fine{degrees}", name + str(degrees), vmin=0, vmax=1250, **limits)
    return tasks


if __name__ == "__main__":
    folder = Path(sys.argv[1])
    tasks = fixtures(folder)
    for variant in ("implicit", "explicit"):
        if variant == "explicit":
            tasks["Required implicit"]["overlay_alpha"] = .5
        config = folder / (variant + ".yaml")
        config.write_text(yaml.safe_dump(dict(tasks=tasks), sort_keys=False))
        app = create_app(config, folder, folder / "reviews", folder / "cache")
        server = make_server("127.0.0.1", 0, app, threaded=True)
        print(f"{variant} http://127.0.0.1:{server.server_port}", flush=True)
        if variant == "implicit":
            Thread(target=server.serve_forever, daemon=True).start()
        else:
            server.serve_forever()
