import pytest

from review_client import put_current_review
from voxelqc.catalog import Catalog
from voxelqc.server import create_app


def test_conflicting_supporting_figure_ids_do_not_attach_to_cases(tmp_path):
    for subject in ("001", "sub-001"):
        directory = tmp_path / subject
        directory.mkdir()
        (directory / "raw.nii").touch()
        (directory / "unique.png").touch()
    (tmp_path / "sub-001/report.png").touch()
    config = tmp_path / "workspace.yaml"
    config.write_text('''tasks:
  Review:
    images: {raw: {name: Raw, path: "{subject}/raw.nii"}}
    figures:
      - {name: First, path: "{subject}/report.png"}
      - {name: Second, path: "sub-{subject}/report.png"}
      - {name: Unique, path: "{subject}/unique.png"}
''')
    catalog = Catalog(config)
    assert any("different case identifiers" in warning for warning in catalog.warnings)
    for case in catalog.tasks["Review"]["cases"]:
        assert set(case["figures"]) == {"figure_3"}
        assert catalog.assets[case["figures"]["figure_3"]].parent.name == case["key"][0]


def test_mri_supporting_figures_follow_existing_cases_and_keep_review_sources(data, tmp_path):
    config = tmp_path / "workspace.yaml"
    config.write_text('''tasks:
  Functional review:
    images:
      figure_1: {name: Anatomy, path: "{subject}/{session}/anat.nii.gz"}
      mask: {name: Mask, path: "{subject}/{session}/mask.nii.gz"}
    figures:
      - {name: Motion, path: "{subject}/{session}/func/01/carpet.png"}
      - {name: Shared, path: "{subject}/shared.png"}
  Direct:
    images:
      scan: {name: Anatomy, path: "001/visit-A/anat.nii.gz"}
    figures:
      - {name: Report, path: qc/cohort.svg}
''')
    shared = data / "001/shared.png"
    shared.write_bytes((data / "001/visit-A/func/01/carpet.png").read_bytes())
    orphan = data / "999/visit-A/func/01"
    orphan.mkdir(parents=True)
    (orphan / "carpet.png").write_bytes(shared.read_bytes())
    app = create_app(config, data, tmp_path / "state", tmp_path / "cache")
    catalog = app.extensions["catalog"]
    with app.test_client() as client:
        task, direct = client.get("/api/workspace").json["tasks"]
        assert task["supporting_figures"] == [{"id":"figure_1", "name":"Motion"}, {"id":"figure_2", "name":"Shared"}]
        assert "figure_paths" not in task
        cases = {tuple(row["key"]): row for row in task["cases"]}
        assert set(cases) == {("001", "visit-A", ""), ("001", "visit-B", ""), ("010", "visit-A", "")}
        first, second, missing = (cases[key] for key in (("001", "visit-A", ""), ("001", "visit-B", ""), ("010", "visit-A", "")))
        assert set(first["assets"]) == {"figure_1", "mask"}
        assert first["figures"]["figure_1"] != second["figures"]["figure_1"]
        assert first["figures"]["figure_2"] == second["figures"]["figure_2"]
        assert "figure_2" not in missing["figures"]
        figure_headers = {"X-VoxelQC-Case":first["id"], "X-VoxelQC-Supporting-Figure":"figure_1"}
        wrong = second["figures"]["figure_1"]
        assert client.get(f"/api/assets/{wrong}/carpet.png", headers=figure_headers).status_code == 409
        correct = first["figures"]["figure_1"]
        assert client.get(f"/api/assets/{correct}/carpet.png", headers=figure_headers).status_code == 200
        direct_case, = direct["cases"]
        assert direct["scope"] == "direct" and direct_case["figures"]
        geometry = client.get(f"/api/geometry/{first['id']}").json
        assert set(geometry["headers"]) == {"figure_1", "mask"} and not geometry["errors"]
        review = f"/api/review/{missing['id']}"
        assert put_current_review(client, review, json={"status":"Passed"}).status_code == 200

        asset = first["figures"]["figure_2"]
        response = client.get(f"/api/assets/{asset}/{shared.name}")
        assert response.status_code == 200
        stamp = response.get_etag()[0]
        url = f"/api/review/{first['id']}"
        revision = client.get(url + "/context").json["revision"]
        evidence = dict(mode="mosaic", display="underlay", columns=0, zoom=1, frames={}, mask=False, settings={},
                        layers=dict(underlay="figure_1", overlays=[], comparison=None, selected="figure_1", settings={}),
                        offsets={"underlay":{"x":0,"y":0}}, prepared=[],
                        sources={"figure_1":geometry["headers"]["figure_1"]["source_revision"]},
                        supporting_figure={"id":"figure_2", "revision":stamp})
        assert client.put(url, json={"status":"Flagged", "evidence":evidence}).json["evidence"] == evidence
        shared.unlink()
        assert client.get(url + "/context").json["revision"] == revision
        assert client.put(url, json={"status":"Flagged", "evidence":{**evidence, "supporting_figure":{"id":"figure_2", "revision":"x"}}}).status_code == 422
        assert catalog.assets[asset] == shared


@pytest.mark.parametrize("image, figure, message", [
    ('"{subject}/a.nii"', 'a.nii', "invalid file type"),
    ('a.nii', '"{subject}/a.png"', "direct task supporting figures require fixed paths"),
])
def test_invalid_supporting_figure_paths(tmp_path, image, figure, message):
    config = tmp_path / "workspace.yaml"
    config.write_text(f"tasks:\n  Review:\n    images:\n      scan: {{name: Scan, path: {image}}}\n    figures:\n      - {{path: {figure}}}\n")
    with pytest.raises(ValueError, match=message):
        Catalog(config)
