"""The in-process monitor's answer bracket ([V2.193], packet 4c.5 B10, C2, C4): `HookMonitor`
resolves the target window to its process through an injected `WindowReads` and opens the
bracket on its core; the hook procedure reads each event's processes through the same reads only
while a bracket is open, and stamps every event on the monitor's own clock, the one the world
passes (`Ports.clock`). A monitor that cannot vouch for the input since the answer raises the
typed error. Driven through a fake user32, so no real hook is installed."""

from __future__ import annotations

import ctypes
from typing import Any

import pytest

from steerai.errors import ErrorCode, SteerError
from steerai.session.hook_classifier import (
    ASK_BRACKET_FAILED,
    BRACKET_LAG_MS,
    LLKHF_UP,
    WM_LBUTTONDOWN,
    WM_MOUSEMOVE,
    WM_MOUSEWHEEL,
)
from steerai.session.monitor import (
    HC_ACTION,
    WH_KEYBOARD_LL,
    WH_MOUSE_LL,
    HookMonitor,
    MonitorCore,
)
from tests.session.test_hook_callback import TIME_SENTINEL, FakeUser32, _key, _mouse, _patch

TARGET = 0x0001_0A2C
"""The bound target window."""
TARGET_POPUP = 0x0001_0D00
CONSOLE = 0x0002_0B3E
TARGET_PROCESS = 4321
CONSOLE_PROCESS = 999
HOSTED = 0x0001_0E00
"""A child window of the target hosting content another process created."""
HOSTED_PROCESS = 7777
OWNERS = {TARGET: TARGET_PROCESS, TARGET_POPUP: TARGET_PROCESS, CONSOLE: CONSOLE_PROCESS,
          HOSTED: HOSTED_PROCESS}  # fmt: skip
"""The process that created each window."""
ROOTS = {TARGET_POPUP: TARGET, HOSTED: TARGET}
"""Each window's root owner; a window not listed is its own ([V2.194])."""


class Reads:
    """A fake edge: the foreground window, the window under any point, a process map; every read
    recorded."""

    def __init__(self, *, front: int | None = CONSOLE, under: int | None = CONSOLE) -> None:
        self.front = front
        self.under = under
        self.raises = False
        self.calls: list[str] = []

    def foreground(self) -> int | None:
        self.calls.append("foreground")
        if self.raises:
            raise OSError(5, "access denied")
        return self.front

    def window_at(self, x: int, y: int) -> int | None:
        self.calls.append(f"window_at:{x},{y}")
        return self.under

    def top_window_at(self, x: int, y: int) -> int | None:
        self.calls.append(f"top_window_at:{x},{y}")
        return self.under

    def root_owner(self, window: int) -> int | None:
        self.calls.append("root_owner")
        return ROOTS.get(window, window)

    def process_of(self, window: int) -> int | None:
        self.calls.append("process_of")
        return OWNERS.get(window)


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def _monitor(
    monkeypatch: pytest.MonkeyPatch,
    reads: Reads | None,
    clock: Clock,
    *,
    tick: int = TIME_SENTINEL,
    bracket: bool = True,
) -> tuple[HookMonitor, FakeUser32]:
    user32 = FakeUser32()
    _patch(monkeypatch, user32)
    kwargs: dict[str, Any] = (
        {"per_hook": True, "probe_vk": 0x0E, "answer_bracket": True} if bracket else {}
    )
    monitor = HookMonitor(monotonic=clock, window_reads=reads, tick=lambda: tick, **kwargs)
    monitor.start()
    return monitor, user32


def _press(user32: FakeUser32, *, up: bool = False) -> None:
    info = _key(flags=LLKHF_UP if up else 0, extra=0)
    info.vkCode = 0x0D  # Enter; the harness's sentinel is no virtual key, so never held
    user32.procs[WH_KEYBOARD_LL](HC_ACTION, 0x101 if up else 0x100, ctypes.addressof(info))


def _click(user32: FakeUser32, message: int = WM_LBUTTONDOWN) -> None:
    info = _mouse(flags=0, extra=0, pt=(40, 60))
    user32.procs[WH_MOUSE_LL](HC_ACTION, message, ctypes.addressof(info))


def _refused(call: Any, *args: object) -> None:
    with pytest.raises(SteerError, match=ASK_BRACKET_FAILED) as info:
        call(*args)
    assert info.value.code is ErrorCode.GATE_BLOCKED
    assert info.value.message == ASK_BRACKET_FAILED


# ---- MonitorCore ------------------------------------------------------------------------------


def test_the_core_opens_the_bracket_on_a_process_and_reports_input_since_the_open() -> None:
    core = MonitorCore(started_at=100.0, per_hook=True, answer_bracket=True)
    _refused(core.input_since_answer)  # [V2.193] (2): no bracket opened: it cannot vouch
    core.open_bracket(TARGET_PROCESS)
    core.on_keyboard(flags=0, extra=0, now=101.0, vk=0x0D)  # unread: no reads given
    core.mark_ask_closed()
    assert core.input_since_answer() == "takeover"


def test_a_v1_core_refuses_a_bracket_typed_and_keeps_its_depth_bracket() -> None:
    core = MonitorCore(started_at=100.0)
    _refused(core.open_bracket, TARGET_PROCESS)
    core.mark_ask_open()
    core.on_keyboard(flags=0, extra=0, now=101.0)
    core.mark_ask_closed()
    assert core.last_user_input() == 100.0


def test_a_bracket_mode_core_refuses_the_depth_bracket_typed() -> None:
    """[V2.193] (5) AB-10: the depth bracket would swallow input after an answer's close."""
    core = MonitorCore(started_at=100.0, per_hook=True, answer_bracket=True)
    _refused(core.mark_ask_open)


# ---- HookMonitor: the open ------------------------------------------------------------------


def test_the_open_resolves_the_target_to_its_process(monkeypatch: pytest.MonkeyPatch) -> None:
    reads, clock = Reads(front=TARGET_POPUP), Clock()
    monitor, user32 = _monitor(monkeypatch, reads, clock)
    try:
        monitor.mark_ask_open(TARGET)
        assert reads.calls == ["root_owner", "process_of"]
        _press(user32)  # the target's own popup is in front: the same application
        assert monitor.input_since_answer() == "takeover"
    finally:
        monitor.close()


def test_the_open_and_the_procedure_normalise_to_the_root_owner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """[V2.194]: a bound child that another process created binds the host's process, so a key
    while the host's top-level window is in front (the foreground is always top-level) is a key
    to the target; bound by the child's own process, every such key was missed."""
    reads, clock = Reads(front=CONSOLE, under=CONSOLE), Clock()
    monitor, user32 = _monitor(monkeypatch, reads, clock)
    try:
        monitor.mark_ask_open(HOSTED)
        _press(user32)
        assert monitor.input_since_answer() is None, "a key at the console is the answer"
        reads.front = TARGET
        _press(user32)
        assert monitor.input_since_answer() == "takeover"
    finally:
        monitor.close()


@pytest.mark.parametrize("target", [0, -1, 1 << 64, True, 1.5, 0x0009_9999])
def test_a_target_that_is_no_window_or_has_no_process_is_refused_typed(
    monkeypatch: pytest.MonkeyPatch, target: Any
) -> None:
    """[V2.193], AB-07, item 9: a bool, a float, zero, too wide, or an unknown window."""
    reads, clock = Reads(), Clock()
    monitor, user32 = _monitor(monkeypatch, reads, clock)
    try:
        _refused(monitor.mark_ask_open, target)
        monitor.mark_ask_closed()  # the console's finally: never raises
        _press(user32)
        assert not any(c == "foreground" for c in reads.calls), "no bracket opened"
    finally:
        monitor.close()


def test_with_no_reads_no_bracket_can_open(monkeypatch: pytest.MonkeyPatch) -> None:
    """[V2.193]: the target cannot be resolved without the reads (they come with 4c.5d)."""
    monitor, _user32 = _monitor(monkeypatch, None, Clock())
    try:
        _refused(monitor.mark_ask_open, TARGET)
    finally:
        monitor.close()


def test_a_second_open_is_refused_typed_and_keeps_the_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reads, clock = Reads(front=TARGET), Clock()
    monitor, user32 = _monitor(monkeypatch, reads, clock)
    try:
        monitor.mark_ask_open(TARGET)
        _refused(monitor.mark_ask_open, CONSOLE)
        _press(user32)
        assert monitor.input_since_answer() == "takeover", "still bound to the first target"
    finally:
        monitor.close()


def test_the_bracket_mode_refuses_an_open_without_a_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """[V2.193] (5) AB-10, measured by the tester: a depth bracket opened after an answer's close
    counted a click on the target as the answer."""
    monitor, _user32 = _monitor(monkeypatch, Reads(), Clock())
    try:
        _refused(monitor.mark_ask_open)
    finally:
        monitor.close()


def test_a_monitor_whose_hook_thread_is_not_running_refuses_a_bracket_typed() -> None:
    """No hook can see the answer: the open is refused before anything is shown."""
    monitor = HookMonitor(answer_bracket=True, per_hook=True, probe_vk=0x0E,
                          window_reads=Reads())  # fmt: skip
    _refused(monitor.mark_ask_open, TARGET)
    monitor.mark_ask_closed()  # the console's finally: never raises
    _refused(monitor.input_since_answer)


def test_the_bracket_needs_the_per_hook_monitor() -> None:
    with pytest.raises(ValueError, match="per-hook"):
        HookMonitor(answer_bracket=True)


def test_a_v1_monitor_never_reads_a_window_and_refuses_a_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reads, clock = Reads(), Clock()
    monitor, user32 = _monitor(monkeypatch, reads, clock, bracket=False)
    try:
        monitor.mark_ask_open()
        _press(user32)
        _click(user32)
        monitor.mark_ask_closed()
        _press(user32)
        assert reads.calls == []
        _refused(monitor.mark_ask_open, TARGET)
    finally:
        monitor.close()


# ---- HookMonitor: the procedure's reads ---------------------------------------------------------


def test_a_click_reads_the_process_under_its_own_point(monkeypatch: pytest.MonkeyPatch) -> None:
    reads, clock = Reads(under=TARGET_POPUP), Clock()
    monitor, user32 = _monitor(monkeypatch, reads, clock)
    try:
        monitor.mark_ask_open(TARGET)
        reads.calls.clear()
        _click(user32, WM_MOUSEMOVE)
        assert reads.calls == [], "a bare move reads nothing"
        _click(user32)
        assert reads.calls == [
            "window_at:40,60", "root_owner", "process_of",
            "top_window_at:40,60", "root_owner", "process_of",
        ]  # fmt: skip
        assert monitor.input_since_answer() == "takeover"
    finally:
        monitor.close()


def test_a_wheel_with_the_target_in_front_is_a_takeover(monkeypatch: pytest.MonkeyPatch) -> None:
    """[V2.193] AB-12: the pointer over the console, the target in front."""
    reads, clock = Reads(front=TARGET, under=CONSOLE), Clock()
    monitor, user32 = _monitor(monkeypatch, reads, clock)
    try:
        monitor.mark_ask_open(TARGET)
        _click(user32, WM_MOUSEWHEEL)
        assert monitor.input_since_answer() == "takeover"
    finally:
        monitor.close()


def test_input_into_another_application_is_the_answer_and_the_close_stops_the_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reads, clock = Reads(), Clock()
    monitor, user32 = _monitor(monkeypatch, reads, clock)
    try:
        monitor.mark_ask_open(TARGET)
        _press(user32)
        _click(user32)
        monitor.mark_ask_closed()
        _press(user32, up=True)  # the answer key's own key-up
        assert monitor.input_since_answer() is None
        reads.calls.clear()
        _press(user32)
        _click(user32)
        assert reads.calls == [], "no read with the bracket closed"
        assert monitor.input_since_answer() == "takeover"
    finally:
        monitor.close()


def test_a_raising_read_is_unread_and_never_a_callback_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """[V2.193] AB-08: before, a raising read left the event unclassified."""
    reads, clock = Reads(), Clock()
    monitor, user32 = _monitor(monkeypatch, reads, clock)
    try:
        monitor.mark_ask_open(TARGET)
        reads.raises = True
        _press(user32)
        assert monitor.counts().get("callback_errors") is None
        assert monitor.input_since_answer() == "takeover"
    finally:
        monitor.close()


def test_a_callback_later_than_the_bound_is_unread(monkeypatch: pytest.MonkeyPatch) -> None:
    """[V2.193] (6): the event time and the entry time arrive as data; too late is unread."""
    reads, clock = Reads(), Clock()
    late, user32 = _monitor(monkeypatch, reads, clock, tick=TIME_SENTINEL + BRACKET_LAG_MS + 1)
    try:
        late.mark_ask_open(TARGET)
        _press(user32)
        assert late.input_since_answer() == "takeover"
    finally:
        late.close()
    on_time, user32 = _monitor(monkeypatch, reads, clock, tick=TIME_SENTINEL + BRACKET_LAG_MS)
    try:
        on_time.mark_ask_open(TARGET)
        _press(user32)
        assert on_time.input_since_answer() is None
    finally:
        on_time.close()


# ---- [V2.193] (2), (7): a monitor that cannot vouch ---------------------------------------------


def test_a_start_while_a_bracket_is_open_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """[V2.193] (7) AB-24: a restart would silently forget the open bracket."""
    reads, clock = Reads(), Clock()
    monitor, user32 = _monitor(monkeypatch, reads, clock)
    monitor.mark_ask_open(TARGET)
    monitor.close()
    _patch(monkeypatch, user32)
    _refused(monitor.start)
    monitor.mark_ask_closed()
    monitor.start()  # closed: a start is allowed again
    try:
        _refused(monitor.input_since_answer)  # restarted since the open: it cannot vouch
    finally:
        monitor.close()


def test_a_closed_monitor_cannot_vouch(monkeypatch: pytest.MonkeyPatch) -> None:
    reads, clock = Reads(), Clock()
    monitor, _user32 = _monitor(monkeypatch, reads, clock)
    monitor.mark_ask_open(TARGET)
    monitor.mark_ask_closed()
    monitor.close()
    _refused(monitor.input_since_answer)


def test_a_dead_hook_thread_after_the_open_cannot_vouch(monkeypatch: pytest.MonkeyPatch) -> None:
    """The tester measured None from a monitor whose hook thread had died after the open."""
    reads, clock = Reads(), Clock()
    monitor, user32 = _monitor(monkeypatch, reads, clock)
    try:
        monitor.mark_ask_open(TARGET)
        user32.post("error")  # the message loop fails: the hook thread ends
        assert monitor._thread is not None
        monitor._thread.join(timeout=5.0)
        _refused(monitor.input_since_answer)
    finally:
        monitor.close()


def test_an_unhealthy_monitor_cannot_vouch(monkeypatch: pytest.MonkeyPatch) -> None:
    reads, clock = Reads(), Clock()
    monitor, _user32 = _monitor(monkeypatch, reads, clock)
    try:
        monitor.mark_ask_open(TARGET)
        monitor._core.on_callback_error()
        _refused(monitor.input_since_answer)
    finally:
        monitor.close()


def test_a_monitor_that_never_opened_a_bracket_cannot_vouch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The tester's R45: "never opened" read as no input."""
    monitor, _user32 = _monitor(monkeypatch, Reads(), Clock())
    try:
        _refused(monitor.input_since_answer)
    finally:
        monitor.close()


# ---- C4: the stamps are on the world's clock ------------------------------------------------


def test_every_stamp_is_the_clock_the_monitor_was_given(monkeypatch: pytest.MonkeyPatch) -> None:
    """Packet invariant 10 for the in-process monitor: the procedure stamps each event with the
    clock passed as `monotonic` (the world passes `Ports.clock`), at callback entry. The bracket
    itself has no instants: it is ordered by the events, so it has no clock to differ."""
    reads, clock = Reads(), Clock()
    monitor, user32 = _monitor(monkeypatch, reads, clock)
    try:
        clock.now = 250.5
        _press(user32)
        assert monitor.last_user_input() == 250.5
        clock.now = 251.25
        _click(user32)
        assert monitor.last_user_input() == 251.25
    finally:
        monitor.close()
