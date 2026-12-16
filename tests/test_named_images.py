import pytest

from voxelqc.catalog import Catalog
from voxelqc.config import load_config


def workspace(root, source, files=(), extension="yaml"):
    config = root / f"workspace.{extension}"
    config.write_text(source)
    for filename in files:
        path = root / filename
        path.parent.mkdir(exist_ok=True, parents=True)
        path.touch()
    return config


def test_named_images_keep_order_and_cases_with_missing_layers(tmp_path):
    config = workspace(tmp_path, """
tasks:
  Registration:
    images:
      reference: {name: Reference, path: refs/template.nii.gz}
      output: {name: Registered scan, path: "{subject}/{session}/registered.nii.gz"}
      mask: {name: Brain mask, path: "{subject}/{session}/mask.nii.gz"}
    default_underlay: output
    default_overlays: [mask, reference]
""", ["refs/template.nii.gz", "001/visit-a/registered.nii.gz", "002/visit-b/mask.nii.gz"])
    catalog = Catalog(config)
    task = catalog.manifest()["tasks"][0]
    assert task["scope"] == "case"
    assert task["images"] == [
        {"id": "reference", "name": "Reference"},
        {"id": "output", "name": "Registered scan"},
        {"id": "mask", "name": "Brain mask"},
    ]
    assert task["options"] == {"default_underlay": "output", "default_overlays": ["mask", "reference"]}
    assert [(item["key"], set(item["assets"])) for item in task["cases"]] == [
        (("001", "visit-a", ""), {"reference", "output"}),
        (("002", "visit-b", ""), {"reference", "mask"}),
    ]
    assert len({item["assets"]["reference"] for item in task["cases"]}) == 1


def test_fixed_paths_open_directly_and_keep_image_timelines(tmp_path):
    config = workspace(tmp_path, """
tasks:
  Contrast:
    images:
      template: {name: Standard template, path: refs/template.nii.gz}
      stats_timeline: {name: Statistics, path: stats.nii.gz}
      omitted: {name: Unavailable layer, path: absent.nii.gz}
    timeline:
      stats_timeline:
        file: trace.tsv
        traces: [{column: intensity}]
  Missing files:
    images:
      absent: {name: Missing, path: absent.nii.gz}
""", ["refs/template.nii.gz", "stats.nii.gz", "trace.tsv", "nested/absent.nii.gz"])
    catalog = Catalog(config)
    contrast, missing = catalog.manifest()["tasks"]
    assert contrast["scope"] == missing["scope"] == "direct"
    assert contrast["options"] == {"default_underlay": "template", "default_overlays": []}
    case, = contrast["cases"]
    assert case["key"] == ("", "", "")
    assert set(case["assets"]) == {"template", "stats_timeline"}
    assert catalog.assets[case["timelines"]["stats_timeline"]] == tmp_path / "trace.tsv"
    assert not missing["cases"]
    assert "timeline_paths" not in contrast


def test_group_qc_cannot_link_direct_tasks(tmp_path):
    config = workspace(tmp_path, """
tasks:
  Contrast:
    images:
      atlas: {name: Atlas, path: atlas.nii.gz}
group_qc:
  QC:
    case_task: Contrast
""")
    with pytest.raises(ValueError, match="must name a case task"):
        load_config(config)


def test_named_images_can_start_without_an_underlay(tmp_path):
    config = workspace(tmp_path, """
tasks:
  Overlay only:
    images:
      first: {name: First map, path: first.nii.gz}
      second: {name: Second map, path: second.nii.gz}
    default_underlay: null
    default_overlays: [second, first]
  Empty:
    images:
      first: {name: First map, path: first.nii.gz}
    default_underlay: null
""", ["first.nii.gz", "second.nii.gz"])
    overlay, empty = Catalog(config).manifest()["tasks"]
    assert overlay["options"] == {"default_underlay": None, "default_overlays": ["second", "first"]}
    assert empty["options"] == {"default_underlay": None, "default_overlays": []}


@pytest.mark.parametrize("definition, error", [
    ("images: {}", "requires at least one image"),
    ('images: {"invalid slot": {name: Scan, path: scan.nii}}', "image IDs"),
    ("images: {scan: {path: scan.nii}}", r"scan\.name"),
    ("images: {scan: {name: Scan, path: ../scan.nii}}", "dataset-relative"),
    ("images: {scan: {name: Scan, path: scan.png}}", "invalid file type"),
    ("images: {scan: {name: Scan, reference: ../unknown}}", "unknown built-in reference"),
    ("images: {scan: {name: Scan, reference: mni152-2009c-asym-2mm, path: scan.nii}}", "choose either path or reference"),
    ("images: {scan: {name: Scan, path: scan.nii}}\n    underlay: old.nii", "define MRI inputs under images"),
    ("images: {scan: {name: Scan, path: scan.nii}}\n    default_underlay: absent", "default_underlay"),
    ("images: {scan: {name: Scan, path: scan.nii}}\n    default_underlay: [scan]", "default_underlay"),
    ("underlay: scan.nii\n    default_underlay: null", "define MRI inputs under images"),
    ("images: {scan: {name: Scan, path: scan.nii}}\n    default_overlays: [scan]", "default_overlays"),
    ("images: {scan: {name: Scan, path: scan.nii}}\n    default_overlays: [missing]", "default_overlays"),
    ("images: {scan: {name: Scan, path: scan.nii}, atlas: {name: Atlas, path: atlas.nii}}\n    default_overlays: [atlas, atlas]", "default_overlays"),
    ('images: {scan: {name: Scan, path: "{subject}/scan.nii"}}\n    flag_list: ../flags.csv', "dataset-relative"),
    ('images: {scan: {name: Scan, path: "{subject}/scan.nii"}}\n    flag_list: flags.png', "CSV or TSV"),
    ("images: {scan: {name: Scan, path: scan.nii}}\n    flag_list: flags.csv", "requires case scope"),
])
def test_named_image_validation(tmp_path, definition, error):
    config = workspace(tmp_path, "tasks:\n  Review:\n    " + definition)
    with pytest.raises(ValueError, match=error):
        load_config(config)


def test_built_in_reference_resolves_with_a_dataset_inventory(tmp_path):
    config = workspace(tmp_path, """
dataset: {inventory: assets.txt}
tasks:
  Registration:
    images:
      template: {name: MNI152, reference: mni152-2009c-asym-2mm}
      scan: {name: Scan, path: "{subject}/scan.nii.gz"}
    default_underlay: template
    default_overlays: [scan]
""", ["subjects/assets-unused.txt", "001/scan.nii.gz", "002/scan.nii.gz"])
    (tmp_path / "assets.txt").write_text("001/scan.nii.gz\n002/scan.nii.gz\n")
    catalog = Catalog(config)
    task = catalog.manifest()["tasks"][0]
    assert task["scope"] == "case"
    assert [row["key"] for row in task["cases"]] == [("001", "", ""), ("002", "", "")]
    references = {catalog.assets[row["assets"]["template"]] for row in task["cases"]}
    reference, = references
    assert reference.is_file() and not reference.is_relative_to(tmp_path)
    assert reference.name == "tpl-MNI152NLin2009cAsym_res-02_T1w.nii.gz"
