"""The user's local application data folder as the shell's known-folder call reads it
(`SHGetKnownFolderPath`, shell32.dll), for the v2 ledger's root ([V2.195]).

`SHGetKnownFolderPath(rfid, dwFlags, hToken, ppszPath)` returns an HRESULT; with `hToken`
NULL it reads the current user's folder; "The calling process is responsible for freeing
this resource once it is no longer needed by calling CoTaskMemFree, whether
SHGetKnownFolderPath succeeds or not"
(learn.microsoft.com/windows/win32/api/shlobj_core/nf-shlobj_core-shgetknownfolderpath).
FOLDERID_LocalAppData is {F1B32785-6FBA-4FCF-9D55-7B8E7F157091}, default path
`%LOCALAPPDATA% (%USERPROFILE%\\AppData\\Local)`
(learn.microsoft.com/windows/win32/shell/knownfolderid). KF_FLAG_DEFAULT_PATH (0x400)
"retrieve[s] the default path for a known folder. If this flag isn't set, then the function
retrieves the current, and possibly redirected, path of the folder"
(learn.microsoft.com/windows/win32/api/shlobj_core/ne-shlobj_core-known_folder_flag).

That the flagged read ignores the process's environment is MEASURED here, not documented: on
the laptop (2026-12-07) the call with no flag ignored LOCALAPPDATA but followed USERPROFILE,
and the flagged call ignored both (tests/loop2/test_known_folder_probe.py, windows-marked, the
guard). Off Windows, or on any failure, the read is None: the caller refuses.
"""

from __future__ import annotations

import ctypes
import sys
import uuid
from pathlib import Path
from typing import Final

KF_FLAG_DEFAULT: Final = 0x0
KF_FLAG_DEFAULT_PATH: Final = 0x400
FOLDERID_LOCAL_APP_DATA: Final = uuid.UUID("{F1B32785-6FBA-4FCF-9D55-7B8E7F157091}")


class _GUID(ctypes.Structure):
    _fields_ = (
        ("data1", ctypes.c_ulong),
        ("data2", ctypes.c_ushort),
        ("data3", ctypes.c_ushort),
        ("data4", ctypes.c_ubyte * 8),
    )


def local_app_data(flags: int) -> Path | None:
    """The folder read with `flags`; None off Windows, on a failed call or a relative path."""
    if sys.platform != "win32":
        return None
    from ctypes import wintypes  # noqa: PLC0415 - Windows only

    shell32 = ctypes.WinDLL("shell32")
    ole32 = ctypes.WinDLL("ole32")
    call = shell32.SHGetKnownFolderPath
    call.argtypes = (
        ctypes.POINTER(_GUID),
        wintypes.DWORD,
        wintypes.HANDLE,
        ctypes.POINTER(ctypes.c_void_p),
    )
    call.restype = ctypes.c_long
    ole32.CoTaskMemFree.argtypes = (ctypes.c_void_p,)
    ole32.CoTaskMemFree.restype = None
    folder = _GUID.from_buffer_copy(FOLDERID_LOCAL_APP_DATA.bytes_le)
    out = ctypes.c_void_p()
    try:
        result = call(ctypes.byref(folder), flags, None, ctypes.byref(out))
        text = ctypes.wstring_at(out.value) if result == 0 and out.value else None
    finally:
        ole32.CoTaskMemFree(out)  # freed whether the call succeeded or not (the docs)
    if text is None:
        return None
    path = Path(text)
    return path if path.is_absolute() else None
