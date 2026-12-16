#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
uv venv --allow-existing --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements-voxelqc.lock
npm ci
npm run build
