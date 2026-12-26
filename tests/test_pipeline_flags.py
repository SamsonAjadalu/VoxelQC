import csv
import io
import json

import nibabel as nib
import numpy as np
import pytest

from voxelqc.pipeline_flags import read_flags
from voxelqc.server import create_app
from review_client import put_current_review


def test_flag_list_matches_case_ids_and_leaves_reviews_independent(tmp_path):
    config = tmp_path / "review.yaml"
    config.write_text("""
tasks:
  Review:
    images:
      scan: {name: Scan, path: "{subject}/{session}/{run}/scan.nii"}
    flag_list: alerts.tsv
  Other review:
    images:
      scan: {name: Scan, path: "{subject}/{session}/{run}/scan.nii"}
""", encoding="utf-8")
    keys = [("001", "one", "a"), ("001", "one", "b"), ("001", "two", "b"), ("002", "one", "a")]
    for key in keys:
        scan = tmp_path.joinpath(*key, "scan.nii")
        scan.parent.mkdir(parents=True)
        image = nib.Nifti1Image(np.ones((3, 3, 3), dtype=np.uint8), np.eye(4))
        image.header.set_xyzt_units("mm")
        nib.save(image, scan)
    alerts = tmp_path / "alerts.tsv"
    alerts.write_text("subject\tsession\trun\treason\tnote\n"
                      "001\t\t\tMotion\tCheck run\n"
                      "001\tone\tb\tCoverage\tConfirm at frame 10\n"
                      "002\t\tb\tRun mismatch\n", encoding="utf-8")

    def open_workspace():
        return create_app(config, tmp_path, tmp_path / "state", tmp_path / "cache").test_client()

    with open_workspace() as client:
        result = client.get("/api/workspace").json
        review, other = result["tasks"]
        cases = {tuple(case["key"]): case["id"] for case in review["cases"]}
        target = cases[("001", "one", "b")]
        assert set(result["pipeline_flags"]) == {cases[key] for key in keys[:3]}
        assert not any(case["id"] in result["pipeline_flags"] for case in other["cases"])
        assert result["pipeline_flags"][target] == [
            {"subject": "001", "reason": "Motion", "note": "Check run"},
            {"subject": "001", "session": "one", "run": "b", "reason": "Coverage", "note": "Confirm at frame 10"},
        ]
        assert result["reviews"] == {}
        assert put_current_review(client, "/api/review/" + target, json={"status": "Passed"}).status_code == 200
        rows = csv.DictReader(io.StringIO(client.get("/api/export.csv").text))
        row = next(row for row in rows if row["task"] == "Review"
                   and (row["subject"], row["session"], row["run"]) == ("001", "one", "b"))
        assert (row["status"], row["pipeline_flagged"]) == ("Passed", "true")
        assert json.loads(row["pipeline_flags"]) == result["pipeline_flags"][target]

    alerts.write_text("subject\tsession\trun\treason\tnote\n002\tone\ta\tMissing slices\t\n", encoding="utf-8")
    with open_workspace() as client:
        result = client.get("/api/workspace").json
        assert set(result["pipeline_flags"]) == {cases[("002", "one", "a")]}
        assert result["reviews"][target]["status"] == "Passed"


@pytest.mark.parametrize("contents, error", [
    ("participant,reason\n001,Motion\n", "needs a subject column"),
    ("subject,reason,reason\n001,Motion,Other\n", "unique column names"),
    ("subject,reason\n,Motion\n", "line 2 needs a subject"),
    ("subject,reason\n001,Motion,Other\n", "wrong number of fields"),
    ("subject,session,run,reason\n001,V1\n", "wrong number of fields"),
    ('subject,reason\n001,"Motion\n002,Coverage\n', "bad_flags.csv, line 2"),
])
def test_invalid_flags_report_a_helpful_error(tmp_path, contents, error):
    flags = tmp_path / "bad_flags.csv"
    flags.write_text(contents, encoding="utf-8")
    with pytest.raises(ValueError, match=error):
        read_flags(flags)
