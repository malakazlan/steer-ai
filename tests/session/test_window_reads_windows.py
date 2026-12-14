"""4c.5d D1 against the real calls: `Win32WindowReads` and `per_monitor_v2` over user32, on our own
windows only (no input is sent; the user's windows are only read through the foreground handle).

Measured here, as the docs do not state them: a message-only window is its own root owner and its
parent is not the desktop window (so the reads refuse it); a fresh interpreter starts DPI unaware
and the set to Per-Monitor-V2 succeeds once, a second set failing with ERROR_ACCESS_DENIED while
`per_monitor_v2` still reports True."""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from ctypes import wintypes

import pytest

from steerai.session.hook_classifier import resolve_process
from steerai.session.window_reads import GA_ROOTOWNER, Win32WindowReads, load_user32
from tests.session.test_root_owner_windows import (
    WS_CHILD,
    WS_POPUP,
    _user32,
    _window,
    host,  # noqa: F401 - a fixture, used by name
    other,  # noqa: F401 - a fixture, used by name
)

pytestmark = pytest.mark.windows

HWND_MESSAGE = -3


@pytest.fixture
def message_only() -> Iterator[int]:
    u = _user32()
    hwnd = u.CreateWindowExW(0, "STATIC", "", 0, 0, 0, 0, 0, ctypes.c_void_p(HWND_MESSAGE),
                             None, None, None)  # fmt: skip
    assert hwnd, f"CreateWindowExW failed: {ctypes.get_last_error()}"
    try:
        yield int(hwnd)
    finally:
        u.DestroyWindow(hwnd)


def test_a_message_only_window_is_its_own_root_owner_and_is_refused(message_only: int) -> None:
    raw = load_user32()
    assert int(raw.GetAncestor(message_only, GA_ROOTOWNER) or 0) == message_only  # measured
    reads = Win32WindowReads(raw)
    assert reads.root_owner(message_only) is None
    assert resolve_process(reads, message_only) is None


def test_the_live_reads_take_the_root_owners_process(
    host: int,  # noqa: F811 - the fixture
    other: tuple[int, int, int],  # noqa: F811 - the fixture
) -> None:
    """R7 on real windows: windows another process created, under our host window, read as the
    host's process through the live reads."""
    child, owned, other_pid = other
    reads = Win32WindowReads(load_user32())
    for window in (child, owned):
        assert reads.process_of(window) == other_pid
        assert reads.root_owner(window) == host
        assert resolve_process(reads, window) == os.getpid()


def test_our_own_child_and_popup_root_to_our_window(host: int) -> None:  # noqa: F811
    child, owned = _window(WS_CHILD, host), _window(WS_POPUP, host)
    reads = Win32WindowReads(load_user32())
    try:
        assert reads.root_owner(child) == host
        assert reads.root_owner(owned) == host
        assert reads.root_owner(host) == host
    finally:
        _user32().DestroyWindow(owned)
        _user32().DestroyWindow(child)


def test_a_handle_that_is_no_window_reads_none() -> None:
    reads = Win32WindowReads(load_user32())
    assert reads.root_owner(0x0BAD_0BAD) is None
    assert reads.process_of(0x0BAD_0BAD) is None


def test_the_foreground_read_names_a_window_or_none() -> None:
    """Read only: whatever is in front (possibly the person's window) is never touched."""
    front = Win32WindowReads(load_user32()).foreground()
    assert front is None or (type(front) is int and front > 0)


def test_the_window_under_a_point_far_off_screen_is_none() -> None:
    assert Win32WindowReads(load_user32()).window_at(-(1 << 30), -(1 << 30)) is None


def test_the_second_read_far_off_screen_is_none() -> None:
    """[V2.227]: `ChildWindowFromPointEx` returns NULL for a point outside the parent (Microsoft
    Learn); a point far outside the desktop window is one, read through the real declarations."""
    assert Win32WindowReads(load_user32()).top_window_at(-(1 << 30), -(1 << 30)) is None


_DPI = r"""
import ctypes
from steerai.session.window_reads import load_user32, per_monitor_v2
u = load_user32()
u.GetAwarenessFromDpiAwarenessContext.argtypes = (ctypes.c_void_p,)
u.GetAwarenessFromDpiAwarenessContext.restype = ctypes.c_int
before = u.GetAwarenessFromDpiAwarenessContext(u.GetThreadDpiAwarenessContext())
first = per_monitor_v2(u)
again_set = u.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
err = ctypes.get_last_error()
second = per_monitor_v2(u)
after = u.GetAwarenessFromDpiAwarenessContext(u.GetThreadDpiAwarenessContext())
print(before, int(first), int(again_set), err, int(second), after)
"""


def test_a_fresh_interpreter_becomes_per_monitor_v2_once() -> None:
    """Measured: the helper's interpreter starts unaware (0); the set succeeds; a repeat set
    fails ERROR_ACCESS_DENIED (5), and the context in force is per-monitor aware (2)."""
    done = subprocess.run(  # noqa: S603 - our own interpreter and a fixed script, no shell
        [sys.executable, "-c", _DPI], capture_output=True, text=True, check=True, timeout=60
    )
    before, first, again_set, err, second, after = (int(v) for v in done.stdout.split())
    assert (before, first, again_set, err, second, after) == (0, 1, 0, 5, 1, 2)


def test_the_declared_signatures_take_pointer_width_handles() -> None:
    raw = load_user32()
    assert raw.GetAncestor.argtypes[0] is ctypes.c_void_p
    assert raw.GetWindowThreadProcessId.restype is wintypes.DWORD


def test_a_real_helper_is_dpi_aware_and_acknowledges_an_open_within_two_heartbeats() -> None:
    """[V2.198] Q11 and AB-14 on a real helper: it starts (its Per-Monitor-V2 step passed, else
    it would fail with ERROR_DPI before ready) and its loop publishes the open's count in
    `bracket_input` within two heartbeats. No input is sent."""
    from steerai.session.helper_launch import (  # noqa: PLC0415 - Windows only
        HelperProcess,
        WindowsLaunch,
        this_interpreter,
    )
    from steerai.session.hook_layout import (  # noqa: PLC0415 - this test only
        STATE_READY,
        pack_ask_bracket,
        unpack_bracket_input,
    )
    from tests.session.test_helper_process import (  # noqa: PLC0415
        _MOD_ALT,
        _MOD_CTRL,
        _MOD_SHIFT,
        _run_tag,
    )

    interpreter, launcher = this_interpreter()
    helper = HelperProcess(
        WindowsLaunch(),
        interpreter=interpreter,
        launcher=launcher,
        system_root=os.environ["SYSTEMROOT"],
        run_tag=_run_tag(),
        probe_vk=0x0E,
        kill_mods=_MOD_CTRL | _MOD_ALT | _MOD_SHIFT,
        kill_vk=0x7B,  # F12: a chord nobody here holds
        hook_timeout_ms=1000,
    )
    helper.start()
    try:
        assert helper.status.get("state") == STATE_READY
        heartbeat_s = helper.config.get("heartbeat_ms") / 1000
        helper.config.set("ask_bracket", pack_ask_bracket(1, os.getpid()))
        started = time.monotonic()
        while unpack_bracket_input(helper.status.get("bracket_input"))[0] != 1:
            assert time.monotonic() - started < 2 * heartbeat_s, "no acknowledgement"
            time.sleep(0.005)
        helper.config.set("ask_bracket", pack_ask_bracket(2, os.getpid()))
    finally:
        helper.close()
