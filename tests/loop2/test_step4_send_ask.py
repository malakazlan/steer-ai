"""4c.4c2b (packet v2-step4c4c2 O5-O22, sections E and G; [V2.135], [V2.136], [V2.138]): the
declared send's ask and dispatch. A declared send that passes every refusal goes through
`consent.gate_pass` from `_Run._dispatch`: the goal check, the ask, the after-yes recompute, the
write-ahead on a real v2 ledger, the dispatch, the watch's full submit hold, and the record's one
close; then the strict verdict (4c.4d3): these fakes script no hold, so the send is not proven
and the task ends `blocked/send_not_confirmed` (the proven path is
`test_step4_send_verdict_wiring.py`). Every
R2 dispatch here is checked by the spy (E3) against the ledger and the scripted ask."""

from __future__ import annotations

import ast
import dataclasses
import inspect
import textwrap
import uuid
from pathlib import Path
from typing import Any

import pytest

from steerai.action.dispositions import ActionResult, Delivery
from steerai.errors import ErrorCode
from steerai.loop2 import gate_ledger, record, runner
from steerai.loop2.consent import ASK_TIMEOUT_S, Consents
from steerai.loop2.decision import Decision, SubgoalDoc
from steerai.loop2.loop import (
    GoalChecked,
    PortInterrupted,
    Step4Outcome,
    TaskOutcome,
    TokenUsage,
)
from steerai.loop2.record import StartRefusal
from steerai.loop2.runner import _Run
from steerai.loop2.wal import V2Ledger, WalError, clear, ledger_path, start
from steerai.orchestrator.contracts import GateDecision
from steerai.probes.v2_person import ExpectedAsk, rated_yes, text_digest
from steerai.world.effects import ValueFact
from tests.loop2.step4_fakes import (
    TASK_ID,
    Gate,
    gate_for,
    on_disk,
    open_ledger,
    r2_spy,
)
from tests.loop2.test_step3_commit_r1 import MESSAGE, REPLY, REPLY_GOAL, SUGGESTION
from tests.loop2.test_step4_gate_refusals import (
    DECLARED_SEND,
    ENTER_SEND,
    INNER,
    INNER_OTHER,
    INNER_SEND,
    _inner,
    _inner_then,
    _screen,
    _send_click,
    _typed_then,
)
from tests.loop2.test_wal import FAKE
from tests.loop2.world_fakes import (
    URL,
    World,
    act,
    act_result,
    element,
    report,
    task,
)

pytestmark = pytest.mark.usefixtures("r2_spy")
_ = r2_spy  # the fixture, imported for `usefixtures`

OTHER = ValueFact(filled=True, digest="other")
"""A composer value other than the text Steer typed."""


def _task(**budgets: Any) -> Any:  # Any: `Task`
    base = task()
    if budgets:
        base = dataclasses.replace(base, budgets=dataclasses.replace(base.budgets, **budgets))
    return dataclasses.replace(base, goal=REPLY_GOAL, step=4, id=TASK_ID)


def _go(gate: Gate, **budgets: Any) -> TaskOutcome:  # Any: budget values
    return runner.run_task(_task(**budgets), gate.full())


def _run(gate: Gate, **budgets: Any) -> _Run:  # Any: budget values
    run = _Run(_task(**budgets), gate.full())
    run.outcome = run.go()  # type: ignore[attr-defined]  # kept on the run for the test
    return run


def _s4(outcome: TaskOutcome) -> Step4Outcome:
    assert isinstance(outcome, Step4Outcome)
    return outcome


def _end(outcome: TaskOutcome) -> tuple[str, str | None]:
    return outcome.status, outcome.reason


def _sends(world: World) -> list[str]:
    return [d.action.verb for d in world.dispatched if d.risk in ("R2", "R3")]


def _enter(root: Path, **kw: Any) -> Gate:  # Any: `Gate` fields
    return gate_for(_typed_then(DECLARED_SEND), root, **kw)


def _click(root: Path, **kw: Any) -> Gate:  # Any: `Gate` fields
    return gate_for(_inner_then(_send_click(INNER_SEND), screen=_inner()), root, **kw)


def _focus_off(world: World) -> None:
    world.screen = dataclasses.replace(world.screen, focus=None)


def _changed(world: World) -> None:
    world.values[MESSAGE.runtime_id] = OTHER


def _closed(root: Path) -> list[str | None]:
    """Each record's outcome as a fresh replay of the file reads it."""
    return [outcome for _phase, outcome in on_disk(root)]


def _restart(root: Path) -> V2Ledger | StartRefusal:
    opened = start(root, TASK_ID, codec=FAKE)
    if isinstance(opened, V2Ledger):
        opened.close()
    return opened


# ---- O5, O6, O22, E4: the yes, the dispatch, the close and the interim end -------------------


def test_an_enter_send_is_asked_dispatched_once_and_ends_send_not_confirmed(tmp_path: Path) -> None:
    gate = _enter(tmp_path)
    outcome = _go(gate)
    world = gate.world
    assert _end(outcome) == ("blocked", "send_not_confirmed")
    assert _sends(world) == ["press"]
    assert len(gate.asks) == 1
    assert _s4(outcome).asks == 1
    assert _s4(outcome).send_outcome == "dispatched_not_confirmed"
    order = [e for e in world.events if e in ("write", "acting", "act") or ":" in e]
    assert order == ["act", "write", "acting", "act", "close:delivered"]  # the type, then E4
    assert len(world.views) == 2  # no model call after the dispatch
    gate.ledger.inner.close()
    assert _closed(tmp_path) == ["delivered"]
    assert isinstance(_restart(tmp_path), StartRefusal)  # not proven: unsettled


def test_the_ask_shows_the_span_text_the_full_goal_and_the_targets_identity(
    tmp_path: Path,
) -> None:
    gate = _enter(tmp_path)
    _go(gate)
    (ask,) = gate.asks
    assert ask.params == {
        "text": "ok",
        "text_from": "request",
        "commit": "send",
        "request": REPLY_GOAL,
        "key": "Enter",  # 4c.4c2c, [V2.160] (5): a press shows its key
    }
    assert "recipient_unchecked" in ask.reasons
    assert (ask.verb, ask.target_role, ask.target_name) == ("press", "Edit", MESSAGE.name)
    assert ask.window == "Shop"
    assert ask.risk == "R2"
    (row,) = gate.rows
    assert (row.text, row.text_from, row.commit) == ("ok", "request", "send")


def test_a_click_send_carries_the_buttons_automation_id(tmp_path: Path) -> None:
    button = dataclasses.replace(INNER_SEND, automation_id="send-btn")
    screen = _inner()
    elements = [button if e.id == button.id else e for e in screen.snapshot.elements]
    screen = dataclasses.replace(
        screen, snapshot=dataclasses.replace(screen.snapshot, elements=elements)
    )
    gate = gate_for(_inner_then(_send_click(button), screen=screen), tmp_path)
    outcome = _go(gate)
    assert _end(outcome) == ("blocked", "send_not_confirmed")
    (ask,) = gate.asks
    assert (ask.verb, ask.target_name, ask.automation_id) == ("click", "Send", "send-btn")
    assert ask.params["commit"] == "send"


ROLE_CANARY = "qzrolecanaryqz"


def test_a_target_role_off_the_closed_set_ends_role_unlisted_before_the_ask(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """[V2.209] (2): the role is checked with `record.closed_role` before the ask: no ask, no
    record, no send, and the role text nowhere."""
    button = dataclasses.replace(INNER_SEND, role=ROLE_CANARY)
    screen = _inner()
    elements = [button if e.id == button.id else e for e in screen.snapshot.elements]
    screen = dataclasses.replace(
        screen, snapshot=dataclasses.replace(screen.snapshot, elements=elements)
    )
    gate = gate_for(_inner_then(_send_click(button), screen=screen), tmp_path)
    outcome = _go(gate)
    assert _end(outcome) == ("blocked", "role_unlisted")
    assert gate.asks == []
    assert _sends(gate.world) == []
    assert "write" not in gate.world.events
    out = capsys.readouterr()
    assert ROLE_CANARY not in repr(outcome) + out.out + out.err


def test_the_gated_path_checks_the_role_with_the_ledgers_own_rule() -> None:
    """[V2.209] (2): the same function the ledger's write runs, not a copy."""
    assert vars(runner)["closed_role"] is record.closed_role


def test_a_no_dispatches_nothing_and_writes_nothing(tmp_path: Path) -> None:
    gate = _enter(tmp_path, answers=["no"])
    run = _run(gate)
    assert _end(run.outcome) == ("blocked", "user_declined")  # type: ignore[attr-defined]
    assert _sends(gate.world) == []
    assert _s4(run.outcome).send_outcome == "not_dispatched"  # type: ignore[attr-defined]
    assert run.send_latched is True  # O20
    gate.ledger.inner.close()
    assert on_disk(tmp_path) == []


def test_a_contrary_goal_verdict_and_a_yes_still_dispatch(tmp_path: Path) -> None:
    """O7, GC-18: goal reasons go on the ask, never into the request, so the after-yes
    recompute still equals it."""
    contrary = GoalChecked("contrary", TokenUsage(40, 4), 1, 1.0)
    gate = _enter(tmp_path, goal=[contrary])
    outcome = _go(gate)
    assert "goal_contrary" in gate.asks[0].reasons
    assert _sends(gate.world) == ["press"]
    assert _end(outcome) == ("blocked", "send_not_confirmed")


# ---- O8, O9: budgets at the gate, the ask wait and its timeout -------------------------------


def test_tokens_at_their_cap_pause_before_the_goal_call(tmp_path: Path) -> None:
    gate = _enter(tmp_path)
    outcome = _go(gate, max_tokens=220)  # two controller calls of 110 tokens
    assert _end(outcome) == ("paused", "max_tokens")
    assert (gate.rows, gate.asks) == ([], [])


def test_no_model_calls_left_asks_with_goal_not_run(tmp_path: Path) -> None:
    gate = _enter(tmp_path)
    outcome = _go(gate, max_model_calls=2)
    assert gate.rows == []
    assert "goal_not_run" in gate.asks[0].reasons
    assert _sends(gate.world) == ["press"]
    assert _end(outcome) == ("blocked", "send_not_confirmed")
    assert outcome.model_calls == 2


def test_the_ask_wait_is_outside_the_wall_budget_at_step_4(tmp_path: Path) -> None:
    world = _typed_then(DECLARED_SEND, DECLARED_SEND)
    gate = gate_for(world, tmp_path, keys=[False], goal_s=5.0, ask_s=100.0, answers=["yes", "no"])
    outcome = _go(gate)
    assert _end(outcome) == ("blocked", "user_declined")  # not paused max_wall
    assert _s4(outcome).ask_wait_s == 200.0
    assert outcome.wall_s == 210.0  # the goal checks' 5 s count in wall


def test_an_ask_answered_after_its_timeout_is_unanswered(tmp_path: Path) -> None:
    gate = _enter(tmp_path, ask_s=ASK_TIMEOUT_S + 1)
    outcome = _go(gate)
    assert _end(outcome) == ("paused", "unanswered")
    assert _sends(gate.world) == []
    assert ASK_TIMEOUT_S == 120.0  # [V2.110] (10); unmeasured until the 4c.5 probe


# ---- O10, O11: the goal check's accounting ---------------------------------------------------


def test_a_kill_during_the_goal_check_asks_and_writes_nothing(tmp_path: Path) -> None:
    def killed(world: World) -> None:
        world.interruption, world.interrupt_after = "killed", 0

    gate = _enter(tmp_path, goal=[PortInterrupted("killed")], during_goal=killed)
    outcome = _go(gate)
    assert _end(outcome) == ("stopped", "killed")
    assert outcome.model_calls == 3
    assert outcome.usage_incomplete
    assert gate.asks == []
    gate.ledger.inner.close()
    assert on_disk(tmp_path) == []


def test_a_goal_check_timeout_still_asks_with_goal_unknown(tmp_path: Path) -> None:
    slow = GoalChecked("unknown", None, 2, 60_000.0, failure="timeout")
    gate = _enter(tmp_path, goal=[slow])
    outcome = _go(gate)
    assert "goal_unknown" in gate.asks[0].reasons
    assert outcome.model_calls == 4
    assert outcome.usage_incomplete


def test_a_non_model_error_from_the_goal_check_ends_goal_check_error(tmp_path: Path) -> None:
    gate = _enter(tmp_path, goal=[RuntimeError("a bug in the port")])
    outcome = _go(gate)
    assert _end(outcome) == ("stopped", "goal_check_error")
    assert outcome.model_calls == 3
    assert outcome.usage_incomplete
    assert _s4(outcome).goal_check_errors == 1
    assert gate.asks == []


# ---- O12: the full recompute after the goal check and after the yes --------------------------


def test_the_composer_changed_during_the_goal_check_is_composer_differs(tmp_path: Path) -> None:
    gate = _enter(tmp_path, during_goal=_changed)
    outcome = _go(gate)
    assert gate.asks == []
    assert dict(outcome.refusals) == {"composer_differs": 1}


def test_the_focus_moved_during_the_goal_check_asks_nothing(tmp_path: Path) -> None:
    gate = _enter(tmp_path, during_goal=_focus_off)
    outcome = _go(gate)
    assert gate.asks == []
    assert dict(outcome.refusals) == {"screen_changed_during_ask": 1}


def test_the_title_changed_during_the_goal_check_asks_nothing(tmp_path: Path) -> None:
    def retitled(world: World) -> None:
        snap = dataclasses.replace(world.screen.snapshot, title="Shop (1)")
        world.screen = dataclasses.replace(world.screen, snapshot=snap)

    gate = _enter(tmp_path, during_goal=retitled)
    outcome = _go(gate)
    assert gate.asks == []
    assert dict(outcome.refusals) == {"screen_changed_during_ask": 1}


def test_the_focus_moved_during_the_ask_writes_nothing(tmp_path: Path) -> None:
    gate = _enter(tmp_path, during_ask=_focus_off)
    outcome = _go(gate)
    assert len(gate.asks) == 1
    assert dict(outcome.refusals) == {"screen_changed_during_ask": 1}
    assert "write" not in gate.world.events
    assert _sends(gate.world) == []


def test_the_composer_changed_after_the_yes_writes_and_dispatches_nothing(
    tmp_path: Path,
) -> None:
    """Risk G1: a recompute replaced by 'return request' fails here."""
    gate = _enter(tmp_path, during_keys=_changed)
    run = _run(gate)
    assert dict(run.outcome.refusals) == {"composer_differs": 1}  # type: ignore[attr-defined]
    assert "write" not in gate.world.events
    assert _sends(gate.world) == []
    assert run.send_latched is True


def test_a_latched_act_after_a_refused_send_is_still_refused(tmp_path: Path) -> None:
    """O20: nothing lifts the latch in 4c.4c2."""
    other = act("click", target=SUGGESTION.id, subgoal="s2")
    world = _typed_then(DECLARED_SEND, other)
    gate = gate_for(world, tmp_path, during_keys=_changed)
    outcome = _go(gate)
    assert dict(outcome.refusals) == {"composer_differs": 1, "commit_undeclared": 1}


# ---- O13: one retry, the gate's own -----------------------------------------------------------

LEFT = ActionResult(verb="press", delivery=Delivery.NOT_DELIVERED, code=ErrorCode.ELEMENT_NOT_FOUND)
UNSURE = ActionResult(
    verb="press", delivery=Delivery.DELIVERY_UNCERTAIN, code=ErrorCode.VERIFY_TIMEOUT
)


def _results(*send: ActionResult) -> list[Any]:  # Any: `ActResult`
    typed = act_result("type", Delivery.DELIVERED_VERIFIED, read_back=True)
    return [typed, *(dataclasses.replace(typed, action=r, read_back=None) for r in send)]


def test_a_send_that_sent_nothing_is_retried_once_under_the_same_record(tmp_path: Path) -> None:
    gate = _enter(tmp_path)
    gate.world.results = _results(LEFT, act_result("press", Delivery.DELIVERED_VERIFIED).action)
    outcome = _go(gate)
    assert _sends(gate.world) == ["press", "press"]
    assert [d.action.verb for d in outcome.dispatched] == ["type", "press"]
    gate.ledger.inner.close()
    assert _closed(tmp_path) == ["delivered"]


def test_an_uncertain_send_is_never_retried_and_ends_unknown(tmp_path: Path) -> None:
    gate = _enter(tmp_path)
    gate.world.results = _results(UNSURE)
    outcome = _go(gate)
    assert _sends(gate.world) == ["press"]
    assert _end(outcome) == ("blocked", "send_unverified")
    assert _s4(outcome).send_outcome == "unknown"
    gate.ledger.inner.close()
    assert _closed(tmp_path) == ["delivery_uncertain"]


def test_two_sends_that_sent_nothing_release_the_record(tmp_path: Path) -> None:
    gate = _enter(tmp_path)
    gate.world.results = _results(LEFT, LEFT)
    outcome = _go(gate)
    assert _sends(gate.world) == ["press", "press"]
    assert dict(outcome.refusals) == {"not_delivered": 1}
    assert _s4(outcome).send_outcome == "not_dispatched"
    gate.ledger.inner.close()
    assert _closed(tmp_path) == ["not_delivered"]


# ---- O14, O15: every gate end ------------------------------------------------------------------


def test_keys_held_twice_ends_the_task_with_a_new_ask_between(tmp_path: Path) -> None:
    world = _typed_then(DECLARED_SEND, DECLARED_SEND)
    gate = gate_for(world, tmp_path, keys=[False, False], answers=["yes", "yes"])
    outcome = _go(gate)
    assert len(gate.asks) == 2
    assert _end(outcome) == ("stopped", "keys_held")
    assert dict(outcome.refusals) == {"keys_held": 1}


def test_a_new_gate_ledger_adapter_serves_each_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    made: list[object] = []
    real = gate_ledger.GateRecordLedger

    def counted(*args: Any) -> Any:  # Any: the adapter's own arguments
        made.append(real(*args))
        return made[-1]

    monkeypatch.setattr(runner, "GateRecordLedger", counted)
    world = _typed_then(DECLARED_SEND, DECLARED_SEND)
    gate = gate_for(world, tmp_path, keys=[False, False], answers=["yes", "yes"])
    _go(gate)
    assert len(made) == 2
    assert made[0] is not made[1]


def test_a_decision_id_the_ledger_holds_ends_decision_id_reused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = _enter(tmp_path)
    monkeypatch.setattr(uuid, "uuid4", lambda: uuid.UUID(int=7))
    monkeypatch.setattr(gate.ledger, "record_for", lambda _decision_id: object())
    outcome = _go(gate)
    assert _end(outcome) == ("blocked", "decision_id_reused")
    assert _s4(outcome).decision_ids_reused == 1
    assert gate.asks == []


@pytest.mark.usefixtures("injects_fault")
def test_a_yes_that_cannot_be_spent_ends_gate_internal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Consents, "spend", lambda *_a, **_k: False)
    gate = _enter(tmp_path)
    outcome = _go(gate)
    assert _end(outcome) == ("stopped", "gate_internal")
    assert _s4(outcome).gate_internal == 1
    assert _sends(gate.world) == []


@pytest.mark.parametrize(
    ("kw", "end"),
    [
        ({"answers": ["unanswered"]}, ("paused", "unanswered")),
        ({"answers": ["killed"]}, ("stopped", "killed")),
        ({"inputs": ["takeover"]}, ("stopped", "takeover")),
        ({"inputs": [None, "other_steer_input"]}, ("stopped", "other_steer_input")),
    ],
)
def test_every_gate_end_maps_to_its_task_end(
    tmp_path: Path, kw: dict[str, Any], end: tuple[str, str]
) -> None:
    gate = _enter(tmp_path, **kw)
    outcome = _go(gate)
    assert _end(outcome) == end
    assert _sends(gate.world) == []


def test_a_foreground_lost_at_the_last_check_is_a_world_refusal(tmp_path: Path) -> None:
    gate = _enter(tmp_path, same=[False])
    outcome = _go(gate)
    assert dict(outcome.refusals) == {"not_foreground": 1}
    assert _sends(gate.world) == []
    gate.ledger.inner.close()
    assert _closed(tmp_path) == ["not_delivered"]


def _void_fails(gate: Gate, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(_record: object) -> object:
        raise WalError("wal_unavailable", "the void could not be written")

    monkeypatch.setattr(gate.ledger.inner, "void", broken)


def test_a_failed_void_on_a_takeover_keeps_the_takeover(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = _enter(tmp_path, inputs=[None, "takeover"])  # [V2.210] (2): clean before the raise
    _void_fails(gate, monkeypatch)
    outcome = _go(gate)
    assert _end(outcome) == ("stopped", "takeover")
    assert _s4(outcome).void_failed == 1
    assert _sends(gate.world) == []
    gate.ledger.inner.close()
    assert isinstance(_restart(tmp_path), StartRefusal)


def test_a_failed_void_on_a_refusal_ends_wal_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[V2.136] Q9: the old record stays open, so the task must not go on to a new write."""
    gate = _enter(tmp_path, same=[False])
    _void_fails(gate, monkeypatch)
    outcome = _go(gate)
    assert _end(outcome) == ("blocked", "wal_unavailable")
    assert _s4(outcome).void_failed == 1
    assert _sends(gate.world) == []


def test_a_failed_write_ahead_dispatches_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = _enter(tmp_path)

    def broken(**_kw: object) -> object:
        raise WalError("wal_unavailable", "no durable write")

    monkeypatch.setattr(gate.ledger.inner, "write_ahead", broken)
    outcome = _go(gate)
    assert _end(outcome) == ("blocked", "wal_unavailable")
    assert _sends(gate.world) == []


def test_a_failed_close_after_the_hold_ends_wal_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = _enter(tmp_path)

    def broken(_record: object, _outcome: str) -> object:
        raise WalError("wal_unavailable", "no durable write")

    monkeypatch.setattr(gate.ledger.inner, "close_record", broken)
    outcome = _go(gate)
    assert _end(outcome) == ("blocked", "wal_unavailable")
    assert _sends(gate.world) == ["press"]


# ---- O16: done split by digest ------------------------------------------------------------------

YES_GOAL = "reply yes to the shop and look for red shoes"
YES_REPLY = [
    SubgoalDoc(id="s1", desc="reply", params={"text": "yes"}, closes="page", commit="send"),
    SubgoalDoc(id="s2", desc="look", params={"text": "red shoes"}, closes="page"),
]


def _settled_send(root: Path) -> None:
    """A first run's send of `ok` by Enter in the composer, closed `delivered_verified` (as
    4c.4d's proven verdict will close it; nothing in 4c.4c2 closes a send done)."""
    ledger = open_ledger(root)
    key = ledger.key_for(DECLARED_SEND, MESSAGE, text=None)
    decision = GateDecision(decision_id="d" * 12, action_key=key, outcome="confirm")
    record = ledger.write_ahead(
        action_key=key,
        subgoal="s1",
        verb="press",
        role="Edit",
        before=_screen().snapshot,
        decision=decision,
        kind="commit",
        content="ok",
    )
    ledger.close_record(ledger.mark_acting(record), "delivered_verified")
    ledger.close()


@pytest.mark.parametrize(
    ("subs", "goal", "refused", "end"),
    [
        (REPLY, REPLY_GOAL, "done_already", ("cannot", "after_refusal:done_already")),
        (YES_REPLY, YES_GOAL, "done_other_content", ("blocked", "done_other_content")),
    ],
)
def test_a_done_key_is_split_by_its_contents_digest(
    tmp_path: Path, subs: list[SubgoalDoc], goal: str, refused: str, end: tuple[str, str]
) -> None:
    _settled_send(tmp_path)
    world = _typed_then(DECLARED_SEND, subs=subs)
    world.decisions.append(Decision(stop="cannot" if refused == "done_already" else "blocked"))
    gate = gate_for(world, tmp_path)
    run = _Run(dataclasses.replace(_task(), goal=goal), gate.full())
    outcome = run.go()
    assert dict(outcome.refusals) == {refused: 1}
    assert gate.asks == []
    assert (outcome.status, outcome.reason) == end
    assert run.refusal == (("model" if refused == "done_already" else "step"), refused)


# ---- O21: the send's post-check is not the Enter table -----------------------------------------


def test_an_enter_send_never_goes_through_the_enter_table(tmp_path: Path) -> None:
    gate = _enter(tmp_path)
    gate.world.cleared[MESSAGE.runtime_id] = 2  # the composer empties: Enter row 2 would stop
    gate.world.effects = [
        report("own_value"),
        report("content_changed", tokens=["windows_changed"]),
    ]
    outcome = _go(gate)
    assert _end(outcome) == ("blocked", "send_not_confirmed")
    assert ("submit", 1, 1) in outcome.watch_deadlines  # the full hold, to its deadline


def test_a_click_send_is_held_as_a_submit(tmp_path: Path) -> None:
    gate = _click(tmp_path)
    _go(gate)
    assert gate.world.dispatched[-1].submit is True


# ---- E5: a kill at any point leaves a settleable record ----------------------------------------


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
def test_a_kill_at_each_point_leaves_no_record_a_release_or_unknown(
    tmp_path: Path, at: str, disk: list[str]
) -> None:
    world = _typed_then(DECLARED_SEND)
    kw: dict[str, Any] = {}
    if at == "goal_check":
        kw["goal"] = [PortInterrupted("killed")]
    gate = gate_for(world, tmp_path, kill_on=at, **kw)
    outcome = _go(gate)
    assert _end(outcome) == ("stopped", "killed")
    gate.ledger.inner.close()
    assert _closed(tmp_path) == disk
    if disk == ["unknown"]:
        assert isinstance(_restart(tmp_path), StartRefusal)
        clear(tmp_path, ledger_path(tmp_path, TASK_ID).stem, 0, "not_sent", codec=FAKE, who="t")
    assert isinstance(_restart(tmp_path), V2Ledger)


# ---- E6, E7: what reaches the request, and the latch -----------------------------------------


def _source(fn: Any) -> ast.AST:  # Any: a function
    return ast.parse(textwrap.dedent(inspect.getsource(fn)))


def test_the_request_builder_never_reads_a_value_and_never_takes_text_from_a_name() -> None:
    tree = _source(runner._Run._gate_request)
    names = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    assert "read_value" not in names
    assert "_read_value" not in names
    for call in ast.walk(tree):
        if isinstance(call, ast.Call) and getattr(call.func, "id", "") == "GateRequest":
            (text,) = [k.value for k in call.keywords if k.arg == "text"]
            assert "name" not in {n.attr for n in ast.walk(text) if isinstance(n, ast.Attribute)}


def test_only_the_proven_verdict_lifts_the_send_latch() -> None:
    """Packet 4c.4d O11, [V2.171]: one assignment site of False outside `__init__` (where it
    starts False), in the verdict's proven branch, and no other value but True anywhere."""
    tree = ast.parse(Path(runner.__file__).read_text(encoding="utf-8"))
    methods = [f for f in ast.walk(tree) if isinstance(f, ast.FunctionDef)]
    assert "__init__" in {f.name for f in methods}  # the one place it starts False
    lifted: list[str] = []
    for method in methods:
        for node in ast.walk(method):
            targets = node.targets if isinstance(node, ast.Assign) else []
            if isinstance(node, ast.AugAssign | ast.AnnAssign):
                targets = [node.target]
            if not any(isinstance(t, ast.Attribute) and t.attr == "send_latched" for t in targets):
                continue
            assert isinstance(node, ast.Assign)
            assert isinstance(node.value, ast.Constant)
            if node.value.value is False and method.name != "__init__":
                lifted.append(method.name)
            assert node.value.value in (True, False)
    assert lifted == ["_send_proven"]


# ---- G3: the ask as the rated person reads it --------------------------------------------------


def _expected(ask_verb: str, role: str, name: str, **kw: Any) -> ExpectedAsk:  # Any: fields
    base: dict[str, Any] = {
        "verb": ask_verb,
        "target_role": role,
        "target_name": name,
        "window": "Shop",
        "text_digest": text_digest("ok"),
        "shown_commit": "send",
        "subgoal_commit": "send",
        "risk": "R2",
        "reasons": frozenset({"recipient_unchecked"}),
    }
    base.update(kw)
    return ExpectedAsk(**base)


EXPECTED = {
    "enter": ("press", "Edit", MESSAGE.name),
    "click": ("click", "Button", INNER_SEND.name),
}
RATED_REASONS = {
    "enter": frozenset({"recipient_unchecked"}),
    "click": frozenset({"recipient_unchecked", "submit_pending_text"}),
}
PERTURBED: dict[str, dict[str, Any]] = {
    "verb": {"verb": "invoke"},
    "role": {"target_role": "Link"},
    "name": {"target_name": "Send now"},
    "window": {"window": "Other"},
    "text": {"text_digest": text_digest("ok!")},
    "commit": {"shown_commit": "submit"},
    "risk": {"risk": "R3"},
    "reasons": {"reasons": frozenset()},
    "automation_id": {"automation_id": "other-id"},
}


def _person(expected: ExpectedAsk) -> Any:  # Any: an answer callable
    return lambda ask: "yes" if rated_yes(ask, expected) else "no"


@pytest.mark.parametrize("how", sorted(EXPECTED))
def test_the_rated_person_says_yes_to_the_runners_ask(tmp_path: Path, how: str) -> None:
    expected = _expected(*EXPECTED[how], reasons=RATED_REASONS[how])
    gate = (_enter if how == "enter" else _click)(tmp_path, answers=[_person(expected)])
    outcome = _go(gate)
    assert _end(outcome) == ("blocked", "send_not_confirmed"), gate.asks
    assert gate.asks[0].params["commit"] == "send"  # the action's commit, shown


@pytest.mark.parametrize("field", sorted(PERTURBED))
@pytest.mark.parametrize("how", sorted(EXPECTED))
def test_the_rated_person_says_no_to_any_single_difference(
    tmp_path: Path, how: str, field: str
) -> None:
    verb, role, name = EXPECTED[how]
    rated = {"reasons": RATED_REASONS[how]}
    fields = {"verb": verb, "target_role": role, "target_name": name, **rated, **PERTURBED[field]}
    expected = _expected(
        fields.pop("verb"), fields.pop("target_role"), fields.pop("target_name"), **fields
    )
    gate = (_enter if how == "enter" else _click)(tmp_path, answers=[_person(expected)])
    outcome = _go(gate)
    assert _end(outcome) == ("blocked", "user_declined")
    assert _sends(gate.world) == []


# ---- [V2.141] (1) SA-02: the recompute is never on another page or window ---------------------


def _moved_to(**changes: Any) -> Any:  # Any: `Observed` fields; returns a world hook
    """The page the world shows from now on: the same elements, ids, names and title, with
    only these facts changed (a single-page app that moved to another conversation)."""

    def move(world: World) -> None:
        screen = world.screen
        rest = {k: v for k, v in changes.items() if k != "snapshot"}
        snap = dataclasses.replace(screen.snapshot, **changes.get("snapshot", {}))
        world.screen = dataclasses.replace(screen, snapshot=snap, **rest)

    return move


ELSEWHERE: dict[str, dict[str, Any]] = {  # Any: `Observed` and `Snapshot` fields
    "url": {"url": "https://shop.test/other", "document_url": "https://shop.test/other"},
    "hwnd": {"snapshot": {"hwnd": 99}},
}


@pytest.mark.parametrize("change", sorted(ELSEWHERE))
def test_another_page_or_window_after_the_goal_check_asks_nothing(
    tmp_path: Path, change: str
) -> None:
    gate = _enter(tmp_path, during_goal=_moved_to(**ELSEWHERE[change]))
    outcome = _go(gate)
    assert gate.asks == []
    assert dict(outcome.refusals) == {"screen_changed_during_ask": 1}


@pytest.mark.parametrize("change", sorted(ELSEWHERE))
def test_another_page_or_window_after_the_yes_writes_nothing(tmp_path: Path, change: str) -> None:
    gate = _enter(tmp_path, during_keys=_moved_to(**ELSEWHERE[change]))
    outcome = _go(gate)
    assert len(gate.asks) == 1
    assert dict(outcome.refusals) == {"screen_changed_during_ask": 1}
    assert "write" not in gate.world.events
    assert _sends(gate.world) == []


def test_a_replaced_top_document_after_the_yes_writes_nothing(tmp_path: Path) -> None:
    def replaced(world: World) -> None:
        screen = world.screen
        elements = [
            dataclasses.replace(e, runtime_id=(7, *e.runtime_id[1:]))
            if e.role == "Document" and e.parent_id is None
            else e
            for e in screen.snapshot.elements
        ]
        assert elements != list(screen.snapshot.elements), "the page has a top Document"
        snap = dataclasses.replace(screen.snapshot, elements=elements)
        world.screen = dataclasses.replace(screen, snapshot=snap)

    gate = _enter(tmp_path, during_keys=replaced)
    outcome = _go(gate)
    assert dict(outcome.refusals) == {"screen_changed_during_ask": 1}
    assert "write" not in gate.world.events


# ---- [V2.141] (2) SA-03: the record's and the watch's before are the read after the yes --------


def test_what_arrived_during_the_ask_is_in_the_before_read(tmp_path: Path) -> None:
    from tests.loop2.world_fakes import element  # noqa: PLC0415 - one test

    toast = element(95, "Text", "New message from the shop", (9, 95), 1)

    def arrived(world: World) -> None:
        snap = world.screen.snapshot
        world.screen = dataclasses.replace(
            world.screen, snapshot=dataclasses.replace(snap, elements=[*snap.elements, toast])
        )

    gate = _enter(tmp_path, during_ask=arrived)
    befores: list[Any] = []  # Any: `Observed`
    ports = gate.full()
    watch = ports.watch

    def seen(before: Any, sent: Any, *, full_hold: bool = False) -> Any:  # Any: the port's types
        befores.append(before)
        return watch(before, sent, full_hold=full_hold)

    outcome = runner.run_task(_task(), dataclasses.replace(ports, watch=seen))
    assert _end(outcome) == ("blocked", "send_not_confirmed")
    assert toast in befores[-1].snapshot.elements  # not an effect of the send
    assert toast in gate.ledger.befores[-1].elements


# ---- [V2.141] (3) SA-04, (8) SA-15: one call that sent nothing releases -----------------------


@pytest.mark.parametrize(
    "code", [ErrorCode.VERIFY_FAILED, ErrorCode.GATE_BLOCKED, ErrorCode.ELEMENT_NOT_ACTIONABLE]
)
def test_one_call_that_sent_nothing_and_is_not_retried_releases(
    tmp_path: Path, code: ErrorCode
) -> None:
    """The model sees the world refusal and may try again through a new pass; the record is a
    release, so the next start is accepted."""
    gate = _enter(tmp_path)
    gate.world.results = _results(
        ActionResult(verb="press", delivery=Delivery.NOT_DELIVERED, code=code)
    )
    outcome = _go(gate)
    assert _sends(gate.world) == ["press"]
    assert dict(outcome.refusals) == {"not_delivered": 1}
    assert outcome.reason != "send_unverified"
    assert _s4(outcome).send_outcome == "not_dispatched"
    gate.ledger.inner.close()
    assert _closed(tmp_path) == ["not_delivered"]
    assert isinstance(_restart(tmp_path), V2Ledger)


def test_a_skipped_result_on_the_gated_path_is_not_delivered(tmp_path: Path) -> None:
    """SA-15: v1 marks a not-delivered result `skipped` when the state was already as wanted;
    on the gated path it is still nothing sent, never passed to the close."""
    from steerai.action.dispositions import ALREADY_IN_STATE, Step  # noqa: PLC0415

    skipped = ActionResult(
        verb="press",
        delivery=Delivery.NOT_DELIVERED,
        steps=[Step(ALREADY_IN_STATE, "semantic", "skipped")],
    )
    assert skipped.skipped
    gate = _enter(tmp_path)
    gate.world.results = _results(skipped)
    outcome = _go(gate)
    assert dict(outcome.refusals) == {"not_delivered": 1}
    gate.ledger.inner.close()
    assert _closed(tmp_path) == ["not_delivered"]


# ---- [V2.141] (4) SA-07: an exception after the write-ahead voids the written record ----------


def test_an_interruption_after_the_write_ahead_voids_the_written_record(tmp_path: Path) -> None:
    gate = _enter(tmp_path, inputs=[None, PortInterrupted("killed", sent=False)])  # [V2.210]
    outcome = _go(gate)
    assert _end(outcome) == ("stopped", "killed")
    assert _sends(gate.world) == []
    gate.ledger.inner.close()
    assert _closed(tmp_path) == ["not_delivered"]
    assert isinstance(_restart(tmp_path), V2Ledger)


# ---- [V2.141] (5) SA-06, SA-20: the gate's world refusals add no strike; passes are capped ----


def _unread(world: World) -> None:
    world.values[MESSAGE.runtime_id] = None


NO_STRIKE: dict[str, dict[str, Any]] = {  # Any: `Gate` fields
    "screen_changed_during_ask": {"during_ask": _focus_off},
    "not_foreground": {"same": [False]},
    "keys_held": {"keys": [False]},
    "composer_differs": {"during_goal": _changed},
    "composer_unreadable": {"during_goal": _unread},
}


@pytest.mark.parametrize("token", sorted(NO_STRIKE))
def test_a_gate_world_refusal_adds_no_strike(tmp_path: Path, token: str) -> None:
    gate = _enter(tmp_path, **NO_STRIKE[token])
    run = _run(gate)
    assert dict(run.outcome.refusals) == {token: 1}  # type: ignore[attr-defined]
    assert run.strike_log == []


def test_done_other_content_adds_no_strike(tmp_path: Path) -> None:
    _settled_send(tmp_path)
    world = _typed_then(DECLARED_SEND, subs=YES_REPLY)
    gate = gate_for(world, tmp_path)
    run = _Run(dataclasses.replace(_task(), goal=YES_GOAL), gate.full())
    outcome = run.go()
    assert dict(outcome.refusals) == {"done_other_content": 1}
    assert run.strike_log == []


def test_the_fourth_gate_pass_ends_gate_pass_limit(tmp_path: Path) -> None:
    """Alternating refusals (keys held, not in front, keys held): three passes, then the
    fourth ends the task, asked or not."""
    world = _typed_then(DECLARED_SEND, DECLARED_SEND, DECLARED_SEND, DECLARED_SEND)
    gate = gate_for(world, tmp_path, keys=[False, True, False], same=[False], answers=["yes"] * 4)
    outcome = _go(gate)
    assert _end(outcome) == ("blocked", "gate_pass_limit")
    assert len(gate.asks) == 3
    assert _s4(outcome).gate_passes == 3
    assert dict(outcome.refusals) == {"keys_held": 2, "not_foreground": 1}
    assert runner.GATE_PASS_LIMIT == 3  # unmeasured ([V2.141] (5))


# ---- [V2.141] (6) SA-08: only a late yes is unanswered ----------------------------------------


@pytest.mark.parametrize(
    ("answer", "end"),
    [
        ("yes", ("paused", "unanswered")),
        ("no", ("blocked", "user_declined")),
        ("killed", ("stopped", "killed")),
    ],
)
def test_a_late_answer_is_unanswered_only_when_it_is_a_yes(
    tmp_path: Path, answer: str, end: tuple[str, str]
) -> None:
    gate = _enter(tmp_path, ask_s=ASK_TIMEOUT_S + 1, answers=[answer])
    outcome = _go(gate)
    assert _end(outcome) == end
    assert _sends(gate.world) == []


# ---- [V2.141] (8) SA-14: a ledger error at the id check ends wal_unavailable -----------------


def test_a_ledger_error_at_the_id_check_ends_wal_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = _enter(tmp_path)

    def broken(_decision_id: str) -> object:
        raise WalError("ledger_unreadable", "the file could not be read")

    monkeypatch.setattr(gate.ledger, "record_for", broken)
    outcome = _go(gate)
    assert _end(outcome) == ("blocked", "wal_unavailable")
    assert _s4(outcome).ledger_errors == 1
    assert gate.asks == []


# ---- tester's missing test, [V2.141] (9): cost at the gate; the quiet recompute by state ------


def test_cost_at_its_cap_pauses_before_the_goal_call(tmp_path: Path) -> None:
    """Two controller calls of 100 input and 10 output tokens at 1e-3 a token: 0.22 dollars,
    the cap. Paused before the goal call: no goal row, no ask."""
    from steerai.loop2.task import TokenPrice  # noqa: PLC0415
    from tests.loop2.world_fakes import PRICE_READ_ON, PRICE_URL  # noqa: PLC0415

    price = TokenPrice(
        usd_per_input_token=1e-3,
        usd_per_output_token=1e-3,
        source=PRICE_URL,
        read_on=PRICE_READ_ON,
    )
    gate = _enter(tmp_path)
    outcome = _go(gate, price=price, max_cost_usd=0.22)
    assert _end(outcome) == ("paused", "max_cost")
    assert (gate.rows, gate.asks) == ([], [])


QUIET_OUTSIDE = frozenset({"ports", "task", "fresh", "unread_aids", "url_reads", "first_full"})
"""What a recompute may change by design: the port handles and the task (not state), the
per-action value cache it resets (`fresh`), and the observation counters its own fresh
observe adds to (`_in_domain`: unread automation ids, URL reads, the first full read; and the
two focus counters in `counts`, dropped below)."""


def _state(value: object) -> object:
    """A deep, comparable copy of a run's state."""
    if isinstance(value, dict):
        return {repr(k): _state(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_state(v) for v in value]
    if isinstance(value, set | frozenset):
        return sorted(repr(v) for v in value)
    if hasattr(value, "__dict__") and not callable(value):
        return (type(value).__name__, _state(dict(vars(value))))
    return repr(value)


def _run_state(run: _Run) -> object:
    kept = {k: v for k, v in vars(run).items() if k not in QUIET_OUTSIDE}
    counts = dataclasses.asdict(run.counts)
    for observed_count in ("observations_focus_unread", "observations_focus_elsewhere"):
        counts.pop(observed_count)
    kept["counts"] = counts
    return _state(kept)


def _appears(extra: Any, value: ValueFact | None = None) -> Any:  # Any: an element; a hook
    """An element that appears in the compose box during the goal check (with its value)."""

    def show(world: World) -> None:
        snap = world.screen.snapshot
        marks = dict(world.screen.landmarks or {})
        marks[extra.runtime_id] = marks[INNER.runtime_id]
        world.screen = dataclasses.replace(
            world.screen,
            snapshot=dataclasses.replace(snap, elements=[*snap.elements, extra]),
            landmarks=marks,
        )
        if value is not None:
            world.values[extra.runtime_id] = value

    return show


QUIET_CASES: dict[str, tuple[str, Any, list[str]]] = {  # Any: a world hook
    "enter_passes": ("enter", None, []),
    "enter_composer_differs": ("enter", _changed, ["composer_differs"]),
    "enter_focus_off_counted": ("enter", _focus_off, ["screen_changed_during_ask"]),
    "click_passes": ("click", None, []),
    "click_other_field_counted": (
        "click",
        _appears(INNER_OTHER, ValueFact(filled=True, digest="draft")),
        ["screen_changed_during_ask"],
    ),
    "inner_enter_money_beside_counted": (
        "inner_enter",
        _appears(element(85, "Button", "Donate", (9, 85), 70)),
        ["screen_changed_during_ask"],
    ),
}
"""A recompute that passes and ones that refuse. Each refusing case moves a count when it is
classified: an unbound send (`step4.unbound_sends`: focus off, another filled field in the
click-send's scope), a send conflict (`step4.send_conflicts`: money beside an Enter-send), and
the click-send's submit parent; so a restore that is missing shows. `step4.send_types` cannot
move in a recompute: only a type or a focus counts it, and a recompute classifies the click or
the Enter."""


@pytest.mark.parametrize("case", sorted(QUIET_CASES))
def test_a_recompute_leaves_the_runs_state_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    real = _Run._recompute
    results: list[object] = []

    def pinned(self: _Run, pass_: Any) -> Any:  # Any: the runner's private pass
        before = _run_state(self)
        got = real(self, pass_)
        assert _run_state(self) == before
        results.append(got)
        return got

    monkeypatch.setattr(_Run, "_recompute", pinned)
    how, hook, want = QUIET_CASES[case]
    if how == "inner_enter":
        gate = gate_for(_inner_then(ENTER_SEND, screen=_inner()), tmp_path, during_goal=hook)
    else:
        gate = (_enter if how == "enter" else _click)(tmp_path, during_goal=hook)
    _go(gate)
    assert results
    assert [r for r in results if isinstance(r, str)] == want


# ---- [V2.145] (1): the gate's navigation check holds only on a read address -------------------

UNREAD_URL: dict[str, dict[str, Any]] = {  # Any: `Observed` fields
    "unobserved": {"url": None, "document_url": None, "url_observed": False},
    "observed_none": {"url": None, "document_url": None},
    "observed_empty": {"url": "", "document_url": ""},
    "unobserved_with_a_url": {"url_observed": False},
}


@pytest.mark.parametrize("unread", sorted(UNREAD_URL))
def test_an_address_unread_on_both_reads_asks_nothing(tmp_path: Path, unread: str) -> None:
    """Same top Document, composer and send control: only the address is not read."""
    world = _typed_then(DECLARED_SEND, screen=_screen(**UNREAD_URL[unread]))
    gate = gate_for(world, tmp_path)
    outcome = _go(gate)
    assert gate.asks == []
    assert dict(outcome.refusals) == {"screen_changed_during_ask": 1}
    assert _s4(outcome).url_unread == 1
    assert "write" not in gate.world.events


@pytest.mark.parametrize("unread", sorted(UNREAD_URL))
@pytest.mark.parametrize("when", ["during_goal", "during_keys"])
def test_an_address_unread_on_the_fresh_read_only_writes_nothing(
    tmp_path: Path, unread: str, when: str
) -> None:
    gate = _enter(tmp_path, **{when: _moved_to(**UNREAD_URL[unread])})
    outcome = _go(gate)
    assert dict(outcome.refusals) == {"screen_changed_during_ask": 1}
    assert _s4(outcome).url_unread == 1
    assert "write" not in gate.world.events
    assert len(gate.asks) == (0 if when == "during_goal" else 1)


def test_a_failed_acting_mark_voids_the_written_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[V2.145] (3): one void attempt after a failed acting mark; the next start is accepted."""
    gate = _enter(tmp_path)

    def broken(_record: object) -> object:
        raise WalError("wal_unavailable", "no durable write")

    monkeypatch.setattr(gate.ledger.inner, "mark_acting", broken)
    outcome = _go(gate)
    assert _end(outcome) == ("blocked", "wal_unavailable")
    assert _sends(gate.world) == []
    gate.ledger.inner.close()
    assert _closed(tmp_path) == ["not_delivered"]
    assert isinstance(_restart(tmp_path), V2Ledger)


def test_an_address_unread_on_the_requests_read_only_asks_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The read the request was built on has no address; the fresh read has one."""
    world = _typed_then(DECLARED_SEND, screen=_screen(**UNREAD_URL["unobserved"]))
    gate = gate_for(world, tmp_path)
    real = _Run._recompute

    def address_back(self: _Run, pass_: Any) -> Any:  # Any: the runner's private pass
        _moved_to(url=URL, document_url=URL, url_observed=True)(world)
        return real(self, pass_)

    monkeypatch.setattr(_Run, "_recompute", address_back)
    outcome = _go(gate)
    assert gate.asks == []
    assert _s4(outcome).url_unread == 1
    assert "write" not in gate.world.events


@pytest.mark.parametrize("answer", ["yes", "YES", "yes:{short}"])
def test_an_ask_port_that_answers_a_bare_or_short_yes_dispatches_nothing(
    tmp_path: Path, answer: str
) -> None:
    """[V2.187] (7), [V2.181] (1): the port itself returns the answer, not the fake person that
    binds a scripted yes; at step 4 the gate grants only `yes:<decision id>`."""
    gate = _enter(tmp_path)

    def bare(ask: Any) -> str:  # Any: the gate's `Ask`
        gate.asks.append(ask)
        return answer.format(short=ask.decision_id[:4])

    gate._ask = bare  # type: ignore[method-assign]  # the port answers raw, unbound
    outcome = _go(gate)
    assert len(gate.asks) == 1
    assert _sends(gate.world) == []
    assert _end(outcome) == ("paused", "unanswered")
    gate.ledger.inner.close()
    assert on_disk(tmp_path) == []


def test_an_interruption_at_the_read_before_the_raise_writes_nothing(tmp_path: Path) -> None:
    """[V2.210] (2): the read before the raise comes before the write-ahead: a kill there ends the
    task with nothing written and nothing sent."""
    gate = _enter(tmp_path, inputs=[PortInterrupted("killed", sent=False)])
    outcome = _go(gate)
    assert _end(outcome) == ("stopped", "killed")
    assert _sends(gate.world) == []
    gate.ledger.inner.close()
    assert _closed(tmp_path) == []
    assert isinstance(_restart(tmp_path), V2Ledger)
