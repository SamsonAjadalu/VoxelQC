import os
from pathlib import Path
import pytest
from voxelqc.catalog import Catalog, Table, discover
from voxelqc.config import load_config, render_settings

CONFIG = Path(__file__).resolve().parents[1] / "tests/fixtures/workspace.ini"


def test_real_discovery_joins_and_scope(data):
    c = Catalog(CONFIG,data)
    assert {r["key"] for r in c.tasks["Motion QC"]["cases"]} == {
        ("001","visit-A","01"),("001","visit-A","02"),("001","visit-B","01"),("010","visit-A","01"),("020","","01")}
    assert ("002","","") in {r["key"] for r in c.tasks["Anatomy"]["cases"]}
    for row in c.tasks["Group QC"]["points"]:
        _,case = c.cases[row["id"]]
        assert row["key"] == case["key"]
        assert row["meta"]["displacement"] == case["meta"]["displacement"]
    assert len(c.tasks["Group QC"]["points"]) == 4
    assert not c.tasks["Unavailable task"]["cases"]
    assert all(p.is_file() for p in c.assets.values())
    assert c.tasks["Anatomy"]["cases"][0]["meta"] == {"site":"East","expert_rating":"Pass"}
    assert len(c.tasks["Group figure"]["cases"]) == 1


@pytest.mark.parametrize("body",[
    "x=y", "[a]\nfoo=bar", "[a]\nunderlay=", "[a]\nunderlay=a.nii\nunderlay=b.nii", "[a]\n[a]",
    "[a]\nunderlay=../outside.nii", "[a]\nunderlay={oops}.nii", "[a]\nunderlay=a.zip",
    "[a]\nunderlay={subject}.nii\ndpi=banana", "[a]\nunderlay=x.nii\nfigure_1=x.png",
    "[a]\nfigure_1={subject}.png\nscope=cohort", "[g]\nscope=cohort\nplot_1=x\ncase_task=unknown",
    "[metadata]\nfile=x.tsv", "[a]\nunderlay={subject}.nii\ndefault_mode=wow",
    "[a]\nunderlay={subject}.nii\ndefault_display=wow", "[metadata]\nsubject_column=id\nunknown_key=m.tsv\nfile=x.tsv",
    "[a]\nfigure_1={subject}.png\n[a.metadata]\nsubject_column=sub\nfile=../x",
    "[a]\nunderlay={subject}.nii\n[bad.metadata]\nfile=x.tsv\nsubject_column=id",
])
def test_invalid_config(tmp_path,body):
    p=tmp_path/"bad.ini";p.write_text(body)
    with pytest.raises(ValueError):
        load_config(p)


@pytest.mark.parametrize("settings", [
    {"signed_overlay":"maybe"},{"signed_threshold":1},{"signed_overlay":"true","vmax":2},
    {"underlay_cmap":"nonexistent"},{"vmin":2,"vmax":1},{"overlay_alpha":1.1},
    {"n_slices":0},{"min_active_percent":-1},{"min_active_voxels":-1},
    {"dpi":9999},{"axial_mm":"NaN"},{"signed_overlay":"true","signed_max":-1},
])
def test_invalid_render_settings(settings):
    with pytest.raises(ValueError):
        render_settings(settings,"Bad")


def test_figure_alternatives_keep_only_actually_independent_cases(tmp_path):
    folder = tmp_path / "001" / "A"
    folder.mkdir(parents=True)
    (folder / "qc.png").touch()
    (folder.parent / "reference.png").touch()
    config = tmp_path / "workspace.yaml"
    config.write_text("""tasks:
  Reports:
    figures:
      - path: ["{subject}/qc.png", "{subject}/{session}/qc.png"]
      - path: ["{subject}/reference.png", "{subject}/other.png"]
""")
    assert [c["key"] for c in Catalog(config).tasks["Reports"]["cases"]] == [("001", "A", "")]
    (folder.parent / "qc.png").touch()
    assert [c["key"] for c in Catalog(config).tasks["Reports"]["cases"]] == [("001", "", ""), ("001", "A", "")]


def test_alternate_collision_and_missing_optional(data,tmp_path):
    p=tmp_path/"layout.ini"
    p.write_text("[MRI]\nunderlay={subject}/anat.nii.gz | {subject}/other.nii.gz\noverlay={subject}/missing.nii\n[MRI.metadata]\nfile=absent.tsv\nsubject_column=id")
    cat=Catalog(p,data)
    assert len(cat.tasks["MRI"]["cases"])==1 and cat.warnings
    (data/"002/other.nii.gz").symlink_to(data/"002/anat.nii.gz")
    with pytest.raises(ValueError,match="collision"):
        Catalog(p,data)


def test_repeated_placeholder_and_missing_files(data):
    root=data/"001"
    (root/"001.nii").touch();(root/"010.nii").touch()
    (data/"002/002.nii").symlink_to(data/"not-present")
    assert set(discover(data,"{subject}/{subject}.nii"))=={("001","","")}


@pytest.mark.parametrize("inventory", [False, True])
def test_fixed_reference_alias_never_becomes_a_case(tmp_path, inventory, monkeypatch):
    # On a case-sensitive volume the two spellings can be distinct scans.
    template = tmp_path / "Template.nii"
    template.touch()
    fixed = tmp_path / "template.nii"
    fixed.touch(exist_ok=True)
    (tmp_path / "001.nii").touch()
    distinct = not template.samefile(fixed)
    config = tmp_path / "workspace.yaml"
    config.write_text(("dataset: {inventory: paths.txt}\n" if inventory else "") + """tasks:
  Anatomy:
    images:
      scan: {name: Scan, path: "{subject}.nii"}
      ref: {name: Reference, path: template.nii}
""")
    if inventory:
        # An explicit inventory is authoritative and must not probe either file.
        (tmp_path / "paths.txt").write_text("001.nii\nTemplate.nii\ntemplate.nii\n")
        monkeypatch.setattr(Path, "samefile", lambda *_: pytest.fail("Probed inventoried file"))
    catalog = Catalog(config)
    cases = catalog.tasks["Anatomy"]["cases"]
    assert [case["key"][0] for case in cases] == (["001", "Template"] if distinct or inventory else ["001"])
    assert any("fixed reference" in warning for warning in catalog.warnings)


@pytest.mark.parametrize("inventory", [False, True])
@pytest.mark.parametrize("same_slot", [False, True])
def test_one_file_cannot_represent_two_incompatible_case_ids(tmp_path, inventory, same_slot):
    path = tmp_path / "sub-001" / "scan.png"
    path.parent.mkdir()
    path.touch()
    config = tmp_path / "workspace.yaml"
    if same_slot:
        figures = '      - {name: Scan, path: ["{subject}/scan.png", "sub-{subject}/scan.png"]}\n'
    else:
        figures = ('      - {name: First, path: "{subject}/scan.png"}\n'
                   '      - {name: Second, path: "sub-{subject}/scan.png"}\n')
    config.write_text(("dataset: {inventory: files.txt}\n" if inventory else "") +
                      "tasks:\n  Review:\n    figures:\n" + figures)
    if inventory:
        (tmp_path / "files.txt").write_text("sub-001/scan.png\n")
    with pytest.raises(ValueError, match="different case identifiers"):
        Catalog(config)


@pytest.mark.parametrize("use_inventory", [False, True])
@pytest.mark.parametrize("anchored", [False, True])
def test_adjacent_placeholders_use_same_capture_rules_as_inventory(tmp_path, use_inventory, anchored):
    from voxelqc.catalog import FileInventory
    path = tmp_path / "001/00102.nii.gz"
    path.parent.mkdir()
    path.touch()
    inventory = None
    if use_inventory:
        listing = tmp_path / "inventory.txt"
        listing.write_text("001/00102.nii.gz\n")
        inventory = FileInventory(listing)
    if anchored:
        assert discover(tmp_path, "{subject}/{subject}{run}.nii.gz", inventory=inventory) == {
            ("001", "", "02"): path}
    else:
        with pytest.raises(ValueError, match="ambiguous case identifiers"):
            discover(tmp_path, "001/{subject}{run}.nii.gz", inventory=inventory)


@pytest.mark.parametrize("use_inventory", [False, True])
def test_path_capture_rejects_multiple_assignments_to_same_file(tmp_path, use_inventory):
    from voxelqc.catalog import FileInventory
    path = tmp_path / "A_B_C" / "scan.png"
    path.parent.mkdir()
    path.touch()
    if use_inventory:
        (tmp_path / "files.txt").write_text("A_B_C/scan.png\n")
        inventory = FileInventory(tmp_path / "files.txt")
    else:
        inventory = None
    with pytest.raises(ValueError, match="ambiguous case identifiers"):
        discover(tmp_path, "{subject}_{session}/scan.png", inventory=inventory)

    identified = tmp_path / "A_B_C" / "A_B.png"
    identified.touch()
    if use_inventory:
        (tmp_path / "files.txt").write_text("A_B_C/A_B.png\n")
        inventory = FileInventory(tmp_path / "files.txt")
    assert discover(tmp_path, "{subject}_{session}/{subject}.png", inventory=inventory) == {
        ("A_B", "C", ""): identified}


@pytest.mark.parametrize("use_inventory", [False, True])
@pytest.mark.parametrize("archive_copies", [1, 2])
def test_literal_brackets_and_exact_reference_paths(tmp_path, monkeypatch, use_inventory, archive_copies):
    scan = "subjects [review]/alpha/anat [post].nii"
    archives = ["archive", "old"][:archive_copies]
    archived_masks = [f"{archive}/refs/group [mask].nii" for archive in archives]
    for filename in [scan, *archived_masks]:
        path = tmp_path / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    config = tmp_path / "workspace.yaml"
    config.write_text(
        ("dataset: {inventory: assets.txt}\n" if use_inventory else "") +
        'tasks:\n  Review:\n    images:\n'
        '      anatomy: {name: Anatomy, path: "subjects [review]/{subject}/anat [post].nii"}\n'
        '      mask: {name: Mask, path: "refs/group [mask].nii"}\n'
    )
    if use_inventory:
        (tmp_path / "assets.txt").write_text("\n".join([scan, *archived_masks]))
    monkeypatch.setattr(Path, "rglob", lambda *_: pytest.fail("Explicit references must not be searched for recursively"))

    progress = []
    catalog = Catalog(config, progress=progress.append)
    assert progress == ["Finding files for Review (1/1)…"]
    case, = catalog.tasks["Review"]["cases"]
    assert case["key"] == ("alpha", "", "")
    assert set(case["assets"]) == {"anatomy"}
    assert catalog.assets[case["assets"]["anatomy"]] == tmp_path / scan
    assert any("[Review] mask" in warning and "refs/group [mask].nii" in warning for warning in catalog.warnings)


def test_legacy_bare_reference_supports_literal_brackets(tmp_path):
    reference = tmp_path / "reference"
    reference.mkdir()
    path = reference / "group [mask].nii"
    path.touch()
    (reference / "group m.nii").touch()
    assert discover(tmp_path, "group [mask].nii", legacy_reference=True) == {("", "", ""): path}
    assert not discover(tmp_path, "./group [mask].nii", legacy_reference=True)


def test_optional_table_duplicates_ambiguity_and_padding(data,tmp_path):
    (data/"qc/sessions.tsv").write_text("p\ts\tscore\n001\tvisit-A\t0\n001\tvisit-A\t1\n001\tvisit-B\t9\n\tvisit-C\t1")
    warnings=[]
    t=Table(data,dict(file="qc/sessions.tsv",subject_column="p",session_column="s"),warnings,"ratings")
    assert t.values(("001","visit-A","01"))=={} and warnings
    assert t.values(("001","visit-B","02"))=={"score":"9"}
    assert t.values(("1","visit-B","02"))=={}
    p=tmp_path/"group.ini"
    p.write_text("[Motion]\nfigure_1={subject}/{session}/func/{run}/carpet.png\n[G]\nscope=cohort\ncase_task=Motion\nplot_1=score\n[G.metadata]\nfile=qc/sessions.tsv\nsubject_column=p\nsession_column=s")
    (data/"qc/sessions.tsv").write_text("p\ts\tscore\n001\tvisit-A\t1\n001\tvisit-B\t2\n999\tvisit-A\t3")
    cat=Catalog(p,data)
    assert [v["key"] for v in cat.tasks["G"]["points"]]==[("001","visit-B","01")]
    assert any("2 rows" in s for s in cat.warnings)


def test_legacy_unambiguous_template_and_subject_relative_output(data,tmp_path):
    (data/"references").mkdir()
    (data/"references/ref.nii").symlink_to(data/"001/visit-A/signed.nii")
    (data/"002/prepared.png").touch()
    config=tmp_path/"legacy.ini"
    config.write_text("[MRI]\nunderlay={subject}/anat.nii.gz\noverlay=ref.nii\noutput=prepared.png")
    cat=Catalog(config,data)
    case=cat.tasks["MRI"]["cases"][0]
    assert case["key"]==("002","","") and set(case["assets"])=={"underlay","overlay","output"}
    (data/"010/ref.nii").symlink_to(data/"001/visit-A/signed.nii")
    with pytest.raises(ValueError,match="Ambiguous legacy reference"):
        Catalog(config,data)


def test_configured_visible_columns_and_source_collisions(data,tmp_path):
    config=tmp_path/"ratings.ini"
    config.write_text("[metadata]\nfile=qc/participants.csv\nsubject_column=id\ncolumns=site\n[A]\nunderlay={subject}/{session}/anat.nii.gz\n[A.metadata]\nfile=qc/participants.csv\nsubject_column=id\ncolumns=expert_rating")
    t=Catalog(config,data).tasks["A"]
    assert t["display_columns"]==["site","A / expert_rating"]
    assert set(t["cases"][0]["meta"])=={"site","expert_rating","A / site","A / expert_rating"}


def test_generated_column_names_never_overwrite_supplied_metadata(data, tmp_path):
    (data / "shared.csv").write_text("id,Score,Review / Score\n002,5,20\n")
    (data / "task.csv").write_text("id,Score,Review / Score (2)\n002,99,10\n")
    config = tmp_path / "workspace.yaml"
    config.write_text('''
metadata: {file: shared.csv, subject_column: id}
tasks:
  Review:
    images:
      anatomy: {name: Anatomy, path: "{subject}/anat.nii.gz"}
    metadata: {file: task.csv, subject_column: id}
''')
    task = Catalog(config, data).tasks["Review"]
    expected = {"Score": "5", "Review / Score": "20", "Review / Score (3)": "99", "Review / Score (2)": "10"}
    assert task["cases"][0]["meta"] == expected
    assert task["display_columns"] == list(expected)


def test_unreadable_and_empty_datasets(data,tmp_path):
    p=data/"002/anat.nii.gz"
    p.chmod(0)
    try:
        if os.access(p,os.R_OK):
            pytest.skip("Permission bits bypassed by current user")
        assert ("002","","") not in discover(data,"{subject}/anat.nii.gz")
    finally:
        p.chmod(0o600)
    empty=tmp_path/"empty";empty.mkdir()
    c=Catalog(CONFIG,empty)
    assert all(not t["cases"] for t in c.tasks.values()) and c.warnings


@pytest.mark.parametrize("extension,delimiter", [("csv", ","), ("tsv", "\t")])
def test_cohort_joins_configured_columns_at_full_case_identity(data, tmp_path, extension, delimiter):
    import csv

    table = data / f"quality.{extension}"
    with table.open("w", newline="") as output:
        writer = csv.writer(output, delimiter=delimiter)
        writer.writerow(["participant", "visit", "scan", "arbitrary_value", "case_note"])
        writer.writerows([
            ["001", "visit-A", "01", "1.00", ""],
            ["001", "visit-A", "01", "2.00", ""],  # ambiguous duplicate
            ["001", "visit-A", "02", "0.00", "not a plotted metric"],
            ["001", "visit-B", "01", "37.26", ""],
            ["010", "visit-A", "99", "100", ""],  # no image
        ])
    config = tmp_path / "workspace.ini"
    config.write_text(
        "[Scans]\nfigure_1 = {subject}/{session}/func/{run}/carpet.png\n"
        "[Overview]\nscope = cohort\ncase_task = Scans\nplot_1 = arbitrary_value\n"
        f"[Overview.metadata]\nfile = {table.name}\n"
        "subject_column = participant\nsession_column = visit\nrun_column = scan\n"
    )
    catalog = Catalog(config, data)
    points = catalog.tasks["Overview"]["points"]
    assert [(p["key"], p["meta"]["arbitrary_value"]) for p in points] == [
        (("001", "visit-A", "02"), "0.00"),
        (("001", "visit-B", "01"), "37.26"),
    ]
    assert all(catalog.cases[p["id"]][1]["key"] == p["key"] for p in points)
    assert all(set(p["meta"]) == {"arbitrary_value"} for p in points)


def test_bids_pattern_reports_an_entity_swallowed_by_run_id(tmp_path):
    filename = "sub-001_task-rest_run-01_echo-2_bold.nii.gz"
    (tmp_path / filename).touch()
    broad = "sub-{subject}_task-rest_run-{run}_bold.nii.gz"
    with pytest.raises(ValueError, match="BIDS entity 'echo-2' in the run ID"):
        discover(tmp_path, broad)
    exact = "sub-{subject}_task-rest_run-{run}_echo-2_bold.nii.gz"
    assert discover(tmp_path, exact) == {("001", "", "01"): tmp_path / filename}
    custom = tmp_path / "sub-001_task-finger_run-quiet_echo-control_bold.nii.gz"
    custom.touch()
    custom_pattern = "sub-{subject}_task-finger_run-{run}_bold.nii.gz"
    assert discover(tmp_path, custom_pattern) == {("001", "", "quiet_echo-control"): custom}
    other = tmp_path / "analysis_rest_echo-2.nii.gz"
    other.touch()
    assert discover(tmp_path, "analysis_{subject}.nii.gz") == {("rest_echo-2", "", ""): other}


@pytest.mark.parametrize("scan_id, table_id", [("Cafe\u0301", "Café"), ("SampleA", "samplea")])
def test_close_identifier_spelling_warns_without_merging(tmp_path, scan_id, table_id):
    paths = [f"{scan_id}/scan.nii", "different/scan.nii"]
    for relative in paths:
        path = tmp_path / relative
        path.parent.mkdir()
        path.touch()
    (tmp_path / "inventory.txt").write_text("\n".join(paths))
    (tmp_path / "ratings.csv").write_text(f"id,rating\n{table_id},5\ndifferent,2\n")
    config = tmp_path / "workspace.yaml"
    config.write_text("""dataset: {inventory: inventory.txt}
metadata: {file: ratings.csv, subject_column: id}
tasks:
  Review:
    images:
      scan: {name: Scan, path: "{subject}/scan.nii"}
""")
    catalog = Catalog(config)
    matched = {item["key"][0]: item["meta"] for item in catalog.tasks["Review"]["cases"]}
    assert matched == {scan_id: {}, "different": {"rating": "2"}}
    assert any("differ only in letter case or Unicode spelling" in warning for warning in catalog.warnings)
