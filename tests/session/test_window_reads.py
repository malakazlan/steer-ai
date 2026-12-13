"""4c.5d D1, [V2.193], [V2.194]: the live window reads, over a fake user32 (the real calls are
`test_window_reads_windows.py`). Each read fails closed to None; the process-id output is zeroed
before the call and a thread id of 0 is unread; the root owner must be a child of the desktop
window (a message-only window never binds); the helper's DPI context is Per-Monitor-V2."""

from __future__ import annotations

import ctypes
from typing import Any

import pytest

from steerai.session.hook_classifier import WM_LBUTTONDOWN, Seen, read_seen, resolve_process
from steerai.session.window_reads import (
    DPI_PER_MONITOR_V2,
    GA_PARENT,
    GA_ROOTOWNER,
    Win32WindowReads,
    per_monitor_v2,
)

DESKTOP = 0x10010
MESSAGE_ROOT = 0x10012
TARGET = 0x3606
CHILD = 0x3707
MESSAGE_ONLY = 0x5A00
SENTINEL = 0xDEAD_BEEF


class FakeUser32:
    """The five calls, with the window tree of the measured probe (prd1 evidence)."""

    def __init__(self) -> None:
        self.front: int | None = TARGET
        self.under: int | None = CHILD
        self.ancestors = {
            (TARGET, GA_ROOTOWNER): TARGET,
            (TARGET, GA_PARENT): DESKTOP,
            (CHILD, GA_ROOTOWNER): TARGET,
            (MESSAGE_ONLY, GA_ROOTOWNER): MESSAGE_ONLY,
            (MESSAGE_ONLY, GA_PARENT): MESSAGE_ROOT,
        }
        self.creators = {TARGET: (77, 4321), CHILD: (78, 9999), MESSAGE_ONLY: (79, 4321)}
        self.points: list[tuple[int, int]] = []
        self.pid_seen: list[int] = []
        self.thread_but_no_write = False
        self.write_on_failure = False
        self.desktop = DESKTOP

    def GetForegroundWindow(self) -> int | None:  # noqa: N802 - user32's name
        return self.front

    def WindowFromPoint(self, point: Any) -> int | None:  # noqa: N802 - user32's name
        self.points.append((point.x, point.y))
        return self.under

    def GetAncestor(self, window: int, flag: int) -> int | None:  # noqa: N802 - user32's name
        return self.ancestors.get((window, flag))

    def GetDesktopWindow(self) -> int:  # noqa: N802 - user32's name
        return self.desktop

    def GetWindowThreadProcessId(self, window: int, out: Any) -> int:  # noqa: N802 - user32's name
        self.pid_seen.append(int(out._obj.value))
        thread, pid = self.creators.get(window, (0, 0))
        if (thread or self.write_on_failure) and not self.thread_but_no_write:
            out._obj.value = pid
        return thread


def _reads(fake: FakeUser32 | None = None) -> tuple[Win32WindowReads, FakeUser32]:
    u = FakeUser32() if fake is None else fake
    return Win32WindowReads(u), u


def test_the_foreground_and_the_window_under_a_point_are_read() -> None:
    reads, u = _reads()
    assert reads.foreground() == TARGET
    assert reads.window_at(40, -60) == CHILD
    assert u.points == [(40, -60)]


@pytest.mark.parametrize("empty", [None, 0])
def test_a_null_foreground_or_point_read_is_none(empty: int | None) -> None:
    reads, u = _reads()
    u.front = u.under = empty
    assert reads.foreground() is None
    assert reads.window_at(1, 1) is None


def test_the_root_owner_of_a_child_is_its_top_level_window() -> None:
    reads, _u = _reads()
    assert reads.root_owner(CHILD) == TARGET
    assert reads.root_owner(TARGET) == TARGET


def test_a_failed_ancestor_read_is_none() -> None:
    reads, _u = _reads()
    assert reads.root_owner(0x0BAD) is None


def test_a_message_only_window_is_never_a_root_owner() -> None:
    """Principal's note on #573, measured: GA_ROOTOWNER of a message-only window is itself."""
    reads, _u = _reads()
    assert reads.root_owner(MESSAGE_ONLY) is None
    assert resolve_process(reads, MESSAGE_ONLY) is None


def test_a_root_owner_whose_parent_read_fails_is_none() -> None:
    reads, u = _reads()
    del u.ancestors[(TARGET, GA_PARENT)]
    assert reads.root_owner(CHILD) is None


def test_an_unread_desktop_window_refuses_every_root_owner() -> None:
    reads, u = _reads()
    u.desktop = 0
    del u.ancestors[(TARGET, GA_PARENT)]
    assert reads.root_owner(CHILD) is None


def test_the_process_read_zeroes_its_output_first() -> None:
    reads, u = _reads()
    assert reads.process_of(TARGET) == 4321
    assert u.pid_seen == [0]


def test_a_thread_id_of_zero_is_unread_whatever_the_variable_holds() -> None:
    """[V2.194] and the principal's note on #573: the call leaves the variable unchanged on
    failure, so only the thread id says whether it was written."""
    reads, u = _reads()
    u.creators[0x0BAD] = (0, SENTINEL)
    u.write_on_failure = True  # even a variable written on failure is never trusted alone
    assert reads.process_of(0x0BAD) is None


def test_a_zero_process_id_with_a_thread_is_unread() -> None:
    reads, u = _reads()
    u.thread_but_no_write = True
    assert reads.process_of(TARGET) is None


def test_the_rule_over_the_live_reads_binds_the_root_owners_process() -> None:
    """R7, `test_live_reads_take_the_root_owners_process`: the child was created by another
    process (9999); the bracket binds and reads the root owner's (4321)."""
    reads, _u = _reads()
    assert resolve_process(reads, CHILD) == 4321
    seen = read_seen(reads, message=WM_LBUTTONDOWN, pt=(5, 5), lag_ms=0)
    assert seen == Seen(None, 4321, 0)


def test_a_failed_ancestor_read_is_a_takeover() -> None:
    """R7: an event whose window has no readable root owner carries an unread process."""
    reads, u = _reads()
    u.under = 0x0BAD
    assert read_seen(reads, message=WM_LBUTTONDOWN, pt=(5, 5), lag_ms=0) == Seen(None, None, 0)


class FakeDpi:
    def __init__(self, *, sets: bool, current: int) -> None:
        self.sets = sets
        self.current = current
        self.asked: list[int | None] = []

    def SetProcessDpiAwarenessContext(self, value: Any) -> bool:  # noqa: N802 - user32's name
        self.asked.append(value.value)
        return self.sets

    def GetThreadDpiAwarenessContext(self) -> int:  # noqa: N802 - user32's name
        return self.current

    def AreDpiAwarenessContextsEqual(self, a: Any, b: Any) -> bool:  # noqa: N802 - user32's name
        return bool(a.value == b.value)


def test_the_dpi_context_is_set_to_per_monitor_v2() -> None:
    fake = FakeDpi(sets=True, current=0)
    assert per_monitor_v2(fake)
    assert fake.asked == [ctypes.c_void_p(DPI_PER_MONITOR_V2).value]


def test_a_refused_set_is_true_only_when_per_monitor_v2_is_already_in_force() -> None:
    assert per_monitor_v2(FakeDpi(sets=False, current=ctypes.c_void_p(-4).value or 0))
    assert not per_monitor_v2(FakeDpi(sets=False, current=ctypes.c_void_p(-2).value or 0))
