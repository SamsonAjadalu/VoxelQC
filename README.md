# VoxelQC

VoxelQC runs a local browser workspace for reviewing MRI, saved figures, and QC measurements. Open a CSV or TSV to explore a cohort, or use a YAML file to review scans by subject, session, and run.

## Install

Use Python 3.12 or later on Windows, macOS, or Linux. For [remote Slurm review](docs/configuration.md#remote-workspace-on-narval), Windows also requires WSL 2.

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

The package includes the NiiVue viewer. Interactive MRI requires a browser with WebGL2.

To upgrade in the same environment, run `python -m pip install --upgrade voxelqc`.

## Try the MRI demo

```sh
voxelqc --demo
```

Open <http://127.0.0.1:8842> when the terminal prints **Running on**. The demo opens the bundled MNI152 2009c asymmetric T1 template at 2 mm with its brain mask. Choose **Synthetic anatomy review** to practice flagging and reopening a saved view. Open **Group QC** to jump from a chart point to its case.

![VoxelQC showing the bundled MNI152 T1 template and brain mask](https://raw.githubusercontent.com/SamsonAjadalu/VoxelQC/v0.2.0/docs/images/bundled-demo.png)

The template and mask come from TemplateFlow and include the original MNI license and copyright notice. [Template source and license](https://www.templateflow.org/templates/MNI152NLin2009cAsym/)

## Try Group QC

Stop the demo with Ctrl+C before opening the table on port 8842. Save this as `measurements.csv`.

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

Leave the command running. When the terminal prints **Running on**, open <http://127.0.0.1:8842> in your browser. Try **Distribution** for one metric, or **Scatter** with `mean_signal` and `motion` to compare them.

## Review MRI

To create a workspace in your browser, run `voxelqc` and open <http://127.0.0.1:8842>. Choose a local dataset folder, review the suggested scan paths, and save the YAML. See the [workspace setup guide](https://voxelqc.readthedocs.io/en/latest/#folder).

Save this as `workspace.yaml`.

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

Stop the table workspace with Ctrl+C before starting the scan workspace.

```sh
voxelqc workspace.yaml
```

Open <http://127.0.0.1:8842> once the workspace is ready. Use **Cases** to choose a scan, **Mosaic** or **Interactive** to inspect it, and **Pass** or **Flag** to record a review. Reopen the same workspace to resume.

To keep both workspaces open, start the second one in another terminal on a different port.

```sh
voxelqc workspace.yaml --port 8896
```

Open <http://127.0.0.1:8896> for that command. If you choose another port, use the exact address printed in the terminal.

## Documentation

Open the [illustrated VoxelQC guide](https://voxelqc.readthedocs.io/) for step-by-step examples. Run `voxelqc --docs` to print the website address and the path to the offline review guide.

- `workspace-builder.md` shows how to add tables, ratings and measurements in the browser.
- `configuration.md` covers workspace YAML, image layers, metadata, Group QC and pipeline flags.
- `review.md` covers scan controls, saved reviews, and Group QC with screenshots.
- `development.md` covers the synthetic demo, tests, and wheel builds.

## Contributing

Report bugs through [GitHub Issues](https://github.com/SamsonAjadalu/VoxelQC/issues) and include steps to reproduce them.
For code changes, see the [development guide](https://github.com/SamsonAjadalu/VoxelQC/blob/v0.2.0/docs/development.md) for setup and tests.

## License

VoxelQC’s source uses the MIT License. The wheel includes the project license, third-party notices, and the original license for the bundled MNI152 reference.
