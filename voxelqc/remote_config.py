"""Validate the optional Slurm workspace configuration without connecting."""

import re
from dataclasses import dataclass
from pathlib import PurePosixPath


@dataclass(frozen=True)
class RemoteSettings:
    host: str
    version: str
    work_dir: str
    local_port: int = 0
    account: str | None = None
    time: str = "02:00:00"
    cpus: int = 2
    memory: str | None = None
    python_module: str | None = "python/3.12"


def remote_settings(value):
    if value is None or value is False:
        return None
    if not isinstance(value, dict):
        raise ValueError("remote requires a mapping or false")
    unknown = value.keys() - {"enabled", "host", "version", "local_port", "account", "time", "cpus", "memory", "python_module", "work_dir"}
    if unknown:
        raise ValueError(f"remote has unexpected keys: {sorted(unknown)}")
    enabled = value.get("enabled", True)
    if type(enabled) is not bool:
        raise ValueError("remote.enabled must be true or false")
    if not enabled:
        return None

    work_dir = value.get("work_dir")
    if (not isinstance(work_dir, str) or not re.fullmatch(r"/[^%\x00-\x1f]+", work_dir)
            or work_dir.startswith("//") or ".." in PurePosixPath(work_dir).parts
            or PurePosixPath(work_dir) == PurePosixPath("/")):
        raise ValueError("Remote workspaces require remote.work_dir to be an absolute cluster directory "
                         "without '..' or '%'. For example, work_dir: /scratch/your-username/voxelqc")

    def matches(field, pattern, default=None, optional=False):
        setting = value.get(field, default)
        if optional and setting is None:
            return None
        if not isinstance(setting, str) or not re.fullmatch(pattern, setting):
            raise ValueError(f"Invalid remote.{field}: {setting!r}")
        return setting

    name = r"[A-Za-z0-9][A-Za-z0-9_.-]*"
    host = matches("host", rf"(?:{name}@)?{name}")
    version = matches("version", r"[0-9]+(?:\.[0-9]+){1,3}(?:(?:a|b|rc)\d+)?(?:\.post\d+)?(?:\.dev\d+)?")
    account = matches("account", name, optional=True)
    walltime = matches("time", r"(?:\d+-)?\d+:[0-5]\d:[0-5]\d", "02:00:00")
    if not any(int(part) for part in re.split("[:-]", walltime)):
        raise ValueError("remote.time must be positive")
    memory = matches("memory", r"[1-9]\d*[KMGT]", optional=True)
    module = matches("python_module", r"[A-Za-z0-9][A-Za-z0-9_.+/-]*", "python/3.12", optional=True)
    port, cpus = value.get("local_port", 0), value.get("cpus", 2)
    if type(port) is not int or not 0 <= port <= 65535:
        raise ValueError("remote.local_port must be an integer from 0 to 65535")
    if type(cpus) is not int or cpus < 1:
        raise ValueError("remote.cpus must be a positive integer")
    return RemoteSettings(host, version, work_dir, port, account, walltime, cpus, memory, module)


def remote_document(document, root=None):
    """Remove the launcher options and require a real absolute cluster path."""
    if not isinstance(document, dict):
        raise ValueError("workspace must be a mapping")
    backend = {key:value for key, value in document.items() if key != "remote"}
    dataset = backend.get("dataset", {})
    if not isinstance(dataset, dict):
        raise ValueError("dataset must be a mapping")
    path = str(root) if root is not None else dataset.get("root")
    if (not isinstance(path, str) or any(char in path for char in ("\n", "\r", "\0")) or
            not PurePosixPath(path).is_absolute() or ".." in PurePosixPath(path).parts):
        raise ValueError("Remote workspaces require an absolute dataset.root on the cluster.")
    backend["dataset"] = {**dataset, "root":path}
    return backend
