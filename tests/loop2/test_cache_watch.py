"""Step 6 PR 6.1 (step-6.md §3.1, [V2.219] (1), (3)): call records and the cache clock.

`CacheClock.outcome` classifies one returned call by its usage and the previous call on its key
(role, model, effort, prefix digest). `DecideCalls` keeps one `CallRecord` per call that
returned, with the role each caller names."""

from __future__ import annotations

import dataclasses
import itertools
import threading
from collections.abc import Callable, Iterator, Sequence
from typing import get_args

import pytest

from steerai.errors import ErrorCode, SteerError
from steerai.loop2 import wording_pins as pins
from steerai.loop2.cache_watch import (
    EXPECTED_DIGESTS,
    LOST_BAR_ROLES,
    TTL_S,
    CacheClock,
    CacheOutcome,
    CallRecord,
    Role,
)
from steerai.loop2.chain_pages import Page, PageWorld
from steerai.loop2.consent import GoalRow
from steerai.loop2.controller import ControllerError
from steerai.loop2.decide_port import DecideCalls, Reply, TaskGenerations
from steerai.loop2.loop import AuditView, IntakeView, PortInterrupted, TokenUsage, TurnView
from steerai.loop2.prompt_inputs import make_audit, make_decide, make_goal_check, make_intake

SYSTEM = ["rules", "schema"]
M, E = "claude-opus-5", "medium"


def _usage(read: int = 0, write_5m: int = 0, write_1h: int = 0) -> TokenUsage:
    return TokenUsage(
        input_tokens=10,
        output_tokens=5,
        cache_write_5m=write_5m,
        cache_write_1h=write_1h,
        cache_read=read,
    )


# ---- the constants (§3.1) ----------------------------------------------------------------------


def test_the_constants_are_the_designs() -> None:
    assert TTL_S == 300.0
    assert get_args(Role) == ("controller", "intake", "audit", "goal_check")
    assert dict(EXPECTED_DIGESTS) == {"controller": 2, "intake": 1, "audit": 1, "goal_check": 1}
    assert frozenset({"controller", "intake", "audit", "goal_check"}) == LOST_BAR_ROLES
    assert get_args(CacheOutcome) == ("read", "first_write", "rewrite", "lost", "unknown")


# ---- the outcome table (R2 to R4) --------------------------------------------------------------


def _expected(
    usage: TokenUsage | None, prior: tuple[float, float] | None, started: float
) -> CacheOutcome:
    """The table of §3.1, row by row, written out independently of the clock."""
    if usage is None:
        return "unknown"
    if usage.cache_read > 0:
        return "read"
    if usage.cache_write_5m + usage.cache_write_1h == 0:
        return "lost"
    if prior is None or started - prior[0] >= TTL_S:
        return "first_write"
    return "lost" if prior[1] <= started else "rewrite"


USAGES: tuple[TokenUsage | None, ...] = (
    None,
    _usage(read=4426),
    _usage(read=4426, write_5m=8),
    _usage(),
    _usage(write_5m=4426),
    _usage(write_1h=4426),
)
PRIORS: tuple[tuple[float, float] | None, ...] = (
    None,
    (50.0, 60.0),  # ended before the call, within the lifetime
    (90.0, 100.5),  # still running when the call starts
    (90.0, 100.0),  # ended exactly as the call starts
    (-200.0, -199.0),  # started exactly one lifetime before the call
    (-199.5, -199.0),  # started just inside the lifetime
)


def test_cache_outcome_rows_are_exclusive_and_cover_every_usage() -> None:
    seen: set[CacheOutcome] = set()
    for usage, prior in itertools.product(USAGES, PRIORS):
        clock = CacheClock()
        if prior is not None:
            clock.outcome("controller", M, E, SYSTEM, prior[0], prior[1], _usage(read=1))
        got = clock.outcome("controller", M, E, SYSTEM, 100.0, 101.0, usage)
        assert got == _expected(usage, prior, 100.0), (usage, prior)
        seen.add(got)
    assert seen == set(get_args(CacheOutcome))


def test_a_call_with_no_read_and_no_write_is_lost() -> None:
    clock = CacheClock()
    assert clock.outcome("audit", M, E, SYSTEM, 1.0, 2.0, _usage()) == "lost"
    clock.outcome("audit", M, E, SYSTEM, 3.0, 4.0, _usage(read=554))
    assert clock.outcome("audit", M, E, SYSTEM, 5.0, 6.0, _usage()) == "lost"


def test_the_worked_example_of_the_design() -> None:
    clock = CacheClock()
    rows = [
        (100.0, 102.0, _usage(write_5m=4426), "first_write"),
        (130.0, 131.5, _usage(read=4426), "read"),
        (140.0, 141.0, _usage(), "lost"),
        (150.0, 151.0, _usage(write_5m=4426), "lost"),
        (150.5, 151.2, _usage(write_5m=4426), "rewrite"),
        (500.0, 501.0, _usage(write_5m=4426), "first_write"),
    ]
    for started, ended, usage, want in rows:
        assert clock.outcome("controller", M, E, SYSTEM, started, ended, usage) == want


def test_a_write_after_the_previous_reply_ended_within_ttl_is_lost() -> None:
    clock = CacheClock()
    clock.outcome("intake", M, E, SYSTEM, 10.0, 12.0, _usage(write_5m=1198))
    assert clock.outcome("intake", M, E, SYSTEM, 12.0, 13.0, _usage(write_5m=1198)) == "lost"
    assert clock.outcome("intake", M, E, SYSTEM, 309.9, 310.0, _usage(write_5m=1198)) == "lost"


def test_an_overlapping_write_is_rewrite() -> None:
    clock = CacheClock()
    clock.outcome("intake", M, E, SYSTEM, 10.0, 12.0, _usage(write_5m=1198))
    assert clock.outcome("intake", M, E, SYSTEM, 11.0, 13.0, _usage(write_5m=1198)) == "rewrite"


def test_the_lifetime_runs_from_the_last_calls_start() -> None:
    clock = CacheClock()
    clock.outcome("intake", M, E, SYSTEM, 0.0, 1.0, _usage(write_5m=1198))
    clock.outcome("intake", M, E, SYSTEM, 200.0, 201.0, _usage(read=1198))
    assert clock.outcome("intake", M, E, SYSTEM, 499.5, 500.0, _usage(write_5m=1)) == "lost"
    assert clock.outcome("intake", M, E, SYSTEM, 799.5, 800.0, _usage(write_5m=1)) == "first_write"


@pytest.mark.parametrize(
    ("role", "model", "effort", "system"),
    [
        ("audit", M, E, SYSTEM),
        ("controller", "claude-opus-5-5", E, SYSTEM),
        ("controller", M, "low", SYSTEM),
        ("controller", M, E, ["rules", "other schema"]),
        ("controller", M, E, ["rule", "sschema"]),
    ],
)
def test_each_part_of_the_key_separates_the_calls(
    role: Role, model: str, effort: str, system: list[str]
) -> None:
    clock = CacheClock()
    clock.outcome("controller", M, E, SYSTEM, 10.0, 11.0, _usage(write_5m=4426))
    got = clock.outcome(role, model, effort, system, 20.0, 21.0, _usage(write_5m=4426))
    assert got == "first_write"


def test_an_unknown_usage_still_moves_the_clock() -> None:
    clock = CacheClock()
    assert clock.outcome("controller", M, E, SYSTEM, 10.0, 11.0, None) == "unknown"
    assert clock.outcome("controller", M, E, SYSTEM, 20.0, 21.0, _usage(write_5m=1)) == "lost"


# ---- digests (R5) ------------------------------------------------------------------------------


def test_more_digests_than_expected_is_excess() -> None:
    clock = CacheClock()
    assert clock.excess() == ()
    clock.outcome("controller", M, E, ["r", "first"], 1.0, 2.0, _usage(read=1))
    clock.outcome("controller", M, E, ["r", "later"], 3.0, 4.0, _usage(read=1))
    clock.outcome("controller", M, E, ["r", "later"], 5.0, 6.0, None)
    clock.outcome("audit", M, E, ["a"], 7.0, 8.0, _usage(read=1))
    assert (clock.digests("controller"), clock.digests("audit"), clock.digests("intake")) == (
        2,
        1,
        0,
    )
    assert clock.excess() == ()
    clock.outcome("audit", M, E, ["a", "b"], 9.0, 10.0, _usage(read=1))
    clock.outcome("controller", M, E, ["r", "third"], 11.0, 12.0, None)
    clock.outcome("goal_check", M, "low", ["g"], 13.0, 14.0, _usage(write_5m=769))
    assert clock.excess() == ("controller", "audit")


def test_digests_count_the_prefix_across_models_and_efforts_of_a_role() -> None:
    clock = CacheClock()
    clock.outcome("intake", M, E, ["i"], 1.0, 2.0, _usage(read=1))
    clock.outcome("intake", "claude-opus-5-5", "low", ["i"], 3.0, 4.0, _usage(read=1))
    assert clock.digests("intake") == 1


# ---- records through DecideCalls (R6, R7) ------------------------------------------------------


def _ticks(*values: float) -> Callable[[], float]:
    it: Iterator[float] = iter(values)
    return lambda: next(it)


def _calls(
    reply: Reply | Callable[[list[str], list[str]], Reply],
    *,
    clock: Callable[[], float] | None = None,
    cache_clock: CacheClock | None = None,
    identity: Callable[[Role], tuple[str, str]] | None = lambda _r: (M, E),
    interrupted: Callable[[], str | None] = lambda: None,
) -> DecideCalls:
    provider = reply if callable(reply) else (lambda _s, _b: reply)
    return DecideCalls(
        provider,
        interrupted=interrupted,
        generations=TaskGenerations(),
        late_error=lambda _token: None,
        cache_clock=CacheClock() if cache_clock is None else cache_clock,
        identity=identity,
        clock=_ticks(*[float(i) for i in range(100)]) if clock is None else clock,
    )


def test_a_returned_call_has_a_record_with_its_role_timing_and_outcome() -> None:
    calls = _calls(Reply("ok", "end_turn", _usage(write_5m=1198)), clock=_ticks(10.0, 12.5))
    assert calls.records() == ()
    text, _ = calls.turn(lambda ask: ask(SYSTEM, ["user"]), role="intake")
    assert text == "ok"
    assert calls.records() == (
        CallRecord(
            role="intake",
            model=M,
            effort=E,
            started_s=10.0,
            latency_ms=2500.0,
            usage=_usage(write_5m=1198),
            outcome="first_write",
        ),
    )


def test_every_call_of_a_turn_and_every_turn_has_its_record() -> None:
    calls = _calls(Reply("ok", "end_turn", _usage(read=4426)))
    calls.turn(lambda ask: (ask(SYSTEM, ["a"]), ask(SYSTEM, ["b"])), role="controller")
    calls.turn(lambda ask: ask(["audit"], ["c"]), role="audit")
    assert [(r.role, r.outcome) for r in calls.records()] == [
        ("controller", "read"),
        ("controller", "read"),
        ("audit", "read"),
    ]


def test_a_refusal_has_a_record_and_a_raise_has_none() -> None:
    refused = _calls(Reply("", "refusal", _usage(write_5m=769)))
    with pytest.raises(SteerError, match="refusal"):
        refused.turn(lambda ask: ask(SYSTEM, ["u"]), role="goal_check")
    assert [(r.role, r.outcome) for r in refused.records()] == [("goal_check", "first_write")]

    def failing(_s: list[str], _b: list[str]) -> Reply:
        raise SteerError(ErrorCode.MODEL_TIMEOUT, "timeout")

    raised = _calls(failing)
    with pytest.raises(SteerError, match="timeout"):
        raised.turn(lambda ask: ask(SYSTEM, ["u"]), role="controller")
    assert raised.records() == ()


def test_an_abandoned_call_has_no_record() -> None:
    out, release = threading.Event(), threading.Event()

    def provider(_s: list[str], _b: list[str]) -> Reply:
        out.set()
        release.wait(5)
        return Reply("ok", "end_turn", _usage(read=1))

    calls = _calls(provider, interrupted=lambda: "killed" if out.is_set() else None)
    try:
        with pytest.raises(PortInterrupted) as raised:
            calls.turn(lambda ask: ask(SYSTEM, ["u"]), role="controller")
    finally:
        release.set()
    assert raised.value.sent is True
    assert calls.records() == ()


def test_a_rejected_reply_keeps_its_record() -> None:
    def run(ask: Callable[[list[str], list[str]], str]) -> None:
        ask(SYSTEM, ["u"])
        raise ControllerError("schema")

    calls = _calls(Reply("{", "end_turn", _usage(read=1)))
    with pytest.raises(ControllerError):
        calls.turn(run, role="audit")
    assert [r.role for r in calls.records()] == ["audit"]


@pytest.mark.parametrize("which", ["no_clock", "no_identity"])
def test_without_a_clock_or_an_identity_the_outcome_is_unknown(which: str) -> None:
    calls = (
        DecideCalls(
            lambda _s, _b: Reply("ok", "end_turn", _usage(read=1)),
            interrupted=lambda: None,
            generations=TaskGenerations(),
            late_error=lambda _t: None,
            identity=lambda _r: (M, E),
        )
        if which == "no_clock"
        else _calls(Reply("ok", "end_turn", _usage(read=1)), identity=None)
    )
    calls.turn(lambda ask: ask(SYSTEM, ["u"]), role="controller")
    (record,) = calls.records()
    assert record.outcome == "unknown"
    assert record.usage == _usage(read=1)


def test_the_identity_gives_each_role_its_model_and_effort() -> None:
    clock = CacheClock()
    calls = _calls(
        Reply("ok", "end_turn", _usage(write_5m=769)),
        cache_clock=clock,
        identity=lambda r: (M, "low") if r == "goal_check" else ("claude-opus-5-5", E),
    )
    calls.turn(lambda ask: ask(["g"], ["u"]), role="goal_check")
    calls.turn(lambda ask: ask(["c"], ["u"]), role="controller")
    assert [(r.model, r.effort) for r in calls.records()] == [(M, "low"), ("claude-opus-5-5", E)]
    assert (clock.digests("goal_check"), clock.digests("controller")) == (1, 1)


MARKER = "Ada-Lovelace-7731"


def test_call_records_hold_no_prompt_or_screen_text() -> None:
    clock = CacheClock()
    calls = _calls(Reply(f"reply {MARKER}", "end_turn", _usage(read=1)), cache_clock=clock)
    calls.turn(lambda ask: ask([f"rules {MARKER}"], [f"screen {MARKER}"]), role="controller")
    (record,) = calls.records()
    assert [f.name for f in dataclasses.fields(CallRecord)] == [
        "role", "model", "effort", "started_s", "latency_ms", "usage", "outcome",
    ]  # fmt: skip
    assert MARKER not in repr(record)
    assert MARKER not in repr(vars(clock))


# ---- each builder names its role (R7) ----------------------------------------------------------


def _recording(text: str) -> DecideCalls:
    return _calls(Reply(text, "end_turn", _usage(read=1)))


def _roles(calls: DecideCalls) -> Sequence[Role]:
    return [r.role for r in calls.records()]


def test_every_prompt_input_builder_passes_its_role() -> None:
    page = PageWorld(Page.from_spec(pins.PAGE)).observe()
    handles = {e.id: e.id for e in page.snapshot.elements}

    decide = _recording('{"stop": "blocked"}')
    view = TurnView(observed=page, log=(), first_turn=True, handles=handles)
    make_decide(decide, goal=pins.GOAL, task_fence=pins.TASK_FENCE)(view)
    assert _roles(decide) == ["controller"]

    intake = _recording(
        '{"outcomes": [{"kind": "field_holds", "named_field": true, "subgoal": 1}]}'
    )
    make_intake(intake, goal=pins.GOAL, task_fence=pins.TASK_FENCE)(
        IntakeView(subgoals=pins.INTAKE_LINES)
    )
    assert _roles(intake) == ["intake"]

    audit = _recording('{"sufficient": true, "reason": "facts_finish_request"}')
    make_audit(audit, goal=pins.GOAL, task_fence=pins.TASK_FENCE)(
        AuditView(observed=page, handles=handles, proofs=pins.PROOFS)
    )
    assert _roles(audit) == ["audit"]

    goal = _recording('{"verdicts": [{"n": 1, "verdict": "serves"}]}')
    row = GoalRow("type", "none", "Edit", "Full name", "Ada Lovelace", "request")
    make_goal_check(goal, goal=pins.GOAL)(row)
    assert _roles(goal) == ["goal_check"]


def test_the_clock_is_given_each_calls_own_system_blocks() -> None:
    clock = CacheClock()
    calls = _calls(Reply("ok", "end_turn", _usage(read=1)), cache_clock=clock)
    calls.turn(lambda ask: ask(["rules", "first"], ["u"]), role="controller")
    calls.turn(lambda ask: ask(["rules", "later"], ["u"]), role="controller")
    calls.turn(lambda ask: ask(["rules", "third"], ["u"]), role="controller")
    assert clock.digests("controller") == 3
    assert clock.excess() == ("controller",)
