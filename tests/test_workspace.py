import csv
import io
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import nibabel as nib
import numpy as np
import pytest
from PIL import Image, ImageFilter

from voxelqc.catalog import Catalog, Table, discover
from voxelqc.config import load_config, mosaic, render_settings
from voxelqc.imaging import Cache, geometry, pixels
from voxelqc.server import create_app
from review_client import put_current_review
from scripts.make_demo import generate

REPO = Path(__file__).resolve().parents[1]
CONFIG = REPO / "tests/fixtures/workspace.ini"
MOSAIC_CLI = [sys.executable, "-m", "voxelqc.mosaic"]


@pytest.fixture
def app(data,tmp_path):
    return create_app(CONFIG,data,tmp_path/"reviews",tmp_path/"cache")


def entry(app, name, index=0):
    return app.extensions["catalog"].tasks[name]["cases"][index]


def test_time_series_geometry_first_mosaic_and_scaled_frame(tmp_path):
    shape = (5, 6, 7)
    affine = np.diag([2, 3, 4, 1])
    values = np.arange(np.prod(shape) * 3, dtype=np.int16).reshape((*shape, 3))
    image = nib.Nifti2Image(values, affine)
    image.header.set_xyzt_units("mm", "sec")
    image.header.set_zooms((2, 3, 4, 0.75))
    image.set_sform(affine, 1)
    image.set_qform(affine, 1)
    image.header.set_slope_inter(0.25, -2)
    source = tmp_path / "001.nii.gz"
    nib.save(image, source)
    config = tmp_path / "workspace.ini"
    config.write_text("""[BOLD]
underlay = {subject}.nii.gz
underlay_vmin = -2
underlay_vmax = 160
""")
    app = create_app(config, tmp_path, tmp_path/"reviews", tmp_path/"cache")
    case_id = entry(app, "BOLD")["id"]
    client = app.test_client()
    info = client.get(f"/api/geometry/{case_id}").json["headers"]["underlay"]
    assert info["shape"] == list(shape) and info["frames"] == 3
    assert info["voxel_spacing"] == [2, 3, 4] and info["data_type"] == "int16"
    assert info["seconds_per_frame"] == 0.75
    assert info["qform_space"] == info["sform_space"] == "scanner"
    assert not info["transforms_disagree"]
    response = client.get(f"/api/volume/{case_id}/underlay/frame/2.nii")
    assert response.status_code == 200
    frame = nib.Nifti2Image.from_bytes(response.data)
    np.testing.assert_array_equal(frame.get_fdata(), values[..., 2] * 0.25 - 2)
    np.testing.assert_array_equal(frame.affine, affine)
    assert frame.get_qform(coded=True)[1] == frame.get_sform(coded=True)[1] == 1
    assert client.get(f"/api/volume/{case_id}/underlay/frame/3.nii").status_code == 422
    url = f"/api/mosaic/{case_id}/underlay.png"
    first = client.get(url)
    third = client.get(url + "?underlay_frame=3")
    assert first.mimetype == third.mimetype == "image/png"
    assert first.data != third.data
    assert client.get(url + "?underlay_frame=1").headers["X-VoxelQC-Cache"] == "hit"
    cached = client.get(url + "?underlay_frame=3")
    assert cached.headers["X-VoxelQC-Cache"] == "hit" and cached.data == third.data
    assert client.get(url + "?underlay_frame=0").status_code == 400
    assert client.get(url + "?underlay_frame=4").status_code == 422
    assert client.get(url + "?overlay_frame=2").status_code == 422


def test_geometry_landmark_signed_slices_mask_and_bounds(data):
    base=data/"001/visit-A"
    paths={k:base/f for k,f in {"underlay":"anat.nii.gz","overlay":"signed.nii","mask":"mask.nii.gz"}.items()}
    g=geometry(paths)
    assert g["combined"] and g["mask"] and g["headers"]["underlay"]["axes"]=="LAS"
    v=nib.load(paths["underlay"])
    np.testing.assert_array_equal(nib.affines.apply_affine(v.affine,[20,12,15]),[-10,-4,6])
    ras=nib.as_closest_canonical(v)
    idx=mosaic.world_mm_to_voxel_index(ras.affine,ras.shape,"A",6)
    assert idx==15 and mosaic.view_mm_position(ras.affine,"A",idx,ras.shape)==6
    with pytest.raises(ValueError,match="outside"):
        mosaic.world_mm_to_voxel_index(ras.affine,ras.shape,"A",400)
    overlay=np.asanyarray(nib.load(paths["overlay"]).dataobj)
    mask=np.asanyarray(nib.load(paths["mask"]).dataobj)
    plus,minus=mosaic.signed_overlay_arrays(overlay,mask,0.2,4)
    assert plus[20,12,15]==4 and minus[10,16,9]==3 and np.isnan(plus[0,0,0])
    assert not geometry({**paths,"overlay":base/"shifted.nii.gz"})["combined"]


def test_review_export_restart_and_validation(app,data,tmp_path):
    client=app.test_client()
    c=entry(app,"Motion QC",1)
    record={"status":"Flagged","reason":"Motion","notes":'line 1, "artifact"\nline 2'}
    assert client.put("/api/review/"+c["id"],json=record).json==record
    client.put("/api/review/"+c["id"],json={**record,"notes":"edited"})
    other=create_app(CONFIG,data,tmp_path/"reviews",tmp_path/"different-cache").test_client()
    assert other.get("/api/workspace").json["reviews"][c["id"]]["notes"]=="edited"
    rows=list(csv.DictReader(io.StringIO(other.get("/api/export.csv").text)))
    flagged=[r for r in rows if r["status"]=="Flagged"]
    assert len(flagged)==1 and flagged[0]["run"]=="02" and flagged[0]["task"]=="Motion QC"
    keys=[(r["task"],r["subject"],r["session"],r["run"]) for r in rows]
    assert len(set(keys))==len(rows)==sum(len(t["cases"]) for t in app.extensions["catalog"].tasks.values() if t["scope"]=="case")
    url = "/api/review/" + c["id"]
    for status in ("Passed", "Unreviewed"):
        expected = {**record, "status": status, "notes": "edited"}
        assert put_current_review(client, url, json={"status": status}).json == expected
        assert other.get("/api/workspace").json["reviews"][c["id"]] == expected
        current = next(row for row in csv.DictReader(io.StringIO(other.get("/api/export.csv").text))
                       if row["task"] == "Motion QC" and row["subject"] == c["key"][0]
                       and row["session"] == c["key"][1] and row["run"] == c["key"][2])
        assert (current["status"], current["reason"], current["notes"]) == (status, "", "")
    assert other.put(url, json={"status":"Flagged"}).json == {**record, "notes":"edited"}
    assert client.put("/api/review/"+entry(app,"Group figure")["id"],json=record).status_code==400
    assert client.get("/api/assets/unknown/scan.nii").status_code==404
    assert client.get("/api/workspace",headers={"Host":"example.com"}).status_code==400


def test_warm_concurrent_fine_grained_and_corrupt_cache(app,data,tmp_path):
    c=entry(app,"Statistical map")
    url=f"/api/mosaic/{c['id']}/combined.png"
    def fetch(path):
        with app.test_client() as client:
            r=client.get(path)
            assert r.status_code==200,r.data
            return r.headers["X-VoxelQC-Cache"],r.data
    with ThreadPoolExecutor(max_workers=4) as pool:
        hits=list(pool.map(fetch,[url]*4))
    assert sorted(h for h,_ in hits)==["generated","hit","hit","hit"]
    cache=app.extensions["render_cache"]
    assert cache.generated==1
    im=Image.open(io.BytesIO(hits[0][1])).convert("RGB")
    rgb=np.asarray(im).astype(int)
    assert np.any((rgb[:,:,0]>rgb[:,:,2]+40)) and np.any((rgb[:,:,2]>rgb[:,:,0]+40))
    lone=f"/api/mosaic/{c['id']}/underlay.png"
    fetch(lone)
    # Alter only an input used for the combined render.
    overlay = data/"001/visit-A/signed.nii"
    stamp = overlay.stat()
    os.utime(overlay, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 2_000_000_000))
    assert fetch(url)[0]=="generated" and fetch(lone)[0]=="hit"
    assert fetch(url+"?settings=%7B%22dpi%22%3A75%7D")[0]=="generated"
    restarted=create_app(CONFIG,data,tmp_path/"reviews",cache.root)
    assert restarted.test_client().get(url).headers["X-VoxelQC-Cache"]=="hit"
    assert restarted.extensions["render_cache"].generated==0
    for f in cache.root.glob("*.png"):
        f.write_bytes(b"partial")
    assert fetch(url)[0]=="generated"
    bad=entry(app,"Different grids")
    assert app.test_client().get(f"/api/mosaic/{bad['id']}/combined.png").status_code==422


def assert_cli_mosaic_pixels(reference, actual):
    np.testing.assert_array_equal(actual.shape, reference.shape)
    # The current CLI always writes an opaque black border, including blank cells.
    assert np.all(actual[[0, -1], :, :3] == 0)
    assert np.all(actual[:, [0, -1], :3] == 0)
    assert np.all(actual[..., 3] == 255)
    if np.array_equal(reference[0, 0], actual[0, 0]):
        np.testing.assert_array_equal(reference, actual)
        return
    # Historical CLIs drew black lettering on a white page. Compare all color
    # pixels, plus solid grayscale tissue away from thin antialiased lettering.
    old, new = reference[..., :3], actual[..., :3]
    color = (np.ptp(old, axis=2) != 0) | (np.ptp(new, axis=2) != 0)
    midtones = np.all((old > 0) & (old < 255), axis=2)
    tissue = Image.fromarray(midtones).convert("L").filter(ImageFilter.MinFilter(7))
    foreground = color | (np.asarray(tissue) > 0)
    assert foreground.any()
    np.testing.assert_array_equal(old[foreground], new[foreground])


def mosaic_cli_pair():
    baseline = os.environ.get("VOXELQC_BASELINE")
    reference = [sys.executable, baseline] if baseline else MOSAIC_CLI
    return reference, MOSAIC_CLI


def test_mosaic_cli_signed_pixels_errors_and_folder(data, tmp_path):
    base = data / "001/visit-A"
    files = []
    for index, command in enumerate(mosaic_cli_pair()):
        out = tmp_path / f"cli{index}.png"
        result = subprocess.run([
            *command, "--underlay", str(base / "anat.nii.gz"), "--overlay", str(base / "signed.nii"),
            "--output", str(out), "--signed-overlay", "--dpi", "75",
        ], capture_output=True, text=True, check=True)
        assert json.loads(result.stdout)["views"]
        files.append(np.asarray(Image.open(out)))
        error = subprocess.run([*command, "--output", str(out)], capture_output=True, text=True)
        assert error.returncode and "requires --underlay" in error.stderr
    assert_cli_mosaic_pixels(*files)
    pattern = tmp_path / "patterns.txt"
    pattern.write_text("[mask]\nunderlay={subject}/visit-A/anat.nii.gz\noverlay={subject}/visit-A/signed.nii\noutput=QC/{subject}.png\ndpi=65")
    result = subprocess.run([
        *MOSAIC_CLI, "--input", str(data), "--patterns", str(pattern), "--output", str(tmp_path / "batch"),
    ], capture_output=True, text=True, check=True)
    assert "processed=1" in result.stdout and (tmp_path / "batch/QC/001.png").is_file()


def test_task_render_options_prepared_output_and_corrupt_assets(data,tmp_path):
    config=tmp_path/"options.ini"
    values="""underlay={subject}/{session}/anat.nii.gz
overlay={subject}/{session}/signed.nii
mask={subject}/{session}/mask.nii.gz
output={subject}/{session}/ready.png
title=Paired registration
dpi=60
sagittal_mm=-8 2
coronal_mm=-4
axial_mm=6
underlay_cmap=viridis
underlay_vmin=0
underlay_vmax=255
overlay_cmap=dark_to_bright_red
vmin=-4
vmax=4
overlay_alpha=0.72
n_slices=3
min_active_percent=10
min_active_voxels=3
default_mode=interactive
default_display=combined"""
    config.write_text("[MRI]\n"+values)
    base=data/"001/visit-A"
    output_path = base/"ready.png"
    overlay_path = base/"signed.nii"
    source_time = 1_700_000_000
    for path in (config, base/"anat.nii.gz", overlay_path, base/"mask.nii.gz"):
        os.utime(path, (source_time, source_time))
    Image.new("RGB",(24,25),"blue").save(output_path)
    os.utime(output_path, (source_time + 2, source_time + 2))
    app=create_app(config,data,tmp_path/"state",tmp_path/"cache")
    c=entry(app,"MRI")
    url="/api/mosaic/"+c["id"]+"/combined.png"
    client=app.test_client()
    assert client.get(url).headers["X-VoxelQC-Cache"]=="prepared"
    original = client.get(url, query_string={"prepared":"0"})
    assert original.headers["X-VoxelQC-Cache"] == "generated"
    geometry_url="/api/geometry/"+c["id"]
    geometry=client.get(geometry_url).json
    revisions={role:geometry["headers"][role]["source_revision"] for role in ("underlay","overlay","mask")}
    evidence=dict(mode="mosaic",display="combined",frames={},sources={**revisions,"output":geometry["output_revision"]},
                  mask=True,settings={},columns=0,zoom=1,offsets={"combined":{"x":0,"y":0}},prepared=["combined"])
    url_review="/api/review/"+c["id"]
    assert client.put(url_review,json={"status":"Flagged","evidence":evidence}).json["evidence"]==evidence
    Image.new("RGB",(26,25),"red").save(output_path)
    tied_time = source_time + 4
    os.utime(output_path, (tied_time, tied_time))
    assert client.get(geometry_url).json["output_revision"]!=geometry["output_revision"]
    evidence["zoom"]=2
    assert client.put(url_review,json={"status":"Flagged","evidence":evidence}).status_code==422
    # Change the overlay within the same timestamp tick as the prepared PNG.
    overlay = nib.load(overlay_path)
    changed = np.asanyarray(overlay.dataobj).copy()
    changed[20, 12, 15] = 2
    nib.save(nib.Nifti1Image(changed, overlay.affine, overlay.header), overlay_path)
    os.utime(overlay_path, (tied_time, tied_time))
    assert overlay_path.stat().st_mtime_ns == output_path.stat().st_mtime_ns
    r=client.get(url)
    assert r.status_code==200 and r.headers["X-VoxelQC-Cache"]=="generated"
    assert not np.array_equal(np.asarray(Image.open(io.BytesIO(original.data))),
                              np.asarray(Image.open(io.BytesIO(r.data))))
    assert client.get(url).headers["X-VoxelQC-Cache"]=="hit"
    assert client.get(url,query_string={"settings":json.dumps({"axial_mm":"8000"})}).status_code==422
    (base/"signed.nii").write_bytes(b"corrupt")
    info=client.get("/api/geometry/"+c["id"]).json
    assert not info["combined"] and "overlay" in info["errors"]
    assert client.get("/api/mosaic/"+c["id"]+"/underlay.png").status_code==200


def test_workspace_lock_survives_replacement_and_releases_after_crash(tmp_path):
    from voxelqc.file_locks import try_workspace_lock

    folder = tmp_path / "QC study with spaces"
    folder.mkdir()
    config = folder / "workspace.yaml"
    config.write_text("first")
    worker = """
import os, sys
from pathlib import Path
from voxelqc.file_locks import try_workspace_lock
with try_workspace_lock(Path(sys.argv[1])) as acquired:
    if not acquired:
        sys.exit(4)
    if sys.argv[2] == "crash":
        os._exit(7)
"""
    args = [sys.executable, "-c", worker, str(folder)]
    with try_workspace_lock(folder) as acquired:
        assert acquired
        replacement = folder / "new.yaml"
        replacement.write_text("second")
        replacement.replace(config)
        assert subprocess.run([*args, "save"], timeout=15).returncode == 4
    assert subprocess.run([*args, "crash"], timeout=15).returncode == 7
    with try_workspace_lock(folder) as acquired:
        assert acquired
        assert config.read_text() == "second"


def test_trace_releases_both_input_and_uncompressed_cache(tmp_path):
    volume = tmp_path / "scan.nii.gz"
    data = np.arange(120, dtype=np.float32).reshape(2, 3, 4, 5)
    cache = Cache(tmp_path / "cache")
    for path in [volume, tmp_path / "scan.nii"]:
        nib.save(nib.Nifti1Image(data, np.eye(4)), path)
        assert cache.voxel_trace(path, (1, 2, 3))["values"] == data[1, 2, 3].tolist()
        path.unlink()
        for cached in cache.root.glob("*.nii"):
            cached.unlink()


def test_cross_process_cache_lock_and_interruption(data,tmp_path):
    cache=tmp_path/"shared"
    worker="""
from voxelqc.imaging import Cache
from pathlib import Path
import os,sys,time
c=Cache(Path(sys.argv[1]))
def write(p):
    p.write_text('writing')
    if sys.argv[2]=='interrupt':
        os._exit(7)
    time.sleep(0.1)
    p.write_text('complete')
_, state=c.get('b'*64,'.test',write,lambda p:p.exists() and p.read_text()=='complete')
print(state)
"""
    args=[sys.executable,"-c",worker,str(cache)]
    assert subprocess.run([*args,"interrupt"]).returncode==7
    workers=[subprocess.Popen([*args,"complete"],stdout=subprocess.PIPE,text=True) for _ in range(3)]
    states=[proc.communicate(timeout=30)[0].strip() for proc in workers]
    assert sorted(states)==["generated","hit","hit"]
    assert not list(cache.glob("*.tmp.*"))


def test_optional_settings_validation_and_bad_mask(app,data):
    c=entry(app,"Statistical map")
    client=app.test_client()
    url="/api/settings/"+c["id"]
    assert client.post(url,json={"overlay_alpha":"9"}).status_code==422
    assert client.post(url,json={"signed_overlay":"false","signed_threshold":"","signed_max":"","vmin":"0","vmax":"4"}).json["vmax"]==4
    path=data/"001/visit-A/mask.nii.gz"
    im=nib.load(path)
    bad=nib.Nifti1Image(np.full(im.shape,2,dtype=np.uint8),im.affine,im.header.copy())
    nib.save(bad,path)
    assert client.get("/api/volume/"+c["id"]+"/masked.nii.gz").status_code==422
    assert client.get("/api/mosaic/"+c["id"]+"/combined.png").status_code==422


def test_mosaic_cli_unsigned_masked_pixels(data, tmp_path):
    base = data / "001/visit-A"
    arrays = []
    for index, command in enumerate(mosaic_cli_pair()):
        out = tmp_path / f"ordinary{index}.png"
        subprocess.run([
            *command, "--underlay", str(base / "anat.nii.gz"), "--overlay", str(base / "signed.nii"),
            "--mask", str(base / "mask.nii.gz"), "--output", str(out), "--dpi", "65",
        ], check=True, capture_output=True)
        arrays.append(np.asarray(Image.open(out)))
    assert_cli_mosaic_pixels(*arrays)


def test_nifti2_and_conflicting_coordinate_transforms(data,tmp_path):
    path=data/"001/visit-A/anat.nii.gz"
    original=nib.load(path)
    im=nib.Nifti2Image(np.asarray(original.dataobj),original.affine)
    im.header.set_xyzt_units("mm");im.set_sform(original.affine,1);im.set_qform(original.affine,1)
    second=tmp_path/"v2.nii"
    nib.save(im,second)
    assert geometry({"underlay":path,"overlay":second})["combined"]
    moved=original.affine.copy();moved[0,3]+=12
    im.set_qform(moved,4);nib.save(im,second)
    g=geometry({"underlay":path,"overlay":second})
    assert g["headers"]["overlay"]["conflicting"] and not g["combined"]
    assert g["headers"]["overlay"]["transforms_disagree"]


@pytest.mark.parametrize("dtype", [np.int32, np.uint32, np.int64, np.uint64])
def test_interactive_nifti_preserves_wide_integer_scaling_and_terminal_voxel(tmp_path, dtype):
    import gzip

    raw = np.arange(4*5*6, dtype=dtype).reshape((4, 5, 6))
    raw[-1, -1, -1] = 7499
    affine = np.diag([2, 3, 4, 1])
    image = nib.Nifti2Image(raw[..., None], affine, dtype=dtype)
    image.header.set_xyzt_units("mm")
    image.header.set_slope_inter(.25, -8)
    nib.save(image, tmp_path / "case-image.nii.gz")
    mask = nib.Nifti1Image((raw > 1000).astype(np.uint8), affine)
    mask.header.set_xyzt_units("mm")
    nib.save(mask, tmp_path / "case-mask.nii.gz")
    config = tmp_path / "workspace.ini"
    config.write_text("""[Volumes]
underlay = {subject}-image.nii.gz
overlay = {subject}-image.nii.gz
mask = {subject}-mask.nii.gz
""")
    app = create_app(config, None, tmp_path / "state", tmp_path / "cache")
    case = entry(app, "Volumes")["id"]
    values = raw.astype(np.float64) * .25 - 8
    for role, expected in [("underlay", values), ("masked", np.where(raw > 1000, values, 0))]:
        response = app.test_client().get(f"/api/volume/{case}/{role}.nii.gz")
        assert response.status_code == 200
        result = nib.Nifti2Image.from_bytes(gzip.decompress(response.data))
        assert result.get_data_dtype() == np.dtype("float64")
        np.testing.assert_array_equal(result.dataobj, expected)
        np.testing.assert_array_equal(result.affine, affine)


def test_single_contrast_axes_preserve_voxels_and_masks(data, tmp_path):
    base = data / "001/visit-A"
    original = nib.load(base / "signed.nii")
    values = np.asanyarray(original.dataobj)
    singleton = tmp_path / "contrast.nii.gz"
    nib.save(type(original)(values[..., None, None], original.affine, original.header), singleton)
    paths = {"underlay": base / "anat.nii.gz", "overlay": singleton, "mask": base / "mask.nii.gz"}
    assert geometry(paths)["combined"]
    np.testing.assert_array_equal(pixels(singleton)[1], pixels(base / "signed.nii")[1])
    cached = Cache(tmp_path / "cache").masked_volume(singleton, paths["mask"])
    masked = nib.load(cached)
    assert masked.shape == values.shape
    np.testing.assert_array_equal(masked.affine, original.affine)
    np.testing.assert_array_equal(masked.dataobj, np.where(np.asarray(nib.load(paths["mask"]).dataobj), values, 0))
    multiple = tmp_path / "series.nii"
    nib.save(type(original)(np.stack([values, -values], axis=3), original.affine), multiple)
    assert geometry({"overlay": multiple})["headers"]["overlay"]["frames"] == 2
    assert "3D" in geometry({"mask": multiple})["errors"]["mask"]
    vector = tmp_path / "vector.nii"
    nib.save(type(original)(np.stack([values, -values], axis=3)[..., None, :], original.affine), vector)
    assert "3D" in geometry({"overlay": vector})["errors"]["overlay"]


def test_zero_source_map_displays_alone_and_over_anatomy(app, data, monkeypatch):
    path = data / "001/visit-A/signed.nii"
    original = nib.load(path)
    zero = np.zeros(original.shape, dtype=np.float32)
    nib.save(type(original)(zero, original.affine, original.header), path)
    case = entry(app, "Statistical map")
    client = app.test_client()
    titles = []
    from matplotlib.figure import Figure
    title = Figure.suptitle
    def record_title(fig, label, **kwargs):
        titles.append(label)
        return title(fig, label, **kwargs)
    monkeypatch.setattr(Figure, "suptitle", record_title)
    for mode, text in (("overlay", "All source voxels are zero"), ("combined", "All overlay voxels are zero")):
        response = client.get(f"/api/mosaic/{case['id']}/{mode}.png?mask=0")
        assert response.status_code == 200
        assert text in titles[-1]
        with Image.open(io.BytesIO(response.data)) as img:
            img.verify()
    views = mosaic.automatic_axial_views(zero, None, original.affine, 1, 1, 10)
    assert views[0].voxel_index == zero.shape[2] // 2


@pytest.mark.parametrize("suffix", [".mgh", ".mgz"])
def test_freesurfer_scalar_round_trip_and_masks(tmp_path, suffix):
    shape = (12, 9, 7)
    values = np.arange(np.prod(shape), dtype=np.int16).reshape(shape)
    affine = np.array([[0, -2, 0, 8], [0, 0, 3, -14], [1.5, 0, 0, 5], [0, 0, 0, 1]])
    folder = tmp_path / "volumes"
    folder.mkdir()
    for name, voxels in (("scan", values), ("mask", (values % 2).astype(np.uint8))):
        nib.save(nib.MGHImage(voxels, affine), folder / ("one-" + name + suffix))
    cfg = tmp_path / "config.ini"
    cfg.write_text(f"""[Volumes]
underlay = volumes/{{subject}}-scan{suffix}
overlay = volumes/{{subject}}-scan{suffix}
mask = volumes/{{subject}}-mask{suffix}
""")
    app = create_app(cfg, tmp_path, tmp_path / "state", tmp_path / "cache")
    client = app.test_client()
    ident = entry(app, "Volumes")["id"]
    g = client.get(f"/api/geometry/{ident}").get_json()
    assert g["combined"] and g["mask"] and g["headers"]["underlay"]["unit"] == "mm"
    assert client.get(f"/api/mosaic/{ident}/combined.png").status_code == 200
    import gzip
    for role, expected in (("underlay", values), ("masked", np.where(values % 2, values, 0))):
        response = client.get(f"/api/volume/{ident}/{role}.nii.gz")
        assert response.status_code == 200
        result = nib.Nifti1Image.from_bytes(gzip.decompress(response.data))
        np.testing.assert_array_equal(result.dataobj, expected)
        np.testing.assert_allclose(result.affine, affine)
        assert result.header.get_xyzt_units()[0] == "mm" and result.header["sform_code"] == 1
    path = folder / ("one-scan" + suffix)
    opener = gzip.open if suffix == ".mgz" else open
    with opener(path, "rb") as f:
        contents = bytearray(f.read())
    contents[28:30] = b"\x00\x00"
    with opener(path, "wb") as f:
        f.write(contents)
    assert "no stored scanner RAS" in geometry({"underlay": path})["errors"]["underlay"]
