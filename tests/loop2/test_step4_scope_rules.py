"""4c.4c2c (packet v2-step4c4c2 O26-O30): the scope rules at step 4. GR-03 ([V2.118] (11)): a
foreign draft (a filled field Steer did not type, a value unread, or a secure field whose fill
state cannot be read) in an activation's [V2.22] submit scope raises it to R2 and it is asked
(`foreign_draft`). SL-03/SL-04 ([V2.122], [V2.135] Q12): an unnamed control activated while any
field of its scope Document holds text is R2 and refused `commit_target_unnamed`, never asked.
FH-07 ([V2.125]): no focus while the live focus sits in a field whose suggestion list is open.
[V2.133] (1): the runner reads editability live (`Step4Ports.read_editable`). [V2.134] note:
the send's own field is taken when that type is dispatched, not when it is classified. Step 3
is unchanged."""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any, get_args

import pytest

from steerai.action.dispositions import ActionResult, Delivery
from steerai.errors import ErrorCode
from steerai.loop2.decision import ActionDoc, Decision, SubgoalDoc
from steerai.loop2.loop import ActResult, RiskWhy, Step4Outcome, TaskOutcome
from steerai.loop2.runner import ASK_ROUTES, ROUTE_REASONS, _Run, run_task
from steerai.world.effects import Observed, ValueFact
from steerai.world.landmarks import Landmark
from tests.loop2.step4_fakes import TASK_ID, Gate, gate_for, on_disk, r2_spy
from tests.loop2.test_step3_commit_r1 import REPLY, REPLY_GOAL
from tests.loop2.test_step3_commit_r1 import _run as _run_step
from tests.loop2.test_step4_gate_refusals import (
    INNER_DOC,
    INNER_SEND,
    REPLY_BOX,
    _inner,
    _inner_then,
    _own_type,
    _send_click,
)
from tests.loop2.world_fakes import (
    FIELD,
    GO,
    PASSWORD,
    QUERY_PAGE,
    World,
    act,
    act_result,
    element,
    observed,
    report,
    task,
)

pytestmark = pytest.mark.usefixtures("r2_spy")
_ = r2_spy  # the fixture, imported for `usefixtures`

SEARCH = [SubgoalDoc(id="s2", desc="search", params={"text": "red shoes"}, closes="page")]
DRAFT = ValueFact(filled=True, digest="someone else's words")
"""A value Steer never typed (a prefilled field, another person's draft)."""
CLICK_GO = act("click", target=GO.id, subgoal="s2")
BOX = element(81, "Group", "Tools", (9, 81), 1)
TOOL = element(82, "Button", "Archive", (9, 82), 81)
ICON = element(83, "Button", "", (9, 83), 81)
"""A named and an unnamed control in their own narrow container."""
SIDE = element(84, "Group", "Side", (9, 84), 1)
NOTE = element(85, "Edit", "Note", (9, 85), 84)
"""A field in another narrow container of the same Document: outside the controls' [V2.22]
scope, inside their scope Document."""
COMBO = element(86, "ComboBox", "City", (9, 86), 1)


def _page(*extra: Any, focus: Any = FIELD, marks: bool = False) -> Observed:  # Any: elements
    seen = observed([*QUERY_PAGE, *extra], focus=focus.runtime_id, searchbox=False)
    if not marks:
        return seen
    landmarks: dict[tuple[int, ...], Landmark | None] = {
        e.runtime_id: None for e in seen.snapshot.elements
    }
    return dataclasses.replace(seen, landmarks=landmarks)


def _world(*actions: ActionDoc, screen: Observed, typed: bool = False) -> World:
    first = [act("type", target=FIELD.id, param="text", subgoal="s2")] if typed else []
    decisions = [Decision(subgoals=SEARCH, actions=first or [actions[0]])]
    decisions += [Decision(actions=[a]) for a in (actions if typed else actions[1:])]
    return World(decisions, effects=[report("content_changed") for _ in range(4)], screen=screen)


def _go(world: World, root: Path, **kw: Any) -> tuple[Gate, TaskOutcome]:  # Any: `Gate` fields
    gate = gate_for(world, root, **kw)
    outcome = run_task(dataclasses.replace(task(), step=4, id=TASK_ID), gate.full())
    gate.ledger.inner.close()
    return gate, outcome


def _s4(outcome: TaskOutcome) -> Step4Outcome:
    assert isinstance(outcome, Step4Outcome)
    return outcome


def _sent(world: World) -> list[str]:
    return [d.action.verb for d in world.dispatched]


def _refusals(outcome: TaskOutcome) -> dict[str, int]:
    return dict(outcome.refusals)


# ---- O26, GR-03: a foreign draft in an activation's submit scope is asked -------------------


def test_a_click_with_a_prefilled_field_in_its_form_is_asked_foreign_draft(tmp_path: Path) -> None:
    world = _world(CLICK_GO, screen=_page())
    world.values[FIELD.runtime_id] = DRAFT
    gate, outcome = _go(world, tmp_path, answers=["no"])
    (ask,) = gate.asks
    assert "foreign_draft" in ask.reasons
    assert "draft_filled" in ask.reasons  # [V2.168] (5) CB-06
    assert (ask.verb, ask.target_name, ask.params) == ("click", "Go", {})
    assert (outcome.status, outcome.reason) == ("blocked", "user_declined")
    assert _sent(world) == []
    assert dict(_s4(outcome).foreign_drafts) == {"filled": 1}


@pytest.mark.parametrize(
    ("delivery", "closed", "settled"),
    [
        (Delivery.DELIVERED_VERIFIED, "delivered_verified", True),
        (Delivery.DELIVERED_UNVERIFIED, "delivered_verified", True),
        (Delivery.DELIVERY_UNCERTAIN, "delivery_uncertain", False),
        (Delivery.NOT_DELIVERED, "not_delivered", True),
    ],
    ids=["verified", "unverified", "uncertain", "not_delivered"],
)
def test_a_foreign_draft_click_settles_on_its_reported_delivery(
    tmp_path: Path, delivery: Delivery, closed: str, settled: bool
) -> None:
    """[V2.159] (3): a plain activation has no wanted state: delivered (verified or not)
    settles, uncertain stays unsettled, not delivered releases; each close is counted."""
    world = _world(CLICK_GO, screen=_page())
    world.values[FIELD.runtime_id] = DRAFT
    code = ErrorCode.ELEMENT_NOT_ACTIONABLE if delivery is Delivery.NOT_DELIVERED else None
    result = act_result("click", delivery)
    if code is not None:
        result = ActResult(ActionResult(verb="click", delivery=delivery, code=code), None)
    world.results = [result]
    gate, outcome = _go(world, tmp_path)
    assert [d.risk for d in world.dispatched] == ["R2"]
    assert [o for _p, o in on_disk(tmp_path)] == [closed]
    assert dict(_s4(outcome).caution_closes) == {closed: 1}
    assert (_restart(tmp_path) is None) == settled
    assert len(gate.asks) == 1


def _restart(root: Path) -> object:
    """None when the next start is accepted, else its refusal."""
    from steerai.loop2.wal import V2Ledger, start  # noqa: PLC0415 - one helper
    from tests.loop2.test_wal import FAKE  # noqa: PLC0415

    opened = start(root, TASK_ID, codec=FAKE)
    if isinstance(opened, V2Ledger):
        opened.close()
        return None
    return opened


@pytest.mark.parametrize("unread", [True, False], ids=["value_unread", "secure"])
def test_a_field_of_unknown_fill_state_in_scope_raises_the_click(
    tmp_path: Path, unread: bool
) -> None:
    """[V2.118] (11): a secure field cannot be read, so it raises the activation too; an
    unread value fails closed the same way."""
    if unread:
        world = _world(CLICK_GO, screen=_page())
        world.values[FIELD.runtime_id] = None
    else:
        world = _world(CLICK_GO, screen=_page(PASSWORD))
    gate, outcome = _go(world, tmp_path, answers=["no"])
    assert len(gate.asks) == 1
    assert "foreign_draft" in gate.asks[0].reasons
    cause = "unread" if unread else "secure"
    assert f"draft_{cause}" in gate.asks[0].reasons  # [V2.168] (5) CB-06
    assert dict(_s4(outcome).foreign_drafts) == {cause: 1}


def test_steers_own_verified_text_is_not_a_foreign_draft(tmp_path: Path) -> None:
    """The search typed by its param, then its button: the query click, R1, never asked."""
    world = _world(CLICK_GO, screen=_page(), typed=True)
    world.screen = observed(QUERY_PAGE, focus=FIELD.runtime_id)
    gate, outcome = _go(world, tmp_path)
    assert _sent(world) == ["type", "click"]
    assert gate.asks == []
    assert dict(_s4(outcome).foreign_drafts) == {}


def test_a_click_with_empty_fields_in_scope_is_not_raised(tmp_path: Path) -> None:
    world = _world(CLICK_GO, screen=_page())
    gate, outcome = _go(world, tmp_path)
    assert _sent(world) == ["click"]
    assert gate.asks == []
    assert dict(_s4(outcome).foreign_drafts) == {}


def test_a_named_click_with_a_draft_outside_its_scope_is_not_raised(tmp_path: Path) -> None:
    world = _world(act("click", target=TOOL.id, subgoal="s2"),
                   screen=_page(BOX, TOOL, SIDE, NOTE, marks=True))  # fmt: skip
    world.values[NOTE.runtime_id] = DRAFT
    gate, _outcome = _go(world, tmp_path)
    assert _sent(world) == ["click"]
    assert gate.asks == []


def test_step_3_keeps_the_click_with_a_prefilled_field_as_it_was() -> None:
    world = _world(CLICK_GO, screen=_page())
    world.values[FIELD.runtime_id] = DRAFT
    _run_step(world, step=3)
    assert _sent(world) == ["click"]
    assert [d.risk for d in world.dispatched] == ["R0"]


def test_the_ask_routes_are_total_over_every_risk_why() -> None:
    """GR-12, [V2.129] (1): keyed by every `RiskWhy`, no default; a new why fails here until it
    has its row, and every route names its closed reason."""
    assert set(ASK_ROUTES) == set(get_args(RiskWhy))
    assert {why: r for why, r in ASK_ROUTES.items() if r is not None} == {
        "commit_declared": "declared_send",
        "deny_pattern": "state_verb_deny",
        "query_caution": "query_caution_enter",
        "foreign_draft": "foreign_draft",
    }
    assert set(ROUTE_REASONS) == {r for r in ASK_ROUTES.values() if r is not None}


# ---- O27, SL-03/SL-04: an unnamed control with text in its scope Document -------------------


@pytest.mark.parametrize("draft", ["foreign", "own"])
def test_an_unnamed_icon_click_with_a_draft_in_the_document_is_refused_unnamed(
    tmp_path: Path, draft: str
) -> None:
    """The draft sits outside the icon's [V2.22] scope, in the same Document: refused
    `commit_target_unnamed`, never asked, counted apart."""
    screen = _page(BOX, ICON, SIDE, NOTE, marks=True)
    if draft == "own":
        world = World(
            [Decision(subgoals=[SubgoalDoc(id="s2", desc="note", params={"text": "red shoes"},
                                           closes="page")],
                      actions=[act("type", target=NOTE.id, param="text", subgoal="s2")]),
             Decision(actions=[act("click", target=ICON.id, subgoal="s2")])],
            effects=[report("own_value"), report("content_changed")],
            screen=dataclasses.replace(screen, focus=NOTE.runtime_id),
        )  # fmt: skip
    else:
        world = _world(act("click", target=ICON.id, subgoal="s2"), screen=screen)
        world.values[NOTE.runtime_id] = DRAFT
    gate, outcome = _go(world, tmp_path)
    assert "click" not in _sent(world)
    assert gate.asks == []
    assert _refusals(outcome) == {"commit_target_unnamed": 1}
    assert _s4(outcome).unnamed_drafts == 1
    assert _s4(outcome).unnamed_targets == 1


def test_an_unnamed_icon_click_with_every_field_empty_goes_out(tmp_path: Path) -> None:
    world = _world(act("click", target=ICON.id, subgoal="s2"),
                   screen=_page(BOX, ICON, SIDE, NOTE, marks=True))  # fmt: skip
    gate, outcome = _go(world, tmp_path)
    assert _sent(world) == ["click"]
    assert gate.asks == []
    assert _s4(outcome).unnamed_drafts == 0


# ---- O28, FH-07: no focus while the focused field's suggestion list is open -----------------


@pytest.mark.parametrize(("expanded", "sent"), [(True, []), (None, []), (False, ["focus"])])
def test_a_focus_while_the_focused_combobox_is_expanded_is_refused(
    tmp_path: Path, expanded: bool | None, sent: list[str]
) -> None:
    world = _world(act("focus", target=FIELD.id, subgoal="s2"), screen=_page(COMBO, focus=COMBO))
    world.states[(COMBO.runtime_id, "expanded")] = expanded
    _gate, outcome = _go(world, tmp_path)
    assert _sent(world) == sent
    if not sent:
        assert _refusals(outcome) == {"suggestions_open": 1}


def test_step_3_keeps_the_focus_with_a_list_open() -> None:
    world = _world(act("focus", target=FIELD.id, subgoal="s2"), screen=_page(COMBO, focus=COMBO))
    world.states[(COMBO.runtime_id, "expanded")] = True
    _run_step(world, step=3)
    assert _sent(world) == ["focus"]


# ---- O29, [V2.133] (1): editability read live -----------------------------------------------

REPLY_DOC = element(93, "Document", "Reply", (9, 93), 70)
"""A rich composer (an editable Document) whose name v1's words read as a send control."""


@pytest.mark.parametrize(("editable", "sent"), [(True, ["type"]), (None, []), (False, [])])
def test_the_sends_own_typing_into_a_rich_composer_needs_it_read_editable(
    tmp_path: Path, editable: bool | None, sent: list[str]
) -> None:
    world = _own_type(REPLY_DOC)
    gate = gate_for(world, tmp_path, answers=["no"], editable={REPLY_DOC.runtime_id: editable})
    outcome = run_task(
        dataclasses.replace(task(), goal=REPLY_GOAL, step=4, id=TASK_ID), gate.full()
    )
    gate.ledger.inner.close()
    assert _sent(world) == sent
    types = dict(_s4(outcome).send_types)
    assert types == ({"allowed": 1} if sent else {"not_an_edit": 1})


@pytest.mark.parametrize(
    ("editable", "value", "unbound"),
    [
        (None, None, {"other_field": 1}),
        (True, DRAFT, {"other_field": 1}),
        (True, None, {}),
        (False, DRAFT, {}),
    ],
    ids=["unread", "editable_filled", "editable_empty", "not_editable"],
)
def test_a_document_in_the_sends_scope_is_a_field_only_when_read_editable(
    tmp_path: Path, editable: bool | None, value: ValueFact | None, unbound: dict[str, int]
) -> None:
    world = _inner_then(_send_click(INNER_SEND), screen=_inner(INNER_DOC))
    if value is not None:
        world.values[INNER_DOC.runtime_id] = value
    gate = gate_for(world, tmp_path, answers=["no"], editable={INNER_DOC.runtime_id: editable})
    outcome = run_task(
        dataclasses.replace(task(), goal=REPLY_GOAL, step=4, id=TASK_ID), gate.full()
    )
    gate.ledger.inner.close()
    assert dict(_s4(outcome).unbound_sends) == unbound
    assert len(gate.asks) == (0 if unbound else 1)


# ---- O30, [V2.134] note: the send's own field is taken at dispatch ---------------------------

REPLY_TWO = element(94, "Edit", "Reply", (9, 94), 70)


@pytest.fixture
def first_send_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """The first action routed is refused after its classification (as a repeated send is)."""
    real = _Run._may_send
    seen: list[int] = []

    def once(self: _Run, key: Any, observed_: Observed) -> bool:  # Any: the runner's key
        seen.append(1)
        return False if len(seen) == 1 else real(self, key, observed_)

    monkeypatch.setattr(_Run, "_may_send", once)


@pytest.mark.usefixtures("first_send_refused")
def test_a_refused_first_type_does_not_take_the_one_send_field(tmp_path: Path) -> None:
    seen = _inner(REPLY_BOX, REPLY_TWO, focus=REPLY_BOX)
    world = World(
        [Decision(subgoals=REPLY, actions=[act("type", target=REPLY_BOX.id, param="text")]),
         Decision(actions=[act("focus", target=REPLY_TWO.id)]),
         Decision(actions=[act("type", target=REPLY_TWO.id, param="text")])],
        effects=[report("focus"), report("own_value")],
        screen=seen,
    )  # fmt: skip
    gate = gate_for(world, tmp_path, answers=["no"])
    outcome = run_task(
        dataclasses.replace(task(), goal=REPLY_GOAL, step=4, id=TASK_ID), gate.full()
    )
    gate.ledger.inner.close()
    assert _sent(world) == ["focus", "type"]
    assert [d.runtime_id for d in world.dispatched if d.action.verb == "type"] == [
        REPLY_TWO.runtime_id
    ]
    assert "second_field" not in dict(_s4(outcome).send_types)


def test_a_dispatched_own_send_type_takes_the_field(tmp_path: Path) -> None:
    world = _own_type(REPLY_BOX)
    gate = gate_for(world, tmp_path, answers=["no"])
    run = _Run(dataclasses.replace(task(), goal=REPLY_GOAL, step=4, id=TASK_ID), gate.full())
    run.go()
    gate.ledger.inner.close()
    assert run.own_send_field == REPLY_BOX.runtime_id


def test_a_foreign_draft_never_lifts_the_send_text_guard(tmp_path: Path) -> None:
    """[V2.108] (2): a click on an element named with the send's text is refused
    `commit_undeclared`; a foreign draft beside it raises the tier but never turns that refusal
    into an ask."""
    from tests.loop2.test_step3_commit_r1 import CHIP, NOTES  # noqa: PLC0415 - one test
    from tests.loop2.test_step4_gate_refusals import _screen  # noqa: PLC0415

    world = World(
        [Decision(subgoals=REPLY, actions=[act("click", target=CHIP.id, subgoal="s2")])],
        effects=[report("content_changed")],
        screen=_screen(),
    )
    world.values[NOTES.runtime_id] = DRAFT
    gate = gate_for(world, tmp_path)
    outcome = run_task(
        dataclasses.replace(task(), goal=REPLY_GOAL, step=4, id=TASK_ID), gate.full()
    )
    gate.ledger.inner.close()
    assert gate.asks == []
    assert _sent(world) == []
    assert _refusals(outcome) == {"commit_undeclared": 1}


# ---- [V2.160] (1) CA-01, (2) CA-02, (11) CA-12: broken chains, incomplete reads, sub-causes ----

LOST = element(87, "Edit", "Lost", (9, 87), 999)
"""A field whose parent the read does not hold: its place in the page is unknown."""
FRAME = element(88, "Document", "Frame", (9, 88), 990)
"""An inner Document whose own parent the read does not hold."""
FRAMED_ICON = element(89, "Button", "", (9, 89), 88)


def test_an_unnamed_click_with_a_draft_on_a_broken_chain_is_refused_unnamed(
    tmp_path: Path,
) -> None:
    """CA-01: a field the read cannot place counts as inside the Document."""
    world = _world(act("click", target=ICON.id, subgoal="s2"), screen=_page(BOX, ICON, LOST))
    world.values[LOST.runtime_id] = DRAFT
    gate, outcome = _go(world, tmp_path)
    assert _sent(world) == []
    assert gate.asks == []
    assert _refusals(outcome) == {"commit_target_unnamed": 1}


def test_an_unnamed_click_whose_own_chain_breaks_scans_the_top_document(tmp_path: Path) -> None:
    """CA-01: a broken chain above the target never narrows its scope to an inner Document."""
    world = _world(act("click", target=FRAMED_ICON.id, subgoal="s2"),
                   screen=_page(FRAME, FRAMED_ICON, SIDE, NOTE, marks=True))  # fmt: skip
    world.values[NOTE.runtime_id] = DRAFT
    gate, outcome = _go(world, tmp_path)
    assert _sent(world) == []
    assert gate.asks == []
    assert _refusals(outcome) == {"commit_target_unnamed": 1}


@pytest.mark.parametrize("target", [GO, ICON], ids=["named", "unnamed"])
def test_an_activation_on_an_incomplete_read_is_held_not_ready(tmp_path: Path, target: Any) -> None:
    """CA-02: the draft field may be missing from a read that is not complete: never judged
    'no draft'; refused before_not_ready (world, no strike), counted apart."""
    screen = dataclasses.replace(_page(BOX, ICON), young=True)
    world = _world(act("click", target=target.id, subgoal="s2"), screen=screen)
    gate, outcome = _go(world, tmp_path)
    assert _sent(world) == []
    assert gate.asks == []
    assert _refusals(outcome) == {"before_not_ready": 1}
    assert dict(_s4(outcome).foreign_drafts) == {"not_ready": 1}
    assert outcome.strikes == ()


def test_a_type_on_an_incomplete_read_is_not_held(tmp_path: Path) -> None:
    screen = dataclasses.replace(_page(), young=True)
    world = _world(act("type", target=FIELD.id, param="text", subgoal="s2"), screen=screen)
    _gate, outcome = _go(world, tmp_path)
    assert _sent(world) == ["type"]
    assert dict(_s4(outcome).foreign_drafts) == {}


# ---- [V2.160] (7) CA-08: an Enter that submits a form with a foreign draft is asked -----------

OTHER_FIELD = element(95, "Edit", "Promo code", (9, 95), 1)


def test_an_enter_with_a_foreign_draft_in_its_form_is_asked_foreign_draft(tmp_path: Path) -> None:
    world = _world(act("press", key="Enter", subgoal="s2"),
                   screen=observed([*QUERY_PAGE, OTHER_FIELD], focus=FIELD.runtime_id),
                   typed=True)  # fmt: skip
    world.values[OTHER_FIELD.runtime_id] = DRAFT
    gate, outcome = _go(world, tmp_path, answers=["no"])
    assert _sent(world) == ["type"]
    (ask,) = gate.asks
    assert "foreign_draft" in ask.reasons
    assert dict(_s4(outcome).foreign_drafts) == {"filled": 1}
    # [V2.168] (2) CB-02: every Enter route on a field Steer typed into shows Steer's text
    assert (ask.params.get("text"), ask.params.get("text_from")) == ("red shoes", "request")


def test_a_lifted_enter_whose_field_was_rewritten_is_composer_differs(tmp_path: Path) -> None:
    """[V2.168] (2) CB-02: the same composer check, whichever raise made the Enter R2."""
    world = _world(act("press", key="Enter", subgoal="s2"),
                   screen=observed([*QUERY_PAGE, OTHER_FIELD], focus=FIELD.runtime_id),
                   typed=True)  # fmt: skip
    world.values[OTHER_FIELD.runtime_id] = DRAFT

    def rewrite(world: World) -> None:
        world.values[FIELD.runtime_id] = ValueFact(filled=True, digest="autocompleted")

    gate, outcome = _go(world, tmp_path, during_ask=rewrite)
    assert _sent(world) == ["type"]
    assert len(gate.asks) == 1
    assert _refusals(outcome) == {"composer_differs": 1}


def test_a_query_enter_with_empty_fields_beside_it_is_not_asked(tmp_path: Path) -> None:
    world = _world(act("press", key="Enter", subgoal="s2"),
                   screen=observed([*QUERY_PAGE, OTHER_FIELD], focus=FIELD.runtime_id),
                   typed=True)  # fmt: skip
    gate, _outcome = _go(world, tmp_path)
    assert _sent(world) == ["type", "press"]
    assert gate.asks == []


# ---- [V2.160] (11) CA-23, CA-21 ----------------------------------------------------------------

COMBO_INPUT = element(96, "Edit", "City input", (9, 96), 86)


def test_a_focus_inside_the_open_combobox_is_not_refused(tmp_path: Path) -> None:
    world = _world(act("focus", target=COMBO_INPUT.id, subgoal="s2"),
                   screen=_page(COMBO, COMBO_INPUT, focus=COMBO))  # fmt: skip
    world.states[(COMBO.runtime_id, "expanded")] = True
    _gate, outcome = _go(world, tmp_path)
    assert _sent(world) == ["focus"]
    assert "suggestions_open" not in _refusals(outcome)


def test_an_undelivered_own_send_type_does_not_take_the_one_send_field(tmp_path: Path) -> None:
    seen = _inner(REPLY_BOX, REPLY_TWO, focus=REPLY_BOX)
    left = ActResult(
        ActionResult(verb="type", delivery=Delivery.NOT_DELIVERED,
                     code=ErrorCode.ELEMENT_NOT_ACTIONABLE), None)  # fmt: skip
    world = World(
        [Decision(subgoals=REPLY, actions=[act("type", target=REPLY_BOX.id, param="text")]),
         Decision(actions=[act("focus", target=REPLY_TWO.id)]),
         Decision(actions=[act("type", target=REPLY_TWO.id, param="text")])],
        effects=[report("focus"), report("own_value")],
        screen=seen,
        results=[left],
    )  # fmt: skip
    gate = gate_for(world, tmp_path, answers=["no"])
    outcome = run_task(
        dataclasses.replace(task(), goal=REPLY_GOAL, step=4, id=TASK_ID), gate.full()
    )
    gate.ledger.inner.close()
    assert "second_field" not in dict(_s4(outcome).send_types)
    assert [d.runtime_id for d in world.dispatched if d.action.verb == "type"][-1] == (
        REPLY_TWO.runtime_id
    )


# ---- the tester's missing tests ----------------------------------------------------------------

SECRET = element(97, "Edit", "PIN", (9, 97), 84, secure=True)


def test_a_secure_field_in_the_document_raises_an_unnamed_target(tmp_path: Path) -> None:
    """Tester test A: a secure field cannot be read, so it counts as text in the Document."""
    world = _world(act("click", target=ICON.id, subgoal="s2"),
                   screen=_page(BOX, ICON, SIDE, SECRET, marks=True))  # fmt: skip
    gate, outcome = _go(world, tmp_path)
    assert _sent(world) == []
    assert gate.asks == []
    assert _refusals(outcome) == {"commit_target_unnamed": 1}
    assert _s4(outcome).unnamed_drafts == 1


def test_the_foreign_draft_record_is_written_of_kind_caution(tmp_path: Path) -> None:
    world = _world(CLICK_GO, screen=_page())
    world.values[FIELD.runtime_id] = DRAFT
    gate = gate_for(world, tmp_path)
    run_task(dataclasses.replace(task(), step=4, id=TASK_ID), gate.full())
    (entry,) = gate.ledger.inner._state.entries
    gate.ledger.inner.close()
    assert (entry.record.kind, entry.record.verb, entry.record.digest) == ("caution", "click", None)


def test_a_foreign_draft_ask_names_every_cause_present_and_no_other(tmp_path: Path) -> None:
    """[V2.168] (5) CB-06: one closed token per cause present."""
    world = _world(CLICK_GO, screen=_page(PASSWORD))
    world.values[FIELD.runtime_id] = DRAFT
    gate, _outcome = _go(world, tmp_path, answers=["no"])
    (ask,) = gate.asks
    causes = {r for r in ask.reasons if r.startswith("draft_")}
    assert causes == {"draft_filled", "draft_secure"}
