# Development

## Run from source

Use [uv](https://docs.astral.sh/uv/) and Node.js 24 with npm. From the checkout, run the setup script to create a Python 3.12 environment, install the locked dependencies, and build the viewer bundle.

```sh
bash scripts/setup-workspace.sh
```

`voxelqc --demo` opens the small packaged demo. The source fixture also exercises anatomy, overlays, differing grids, saved figures, and Group QC. Generate it in a new directory. This command keeps demo reviews and generated images separate from your regular workspaces.

```sh
work=$(mktemp -d)
.venv/bin/python scripts/make_demo.py "$work/scans"
.venv/bin/python -m voxelqc tests/fixtures/workspace.yaml \
  --root "$work/scans" --state "$work/state" --cache "$work/cache"
```

Leave the command running and open <http://127.0.0.1:8842> when it prints the address. The test suite adds other workflows to its own fixture, including named and fixed-path MRI tasks, ratings, and 4D review.

## Run tests

```sh
.venv/bin/python -m pytest -q tests
npx playwright install chromium
npm test
```

The browser suite starts a loopback server with a temporary dataset and review database. Set `VOXELQC_TEST_PORT` if its port is occupied. Run `npm run build` after changing the NiiVue integration.

The remote workflow tests use simulated SSH and Slurm commands and a local, mutually authenticated TLS relay with the actual viewer. They require the `openssl` command. The live Narval acceptance test uses a synthetic workspace on the cluster. Check first-launch installation and decline, reuse on a second launch, cancellation, and independent review records for two approved accounts.

## Build and verify a wheel

With uv, Node.js 24, and npm installed, build the wheel from the checkout.

```sh
uv build --wheel --python 3.12
```

To verify a release from its source archive, build the archive and then build the wheel from it.

```sh
uv build --sdist --python 3.12
uv build dist/voxelqc-0.1.1.tar.gz --wheel --python 3.12 --out-dir dist
```

The wheel build installs the pinned JavaScript dependencies in a temporary directory and bundles them into the wheel under `dist/`. Node.js is needed only to build the package. Verify the wheel using a separate Python environment outside the checkout.

```sh
repo="$PWD"
work=$(mktemp -d)
cd "$work"
python3.12 -m venv .venv
.venv/bin/python -m pip install "$repo/dist/voxelqc-0.1.1-py3-none-any.whl"
.venv/bin/python -m pip check
.venv/bin/python -I "$repo/tests/check_installed_wheel.py"
```

The smoke test checks the installed CLI, viewer assets, Mosaic, 4D signal and timeline, flag evidence, and Group QC.

## Renderer and viewer

The interactive viewer uses [NiiVue](https://github.com/niivue/niivue). `voxelqc/static/volume.js` handles image layers, crosshairs, and world coordinates. The npm manifest and lockfile pin the bundled dependency versions.

The Mosaic renderer in `voxelqc/mosaic.py` generates slice images from the workspace volumes and uses their voxel spacing.
