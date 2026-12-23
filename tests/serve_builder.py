"""Start the actual no-config CLI with a disposable BIDS dataset."""
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_workspace_builder import create_dataset, RAW, MASK, FIGURE
from voxelqc.__main__ import main

root = Path(sys.argv[1])
create_dataset(root / "dataset")
if len(sys.argv) > 2 and sys.argv[2] == "existing":
    config = root / "workspace.yaml"
    (root / "dataset" / "quality.csv").write_text("subject,session,score\n001,A,2\n001,B,5\n010,A,8\n")
    config.write_text(yaml.safe_dump({
        "dataset":{"root":"dataset"},
        "metadata":{"file":"quality.csv", "subject_column":"subject", "session_column":"session"},
        "tasks":{"Anatomy QC":{
            "images":{"raw":{"name":"Raw T1", "path":[RAW, "other/{subject}/{session}/scan.nii.gz"]},
                      "mask":{"name":"Brain mask", "path":MASK}},
            "figures":[{"name":"QC figure", "path":FIGURE}],
            "default_underlay":"raw", "default_overlays":["mask"],
            "default_display":"grid", "default_mode":"interactive",
            "ratings":{"quality":{"choices":["Good", "Poor"]}},
        }},
        "group_qc":{"Quality":{"case_task":"Anatomy QC"}},
    }, sort_keys=False))
    inputs = [str(config)]
else:
    inputs = ["--root", str(root / "dataset")]
sys.argv = ["voxelqc", *inputs, "--state", str(root / "state"), "--cache", str(root / "cache"), "--port", "0"]
main()
