"""Packet 4c.5 invariant 5, [V2.90] (3): the answer key never counts as input, and anything else
after the answer does. ONE table, run through the pure rule (`consent.input_after_answer`) and
through each live form of the classifier's answer bracket; every row must agree.

A row is the events seen inside the bracket (all into another window than the target: the
answer), then the events after the close. A pointer event is a left button (down or up)."""

from __future__ import annotations

from collections.abc import Callable, Sequence

import pytest

from steerai.loop2.consent import InputEvent, input_after_answer
from steerai.session.helper_core import HelperCore
from steerai.session.hook_classifier import LLKHF_UP, WM_LBUTTONDOWN, Classifier, Seen
from tests.session.test_helper_monitor import FREQ, PID, _rig

TARGET = 0x0001_0A2C
CONSOLE = 0x0002_0B3E
"""The target's and the console's windows."""
TARGET_PROCESS = 4321
CONSOLE_PROCESS = 999
ENTER = 0x0D
SHIFT = 0x10
A_KEY = 0x41
WM_LBUTTONUP = 0x0202
POINTER = None

Ev = tuple[int | None, bool]
"""(virtual key, or None for the pointer's left button; down)."""

TABLE: tuple[tuple[str, tuple[Ev, ...], tuple[Ev, ...], bool], ...] = (
    ("nothing at all", (), (), False),
    ("enter down in, its up after", ((ENTER, True),), ((ENTER, False),), False),
    ("enter down in, two ups after", ((ENTER, True),), ((ENTER, False), (ENTER, False)), True),
    ("enter pressed and released in, an up after", ((ENTER, True), (ENTER, False)),
     ((ENTER, False),), True),
    ("enter held, auto-repeat after", ((ENTER, True),), ((ENTER, True),), True),
    ("enter held, another key down after", ((ENTER, True),), ((A_KEY, True),), True),
    ("enter held, another key's up after", ((ENTER, True),), ((A_KEY, False),), True),
    ("enter held, a click after", ((ENTER, True),), ((POINTER, True),), True),
    ("enter held, a button up after", ((ENTER, True),), ((POINTER, False),), True),
    ("typed and released in, nothing after", ((A_KEY, True), (A_KEY, False)), (), False),
    ("clicks in, nothing after", ((POINTER, True), (POINTER, False)), (), False),
    ("click down in, its up after", ((POINTER, True),), ((POINTER, False),), True),
    ("shift and enter held, both ups after", ((SHIFT, True), (ENTER, True)),
     ((ENTER, False), (SHIFT, False)), False),
    ("shift and enter held, shift up twice", ((SHIFT, True), (ENTER, True)),
     ((ENTER, False), (SHIFT, False), (SHIFT, False)), True),
    ("enter held, its up, then a key", ((ENTER, True),), ((ENTER, False), (A_KEY, True)), True),
    ("an up in with no down, an up after", ((ENTER, False),), ((ENTER, False),), True),
    ("enter twice, held at the close", ((ENTER, True), (ENTER, False), (ENTER, True)),
     ((ENTER, False),), False),
    ("nothing in, a key up after", (), ((ENTER, False),), True),
    ("enter repeating in, one up after", ((ENTER, True), (ENTER, True), (ENTER, True)),
     ((ENTER, False),), False),
)  # fmt: skip


def pure(inside: Sequence[Ev], after: Sequence[Ev]) -> bool:
    events = [InputEvent(k, d, True) for k, d in inside] + [
        InputEvent(k, d, False) for k, d in after
    ]
    return input_after_answer(events)


AT_CONSOLE = Seen(foreground=CONSOLE_PROCESS, under=CONSOLE_PROCESS, lag_ms=0, top=CONSOLE_PROCESS)


def feed_classifier(c: Classifier, events: Sequence[Ev], start: float) -> None:
    for i, (key, down) in enumerate(events):
        at = start + i
        if key is None:
            message = WM_LBUTTONDOWN if down else WM_LBUTTONUP
            c.on_mouse(message=message, flags=0, extra=0, pt=(5, 5), now=at, seen=AT_CONSOLE)
        else:
            c.on_keyboard(flags=0 if down else LLKHF_UP, extra=0, now=at, vk=key, seen=AT_CONSOLE)


def classifier(inside: Sequence[Ev], after: Sequence[Ev]) -> bool:
    c = Classifier(started_at=1.0, extra_info=0x1234_5678, probe_vk=0x0E, probe_tags=True,
                   answer_bracket=True)  # fmt: skip
    c.open_bracket(TARGET_PROCESS)
    feed_classifier(c, inside, 10.0)
    c.close_bracket()
    feed_classifier(c, after, 100.0)
    return c.input_since_open() is not None


class _Console:
    """The edge: every key and click inside the bracket went to the console's application; the
    target window belongs to the target's."""

    def foreground(self) -> int | None:
        return CONSOLE

    def window_at(self, x: int, y: int) -> int | None:
        del x, y
        return CONSOLE

    def top_window_at(self, x: int, y: int) -> int | None:
        del x, y
        return CONSOLE

    def root_owner(self, window: int) -> int | None:
        return window  # both are top-level and unowned: each its own root owner

    def process_of(self, window: int) -> int | None:
        return {TARGET: TARGET_PROCESS, CONSOLE: CONSOLE_PROCESS}.get(window)


def feed_helper(core: HelperCore, events: Sequence[Ev], start: int) -> None:
    for i, (key, down) in enumerate(events):
        at = start + i
        if key is None:
            message = WM_LBUTTONDOWN if down else WM_LBUTTONUP
            core.mouse(message=message, flags=0, extra=0, pt=(5, 5), event_ms=at, entry_ms=at,
                       entry_qpc=at)  # fmt: skip
        else:
            core.keyboard(flags=0 if down else LLKHF_UP, extra=0, vk=key, event_ms=at,
                          entry_ms=at, entry_qpc=at)  # fmt: skip


def helper(inside: Sequence[Ev], after: Sequence[Ev]) -> bool:
    """X13: Steer's `HelperMonitor` resolves the target and writes the bracket word, the
    helper's core reads it at its loop and before each event, and Steer reads the class back."""
    rig = _rig(reads=_Console())
    core = HelperCore(config=rig.helper.config, status=rig.helper.status_w, freq=FREQ,
                      started_qpc=1_000, pid=PID, reads=_Console())  # fmt: skip
    rig.monitor.mark_ask_open(TARGET)
    core.loop(qpc=int(rig.t[0] * FREQ), unbiased_100ns=0)  # one heartbeat: the open is seen
    feed_helper(core, inside, 2_000)
    rig.monitor.mark_ask_closed()
    feed_helper(core, after, 3_000)
    return rig.monitor.input_since_answer() is not None


RUNNERS: dict[str, Callable[[Sequence[Ev], Sequence[Ev]], bool]] = {
    "pure": pure,
    "classifier": classifier,
    "helper": helper,
}


@pytest.mark.parametrize("runner", sorted(RUNNERS))
@pytest.mark.parametrize(("name", "inside", "after", "expected"), TABLE, ids=[r[0] for r in TABLE])
def test_every_form_of_the_rule_agrees_on_the_table(
    runner: str, name: str, inside: tuple[Ev, ...], after: tuple[Ev, ...], expected: bool
) -> None:
    del name
    assert RUNNERS[runner](inside, after) is expected
