"""Packet 4c.5 invariant 5, [V2.90] (3): the answer key never counts as input, and anything else
after the answer does. ONE table, run through the pure rule (`consent.input_after_answer`) and
through each live form of the classifier's answer bracket; every row must agree.

A row is the events seen inside the bracket (all into another window than the target: the
answer), then the events after the close. A pointer event is a left button (down or up)."""

from __future__ import annotations

from collections.abc import Callable, Sequence

import pytest

from steerai.loop2.consent import InputEvent, input_after_answer
from steerai.session.hook_classifier import LLKHF_UP, WM_LBUTTONDOWN, Classifier

TARGET = 0x0001_0A2C
CONSOLE = 0x0002_0B3E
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


def feed_classifier(
    c: Classifier, events: Sequence[Ev], start: float, *, window: int = CONSOLE
) -> None:
    for i, (key, down) in enumerate(events):
        at = start + i
        if key is None:
            message = WM_LBUTTONDOWN if down else WM_LBUTTONUP
            c.on_mouse(message=message, flags=0, extra=0, pt=(5, 5), now=at, window=window)
        else:
            c.on_keyboard(flags=0 if down else LLKHF_UP, extra=0, now=at, vk=key, window=window)


def classifier(inside: Sequence[Ev], after: Sequence[Ev]) -> bool:
    c = Classifier(started_at=1.0, extra_info=0x1234_5678, probe_vk=0x0E, probe_tags=True,
                   answer_bracket=True)  # fmt: skip
    c.open_bracket(TARGET)
    feed_classifier(c, inside, 10.0)
    c.close_bracket()
    feed_classifier(c, after, 100.0)
    return c.input_since_open() is not None


RUNNERS: dict[str, Callable[[Sequence[Ev], Sequence[Ev]], bool]] = {
    "pure": pure,
    "classifier": classifier,
}


@pytest.mark.parametrize("runner", sorted(RUNNERS))
@pytest.mark.parametrize(("name", "inside", "after", "expected"), TABLE, ids=[r[0] for r in TABLE])
def test_every_form_of_the_rule_agrees_on_the_table(
    runner: str, name: str, inside: tuple[Ev, ...], after: tuple[Ev, ...], expected: bool
) -> None:
    del name
    assert RUNNERS[runner](inside, after) is expected
