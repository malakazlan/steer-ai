"""4c.4c2a O2, O3 (packet v2-step4c4c2; [V2.97] (4), [V2.98] A, B, [V2.92] W3, W4, [V2.135] Q9,
[V2.136] Q9): the gate's ledger adapter over a real v2 ledger, and the one close after a
dispatch. Every test runs `wal.start` on a temporary root and reads back what is on disk."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from steerai.action.dispositions import ActionResult, Delivery
from steerai.errors import ErrorCode
from steerai.loop2.consent import Consents, GateLedger, InputClass, gate_pass
from steerai.loop2.gate_key import GateKeys
from steerai.loop2.gate_ledger import DispatchClose, GateRecordLedger, RecordFacts
from steerai.loop2.loop import Dispatch, PortInterrupted
from steerai.loop2.record import CLOSINGS, StartRefusal, close_dispatch
from steerai.loop2.wal import V2Ledger, start
from steerai.orchestrator.contracts import GateDecision
from tests.loop2.step4_fakes import TASK_ID, SpyLedger, on_disk, open_ledger
from tests.loop2.test_invariants_consent import LEFT, REQUEST, Script
from tests.loop2.test_wal import FAKE
from tests.loop2.world_fakes import GOAL, PAGE, SEND, act, snapshot

FACTS = RecordFacts(
    subgoal="s1",
    verb="click",
    role="Button",
    before=snapshot(PAGE),
    kind="commit",
    content="red shoes",
)
RESULTS: dict[str, ActionResult] = {
    "not_delivered": LEFT,
    "delivery_uncertain": ActionResult(
        verb="click", delivery=Delivery.DELIVERY_UNCERTAIN, code=ErrorCode.VERIFY_TIMEOUT
    ),
    "delivered_unverified": ActionResult(
        verb="click", delivery=Delivery.DELIVERED_UNVERIFIED, code=ErrorCode.VERIFY_TIMEOUT
    ),
    "delivered_verified": ActionResult(verb="click", delivery=Delivery.DELIVERED_VERIFIED),
}
_IDS = iter(range(1, 10_000))


class ActFailedError(RuntimeError):
    """The act port raised."""


@pytest.fixture
def ledger(tmp_path: Path) -> Iterator[SpyLedger]:
    opened = open_ledger(tmp_path)
    yield SpyLedger(opened)
    opened.close()


def _key(ledger: SpyLedger) -> str:
    return ledger.key_for(act("click", target=SEND.id), SEND, text=None)


def _keys(ledger: SpyLedger | V2Ledger) -> GateKeys:
    """The act port's key, keyed as the runner keys a request (no resolved text)."""
    return GateKeys(lambda action, target: ledger.key_for(action, target, text=None))


def _yes(ledger: SpyLedger) -> GateDecision:
    return GateDecision(
        decision_id=f"{next(_IDS):012x}", action_key=_key(ledger), outcome="confirm"
    )


def _broken_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every later write fails before a byte reaches the file (the ledger breaks)."""

    def fail(_fd: int, _data: object) -> int:
        raise OSError("disk gone")

    monkeypatch.setattr("steerai.loop2.wal.os.write", fail)


def test_the_adapter_is_the_gates_ledger_port(ledger: SpyLedger) -> None:
    port: GateLedger = GateRecordLedger(ledger, FACTS, _keys(ledger))  # mypy checks the shape
    assert port.known("0" * 12) is False


# ---- O2: the failure mapping ------------------------------------------------------------------


def test_a_failed_write_is_false_with_no_record_on_disk(
    ledger: SpyLedger, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = GateRecordLedger(ledger, FACTS, _keys(ledger))
    decision = _yes(ledger)
    _broken_writes(monkeypatch)
    assert gate.write_ahead(decision) is False
    assert on_disk(tmp_path) == []
    assert gate.known(decision.decision_id) is False


def test_the_record_binds_the_facts_it_was_given(ledger: SpyLedger, tmp_path: Path) -> None:
    gate = GateRecordLedger(ledger, FACTS, _keys(ledger))
    decision = _yes(ledger)
    assert gate.write_ahead(decision) is True
    record = ledger.record_for(decision.decision_id)
    assert (record.subgoal, record.verb, record.role, record.kind) == (
        "s1",
        "click",
        "Button",
        "commit",
    )
    assert record.before == FACTS.before
    assert record.action_key == decision.action_key
    assert record.digest is not None
    assert on_disk(tmp_path) == [("written", None)]


def test_a_failed_acting_mark_is_false_and_the_record_stays_written(
    ledger: SpyLedger, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = GateRecordLedger(ledger, FACTS, _keys(ledger))
    decision = _yes(ledger)
    assert gate.write_ahead(decision) is True
    _broken_writes(monkeypatch)
    assert gate.mark_acting(decision) is False
    assert on_disk(tmp_path) == [("written", None)]
    ledger.inner.close()  # [V2.191] (4): the root is held until the task's ledger closes
    assert isinstance(start(tmp_path, "t-2", codec=FAKE), StartRefusal)


def test_an_acting_mark_for_a_decision_never_written_is_false(ledger: SpyLedger) -> None:
    gate = GateRecordLedger(ledger, FACTS, _keys(ledger))
    assert gate.mark_acting(_yes(ledger)) is False


def test_known_is_true_only_for_a_written_decision(ledger: SpyLedger) -> None:
    gate = GateRecordLedger(ledger, FACTS, _keys(ledger))
    decision, other = _yes(ledger), _yes(ledger)
    assert gate.known(decision.decision_id) is False
    assert gate.write_ahead(decision) is True
    assert gate.known(decision.decision_id) is True
    assert gate.known(other.decision_id) is False


def test_a_void_closes_the_record_not_delivered(ledger: SpyLedger, tmp_path: Path) -> None:
    gate = GateRecordLedger(ledger, FACTS, _keys(ledger))
    decision = _yes(ledger)
    gate.write_ahead(decision)
    gate.void(decision)
    assert on_disk(tmp_path) == [("written", "not_delivered")]
    assert (gate.void_failed, gate.void_failed_this_pass) == (0, False)


def test_a_failed_void_is_counted_returns_and_leaves_the_record_open(
    ledger: SpyLedger, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[V2.135] Q9: the adapter catches the ledger's error and counts it; the record stays
    open, so the next start refuses."""
    gate = GateRecordLedger(ledger, FACTS, _keys(ledger))
    decision = _yes(ledger)
    gate.write_ahead(decision)
    gate.mark_acting(decision)
    _broken_writes(monkeypatch)
    gate.void(decision)
    assert gate.void_failed == 1
    assert on_disk(tmp_path) == [("acting", None)]
    ledger.inner.close()
    monkeypatch.undo()
    assert isinstance(start(tmp_path, TASK_ID, codec=FAKE), StartRefusal)


def test_the_per_pass_void_fact_is_read_only(ledger: SpyLedger) -> None:
    """[V2.136] Q9, [V2.138] (2): one adapter serves one pass; the runner reads after the pass
    whether a void failed during it, as often as it likes."""
    gate = GateRecordLedger(ledger, FACTS, _keys(ledger))
    gate.void(_yes(ledger))  # never written: the ledger refuses, record_unknown
    assert gate.void_failed == 1
    assert gate.void_failed_this_pass is True
    assert gate.void_failed_this_pass is True


def test_a_successful_void_leaves_the_per_pass_fact_unset(ledger: SpyLedger) -> None:
    gate = GateRecordLedger(ledger, FACTS, _keys(ledger))
    decision = _yes(ledger)
    gate.write_ahead(decision)
    gate.mark_acting(decision)
    gate.void(decision)
    assert (gate.void_failed, gate.void_refused, gate.void_failed_this_pass) == (0, 0, False)


def test_a_written_void_clears_the_acting_record(ledger: SpyLedger) -> None:
    gate, decision = _acting(ledger)
    assert gate.acting is not None
    gate.void(decision)
    assert gate.acting is None


def test_a_failed_void_keeps_the_acting_record(
    ledger: SpyLedger, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate, decision = _acting(ledger)
    _broken_writes(monkeypatch)
    gate.void(decision)
    assert gate.acting is not None


def test_a_void_after_a_dispatch_call_writes_nothing_and_is_counted(
    ledger: SpyLedger, tmp_path: Path
) -> None:
    """[V2.138] (1): once a dispatch call was made the record is never voided (the act may
    have happened): nothing is written, it stays acting, so the next start refuses."""
    gate, decision = _acting(ledger)
    closer = DispatchClose(ledger, gate)
    closer.dispatch(_returning(RESULTS["delivered_verified"]))(decision)
    gate.void(decision)
    assert on_disk(tmp_path) == [("acting", None)]
    assert (gate.void_refused, gate.void_failed, gate.void_failed_this_pass) == (1, 0, True)
    assert gate.acting is not None
    ledger.inner.close()
    assert isinstance(start(tmp_path, TASK_ID, codec=FAKE), StartRefusal)


def test_a_void_after_a_call_that_raised_is_refused_too(ledger: SpyLedger, tmp_path: Path) -> None:
    gate, decision = _acting(ledger)
    closer = DispatchClose(ledger, gate)
    with pytest.raises(ActFailedError):
        closer.dispatch(_raising)(decision)
    gate.void(decision)
    assert gate.void_refused == 1
    assert on_disk(tmp_path) == [("acting", None)]


class _NotTheLedgersError(TypeError):
    """A programming error below the adapter."""


@pytest.mark.parametrize("call", ["write_ahead", "mark_acting"])
def test_an_error_that_is_not_the_ledgers_goes_up(
    ledger: SpyLedger, monkeypatch: pytest.MonkeyPatch, call: str
) -> None:
    """[V2.138] (5): only the ledger's own error is False (wal_unavailable)."""
    gate = GateRecordLedger(ledger, FACTS, _keys(ledger))
    decision = _yes(ledger)
    if call == "mark_acting":
        assert gate.write_ahead(decision) is True

    def broken(*_args: object, **_kwargs: object) -> object:
        raise _NotTheLedgersError

    monkeypatch.setattr(ledger, call, broken)
    with pytest.raises(_NotTheLedgersError):
        getattr(gate, call)(decision)


def test_a_failed_void_in_the_gate_dispatches_nothing_and_the_end_stands(
    ledger: SpyLedger, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """consent._gate_pass: every void is followed directly by its return, so a void that
    failed and returned normally never reaches a dispatch; the end keeps the input's class."""
    request = dataclasses.replace(REQUEST, action_key=_key(ledger))
    script = Script()
    script.request = request
    gate = GateRecordLedger(ledger, FACTS, _keys(ledger))

    reads: list[int] = []

    def takeover_then_break() -> InputClass | None:
        reads.append(1)
        if len(reads) == 1:
            return None  # [V2.210] (2): the read before the raise is clean
        _broken_writes(monkeypatch)  # the void right after this read fails
        return "takeover"

    steps = dataclasses.replace(script.steps(), ledger=gate, input_since_answer=takeover_then_break)
    end = gate_pass(request, steps, Consents(), task_id=TASK_ID, goal=GOAL)
    assert (end.kind, end.token, end.status) == ("ended", "takeover", "stopped")
    assert script.dispatched == []
    assert gate.void_failed_this_pass is True
    assert on_disk(tmp_path) == [("written", None)]


# ---- O3: one close per dispatch ---------------------------------------------------------------


def _acting(ledger: SpyLedger) -> tuple[GateRecordLedger, GateDecision]:
    gate = GateRecordLedger(ledger, FACTS, _keys(ledger))
    decision = _yes(ledger)
    assert gate.write_ahead(decision) is True
    assert gate.mark_acting(decision) is True
    return gate, decision


def _returning(result: ActionResult) -> Callable[[GateDecision], ActionResult]:
    return lambda _decision: result


def _play(closer: DispatchClose, decision: GateDecision, events: tuple[str, ...]) -> None:
    """Each event as the gate sees it: a call that returns or raises, then killed or stopped."""
    for event in events:
        if event == "killed":
            closer.killed()
        elif event == "stopped":
            closer.stopped()
        elif event == "raised":

            def boom(_decision: GateDecision) -> ActionResult:
                raise ActFailedError

            with pytest.raises(ActFailedError):
                closer.dispatch(boom)(decision)
        else:
            assert closer.dispatch(_returning(RESULTS[event]))(decision).delivery == event


@pytest.mark.parametrize("events", sorted(CLOSINGS), ids="+".join)
def test_exactly_the_closing_of_the_events_is_written(
    ledger: SpyLedger, tmp_path: Path, events: tuple[str, ...]
) -> None:
    gate, decision = _acting(ledger)
    closer = DispatchClose(ledger, gate)
    _play(closer, decision, events)
    assert tuple(closer.events) == events
    outcome = closer.close()
    assert outcome == CLOSINGS[events] == close_dispatch(events)
    closes = [e for e in ledger.events if e.startswith("close:")]
    if outcome is None:
        assert closes == []
        assert on_disk(tmp_path) == [("acting", None)]
    else:
        assert closes == [f"close:{outcome}"]
        assert on_disk(tmp_path) == [("verified", outcome)]


def test_a_sequence_not_listed_closes_unknown(ledger: SpyLedger, tmp_path: Path) -> None:
    gate, decision = _acting(ledger)
    closer = DispatchClose(ledger, gate)
    _play(closer, decision, ("delivered_verified", "delivered_verified"))
    assert closer.close() == "unknown"
    assert on_disk(tmp_path) == [("verified", "unknown")]


def test_a_close_with_no_dispatch_call_is_refused(ledger: SpyLedger, tmp_path: Path) -> None:
    gate, _decision = _acting(ledger)
    with pytest.raises(ValueError, match="dispatch call"):
        DispatchClose(ledger, gate).close()
    assert on_disk(tmp_path) == [("acting", None)]


def test_an_exception_after_acting_leaves_unknown_on_disk(
    ledger: SpyLedger, tmp_path: Path
) -> None:
    gate, decision = _acting(ledger)
    closer = DispatchClose(ledger, gate)

    def watch_fails() -> None:
        with closer.settling():
            closer.dispatch(lambda _d: RESULTS["delivered_unverified"])(decision)
            assert closer.close() is None  # delivered: left acting for the runner's close
            raise ActFailedError  # the watch fails

    with pytest.raises(ActFailedError):
        watch_fails()
    assert on_disk(tmp_path) == [("verified", "unknown")]
    assert ledger.events[-1] == "settle"


def test_an_act_that_raises_inside_the_guard_leaves_unknown(
    ledger: SpyLedger, tmp_path: Path
) -> None:
    gate, decision = _acting(ledger)
    closer = DispatchClose(ledger, gate)

    def boom(_decision: GateDecision) -> ActionResult:
        raise ActFailedError

    with pytest.raises(ActFailedError), closer.settling():
        closer.dispatch(boom)(decision)
    assert closer.events == ["raised"]
    assert on_disk(tmp_path) == [("verified", "unknown")]


def test_no_exception_settles_nothing(ledger: SpyLedger, tmp_path: Path) -> None:
    gate, decision = _acting(ledger)
    closer = DispatchClose(ledger, gate)
    with closer.settling():
        closer.dispatch(lambda _d: RESULTS["delivered_verified"])(decision)
        closer.close()
    assert "settle" not in ledger.events
    assert on_disk(tmp_path) == [("acting", None)]


def test_an_exception_before_the_write_settles_nothing(ledger: SpyLedger) -> None:
    gate = GateRecordLedger(ledger, FACTS, _keys(ledger))
    closer = DispatchClose(ledger, gate)

    def fails_before_writing() -> None:
        with closer.settling():
            raise ActFailedError

    with pytest.raises(ActFailedError):
        fails_before_writing()
    assert "settle" not in ledger.events


def test_an_exception_after_the_write_before_acting_voids_the_written_record(
    ledger: SpyLedger, tmp_path: Path
) -> None:
    """[V2.141] (4) SA-07: nothing can have been dispatched; the written record is voided
    in-process (`settle_on_kill`: written closes not_delivered), so the next start is accepted.
    (Until [V2.141] it was left written and open.)"""
    gate = GateRecordLedger(ledger, FACTS, _keys(ledger))
    closer = DispatchClose(ledger, gate)

    def fails_before_acting() -> None:
        with closer.settling():
            assert gate.write_ahead(_yes(ledger)) is True
            raise ActFailedError

    with pytest.raises(ActFailedError):
        fails_before_acting()
    assert ledger.events == ["write", "settle"]
    assert [outcome for _phase, outcome in on_disk(tmp_path)] == ["not_delivered"]
    assert gate.written is None


def test_a_retry_is_one_record_with_one_close(ledger: SpyLedger, tmp_path: Path) -> None:
    """[V2.92] W3, [V2.25] (c): the gate's one local retry runs under the same decision and
    record; the two calls close it once."""
    request = dataclasses.replace(REQUEST, action_key=_key(ledger))
    script = Script()
    script.request = request
    script.results = [LEFT, LEFT]
    gate = GateRecordLedger(ledger, FACTS, _keys(ledger))
    closer = DispatchClose(ledger, gate)
    base = script.steps()
    steps = dataclasses.replace(base, ledger=gate, dispatch=closer.dispatch(base.dispatch))
    with closer.settling():
        end = gate_pass(request, steps, Consents(), task_id=TASK_ID, goal=GOAL)
        assert closer.close() == "not_delivered"
    assert end.kind == "dispatched"
    assert len(script.dispatched) == 2
    assert closer.events == ["not_delivered", "not_delivered"]
    assert ledger.events == ["write", "acting", "close:not_delivered"]
    assert on_disk(tmp_path) == [("verified", "not_delivered")]


def test_a_retry_that_delivers_is_left_acting_for_the_runners_close(
    ledger: SpyLedger, tmp_path: Path
) -> None:
    request = dataclasses.replace(REQUEST, action_key=_key(ledger))
    script = Script()
    script.request = request
    script.results = [LEFT, RESULTS["delivered_verified"]]
    gate = GateRecordLedger(ledger, FACTS, _keys(ledger))
    closer = DispatchClose(ledger, gate)
    base = script.steps()
    steps = dataclasses.replace(base, ledger=gate, dispatch=closer.dispatch(base.dispatch))
    gate_pass(request, steps, Consents(), task_id=TASK_ID, goal=GOAL)
    assert closer.close() is None
    assert ledger.events == ["write", "acting"]
    assert on_disk(tmp_path) == [("acting", None)]


def test_the_adapter_works_over_the_bare_v2_ledger(tmp_path: Path) -> None:
    opened: V2Ledger = open_ledger(tmp_path)
    try:
        gate = GateRecordLedger(opened, FACTS, _keys(opened))
        key = opened.key_for(act("click", target=SEND.id), SEND, text=None)
        decision = GateDecision(decision_id="0" * 11 + "1", action_key=key, outcome="confirm")
        assert gate.write_ahead(decision) is True
        assert gate.mark_acting(decision) is True
    finally:
        opened.close()
    assert on_disk(tmp_path) == [("acting", None)]


def _raising(_decision: GateDecision) -> ActionResult:
    raise ActFailedError


@pytest.mark.parametrize("delivery", ["not_delivered", "delivered_verified"])
def test_a_second_close_raises_and_writes_nothing(
    ledger: SpyLedger, tmp_path: Path, delivery: str
) -> None:
    """[V2.138] (3): a dispatch close is written at most once."""
    gate, decision = _acting(ledger)
    closer = DispatchClose(ledger, gate)
    closer.dispatch(_returning(RESULTS[delivery]))(decision)
    closer.close()
    before = on_disk(tmp_path)
    with pytest.raises(ValueError, match="once"):
        closer.close()
    assert on_disk(tmp_path) == before
    assert len(before) == 1
    written = close_dispatch((delivery,))
    assert [e for e in ledger.events if e.startswith("close:")] == (
        [f"close:{written}"] if written is not None else []
    )


def test_a_written_close_clears_the_acting_record(ledger: SpyLedger) -> None:
    gate, decision = _acting(ledger)
    closer = DispatchClose(ledger, gate)
    closer.dispatch(_returning(RESULTS["not_delivered"]))(decision)
    closer.close()
    assert gate.acting is None


def test_after_a_settle_nothing_is_acting_and_a_close_is_refused(
    ledger: SpyLedger, tmp_path: Path
) -> None:
    gate, decision = _acting(ledger)
    closer = DispatchClose(ledger, gate)

    def act_raises() -> None:
        with closer.settling():
            closer.dispatch(_raising)(decision)

    with pytest.raises(ActFailedError):
        act_raises()
    assert gate.acting is None
    with pytest.raises(ValueError, match="acting"):
        closer.close()
    assert on_disk(tmp_path) == [("verified", "unknown")]


def test_a_failed_settle_never_masks_the_interruption(
    ledger: SpyLedger, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[V2.138] (4): the kill's interruption goes up; the settle's ledger error is counted and
    the record stays open."""
    gate, decision = _acting(ledger)
    closer = DispatchClose(ledger, gate)

    def killed_mid_act(_decision: GateDecision) -> ActionResult:
        _broken_writes(monkeypatch)
        raise PortInterrupted("killed")

    def act_is_killed() -> None:
        with closer.settling():
            closer.dispatch(killed_mid_act)(decision)

    with pytest.raises(PortInterrupted):
        act_is_killed()
    assert closer.settle_failed == 1
    assert gate.acting is not None
    assert on_disk(tmp_path) == [("acting", None)]


# ---- c2d O32: the act port's armed key ---------------------------------------------------------


def _send(ledger: SpyLedger) -> Dispatch:
    return Dispatch(
        action=act("click", target=SEND.id),
        runtime_id=SEND.runtime_id,
        role=SEND.role,
        name=SEND.name,
        risk="R2",
        provenance=None,
    )


def _armed(ledger: SpyLedger) -> tuple[GateRecordLedger, GateKeys, GateDecision]:
    keys = _keys(ledger)
    gate = GateRecordLedger(ledger, FACTS, keys)
    decision = _yes(ledger)
    assert gate.write_ahead(decision) is True
    assert keys.take(_send(ledger), SEND) is False  # written: not armed yet
    keys.disarm()
    assert gate.mark_acting(decision) is True
    return gate, keys, decision


def test_the_key_is_armed_only_once_the_record_is_acting(ledger: SpyLedger) -> None:
    _gate, keys, _decision = _armed(ledger)
    assert keys.take(_send(ledger), SEND) is True
    assert keys.take(_send(ledger), SEND) is False


def test_a_failed_acting_mark_arms_nothing(
    ledger: SpyLedger, monkeypatch: pytest.MonkeyPatch
) -> None:
    keys = _keys(ledger)
    gate = GateRecordLedger(ledger, FACTS, keys)
    decision = _yes(ledger)
    assert gate.write_ahead(decision) is True
    _broken_writes(monkeypatch)
    assert gate.mark_acting(decision) is False
    assert keys.take(_send(ledger), SEND) is False


@pytest.mark.parametrize("dispatched", [False, True], ids=["voided", "void_refused"])
def test_a_void_disarms_the_key(ledger: SpyLedger, dispatched: bool) -> None:
    gate, keys, decision = _armed(ledger)
    if dispatched:
        gate.note_dispatch_call()
    gate.void(decision)
    assert keys.take(_send(ledger), SEND) is False


def test_a_failed_void_disarms_the_key(ledger: SpyLedger, monkeypatch: pytest.MonkeyPatch) -> None:
    gate, keys, decision = _armed(ledger)
    _broken_writes(monkeypatch)
    gate.void(decision)
    assert gate.void_failed == 1
    assert keys.take(_send(ledger), SEND) is False


def test_a_dispatch_close_disarms_the_key(ledger: SpyLedger) -> None:
    gate, keys, _decision = _armed(ledger)
    closer = DispatchClose(ledger, gate)
    closer.dispatch(lambda _d: LEFT)(_yes(ledger))
    keys.returned(LEFT)  # as if the act had taken the key: the retry would be allowed
    assert closer.close() == "not_delivered"
    assert keys.take(_send(ledger), SEND) is False


def test_a_settle_disarms_the_key(ledger: SpyLedger) -> None:
    gate, keys, _decision = _armed(ledger)
    closer = DispatchClose(ledger, gate)
    with pytest.raises(ActFailedError), closer.settling():
        closer.dispatch(_raising)(_yes(ledger))
    assert keys.take(_send(ledger), SEND) is False


def test_the_effect_close_disarms_the_key(ledger: SpyLedger) -> None:
    gate, keys, _decision = _armed(ledger)
    closer = DispatchClose(ledger, gate)
    closer.dispatch(lambda _d: RESULTS["delivered_verified"])(_yes(ledger))
    assert closer.close() is None
    assert keys.armed is True  # left acting for the runner's single close
    closer.close_effect("delivered")
    assert keys.armed is False


def test_the_key_carries_the_gates_last_clean_input_check(ledger: SpyLedger) -> None:
    """[V2.158] (1): the instant of the last input check that found none before the acting
    mark is the key's; input after it refuses the act."""
    keys = _keys(ledger)
    gate = GateRecordLedger(ledger, FACTS, keys)
    decision = _yes(ledger)
    assert gate.write_ahead(decision) is True
    gate.note_input_checked(3.0)
    gate.note_input_checked(7.0)
    assert gate.mark_acting(decision) is True
    assert keys.input_after_check(6.9) is False
    assert keys.input_after_check(7.1) is True


def test_with_no_input_check_noted_any_input_refuses(ledger: SpyLedger) -> None:
    _gate, keys, _decision = _armed(ledger)
    assert keys.input_after_check(-1e9) is True
