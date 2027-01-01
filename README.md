# VoxelQC

Review MRI scans, compare QC measurements across a cohort, and save decisions in a local browser workspace. Try the bundled demo, open a CSV or TSV table, or point VoxelQC at your scan folder.

[Documentation](https://voxelqc.readthedocs.io/) · [Quickstart](https://voxelqc.readthedocs.io/en/latest/#first)

## Install

Use Python 3.12 or later on Windows, macOS, or Linux.

**macOS or Linux**

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install voxelqc
```

**Windows (Command Prompt)**

```bat
py -3 -m venv .venv
.venv\Scripts\activate.bat
python -m pip install voxelqc
```

To upgrade an existing installation, run `python -m pip install --upgrade voxelqc` in the same environment.

## Try the MRI demo

The demo includes a reference scan, a brain mask, and synthetic cases.

```sh
voxelqc --demo
```

Leave the terminal open. Follow the address printed after **Running on**, usually <http://127.0.0.1:8842>.

![VoxelQC showing the bundled MNI152 T1 template and brain mask](https://raw.githubusercontent.com/SamsonAjadalu/VoxelQC/v0.2.0/docs/images/bundled-demo.png)

The demo shows the 2 mm MNI152 T1 template and brain mask from [TemplateFlow](https://www.templateflow.org/templates/MNI152NLin2009cAsym/). The original MNI license is included in the package.

Choose **Synthetic anatomy review** to flag a case and reopen the saved view. In **Group QC**, click a point on a chart to open its case. [Complete your first review](https://voxelqc.readthedocs.io/en/latest/#first).

Press **Ctrl+C** in the terminal to stop the workspace before starting another one on the same port.

## Try Group QC

Save the following table as `measurements.csv`.

```csv
subject,site,mean_signal,motion
001,East,76.5,0.15
002,East,68.5,0.42
003,West,72.5,0.24
004,West,64.5,0.28
```

```sh
voxelqc measurements.csv
```

Open the address printed in the terminal. Try **Distribution** for one metric, or **Scatter** with `mean_signal` and `motion` to compare them.

## Review your own MRI scans

**From a folder.** Run `voxelqc` and open the address it prints. [Choose your dataset folder](https://voxelqc.readthedocs.io/en/latest/#folder), check the suggested paths, and save the workspace.

**From a YAML file.** If you already know the scan paths, save this as `workspace.yaml`.

```yaml
dataset:
  root: ./scans

tasks:
  Anatomy:
    images:
      t1: {name: T1, path: "{subject}/anat.nii.gz"}
      mask: {name: Brain mask, path: "{subject}/mask.nii.gz"}
    default_underlay: t1
    default_overlays: [mask]
```

Put your NIfTI files in this layout, or edit the paths to match your folders. The mask is optional.

```text
workspace.yaml
scans/
  sub-001/
    anat.nii.gz
    mask.nii.gz
  sub-002/
    anat.nii.gz
```

```sh
voxelqc workspace.yaml
```

Open the printed address and choose a scan under **Cases**. Use **Mosaic** for a slice overview or **Interactive** to explore the volume in a browser with WebGL2. Choose **Pass** or **Flag** to record a decision. Reopen the same workspace to resume.

To keep the table and scans open together, activate the environment in a second terminal and start the scan workspace on another port.

```sh
voxelqc workspace.yaml --port 8896
```

Open <http://127.0.0.1:8896> for this example.

## Documentation

The [illustrated guide](https://voxelqc.readthedocs.io/en/latest/) walks you through a complete review. For data on a Slurm cluster, see [Review on a remote cluster](https://voxelqc.readthedocs.io/en/latest/#remote). Run `voxelqc --docs` to find the offline review guide.

- [Workspace builder](https://github.com/SamsonAjadalu/VoxelQC/blob/v0.2.0/docs/workspace-builder.md) — Add tables, ratings, and measurements in the browser.
- [Workspace configuration](https://github.com/SamsonAjadalu/VoxelQC/blob/v0.2.0/docs/configuration.md) — Define scan paths, image layers, metadata, and pipeline flags in YAML.
- [Review guide](https://github.com/SamsonAjadalu/VoxelQC/blob/v0.2.0/docs/review.md) — Inspect scans, save decisions, and explore Group QC.

## Contributing

See the [development guide](https://github.com/SamsonAjadalu/VoxelQC/blob/v0.2.0/docs/development.md) for setup, tests, and wheel builds.
Report bugs through [GitHub Issues](https://github.com/SamsonAjadalu/VoxelQC/issues) and include steps to reproduce them.

## License

VoxelQC’s source uses the MIT License. The wheel includes the project license, third-party notices, and the original license for the bundled MNI152 reference.
