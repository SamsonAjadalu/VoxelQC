"""Hatch-based packaging for the source archive and the wheel with its bundled viewer."""

import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from hatchling import build as hatchling_backend
from hatchling.builders.hooks.plugin.interface import BuildHookInterface
from hatchling.builders.sdist import SdistBuilder
from hatchling.metadata.plugin.interface import MetadataHookInterface


def __getattr__(name):
    # Delegate the other PEP 517 and editable-install hooks to the build backend.
    if name in hatchling_backend.__all__:
        return getattr(hatchling_backend, name)
    raise AttributeError(name)


def build_sdist(sdist_directory, config_settings=None):
    builder = SdistBuilder(str(Path.cwd()))
    # Preserve a dynamic license expression so rebuilt wheels can add the viewer.
    builder.metadata.hatch.metadata.hooks["custom"].bundles_viewer = False
    artifact = next(builder.build(directory=sdist_directory, versions=["standard"]))
    return Path(artifact).name


class ViewerLicenseMetadata(MetadataHookInterface):
    bundles_viewer = True

    def update(self, metadata):
        if self.bundles_viewer:
            metadata["license"] = self.config["wheel-license"]


class ViewerBuildHook(BuildHookInterface):
    def initialize(self, version, build_data):
        npm = shutil.which("npm")
        if npm is None:
            raise RuntimeError("Building from source requires npm. To install without Node.js, use a release wheel.")

        self.build_dir = TemporaryDirectory(prefix="voxelqc-viewer-")
        work = Path(self.build_dir.name)
        root = Path(self.root)
        entry = Path("voxelqc/static/volume.js")
        (work / entry.parent).mkdir(parents=True)
        (work / "scripts").mkdir()
        try:
            for path in (Path("package.json"), Path("package-lock.json"), Path("scripts/build-viewer.mjs"), entry,
                         entry.with_name("http.js"), entry.with_name("signed-palette.js")):
                shutil.copyfile(root / path, work / path)
            subprocess.run([npm, "ci", "--include=dev", "--no-audit", "--no-fund"], cwd=work, check=True)
            subprocess.run([npm, "run", "build"], cwd=work, check=True)
            bundle = entry.with_suffix(".bundle.js")
            build_data["force_include"][str(work / bundle)] = bundle.as_posix()
        except BaseException:
            self.build_dir.cleanup()
            raise

    def finalize(self, version, build_data, artifact_path):
        self.build_dir.cleanup()
