"""[V2.122] SL-02: a v2 focus is a physical click at the centre of the target's visible area, and
v1's hit test accepts any element inside the target. On a Document (a FIELD_ROLE: a page, an
iframe, a rich composer) that point can be a link or a button. In the v2 loop a focus is sent
only when the element at the click point is the target itself (or a ComboBox's own Edit, where
keys for it go) or a non-interactive text descendant of it; otherwise nothing is sent, with the
closed detail `focus_would_activate`, and nothing is clicked elsewhere. v1's click is unchanged.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from typing import Any, Literal

import pytest

from steerai.action.dispositions import ActionResult, Delivery
from steerai.action.physical import PhysicalAction
from steerai.errors import ErrorCode
from steerai.loop2.act_port import ActPort
from steerai.loop2.focus_hit import (
    FOCUS_WOULD_ACTIVATE,
    PATTERNS,
    focus_hit,
)
from steerai.loop2.loop import ActResult
from steerai.loop2.runner import run_task
from steerai.loop2.turn_trace import ACT_DETAILS, closed
from steerai.world.effects import Observed
from steerai.world.elements import Element
from steerai.world.model import Snapshot
from tests.action.fakes import BOX, TYPE_IDS, FakeHandle
from tests.loop2.test_act_port import Clock, Desk, World, _dispatch, _real_executors
from tests.loop2.test_step_flag import STEP4
from tests.loop2.world_fakes import DOC, act, decision, observed, task
from tests.loop2.world_fakes import World as RunWorld

CENTRE = (60, 30)
"""The centre of `BOX`, where v1 aims the focus click."""


def _el(eid: int, role: str, name: str, parent: int | None) -> Element:
    return Element(
        id=eid,
        depth=0 if parent is None else 1,
        role=role,
        name=name,
        box=BOX,
        runtime_id=(7, eid),
        parent_id=parent,
    )


PAGE_DOC = _el(1, "Document", "Inbox", None)
LINK = _el(2, "Hyperlink", "Delete all", 1)
LINK_TEXT = _el(3, "Text", "Delete all", 2)
PARA = _el(4, "Group", "", 1)
PARA_TEXT = _el(5, "Text", "Hello", 4)
TEXT = _el(6, "Text", "Welcome", 1)
INNER_DOC = _el(7, "Document", "Message body", 1)
BUTTON = _el(8, "Button", "Send", 1)
SEARCH = _el(9, "Edit", "Search", 1)
CLEAR = _el(10, "Button", "Clear", 9)
SEARCH_TEXT = _el(11, "Text", "Search", 9)
COMBO = _el(12, "ComboBox", "Size", 1)
COMBO_EDIT = _el(13, "Edit", "Size", 12)
COMBO_OPEN = _el(14, "Button", "Open", 12)
ITEM = _el(15, "ListItem", "Large", 1)
ITEM_TEXT = _el(16, "Text", "Large", 15)
ELEMENTS = [
    PAGE_DOC, LINK, LINK_TEXT, PARA, PARA_TEXT, TEXT, INNER_DOC, BUTTON, SEARCH, CLEAR,
    SEARCH_TEXT, COMBO, COMBO_EDIT, COMBO_OPEN, ITEM, ITEM_TEXT,
]  # fmt: skip
OUTSIDE = (8, 99)
"""A RuntimeId that is in no snapshot."""


def _snapshot(elements: list[Element] = ELEMENTS) -> Snapshot:
    handles = [
        FakeHandle(control_type=TYPE_IDS.get(e.role, 50020), name=e.name, patterns=set())
        for e in elements
    ]
    return Snapshot(
        id="s1",
        hwnd=0x10,
        process="browser.exe",
        title="t",
        taken_at=0.0,
        elements=elements,
        node_count=len(elements),
        stable=True,
        pid=777,
        handles=handles,
    )


SNAP = _snapshot()
PATTERNS_OF: dict[int, frozenset[str]] = {
    LINK.id: frozenset({"invoke", "value"}),
    BUTTON.id: frozenset({"invoke"}),
    SEARCH.id: frozenset({"value"}),
    CLEAR.id: frozenset({"invoke"}),
    COMBO.id: frozenset({"expand_collapse", "value"}),
    COMBO_EDIT.id: frozenset({"value"}),
    COMBO_OPEN.id: frozenset({"invoke"}),
    ITEM.id: frozenset({"selection_item"}),
    INNER_DOC.id: frozenset({"value"}),
}


class Patterns:
    """The live pattern read: what each element exposes now, every call recorded."""

    def __init__(self, overrides: dict[int, frozenset[str] | None] | None = None) -> None:
        self.overrides = overrides or {}
        self.read: list[int] = []

    def __call__(self, element: Element) -> frozenset[str] | None:
        self.read.append(element.id)
        if element.id in self.overrides:
            return self.overrides[element.id]
        return PATTERNS_OF.get(element.id, frozenset())


def _check(target: Element, hit: tuple[int, ...], patterns: Patterns | None = None) -> str | None:
    return focus_hit(target, SNAP, patterns or Patterns())(hit)


# ---- the rule ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("target", "hit"),
    [
        (PAGE_DOC, PAGE_DOC.runtime_id),  # the target itself
        (PAGE_DOC, TEXT.runtime_id),  # its own static text
        (PAGE_DOC, PARA_TEXT.runtime_id),  # text inside a plain paragraph
        (PAGE_DOC, INNER_DOC.runtime_id),  # a rich composer's own Document (caret)
        (SEARCH, SEARCH.runtime_id),
        (SEARCH, SEARCH_TEXT.runtime_id),
        (COMBO, COMBO.runtime_id),
        (COMBO, COMBO_EDIT.runtime_id),  # where keys for a ComboBox go, as today
    ],
)
def test_a_focus_is_sent_on_the_target_or_its_plain_text(
    target: Element, hit: tuple[int, ...]
) -> None:
    assert _check(target, hit) is None


@pytest.mark.parametrize(
    ("target", "hit"),
    [
        (PAGE_DOC, LINK.runtime_id),  # SL-02: a link at the Document's centre
        (PAGE_DOC, LINK_TEXT.runtime_id),  # the link's own text: clicking it follows the link
        (PAGE_DOC, BUTTON.runtime_id),
        (PAGE_DOC, SEARCH.runtime_id),  # another field: an interactive role
        (PAGE_DOC, PARA.runtime_id),  # a Group is not a text hit
        (PAGE_DOC, ITEM_TEXT.runtime_id),  # inside a selectable item
        (SEARCH, CLEAR.runtime_id),  # the clear button inside an Edit
        (COMBO, COMBO_OPEN.runtime_id),  # the drop-down button
        (PAGE_DOC, OUTSIDE),  # in no snapshot: unknown is never plain
    ],
)
def test_a_focus_that_would_click_something_interactive_is_refused(
    target: Element, hit: tuple[int, ...]
) -> None:
    assert _check(target, hit) == FOCUS_WOULD_ACTIVATE


@pytest.mark.parametrize("pattern", sorted(PATTERNS - {"value"}))
def test_any_acting_pattern_on_the_hit_text_refuses(pattern: str) -> None:
    """A Text with Invoke is a clickable span; any acting pattern, read live, refuses."""
    patterns = Patterns({TEXT.id: frozenset({pattern})})
    assert _check(PAGE_DOC, TEXT.runtime_id, patterns) == FOCUS_WOULD_ACTIVATE


@pytest.mark.parametrize("pattern", sorted(PATTERNS - {"value"}))
def test_an_acting_ancestor_between_the_hit_and_the_target_refuses(pattern: str) -> None:
    """A clickable div (a Group with Invoke) around plain text: the click activates it."""
    patterns = Patterns({PARA.id: frozenset({pattern})})
    assert _check(PAGE_DOC, PARA_TEXT.runtime_id, patterns) == FOCUS_WOULD_ACTIVATE


def test_value_on_text_refuses_but_value_on_an_inner_document_is_a_caret() -> None:
    """Microsoft: a Text never supports Value (an editable one is an Edit); a Document with
    Value is a rich composer's body, where a click places the caret."""
    on_text = Patterns({TEXT.id: frozenset({"value"})})
    assert _check(PAGE_DOC, TEXT.runtime_id, on_text) == FOCUS_WOULD_ACTIVATE
    assert _check(PAGE_DOC, INNER_DOC.runtime_id) is None


def test_an_interactive_role_refuses_without_any_pattern() -> None:
    """Chromium exposes some buttons without Invoke (#149): the role alone refuses."""
    patterns = Patterns({LINK.id: frozenset(), LINK_TEXT.id: frozenset()})
    assert _check(PAGE_DOC, LINK_TEXT.runtime_id, patterns) == FOCUS_WOULD_ACTIVATE


def test_an_unread_pattern_refuses() -> None:
    patterns = Patterns({PARA_TEXT.id: None})
    assert _check(PAGE_DOC, PARA_TEXT.runtime_id, patterns) == FOCUS_WOULD_ACTIVATE
    patterns = Patterns({PARA.id: None})
    assert _check(PAGE_DOC, PARA_TEXT.runtime_id, patterns) == FOCUS_WOULD_ACTIVATE


def test_the_target_and_its_own_keys_are_not_read() -> None:
    """The target is the element the gate rated: the rule is about what lies inside it."""
    patterns = Patterns()
    assert _check(COMBO, COMBO_EDIT.runtime_id, patterns) is None
    assert _check(PAGE_DOC, PAGE_DOC.runtime_id, patterns) is None
    assert patterns.read == []


def test_the_chain_is_read_from_the_hit_up_to_the_target_only() -> None:
    patterns = Patterns()
    assert _check(PAGE_DOC, PARA_TEXT.runtime_id, patterns) is None
    assert patterns.read == [PARA_TEXT.id, PARA.id]


def test_a_hit_listed_twice_refuses() -> None:
    twin = dataclasses.replace(TEXT, id=99)
    snap = _snapshot([*ELEMENTS, twin])
    assert focus_hit(PAGE_DOC, snap, Patterns())(TEXT.runtime_id) == FOCUS_WOULD_ACTIVATE


def test_a_hit_not_under_the_target_refuses() -> None:
    """v1's hit test already refuses it; the rule never passes it on its own."""
    assert _check(SEARCH, TEXT.runtime_id) == FOCUS_WOULD_ACTIVATE


def test_the_detail_is_closed_for_the_trace() -> None:
    assert FOCUS_WOULD_ACTIVATE in ACT_DETAILS


# ---- the executor: only a click carries the rule, v1's default is none -----------------------


def test_only_a_click_carries_a_hit_check_and_v1s_default_is_none() -> None:
    assert PhysicalAction("click", 1).hit_check is None
    with pytest.raises(ValueError, match="hit_check goes with click"):
        PhysicalAction("type", 1, text="x", hit_check=lambda _hit: None)


# ---- the act port over v1's real physical executor (the reproduction) --------------------------


def _rig(hits: list[tuple[int, ...]], patterns: Patterns | None = None) -> tuple[ActPort, Any]:
    semantic, physical = _real_executors(guarded=True)
    inputs = physical._inputs._inner  # the FakeInput behind the guard
    inputs.hits = hits
    world = PatternWorld(observed_of(SNAP), patterns or Patterns())
    clock = Clock()
    port = ActPort(
        world=world,
        semantic=semantic,
        physical=physical,
        desk=Desk(focus=PAGE_DOC.runtime_id),
        interrupted=lambda: None,
        clock=clock,
        wall_left=lambda: 60.0,
        pause=clock.pause,
    )
    return port, inputs


def observed_of(snapshot: Snapshot) -> Observed:
    return dataclasses.replace(observed(), snapshot=snapshot)


class PatternWorld(World):
    def __init__(self, last: Observed, patterns: Patterns) -> None:
        super().__init__(last)
        self.reader = patterns

    def read_patterns(self, element: Element) -> frozenset[str] | None:
        return self.reader(element)


def test_a_focus_on_a_document_whose_centre_is_a_link_clicks_nothing() -> None:
    """SL-02 reproduced: before [V2.122] the click went to the link at the centre."""
    port, inputs = _rig([LINK_TEXT.runtime_id])
    result = port.act(_dispatch("focus", PAGE_DOC))
    assert inputs.moves == []  # refused at admission: the cursor never moved
    assert inputs.clicks == []
    assert result.delivery is Delivery.NOT_DELIVERED
    assert result.action.code is ErrorCode.GATE_BLOCKED
    assert result.action.evidence["detail"] == FOCUS_WOULD_ACTIVATE
    assert result.read_back is None


def test_a_link_that_slides_under_the_point_by_the_last_look_clicks_nothing() -> None:
    """Admission saw plain text; the last look before the button goes down sees the link."""
    port, inputs = _rig([TEXT.runtime_id, TEXT.runtime_id, LINK.runtime_id])  # read, re-read
    result = port.act(_dispatch("focus", PAGE_DOC))
    assert inputs.clicks == []
    assert result.action.evidence["detail"] == FOCUS_WOULD_ACTIVATE


@pytest.mark.parametrize("on_read", [1, 2])
def test_the_element_under_the_point_changing_during_the_check_clicks_nothing(
    on_read: int,
) -> None:
    """[V2.124] (c): the pattern reads take time; the point is read again after a passing
    check, so the gap before the button goes down is one read, as in v1. `on_read` 1: during
    admission's check; 2: during the last look's."""

    class Sliding(Patterns):
        def __call__(self, element: Element) -> frozenset[str] | None:
            seen = super().__call__(element)
            if self.read.count(TEXT.id) == on_read:
                inputs.hits = [LINK.runtime_id]  # a link slides under the point now
            return seen

    port, inputs = _rig([TEXT.runtime_id], Sliding())
    result = port.act(_dispatch("focus", PAGE_DOC))
    assert inputs.clicks == []
    assert result.delivery is Delivery.NOT_DELIVERED
    assert result.action.evidence["detail"] == "target_moved"


def test_a_focus_on_plain_text_inside_the_document_is_clicked() -> None:
    port, inputs = _rig([TEXT.runtime_id])
    port.act(_dispatch("focus", PAGE_DOC))
    assert inputs.clicks == [CENTRE]


def test_v1s_click_is_unchanged_a_link_inside_the_target_is_still_hit() -> None:
    """v1's own path: no hit check, any element inside the target is the target's."""
    _semantic, physical = _real_executors(guarded=False)
    inputs = physical._inputs
    inputs.hits = [LINK.runtime_id]
    reads: list[tuple[int, int]] = []
    read = inputs.runtime_id_at

    def counted(x: int, y: int) -> tuple[int, ...]:
        reads.append((x, y))
        hit: tuple[int, ...] = read(x, y)
        return hit

    inputs.runtime_id_at = counted
    result = physical.execute(PhysicalAction("click", PAGE_DOC.id), SNAP)
    assert inputs.clicks == [CENTRE]
    assert len(reads) == 3  # admission, last look, after the click: no re-read without a check
    assert result.delivery is Delivery.DELIVERED_UNVERIFIED


# ---- the runner: a refused focus at steps 3 and 4 -------------------------------------------


def _refused_focus() -> ActResult:
    sent_nothing = ActionResult(
        "focus",
        Delivery.NOT_DELIVERED,
        code=ErrorCode.GATE_BLOCKED,
        evidence={"detail": FOCUS_WOULD_ACTIVATE},
    )
    return ActResult(sent_nothing, None)


def _world() -> RunWorld:
    return RunWorld([decision(act("focus", target=DOC.id), first=True)], results=[_refused_focus()])


@pytest.mark.parametrize("step", [3, 4])
def test_the_runner_shows_a_refused_focus_as_not_delivered(step: Literal[3, 4]) -> None:
    """No new model-visible token ([V2.108]: step 3's wording is frozen): the history says
    `refused:not_delivered`, the trace keeps the closed detail, nothing was sent."""
    world = _world()
    records: list[Mapping[str, Any]] = []  # Any: JSON
    ports: Any = dataclasses.replace(world.ports(), turn_trace=records.append)
    if step == 4:
        ports = dataclasses.replace(ports, step4=STEP4)
    outcome = run_task(dataclasses.replace(task(), step=step), ports)
    history = world.views[1].history
    assert f"refused:not_delivered:{DOC.id}" in history
    assert not any(FOCUS_WOULD_ACTIVATE in line for line in history)
    assert all(closed(r) for r in records)
    refused = [r for record in records for r in record["refusals"]]
    assert {"refusal": "not_delivered", "detail": FOCUS_WOULD_ACTIVATE} in refused
    assert dict(outcome.refusals)["not_delivered"] >= 1
    assert [e for e in world.events if e == "watch"] == []
    assert outcome.status != "done"
