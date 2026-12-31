"""Windows client transport checks. The worker still runs on Linux."""

import shlex
import subprocess
import sys
from pathlib import PurePosixPath

import pytest

from voxelqc import remote


@pytest.mark.parametrize("installed", [False, True])
def test_windows_missing_remote_tools(monkeypatch, installed):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(remote.shutil, "which", lambda name: name if installed else None)
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: subprocess.CompletedProcess(args, 1))
    with pytest.raises(remote.RemoteError, match="WSL 2"):
        remote.check_tools()


def test_windows_ssh_session_lifecycle(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(remote.shutil, "which", lambda name: name if name == "wsl.exe" else None)
    directory = "/tmp/vq-ssh-aB12345678"
    control = directory + "/control"
    commands = []
    script = "echo 'étude 01'\nexit 0\n"

    def run(command, **kwargs):
        assert command[:2] == ["wsl.exe", "--exec"]
        commands.append(command[2:])
        if command[2] == "mktemp":
            return subprocess.CompletedProcess(command, 0, directory + "\n", "")
        if command[2] == "ssh":
            assert control in command
            if "-T" in command:
                assert kwargs["input"] == script.encode("utf-8")
                assert shlex.split(command[-1]) == ["cat", "/scratch/study 01/input"]
                return subprocess.CompletedProcess(command, 0, b"success\n", b"")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(subprocess, "run", run)
    remote.check_tools()
    link = remote.SSHConnection("test.invalid", tmp_path / "socket")
    link.start()
    assert isinstance(link.control_path, PurePosixPath)
    assert link.alive()
    assert link.run(["cat", "/scratch/study 01/input"], data=script).stdout == "success\n"
    port = link.forward("10.0.0.1", 8842)
    assert f"127.0.0.1:{port}:10.0.0.1:8842" in commands[-1]
    link.close()
    assert "exit" in commands[-2]
    assert commands[-1] == ["rmdir", "--", directory]
    assert not link.alive()
    link.close()
    assert commands[-1] == ["rmdir", "--", directory]


def test_windows_control_path_validation(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: subprocess.CompletedProcess(args, 0, "/tmp/other\n"))
    link = remote.SSHConnection("test.invalid", tmp_path / "control")
    with pytest.raises(remote.RemoteError, match="private SSH control directory"):
        link.start()
    link.close()
