from importlib.resources import files
from pathlib import Path

import pytest

from voxelqc.catalog import Catalog
from voxelqc.config import load_config, read_workspace

FIXTURES = Path(__file__).parent / "fixtures"


def test_yaml_and_sectioned_workspaces(data):
    legacy = Catalog(FIXTURES / "workspace.ini", data)
    workspace = Catalog(FIXTURES / "workspace.yaml", data)
    assert workspace.assets == legacy.assets
    assert workspace.namespace == legacy.namespace
    for name, task in workspace.tasks.items():
        original = legacy.tasks[name]
        assert [(case["key"], case["meta"]) for case in task["cases"]] == [
            (case["key"], case["meta"]) for case in original["cases"]
        ]
        if task["kind"] == "mri":
            assert task["images"] and not original.get("images")
        else:
            assert task == original


def test_verified_inventory_matches_discovery_without_probing_assets(data, tmp_path, monkeypatch):
    config = FIXTURES / "workspace.yaml"
    live = Catalog(config, data)
    listing = data / "inventory.txt"
    paths = [p.relative_to(data).as_posix() for p in data.rglob("*") if p.is_file()]
    listing.write_text("\n".join(reversed(paths)) + "\n" + paths[0] + "\n")
    indexed_config = tmp_path / "indexed.yaml"
    indexed_config.write_text("dataset: {inventory: inventory.txt}\n" + config.read_text())
    def unexpected_probe(path):
        pytest.fail(f"Inventory entry was probed at startup: {path}")
    monkeypatch.setattr(Path, "is_file", unexpected_probe)
    indexed = Catalog(indexed_config, data)
    assert indexed.manifest() == live.manifest()
    assert indexed.assets == live.assets
    listing.write_text("../outside.png\n")
    with pytest.raises(ValueError, match="dataset-relative"):
        Catalog(indexed_config, data)


def test_sample_root_resolution(tmp_path, monkeypatch):
    project = tmp_path / "project"
    subject = project / "scans" / "001"
    subject.mkdir(parents=True)
    (subject / "anat.nii.gz").touch()
    sample = files("voxelqc").joinpath("examples", "workspace.yaml")
    config = project / "workspace.YML"
    config.write_bytes(sample.read_bytes())
    assert read_workspace(config)[0] == "./scans"
    assert read_workspace(FIXTURES / "workspace.ini")[0] is None

    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.chdir(other)
    catalog = Catalog(config)
    assert catalog.root == subject.parent
    assert [case["key"] for case in catalog.tasks["Anatomy"]["cases"]] == [("001", "", "")]
    assert Catalog(config, Path(".")).root == other
    config.write_text('tasks: {Anatomy: {images: {t1: {name: T1, path: "{subject}/anat.nii.gz"}}}}')
    assert Catalog(config).root == project


def test_yaml_punctuation_in_native_lists(tmp_path):
    config = tmp_path / "workspace.yaml"
    config.write_text("""
metadata:
  file: table.csv
  subject_column: id
  columns: ["signal, mean"]
tasks:
  Review:
    images:
      scan: {name: Scan, path: "{subject}/a|b.nii"}
    flag_reasons: ["Motion, severe", Other]
    axial_mm: [-1.5, 0, 3]
""")
    subject = tmp_path / "001"
    subject.mkdir()
    (subject / "a|b.nii").touch()
    (tmp_path / "table.csv").write_text('id,"signal, mean"\n001,2\n')
    catalog = Catalog(config)
    review = catalog.tasks["Review"]
    assert review["cases"][0]["meta"] == {"signal, mean": "2"}
    assert review["options"]["flag_reasons"] == ["Motion, severe", "Other"]
    assert review["settings"]["axial_mm"] == [-1.5, 0, 3]


@pytest.mark.parametrize("body, error", [
    ("tasks: [", "expected"),
    ("tasks: []", "tasks must be a mapping"),
    ("unknown: 1", "unexpected keys"),
    ("dataset: {rot: .}\ntasks: {}", "unexpected keys"),
    ("dataset: {root: false}\ntasks: {}", "dataset.root"),
    ("tasks:\n  A: {}\n  A: {}", "duplicate key"),
    ("tasks: {metadata: {}}", "Reserved task name"),
    ("tasks: {A: {underlay: [23]}}", "define MRI inputs under images"),
    ("tasks: {A: {overlay: old.nii}}", "define MRI inputs under images"),
    ("tasks: {A: {mask: old.nii}}", "define MRI inputs under images"),
    ("tasks: {A: {images: {scan: {name: Scan, path: ../a.nii}}}}", "dataset-relative path"),
    ("tasks: {A: {images: {scan: {name: Scan, path: a.nii}}, output: mosaic.png}}", r"tasks\.A\.output: use a task with figures"),
    ("tasks: {A: {images: {scan: {name: Scan, path: a.nii}}, flag_reasons: Other}}", "flag_reasons"),
    ("tasks: {A: {images: {scan: {name: Scan, path: a.nii}}, axial_mm: [1, north]}}", "axial_mm"),
    ("tasks: {A: {figures: [{name: Missing}]}}", r"figures\[0\]\.path"),
    ("tasks: {A: {plots: [{column: a, typo: 1}]}}", "unexpected keys"),
    ("tasks: {A: {images: {scan: {name: Scan, path: a.nii}}}}\ngroup_qc: []", "group_qc must be a mapping"),
    ("tasks: {A: {images: {scan: {name: Scan, path: a.nii}}}}\ngroup_qc: {A: {case_task: A}}", "distinct name"),
    ("tasks: {A: {images: {scan: {name: Scan, path: a.nii}}}}\ngroup_qc: {QC: {}}", "case_task requires"),
    ("tasks: {A: {images: {scan: {name: Scan, path: a.nii}}}}\ngroup_qc: {QC: {case_task: Missing}}", "must name a case task"),
    ('tasks: {A: {images: {scan: {name: Scan, path: "{subject}/a.nii"}}}}\ngroup_qc: {QC: {case_task: A}}', "needs metadata"),
    ("tasks: !!python/object:builtins.dict {}", "constructor"),
])
def test_invalid_yaml(tmp_path, body, error):
    config = tmp_path / "workspace.yaml"
    config.write_text(body)
    with pytest.raises(ValueError, match=error):
        load_config(config)


@pytest.mark.parametrize("scalar", [
    "!!bool maybe", '!!int ""', '!!float ""', "!!timestamp not-a-date", "!!timestamp {=: now}",
])
def test_invalid_yaml_tag_reports_workspace_location(tmp_path, scalar):
    config = tmp_path / "workspace.yaml"
    config.write_text(f"tasks:\n  A: {scalar}\n")
    with pytest.raises(ValueError, match=r"(?s)workspace\.yaml.*line 2"):
        load_config(config)


def test_explicit_yaml_types_still_configure_rendering(tmp_path):
    config = tmp_path / "workspace.yaml"
    config.write_text("""tasks:
  A:
    images: {scan: {name: Scan, path: a.nii}}
    n_slices: !!int "20"
    min_active_percent: !!float "2.3"
    signed_overlay: !!bool "false"
""")
    tasks, _ = load_config(config)
    assert tasks["A"]["settings"] == {"n_slices": 20, "min_active_percent": 2.3, "signed_overlay": False}


def test_excessive_yaml_nesting_is_a_workspace_error(tmp_path):
    config = tmp_path / "workspace.yaml"
    config.write_text("tasks: " + "[" * 1200 + "]" * 1200)
    with pytest.raises(ValueError, match="workspace.yaml"):
        load_config(config)


@pytest.mark.parametrize("key", ["n_slices", "dpi", "min_active_voxels"])
def test_oversized_render_integer_is_a_workspace_error(tmp_path, key):
    config = tmp_path / "workspace.yaml"
    config.write_text("tasks:\n  A:\n    images: {scan: {name: Scan, path: a.nii}}\n"
                      f"    {key}: {'9' * 333}\n")
    with pytest.raises(ValueError, match=key):
        load_config(config)


def test_missing_root_reports_resolved_path(tmp_path):
    config = tmp_path / "workspace.yaml"
    config.write_text("dataset: {root: missing}\ntasks: {Anatomy: {images: {scan: {name: Scan, path: scan.nii}}}}")
    with pytest.raises(ValueError, match=str(tmp_path / "missing")):
        Catalog(config)
