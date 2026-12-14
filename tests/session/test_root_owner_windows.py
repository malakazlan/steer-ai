"""[V2.194] measured against real windows: the answer bracket's reads normalise every window to its
root owner before its process is taken. The fakes in `test_answer_bracket*.py` stand in for these
reads; this file checks, on this machine and on CI, the facts they encode:

- `GetWindowThreadProcessId` names the process that CREATED a window, so a child window or an
  owned popup created by another process reads as that other process (Microsoft Learn says
  "created"; the cross-process case is measured here);
- `GetAncestor(GA_ROOTOWNER)` of such a child or owned popup is the host's top-level window, and of
  a top-level unowned window is the window itself (the docs are silent on the second: measured);
- `GetAncestor` returns NULL for a handle that is not a window and for the desktop window, and
  `GetWindowThreadProcessId` returns 0 and leaves its out-variable unchanged on failure (docs;
  measured too).

The adapter below is a test stand-in over those calls, not the live reads (owed by 4c.5d): it lets
the pure `resolve_process` and `read_seen` run once over real handles."""

from __future__ import annotations

import ctypes
import os
import queue
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from ctypes import wintypes
from functools import cache
from typing import Any

import pytest

from steerai.session.hook_classifier import WM_LBUTTONDOWN, Seen, read_seen, resolve_process

pytestmark = pytest.mark.windows

GA_ROOTOWNER = 3
WS_POPUP = 0x8000_0000
WS_CHILD = 0x4000_0000
WS_EX_NOPARENTNOTIFY = 0x0000_0004
PM_REMOVE = 0x0001
ERROR_INVALID_WINDOW_HANDLE = 1400
NOT_A_WINDOW = 0x0BAD_0BAD
"""Not a window handle on any session we run on (checked with `IsWindow` before use)."""
SENTINEL = 0xDEAD_BEEF
WAIT_S = 20.0

_OTHER = r"""
import ctypes, os, sys
from ctypes import wintypes
u = ctypes.WinDLL("user32", use_last_error=True)
u.CreateWindowExW.argtypes = (wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p,
    ctypes.c_void_p, ctypes.c_void_p)
u.CreateWindowExW.restype = ctypes.c_void_p
u.DestroyWindow.argtypes = (ctypes.c_void_p,)
host = int(sys.argv[1])
child = u.CreateWindowExW(0x4, "STATIC", "", 0x40000000, 0, 0, 10, 10, host, None, None, None)
owned = u.CreateWindowExW(0x4, "STATIC", "", 0x80000000, 0, 0, 10, 10, host, None, None, None)
print(int(child or 0), int(owned or 0), os.getpid(), flush=True)
sys.stdin.read()
for w in (owned, child):
    if w:
        u.DestroyWindow(w)
"""
"""Another process: a child window of the host and a popup owned by it, both created there."""


@cache
def _user32() -> Any:  # Any: a ctypes DLL's functions are attributes typed at runtime
    u = ctypes.WinDLL("user32", use_last_error=True)
    u.CreateWindowExW.argtypes = (
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_void_p, ctypes.c_void_p,
    )  # fmt: skip
    u.CreateWindowExW.restype = ctypes.c_void_p
    u.DestroyWindow.argtypes = (ctypes.c_void_p,)
    u.DestroyWindow.restype = wintypes.BOOL
    u.GetAncestor.argtypes = (ctypes.c_void_p, wintypes.UINT)
    u.GetAncestor.restype = ctypes.c_void_p
    u.GetWindowThreadProcessId.argtypes = (ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD))
    u.GetWindowThreadProcessId.restype = wintypes.DWORD
    u.GetDesktopWindow.restype = ctypes.c_void_p
    u.IsWindow.argtypes = (ctypes.c_void_p,)
    u.IsWindow.restype = wintypes.BOOL
    u.PeekMessageW.argtypes = (
        ctypes.POINTER(wintypes.MSG),
        ctypes.c_void_p,
        wintypes.UINT,
        wintypes.UINT,
        wintypes.UINT,
    )
    u.PeekMessageW.restype = wintypes.BOOL
    u.TranslateMessage.argtypes = (ctypes.POINTER(wintypes.MSG),)
    u.DispatchMessageW.argtypes = (ctypes.POINTER(wintypes.MSG),)
    u.DispatchMessageW.restype = ctypes.c_ssize_t
    return u


def _window(style: int, parent: int | None = None) -> int:
    hwnd = _user32().CreateWindowExW(
        WS_EX_NOPARENTNOTIFY, "STATIC", "", style, 0, 0, 10, 10, parent, None, None, None
    )
    assert hwnd, f"CreateWindowExW failed: {ctypes.get_last_error()}"
    return int(hwnd)


def _root_owner(hwnd: int) -> int:
    return int(_user32().GetAncestor(hwnd, GA_ROOTOWNER) or 0)


def _pid(hwnd: int) -> tuple[int, int]:
    """(thread id returned, process id written into a variable preset to `SENTINEL`)."""
    pid = wintypes.DWORD(SENTINEL)
    thread = int(_user32().GetWindowThreadProcessId(hwnd, ctypes.byref(pid)))
    return thread, int(pid.value)


def _pump() -> None:
    """Our windows' thread answers messages sent across the attached queues while we wait."""
    msg = wintypes.MSG()
    while _user32().PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
        _user32().TranslateMessage(ctypes.byref(msg))
        _user32().DispatchMessageW(ctypes.byref(msg))


class _RealReads:
    """`WindowReads` over the real calls, for this test only (the live reads come with 4c.5d)."""

    def __init__(self, front: int, under: int) -> None:
        self._front = front
        self._under = under

    def foreground(self) -> int | None:
        return self._front

    def window_at(self, x: int, y: int) -> int | None:
        del x, y
        return self._under

    def top_window_at(self, x: int, y: int) -> int | None:
        del x, y
        return self._under

    def root_owner(self, window: int) -> int | None:
        return _root_owner(window) or None

    def process_of(self, window: int) -> int | None:
        thread, pid = _pid(window)
        return pid if thread else None


@pytest.fixture
def host() -> Iterator[int]:
    hwnd = _window(WS_POPUP)
    try:
        yield hwnd
    finally:
        _user32().DestroyWindow(hwnd)


@pytest.fixture
def other(host: int) -> Iterator[tuple[int, int, int]]:
    """(child, owned popup, the other process's id as it reports it), both windows created by
    another process (a venv's interpreter can be a launcher, so not `proc.pid`)."""
    proc = subprocess.Popen(  # noqa: S603 - our own interpreter and a fixed script, no shell
        [sys.executable, "-I", "-c", _OTHER, str(host)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    lines: queue.Queue[str] = queue.Queue()
    assert proc.stdout is not None
    stdout = proc.stdout
    threading.Thread(target=lambda: lines.put(stdout.readline()), daemon=True).start()
    deadline = time.monotonic() + WAIT_S
    line = ""
    while not line and time.monotonic() < deadline:
        _pump()
        try:
            line = lines.get(timeout=0.01)
        except queue.Empty:
            continue
    try:
        child, owned, pid = (int(v) for v in line.split())
        assert child, "the other process could not create its child window"
        assert owned, "the other process could not create its owned popup"
        yield child, owned, pid
    finally:
        assert proc.stdin is not None
        proc.stdin.close()
        while proc.poll() is None and time.monotonic() < deadline + WAIT_S:
            _pump()
            time.sleep(0.01)
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=WAIT_S)


def test_a_top_level_unowned_window_is_its_own_root_owner(host: int) -> None:
    """Measured (the docs do not say it)."""
    assert _root_owner(host) == host
    assert _pid(host)[1] == os.getpid()


def test_a_child_and_an_owned_popup_of_ours_have_our_window_as_root_owner(host: int) -> None:
    child, owned = _window(WS_CHILD, host), _window(WS_POPUP, host)
    try:
        assert _root_owner(child) == host
        assert _root_owner(owned) == host
    finally:
        _user32().DestroyWindow(owned)
        _user32().DestroyWindow(child)


def test_windows_another_process_created_read_as_it_but_root_to_our_window(
    host: int, other: tuple[int, int, int]
) -> None:
    """The fact behind [V2.194]: a window's process is its creator's, so only the root owner's
    process names the host application."""
    child, owned, other_pid = other
    assert other_pid != os.getpid()
    for window in (child, owned):
        assert _pid(window)[1] == other_pid, "the creating process, not the host's"
        assert _root_owner(window) == host
        assert _pid(_root_owner(window))[1] == os.getpid()


def test_the_pure_rule_over_real_handles_binds_and_reads_the_host(
    host: int, other: tuple[int, int, int]
) -> None:
    child, owned, _other_pid = other
    reads = _RealReads(front=owned, under=child)
    assert resolve_process(reads, child) == os.getpid()
    seen = read_seen(reads, message=WM_LBUTTONDOWN, pt=(0, 0), lag_ms=0)
    assert seen == Seen(None, os.getpid(), 0, os.getpid())
    assert read_seen(reads, message=None, pt=(0, 0), lag_ms=0) == Seen(os.getpid(), None, 0)


def test_a_failed_ancestor_read_is_null_and_a_failed_process_read_leaves_its_variable() -> None:
    """Microsoft Learn: GetAncestor returns NULL on failure and for the desktop window;
    GetWindowThreadProcessId returns 0 for an invalid handle and leaves the variable unchanged.
    Measured here as well, and the pure rule reads the NULL as unread."""
    assert not _user32().IsWindow(NOT_A_WINDOW)
    ctypes.set_last_error(0)
    assert _root_owner(NOT_A_WINDOW) == 0
    assert ctypes.get_last_error() == ERROR_INVALID_WINDOW_HANDLE
    assert _root_owner(int(_user32().GetDesktopWindow())) == 0
    assert _pid(NOT_A_WINDOW) == (0, SENTINEL)
    reads = _RealReads(front=NOT_A_WINDOW, under=NOT_A_WINDOW)
    assert resolve_process(reads, NOT_A_WINDOW) is None
    assert read_seen(reads, message=None, pt=(0, 0), lag_ms=0) == Seen(None, None, 0)
