"""Isolated browser fixture with automatically released port and disposable state."""
import os
import sys
import nibabel as nib
import numpy as np
from PIL import Image
from functools import partial as bind
from pathlib import Path
from tempfile import TemporaryDirectory
from werkzeug.serving import make_server
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.make_demo import generate
from legacy_review_fixture import legacy_fixture_sections
from voxelqc import config as workspace_config
from voxelqc.server import create_app

with TemporaryDirectory(prefix="voxelqc-browser-") as d:
    root = Path(d)
    generate(root / "dataset")
    (root / "dataset/qc/participants.csv").write_text(
        "id,site,expert_rating,mask_score\n001,East,Pass,0.9\n002,West,Artifact,0.6\n010,East,Pass,0.8\n"
    )
    participants = root / "dataset" / "participant-figures"
    participants.mkdir()
    for subject in ("001", "010"):
        source = root / "dataset" / subject / "visit-A/func/01/carpet.png"
        (participants / f"{subject}.png").write_bytes(source.read_bytes())
    for run, names in (("01", ("carpet", "movement", "summary")), ("02", ("movement", "summary"))):
        folder = root / "dataset" / "figure-collection" / "001" / "visit-A" / run
        folder.mkdir(parents=True)
        for index, name in enumerate(names):
            values = np.tile((np.arange(192) * (index + 3) % 256).astype(np.uint8), (92, 1))
            Image.fromarray(values).save(folder / f"{name}.png")
    signed = root/"dataset/001/visit-A/signed.nii"
    original = nib.load(signed)
    values = np.asarray(original.dataobj).copy()
    upgraded = nib.Nifti2Image(values[..., None], original.affine)
    upgraded.header.set_xyzt_units("mm")
    upgraded.set_sform(original.affine,1)
    upgraded.set_qform(original.affine,1)
    nib.save(upgraded,signed)
    nib.save(nib.MGHImage(values.astype(np.float32), original.affine),
             signed.with_suffix(".mgz"))
    scalars = root / "dataset" / "coverage"
    scalars.mkdir()
    missing = np.full((8, 8, 8), np.nan, dtype=np.float32)
    nib.save(nib.Nifti1Image(missing, np.eye(4)), scalars / "entirely-missing.nii")
    partial = missing.copy()
    partial[1:6, 1:6, 1:6] = np.arange(125).reshape(5, 5, 5)
    partial[6, 6, 6], partial[7, 7, 7] = np.inf, -np.inf
    nib.save(nib.Nifti1Image(partial, np.eye(4)), scalars / "partial.nii")
    padded = np.zeros((16, 16, 16), dtype=np.float32)
    padded[4:12, 4:12, 4:12] = 50
    padded[6:10, 6:10, 6:10] = 0
    padding = root / "dataset" / "padding"
    padding.mkdir()
    overlay_padding = np.zeros_like(padded)
    overlay_padding[5:11, 5:11, 5:11] = 95
    overlay_padding[7:9, 7:9, 7:9] = 0
    (padding / "overlays").mkdir()
    (padding / "acquired").mkdir()
    acquired = np.where(overlay_padding == 0, 2, overlay_padding)
    for name, values in (("001.nii", padded), ("overlays/001.nii", overlay_padding), ("acquired/001.nii", acquired)):
        image = nib.Nifti1Image(values, np.eye(4))
        image.header.set_xyzt_units("mm")
        image.set_sform(np.eye(4), 1)
        nib.save(image, padding / name)
    precision = root / "dataset" / "precision"
    precision.mkdir()
    x, y, z = np.indices((8, 8, 8))
    stored = np.where(x < 2, 1 + x + y + z, 1e9 + 1 + (x + y + z) % 16)
    for subject, values, intercept in (("001", stored, -1e9), ("002", stored - 1e9, 0)):
        image = nib.Nifti2Image(values, np.eye(4))
        image.header.set_xyzt_units("mm")
        image.set_sform(np.eye(4), 1)
        image.header.set_slope_inter(1, intercept)
        nib.save(image, precision / f"{subject}.nii")
    automatic = root / "dataset" / "automatic-precision"
    automatic.mkdir()
    native = np.where(x < 4, 0, 20 + 2 * (x + y + z))
    for subject, values, intercept in (("001", (native + 100).astype(np.int16), -100),
                                       ("002", native.astype(np.int16), 0), ("003", native.astype(np.float64), 0)):
        image = nib.Nifti2Image(values, np.eye(4))
        image.header.set_xyzt_units("mm")
        image.set_sform(np.eye(4), 1)
        image.header.set_slope_inter(1, intercept)
        nib.save(image, automatic / f"{subject}.nii")
    series = root / "dataset" / "series"
    series.mkdir()
    for participant in ("001", "002"):
        for role, offset in (("raw", 0), ("processed", 5)):
            frames = np.zeros((16, 16, 16, 4), dtype=np.int16)
            for index in range(frames.shape[3]):
                frames[3:13, 3:13, 3:13, index] = 20 * (index + 1) + offset
            image = nib.Nifti1Image(frames, np.eye(4))
            image.header.set_xyzt_units("mm", "sec")
            image.set_sform(np.eye(4), 1)
            nib.save(image, series / f"{participant}-{role}.nii.gz")
            if role == "processed":
                # Named-view evidence must restore a window that originally came from another frame.
                frames[3:13, 3:13, 3:13, :] = np.arange(1, 11)[:, None] * np.arange(1, 5)[None, :]
                image = nib.Nifti1Image(frames, np.eye(4), image.header.copy())
                nib.save(image, series / f"{participant}-named-processed.nii.gz")
    (series / "001-raw.csv").write_text("movement,marked\n0.1,0\n0.2,0\n1.7,1\nNA,0\n")
    (series / "001-processed.tsv").write_text("volume\tsignal\n2\t1.8\n0\t0.3\n")
    (series / "002-raw.csv").write_text("movement,marked\n0.1,0\n0.2,0\n")
    for subject, run in (("001", "01"), ("002", "02")):
        (series / f"{subject}-carpet.png").write_bytes((root / "dataset/001/visit-A/func" / run / "carpet.png").read_bytes())
    (series / "001-motion.svg").write_bytes((root / "dataset/001/visit-A/func/01/motion.svg").read_bytes())
    metric_series = root / "dataset" / "metrics-series"
    metric_series.mkdir()
    for participant in ("001", "002"):
        (metric_series / f"{participant}-raw.nii.gz").write_bytes((series / f"{participant}-raw.nii.gz").read_bytes())
    grid_images = {}
    for index in range(1, 19):
        layer = f"layer{index:02}"
        if index == 15:
            grid_images[layer] = ("Motion series", "series/{subject}-named-processed.nii.gz")
            continue
        grid_images[layer] = (f"Map {index:02}", f"large-grid/{{subject}}/{layer}.nii.gz")
        for participant in ("001", "002"):
            directory = root / "dataset" / "large-grid" / participant
            directory.mkdir(parents=True, exist_ok=True)
            values = np.zeros((16, 16, 16), dtype=np.int16)
            values[3:13, 3:13, 3:13] = np.arange(index, index + 10)[:, None, None]
            image = nib.Nifti1Image(values, np.eye(4))
            image.header.set_xyzt_units("mm")
            image.set_sform(np.eye(4), 1)
            nib.save(image, directory / f"{layer}.nii.gz")
    for name, bounds in (("binary", np.s_[4:11, 4:11, 4:11]), ("mask", np.s_[6:14, 6:14, 6:14])):
        values = np.zeros((16, 16, 16), dtype=np.uint8)
        values[bounds] = 1
        image = nib.Nifti1Image(values, np.eye(4))
        image.header.set_xyzt_units("mm")
        image.set_sform(np.eye(4), 1)
        nib.save(image, series / f"001-{name}.nii.gz")
    shifted_affine = np.eye(4)
    shifted_affine[0, 3] = 2
    values = np.zeros((16, 16, 16), dtype=np.int16)
    values[3:13, 3:13, 3:13] = 20
    image = nib.Nifti1Image(values, shifted_affine)
    image.header.set_xyzt_units("mm")
    image.set_sform(shifted_affine, 4)
    for participant in ("001", "002"):
        nib.save(image, series / f"{participant}-shifted.nii.gz")
    # A true same-space stack with different fields of view and voxel sizes.
    base_grid = np.diag([2, 2, 2, 1])
    source_grid = np.diag([3, 3, 3, 1])
    source_grid[:3, 3] = 6
    base = np.full((16, 16, 16), 50, dtype=np.int16)
    mask = np.zeros((8, 8, 8), dtype=np.uint8)
    mask[1:6, 1:6, 1:6] = 1
    run = np.stack([mask * level for level in (10, 20, 30)], axis=3)
    resampling = root / "dataset" / "resampling"
    resampling.mkdir()
    for name, data, grid in (("base", base, base_grid), ("mask", mask, source_grid), ("run", run, source_grid)):
        image = nib.Nifti1Image(data, grid)
        image.header.set_xyzt_units("mm", "sec")
        image.set_sform(grid, 1)
        nib.save(image, resampling / f"001-{name}.nii.gz")
    visibility = root / "dataset" / "visibility"
    visibility.mkdir()
    far_grid = source_grid.copy()
    far_grid[:3, 3] += 100
    for subject in ("001", "002"):
        nan = np.full(mask.shape, np.nan, dtype=np.float32) if subject == "001" else mask.astype(np.float32) * 15
        for name, data, grid, space in (("base", base, base_grid, 1), ("healthy", mask * 25, source_grid, 1),
                ("empty", np.full(mask.shape, 5, dtype=np.int16), source_grid, 1), ("nan", nan, source_grid, 1),
                ("far", mask, far_grid, 1), ("template", mask, source_grid, 4), ("later", mask, source_grid, 1)):
            if name == "later" and subject == "001":
                continue
            image = nib.Nifti1Image(data, grid)
            image.header.set_xyzt_units("mm")
            image.set_sform(grid, space)
            if name == "empty":
                image.header.set_slope_inter(1, -5)
            nib.save(image, visibility / f"{subject}-{name}.nii.gz")
    gap = np.linspace(1, 100, 16**3, dtype=np.float32).reshape((16, 16, 16))
    missing_frame = np.full_like(gap, np.nan)
    image = nib.Nifti1Image(np.stack([missing_frame, gap, missing_frame, gap * 2], axis=3), np.eye(4))
    nib.save(image, series / "001-gaps.nii.gz")
    image = nib.Nifti1Image(np.stack([np.full_like(gap, 40), gap], axis=3), np.eye(4))
    nib.save(image, series / "001-flat.nii.gz")
    dense = root / "dataset" / "dense" / "001" / "visit-A"
    dense.mkdir(parents=True)
    x, y, z = np.ogrid[-16:16, -20:20, -35:35]
    affine = np.diag([1.5, 2, 2, 1])
    for name, y_shift in [("reference", 0), ("comparison", 1)]:
        body = (x / 14) ** 2 + ((y - y_shift) / 17) ** 2 < 1
        data = np.where(body, 32 - abs(x) + abs(z) / 10, 0).astype(np.float32)
        volume = nib.Nifti1Image(data, affine)
        volume.header.set_xyzt_units("mm")
        volume.set_sform(affine, 1)
        volume.set_qform(affine, 1)
        nib.save(volume, dense / f"{name}.nii.gz")
    config = root / "workspace.yaml"
    config.write_text(Path("tests/fixtures/workspace.yaml").read_text() +
                      '\n  FreeSurfer volume:\n    underlay: "{subject}/{session}/signed.mgz"\n'
                      '  Scalar coverage:\n    underlay: "coverage/{subject}.nii"\n'
                      '  Interactive padding:\n    underlay: "padding/{subject}.nii"\n'
                      '    default_mode: interactive\n    underlay_cmap: jet\n    underlay_vmin: 0\n    underlay_vmax: 100\n'
                      '  Combined padding:\n    underlay: "padding/{subject}.nii"\n'
                      '    overlay: "padding/overlays/{subject}.nii"\n    default_mode: interactive\n'
                      '    default_display: combined\n    underlay_vmin: 0\n    underlay_vmax: 100\n'
                      '    overlay_cmap: RdBu\n    vmin: 40\n    vmax: 100\n'
                      '  Acquired background:\n    underlay: "padding/{subject}.nii"\n'
                      '    overlay: "padding/acquired/{subject}.nii"\n    default_mode: interactive\n'
                      '    default_display: combined\n    underlay_vmin: 0\n    underlay_vmax: 100\n'
                      '    overlay_cmap: jet\n    overlay_alpha: 0.8\n    vmin: 40\n    vmax: 100\n'
                      '  Dense mosaics:\n    underlay: "dense/{subject}/{session}/reference.nii.gz"\n'
                      '    overlay: "dense/{subject}/{session}/comparison.nii.gz"\n'
                      '    n_slices: 9\n    dpi: 60\n')
    with config.open("a") as file:
        file.write('  Binary mask overlay:\n    underlay: "{subject}/{session}/anat.nii.gz"\n'
                   '    overlay: "{subject}/{session}/mask.nii.gz"\n    default_mode: interactive\n'
                   '  Separate mask and overlay:\n    underlay: "series/{subject}-raw.nii.gz"\n'
                   '    overlay: "series/{subject}-binary.nii.gz"\n    mask: "series/{subject}-mask.nii.gz"\n'
                   '    default_mode: interactive\n    overlay_cmap: dark_to_bright_red\n    vmin: 0\n    vmax: 1\n'
                   '  Time series:\n    underlay: "series/{subject}-raw.nii.gz"\n'
                   '    underlay_name: Raw\n    underlay_vmin: 0\n    underlay_vmax: 100\n'
                   '    overlay: "series/{subject}-processed.nii.gz"\n'
                   '    overlay_name: Processed\n    vmin: 0\n    vmax: 100\n'
                   '    default_display: side_by_side\n'
                   '    timeline:\n      underlay:\n        file: "series/{subject}-raw.csv"\n'
                   '        traces: [{column: movement, name: Motion, units: mm}, {column: marked, kind: marker}]\n'
                   '      overlay:\n        file: "series/{subject}-processed.tsv"\n'
                   '        frame_column: volume\n        frame_base: 0\n        traces: [{column: signal}]\n'
                   '  Time series with missing voxels:\n    underlay: "series/{subject}-gaps.nii.gz"\n'
                   '    default_mode: interactive\n'
                   '  Paired opening frames:\n'
                   '    underlay: "series/{subject}-gaps.nii.gz"\n'
                   '    overlay: "series/{subject}-flat.nii.gz"\n'
                   '    underlay_name: Raw\n    overlay_name: Processed\n'
                   '    default_mode: interactive\n    default_display: side_by_side\n'
                   '  Flat opening frame:\n'
                   '    images: {signal: {name: Signal, path: "series/{subject}-flat.nii.gz"}}\n'
                   '    default_mode: interactive\n'
                   '  Manual ratings:\n    underlay: "{subject}/{session}/anat.nii.gz"\n'
                   '    ratings:\n'
                   '      motion:\n        name: Head motion\n'
                   '        choices: [{score: 0, label: None}, {score: 10, label: Severe}]\n'
                   '      confidence:\n        name: Confidence\n        choices: [5, 10]\n'
                   '      coverage:\n        name: Coverage\n        choices: [Complete, Partial]\n'
                   '  Signed named comparison:\n'
                   '    images:\n'
                   '      anatomy: {name: T1 anatomy, path: "{subject}/{session}/anat.nii.gz"}\n'
                   '      map: {name: Named statistic, path: "{subject}/{session}/signed.nii"}\n'
                   '    default_overlays: [map]\n'
                   '    default_mode: interactive\n'
                   '    signed_overlay: true\n'
                   '    signed_threshold: 0.2\n'
                   '    signed_max: 4\n'
                   '    n_slices: 3\n'
                   '    dpi: 60\n'
                   '  Named role IDs:\n'
                   '    images:\n'
                   '      underlay: {name: Structural, path: "{subject}/{session}/anat.nii.gz"}\n'
                   '      overlay: {name: Functional, path: "{subject}/{session}/signed.nii"}\n'
                   '    default_overlays: [overlay]\n'
                   '    default_mode: interactive\n'
                   '    default_display: combined\n'
                   '    n_slices: 3\n'
                   '    dpi: 60\n'
                   '  Named layers:\n'
                   '    images:\n'
                   '      raw: {name: Raw series, path: "series/{subject}-raw.nii.gz"}\n'
                   '      processed: {name: Processed series, path: "series/{subject}-named-processed.nii.gz"}\n'
                   '      coverage: {name: Run coverage, path: "series/{subject}-mask.nii.gz"}\n'
                   '      shifted: {name: Shifted reference, path: "series/{subject}-shifted.nii.gz"}\n'
                   '    default_underlay: raw\n'
                   '    default_overlays: [coverage, processed]\n'
                   '    default_display: combined\n'
                   '  Resampled layers:\n'
                   '    images:\n'
                   '      anatomy: {name: Base scan, path: "resampling/{subject}-base.nii.gz"}\n'
                   '      coverage: {name: Coarse mask, path: "resampling/{subject}-mask.nii.gz"}\n'
                   '      signal: {name: Coarse run, path: "resampling/{subject}-run.nii.gz"}\n'
                   '    default_overlays: [coverage, signal]\n'
                   '    underlay_vmin: 0\n    underlay_vmax: 100\n'
                   '    vmin: 0\n    vmax: 30\n    overlay_cmap: autumn\n    overlay_alpha: 1\n'
                   '    n_slices: 3\n    dpi: 60\n'
                   '  Stack visibility:\n'
                   '    images:\n'
                   '      base: {name: Reference, path: "visibility/{subject}-base.nii.gz"}\n'
                   '      healthy: {name: Healthy overlay, path: "visibility/{subject}-healthy.nii.gz"}\n'
                   '      empty: {name: Empty overlay, path: "visibility/{subject}-empty.nii.gz"}\n'
                   '      nan: {name: Nonfinite overlay, path: "visibility/{subject}-nan.nii.gz"}\n'
                   '      far: {name: Far overlay, path: "visibility/{subject}-far.nii.gz"}\n'
                   '      template: {name: Template overlay, path: "visibility/{subject}-template.nii.gz"}\n'
                   '      later: {name: Missing overlay, path: "visibility/{subject}-later.nii.gz"}\n'
                   '    default_overlays: [healthy, empty, nan, far, template, later]\n'
                   '    overlay_cmap: autumn\n    n_slices: 3\n    dpi: 60\n'
                   '  Required overlay:\n'
                   '    images:\n'
                   '      nan: {name: Required scan, path: "visibility/{subject}-nan.nii.gz"}\n'
                   '      base: {name: Reference, path: "visibility/{subject}-base.nii.gz"}\n'
                   '    default_overlays: [base]\n'
                   '    n_slices: 3\n    dpi: 60\n'
                   '  Fixed MRI files:\n'
                   '    images:\n'
                   '      template: {name: Analysis image, path: series/001-raw.nii.gz}\n'
                   '      statistic: {name: Coverage map, path: series/001-mask.nii.gz}\n'
                   '  Large interactive grid:\n    images:\n')
        for layer, (name, path) in grid_images.items():
            file.write(f'      {layer}: {{name: "{name}", path: "{path}"}}\n')
        overlays = ", ".join(list(grid_images)[1:])
        file.write(f'    default_underlay: layer01\n    default_overlays: [{overlays}]\n'
                   '    default_mode: interactive\n    default_display: grid\n    n_slices: 3\n    dpi: 48\n'
                   '  MRI with supporting figures:\n'
                   '    images:\n'
                   '      raw: {name: Raw series, path: "series/{subject}-raw.nii.gz"}\n'
                   '      processed: {name: Processed series, path: "series/{subject}-named-processed.nii.gz"}\n'
                   '    figures:\n'
                   '      - {name: Carpet plot, path: "series/{subject}-carpet.png"}\n'
                   '      - {name: Motion plot, path: "series/{subject}-motion.svg"}\n'
                   '    default_overlays: [processed]\n    default_display: grid\n    n_slices: 3\n    dpi: 60\n'
                   '  Measure series:\n'
                   '    images:\n'
                   '      raw: {name: Raw series, path: "metrics-series/{subject}-raw.nii.gz"}\n'
                   '      coverage: {name: Coverage, path: "series/{subject}-mask.nii.gz"}\n'
                   '    default_display: grid\n    n_slices: 3\n    dpi: 60\n'
                   '    metrics:\n'
                   '      Raw: {type: image, image: raw}\n'
                   '      Temporal: {type: temporal, image: raw}\n'
                   '  Scaled intensity:\n'
                   '    images: {scan: {name: T1, path: "precision/{subject}.nii"}}\n'
                   '    default_mode: interactive\n    underlay_vmin: 0\n    underlay_vmax: 16\n'
                   '  Automatic intensity:\n'
                   '    images: {scan: {name: T1, path: "automatic-precision/{subject}.nii"}}\n'
                   '    default_mode: interactive\n'
                   '  Participants:\n'
                   '    figures: [{name: Participant, path: "participant-figures/{subject}.png"}]\n'
                   '  Figure collection:\n'
                   '    figures:\n'
                   '      - {name: Carpet plot, path: "figure-collection/{subject}/{session}/{run}/carpet.png"}\n'
                   '      - {name: Movement, path: "figure-collection/{subject}/{session}/{run}/movement.png"}\n'
                   '      - {name: Summary, path: "figure-collection/{subject}/{session}/{run}/summary.png"}\n'
                   'group_qc:\n'
                   '  Anatomy measurements:\n    case_task: Anatomy\n')
    workspace_config.yaml_sections = bind(legacy_fixture_sections,
        ini_roles={"Anatomy", "Statistical map", "Different grids", "Unavailable task"})
    app = create_app(config, root/"dataset", root/"reviews", root/"cache")
    make_server("127.0.0.1", int(os.environ["VOXELQC_TEST_PORT"]), app, threaded=True).serve_forever()
