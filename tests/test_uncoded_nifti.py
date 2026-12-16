import gzip

import nibabel as nib
import numpy as np
import pytest

from voxelqc.catalog import digest
from voxelqc.imaging import version
from voxelqc.review_evidence import validate_evidence
from voxelqc.server import create_app


@pytest.mark.parametrize("image_type", [nib.Nifti1Image, nib.Nifti2Image])
def test_uncoded_nifti_uses_source_fallback_in_interactive_view(tmp_path, image_type):
    voxels = np.arange(729, dtype=np.int16).reshape((9, 9, 9))
    for name, values in [("scalar", voxels), ("series", np.stack([voxels, voxels + 1], axis=3))]:
        source = image_type(values, np.eye(4))
        source.header.set_xyzt_units("mm", "sec")
        source.set_sform(np.eye(4), code=0)
        source.set_qform(np.eye(4), code=0)
        nib.save(source, tmp_path / f"{name}.nii")
    config = tmp_path / "workspace.yaml"
    config.write_text('tasks:\n  Scan:\n    images:\n      scalar: {name: Scalar, path: scalar.nii}\n'
                      '      series: {name: Series, path: series.nii}\n')
    app = create_app(config, tmp_path, tmp_path / "state", tmp_path / "cache")
    client = app.test_client()
    task = app.extensions["catalog"].tasks["Scan"]
    case_id = task["cases"][0]["id"]
    geometry = client.get(f"/api/geometry/{case_id}").json

    for name, request, expected in [
        ("scalar", "scalar.nii.gz", voxels),
        ("series", "series/frame/1.nii", voxels + 1),
    ]:
        info = geometry["headers"][name]
        assert info["fallback_transform"] and info["space"] == 0
        response = client.get(f"/api/volume/{case_id}/image/{request}")
        assert response.status_code == 200
        data = gzip.decompress(response.data) if name == "scalar" else response.data
        display_image = image_type.from_bytes(data)
        np.testing.assert_allclose(display_image.affine, info["affine"])
        np.testing.assert_array_equal(np.asarray(display_image.dataobj), expected)
        assert tuple(nib.affines.apply_affine(np.linalg.inv(display_image.affine), [0, 0, 0])) == (4, 4, 4)
        assert not nib.load(tmp_path / f"{name}.nii").get_sform(coded=True)[1]

    source = tmp_path / "scalar.nii"
    original_revision = digest(version(source))
    common = {"display": "underlay", "frames": {}, "sources": {"scalar": original_revision},
              "mask": False, "settings": {}, "zoom": 1,
              "layers": {"underlay": "scalar", "overlays": [], "comparison": None,
                         "selected": "scalar", "settings": {}}}
    paths = {"scalar": source}
    validate_evidence({**common, "mode": "mosaic", "columns": 0, "prepared": [],
                       "offsets": {"underlay": {"x": 0, "y": 0}}}, task, paths)
    interactive = {**common, "positions": {"underlay": [0, 0, 0]},
                   "cameras": {"underlay": {"pan": [0, 0, 0], "sliceType": 0, "azimuth": 0, "elevation": 0}}}
    with pytest.raises(ValueError, match="image used by this view has changed"):
        validate_evidence(interactive, task, paths)
    interactive["sources"] = {"scalar": geometry["headers"]["scalar"]["interactive_revision"]}
    validate_evidence(interactive, task, paths)
