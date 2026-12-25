"""Run a disposable named-table workspace through the public CLI for browser tests."""
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_metric_jobs import save
from voxelqc.__main__ import main


def create_workspace(root):
    config = root / "workspace.yaml"
    config.write_text('''tasks:
  Anatomy:
    images:
      t1: {name: Anatomical T1, path: "{subject}/{session}/anat/{run}/t1.nii.gz"}
      mask: {name: Brain mask, path: "{subject}/{session}/anat/{run}/mask.nii.gz"}
    default_underlay: t1
    metrics:
      Brain mask: {type: mask, image: mask}
  Functional:
    images:
      bold: {name: BOLD, path: "{subject}/{session}/func/{run}/bold.nii.gz"}
    metrics:
      Temporal: {type: temporal, image: bold}
metadata:
  Participants:
    file: participants.csv
    subject_column: participant_id
  Anatomical QC:
    file: anatomical.csv
    subject_column: participant_id
    session_column: visit
    tasks: [Anatomy]
    metric_details:
      expert_rating: {name: Expert rating, description: Assessment of the T1 scan}
  Functional QC:
    file: functional.tsv
    subject_column: participant_id
    session_column: visit
    run_column: run
    tasks: [Functional]
    metric_details:
      mean_fd: {name: Mean motion, unit: mm, description: Mean framewise displacement}
''')
    (root / "participants.csv").write_text(
        "participant_id,site,age\n001,North,31\n010,South,42\n020,South,51\n020,North,52\n1,North,45\n")
    (root / "anatomical.csv").write_text(
        "participant_id,visit,expert_rating\n001,01,2\n001,02,3\n010,01,4\n")
    (root / "functional.tsv").write_text(
        "participant_id\tvisit\trun\tmean_fd\n001\t01\t01\t0.1\n001\t01\t02\t0.7\n"
        "001\t02\t01\t0.2\n001\t02\t02\t0.8\n010\t01\t02\t0.3\n"
        "020\t01\t01\t1.1\n020\t01\t01\t1.2\n")
    volume = np.arange(64).reshape((4, 4, 4))
    for index, case in enumerate(("001/01/anat/01", "001/02/anat/01", "010/01/anat/01", "010/01/anat/02")):
        save(root / case / "t1.nii.gz", volume)
        save(root / case / "mask.nii.gz", volume > 5 * (index + 1))
    for index, case in enumerate(("001/01/func/01", "001/01/func/02", "001/02/func/01", "001/02/func/02",
                                 "010/01/func/01", "020/01/func/01")):
        save(root / case / "bold.nii.gz", volume[..., None] + np.arange(4) * (index + 1))
    return config


if __name__ == "__main__":
    folder = Path(sys.argv[1])
    workspace = create_workspace(folder)
    sys.argv = ["voxelqc", str(workspace), "--state", str(folder / "state"), "--cache", str(folder / "cache"),
                "--port", "0"]
    main()
