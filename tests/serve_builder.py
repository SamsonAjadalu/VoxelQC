"""Start the actual no-config CLI with a disposable BIDS dataset."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_workspace_builder import create_dataset
from voxelqc.__main__ import main

root = Path(sys.argv[1])
create_dataset(root / "dataset")
sys.argv = ["voxelqc", "--root", str(root / "dataset"), "--state", str(root / "state"),
            "--cache", str(root / "cache"), "--port", "0"]
main()
