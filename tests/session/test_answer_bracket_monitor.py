"""The in-process monitor's answer bracket ([V2.181] (2), packet 4c.5 B10, C2, C4): `MonitorCore`
and `HookMonitor` open it with the target window's handle; the hook procedure reads the event's
window through an injected `WindowReads` only while a bracket is open, and stamps every event on
the monitor's own clock, the one the world passes (`Ports.clock`). Driven through a fake user32,
so no real hook is installed."""

from __future__ import annotations

import ctypes
from typing import Any

import pytest

from steerai.errors import ErrorCode, SteerError
from steerai.session.hook_classifier import (
    ASK_BRACKET_FAILED,
    LLKHF_UP,
    WM_LBUTTONDOWN,
    WM_MOUSEMOVE,
)
from steerai.session.monitor import (
    HC_ACTION,
    WH_KEYBOARD_LL,
    WH_MOUSE_LL,
    HookMonitor,
    MonitorCore,
)
from tests.session.test_hook_callback import FakeUser32, _key, _mouse, _patch

TARGET = 0x0001_0A2C
CONSOLE = 0x0002_0B3E


class Reads:
    """A fake edge: the foreground window and the root under any point, every read recorded."""

    def __init__(self, *, front: int | None = CONSOLE, under: int | None = CONSOLE) -> None:
        self.front = front
        self.under = under
        self.calls: list[str] = []

    def foreground(self) -> int | None:
        self.calls.append("foreground")
        return self.front

    def root_at(self, x: int, y: int) -> int | None:
        self.calls.append(f"root_at:{x},{y}")
        return self.under


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def _monitor(
    monkeypatch: pytest.MonkeyPatch, reads: Reads | None, clock: Clock, **kwargs: Any
) -> tuple[HookMonitor, FakeUser32]:
    user32 = FakeUser32()
    _patch(monkeypatch, user32)
    monitor = HookMonitor(monotonic=clock, window_reads=reads, tick=lambda: 0, **kwargs)
    monitor.start()
    return monitor, user32


def _press(user32: FakeUser32, *, up: bool = False) -> None:
    info = _key(flags=LLKHF_UP if up else 0, extra=0)
    info.vkCode = 0x0D  # Enter; the harness's sentinel is no virtual key, so never held
    user32.procs[WH_KEYBOARD_LL](HC_ACTION, 0x101 if up else 0x100, ctypes.addressof(info))


def _click(user32: FakeUser32, message: int = WM_LBUTTONDOWN) -> None:
    info = _mouse(flags=0, extra=0, pt=(40, 60))
    user32.procs[WH_MOUSE_LL](HC_ACTION, message, ctypes.addressof(info))


# ---- MonitorCore ------------------------------------------------------------------------------


def test_the_core_opens_the_bracket_with_its_target_and_reports_input_since_the_open() -> None:
    core = MonitorCore(started_at=100.0, per_hook=True, answer_bracket=True)
    assert core.input_since_answer() is None
    core.mark_ask_open(TARGET)
    core.on_keyboard(flags=0, extra=0, now=101.0, vk=0x0D, window=CONSOLE)
    core.mark_ask_closed()
    core.on_keyboard(flags=LLKHF_UP, extra=0, now=102.0, vk=0x0D)
    assert core.input_since_answer() is None
    assert core.last_user_input() == 100.0
    core.on_mouse(message=WM_LBUTTONDOWN, flags=0, extra=0, pt=(1, 1), now=103.0)
    assert core.input_since_answer() == "takeover"
    assert core.last_user_input() == 103.0


def test_a_v1_core_refuses_a_target_and_keeps_its_depth_bracket() -> None:
    core = MonitorCore(started_at=100.0)
    with pytest.raises(SteerError, match=ASK_BRACKET_FAILED):
        core.mark_ask_open(TARGET)
    core.mark_ask_open()
    core.on_keyboard(flags=0, extra=0, now=101.0)
    core.mark_ask_closed()
    assert core.last_user_input() == 100.0
    assert core.input_since_answer() is None


# ---- HookMonitor: the edge reads, only while a bracket is open --------------------------------


def test_a_key_while_the_target_is_in_front_is_read_at_the_edge_and_is_a_takeover(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reads, clock = Reads(front=TARGET), Clock()
    monitor, user32 = _monitor(monkeypatch, reads, clock, per_hook=True, probe_vk=0x0E,
                               answer_bracket=True)  # fmt: skip
    try:
        monitor.mark_ask_open(TARGET)
        clock.now = 104.0
        _press(user32)
        assert reads.calls == ["foreground"]
        assert monitor.input_since_answer() == "takeover"
        assert monitor.last_user_input() == 104.0
    finally:
        monitor.close()


def test_a_click_reads_the_root_under_its_own_point(monkeypatch: pytest.MonkeyPatch) -> None:
    reads, clock = Reads(under=TARGET), Clock()
    monitor, user32 = _monitor(monkeypatch, reads, clock, per_hook=True, probe_vk=0x0E,
                               answer_bracket=True)  # fmt: skip
    try:
        monitor.mark_ask_open(TARGET)
        _click(user32, WM_MOUSEMOVE)
        assert reads.calls == [], "a bare move reads nothing"
        _click(user32)
        assert reads.calls == ["root_at:40,60"]
        assert monitor.input_since_answer() == "takeover"
    finally:
        monitor.close()


def test_input_into_another_window_is_the_answer_and_the_close_stops_the_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reads, clock = Reads(), Clock()
    monitor, user32 = _monitor(monkeypatch, reads, clock, per_hook=True, probe_vk=0x0E,
                               answer_bracket=True)  # fmt: skip
    try:
        monitor.mark_ask_open(TARGET)
        _press(user32)
        _click(user32)
        monitor.mark_ask_closed()
        _press(user32, up=True)  # the answer key's own key-up
        assert monitor.input_since_answer() is None
        assert reads.calls == ["foreground", "root_at:40,60"]
        _press(user32)
        _click(user32)
        assert reads.calls == ["foreground", "root_at:40,60"], "no read with the bracket closed"
        assert monitor.input_since_answer() == "takeover"
    finally:
        monitor.close()


def test_without_window_reads_a_key_in_the_bracket_is_a_takeover(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fail closed until the ask-bracket probe supplies the real reads."""
    clock = Clock()
    monitor, user32 = _monitor(monkeypatch, None, clock, per_hook=True, probe_vk=0x0E,
                               answer_bracket=True)  # fmt: skip
    try:
        monitor.mark_ask_open(TARGET)
        _press(user32)
        assert monitor.input_since_answer() == "takeover"
    finally:
        monitor.close()


def test_a_v1_monitor_never_reads_a_window(monkeypatch: pytest.MonkeyPatch) -> None:
    reads, clock = Reads(), Clock()
    monitor, user32 = _monitor(monkeypatch, reads, clock)
    try:
        monitor.mark_ask_open()
        _press(user32)
        _click(user32)
        monitor.mark_ask_closed()
        _press(user32)
        assert reads.calls == []
        with pytest.raises(SteerError, match=ASK_BRACKET_FAILED):
            monitor.mark_ask_open(TARGET)
    finally:
        monitor.close()


def test_the_bracket_survives_no_restart_a_start_begins_with_none_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reads, clock = Reads(front=TARGET), Clock()
    monitor, user32 = _monitor(monkeypatch, reads, clock, per_hook=True, probe_vk=0x0E,
                               answer_bracket=True)  # fmt: skip
    monitor.mark_ask_open(TARGET)
    monitor.close()
    _patch(monkeypatch, user32)
    monitor.start()
    try:
        _press(user32)
        assert reads.calls == []
        assert monitor.input_since_answer() is None
        monitor.mark_ask_open(TARGET)  # a new core: not refused as a second open
    finally:
        monitor.close()


# ---- C4: the stamps are on the world's clock ------------------------------------------------


def test_every_stamp_is_the_clock_the_monitor_was_given(monkeypatch: pytest.MonkeyPatch) -> None:
    """Packet invariant 10 for the in-process monitor: the procedure stamps each event with the
    clock passed as `monotonic` (the world passes `Ports.clock`), at callback entry. The bracket
    itself has no instants: it is ordered by the events, so it has no clock to differ."""
    reads, clock = Reads(), Clock()
    monitor, user32 = _monitor(monkeypatch, reads, clock, per_hook=True, probe_vk=0x0E,
                               answer_bracket=True)  # fmt: skip
    try:
        clock.now = 250.5
        _press(user32)
        assert monitor.last_user_input() == 250.5
        clock.now = 251.25
        _click(user32)
        assert monitor.last_user_input() == 251.25
    finally:
        monitor.close()


# ---- [V2.190] (3): a failed mark is typed; the close tolerates a failed or missing open --------


@pytest.mark.parametrize("target", [0, -1, 1 << 64])
def test_a_bad_handle_is_a_typed_refusal_and_the_close_after_it_does_nothing(
    monkeypatch: pytest.MonkeyPatch, target: int
) -> None:
    reads, clock = Reads(), Clock()
    monitor, user32 = _monitor(monkeypatch, reads, clock, per_hook=True, probe_vk=0x0E,
                               answer_bracket=True)  # fmt: skip
    try:
        with pytest.raises(SteerError, match=ASK_BRACKET_FAILED) as info:
            monitor.mark_ask_open(target)
        assert info.value.code is ErrorCode.GATE_BLOCKED
        assert info.value.message == ASK_BRACKET_FAILED
        monitor.mark_ask_closed()
        monitor.mark_ask_closed()
        _press(user32)
        assert reads.calls == [], "no bracket opened"
    finally:
        monitor.close()


def test_a_second_open_is_a_typed_refusal_and_keeps_the_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reads, clock = Reads(front=TARGET), Clock()
    monitor, user32 = _monitor(monkeypatch, reads, clock, per_hook=True, probe_vk=0x0E,
                               answer_bracket=True)  # fmt: skip
    try:
        monitor.mark_ask_open(TARGET)
        with pytest.raises(SteerError, match=ASK_BRACKET_FAILED):
            monitor.mark_ask_open(CONSOLE)
        _press(user32)
        assert monitor.input_since_answer() == "takeover", "still bound to the first target"
    finally:
        monitor.close()


def test_a_monitor_whose_hook_thread_is_not_running_refuses_a_bracket_typed() -> None:
    """No hook can see the answer: the open is refused before anything is shown."""
    monitor = HookMonitor(answer_bracket=True)
    with pytest.raises(SteerError, match=ASK_BRACKET_FAILED):
        monitor.mark_ask_open(TARGET)
    monitor.mark_ask_closed()  # the console's finally: never raises
    monitor.mark_ask_open()  # v1's depth bracket needs no thread, as on main
    monitor.mark_ask_closed()
