"""4c.5d D1: the live input and window members of `Step4Ports`, over injected reads.

- C1 ([V2.97] (2), [V2.99] (1)): `keys_released` waits for every key and button to be up; a read
  that fails or is unread counts as held (fail closed).
- C8 ([V2.138] (6)): `foreground` and `same_foreground` are False on any read failure.
- C6 ([V2.88] L4, AG-11): `raise_window` raises only after a clean `foreground` read before the
  ask and every key up after the yes, once; anything else is False with nothing sent; True only
  when the same window is in front afterwards. The live rung is v1's `acquire_foreground`, whose
  every injected event carries the run tag and none is a key (no ALT tap): R22.
Step 4 stays off: `step4_ports` is still the stub and `LIVE_STEPS` is {3}."""

from __future__ import annotations

import ctypes
from collections.abc import Callable
from typing import Any

import pytest

from steerai.loop2 import live_world
from steerai.loop2.live_world import KEYS_POLL_S, LIVE_STEPS, LiveStep4Reads, step4_ports
from steerai.probes import win_input
from steerai.session.hook_classifier import (
    LLMHF_INJECTED,
    WM_MOUSEMOVE,
    Classifier,
)

BOUND = 0x0001_0A2C
OTHER = 0x0002_0B3E
RUN_TAG = 0x1234_5678
TARGET_PROCESS = 4321


class _OwnWindows:
    """Every window is its own root owner and the bound application's ([V2.210] (3) has its
    own tests in `test_d1_review.py`)."""

    def foreground(self) -> int | None:
        return None

    def window_at(self, x: int, y: int) -> int | None:
        del x, y
        return None

    def top_window_at(self, x: int, y: int) -> int | None:
        del x, y
        return None

    def root_owner(self, window: int) -> int | None:
        return window

    def process_of(self, window: int) -> int | None:
        del window
        return TARGET_PROCESS


class Clock:
    def __init__(self) -> None:
        self.now = 50.0
        self.pauses: list[float] = []

    def __call__(self) -> float:
        return self.now

    def pause(self, seconds: float) -> None:
        self.pauses.append(seconds)
        self.now += seconds


def _reads(
    *,
    keys: Callable[[], frozenset[int] | None] = frozenset,
    front: Callable[[], int | None] = lambda: BOUND,
    raised: list[int] | None = None,
    raise_error: OSError | None = None,
) -> tuple[LiveStep4Reads, Clock]:
    clock = Clock()
    sent = [] if raised is None else raised

    def raise_to_front(hwnd: int) -> None:
        sent.append(hwnd)
        if raise_error is not None:
            raise raise_error

    return (
        LiveStep4Reads(
            keys_down=keys,
            foreground=front,
            raise_to_front=raise_to_front,
            clock=clock,
            pause=clock.pause,
            windows=_OwnWindows(),
            bound_process=lambda: TARGET_PROCESS,
            bracket_open=lambda: False,
        ),
        clock,
    )


# ---- C1: every key and button up -------------------------------------------------------------


def test_all_keys_up_is_released_at_once() -> None:
    reads, clock = _reads()
    assert reads.keys_released(0.5)
    assert clock.pauses == []


def test_a_key_released_within_the_wait_is_released() -> None:
    held = [frozenset({0x0D}), frozenset({0x0D}), frozenset()]
    reads, clock = _reads(keys=lambda: held.pop(0))
    assert reads.keys_released(0.5)
    assert clock.pauses == [KEYS_POLL_S, KEYS_POLL_S]


def test_a_key_still_down_at_the_end_of_the_wait_is_not_released() -> None:
    reads, clock = _reads(keys=lambda: frozenset({0x01}))  # the left button
    assert not reads.keys_released(0.5)
    assert 0.5 <= sum(clock.pauses) < 0.5 + KEYS_POLL_S


def test_the_last_wait_is_cut_to_the_deadline() -> None:
    reads, clock = _reads(keys=lambda: frozenset({0x41}))
    assert not reads.keys_released(0.025)
    assert sum(clock.pauses) == pytest.approx(0.025, abs=0.0011)  # one minimum pause


@pytest.mark.parametrize("unread", ["none", "raise"])
def test_an_unread_key_state_is_held(unread: str) -> None:
    def keys() -> frozenset[int] | None:
        if unread == "raise":
            raise OSError("GetAsyncKeyState")
        return None

    reads, _clock = _reads(keys=keys)
    assert not reads.keys_released(0.1)


def test_a_zero_wait_reads_once() -> None:
    reads, clock = _reads(keys=lambda: frozenset({0x10}))
    assert not reads.keys_released(0.0)
    assert clock.pauses == []


# ---- C8: the foreground reads fail closed ------------------------------------------------------


@pytest.mark.parametrize("name", ["foreground", "same_foreground"])
def test_the_bound_window_in_front_reads_true(name: str) -> None:
    reads, _clock = _reads()
    assert getattr(reads, name)(BOUND)


@pytest.mark.parametrize("name", ["foreground", "same_foreground"])
@pytest.mark.parametrize("front", [OTHER, None, 0])
def test_another_window_or_none_in_front_reads_false(name: str, front: int | None) -> None:
    reads, _clock = _reads(front=lambda: front)
    assert not getattr(reads, name)(BOUND)


@pytest.mark.parametrize("name", ["foreground", "same_foreground"])
def test_a_raising_foreground_read_is_false(name: str) -> None:
    def broken() -> int | None:
        raise OSError("GetForegroundWindow")

    reads, _clock = _reads(front=broken)
    assert not getattr(reads, name)(BOUND)


@pytest.mark.parametrize("name", ["foreground", "same_foreground"])
@pytest.mark.parametrize("hwnd", [0, -1])
def test_a_bound_handle_that_is_no_window_reads_false(name: str, hwnd: int) -> None:
    reads, _clock = _reads(front=lambda: hwnd)
    assert not getattr(reads, name)(hwnd)


# ---- C6: the raise, once, only after the front read and every key up -------------------------


def _armed(reads: LiveStep4Reads) -> None:
    assert reads.foreground(BOUND)  # before the ask
    assert reads.keys_released(0.5)  # after the yes


def test_the_raise_after_the_front_read_and_the_keys_raises_once() -> None:
    raised: list[int] = []
    reads, _clock = _reads(raised=raised)
    _armed(reads)
    assert reads.raise_window(BOUND)
    assert raised == [BOUND]
    assert not reads.raise_window(BOUND)  # once
    assert raised == [BOUND]


def test_no_raise_without_the_front_read_before_the_ask() -> None:
    raised: list[int] = []
    reads, _clock = _reads(raised=raised)
    assert reads.keys_released(0.5)
    assert not reads.raise_window(BOUND)
    assert raised == []


def test_no_raise_when_the_window_was_not_in_front_at_the_ask() -> None:
    raised: list[int] = []
    front = [OTHER]
    reads, _clock = _reads(raised=raised, front=lambda: front[0])
    assert not reads.foreground(BOUND)
    front[0] = BOUND
    assert reads.keys_released(0.5)
    assert not reads.raise_window(BOUND)
    assert raised == []


def test_no_raise_without_every_key_up_after_the_front_read() -> None:
    raised: list[int] = []
    reads, _clock = _reads(raised=raised, keys=lambda: frozenset({0x0D}))
    assert reads.foreground(BOUND)
    assert not reads.keys_released(0.1)
    assert not reads.raise_window(BOUND)
    assert raised == []


def test_a_later_keys_read_that_fails_disarms_the_raise() -> None:
    held = [frozenset(), frozenset({0x0D})]
    raised: list[int] = []
    reads, _clock = _reads(raised=raised, keys=lambda: held[0] if len(held) == 1 else held.pop(0))
    assert reads.foreground(BOUND)
    assert reads.keys_released(0.5)
    assert not reads.keys_released(0.0)
    assert not reads.raise_window(BOUND)
    assert raised == []


def test_keys_up_read_before_the_front_read_does_not_arm_the_raise() -> None:
    raised: list[int] = []
    reads, _clock = _reads(raised=raised)
    assert reads.keys_released(0.5)
    assert reads.foreground(BOUND)
    assert not reads.raise_window(BOUND)
    assert raised == []


def test_no_raise_of_another_handle_than_the_one_read_in_front() -> None:
    raised: list[int] = []
    reads, _clock = _reads(raised=raised)
    _armed(reads)
    assert not reads.raise_window(OTHER)
    assert raised == []
    assert not reads.raise_window(BOUND)  # the attempt spent it


def test_a_new_front_read_needs_its_own_keys_read() -> None:
    """A pass whose raise never came (the gate refused) leaves nothing armed for the next one:
    its front read needs every key up again after it."""
    raised: list[int] = []
    reads, _clock = _reads(raised=raised)
    _armed(reads)
    assert reads.foreground(BOUND)
    assert not reads.raise_window(BOUND)
    assert raised == []


def test_a_second_keys_read_after_the_raise_never_arms_a_second_raise() -> None:
    """The tester's T06: the once line spends the front read as well as the keys read."""
    raised: list[int] = []
    reads, _ = _reads(raised=raised)
    assert reads.foreground(BOUND)
    assert reads.keys_released(0.5)
    assert reads.raise_window(BOUND)
    assert reads.keys_released(0.5)
    assert not reads.raise_window(BOUND)
    assert raised == [BOUND]


def test_a_new_pass_rearms_one_raise() -> None:
    raised: list[int] = []
    reads, _clock = _reads(raised=raised)
    _armed(reads)
    assert reads.raise_window(BOUND)
    _armed(reads)
    assert reads.raise_window(BOUND)
    assert raised == [BOUND, BOUND]


def test_a_refused_raise_is_false() -> None:
    reads, _clock = _reads(raise_error=OSError("could not bring it to the foreground"))
    _armed(reads)
    assert not reads.raise_window(BOUND)


def test_a_raise_that_leaves_another_window_in_front_is_false() -> None:
    front = [BOUND]
    raised: list[int] = []
    reads, _clock = _reads(raised=raised, front=lambda: front[0])
    _armed(reads)
    front[0] = OTHER
    assert not reads.raise_window(BOUND)
    assert raised == [BOUND]


# ---- R22: v1's rungs, every injected event tagged, never a key -------------------------------


class _FakeUser32:
    """v1's rungs over a fake: the window comes in front only at the attach rung, so all three
    rungs run (direct, the tagged nudge, AttachThreadInput)."""

    def __init__(self) -> None:
        self.front = OTHER
        self.attached = False
        self.sets: list[int] = []
        for name in [n for n in dir(self) if n[0].isupper()]:  # v1 sets argtypes on each call
            bound = getattr(self, name)
            setattr(self, name, lambda *a, _f=bound: _f(*a))

    def GetForegroundWindow(self) -> int:  # noqa: N802 - user32's name
        return self.front

    def SetForegroundWindow(self, hwnd: int) -> bool:  # noqa: N802 - user32's name
        self.sets.append(hwnd)
        if self.attached:
            self.front = hwnd
        return self.attached

    def IsHungAppWindow(self, _hwnd: int) -> bool:  # noqa: N802 - user32's name
        return False

    def GetWindowThreadProcessId(self, _hwnd: int, _out: Any) -> int:  # noqa: N802
        return 11

    def AttachThreadInput(self, _a: int, _b: int, attach: bool) -> bool:  # noqa: N802
        self.attached = bool(attach) or self.attached
        return True

    def GetSystemMetrics(self, index: int) -> int:  # noqa: N802 - user32's name
        return {76: 0, 77: 0, 78: 1920, 79: 1080}[index]

    def GetCursorPos(self, point: Any) -> bool:  # noqa: N802 - user32's name
        point._obj.x, point._obj.y = 100, 200
        return True


class _FakeKernel32:
    def __init__(self) -> None:
        self.GetCurrentThreadId: Any = lambda: 22  # a function: v1 sets its restype


def test_every_injected_event_in_the_raise_path_is_tagged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R22, C6: with the run's tag set, every record v1's rungs inject carries it, and no record
    is a keyboard event (never an ALT tap)."""
    user32 = _FakeUser32()
    sent: list[win_input.INPUT] = []
    monkeypatch.setattr(win_input, "_user32", lambda: user32)
    monkeypatch.setattr(win_input, "_send", lambda _u, *records: sent.extend(records))
    monkeypatch.setattr(ctypes, "WinDLL", lambda *_a, **_k: _FakeKernel32(), raising=False)
    win_input.use_extra_info(RUN_TAG)
    try:
        assert win_input.acquire_foreground(BOUND) == "attach-thread-input"
    finally:
        win_input.use_extra_info(win_input.STEER_EXTRA_INFO)
    assert user32.sets == [BOUND, BOUND, BOUND]  # all three rungs ran
    assert sent  # the nudge went out
    assert all(r.type == 0 for r in sent)  # INPUT_MOUSE only: no key, so no ALT tap
    assert all(r.union.mi.dwExtraInfo == RUN_TAG for r in sent)


def test_the_raises_own_tagged_move_is_never_input_since_the_answer() -> None:
    """C6: the raise comes after the bracket closed; its tagged move is Steer's own input."""
    classifier = Classifier(started_at=0.0, extra_info=RUN_TAG, probe_vk=0x0E, probe_tags=True,
                            answer_bracket=True)  # fmt: skip
    classifier.open_bracket(4321)
    classifier.close_bracket()
    classifier.on_mouse(message=WM_MOUSEMOVE, flags=LLMHF_INJECTED, extra=RUN_TAG, pt=(100, 200),
                        now=1.0)  # fmt: skip
    assert classifier.input_since_open() is None
    assert classifier.last_user() is None


# ---- step 4 stays off --------------------------------------------------------------------------


def test_step_4_stays_switched_off() -> None:
    assert frozenset({3}) == LIVE_STEPS
    with pytest.raises(NotImplementedError):
        step4_ports(None)  # type: ignore[arg-type]  # the stub refuses before reading it
    assert live_world.LiveStep4Reads is LiveStep4Reads


def test_the_key_read_takes_the_high_bit_of_every_code(monkeypatch: pytest.MonkeyPatch) -> None:
    """C1: `GetAsyncKeyState`'s most significant bit is "down"; the low "pressed since" bit is
    unreliable and never read (Microsoft Learn). Every code from 0x01 to 0xFE is asked."""
    asked: list[int] = []
    states = {0x01: -32768, 0x0D: -32767, 0x41: 1, 0xFE: -32768}

    def state(vk: int) -> int:
        asked.append(vk)
        return states.get(vk, 0)

    class User32:
        def __init__(self) -> None:
            self.GetAsyncKeyState: Any = state  # a function: the read sets its signature

    monkeypatch.setattr(win_input, "_user32", User32)
    assert win_input.keys_down() == frozenset({0x01, 0x0D, 0xFE})
    assert asked == list(range(0x01, 0xFF))
