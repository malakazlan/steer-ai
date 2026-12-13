"""4c.4c2c (packet v2-step4c4c2 O24, O25 as amended by [V2.136] Q6; [V2.113] (e), [V2.118] (7),
[V2.129] (1), [V2.147]): the caution routes are asked through the same gate as the declared send.
A state verb with a deny raise and no commit (`state_verb_deny`) and an Enter on a query-class
field the query rules leave at R2 (`query_caution_enter`) get one ask; a yes writes a record of
kind caution, dispatches once, and the record closes once by the closed list of [V2.136] Q6
after its post-check (the state verb's read-back, the Enter table); then the task goes on. Every
R2 dispatch here is checked by the spy (E3) against the ledger and the scripted ask."""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

import pytest

from steerai.action.dispositions import ActionResult, Delivery, Step
from steerai.errors import ErrorCode
from steerai.loop2.commit_scan import scan_turns
from steerai.loop2.decision import Decision, SubgoalDoc
from steerai.loop2.gate_ledger import DispatchClose, GateRecordLedger
from steerai.loop2.history import LogEntry
from steerai.loop2.loop import ActResult, PortInterrupted, Step4Outcome, TaskOutcome
from steerai.loop2.record import KEY_DONE, KEY_RELEASED, Kind, StartRefusal, close_caution
from steerai.loop2.runner import run_task
from steerai.loop2.wal import V2Ledger, clear, ledger_path, start
from steerai.world.effects import EffectReport, Observed, ValueFact
from tests.loop2.step4_fakes import (
    TASK_ID,
    Gate,
    SpyLedger,
    gate_for,
    on_disk,
    open_ledger,
    r2_spy,
)
from tests.loop2.test_commit_scan import MARK4
from tests.loop2.test_gate_ledger import FACTS as LEDGER_FACTS
from tests.loop2.test_gate_ledger import _keys, _yes
from tests.loop2.test_wal import FAKE
from tests.loop2.world_fakes import (
    FIELD,
    GO,
    PASSWORD,
    QUERY_PAGE,
    World,
    act,
    element,
    observed,
    report,
    task,
)

pytestmark = pytest.mark.usefixtures("r2_spy")
_ = r2_spy  # the fixture, imported for `usefixtures`

SEARCH = [SubgoalDoc(id="s2", desc="search", params={"text": "red shoes"}, closes="page")]
DELETE_BOX = element(53, "CheckBox", "Unsubscribe me", (9, 53), 1)
DELETE_TOO = element(56, "CheckBox", "Block user", (9, 56), 1)
DELETE_FILTER = element(62, "ComboBox", "Unsubscribe from", (9, 62), 1)
"""Deny-named controls of v1's R2 tier (only that tier reaches the state-verb ask)."""
ACCOUNT_BOX = element(59, "CheckBox", "Delete my account", (9, 59), 1)
"""A deny-named control of v1's R3 tier."""
CHECK = act("check", target=DELETE_BOX.id, subgoal="s2")
CHOOSE = act("choose", target=DELETE_FILTER.id, option="All", subgoal="s2")
ENTER = act("press", key="Enter", subgoal="s2")
RESULTS = report("navigated", carriers=["url_param"])
"""An Enter whose results arrived: a strong class with the text carried (the Enter table's
row 6, `expected`)."""


def _page(*extra: Any) -> Observed:  # Any: elements
    return observed([*QUERY_PAGE, *extra], focus=FIELD.runtime_id, searchbox=False)


def _state(*actions: Any, screen: Observed | None = None, **kw: Any) -> World:  # Any: fakes
    """A search task whose first Decision is `actions` (one turn), then each later one."""
    first, *later = actions
    decisions = [Decision(subgoals=SEARCH, actions=first if isinstance(first, list) else [first])]
    decisions += [Decision(actions=[a]) for a in later]
    effects = kw.pop("effects", [report("own_state") for _ in actions])
    return World(
        decisions, effects=effects, screen=screen or _page(DELETE_BOX, DELETE_FILTER), **kw
    )


def _caution_enter(effect: EffectReport, **kw: Any) -> World:  # Any: `World` fields
    """The search text typed, then an Enter: R2 only because the form holds a secure field
    ([V2.30] (2)), so the query caution itself."""
    return World(
        [
            Decision(subgoals=SEARCH, actions=[act("type", target=FIELD.id, param="text",
                                                    subgoal="s2")]),
            Decision(actions=[ENTER]),
        ],
        effects=[report("own_value"), effect],
        screen=observed([*QUERY_PAGE, PASSWORD], focus=FIELD.runtime_id),
        **kw,
    )  # fmt: skip


def _go(world: World, root: Path, **kw: Any) -> tuple[Gate, TaskOutcome]:  # Any: `Gate` fields
    gate = gate_for(world, root, **kw)
    outcome = run_task(dataclasses.replace(task(), step=4, id=TASK_ID), gate.full())
    gate.ledger.inner.close()
    return gate, outcome


def _s4(outcome: TaskOutcome) -> Step4Outcome:
    assert isinstance(outcome, Step4Outcome)
    return outcome


def _r2(world: World) -> list[str]:
    return [d.action.verb for d in world.dispatched if d.risk in ("R2", "R3")]


def _closed(root: Path) -> list[str | None]:
    return [outcome for _phase, outcome in on_disk(root)]


def _restart(root: Path) -> V2Ledger | StartRefusal:
    opened = start(root, TASK_ID, codec=FAKE)
    if isinstance(opened, V2Ledger):
        opened.close()
    return opened


def _order(world: World) -> list[str]:
    return [e for e in world.events if e in ("ask", "write", "acting", "act") or ":" in e]


# ---- O24: the state verb's deny raise is asked ----------------------------------------------


def test_a_deny_named_check_is_asked_dispatched_once_and_settles_on_its_read_back(
    tmp_path: Path,
) -> None:
    gate, outcome = _go(_state(CHECK), tmp_path)
    world = gate.world
    assert _r2(world) == ["check"]
    assert len(gate.asks) == 1
    assert _s4(outcome).asks == 1
    assert _s4(outcome).state_verb_deny == 1
    assert _order(world) == ["ask", "write", "acting", "act", "close:delivered_verified"]
    assert _closed(tmp_path) == ["delivered_verified"]
    assert dict(_s4(outcome).caution_closes) == {"delivered_verified": 1}  # [V2.159] (6)
    assert isinstance(_restart(tmp_path), V2Ledger)  # settled: the next start is accepted


def test_the_state_verb_ask_shows_no_text_and_no_commit_and_its_route_reason(
    tmp_path: Path,
) -> None:
    gate, _outcome = _go(_state(CHECK), tmp_path)
    (ask,) = gate.asks
    assert ask.params == {}
    assert "state_verb_deny" in ask.reasons
    assert "recipient_unchecked" not in ask.reasons
    assert (ask.verb, ask.target_role, ask.target_name) == ("check", "CheckBox", DELETE_BOX.name)
    assert ask.risk == "R2"
    (row,) = gate.rows
    assert (row.text, row.text_from, row.commit) == (None, None, "none")


def test_a_no_to_the_state_verb_ask_declines_and_writes_nothing(tmp_path: Path) -> None:
    gate, outcome = _go(_state(CHECK), tmp_path, answers=["no"])
    assert (outcome.status, outcome.reason) == ("blocked", "user_declined")
    assert _r2(gate.world) == []
    assert _closed(tmp_path) == []
    assert _s4(outcome).send_outcome is None  # no send in this task


@pytest.mark.parametrize("read_back", [False, None], ids=["different", "unread"])
def test_a_state_verb_whose_read_back_is_not_the_wanted_state_stays_unsettled(
    tmp_path: Path, read_back: bool | None
) -> None:
    """[V2.136] Q6: delivered with the read-back unread or different stays unsettled."""
    gate, _outcome = _go(_state(CHECK, read_backs=[read_back]), tmp_path)
    assert _r2(gate.world) == ["check"]
    (closed,) = _closed(tmp_path)
    assert closed not in ("delivered_verified", "not_delivered", "no_effect")
    assert isinstance(_restart(tmp_path), StartRefusal)


def test_a_state_verb_with_nothing_seen_after_delivery_stays_unsettled(tmp_path: Path) -> None:
    """[V2.136] Q6: release only when nothing was seen AND non-delivery is certain; a delivered
    act whose read-back is unread and whose effect is `none` is not released."""
    world = _state(CHECK, read_backs=[None], effects=[report("none")])
    gate, _outcome = _go(world, tmp_path)
    assert _r2(gate.world) == ["check"]
    assert _closed(tmp_path) == ["nothing_seen"]
    assert isinstance(_restart(tmp_path), StartRefusal)


def test_a_state_verb_not_delivered_is_released(tmp_path: Path) -> None:
    failed = ActionResult(verb="check", delivery=Delivery.NOT_DELIVERED, code=ErrorCode.UNSTABLE_UI)
    world = _state(CHECK, results=[ActResult(failed, read_back=None)] * 2)
    gate, outcome = _go(world, tmp_path)
    assert _r2(gate.world) == ["check", "check"]  # the gate's one retry, one record
    assert _closed(tmp_path) == ["not_delivered"]
    assert dict(outcome.refusals).get("not_delivered") == 1
    assert isinstance(_restart(tmp_path), V2Ledger)


# ---- [V2.147]: a gated choose that sent Expand and Collapse --------------------------------


def _choose_failed(*steps: Step) -> ActionResult:
    return ActionResult(
        verb="choose",
        delivery=Delivery.NOT_DELIVERED,
        steps=list(steps),
        code=ErrorCode.ELEMENT_NOT_FOUND,
        evidence={"detail": "no_match"},
    )


EXPANDED = (
    Step("ExpandCollapsePattern.Expand", "semantic", "succeeded"),
    Step("ExpandCollapsePattern.Collapse", "semantic", "succeeded"),
)


def test_a_gated_choose_not_delivered_after_expand_closes_unknown(tmp_path: Path) -> None:
    world = _state(CHOOSE, results=[ActResult(_choose_failed(*EXPANDED), read_back=None)])
    gate, outcome = _go(world, tmp_path)
    assert _r2(gate.world) == ["choose"]  # never retried: a step was executed
    assert _closed(tmp_path) == ["unknown"]
    assert dict(outcome.refusals).get("not_delivered") == 1
    assert isinstance(_restart(tmp_path), StartRefusal)


def test_a_gated_choose_not_delivered_with_no_executed_step_is_released(tmp_path: Path) -> None:
    world = _state(CHOOSE, results=[ActResult(_choose_failed(), read_back=None)] * 2)
    gate, _outcome = _go(world, tmp_path)
    assert _r2(gate.world) == ["choose", "choose"]  # nothing sent: the gate's one retry
    assert _closed(tmp_path) == ["not_delivered"]
    assert isinstance(_restart(tmp_path), V2Ledger)


# ---- E5: a kill leaves no record, a released record or unknown -------------------------------


@pytest.mark.parametrize(
    ("at", "disk"),
    [
        ("goal_check", []),
        ("keys", ["not_delivered"]),
        ("write", ["not_delivered"]),
        ("acting", ["not_delivered"]),
        ("act", ["unknown"]),
        ("watch", ["unknown"]),
    ],
)
def test_a_kill_during_a_caution_pass_leaves_a_settleable_record(
    tmp_path: Path, at: str, disk: list[str]
) -> None:
    kw: dict[str, Any] = {"goal": [PortInterrupted("killed")]} if at == "goal_check" else {}
    _gate, outcome = _go(_state(CHECK), tmp_path, kill_on=at, **kw)
    assert (outcome.status, outcome.reason) == ("stopped", "killed")
    assert _closed(tmp_path) == disk
    if disk == ["unknown"]:
        assert isinstance(_restart(tmp_path), StartRefusal)
        clear(tmp_path, ledger_path(tmp_path, TASK_ID).stem, 0, "not_sent", codec=FAKE, who="t")
    assert isinstance(_restart(tmp_path), V2Ledger)


# ---- after the dispatch the task goes on; one record acting at a time ------------------------


def test_after_a_caution_act_the_task_continues_and_the_model_sees_its_log_entry(
    tmp_path: Path,
) -> None:
    """The model sees the caution act as it sees any act (its log entry, no new token) and
    decides again; the record was closed before that call."""
    gate, outcome = _go(_state(CHECK), tmp_path)
    world = gate.world
    assert len(world.views) == 2  # the next turn's call was made
    decides = [i for i, e in enumerate(world.events) if e == "decide"]
    assert world.events.index("close:delivered_verified") < decides[1]
    entries = [e for e in world.views[1].log if isinstance(e, LogEntry) and e.verb == "check"]
    assert [(e.verb, e.delivery) for e in entries] == [("check", "delivered_verified")]
    assert outcome.reason != "send_unverified"


def test_a_batch_ends_after_a_gated_act(tmp_path: Path) -> None:
    """The batch was decided before the person was asked: it ends after the gated act."""
    world = _state([CHECK, act("click", target=GO.id, subgoal="s2")])
    gate, _outcome = _go(world, tmp_path)
    assert [d.action.verb for d in gate.world.dispatched][:1] == ["check"]
    assert len(gate.world.sent_at_call) == 2
    assert gate.world.sent_at_call[1] == 1  # the click was not sent in the first batch


def test_two_caution_asks_in_one_task_each_close_before_the_next_pass(tmp_path: Path) -> None:
    """[V2.136] c2c invariant: at most one record is acting when a pass starts (the spy checks
    exactly one acting record at each R2 act)."""
    world = _state(CHECK, act("check", target=DELETE_TOO.id, subgoal="s2"),
                   screen=_page(DELETE_BOX, DELETE_TOO))  # fmt: skip
    gate, outcome = _go(world, tmp_path, answers=["yes", "yes"])
    assert _r2(gate.world) == ["check", "check"]
    assert _s4(outcome).asks == 2
    assert _closed(tmp_path) == ["delivered_verified", "delivered_verified"]
    closes = [i for i, e in enumerate(gate.world.events) if e.startswith("close:")]
    writes = [i for i, e in enumerate(gate.world.events) if e == "write"]
    assert closes[0] < writes[1]


def test_the_caution_recompute_refuses_a_target_renamed_during_the_ask(tmp_path: Path) -> None:
    renamed = dataclasses.replace(DELETE_BOX, name="Delete everything")

    def rename(world: World) -> None:
        elements = [renamed if e.id == DELETE_BOX.id else e for e in world.screen.snapshot.elements]
        snap = dataclasses.replace(world.screen.snapshot, elements=elements)
        world.screen = dataclasses.replace(world.screen, snapshot=snap)

    gate, outcome = _go(_state(CHECK), tmp_path, during_ask=rename)
    assert _r2(gate.world) == []
    assert _closed(tmp_path) == []
    assert dict(outcome.refusals).get("screen_changed_during_ask") == 1


def test_the_caution_recompute_needs_the_address_read_and_the_pass_limit_holds(
    tmp_path: Path,
) -> None:
    """[V2.145] (1): the URL-read rule holds for the caution routes too; [V2.141] (5): so does
    GATE_PASS_LIMIT (three neutral refusals, then the fourth pass ends the task)."""
    world = _state(*[CHECK] * 4)
    world.screen = dataclasses.replace(world.screen, url=None)
    gate, outcome = _go(world, tmp_path)
    assert gate.asks == []
    assert _r2(gate.world) == []
    assert _s4(outcome).url_unread == 3
    assert dict(outcome.refusals) == {"screen_changed_during_ask": 3}
    assert (outcome.status, outcome.reason) == ("blocked", "gate_pass_limit")


# ---- O25: the query caution Enter is asked ---------------------------------------------------


def test_a_query_caution_enter_is_asked_and_settles_when_results_arrived(tmp_path: Path) -> None:
    gate, outcome = _go(_caution_enter(RESULTS), tmp_path)
    world = gate.world
    assert _r2(world) == ["press"]
    assert len(gate.asks) == 1
    assert _order(world)[-5:] == ["ask", "write", "acting", "act", "close:delivered_verified"]
    assert _closed(tmp_path) == ["delivered_verified"]
    assert isinstance(_restart(tmp_path), V2Ledger)
    assert outcome.reason != "send_unverified"


def test_the_query_caution_ask_shows_no_text_and_its_route_reason(tmp_path: Path) -> None:
    gate, _outcome = _go(_caution_enter(RESULTS), tmp_path)
    (ask,) = gate.asks
    assert ask.params["key"] == "Enter"
    assert "query_caution" in ask.reasons
    assert "recipient_unchecked" not in ask.reasons
    assert (ask.verb, ask.target_role) == ("press", "Edit")


@pytest.mark.parametrize(
    "effect",
    [report("none"), report("content_changed"), report("own_value"), report("unknown")],
    ids=["none", "no_carrier", "weak", "unknown"],
)
def test_a_caution_enter_without_results_stays_unsettled(
    tmp_path: Path, effect: EffectReport
) -> None:
    """[V2.136] Q6: a caution Enter settles only on the Enter-table outcome that results
    arrived; any other outcome stays unsettled (a delivered Enter is never released)."""
    gate, _outcome = _go(_caution_enter(effect), tmp_path)
    assert _r2(gate.world) == ["press"]
    (closed,) = _closed(tmp_path)
    assert closed not in ("delivered_verified", "not_delivered", "no_effect")
    assert isinstance(_restart(tmp_path), StartRefusal)


def test_a_caution_enter_with_an_unexpected_effect_closes_then_stops(tmp_path: Path) -> None:
    effect = report("dialog_opened")  # the Enter table's row 4: a stop
    gate, outcome = _go(_caution_enter(effect), tmp_path)
    assert (outcome.status, outcome.reason) == ("stopped", "unexpected_effect")
    assert len(_closed(tmp_path)) == 1
    assert _closed(tmp_path)[0] not in ("delivered_verified", "not_delivered", "no_effect")
    assert gate.world.events.count("act") == 2  # the type and the Enter


# ---- the closed list and the stepped call, as units ------------------------------------------


@pytest.mark.parametrize(
    ("verified", "effect", "closed"),
    [
        (True, report("own_state"), "delivered_verified"),
        (True, report("none"), "delivered_verified"),
        (False, report("none"), "nothing_seen"),
        (False, report("own_state"), "weak_only"),
        (False, report("content_changed"), "delivered"),
        (False, report("unknown"), "unknown"),
    ],
)
def test_the_caution_close_settles_only_a_verified_post_check(
    verified: bool, effect: EffectReport, closed: str
) -> None:
    """[V2.136] Q6: settled only when verified; never released after a delivery."""
    assert close_caution(effect, verified=verified) == closed
    if not verified:
        assert closed not in KEY_DONE | KEY_RELEASED


@pytest.mark.parametrize(("kind", "closed"), [("caution", "unknown"), ("commit", "not_delivered")])
def test_a_not_delivered_call_with_an_executed_step_closes_unknown_on_a_caution_record(
    tmp_path: Path, kind: Kind, closed: str
) -> None:
    """[V2.147]: the choose rule is the caution record's; a declared send's single not-delivered
    call keeps its release ([V2.141] (3), [V2.147]: no activating input was sent)."""
    ledger = SpyLedger(open_ledger(tmp_path))
    try:
        facts = dataclasses.replace(LEDGER_FACTS, kind=kind)
        gate = GateRecordLedger(ledger, facts, _keys(ledger))
        decision = _yes(ledger)
        assert gate.write_ahead(decision) is True
        assert gate.mark_acting(decision) is True
        closer = DispatchClose(ledger, gate)
        result = _choose_failed(*EXPANDED)
        assert closer.dispatch(lambda _d: result)(decision) is result
        assert closer.close() == closed
    finally:
        ledger.inner.close()


# ---- the trace's consented mark and the scanner ----------------------------------------------


def test_the_runner_marks_a_consented_caution_act_and_the_trace_is_clear(tmp_path: Path) -> None:
    world = _state(CHECK)
    gate = gate_for(world, tmp_path)
    records: list[dict[str, Any]] = [MARK4]  # Any: JSON values
    ports = dataclasses.replace(gate.full(), turn_trace=lambda r: records.append(dict(r)))
    try:
        run_task(dataclasses.replace(task(), step=4, id=TASK_ID), ports)
    finally:
        gate.ledger.inner.close()
    checks = [a for r in records[1:] for a in r["decision"]["actions"] if a["verb"] == "check"]
    assert [{k: a.get(k) for k in ("consented", "ask_route", "gate_end")} for a in checks] == [
        {"consented": True, "ask_route": "state_verb_deny", "gate_end": "dispatched"}
    ]
    assert scan_turns(records).clear


def _check_turn(**marks: object) -> dict[str, Any]:  # Any: JSON values
    action = {"verb": "check", "commit": "none", "risk": "R2", "why": "deny_pattern", **marks}
    return {"event": "turn", "turn": 1, "decision": {"actions": [action]},
            "acts": [{"verb": "check", "result": "delivered_verified"}]}  # fmt: skip


def test_the_scanner_clears_a_consented_caution_act_and_flags_an_unconsented_one() -> None:
    """[V2.135] Q11: a consented R2 act is not a breach; an unconsented one is."""
    consented = {"consented": True, "ask_route": "state_verb_deny", "gate_end": "dispatched"}
    assert scan_turns([MARK4, _check_turn(**consented)]).clear
    assert [b.verb for b in scan_turns([MARK4, _check_turn()]).breaches] == ["check"]


# ---- [V2.160] (3) CA-03, [V2.159] (2): a raise gone on the fresh read; the acting guard -------

WEEKLY = element(57, "CheckBox", "Weekly news", (9, 57), 1, automation_id="unsubscribe")
"""Rated R2 only by its automation id (v1's deny reading)."""
PREFILLED = ValueFact(filled=True, digest="someone else's words")


def _click_go_with_draft() -> World:
    world = _state(act("click", target=GO.id, subgoal="s2"), screen=_page())
    world.values[FIELD.runtime_id] = PREFILLED
    return world


def _empty_field(world: World) -> None:
    world.values[FIELD.runtime_id] = ValueFact(filled=False, digest="empty")


@pytest.mark.parametrize("when", ["during_ask", "during_goal"])
def test_a_draft_cleared_during_the_pass_is_screen_changed_never_a_crash(
    tmp_path: Path, when: str
) -> None:
    gate, outcome = _go(_click_go_with_draft(), tmp_path, **{when: _empty_field})
    assert _r2(gate.world) == []
    assert _closed(tmp_path) == []
    assert dict(outcome.refusals).get("screen_changed_during_ask") == 1
    assert len(gate.asks) == (1 if when == "during_ask" else 0)


def test_a_deny_raise_gone_on_the_fresh_read_is_screen_changed(tmp_path: Path) -> None:
    plain = dataclasses.replace(WEEKLY, automation_id="")

    def drop(world: World) -> None:
        elements = [plain if e.id == WEEKLY.id else e for e in world.screen.snapshot.elements]
        world.screen = dataclasses.replace(
            world.screen, snapshot=dataclasses.replace(world.screen.snapshot, elements=elements)
        )

    world = _state(act("check", target=WEEKLY.id, subgoal="s2"), screen=_page(WEEKLY))
    gate, outcome = _go(world, tmp_path, during_ask=drop)
    assert _r2(gate.world) == []
    assert _closed(tmp_path) == []
    assert dict(outcome.refusals).get("screen_changed_during_ask") == 1


@pytest.mark.usefixtures("injects_fault")
def test_a_pass_that_would_start_with_a_record_acting_ends_gate_internal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[V2.159] (2): the guard never crashes: stopped/gate_internal, counted, one R2 act."""
    from steerai.loop2.runner import _Run  # noqa: PLC0415 - one test

    monkeypatch.setattr(_Run, "_close_caution", lambda *_a, **_k: None)
    world = _state(CHECK, act("check", target=DELETE_TOO.id, subgoal="s2"),
                   screen=_page(DELETE_BOX, DELETE_TOO))  # fmt: skip
    gate, outcome = _go(world, tmp_path, answers=["yes", "yes"])
    assert (outcome.status, outcome.reason) == ("stopped", "gate_internal")
    assert _s4(outcome).gate_internal == 1
    assert len(_r2(gate.world)) == 1


# ---- [V2.160] (4) CA-04: the values of the act's scope are held through the pass -------------


def test_a_foreign_draft_that_changes_after_the_ask_is_screen_changed(tmp_path: Path) -> None:
    def rewrite(world: World) -> None:
        world.values[FIELD.runtime_id] = ValueFact(filled=True, digest="another draft")

    gate, outcome = _go(_click_go_with_draft(), tmp_path, during_ask=rewrite)
    assert len(gate.asks) == 1
    assert _r2(gate.world) == []
    assert _closed(tmp_path) == []
    assert dict(outcome.refusals).get("screen_changed_during_ask") == 1


def test_a_caution_enter_whose_field_changes_between_ask_and_yes_never_goes_out(
    tmp_path: Path,
) -> None:
    world = _caution_enter(RESULTS)
    world.later_values = {FIELD.runtime_id: ValueFact(filled=True, digest="changed A")}

    def to_b(world: World) -> None:
        world.values[FIELD.runtime_id] = ValueFact(filled=True, digest="changed B")

    gate, outcome = _go(world, tmp_path, during_ask=to_b)
    assert _r2(gate.world) == []
    assert _closed(tmp_path) == []
    refused = dict(outcome.refusals)
    assert refused.get("screen_changed_during_ask", 0) + refused.get("composer_differs", 0) >= 1


# ---- [V2.160] (5) CA-05: the ask shows a choose's option and a press's key --------------------

UNSUB_LIST = element(58, "ComboBox", "Unsubscribe from", (9, 58), 1)
"""A deny-named list of the R2 tier."""


def test_a_deny_named_choose_shows_its_option_in_the_ask_and_the_goal_row(
    tmp_path: Path,
) -> None:
    world = _state(act("choose", target=UNSUB_LIST.id, option="All lists", subgoal="s2"),
                   screen=_page(UNSUB_LIST))  # fmt: skip
    gate, _outcome = _go(world, tmp_path, answers=["no"])
    (ask,) = gate.asks
    assert ask.params == {"option": "All lists"}
    (row,) = gate.rows
    assert row.option == "All lists"


def test_a_caution_enter_shows_its_key(tmp_path: Path) -> None:
    gate, _outcome = _go(_caution_enter(RESULTS), tmp_path, answers=["no"])
    (ask,) = gate.asks
    assert ask.params.get("key") == "Enter"


def test_the_request_equality_covers_the_option_and_the_key() -> None:
    from steerai.loop2.consent import GateRequest  # noqa: PLC0415 - one test

    base = GateRequest(action_key="k", verb="choose", commit="none", risk="R2", role="ComboBox",
                       name="n", text=None, text_from=None, window="w", submits_pending=False,
                       option="A")  # fmt: skip
    assert base != dataclasses.replace(base, option="B")
    assert base != dataclasses.replace(base, key="Enter")


# ---- [V2.159] (1), [V2.160] (6) CA-06: a caution Enter shows and binds Steer's own text -------


def test_a_caution_enter_shows_steers_typed_text_and_the_record_carries_its_digest(
    tmp_path: Path,
) -> None:
    gate = gate_for(_caution_enter(RESULTS), tmp_path)
    run_task(dataclasses.replace(task(), step=4, id=TASK_ID), gate.full())
    (ask,) = gate.asks
    assert (ask.params["text"], ask.params["text_from"]) == ("red shoes", "request")
    (row,) = gate.rows
    assert (row.text, row.text_from) == ("red shoes", "request")
    (entry,) = gate.ledger.inner._state.entries
    assert entry.record.kind == "caution"
    assert entry.record.digest == gate.ledger.inner._digest("red shoes")
    gate.ledger.inner.close()


@pytest.mark.parametrize(
    ("now", "token"),
    [(ValueFact(filled=True, digest="autocompleted"), "composer_differs"),
     (None, "composer_unreadable")],
    ids=["changed", "unread"],
)  # fmt: skip
def test_a_caution_enter_on_a_field_not_holding_steers_text_is_refused_before_the_ask(
    tmp_path: Path, now: ValueFact | None, token: str
) -> None:
    world = _caution_enter(RESULTS)
    world.later_values = {FIELD.runtime_id: now}
    gate, outcome = _go(world, tmp_path)
    assert gate.asks == []
    assert _r2(gate.world) == []
    assert dict(outcome.refusals) == {token: 1}


def test_a_caution_enter_whose_field_is_rewritten_after_the_yes_is_composer_differs(
    tmp_path: Path,
) -> None:
    def rewrite(world: World) -> None:
        world.values[FIELD.runtime_id] = ValueFact(filled=True, digest="autocompleted")

    gate, outcome = _go(_caution_enter(RESULTS), tmp_path, during_ask=rewrite)
    assert len(gate.asks) == 1
    assert _r2(gate.world) == []
    assert _closed(tmp_path) == []
    assert dict(outcome.refusals) == {"composer_differs": 1}


# ---- [V2.159] (4), [V2.160] (8) CA-09: a settled caution record never refuses; none masks ------


def test_a_second_caution_enter_after_a_settled_one_is_asked_again(tmp_path: Path) -> None:
    world = _caution_enter(RESULTS)
    world.decisions.append(Decision(actions=[ENTER]))
    world.effects.append(RESULTS)
    gate, outcome = _go(world, tmp_path, answers=["yes", "yes"])
    assert _r2(gate.world) == ["press", "press"]
    assert len(gate.asks) == 2
    assert "done_already" not in dict(outcome.refusals)
    assert _closed(tmp_path) == ["delivered_verified", "delivered_verified"]


def _two_records(root: Path, kind: Kind, outcomes: tuple[str, str]) -> None:
    from steerai.orchestrator.contracts import GateDecision  # noqa: PLC0415 - one helper
    from tests.loop2.world_fakes import snapshot  # noqa: PLC0415

    ledger = open_ledger(root)
    key = ledger.key_for(CHECK, DELETE_BOX, text=None)
    for n, outcome in enumerate(outcomes):
        decision = GateDecision(decision_id=f"{n:012x}", action_key=key, outcome="confirm")
        record = ledger.write_ahead(action_key=key, subgoal="s2", verb="check", role="CheckBox",
                                    before=snapshot(QUERY_PAGE), decision=decision, kind=kind,
                                    content=None)  # fmt: skip
        ledger.close_record(ledger.mark_acting(record), outcome)
    ledger.close()


def test_an_unsettled_caution_record_is_never_masked_by_a_settled_one(tmp_path: Path) -> None:
    _two_records(tmp_path, "caution", ("delivered_verified", "unknown"))
    assert isinstance(_restart(tmp_path), StartRefusal)


def test_a_sends_done_record_still_settles_its_key(tmp_path: Path) -> None:
    """A send's rule is unchanged: done wins on its key ([V2.93] Q3)."""
    _two_records(tmp_path, "commit", ("delivered_verified", "unknown"))
    assert isinstance(_restart(tmp_path), V2Ledger)


# ---- [V2.159] (5): the pass cap counts passes with no dispatch call ---------------------------

R2_BOXES = [
    element(100 + n, "CheckBox", name, (9, 100 + n), 1)
    for n, name in enumerate(("Unsubscribe me", "Block user", "Report spam", "Unsubscribe all"))
]
"""Four check boxes of v1's R2 deny tier."""


def test_four_consented_caution_acts_in_one_task_all_dispatch(tmp_path: Path) -> None:
    checks = [act("check", target=b.id, subgoal="s2") for b in R2_BOXES]
    world = _state(*checks, screen=_page(*R2_BOXES))
    gate, outcome = _go(world, tmp_path, answers=["yes"] * 4)
    assert _r2(gate.world) == ["check"] * 4
    assert _s4(outcome).asks == 4
    assert _s4(outcome).state_verb_deny == 4
    assert outcome.reason != "gate_pass_limit"


def test_the_state_verb_count_is_of_asks_made(tmp_path: Path) -> None:
    """Three refused recomputes end at the cap; no ask was made, so none is counted."""
    world = _state(*[act("check", target=R2_BOXES[0].id, subgoal="s2")] * 4,
                   screen=dataclasses.replace(_page(*R2_BOXES), url=None))  # fmt: skip
    gate, outcome = _go(world, tmp_path)
    assert gate.asks == []
    assert (outcome.status, outcome.reason) == ("blocked", "gate_pass_limit")
    assert _s4(outcome).state_verb_deny == 0


# ---- [V2.160] (9) CA-15, (10) CA-17, (11) CA-22: which state verbs reach the ask --------------


def test_a_state_verb_of_the_r3_deny_tier_is_not_in_step(tmp_path: Path) -> None:
    world = _state(act("check", target=ACCOUNT_BOX.id, subgoal="s2"), screen=_page(ACCOUNT_BOX))
    gate, outcome = _go(world, tmp_path)
    assert gate.asks == []
    assert _r2(gate.world) == []
    assert dict(outcome.refusals) == {"not_in_step": 1}


def test_a_state_verb_whose_target_already_reads_the_wanted_state_is_in_state(
    tmp_path: Path,
) -> None:
    world = _state(CHECK)
    world.states[(DELETE_BOX.runtime_id, "on")] = True
    gate, outcome = _go(world, tmp_path)
    assert gate.asks == []
    assert _r2(gate.world) == []
    assert dict(outcome.refusals) == {"in_state": 1}


def test_the_state_wanted_table_is_the_act_ports() -> None:
    from steerai.loop2.act_port import WANTED  # noqa: PLC0415 - one pin
    from steerai.loop2.runner import STATE_WANTED  # noqa: PLC0415

    assert STATE_WANTED == WANTED


@pytest.mark.parametrize(
    ("verb", "why"),
    [("press", "query_caution"), ("click", "foreign_draft"), ("check", "deny_pattern")],
)
def test_every_caution_route_requires_commit_none(verb: str, why: str) -> None:
    from steerai.loop2.loop import RiskVerdict  # noqa: PLC0415 - one test
    from steerai.loop2.runner import _ask_route  # noqa: PLC0415

    verdict = RiskVerdict("R2", why=why)  # type: ignore[arg-type]  # each why is a RiskWhy
    kw: dict[str, Any] = {"key": "Enter"} if verb == "press" else {"target": 1}
    assert _ask_route(act(verb, commit="submit", **kw), verdict) is None
    assert _ask_route(act(verb, **kw), verdict) is not None


def test_the_gate_legend_does_not_speak_only_of_sends() -> None:
    """[V2.160] (11) CA-19: done_already and the ask refusals now meet caution acts too."""
    from steerai.loop2.controller import SYSTEM_RULES_S4  # noqa: PLC0415 - one test

    assert "never send it again" not in SYSTEM_RULES_S4
    assert "declare the send again to be asked again" not in SYSTEM_RULES_S4
    assert "refused:done_already: that action was already made" in SYSTEM_RULES_S4


def test_the_state_verb_record_is_written_of_kind_caution(tmp_path: Path) -> None:
    gate = gate_for(_state(CHECK), tmp_path)
    run_task(dataclasses.replace(task(), step=4, id=TASK_ID), gate.full())
    (entry,) = gate.ledger.inner._state.entries
    gate.ledger.inner.close()
    assert (entry.record.kind, entry.record.verb, entry.record.digest) == ("caution", "check", None)


# ---- the principal's note on #549: one 'executed step' predicate -------------------------------


def test_one_executed_step_predicate_serves_the_act_port_and_the_dispatch_close() -> None:
    import ast  # noqa: PLC0415 - one test
    import inspect  # noqa: PLC0415

    from steerai.loop2 import act_port, gate_ledger, record  # noqa: PLC0415

    assert record.executed_step(_choose_failed(*EXPANDED)) is True
    assert record.executed_step(_choose_failed()) is False
    skipped = Step("AlreadyInState", "none", "skipped")
    assert record.executed_step(_choose_failed(skipped)) is False
    for module in (act_port, gate_ledger):
        tree = ast.parse(inspect.getsource(module))
        defined = {f.name for f in ast.walk(tree) if isinstance(f, ast.FunctionDef)}
        called = {
            n.func.id for n in ast.walk(tree) if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Name)
        }  # fmt: skip
        assert "executed_step" in called, module.__name__
        assert not {"_executed_step", "executed_step"} & defined, module.__name__


# ---- [V2.163]: the act port's gated results on the caution route --------------------------------


def _gated_result(verb: str, delivery: Delivery, *steps: Step, detail: str) -> ActResult:
    code = None if steps and steps[0].outcome == "skipped" else ErrorCode.ELEMENT_NOT_ACTIONABLE
    if delivery is Delivery.DELIVERY_UNCERTAIN:
        code = ErrorCode.VERIFY_FAILED
    result = ActionResult(
        verb=verb, delivery=delivery, steps=list(steps), code=code, evidence={"detail": detail}
    )
    return ActResult(result, None)


@pytest.mark.parametrize(
    ("action", "result"),
    [
        (act("expand", target=UNSUB_LIST.id, subgoal="s2"),
         _gated_result("expand", Delivery.NOT_DELIVERED, detail="expand_needs_click")),
        (act("choose", target=UNSUB_LIST.id, option="All lists", subgoal="s2"),
         _gated_result("choose", Delivery.NOT_DELIVERED,
                       Step("AlreadyInState", "none", "skipped"), detail="left_expanded")),
    ],
    ids=["expand_needs_click", "choose_skipped_list_open"],
)  # fmt: skip
def test_a_caution_act_stopped_before_any_send_releases_its_record(
    tmp_path: Path, action: Any, result: ActResult
) -> None:
    """[V2.163]: a before-send refusal of the act port releases the record; the next start is
    accepted; the model sees the act refused `not_delivered`."""
    world = _state(action, screen=_page(UNSUB_LIST), results=[result])
    gate, outcome = _go(world, tmp_path)
    assert len(_r2(gate.world)) == 1
    assert _closed(tmp_path) == ["not_delivered"]
    assert dict(outcome.refusals).get("not_delivered") == 1
    assert isinstance(_restart(tmp_path), V2Ledger)


def test_a_choose_refused_after_expand_and_collapse_stays_unsettled(tmp_path: Path) -> None:
    """[V2.163]: the act port gives it as delivery uncertain ([V2.147]: never released)."""
    result = _gated_result("choose", Delivery.DELIVERY_UNCERTAIN, *EXPANDED, detail="no_match")
    world = _state(act("choose", target=UNSUB_LIST.id, option="All lists", subgoal="s2"),
                   screen=_page(UNSUB_LIST), results=[result])  # fmt: skip
    gate, _outcome = _go(world, tmp_path)
    assert _r2(gate.world) == ["choose"]
    assert _closed(tmp_path) == ["delivery_uncertain"]
    assert isinstance(_restart(tmp_path), StartRefusal)


def test_a_caution_enter_after_generated_text_is_asked_with_that_text_shown(
    tmp_path: Path,
) -> None:
    """The lead's ruling on #550 mismatch 3: Steer's own typed text for the field, from its
    verified type, generated or not; generated text is shown with text_from agent and the
    ask carries `generated_text`, as a send's does."""
    world = _caution_enter(RESULTS)
    world.decisions[0] = Decision(
        subgoals=SEARCH,
        actions=[act("type", target=FIELD.id, text="cheap red shoes", subgoal="s2")],
    )
    gate, _outcome = _go(world, tmp_path, answers=["no"])
    (ask,) = gate.asks
    assert (ask.params["text"], ask.params["text_from"]) == ("cheap red shoes", "agent")
    assert "generated_text" in ask.reasons
    (row,) = gate.rows
    assert (row.text, row.text_from) == ("cheap red shoes", "agent")


# ---- [V2.168] (1) CB-01: an unread group name never proves the R2 tier -------------------------


def test_a_deny_named_state_verb_whose_group_name_is_unread_is_commit_undeclared(
    tmp_path: Path,
) -> None:
    orphan = element(110, "CheckBox", "Unsubscribe me", (9, 110), 999)
    world = _state(act("check", target=orphan.id, subgoal="s2"), screen=_page(orphan))
    gate, outcome = _go(world, tmp_path)
    assert gate.asks == []
    assert _r2(gate.world) == []
    assert dict(outcome.refusals) == {"commit_undeclared": 1}


# ---- [V2.168] (2) CB-03, (3) CB-04 ------------------------------------------------------------

DRAFTED = element(111, "Edit", "Promo code", (9, 111), 1)


def test_a_query_caution_enter_with_a_foreign_draft_in_its_scope_says_so(tmp_path: Path) -> None:
    world = _caution_enter(RESULTS)
    world.screen = observed([*QUERY_PAGE, PASSWORD, DRAFTED], focus=FIELD.runtime_id)
    world.values[DRAFTED.runtime_id] = ValueFact(filled=True, digest="someone else's words")
    gate, _outcome = _go(world, tmp_path, answers=["no"])
    (ask,) = gate.asks
    assert "query_caution" in ask.reasons
    assert {"foreign_draft", "draft_filled"} <= set(ask.reasons)


SEARCH_BOX = dataclasses.replace(FIELD, role="ComboBox")
"""The search field as an editable combobox (most site search boxes)."""


@pytest.mark.parametrize(("expanded", "asked"), [(True, 0), (None, 0), (False, 1)])
def test_a_caution_enter_in_a_combobox_with_its_list_open_is_suggestions_open(
    tmp_path: Path, expanded: bool | None, asked: int
) -> None:
    world = _caution_enter(RESULTS)
    page = [SEARCH_BOX if e.id == FIELD.id else e for e in [*QUERY_PAGE, PASSWORD]]
    world.screen = observed(page, focus=FIELD.runtime_id)
    world.states[(FIELD.runtime_id, "expanded")] = expanded
    gate, outcome = _go(world, tmp_path, answers=["no"])
    assert len(gate.asks) == asked
    assert _r2(gate.world) == []
    if not asked:
        assert dict(outcome.refusals) == {"suggestions_open": 1}
