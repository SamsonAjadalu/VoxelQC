"""Files installed with the built-in MNI152 reference."""
from pathlib import Path

REFERENCE_DIRECTORY = Path(__file__).resolve().parent / "references"
REFERENCE_FILES = {
    "mni152-2009c-asym-2mm": REFERENCE_DIRECTORY / "tpl-MNI152NLin2009cAsym_res-02_T1w.nii.gz",
    "mni152-2009c-asym-2mm-mask": REFERENCE_DIRECTORY / "tpl-MNI152NLin2009cAsym_res-02_desc-brain_mask.nii.gz",
}


def reference_id(path):
    """Only the exact packaged files are portable, never a user's copy by basename."""
    return next((key for key, file in REFERENCE_FILES.items() if str(file) == str(path)), None)
