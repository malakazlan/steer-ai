"""[V2.191] (1), measured before relied on: does `SHGetKnownFolderPath(FOLDERID_LocalAppData)`
ignore the process environment? A child process is started with LOCALAPPDATA, then USERPROFILE,
pointing at a temporary folder; nothing is created under the real profile.

Sources: learn.microsoft.com/windows/win32/api/shlobj_core/nf-shlobj_core-shgetknownfolderpath
(the signature; the caller frees the path with `CoTaskMemFree` "whether SHGetKnownFolderPath
succeeds or not"); learn.microsoft.com/windows/win32/shell/knownfolderid (FOLDERID_LocalAppData
{F1B32785-6FBA-4FCF-9D55-7B8E7F157091}, default path
`%LOCALAPPDATA% (%USERPROFILE%\\AppData\\Local)`);
learn.microsoft.com/windows/win32/api/shlobj_core/ne-shlobj_core-known_folder_flag
(KF_FLAG_DEFAULT_PATH 0x400: "retrieve the default path ... If this flag isn't set, then the
function retrieves the current, and possibly redirected, path").

Measured 2026-12-07 on this laptop: the call ignores LOCALAPPDATA but FOLLOWS USERPROFILE (the
`%USERPROFILE%` in the folder's registered path is expanded from the calling process's
environment) whenever `<USERPROFILE>\\AppData\\Local` exists; with KF_FLAG_DEFAULT_PATH it
returned the profile's folder in both cases. [V2.195] rules from this: the root is the flagged
read, and the start refuses unless the plain read and a set LOCALAPPDATA agree with it. This
module is the guard for that measured (not documented) fact, on every Windows run."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

READ = """
import ctypes, sys, uuid
from ctypes import wintypes
class GUID(ctypes.Structure):
    _fields_ = [("a", ctypes.c_ulong), ("b", ctypes.c_ushort), ("c", ctypes.c_ushort),
                ("d", ctypes.c_ubyte * 8)]
folder = GUID.from_buffer_copy(uuid.UUID("{F1B32785-6FBA-4FCF-9D55-7B8E7F157091}").bytes_le)
shell32, ole32 = ctypes.WinDLL("shell32"), ctypes.WinDLL("ole32")
call = shell32.SHGetKnownFolderPath
call.argtypes = [ctypes.POINTER(GUID), wintypes.DWORD, wintypes.HANDLE,
                 ctypes.POINTER(ctypes.c_void_p)]
call.restype = ctypes.c_long
out = ctypes.c_void_p()
result = call(ctypes.byref(folder), int(sys.argv[1]), None, ctypes.byref(out))
try:
    sys.stdout.write(ctypes.wstring_at(out.value) if result == 0 else f"error {result}")
finally:
    ole32.CoTaskMemFree(out)
"""
KF_FLAG_DEFAULT = 0
KF_FLAG_DEFAULT_PATH = 0x400


def _read(flags: int, **environment: str) -> str:
    env = {**os.environ, **environment}
    done = subprocess.run(  # noqa: S603 - this interpreter, a fixed script, no shell
        [sys.executable, "-I", "-c", READ, str(flags)],
        env=env,
        capture_output=True,
        check=True,
        timeout=60,
    )
    return done.stdout.decode()


@pytest.mark.windows
def test_the_known_folder_ignores_localappdata_but_follows_userprofile(tmp_path: Path) -> None:
    real = _read(KF_FLAG_DEFAULT)
    assert Path(real).is_absolute()
    assert _read(KF_FLAG_DEFAULT, LOCALAPPDATA=str(tmp_path)) == real
    fake_profile = tmp_path / "profile"
    (fake_profile / "AppData" / "Local").mkdir(parents=True)
    followed = _read(KF_FLAG_DEFAULT, USERPROFILE=str(fake_profile))
    assert followed == str(fake_profile / "AppData" / "Local")  # the environment moves it
    assert _read(KF_FLAG_DEFAULT_PATH, USERPROFILE=str(fake_profile)) == real
    assert _read(KF_FLAG_DEFAULT_PATH, LOCALAPPDATA=str(tmp_path)) == real


PRODUCT_READ = """
import sys
from steerai.loop2.ledger_start import default_root
root = default_root()
sys.stdout.write("refused" if root is None else str(root))
"""


def _product_root(**environment: str) -> str:
    done = subprocess.run(  # noqa: S603 - this interpreter, a fixed script, no shell
        [sys.executable, "-I", "-c", PRODUCT_READ],
        env={**os.environ, **environment},
        capture_output=True,
        check=True,
        timeout=60,
    )
    return done.stdout.decode()


@pytest.mark.windows
def test_the_products_reader_never_follows_the_environment(tmp_path: Path) -> None:
    """[V2.195]: with USERPROFILE and LOCALAPPDATA pointing elsewhere the product's own reader
    returns the real profile's folder or refuses, never the overridden one. Reads only."""
    real = Path(_read(KF_FLAG_DEFAULT_PATH)) / "steer" / "v2ledger"
    fake_profile = tmp_path / "profile"
    (fake_profile / "AppData" / "Local").mkdir(parents=True)
    overrides = [
        {"USERPROFILE": str(fake_profile)},
        {"LOCALAPPDATA": str(fake_profile / "AppData" / "Local")},
        {"USERPROFILE": str(fake_profile), "LOCALAPPDATA": str(fake_profile / "AppData" / "Local")},
    ]
    for environment in overrides:
        seen = _product_root(**environment)
        assert seen in {"refused", str(real)}, environment
        assert str(tmp_path) not in seen
    assert _product_root() in {"refused", str(real)}
