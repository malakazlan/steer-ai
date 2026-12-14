"""The gate ask inside the v2 loop, `bootstrap` mode (V2 §7.2, §8.3, §8.4, §8.5; packet
v2-step4-claims §3.4, §3.5; [V2.15] Q5, Q6, Q7), refreshed to the refusal kinds ([V2.74]) and
[V2.88]: the full request and the unchecked recipient on the ask (L2), the yes consumed only when
the recheck matches what the ask showed (L4), no dispatch after other input (L5), and the
scripted no, timeout and state-change cases (L11); and [V2.90] (3): the void only where the
dispatch was never called, a takeover never relabelled, the answer key's late key-up belonging
to the bracket; and [V2.92] W4, W5, [V2.93] Q1, Q7: after the write-ahead, the input check, the
acting mark, the last cheap check (input and the foreground window handle) and the kill flag
right before the dispatch, with the void written in-process on every branch that never
dispatched."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import get_args

import pytest

from steerai.action.dispositions import ActionResult, Delivery, Step
from steerai.errors import ErrorCode, SteerError
from steerai.goal_match import Verdict, build_prompt
from steerai.loop2.consent import (
    KEYS_UP_WAIT_S,
    NO_CALLS_LEFT,
    Consents,
    GateEnd,
    GateRequest,
    GateSteps,
    GoalFailure,
    GoalRow,
    InputClass,
    InputEvent,
    RefusalToken,
    gate_pass,
    goal_prompt,
    goal_reasons,
    goal_row,
    input_after_answer,
    refusal_kind,
)
from steerai.loop2.loop import GoalChecked, PortInterrupted, TokenUsage
from steerai.loop2.runner import REFUSAL_KIND
from steerai.loop2.task import Commit
from steerai.orchestrator.contracts import GateDecision, Risk
from steerai.orchestrator.gate import Ask
from steerai.orchestrator.ledger import Admission
from tests.loop2.world_fakes import GOAL, SEND, act

KEY = "k-1"
REQUEST = GateRequest(
    action_key=KEY,
    verb="click",
    commit="send",
    risk="R2",
    role="Button",
    name="Send",
    text="red shoes",
    text_from="request",
    window="Shop",
    submits_pending=True,
    automation_id="send-btn",
)


ZERO = TokenUsage(input_tokens=0, output_tokens=0)


def yes(ask: Ask) -> str:
    return f"yes:{ask.decision_id}"


@dataclass
class Script:
    """Plays the §3.4 steps that touch the world and records their order."""

    checks: RefusalToken | None = None
    checks_seq: list[RefusalToken | None] = field(default_factory=list)
    """Each checks read in turn ([V2.135] Q2: once before the admission, again after the goal
    check); `checks` once these are used up."""
    admission: Admission = "fresh"
    verdict: Verdict = "serves"
    failure: GoalFailure | None = None
    """[V2.110] (1): the goal check's failure token, only with an `unknown` verdict."""
    goal_raises: BaseException | None = None
    """[V2.114] GC-06: what the goal check raises (a kill), instead of answering."""
    answer: Callable[[Ask], str] = yes
    after: RefusalToken | None = None
    recheck: GateRequest | None = None
    """The request recomputed on the fresh observe after the yes; None: the one asked about."""
    input: InputClass | None = None
    """[V2.88] L5: the monitor's class of input since the answer that is not the bracket's."""
    foreground_at_ask: bool = True
    """[V2.88] L4: the bound window was in front just before the ask."""
    raised: bool = True
    keys_up: bool = True
    """[V2.97] (2): every key was up within the wait after the yes."""
    proof: str = "alive"
    """[V2.240] (1): the after-yes keyboard proof's outcome (`consent.KeyboardProof`)."""
    clock: list[float] = field(default_factory=list)
    """[V2.240] (1): each read of the proof's clock in turn; 0.0 once these are used up."""
    known_ids: set[str] = field(default_factory=set)
    """[V2.97] (5): the decision ids the ledger already holds."""
    waits: list[float] = field(default_factory=list)
    """[V2.88] L4: the same window handle is in front after the raise."""
    written: bool = True
    acting: bool = True
    """[V2.92] W5: the acting mark was written."""
    inputs: list[InputClass | None] = field(default_factory=list)
    """Each input read in turn; `input` once these are used up."""
    foreground_kept: list[bool] = field(default_factory=list)
    """[V2.93] Q7: each last check's foreground handle read in turn; the same handle after."""
    kill_flags: list[bool] = field(default_factory=list)
    """[V2.92] W4: each kill flag read in turn; not set after."""
    request: GateRequest = field(default_factory=lambda: REQUEST)
    events: list[str] = field(default_factory=list)
    asks: list[Ask] = field(default_factory=list)
    rows: list[GoalRow] = field(default_factory=list)
    dispatched: list[GateDecision] = field(default_factory=list)
    results: list[ActionResult] = field(default_factory=list)
    """What each dispatch returns, in order (then delivered and verified)."""

    def _checks(self) -> RefusalToken | None:
        self.events.append("checks")
        return self.checks_seq.pop(0) if self.checks_seq else self.checks

    def _in_front(self) -> bool:
        self.events.append("foreground_at_ask")
        return self.foreground_at_ask

    def _admit(self, key: str) -> Admission:  # noqa: ARG002 - the GateSteps shape; scripted
        self.events.append("admit")
        return self.admission

    def _goal(self, row: GoalRow) -> GoalChecked:
        self.events.append("goal_check")
        self.rows.append(row)
        if self.goal_raises is not None:
            raise self.goal_raises
        failure = None if self.verdict != "unknown" else self.failure
        return GoalChecked(self.verdict, ZERO, calls=1, latency_ms=1.0, failure=failure)

    def _ask(self, ask: Ask) -> str:
        self.events.append("ask")
        self.asks.append(ask)
        return self.answer(ask)

    def _raise(self) -> bool:
        self.events.append("raise_window")
        return self.raised

    def _keys_up(self, wait_s: float) -> bool:
        self.events.append("keys_up")
        self.waits.append(wait_s)
        return self.keys_up

    def _prove(self) -> str:
        self.events.append("keyboard_proof")
        return self.proof

    def _clock(self) -> float:
        return self.clock.pop(0) if self.clock else 0.0

    def known(self, decision_id: str) -> bool:
        self.events.append("id_check")
        return decision_id in self.known_ids

    def _after(self) -> GateRequest | RefusalToken:
        self.events.append("after_yes")
        if self.after is not None:
            return self.after
        return self.request if self.recheck is None else self.recheck

    def write_ahead(self, decision: GateDecision) -> bool:  # noqa: ARG002 - the port's shape
        self.events.append("write_ahead")
        return self.written

    def mark_acting(self, decision: GateDecision) -> bool:  # noqa: ARG002 - the port's shape
        self.events.append("mark_acting")
        return self.acting

    def void(self, decision: GateDecision) -> None:  # noqa: ARG002 - the port's shape
        self.events.append("void")

    def _input(self) -> InputClass | None:
        self.events.append("input_check")
        return self.inputs.pop(0) if self.inputs else self.input

    def _foreground(self) -> bool:
        self.events.append("foreground_check")
        return self.foreground_kept.pop(0) if self.foreground_kept else True

    def _killed(self) -> bool:
        self.events.append("kill_check")
        return self.kill_flags.pop(0) if self.kill_flags else False

    def _dispatch(self, decision: GateDecision) -> ActionResult:
        self.events.append("dispatch")
        self.dispatched.append(decision)
        if self.results:
            return self.results.pop(0)
        return ActionResult(verb="click", delivery=Delivery.DELIVERED_VERIFIED)

    def steps(self) -> GateSteps:
        return GateSteps(
            checks=self._checks,
            admit=self._admit,
            goal_check=self._goal,
            ask=self._ask,
            foreground_at_ask=self._in_front,
            keys_released=self._keys_up,
            raise_window=self._raise,
            after_yes=self._after,
            ledger=self,
            input_since_answer=self._input,
            same_foreground=self._foreground,
            killed=self._killed,
            dispatch=self._dispatch,
            prove_keyboard=self._prove,  # type: ignore[arg-type]  # a scripted closed token
            proof_clock=self._clock,
        )


def run(
    script: Script, request: GateRequest = REQUEST, consents: Consents | None = None
) -> GateEnd:
    script.request = request
    return gate_pass(request, script.steps(), consents or Consents(), task_id="t", goal=GOAL)


LEFT = ActionResult(verb="click", delivery=Delivery.NOT_DELIVERED, code=ErrorCode.ELEMENT_NOT_FOUND)
UNCERTAIN = ActionResult(
    verb="click", delivery=Delivery.DELIVERY_UNCERTAIN, code=ErrorCode.VERIFY_TIMEOUT
)
"""v1's results for nothing sent (one local retry) and an uncertain delivery ([V2.25] (c))."""


ORDER = [
    "checks",
    "admit",
    "goal_check",
    "checks",
    "id_check",
    "foreground_at_ask",
    "ask",
    "keys_up",
    "keyboard_proof",
    "input_check",
    "raise_window",
    "after_yes",
    "write_ahead",
    "input_check",
    "mark_acting",
    "input_check",
    "foreground_check",
    "kill_check",
    "dispatch",
]
"""[V2.210] (2): the input read right before the raise. [V2.92] W5, [V2.93] Q7: after the
write-ahead, the input check, the acting mark, the last
cheap check (the input, then the foreground window handle), the kill flag, the dispatch."""
LAST_CHECK = ["input_check", "foreground_check", "kill_check"]


def test_a_yes_runs_every_step_in_order_and_dispatches_once() -> None:
    script = Script()
    end = run(script)
    assert (end.kind, script.events) == ("dispatched", ORDER)
    assert len(script.dispatched) == 1


@pytest.mark.parametrize("risk", ["R2", "R3"])
def test_every_r2_and_r3_action_asks_in_bootstrap_mode(risk: Risk) -> None:
    script = Script()
    run(script, dataclasses.replace(REQUEST, risk=risk))
    assert len(script.asks) == 1
    assert script.asks[0].risk == risk


@pytest.mark.parametrize(
    "token", ["commit_undeclared", "no_strict_shape", "not_in_step", "composer_differs"]
)
def test_a_failed_check_refuses_before_the_ledger_and_the_ask(token: RefusalToken) -> None:
    script = Script(checks=token)
    end = run(script)
    assert (end.kind, end.token) == ("refused", token)
    assert script.events == ["checks"]


@pytest.mark.parametrize("token", ["composer_differs", "screen_changed_during_ask"])
def test_the_checks_run_again_after_the_goal_check_and_refuse_before_the_ask(
    token: RefusalToken,
) -> None:
    """[V2.135] Q2, [V2.136] Q2: the goal check can take tens of seconds; the checks (the
    runner's full recompute) run again right after it returns, and a failure asks nothing."""
    script = Script(checks_seq=[None, token])
    end = run(script)
    assert (end.kind, end.token) == ("refused", token)
    assert script.events == ["checks", "admit", "goal_check", "checks"]
    assert script.asks == []


def test_the_foreground_is_read_at_the_ask_right_before_it_is_shown() -> None:
    """[V2.135] Q2: `foreground_at_ask` is a read made at the ask, not a value fixed when the
    steps were built; read once, right before the ask, never before the goal check."""
    script = Script()
    run(script)
    at = script.events.index("ask")
    assert script.events[at - 1] == "foreground_at_ask"
    assert script.events.count("foreground_at_ask") == 1


def test_a_refused_recheck_never_reads_the_foreground() -> None:
    script = Script(checks_seq=[None, "composer_differs"])
    run(script)
    assert "foreground_at_ask" not in script.events


def test_the_ask_carries_the_requests_automation_id() -> None:
    """[V2.135] Q4: `GateRequest` carries the target's automation id and the ask shows it (the
    scripted person pins it where the fixture has one)."""
    script = Script()
    run(script)
    assert script.asks[0].automation_id == "send-btn"


def test_a_done_key_refuses_done_already_without_a_goal_check_or_an_ask() -> None:
    script = Script(admission="done")
    end = run(script)
    assert (end.kind, end.token) == ("refused", "done_already")
    assert script.events == ["checks", "admit"]


def test_a_key_after_an_unknown_outcome_asks_with_previous_attempt() -> None:
    script = Script(admission="confirm")
    run(script)
    assert script.asks[0].previous_attempt is not None


def test_a_key_after_an_unknown_outcome_never_dispatches_without_a_new_yes() -> None:
    script = Script(admission="confirm", answer=lambda _ask: "no")
    run(script)
    assert script.dispatched == []


@pytest.mark.parametrize("answer", ["no", "no:{id}"])
def test_a_no_ends_blocked_user_declined(answer: str) -> None:
    script = Script(answer=lambda ask: answer.format(id=ask.decision_id))
    end = run(script)
    assert (end.kind, end.status, end.token) == ("ended", "blocked", "user_declined")
    assert "write_ahead" not in script.events
    assert script.dispatched == []


def test_no_answer_ends_paused_unanswered() -> None:
    script = Script(answer=lambda _ask: "unanswered")
    end = run(script)
    assert (end.kind, end.status, end.token) == ("ended", "paused", "unanswered")
    assert script.dispatched == []


def test_the_kill_switch_ends_stopped_killed() -> None:
    script = Script(answer=lambda _ask: "killed")
    end = run(script)
    assert (end.kind, end.status, end.token) == ("ended", "stopped", "killed")
    assert script.dispatched == []


@pytest.mark.parametrize("answer", ["y", "Yes", "yes ", "", "yes:d-000000000000", "ok"])
def test_anything_but_an_exact_yes_never_dispatches(answer: str) -> None:
    script = Script(answer=lambda _ask: answer)
    run(script)
    assert script.dispatched == []
    assert "write_ahead" not in script.events


def test_a_yes_for_an_earlier_decision_never_dispatches_again() -> None:
    first = Script()
    consents = Consents()
    run(first, consents=consents)
    earlier = first.asks[0].decision_id
    second = Script(answer=lambda _ask: f"yes:{earlier}")
    run(second, consents=consents)
    assert second.dispatched == []


@pytest.mark.parametrize("token", ["screen_changed_during_ask", "not_foreground"])
def test_a_failed_after_yes_check_refuses_and_dispatches_nothing(token: RefusalToken) -> None:
    script = Script(after=token)
    end = run(script)
    assert (end.kind, end.token) == ("refused", token)
    assert "write_ahead" not in script.events
    assert script.dispatched == []


@pytest.mark.parametrize(
    "recheck",
    [
        dataclasses.replace(REQUEST, risk="R3"),
        dataclasses.replace(REQUEST, reasons=("secure_type",)),
        dataclasses.replace(REQUEST, name="Send all"),
        dataclasses.replace(REQUEST, text="red boots"),
        dataclasses.replace(REQUEST, window="Other"),
    ],
    ids=["tier", "ask_reasons", "name", "text", "window"],
)
def test_any_change_from_what_the_ask_showed_is_screen_changed_during_ask(
    recheck: GateRequest,
) -> None:
    script = Script(recheck=recheck)
    end = run(script)
    assert (end.kind, end.token) == ("refused", "screen_changed_during_ask")
    assert "write_ahead" not in script.events
    assert script.dispatched == []


def test_a_yes_voided_by_a_changed_recheck_is_never_spent_later() -> None:
    consents = Consents()
    script = Script(recheck=dataclasses.replace(REQUEST, risk="R3"))
    run(script, consents=consents)
    asked = script.asks[0].decision_id
    assert consents.spend(decision_id=asked, action_key=KEY) is False


@pytest.mark.parametrize("who", ["takeover", "other_steer_input"])
def test_input_after_the_answer_ends_as_a_takeover_and_voids_the_record(who: InputClass) -> None:
    script = Script(inputs=[None], input=who)  # clean before the raise ([V2.210] (2))
    end = run(script)
    assert (end.kind, end.token, end.status) == ("ended", who, "stopped")
    assert script.events[-2:] == ["input_check", "void"]
    assert "dispatch" not in script.events
    assert script.dispatched == []


@pytest.mark.parametrize(
    "script",
    [
        Script(after="not_foreground", input="takeover"),
        Script(after="screen_changed_during_ask", input="takeover"),
        Script(raised=False, input="takeover"),
        Script(recheck=dataclasses.replace(REQUEST, name="Send all"), input="takeover"),
    ],
    ids=["not_foreground", "screen_changed", "raise_failed", "recheck_differs"],
)
def test_a_failed_recheck_with_input_since_the_answer_ends_as_a_takeover(script: Script) -> None:
    end = run(script)
    assert (end.kind, end.token, end.status) == ("ended", "takeover", "stopped")
    assert "write_ahead" not in script.events
    assert "void" not in script.events, "nothing was written, so nothing is voided"
    assert script.dispatched == []


def test_a_failed_recheck_without_input_is_screen_changed_during_ask() -> None:
    script = Script(recheck=dataclasses.replace(REQUEST, name="Send all"), input=None)
    end = run(script)
    assert (end.kind, end.token) == ("refused", "screen_changed_during_ask")
    assert REFUSAL_KIND["screen_changed_during_ask"] == "world"


def test_a_new_attempt_after_a_void_needs_a_new_ask() -> None:
    consents = Consents()
    first = Script(inputs=[None], input="takeover")
    run(first, consents=consents)
    earlier = first.asks[0].decision_id
    assert consents.spend(decision_id=earlier, action_key=KEY) is False
    again = Script(answer=lambda _ask: f"yes:{earlier}")
    run(again, consents=consents)
    assert again.dispatched == []
    assert again.events.count("ask") == 1, "the new attempt asks again"


@pytest.mark.parametrize(
    "script",
    [
        Script(),
        Script(results=[LEFT]),
        Script(results=[UNCERTAIN]),
        Script(after="not_foreground"),
        Script(written=False),
        Script(answer=lambda _ask: "no"),
    ],
    ids=["delivered", "retried", "uncertain", "after_yes_failed", "write_failed", "declined"],
)
def test_no_void_once_the_dispatch_was_called_or_nothing_was_written(script: Script) -> None:
    run(script)
    assert "void" not in script.events


# ---- the ask bracket ([V2.88] L5, [V2.90] (3)) -----------------------------------------------

ENTER = 0x0D
A_KEY = 0x41


def test_the_answer_keys_late_key_up_is_not_input() -> None:
    events = [InputEvent(ENTER, down=True, in_bracket=True), InputEvent(ENTER, False, False)]
    assert input_after_answer(events) is False


def test_a_key_down_after_the_bracket_is_input() -> None:
    events = [InputEvent(ENTER, down=True, in_bracket=True), InputEvent(A_KEY, True, False)]
    assert input_after_answer(events) is True


def test_a_key_up_of_another_key_after_the_bracket_is_input() -> None:
    events = [InputEvent(ENTER, down=True, in_bracket=True), InputEvent(A_KEY, False, False)]
    assert input_after_answer(events) is True


def test_a_pointer_event_after_the_bracket_is_input() -> None:
    events = [InputEvent(ENTER, down=True, in_bracket=True), InputEvent(None, True, False)]
    assert input_after_answer(events) is True


def test_input_inside_the_bracket_is_not_input() -> None:
    events = [InputEvent(A_KEY, True, True), InputEvent(A_KEY, False, True)]
    assert input_after_answer(events) is False


# ---- the raise after a yes ([V2.88] L4) ------------------------------------------------------


def test_a_yes_raises_the_window_once_before_the_recheck() -> None:
    script = Script()
    run(script)
    assert script.events.count("raise_window") == 1
    assert script.events.index("input_check") == script.events.index("keys_up") + 2  # [V2.210]
    assert script.events.index("raise_window") == script.events.index("keys_up") + 3
    assert script.events.index("raise_window") < script.events.index("after_yes")


@pytest.mark.parametrize("answer", ["no", "unanswered", "killed", "y"])
def test_no_yes_never_raises_the_window(answer: str) -> None:
    script = Script(answer=lambda _ask: answer)
    run(script)
    assert "raise_window" not in script.events


def test_a_window_not_in_front_before_the_ask_is_never_raised() -> None:
    script = Script(foreground_at_ask=False)
    run(script)
    assert "raise_window" not in script.events


@pytest.mark.parametrize(
    "script",
    [
        Script(after="screen_changed_during_ask"),
        Script(after="not_foreground"),
        Script(recheck=dataclasses.replace(REQUEST, risk="R3")),
    ],
    ids=["screen_changed", "not_foreground", "recheck_differs"],
)
def test_a_failed_recheck_is_never_followed_by_a_raise(script: Script) -> None:
    run(script)
    assert script.events.count("raise_window") == 1
    assert "raise_window" not in script.events[script.events.index("after_yes") :]
    assert script.dispatched == []


def test_a_different_handle_after_the_raise_is_not_foreground() -> None:
    script = Script(raised=False)
    end = run(script)
    assert (end.kind, end.token) == ("refused", "not_foreground")
    assert script.events.count("raise_window") == 1
    assert "write_ahead" not in script.events
    assert script.dispatched == []


@pytest.mark.parametrize(
    "script",
    [
        Script(answer=lambda ask: f"no:{ask.decision_id}"),
        Script(answer=lambda _ask: "unanswered"),
        Script(recheck=dataclasses.replace(REQUEST, name="Delete")),
    ],
    ids=["no", "timeout", "state_change_after_ask"],
)
def test_a_scripted_no_timeout_or_state_change_dispatches_nothing(script: Script) -> None:
    end = run(script)
    assert end.kind != "dispatched"
    assert script.dispatched == []
    assert "write_ahead" not in script.events


def test_a_commit_ask_shows_the_full_request_and_that_the_recipient_was_not_checked() -> None:
    """A send ask ([V2.88] L2); a submit never reaches the ask in step 4 ([V2.102] SC-25)."""
    script = Script()
    run(script, dataclasses.replace(REQUEST, commit="send"))
    ask = script.asks[0]
    assert GOAL in ask.params.values()
    assert "recipient_unchecked" in ask.reasons


def test_a_failed_write_ahead_ends_blocked_wal_unavailable() -> None:
    script = Script(written=False)
    end = run(script)
    assert (end.kind, end.status, end.token) == ("ended", "blocked", "wal_unavailable")
    assert script.dispatched == []


def test_the_dispatched_decision_is_bound_to_the_action_key() -> None:
    script = Script()
    run(script)
    assert script.dispatched[0].action_key == KEY


def test_generated_text_is_asked_with_the_generated_reason() -> None:
    script = Script()
    run(script, dataclasses.replace(REQUEST, text_from="agent"))
    assert "generated_text" in script.asks[0].reasons


# ---- the last check before the dispatch ([V2.92] W4, W5; [V2.93] Q1, Q7) ----------------------


def test_the_acting_mark_comes_after_the_input_check_and_before_the_last_check() -> None:
    script = Script()
    run(script)
    after = script.events[script.events.index("write_ahead") + 1 :]
    assert after == ["input_check", "mark_acting", *LAST_CHECK, "dispatch"]


def test_input_before_the_acting_mark_voids_without_marking_acting() -> None:
    script = Script(inputs=[None], input="takeover")
    run(script)
    assert "mark_acting" not in script.events


@pytest.mark.parametrize("who", ["takeover", "other_steer_input"])
def test_input_at_the_last_check_voids_the_record_and_dispatches_nothing(who: InputClass) -> None:
    """[V2.93] Q7: input in the gap the acting write takes still stops the dispatch."""
    script = Script(inputs=[None, None, who])
    end = run(script)
    assert (end.kind, end.token, end.status) == ("ended", who, "stopped")
    assert script.events[-3:] == ["mark_acting", "input_check", "void"]
    assert script.dispatched == []


def test_another_foreground_handle_at_the_last_check_voids_and_is_not_foreground() -> None:
    script = Script(foreground_kept=[False])
    end = run(script)
    assert (end.kind, end.token) == ("refused", "not_foreground")
    assert script.events[-2:] == ["foreground_check", "void"]
    assert script.dispatched == []


def test_input_and_another_handle_at_the_last_check_end_as_the_input_never_relabelled() -> None:
    """[V2.90] (3): a takeover is never relabelled, so the input is read before the handle."""
    script = Script(inputs=[None, None, "takeover"], foreground_kept=[False])
    end = run(script)
    assert (end.kind, end.token, end.status) == ("ended", "takeover", "stopped")
    assert script.events.count("void") == 1
    assert script.dispatched == []


def test_the_kill_flag_after_the_acting_mark_voids_in_process_and_ends_killed() -> None:
    """[V2.92] W4, [V2.93] Q1: a kill handled before the dispatch call writes the void itself."""
    script = Script(kill_flags=[True])
    end = run(script)
    assert (end.kind, end.token, end.status) == ("ended", "killed", "stopped")
    assert script.events[-2:] == ["kill_check", "void"]
    assert script.dispatched == []


def test_the_kill_flag_is_read_after_the_acting_mark_and_right_before_the_dispatch() -> None:
    script = Script()
    run(script)
    kill = script.events.index("kill_check")
    assert script.events.index("mark_acting") < kill
    assert script.events[kill + 1] == "dispatch"


def test_a_failed_acting_mark_ends_blocked_wal_unavailable_and_dispatches_nothing() -> None:
    """[V2.145] (3) amends [V2.97] (4): nothing was dispatched, so the pass makes one void
    attempt on the written record (a failed void leaves it open and the next start refuses)."""
    script = Script(acting=False)
    end = run(script)
    assert (end.kind, end.status, end.token) == ("ended", "blocked", "wal_unavailable")
    assert script.events[-2:] == ["mark_acting", "void"]
    assert script.dispatched == []
    assert script.dispatched == []


@pytest.mark.parametrize(
    "script",
    [
        Script(inputs=[None, None, "takeover"]),
        Script(foreground_kept=[False]),
        Script(kill_flags=[True]),
        Script(inputs=[None], input="takeover"),
    ],
    ids=["input", "foreground", "killed", "input_before_acting"],
)
def test_a_yes_voided_before_the_dispatch_is_never_spent_again(script: Script) -> None:
    consents = Consents()
    run(script, consents=consents)
    asked = script.asks[0].decision_id
    assert consents.spend(decision_id=asked, action_key=KEY) is False


def test_the_local_retry_repeats_the_last_check_and_not_the_acting_mark() -> None:
    """[V2.92] W3: the retry repeats the last check; the one yes and the one record cover it."""
    script = Script(results=[LEFT])
    run(script)
    first = script.events.index("dispatch")
    assert script.events[first + 1 :] == [*LAST_CHECK, "dispatch"]
    assert script.events.count("mark_acting") == 1


@pytest.mark.parametrize(
    ("script", "token", "status"),
    [
        (Script(results=[LEFT], foreground_kept=[True, False]), "not_foreground", None),
        (Script(results=[LEFT], kill_flags=[False, True]), "killed", "stopped"),
        (Script(results=[LEFT], inputs=[None, None, None, "takeover"]), "takeover", "stopped"),
    ],
    ids=["foreground", "killed", "input"],
)
def test_a_failed_last_check_before_the_retry_sends_nothing_more_and_voids_nothing(
    script: Script, token: str, status: str | None
) -> None:
    """The first dispatch was called, so its record is never voided ([V2.90] (3))."""
    end = run(script)
    assert (end.token, end.status) == (token, status)
    assert script.events.count("dispatch") == 1
    assert "void" not in script.events
    assert end.result == LEFT, "the runner closes the record with the first result"


class _VoidFails(Script):
    def void(self, decision: GateDecision) -> None:  # noqa: ARG002 - the port's shape
        self.events.append("void")
        raise SteerError(ErrorCode.GATE_BLOCKED, "wal_unavailable")


def test_a_void_that_cannot_be_written_raises_and_dispatches_nothing() -> None:
    """The port raises when it cannot write the void: the pass does not swallow it, so the
    caller gets the error (not the takeover end) and the open record refuses the next start."""
    script = _VoidFails(inputs=[None], input="takeover")
    with pytest.raises(SteerError, match="wal_unavailable"):
        run(script)
    assert script.dispatched == []


def test_a_dispatched_end_carries_the_last_result() -> None:
    script = Script(results=[LEFT])
    end = run(script)
    assert end.result == ActionResult(verb="click", delivery=Delivery.DELIVERED_VERIFIED)


def test_an_end_before_the_dispatch_carries_no_result() -> None:
    assert run(Script(foreground_kept=[False])).result is None


# ---- [V2.97]: the send invariant, keys up before the raise, fresh decision ids ---------------


def test_an_undeclared_action_that_submits_the_pending_text_is_refused_before_anything() -> None:
    """[V2.97] (1): no path dispatches a send without the send checks; code classed it as
    submitting the pending text and the model declared no send or submit."""
    script = Script()
    end = run(script, dataclasses.replace(REQUEST, commit="none"))
    assert (end.kind, end.token) == ("refused", "commit_undeclared")
    assert script.events == []


@pytest.mark.parametrize("commit", ["submit", "delete", "pay"])
def test_a_declared_commit_not_in_step_is_not_in_step_before_anything(commit: Commit) -> None:
    """#522 re-review: a correctly declared delete, pay or submit is a step limit at the gate,
    never `commit_undeclared` (no strike for a correct declaration)."""
    script = Script()
    end = run(script, dataclasses.replace(REQUEST, commit=commit))
    assert (end.kind, end.token) == ("refused", "not_in_step")
    assert script.events == []


def test_a_declared_send_that_submits_the_pending_text_runs_the_send_checks() -> None:
    script = Script(checks="send_not_typed")
    end = run(script, dataclasses.replace(REQUEST, commit="send"))
    assert (end.kind, end.token) == ("refused", "send_not_typed")
    assert script.events == ["checks"]


def test_the_window_is_raised_only_after_every_key_is_up() -> None:
    """[V2.97] (2): a held answer key could repeat into the raised window."""
    script = Script()
    run(script)
    assert script.events.index("keys_up") < script.events.index("raise_window")
    assert script.waits == [KEYS_UP_WAIT_S]


def test_keys_still_down_after_the_wait_are_a_world_refusal_with_nothing_dispatched() -> None:
    """[V2.99] (1): no raise, no write, no dispatch; a world refusal, no strike."""
    script = Script(keys_up=False)
    end = run(script)
    assert (end.kind, end.token, end.status) == ("refused", "keys_held", None)
    assert REFUSAL_KIND["keys_held"] == "world"
    assert "raise_window" not in script.events
    assert "write_ahead" not in script.events
    assert script.dispatched == []


def test_a_second_keys_held_in_a_row_ends_the_task_and_the_new_attempt_asked_again() -> None:
    """[V2.99] (1): a second `keys_held` in a row ends the task with that reason (no loop)."""
    consents = Consents()
    first, second = Script(keys_up=False), Script(keys_up=False)
    run(first, consents=consents)
    end = run(second, consents=consents)
    assert (end.kind, end.token, end.status) == ("ended", "keys_held", "stopped")
    assert len(second.asks) == 1, "the new attempt asked again"
    assert second.asks[0].decision_id != first.asks[0].decision_id
    assert second.dispatched == []


@pytest.mark.parametrize(
    "between",
    [Script(), Script(answer=lambda _ask: "no"), Script(checks="commit_conflict")],
    ids=["dispatched", "declined", "refused_other"],
)
def test_keys_held_counts_only_in_a_row(between: Script) -> None:
    consents = Consents()
    run(Script(keys_up=False), consents=consents)
    run(between, consents=consents)
    end = run(Script(keys_up=False), consents=consents)
    assert (end.kind, end.token) == ("refused", "keys_held")


def test_the_keys_held_memory_is_private_and_read_only_through_gate_pass() -> None:
    """Packet v2-step4c4c2 O4 (D9): nothing but `gate_pass` reads or sets it."""
    public = {f.name for f in dataclasses.fields(Consents) if not f.name.startswith("_")}
    assert public == set()
    assert not hasattr(Consents(), "keys_held_last")


def test_keys_still_down_with_input_since_the_answer_end_as_the_input() -> None:
    script = Script(keys_up=False, input="takeover")
    end = run(script)
    assert (end.kind, end.token, end.status) == ("ended", "takeover", "stopped")
    assert script.dispatched == []


def test_a_yes_with_keys_still_down_is_never_spent_later() -> None:
    consents = Consents()
    script = Script(keys_up=False)
    run(script, consents=consents)
    assert consents.spend(decision_id=script.asks[0].decision_id, action_key=KEY) is False


@pytest.mark.parametrize("answer", ["no", "unanswered", "killed"])
def test_no_yes_never_waits_for_the_keys(answer: str) -> None:
    script = Script(answer=lambda _ask: answer)
    run(script)
    assert "keys_up" not in script.events


def test_the_new_decision_id_is_checked_against_the_ledger_before_the_ask() -> None:
    script = Script()
    run(script)
    at = script.events.index("ask")
    assert script.events[at - 2 : at] == ["id_check", "foreground_at_ask"]


class _Known(Script):
    def _prove(self) -> str:
        self.events.append("keyboard_proof")
        return self.proof

    def _clock(self) -> float:
        return self.clock.pop(0) if self.clock else 0.0

    def known(self, decision_id: str) -> bool:
        self.events.append("id_check")
        self.known_ids.add(decision_id)
        return True


def test_a_decision_id_the_ledger_already_holds_asks_nothing_and_dispatches_nothing() -> None:
    """[V2.97] (5): fail closed on a reused id; nothing is asked, written or dispatched."""
    script = _Known()
    with pytest.raises(SteerError, match="decision_id_reused"):
        run(script)
    assert script.asks == []
    assert "write_ahead" not in script.events
    assert script.dispatched == []


# ---- refusal kinds ([V2.74]) -----------------------------------------------------------------

WORLD = (
    "not_foreground",
    "screen_changed_during_ask",
    "composer_unreadable",
    "composer_differs",
    "keys_held",
)


def test_every_gate_refusal_token_declares_its_kind() -> None:
    """[V2.74]: no default kind; a token without one is the missing-fact-read-as-safe error."""
    assert sorted(set(get_args(RefusalToken)) - set(REFUSAL_KIND)) == []


def test_the_world_facts_at_the_ask_are_world_and_done_already_is_a_model_fault() -> None:
    assert {t: REFUSAL_KIND[t] for t in WORLD} == dict.fromkeys(WORLD, "world")
    assert REFUSAL_KIND["done_already"] == "model"


@pytest.mark.parametrize("token", get_args(RefusalToken))
@pytest.mark.parametrize("on_row", [True, False])
def test_every_refusal_kind_is_the_declared_one_but_an_off_row_commit_undeclared(
    token: RefusalToken, on_row: bool
) -> None:
    """Total over the tokens: the declared kind, except `commit_undeclared` with the commit fact
    off the acted row, a step limit (`test_invariants_commit.py`)."""
    expected = "step" if (token, on_row) == ("commit_undeclared", False) else REFUSAL_KIND[token]
    assert refusal_kind(token, commit_on_row=on_row) == expected


# ---- the goal check ([V2.15] Q5, packet §3.5) -----------------------------------------------


def test_a_serving_verdict_still_asks() -> None:
    script = Script(verdict="serves")
    run(script)
    assert len(script.asks) == 1


def test_a_contrary_verdict_asks_and_a_yes_still_dispatches() -> None:
    script = Script(verdict="contrary")
    end = run(script)
    assert "goal_contrary" in script.asks[0].reasons
    assert end.kind == "dispatched"


@pytest.mark.parametrize("verdict", ["serves", "unrelated", "contrary", "unknown"])
def test_no_verdict_blocks(verdict: Verdict) -> None:
    script = Script(verdict=verdict)
    end = run(script)
    assert end.kind == "dispatched"


@pytest.mark.parametrize(
    ("verdict", "reasons"),
    [
        ("serves", ()),
        ("unrelated", ("goal_unrelated",)),
        ("contrary", ("goal_contrary",)),
        ("unknown", ("goal_unknown",)),
    ],
)
def test_each_verdict_maps_to_its_reason(verdict: Verdict, reasons: tuple[str, ...]) -> None:
    assert goal_reasons(verdict) == reasons


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        ("timeout", "goal_unknown"),
        ("refusal", "goal_unknown"),
        ("malformed_output", "goal_unknown"),
        (NO_CALLS_LEFT, "goal_not_run"),
    ],
)
def test_a_goal_check_that_failed_or_did_not_run_asks_and_never_blocks(
    failure: GoalFailure, reason: str
) -> None:
    """[V2.110] (3), (4), [V2.114] GC-03: a failed check asks with `goal_unknown`; one not run
    for want of calls asks with its own `goal_not_run` (never both). A yes still dispatches."""
    script = Script(verdict="unknown", failure=failure)
    end = run(script)
    goal_tokens = [r for r in script.asks[0].reasons if r.startswith("goal_")]
    assert goal_tokens == [reason]
    assert end.kind == "dispatched"


def test_a_kill_during_the_goal_check_asks_writes_and_dispatches_nothing() -> None:
    """[V2.114] GC-06: the kill propagates out of the pass before the ask."""
    script = Script(goal_raises=PortInterrupted("killed"))
    with pytest.raises(PortInterrupted):
        run(script)
    assert script.asks == []
    assert "write_ahead" not in script.events
    assert script.dispatched == []


@pytest.mark.parametrize("verdict", ["unrelated", "contrary", "unknown"])
def test_goal_reasons_never_enter_the_rechecked_request(verdict: Verdict) -> None:
    """[V2.114] GC-18: the goal token is on the ask only; the fresh observe after the yes is
    compared with the request as code built it, so a warning verdict plus a yes dispatches."""
    script = Script(verdict=verdict, recheck=dataclasses.replace(REQUEST))
    end = run(script)
    assert any(r.startswith("goal_") for r in script.asks[0].reasons)
    assert not any(r.startswith("goal_") for r in REQUEST.reasons)
    assert end.kind == "dispatched"
    assert script.events.count("after_yes") == 1


def test_the_goal_row_holds_only_the_action_facts() -> None:
    row = goal_row(act("click", target=SEND.id), SEND, text=None, text_from=None)
    assert set(dataclasses.asdict(row)) == {
        "verb", "commit", "role", "name", "text", "text_from", "option",
    }  # fmt: skip  # [V2.160] (5): a choose's option is an action fact
    assert (row.verb, row.role, row.name) == ("click", SEND.role, SEND.name)


def test_the_goal_prompt_keeps_the_v1_system_prompt_and_fences_the_row() -> None:
    row = GoalRow(
        verb="click", commit="send", role="Button", name="Send", text=None, text_from=None
    )
    system, user = goal_prompt(GOAL, row, tag="t1")
    assert system == build_prompt(GOAL, [], tag="t1")[0]
    assert "<steps-t1>" in user
    assert "Send" in user


def test_the_goal_check_sees_the_asked_actions_row() -> None:
    script = Script()
    run(script)
    assert (script.rows[0].role, script.rows[0].name) == ("Button", "Send")


# ---- [V2.25] (c): v1's one local retry reuses the record and the answer ----------------------


@pytest.mark.parametrize("risk", ["R2", "R3"])
def test_nothing_sent_is_retried_once_with_no_second_ask_or_write_ahead(risk: Risk) -> None:
    script = Script(results=[LEFT])
    end = run(script, dataclasses.replace(REQUEST, risk=risk))
    assert end.kind == "dispatched"
    assert script.events.count("ask") == 1, "no second answer token"
    assert script.events.count("write_ahead") == 1, "no second write-ahead for the same key"
    assert script.events.count("dispatch") == 2
    assert script.dispatched[0] == script.dispatched[1], "the same decision"


TRIED = ActionResult(
    verb="click",
    delivery=Delivery.NOT_DELIVERED,
    steps=[Step(label="Invoke", mechanism="semantic", outcome="failed")],
    code=ErrorCode.ELEMENT_NOT_FOUND,
)
OTHER_CODE = ActionResult(
    verb="click", delivery=Delivery.NOT_DELIVERED, code=ErrorCode.GATE_BLOCKED
)
UNVERIFIED = ActionResult(
    verb="click", delivery=Delivery.DELIVERED_UNVERIFIED, code=ErrorCode.ELEMENT_NOT_FOUND
)
UNCERTAIN_RETRY_CODE = ActionResult(
    verb="click", delivery=Delivery.DELIVERY_UNCERTAIN, code=ErrorCode.UNSTABLE_UI
)
"""Sent, or maybe sent, with one of v1's retry codes: only the delivery stops the retry."""


@pytest.mark.parametrize(
    "result",
    [TRIED, OTHER_CODE, UNVERIFIED, UNCERTAIN_RETRY_CODE],
    ids=[
        "retry_code_with_a_step_tried",
        "not_delivered_other_code",
        "delivered_unverified",
        "delivery_uncertain",
    ],
)
def test_only_a_provable_nothing_sent_is_retried(result: ActionResult) -> None:
    """[V2.92] W3: a retry only when the first attempt provably sent no input: a step tried
    may have acted, another code is not v1's retry, a delivery is never re-sent."""
    script = Script(results=[result])
    end = run(script)
    assert script.events.count("dispatch") == 1
    assert end.result == result


def test_the_retry_dispatches_the_same_decision_with_no_new_observe_or_resolve() -> None:
    """[V2.88] L4: the retry acts on the element the after-yes recheck matched; between the
    two dispatches there is no fresh observe, admission or check, only the last check."""
    script = Script(results=[LEFT])
    run(script)
    first = script.events.index("dispatch")
    between = script.events[first + 1 : len(script.events) - 1]
    assert not {"after_yes", "checks", "admit", "raise_window"} & set(between)
    assert script.dispatched[0] is script.dispatched[1]


def test_the_local_retry_is_once() -> None:
    script = Script(results=[LEFT, LEFT])
    run(script)
    assert script.events.count("dispatch") == 2
    assert script.events.count("write_ahead") == 1


def test_an_uncertain_delivery_is_never_re_sent() -> None:
    script = Script(results=[UNCERTAIN])
    run(script)
    assert script.events.count("dispatch") == 1
