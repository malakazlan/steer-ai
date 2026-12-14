"""[V2.210], PR #582's review round (4c.5d D1 fix batch).

(1) A key read the system hides counts as held: the scan is unread unless the foreground
    window's process can be opened and its integrity level is at or below Steer's own.
(2) The input desktop and the foreground window, with that check, are read before and after the
    scan; a changed value or a failed read means held.
(2) Keys released is one all-up scan followed by a read showing no counted input since the
    bracket closed, immediately before the raise; counted input of any class means no raise and
    the task ends stopped with that class; an unread read or a bracket error is a takeover.
(3) The raise and `same_foreground` require the handle's root owner to belong to the process
    resolved at the bracket's open; a mismatch or an unread value sends nothing.
(4) No raise while a bracket is open; an unread state counts as open."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from steerai.errors import ErrorCode, SteerError
from steerai.loop2.live_world import LiveStep4Reads, scan_when_readable
from steerai.session.hook_classifier import (
    ASK_BRACKET_FAILED,
    LLKHF_UP,
    LLMHF_INJECTED,
    TAKEOVER,
    WM_LBUTTONDOWN,
    WM_MOUSEMOVE,
    WM_MOUSEWHEEL,
    Classifier,
)
from tests.loop2.test_invariants_consent import Script, run

BOUND = 0x0001_0A2C
REUSED = 0x0001_0A2C
"""The same handle value, reused by a window of another process after the bracket opened."""
OTHER = 0x0002_0B3E
TARGET_PROCESS = 4321
OTHER_PROCESS = 7777
RUN_TAG = 0x1234_5678
ENTER = 0x0D
A_KEY = 0x41


# ---- (1) and (2): the scan is read only when the system shows it --------------------------------


def _scan(
    *,
    desktops: list[str | None] | None = None,
    fronts: list[int | None] | None = None,
    readable: Callable[[int], bool] = lambda _hwnd: True,
    held: frozenset[int] = frozenset(),
) -> tuple[frozenset[int] | None, list[str]]:
    calls: list[str] = []
    d = ["Default", "Default"] if desktops is None else desktops
    f = [BOUND, BOUND] if fronts is None else fronts

    def desktop() -> str | None:
        calls.append("desktop")
        return d.pop(0)

    def front() -> int | None:
        calls.append("front")
        return f.pop(0)

    def check(hwnd: int) -> bool:
        calls.append(f"readable:{hwnd:#x}")
        return readable(hwnd)

    def scan() -> frozenset[int]:
        calls.append("scan")
        return held

    got = scan_when_readable(desktop=desktop, foreground=front, readable=check, scan=scan)
    return got, calls


def test_the_scan_is_read_between_two_matching_reads_of_desktop_front_and_integrity() -> None:
    got, calls = _scan(held=frozenset({ENTER}))
    assert got == frozenset({ENTER})
    assert calls == [
        "desktop", "front", f"readable:{BOUND:#x}", "scan", "desktop", "front",
        f"readable:{BOUND:#x}",
    ]  # fmt: skip


def test_a_foreground_process_of_higher_or_unreadable_integrity_is_held() -> None:
    """(1): under UIPI GetAsyncKeyState returns zero, "up"; the scan is then unread (held)."""
    got, calls = _scan(readable=lambda _hwnd: False)
    assert got is None
    assert "scan" not in calls


def test_integrity_that_changes_during_the_scan_is_held() -> None:
    reads = [True, False]
    got, _calls = _scan(readable=lambda _hwnd: reads.pop(0))
    assert got is None


@pytest.mark.parametrize(
    ("desktops", "fronts"),
    [
        (["Winlogon", "Winlogon"], [BOUND, BOUND]),
        ([None, "Default"], [BOUND, BOUND]),
        (["Default", "Winlogon"], [BOUND, BOUND]),
        (["Default", None], [BOUND, BOUND]),
        (["Default", "Default"], [None, BOUND]),
        (["Default", "Default"], [BOUND, OTHER]),
        (["Default", "Default"], [BOUND, None]),
    ],
    ids=[
        "other_desktop",
        "desktop_unread_before",
        "desktop_changed",
        "desktop_unread_after",
        "front_unread_before",
        "front_changed",
        "front_unread_after",
    ],
)
def test_a_changed_or_unread_desktop_or_front_is_held(
    desktops: list[str | None], fronts: list[int | None]
) -> None:
    got, _calls = _scan(desktops=desktops, fronts=fronts)
    assert got is None


def test_a_raising_read_is_held() -> None:
    def broken() -> str | None:
        raise OSError("OpenInputDesktop")

    got = scan_when_readable(desktop=broken, foreground=lambda: BOUND,
                             readable=lambda _h: True, scan=frozenset)  # fmt: skip
    assert got is None


# ---- (2): counted input after the yes blocks the raise (the gate's order) -----------------------


def test_input_after_the_yes_blocks_the_raise() -> None:
    script = Script(inputs=[TAKEOVER])
    end = run(script)
    assert (end.kind, end.status, end.token) == ("ended", "stopped", TAKEOVER)
    assert "raise_window" not in script.events
    assert script.events.index("input_check") == script.events.index("keys_up") + 1
    assert "write_ahead" not in script.events
    assert script.dispatched == []


def test_other_steer_input_after_the_yes_ends_with_its_class() -> None:
    script = Script(inputs=["other_steer_input"])
    end = run(script)
    assert (end.status, end.token) == ("stopped", "other_steer_input")
    assert "raise_window" not in script.events


def test_a_bracket_error_before_the_raise_is_a_takeover() -> None:
    script = Script()

    def failed() -> None:
        script.events.append("input_check")
        raise SteerError(ErrorCode.GATE_BLOCKED, ASK_BRACKET_FAILED)

    steps = script.steps()
    from dataclasses import replace  # noqa: PLC0415 - this test only

    from steerai.loop2.consent import Consents, gate_pass  # noqa: PLC0415 - this test only
    from tests.loop2.test_invariants_consent import REQUEST  # noqa: PLC0415
    from tests.loop2.world_fakes import GOAL  # noqa: PLC0415

    script.request = REQUEST
    end = gate_pass(REQUEST, replace(steps, input_since_answer=failed), Consents(), task_id="t",
                    goal=GOAL)  # fmt: skip
    assert (end.status, end.token) == ("stopped", TAKEOVER)
    assert "raise_window" not in script.events


def test_an_unread_input_class_before_the_raise_is_a_takeover() -> None:
    script = Script(inputs=["something_unknown"])  # type: ignore[list-item]  # an unread value
    end = run(script)
    assert (end.status, end.token) == ("stopped", TAKEOVER)
    assert "raise_window" not in script.events


def test_no_input_read_before_a_window_that_is_not_raised() -> None:
    """The read is the raise's: with no raise (not in front at the ask) the order is as before."""
    script = Script(foreground_at_ask=False)
    run(script)
    assert script.events.index("after_yes") == script.events.index("keys_up") + 1


# ---- (2): what counts since the close (the classifier's v2 bracket mode) ------------------------


def _closed() -> Classifier:
    c = Classifier(started_at=0.0, extra_info=RUN_TAG, probe_vk=0x0E, probe_tags=True,
                   answer_bracket=True)  # fmt: skip
    c.open_bracket(TARGET_PROCESS)
    c.close_bracket()
    return c


def test_a_bare_move_stops_nothing() -> None:
    """The person's move and the raise's tagged nudge are never counted input."""
    c = _closed()
    c.on_mouse(message=WM_MOUSEMOVE, flags=0, extra=0, pt=(500, 500), now=1.0)
    c.on_mouse(message=WM_MOUSEMOVE, flags=0, extra=0, pt=(900, 10), now=1.1)
    c.on_mouse(message=WM_MOUSEMOVE, flags=LLMHF_INJECTED, extra=RUN_TAG, pt=(900, 10), now=1.2)
    assert c.input_since_open() is None
    script = Script()
    run(script)
    assert "raise_window" in script.events


def test_a_bare_move_still_counts_for_the_idle_rule() -> None:
    """Only the bracket's count changes: the person's last input (the idle rule) is as before."""
    c = _closed()
    c.on_mouse(message=WM_MOUSEMOVE, flags=0, extra=0, pt=(500, 500), now=1.0)
    assert c.last_user() == 1.0


def test_a_key_down_between_two_clean_scans_is_held() -> None:
    """A key pressed and released between two all-up scans is invisible to both; the read
    before the raise sees its key-down, so there is no raise."""
    c = _closed()
    c.on_keyboard(flags=0, extra=0, now=1.0, vk=A_KEY)
    c.on_keyboard(flags=LLKHF_UP, extra=0, now=1.1, vk=A_KEY)
    assert c.input_since_open() == TAKEOVER
    script = Script(inputs=[c.input_since_open()])
    end = run(script)
    assert (end.status, end.token) == ("stopped", TAKEOVER)
    assert "raise_window" not in script.events


@pytest.mark.parametrize("message", [WM_LBUTTONDOWN, 0x0204, 0x0207, 0x020B, WM_MOUSEWHEEL, 0x020E])
def test_a_button_down_or_wheel_after_the_close_is_counted(message: int) -> None:
    c = _closed()
    c.on_mouse(message=message, flags=0, extra=0, pt=(5, 5), now=1.0)
    assert c.input_since_open() == TAKEOVER


@pytest.mark.parametrize(
    ("hook", "message"), [("key", None), ("mouse", WM_LBUTTONDOWN), ("mouse", WM_MOUSEWHEEL)]
)
def test_this_runs_tag_on_anything_but_a_bare_move_after_the_close_is_counted(
    hook: str, message: int | None
) -> None:
    c = _closed()
    if hook == "key":
        c.on_keyboard(flags=0x10, extra=RUN_TAG, now=1.0, vk=ENTER)
    else:
        assert message is not None
        c.on_mouse(message=message, flags=LLMHF_INJECTED, extra=RUN_TAG, pt=(5, 5), now=1.0)
    assert c.input_since_open() == TAKEOVER


def test_this_runs_tag_before_any_bracket_is_never_counted() -> None:
    """Step 3 (no bracket ever opens): Steer's own input is own, as before."""
    c = Classifier(started_at=0.0, extra_info=RUN_TAG, probe_vk=0x0E, probe_tags=True,
                   answer_bracket=True)  # fmt: skip
    c.on_keyboard(flags=0x10, extra=RUN_TAG, now=1.0, vk=ENTER)
    assert c.input_since_open() is None
    assert c.last_user() is None


# ---- (3) and (4): the raise and same_foreground --------------------------------------------------


class _Windows:
    """The root owner and the process of each window, as the live reads give them."""

    def __init__(self) -> None:
        self.roots: dict[int, int | None] = {BOUND: BOUND, OTHER: OTHER}
        self.processes: dict[int, int | None] = {BOUND: TARGET_PROCESS, OTHER: OTHER_PROCESS}

    def foreground(self) -> int | None:
        return None

    def window_at(self, x: int, y: int) -> int | None:
        del x, y
        return None

    def top_window_at(self, x: int, y: int) -> int | None:
        del x, y
        return None

    def root_owner(self, window: int) -> int | None:
        return self.roots.get(window)

    def process_of(self, window: int) -> int | None:
        return self.processes.get(window)


def _reads(
    *,
    windows: _Windows | None = None,
    bound: Callable[[], int | None] = lambda: TARGET_PROCESS,
    bracket_open: Callable[[], bool | None] = lambda: False,
    front: Callable[[], int | None] = lambda: BOUND,
) -> tuple[LiveStep4Reads, list[int], _Windows]:
    sent: list[int] = []
    w = _Windows() if windows is None else windows
    reads = LiveStep4Reads(
        keys_down=frozenset,
        foreground=front,
        raise_to_front=sent.append,
        clock=lambda: 0.0,
        pause=lambda _s: None,
        windows=w,
        bound_process=bound,
        bracket_open=bracket_open,
    )
    return reads, sent, w


def _arm(reads: LiveStep4Reads) -> None:
    assert reads.foreground(BOUND)
    assert reads.keys_released(0.5)


def test_the_raise_of_the_bound_applications_window_goes() -> None:
    reads, sent, _w = _reads()
    _arm(reads)
    assert reads.raise_window(BOUND)
    assert sent == [BOUND]


def test_a_reused_handle_of_another_process_is_never_raised() -> None:
    """(3): the handle value is the one read in front before the ask, but it now names a window
    of another process: not_foreground, nothing sent."""
    reads, sent, w = _reads()
    _arm(reads)
    w.processes[REUSED] = OTHER_PROCESS
    assert not reads.raise_window(REUSED)
    assert sent == []


@pytest.mark.parametrize("unread", ["root", "process", "bound"])
def test_an_unread_root_owner_process_or_bound_process_is_never_raised(unread: str) -> None:
    reads, sent, w = _reads(bound=(lambda: None) if unread == "bound" else (lambda: TARGET_PROCESS))
    _arm(reads)
    if unread == "root":
        w.roots[BOUND] = None
    if unread == "process":
        w.processes[BOUND] = None
    assert not reads.raise_window(BOUND)
    assert sent == []


def test_a_window_rooted_in_another_window_is_judged_by_its_root_owner() -> None:
    reads, sent, w = _reads()
    w.roots[BOUND] = OTHER  # the handle's root owner belongs to another process
    _arm(reads)
    assert not reads.raise_window(BOUND)
    assert sent == []


def test_same_foreground_requires_the_bound_process() -> None:
    reads, _sent, w = _reads()
    assert reads.same_foreground(BOUND)
    w.processes[BOUND] = OTHER_PROCESS
    assert not reads.same_foreground(BOUND)
    w.processes[BOUND] = None
    assert not reads.same_foreground(BOUND)


def test_a_raising_process_read_is_not_the_bound_process() -> None:
    class Broken(_Windows):
        def process_of(self, window: int) -> int | None:
            del window
            raise OSError("GetWindowThreadProcessId")

    reads, sent, _w = _reads(windows=Broken())
    assert not reads.same_foreground(BOUND)
    _arm(reads)
    assert not reads.raise_window(BOUND)
    assert sent == []


def test_the_front_read_before_the_ask_needs_no_bracket_process() -> None:
    """Before the ask no bracket has opened yet: the front read compares handles only."""
    reads, _sent, _w = _reads(bound=lambda: None)
    assert reads.foreground(BOUND)


def test_no_raise_while_the_bracket_is_open() -> None:
    """(4): the ask's bracket is still open: nothing is sent."""
    reads, sent, _w = _reads(bracket_open=lambda: True)
    _arm(reads)
    assert not reads.raise_window(BOUND)
    assert sent == []


@pytest.mark.parametrize("state", ["unread", "raise"])
def test_an_unread_bracket_state_counts_as_open(state: str) -> None:
    def bracket() -> bool | None:
        if state == "raise":
            raise SteerError(ErrorCode.GATE_BLOCKED, ASK_BRACKET_FAILED)
        return None

    reads, sent, _w = _reads(bracket_open=bracket)
    _arm(reads)
    assert not reads.raise_window(BOUND)
    assert sent == []


def test_the_gates_bracket_error_token_is_the_monitors() -> None:
    from steerai.loop2 import consent  # noqa: PLC0415 - this test only

    assert consent.ASK_BRACKET_FAILED == ASK_BRACKET_FAILED


def test_a_bound_process_and_a_handle_process_both_unread_are_not_equal() -> None:
    reads, sent, w = _reads(bound=lambda: None)
    w.processes[BOUND] = None
    assert not reads.same_foreground(BOUND)
    _arm(reads)
    assert not reads.raise_window(BOUND)
    assert sent == []


def test_a_raising_bound_process_read_is_never_raised() -> None:
    def broken() -> int | None:
        raise SteerError(ErrorCode.GATE_BLOCKED, ASK_BRACKET_FAILED)

    reads, sent, _w = _reads(bound=broken)
    assert not reads.same_foreground(BOUND)
    _arm(reads)
    assert not reads.raise_window(BOUND)
    assert sent == []


def test_a_probe_event_after_the_close_is_not_counted() -> None:
    """The outstanding probe (its own tag, never the run's) after the close stays own."""
    c = _closed()
    c.set_probe_tag(0x7000_0001)
    c.on_keyboard(flags=LLKHF_UP | 0x10, extra=0x7000_0001, now=1.0, vk=0x0E)
    assert c.input_since_open() is None
