"""NTFS change timestamps for review and render invalidation on Windows."""
import ctypes
import os
from ctypes import wintypes


class _FileBasicInfo(ctypes.Structure):
    _fields_ = [
        ("CreationTime", ctypes.c_int64),
        ("LastAccessTime", ctypes.c_int64),
        ("LastWriteTime", ctypes.c_int64),
        ("ChangeTime", ctypes.c_int64),
        ("FileAttributes", wintypes.DWORD),
    ]


_kernel = ctypes.WinDLL("kernel32", use_last_error=True)
_open = _kernel.CreateFileW
_open.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                  wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
_open.restype = wintypes.HANDLE
_info = _kernel.GetFileInformationByHandleEx
_info.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
_info.restype = wintypes.BOOL
_close = _kernel.CloseHandle
_close.argtypes = (wintypes.HANDLE,)
_close.restype = wintypes.BOOL

_SHARE_READ_WRITE_DELETE = 7
_OPEN_EXISTING = 3
_BACKUP_SEMANTICS = 0x02000000  # Also allow directory handles.
_FILE_BASIC_INFO = 0
_UNIX_EPOCH = 116444736000000000  # 100 ns ticks since 1601-01-01.


_control = _kernel.DeviceIoControl
_control.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                     wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID)
_control.restype = wintypes.BOOL
_READ_FILE_USN_DATA = 0x000900EB
_find = _kernel.FindFirstFileW
_find.argtypes = (wintypes.LPCWSTR, ctypes.POINTER(wintypes.WIN32_FIND_DATAW))
_find.restype = wintypes.HANDLE
_find_close = _kernel.FindClose
_find_close.argtypes = (wintypes.HANDLE,)
_find_close.restype = wintypes.BOOL


def exact_name(path):
    """Check just one entry. A case-only rename may not advance the directory clock."""
    entry = wintypes.WIN32_FIND_DATAW()
    handle = _find(os.fspath(path), ctypes.byref(entry))
    if handle == wintypes.HANDLE(-1).value:
        return False
    try:
        return path.name == entry.cFileName
    finally:
        _find_close(handle)


def _update_sequence(handle):
    # NTFS may give several writes the same ChangeTime. A file's USN separates
    # those writes even if a program also restored LastWriteTime. Volumes
    # without a change journal still provide FILE_BASIC_INFO.
    record = ctypes.create_string_buffer(1024)
    size = wintypes.DWORD()
    if _control(handle, _READ_FILE_USN_DATA, None, 0, record, len(record), ctypes.byref(size), None):
        major = int.from_bytes(record[4:6], "little")
        offset = {2: 24, 3: 40}.get(major)
        if offset is not None and size.value >= offset + 8:
            return int.from_bytes(record[offset:offset + 8], "little")
    return 0


def file_revision(path, stat):
    """Windows stat().st_ctime is creation time, even after a same-size edit."""
    handle = _open(os.fspath(path), 0, _SHARE_READ_WRITE_DELETE, None,
                   _OPEN_EXISTING, _BACKUP_SEMANTICS, None)
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        info = _FileBasicInfo()
        if not _info(handle, _FILE_BASIC_INFO, ctypes.byref(info), ctypes.sizeof(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        changed = (info.ChangeTime - _UNIX_EPOCH) * 100
        sequence = _update_sequence(handle)
        identity = f"{stat.st_dev}:{stat.st_ino}:{sequence}" if sequence else stat.st_ino
        return changed, identity
    finally:
        _close(handle)
