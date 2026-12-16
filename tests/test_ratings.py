import csv
import io

import pytest

from voxelqc.ratings import parse_ratings, rating_export_columns, rating_export_values
from voxelqc.server import create_app
from review_client import put_current_review


@pytest.fixture
def rating_workspace(data, tmp_path):
    config = tmp_path / "ratings.yaml"
    config.write_text("""
tasks:
  Review:
    images:
      anatomy: {name: Anatomy, path: "{subject}/{session}/anat.nii.gz"}
    flag_reasons: [Head motion]
    ratings:
      motion:
        name: Head motion
        choices: [{score: 0, label: None}, {score: 5, label: Mild}, {score: 10, label: Severe}]
      confidence:
        choices: [10, 5]
      coverage:
        choices: [Complete, Partial]
""", encoding="utf-8")

    def open_workspace():
        return create_app(config, data, tmp_path / "state", tmp_path / "cache")

    return config, open_workspace


def test_manual_ratings_survive_status_changes_clear_and_reopen(rating_workspace):
    _, open_workspace = rating_workspace
    app = open_workspace()
    case, other = app.extensions["catalog"].tasks["Review"]["cases"][:2]
    url = "/api/review/" + case["id"]
    choices = {"motion": {"score": 0, "label": "None"}, "confidence": {"score": 10},
               "coverage": {"label": "Partial"}}
    with app.test_client() as client:
        manifest = client.get("/api/workspace").json
        criteria = manifest["tasks"][0]["options"]["ratings"]
        assert [criterion["id"] for criterion in criteria] == ["motion", "confidence", "coverage"]
        assert criteria[1]["choices"] == [{"score": 10}, {"score": 5}]
        assert client.put(url, json={"ratings": choices}).status_code == 409
        assert put_current_review(client, url, json={"ratings": choices}).json == {
            "status": "Unreviewed", "reason": "", "notes": "", "ratings": choices,
        }
        response = client.put(url, json={"status": "Flagged", "reason": "Head motion", "notes": "Check frame four"})
        assert response.json["ratings"] == choices
        assert put_current_review(client, url, json={"status": "Passed"}).json["notes"] == "Check frame four"
        assert client.put(url, json={"status": "Unreviewed"}).json["ratings"] == choices

    with open_workspace().test_client() as client:
        reviews = client.get("/api/workspace").json["reviews"]
        assert reviews[case["id"]]["ratings"] == choices
        assert reviews[case["id"]]["status"] == "Unreviewed"
        assert other["id"] not in reviews
        rows = list(csv.DictReader(io.StringIO(client.get("/api/export.csv").text)))
        first = next(row for row in rows if (row["subject"], row["session"], row["run"]) == tuple(case["key"]))
        assert {key: value for key, value in first.items() if key.startswith("rating.")} == {
            "rating.motion.score": "0", "rating.motion.label": "None", "rating.confidence.score": "10",
            "rating.coverage.label": "Partial",
        }
        cleared = put_current_review(client, url, json={"ratings": {"motion": None}}).json
        assert "motion" not in cleared["ratings"]
        assert cleared["ratings"]["coverage"] == {"label": "Partial"}
        assert cleared["notes"] == "Check frame four"


def test_manual_ratings_merge_disjoint_edits_and_reject_stale_overwrites(rating_workspace):
    _, open_workspace = rating_workspace
    app = open_workspace()
    case = app.extensions["catalog"].tasks["Review"]["cases"][0]["id"]
    url = "/api/review/" + case
    baseline = {"status": "Unreviewed", "reason": "", "notes": ""}
    with app.test_client() as client:
        score = {"ratings": {"confidence": {"score": 5}}, "expected": baseline}
        status = {"status": "Flagged", "reason": "Head motion", "expected": baseline}
        assert put_current_review(client, url, json=score).status_code == 200
        assert client.put(url, json=status).status_code == 200
        assert put_current_review(client, url, json=score).json["status"] == "Flagged"
        assert put_current_review(client, url, json={"ratings": {"coverage": {"label": "Partial"}}, "expected": baseline}).status_code == 200
        rejected = put_current_review(client, url, json={"ratings": {"confidence": {"score": 10}}, "expected": baseline})
        assert rejected.status_code == 409
        assert rejected.json["current"]["ratings"] == {"confidence": {"score": 5}, "coverage": {"label": "Partial"}}
        for invalid in ({"confidence": {"score": False}}, {"missing": {"label": "Other"}},
                        {"motion": {"score": 10}}, {"coverage": {"label": "Unknown"}}):
            assert put_current_review(client, url, json={"ratings": invalid}).status_code == 422
        assert client.get("/api/workspace").json["reviews"][case] == rejected.json["current"]


@pytest.mark.parametrize("choices", [[], [10, "Severe"], [False], [10, 10.0], [float("inf")],
                                      [{"score": 0, "label": "None"}, {"score": 1}]],
                         ids=["empty", "mixed", "bool", "duplicate", "infinite", "incomplete-pair"])
def test_ratings_require_a_homogeneous_choice_scale(choices):
    with pytest.raises(ValueError, match=r"ratings\.motion"):
        parse_ratings({"motion": {"choices": choices}}, "ratings")


def test_export_preserves_previously_saved_choices_after_scale_edit():
    options = {"ratings": parse_ratings({"motion": {"choices": ["None", "Severe"]}}, "ratings")}
    record = {"ratings": {"motion": {"score": 0, "label": "None"}}}
    columns = rating_export_columns([{ "options": options }], [record])
    assert columns == ["rating.motion.label", "rating.motion.score"]
    assert rating_export_values(record, columns) == ["None", 0]
    assert rating_export_values({}, columns) == ["", ""]
