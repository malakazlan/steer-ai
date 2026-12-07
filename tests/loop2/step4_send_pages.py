"""4c.4d3: the runner-level pages of a held declared send, built on the step 4 compose page
(`test_step4_gate_refusals._screen`): a thread container inside the composer's form landmark
that already holds a message ([V2.183] (5)), and after the send a bubble that is an unnamed
Group with a Text child named the span. The hold's reads are scripted (`World.holds`): a test
world's hold without scripted reads is a single read ([V2.176]). The pattern and raw value reads
are the `Gate`'s scripted step 4 ports; the pattern reads carry the element's own role and name
as the live port reads them ([V2.188] SV-09)."""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from steerai.loop2.loop import PatternRead, RawValueRead
from steerai.loop2.send_verdict import MIN_GUARD_MS
from steerai.world.effects import EffectReport, Observed, ValueFact
from steerai.world.elements import Element
from steerai.world.landmarks import Landmark
from steerai.world.watch import HeldWatch, HoldRead
from tests.loop2.step4_fakes import Gate, gate_for
from tests.loop2.test_step3_commit_r1 import FORM, MESSAGE
from tests.loop2.test_step4_gate_refusals import (
    DECLARED_SEND,
    INNER,
    INNER_SEND,
    _inner,
    _inner_then,
    _screen,
    _send_click,
    _typed_then,
)
from tests.loop2.world_fakes import World, held, report

SPAN_TEXT = "ok"
"""The send's text (`REPLY`'s content param)."""


def _node(eid: int, depth: int, role: str, name: str, parent: int) -> Element:
    return Element(
        id=eid,
        depth=depth,
        role=role,
        name=name,
        box=(0, 10 * eid, 100, 10 * eid + 8),
        runtime_id=(9, eid),
        parent_id=parent,
    )


THREAD = _node(80, 2, "List", "Thread", FORM.id)
"""The thread container, inside the composer's form landmark, holding an older message."""
OLD = _node(81, 3, "Group", "", THREAD.id)
OLD_TEXT = _node(82, 4, "Text", "hi", OLD.id)
BUBBLE = _node(83, 3, "Group", "", THREAD.id)
"""The bubble's own unnamed wrapper ([V2.186])."""
BUBBLE_TEXT = _node(84, 4, "Text", SPAN_TEXT, BUBBLE.id)
"""The evidence: a new inert Text named the span."""
TOAST = _node(85, 1, "Text", "Message failed", 1)
"""A toast outside the thread, named other than the span."""
EMPTY_RAW = RawValueRead(raw_empty=True, fact=ValueFact(filled=False, digest="empty"))
SENT_REPORT = report("content_changed")
"""A clean report that closes `delivered` ([V2.183] (2))."""


def with_elements(seen: Observed, *extra: Element) -> Observed:
    """`seen` with `extra` listed after its elements, each marked in the composer's form."""
    snap = seen.snapshot
    marks = dict(seen.landmarks or {})
    for e in extra:
        marks[e.runtime_id] = Landmark("form", FORM.runtime_id) if e.parent_id != 1 else None
    elements = [*snap.elements, *extra]
    return dataclasses.replace(
        seen,
        snapshot=dataclasses.replace(snap, elements=elements, node_count=len(elements)),
        landmarks=marks,
    )


def thread_page(base: Observed | None = None) -> Observed:
    """The compose page (or `base`) with the thread holding one older message."""
    return with_elements(_screen() if base is None else base, THREAD, OLD, OLD_TEXT)


def hold_of(
    *pages: Observed, report_: EffectReport = SENT_REPORT, step_ms: int | None = None
) -> HeldWatch:
    """A full hold of `pages`, every read full, the last at the guard; each read's report is
    `report_`."""
    count = len(pages)
    step = step_ms if step_ms is not None else MIN_GUARD_MS // count
    reads = [
        HoldRead("full", report_, page, MIN_GUARD_MS - step * (count - 1 - i))
        for i, page in enumerate(pages)
    ]
    return held(reads)


def inert(element: Element, **unread: bool | None) -> PatternRead:
    """The element's pattern read with every interactive pattern absent (or as given)."""
    patterns: dict[str, bool | None] = dict.fromkeys(
        ("invoke", "toggle", "selection", "expand", "value"), False
    )
    patterns.update(unread)
    return PatternRead(
        role=element.role, name=element.name, runtime_id=element.runtime_id, **patterns
    )


def send_world(
    how: str,
    *later: Any,  # Any: ActionDoc
    holds: Sequence[HeldWatch] | None = None,
) -> World:
    """The send's text typed, then the declared send (`enter` or `click`), then `later`; the
    composer is in the thread's form; `holds` scripted (default: the bubble appears, proving)."""
    if how == "enter":
        world = _typed_then(DECLARED_SEND, *later, screen=thread_page())
    else:
        base = thread_page(_inner())
        world = _inner_then(_send_click(INNER_SEND), *later, screen=base)
    page = world.screen
    world.holds = list(holds) if holds is not None else [hold_of(page, sent_with(page))]
    return world


def sent_with(page: Observed, *extra: Element) -> Observed:
    """`page` once the bubble appeared (and `extra`)."""
    return with_elements(page, BUBBLE, BUBBLE_TEXT, *extra)


def composer(how: str) -> Element:
    return MESSAGE if how == "enter" else INNER


def send_gate(root: Path, how: str = "enter", *later: Any, **kw: Any) -> Gate:  # Any: fields
    """A gate over `send_world`, the bubble's Text read inert and the composer raw-empty."""
    holds = kw.pop("holds", None)
    gate = gate_for(send_world(how, *later, holds=holds), root, **kw)
    gate.patterns.setdefault(BUBBLE_TEXT.runtime_id, inert(BUBBLE_TEXT))
    gate.raw_values.setdefault(composer(how).runtime_id, EMPTY_RAW)
    return gate
