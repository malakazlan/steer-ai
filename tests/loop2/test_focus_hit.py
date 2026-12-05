"""[V2.122] SL-02, [V2.124], [V2.125]: a v2 focus is a physical click at the centre of the target's
visible area, and v1's hit test accepts any element inside the target. On a Document (a page, an
iframe, a rich composer) that point can be a link or a button. In the v2 loop a focus goes only
to a target editable by a live read (else `focus_needs_field` before any cursor move), and is
sent only when the element at the click point is the target itself (or a ComboBox's own Edit) or
a non-interactive text descendant of it, on the live tree as on the snapshot; otherwise nothing
is sent, with the closed detail `focus_would_activate`, and nothing is clicked elsewhere. v1's
click is unchanged.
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
    editable_target,
    focus_hit,
)
from steerai.loop2.loop import ActResult
from steerai.loop2.runner import run_task
from steerai.loop2.turn_trace import ACT_DETAILS, closed
from steerai.world.effects import Observed
from steerai.world.elements import Box, Element
from steerai.world.model import Snapshot
from tests.action.fakes import TYPE_IDS, FakeHandle
from tests.loop2.test_act_port import Clock, Desk, World, _dispatch, _real_executors
from tests.loop2.test_step_flag import STEP4
from tests.loop2.world_fakes import DOC, act, decision, observed, task
from tests.loop2.world_fakes import World as RunWorld

CENTRE = (60, 30)
"""The centre of the live rectangle the fake handles report (`fakes.BOX`), where v1 aims."""


def _el(eid: int, role: str, name: str, parent: int | None, box: Box) -> Element:
    return Element(
        id=eid,
        depth=0 if parent is None else 1,
        role=role,
        name=name,
        box=box,
        runtime_id=(7, eid),
        parent_id=parent,
    )


PAGE_DOC = _el(1, "Document", "Inbox", None, (0, 0, 1000, 1000))
"""The focus target: a composer's Document (editable unless a test says otherwise)."""
LINK = _el(2, "Hyperlink", "Delete all", 1, (0, 100, 400, 140))
LINK_TEXT = _el(3, "Text", "Delete all", 2, (10, 105, 200, 135))
PARA = _el(4, "Group", "", 1, (0, 200, 400, 240))
PARA_TEXT = _el(5, "Text", "Hello", 4, (10, 205, 200, 235))
TEXT = _el(6, "Text", "Welcome", 1, (0, 300, 400, 340))
INNER_DOC = _el(7, "Document", "Message body", 1, (0, 400, 400, 440))
BUTTON = _el(8, "Button", "Send", 1, (0, 500, 400, 540))
SEARCH = _el(9, "Edit", "Search", 1, (0, 600, 400, 640))
CLEAR = _el(10, "Button", "Clear", 9, (350, 605, 395, 635))
SEARCH_TEXT = _el(11, "Text", "Search", 9, (10, 605, 200, 635))
COMBO = _el(12, "ComboBox", "Size", 1, (0, 700, 400, 740))
COMBO_EDIT = _el(13, "Edit", "Size", 12, (0, 700, 350, 740))
COMBO_OPEN = _el(14, "Button", "Open", 12, (350, 700, 400, 740))
ITEM = _el(15, "ListItem", "Large", 1, (0, 800, 400, 840))
ITEM_TEXT = _el(16, "Text", "Large", 15, (10, 805, 200, 835))
OVERLAY = _el(17, "Group", "", 1, (500, 0, 1000, 500))
"""An unnamed layer over the Document's upper right: a hit on the Document there is suspect."""
ELEMENTS = [
    PAGE_DOC, LINK, LINK_TEXT, PARA, PARA_TEXT, TEXT, INNER_DOC, BUTTON, SEARCH, CLEAR,
    SEARCH_TEXT, COMBO, COMBO_EDIT, COMBO_OPEN, ITEM, ITEM_TEXT, OVERLAY,
]  # fmt: skip
OUTSIDE = (8, 99)
"""A RuntimeId that is in no snapshot."""
FREE = (900, 900)
"""A point of the Document that no descendant holds."""


def _mid(element: Element) -> tuple[int, int]:
    left, top, right, bottom = element.box
    return (left + right) // 2, (top + bottom) // 2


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
BY_ID = {e.id: e for e in ELEMENTS}
PATTERNS_OF: dict[int, frozenset[str]] = {
    PAGE_DOC.id: frozenset({"value"}),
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
EDITABLE = {PAGE_DOC.id, SEARCH.id, COMBO_EDIT.id, INNER_DOC.id}


class Live:
    """The live reads the rules use: patterns, editability and the raw-view parent; each
    defaults to what the snapshot says, a test overrides one, and every read is recorded."""

    def __init__(
        self,
        patterns: dict[int, frozenset[str] | None] | None = None,
        editable: dict[int, bool | None] | None = None,
        parents: dict[int, tuple[int, ...] | None] | None = None,
        text: dict[int, bool | None] | None = None,
    ) -> None:
        self.patterns = patterns or {}
        self.editable = editable or {}
        self.text = text or {}
        self.parents = parents or {}
        self.read: list[int] = []
        self.parent_reads: list[int] = []

    def read_patterns(self, element: Element) -> frozenset[str] | None:
        self.read.append(element.id)
        if element.id in self.patterns:
            return self.patterns[element.id]
        return PATTERNS_OF.get(element.id, frozenset())

    def read_editable(self, element: Element) -> bool | None:
        if element.id in self.editable:
            return self.editable[element.id]
        return element.id in EDITABLE

    def read_has_text(self, element: Element) -> bool | None:
        return self.text.get(element.id, element.role in {"Edit", "Document", "ComboBox"})

    def read_live_parent(self, element: Element) -> tuple[int, ...] | None:
        self.parent_reads.append(element.id)
        if element.id in self.parents:
            return self.parents[element.id]
        parent = BY_ID.get(element.parent_id) if element.parent_id is not None else None
        return None if parent is None else parent.runtime_id


def _check(
    target: Element,
    hit: Element | tuple[int, ...],
    live: Live | None = None,
    point: tuple[int, int] | None = None,
) -> str | None:
    rid = hit.runtime_id if isinstance(hit, Element) else hit
    at = point or (_mid(hit) if isinstance(hit, Element) and hit != target else FREE)
    return focus_hit(target, SNAP, live or Live())(rid, at)


# ---- [V2.125]: only an editable target is focused -------------------------------------------


@pytest.mark.parametrize(
    ("target", "live", "editable"),
    [
        (SEARCH, Live(), True),  # an Edit: Value present, not read-only
        (PAGE_DOC, Live(), True),  # a composer body: Value present, not read-only
        (COMBO, Live(), True),  # its own Edit is editable
        (SEARCH, Live(editable={SEARCH.id: False}), False),  # read-only (a picker)
        (SEARCH, Live(editable={SEARCH.id: None}), False),  # unread
        (PAGE_DOC, Live(editable={PAGE_DOC.id: False}), False),  # a page-root Document
        (COMBO, Live(editable={COMBO_EDIT.id: False}), False),
        (BUTTON, Live(), False),
        (TEXT, Live(), False),
    ],
)
def test_only_a_target_editable_by_a_live_read_is_focused(
    target: Element, live: Live, editable: bool
) -> None:
    assert editable_target(target, SNAP, live) is editable


ALONE = _el(40, "ComboBox", "Search", 1, (500, 900, 900, 940))
"""Measured in Chromium: `<input list>`, `<input role=combobox>`, `<select>` and a `div` combobox
are all ComboBoxes with no child Edit and Value present, not read-only."""
ALONE_SNAP = _snapshot([PAGE_DOC, ALONE])


@pytest.mark.parametrize(
    ("editable", "text", "expected"),
    [
        (True, True, True),  # an editable combobox (datalist, ARIA combobox): Text pattern
        (True, False, False),  # select-like: no Text pattern
        (True, None, False),  # the Text pattern unread
        (False, True, False),  # read-only
        (None, True, False),  # Value unread
    ],
)
def test_a_combobox_without_an_own_edit_is_editable_only_with_a_text_pattern(
    editable: bool | None, text: bool | None, expected: bool
) -> None:
    """Measured: the Text pattern (and TextEdit) is present on Chromium's editable comboboxes
    and absent on `<select>` and a `div` combobox; Microsoft: a control "that enables the user
    to enter text" should support Text."""
    live = Live(editable={ALONE.id: editable}, text={ALONE.id: text})
    assert editable_target(ALONE, ALONE_SNAP, live) is expected


def test_an_own_edit_still_makes_a_combobox_editable_without_reading_its_text() -> None:
    live = Live(text={COMBO.id: False})
    assert editable_target(COMBO, SNAP, live) is True


def test_a_focus_on_a_combobox_with_no_child_is_hit_on_itself() -> None:
    assert focus_hit(ALONE, ALONE_SNAP, Live())(ALONE.runtime_id, _mid(ALONE)) is None


# ---- the click-point rule inside an editable target ------------------------------------------


@pytest.mark.parametrize(
    ("target", "hit", "point"),
    [
        (PAGE_DOC, PAGE_DOC, FREE),  # the target itself, where no descendant lies
        (PAGE_DOC, TEXT, None),  # its own static text
        (PAGE_DOC, PARA_TEXT, None),  # text inside a plain paragraph
        (PAGE_DOC, INNER_DOC, None),  # an editable inner Document (caret)
        (SEARCH, SEARCH, (300, 620)),
        (SEARCH, SEARCH_TEXT, None),
        (COMBO, COMBO_EDIT, None),  # where keys for a ComboBox go, as today
    ],
)
def test_a_focus_is_sent_on_the_target_or_its_plain_text(
    target: Element, hit: Element, point: tuple[int, int] | None
) -> None:
    assert _check(target, hit, point=point) is None


@pytest.mark.parametrize(
    ("target", "hit"),
    [
        (PAGE_DOC, LINK),  # SL-02: a link at the Document's centre
        (PAGE_DOC, LINK_TEXT),  # the link's own text: clicking it follows the link
        (PAGE_DOC, BUTTON),
        (PAGE_DOC, SEARCH),  # another field: an interactive role
        (PAGE_DOC, PARA),  # a Group is not a text hit
        (PAGE_DOC, ITEM_TEXT),  # inside a selectable item
        (SEARCH, CLEAR),  # the clear button inside an Edit
        (COMBO, COMBO_OPEN),  # the drop-down button
        (PAGE_DOC, OUTSIDE),  # in no snapshot: unknown is never plain
    ],
)
def test_a_focus_that_would_click_something_interactive_is_refused(
    target: Element, hit: Element | tuple[int, ...]
) -> None:
    assert _check(target, hit) == FOCUS_WOULD_ACTIVATE


def test_fh02_a_hit_on_the_target_where_a_descendant_lies_is_refused() -> None:
    """[V2.125] FH-02: the live hit says the target, the snapshot says a descendant holds the
    point: an unexposed layer would take the click."""
    assert _check(PAGE_DOC, PAGE_DOC, point=_mid(OVERLAY)) == FOCUS_WOULD_ACTIVATE
    assert _check(SEARCH, SEARCH, point=_mid(CLEAR)) == FOCUS_WOULD_ACTIVATE
    assert _check(COMBO, COMBO, point=_mid(COMBO_EDIT)) == FOCUS_WOULD_ACTIVATE


def test_fh03_a_document_inside_must_itself_be_editable() -> None:
    """[V2.125] FH-03: an iframe or page Document inside the target is not a caret."""
    not_editable = Live(editable={INNER_DOC.id: False})
    assert _check(PAGE_DOC, INNER_DOC, not_editable) == FOCUS_WOULD_ACTIVATE
    unread = Live(editable={INNER_DOC.id: None})
    assert _check(PAGE_DOC, INNER_DOC, unread) == FOCUS_WOULD_ACTIVATE


def test_fh03_a_document_on_the_chain_must_be_editable() -> None:
    frame = _el(30, "Document", "Frame", 1, (0, 900, 400, 990))
    inner = _el(31, "Text", "inside", 30, (10, 905, 200, 985))
    snap = _snapshot([*ELEMENTS, frame, inner])
    live = Live(editable={30: False})
    BY_ID.update({30: frame, 31: inner})
    try:
        assert focus_hit(PAGE_DOC, snap, live)(inner.runtime_id, _mid(inner)) == (
            FOCUS_WOULD_ACTIVATE
        )
        assert (
            focus_hit(PAGE_DOC, snap, Live(editable={30: True}))(inner.runtime_id, _mid(inner))
            is None
        )
    finally:
        del BY_ID[30], BY_ID[31]


@pytest.mark.parametrize(
    ("node", "parent"),
    [
        (PARA_TEXT, (7, 99)),  # a live wrapper the snapshot does not hold
        (PARA, (7, 6)),  # a live parent that differs from the snapshot's
        (PARA_TEXT, None),  # unread
    ],
)
def test_fh06_the_live_chain_must_agree_with_the_snapshot(
    node: Element, parent: tuple[int, ...] | None
) -> None:
    """[V2.125] FH-06/FH-08: the chain is walked on the live raw view too."""
    live = Live(parents={node.id: parent})
    assert _check(PAGE_DOC, PARA_TEXT, live) == FOCUS_WOULD_ACTIVATE


def test_the_live_chain_is_read_from_the_hit_up_to_the_target() -> None:
    live = Live()
    assert _check(PAGE_DOC, PARA_TEXT, live) is None
    assert live.parent_reads == [PARA_TEXT.id, PARA.id]
    assert live.read == [PARA_TEXT.id, PARA.id]


@pytest.mark.parametrize("pattern", sorted(PATTERNS - {"value"}))
def test_any_acting_pattern_on_the_hit_text_refuses(pattern: str) -> None:
    """A Text with Invoke is a clickable span; any acting pattern, read live, refuses."""
    live = Live(patterns={TEXT.id: frozenset({pattern})})
    assert _check(PAGE_DOC, TEXT, live) == FOCUS_WOULD_ACTIVATE


@pytest.mark.parametrize("pattern", sorted(PATTERNS - {"value"}))
def test_an_acting_ancestor_between_the_hit_and_the_target_refuses(pattern: str) -> None:
    """A clickable div (a Group with Invoke) around plain text: the click activates it."""
    live = Live(patterns={PARA.id: frozenset({pattern})})
    assert _check(PAGE_DOC, PARA_TEXT, live) == FOCUS_WOULD_ACTIVATE


def test_value_on_text_refuses() -> None:
    """Microsoft: a Text never supports Value (an editable one is an Edit)."""
    live = Live(patterns={TEXT.id: frozenset({"value"})})
    assert _check(PAGE_DOC, TEXT, live) == FOCUS_WOULD_ACTIVATE


def test_an_interactive_role_refuses_without_any_pattern() -> None:
    """Chromium exposes some buttons without Invoke (#149): the role alone refuses."""
    live = Live(patterns={LINK.id: frozenset(), LINK_TEXT.id: frozenset()})
    assert _check(PAGE_DOC, LINK_TEXT, live) == FOCUS_WOULD_ACTIVATE


def test_an_unread_pattern_refuses() -> None:
    assert _check(PAGE_DOC, PARA_TEXT, Live(patterns={PARA_TEXT.id: None})) == (
        FOCUS_WOULD_ACTIVATE
    )
    assert _check(PAGE_DOC, PARA_TEXT, Live(patterns={PARA.id: None})) == FOCUS_WOULD_ACTIVATE


def test_the_target_and_its_own_keys_are_not_pattern_read() -> None:
    live = Live()
    assert _check(COMBO, COMBO_EDIT, live) is None
    assert _check(PAGE_DOC, PAGE_DOC, live) is None
    assert live.read == []
    assert live.parent_reads == [COMBO_EDIT.id]  # its own Edit still sits under it, live


def test_a_hit_listed_twice_refuses() -> None:
    twin = dataclasses.replace(TEXT, id=99)
    snap = _snapshot([*ELEMENTS, twin])
    assert focus_hit(PAGE_DOC, snap, Live())(TEXT.runtime_id, _mid(TEXT)) == (FOCUS_WOULD_ACTIVATE)


def test_a_hit_not_under_the_target_refuses() -> None:
    """v1's hit test already refuses it; the rule never passes it on its own."""
    assert _check(SEARCH, TEXT) == FOCUS_WOULD_ACTIVATE


def test_the_detail_is_closed_for_the_trace() -> None:
    assert FOCUS_WOULD_ACTIVATE in ACT_DETAILS


# ---- the executor: only a click carries the rule, v1's default is none -----------------------


def test_only_a_click_carries_a_hit_check_and_v1s_default_is_none() -> None:
    assert PhysicalAction("click", 1).hit_check is None
    with pytest.raises(ValueError, match="hit_check goes with click"):
        PhysicalAction("type", 1, text="x", hit_check=lambda _hit, _at: None)


# ---- the act port over v1's real physical executor (the reproduction) --------------------------


def _rig(hits: list[tuple[int, ...]], live: Live | None = None) -> tuple[ActPort, Any]:
    semantic, physical = _real_executors(guarded=True)
    inputs = physical._inputs._inner  # the FakeInput behind the guard
    inputs.hits = hits
    world = LiveWorld(observed_of(SNAP), live or Live())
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


class LiveWorld(World):
    def __init__(self, last: Observed, live: Live) -> None:
        super().__init__(last)
        self.live = live

    def read_patterns(self, element: Element) -> frozenset[str] | None:
        return self.live.read_patterns(element)

    def read_editable(self, element: Element) -> bool | None:
        return self.live.read_editable(element)

    def read_has_text(self, element: Element) -> bool | None:
        return self.live.read_has_text(element)

    def read_live_parent(self, element: Element) -> tuple[int, ...] | None:
        return self.live.read_live_parent(element)


@pytest.mark.parametrize(
    "live",
    [Live(editable={PAGE_DOC.id: False}), Live(editable={PAGE_DOC.id: None})],
    ids=["page_root", "unread"],
)
def test_a_focus_on_a_document_that_is_not_editable_moves_nothing(live: Live) -> None:
    """[V2.125]: a page-root Document (measured: Value read-only) is refused with the existing
    `focus_needs_field`, before any cursor move or hit read."""
    port, inputs = _rig([TEXT.runtime_id], live)
    reads: list[tuple[int, int]] = []

    def counted(x: int, y: int) -> tuple[int, ...]:
        reads.append((x, y))
        return TEXT.runtime_id

    inputs.runtime_id_at = counted
    result = port.act(_dispatch("focus", PAGE_DOC))
    assert result.delivery is Delivery.NOT_DELIVERED
    assert result.action.code is ErrorCode.GATE_BLOCKED
    assert result.action.evidence["detail"] == "focus_needs_field"
    assert inputs.moves == []
    assert inputs.clicks == []
    assert reads == []


def test_fh11_the_last_look_reads_where_the_cursor_actually_is() -> None:
    """[V2.125] FH-11: the cursor landed 1 px off the planned point (inside v1's tolerance);
    there the element is a link, at the planned point it is plain text."""
    port, inputs = _rig([TEXT.runtime_id])
    inputs.cursor_override = (CENTRE[0] + 1, CENTRE[1])
    under = {CENTRE: TEXT.runtime_id, inputs.cursor_override: LINK.runtime_id}
    inputs.runtime_id_at = lambda x, y: under[(x, y)]
    result = port.act(_dispatch("focus", PAGE_DOC))
    assert inputs.clicks == []
    assert result.action.evidence["detail"] == FOCUS_WOULD_ACTIVATE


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

    class Sliding(Live):
        def read_patterns(self, element: Element) -> frozenset[str] | None:
            seen = super().read_patterns(element)
            if self.read.count(TEXT.id) == on_read:
                inputs.hits = [LINK.runtime_id]  # a link slides under the point now
            return seen

    port, inputs = _rig([TEXT.runtime_id], Sliding())
    result = port.act(_dispatch("focus", PAGE_DOC))
    assert inputs.clicks == []
    assert result.delivery is Delivery.NOT_DELIVERED
    assert result.action.evidence["detail"] == "target_moved"


def test_fh11_the_click_goes_where_the_cursor_was_checked() -> None:
    """[V2.125] FH-11, the other half: with a hit check, the button goes down at the cursor
    position the last look verified, not at the planned point 1 px away."""
    port, inputs = _rig([TEXT.runtime_id])
    inputs.cursor_override = (CENTRE[0] + 1, CENTRE[1])
    port.act(_dispatch("focus", PAGE_DOC))
    assert inputs.clicks == [inputs.cursor_override]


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
def test_the_runner_shows_a_not_editable_target_as_focus_needs_field(step: Literal[3, 4]) -> None:
    """[V2.125]: the act port's refusal shows the model the token the runner's role rule shows
    (`refused:focus_needs_field`), so step 3's wording does not change; the trace keeps it as
    the detail of `not_delivered`."""
    refused = ActResult(
        ActionResult(
            "click",
            Delivery.NOT_DELIVERED,
            code=ErrorCode.GATE_BLOCKED,
            evidence={"detail": "focus_needs_field"},
        ),
        None,
    )
    world = RunWorld([decision(act("focus", target=DOC.id), first=True)], results=[refused])
    records: list[Mapping[str, Any]] = []  # Any: JSON
    ports: Any = dataclasses.replace(world.ports(), turn_trace=records.append)
    if step == 4:
        ports = dataclasses.replace(ports, step4=STEP4)
    run_task(dataclasses.replace(task(), step=step), ports)
    assert f"refused:focus_needs_field:{DOC.id}" in world.views[1].history
    refusals = [r for record in records for r in record["refusals"]]
    assert {"refusal": "not_delivered", "detail": "focus_needs_field"} in refusals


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
