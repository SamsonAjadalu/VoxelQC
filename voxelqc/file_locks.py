"""Process locks for the render cache and workspace editor."""
import errno
import os
from contextlib import contextmanager

if os.name == "nt":
    import msvcrt
    from time import sleep
else:
    import fcntl


@contextmanager
def _windows_lock(path, *, wait):
    # Lock byte zero, even on an empty file. Keep the file in place so every
    # process locks the same object. Closing the handle releases the lock.
    with path.open("a+b") as stream:
        stream.seek(0)
        while True:
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EDEADLK, errno.EAGAIN):
                    raise
                if not wait:
                    yield False
                    return
                # LK_LOCK gives up after ten seconds, even for a healthy render.
                sleep(0.05)
        yield True


@contextmanager
def cache_lock(path):
    if os.name == "nt":
        with _windows_lock(path, wait=True):
            yield
    else:
        with path.open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield


@contextmanager
def try_workspace_lock(directory):
    # Keep the lock independent of the YAML file replaced during a save.
    if os.name == "nt":
        with _windows_lock(directory / ".voxelqc-workspace.lock", wait=False) as acquired:
            yield acquired
    else:
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
            else:
                yield True
        finally:
            os.close(fd)
