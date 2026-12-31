# Development

## Run from source

Use [uv](https://docs.astral.sh/uv/) and Node.js 24 with npm. From the checkout, run the setup script to create a Python 3.12 environment, install the locked dependencies, and build the viewer bundle.

```sh
bash scripts/setup-workspace.sh
```

`.venv/bin/python -m voxelqc --demo` opens the small packaged demo. The source fixture also exercises anatomy, overlays, differing grids, saved figures, and Group QC. Generate it in a new directory. This command keeps demo reviews and generated images separate from your regular workspaces.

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

For Windows local review, use a disposable checkout and activate a Python 3.12+ environment in Command Prompt. Install the built wheel and pytest. The three excluded modules use Unix fixtures for Slurm. The Windows transport tests run in the standard suite. For a live Windows review, verify the default WSL 2 distribution can reach the cluster using OpenSSH and has OpenSSL installed.

```bat
python -m pip install dist\voxelqc-0.2.0-py3-none-any.whl pytest
python -m pip check
python -I tests\check_installed_wheel.py
python -m pytest -q tests --ignore=tests/test_remote.py --ignore=tests/test_remote_install.py --ignore=tests/test_remote_integrity.py
```

The browser suite starts a loopback server with a temporary dataset and review database. Set `VOXELQC_TEST_PORT` if its port is occupied. Run `npm run build` after changing the NiiVue integration.

The remote tests require Bash, the OpenSSH client (`ssh`) and `openssl` on your PATH. They simulate SSH and Slurm commands and exercise the viewer over a local, mutually authenticated TLS relay. Run `.venv/bin/python -m pytest -q tests/test_remote.py` and `npx playwright test tests/remote-transport.spec.js` to check startup, an offline save, a lost reply after a committed save and recovery in a fresh viewer process.

For live acceptance on Narval, use synthetic data and two approved accounts with separate private work directories. Check first-launch decline, installation and reuse, then verify that both reviewers can save different decisions for the same case. Let a short allocation expire and check the terminal reports the scheduler state. Relaunch with the printed command and confirm the original decision and notes return for that account. Use Ctrl+C to stop the new job and check cancellation.

## Check dependency compatibility

The development lock reproduces a known environment. The wheel uses the runtime ranges in `pyproject.toml`. Check both ends of those ranges in fresh environments. Use Python 3.12 for the oldest supported wheels. Newer Python versions can require newer dependencies.

```sh
work=$(mktemp -d)
uv pip compile pyproject.toml --python 3.12 --resolution lowest-direct --no-deps --only-binary :all: -o "$work/minimum.txt"
uv venv --python 3.12 "$work/minimum"
uv pip install --python "$work/minimum/bin/python" --only-binary :all: -c "$work/minimum.txt" -r pyproject.toml pytest
uv pip check --python "$work/minimum/bin/python"
"$work/minimum/bin/python" -m pytest -q tests

uv venv --python 3.14 "$work/current"
uv pip install --python "$work/current/bin/python" --only-binary :all: -r pyproject.toml pytest
uv pip check --python "$work/current/bin/python"
"$work/current/bin/python" -m pytest -q tests
```

When changing a compiled dependency, also check mixed versions. For example, test the oldest supported Matplotlib and NiBabel with the newest supported NumPy. Verify the same wheel on the cluster with its normal package sources.

## Build and verify a wheel

With uv, Node.js 24, and npm installed, build the wheel from the checkout.

```sh
uv build --wheel --python 3.12
```

To verify a release from its source archive, build the archive and then build the wheel from it.

```sh
uv build --sdist --python 3.12
uv build dist/voxelqc-0.2.0.tar.gz --wheel --python 3.12 --out-dir dist
```

The wheel build installs the pinned JavaScript dependencies in a temporary directory and bundles them into the wheel under `dist/`. Node.js is needed only to build the package. Verify the wheel using a separate Python environment outside the checkout.

```sh
repo="$PWD"
work=$(mktemp -d)
cd "$work"
python3.12 -m venv .venv
.venv/bin/python -m pip install "$repo/dist/voxelqc-0.2.0-py3-none-any.whl"
.venv/bin/python -m pip check
.venv/bin/python -I "$repo/tests/check_installed_wheel.py"
```

The smoke test checks the installed CLI, viewer assets, Mosaic, 4D signal and timeline, flag evidence, and Group QC.

## Preview the website

Open `website/index.html` in a browser. The guide includes its images and practice downloads, so you can review it offline. Public study scans are linked separately.

Read the Docs copies this file to its HTML output using `.readthedocs.yaml`. Keep the website outside `docs/` so the wheel includes only the offline guides and their images.

## Renderer and viewer

The interactive viewer uses [NiiVue](https://github.com/niivue/niivue). `voxelqc/static/volume.js` handles image layers, crosshairs, and world coordinates. The npm manifest and lockfile pin the bundled dependency versions.

The Mosaic renderer in `voxelqc/mosaic.py` generates slice images from the workspace volumes and uses their voxel spacing.
