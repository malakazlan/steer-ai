"""4c.4c2d (packet v2-step4c4c2 O32, A6; [V2.135] Q13, [V2.141] SA-01, SA-13, [V2.147]): the act
port's second layer for gated acts, pure, over the fakes of `test_act_port`.

At step 4 the port holds the task's `GateKeys`; an R2 or R3 act goes only when it takes the key
the gate's adapter armed for exactly its action key (`gate_unbound` otherwise, before any
input). A gated act never waits out the person's input (any input inside the idle window
refuses at once with its class, SA-01), and a stop or an error before any activating input
comes back as not delivered with a closed detail, never a raise (SA-13). Ungated acts and
step 3 (no keys) are as before."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable

import pytest

from steerai.action.dispositions import ActionResult, Delivery
from steerai.errors import ErrorCode
from steerai.loop2.act_port import ActPort
from steerai.loop2.decision import ActionDoc
from steerai.loop2.gate_key import (
    COVERED_BEFORE_SEND,
    GATE_UNBOUND,
    INTERRUPTED_BEFORE_SEND,
    GateKeys,
)
from steerai.loop2.loop import Dispatch, PortInterrupted, WindowCovered
from steerai.loop2.record import V2Record
from steerai.orchestrator.loop import IDLE_S
from steerai.world.elements import Element
from tests.loop2.test_act_port import (
    NO_INVOKE,
    Clock,
    Desk,
    Executor,
    Rig,
    World,
    _dispatch,
    _nothing_executed,
    _refused,
    nothing_sent,
    ok,
    uncertain,
)
from tests.loop2.world_fakes import FIELD, GO, PAGE, observed

LEFT = nothing_sent("click", code=ErrorCode.ELEMENT_NOT_FOUND, detail="target_gone")
"""Nothing sent with a retry code and no step: the gate's own retry follows."""


def _key_of(action: ActionDoc, target: Element) -> str:
    return f"{action.verb}:{action.key}:{target.role}:{target.name}"


def _record(key: str) -> V2Record:
    return V2Record(
        action_key=key,
        subgoal="s1",
        decision_id="0123456789ab",
        verb="click",
        role="Button",
        phase="acting",
        before=observed(PAGE).snapshot,
        kind="commit",
        digest=None,
    )


def _key(sent: Dispatch, target: Element) -> str:
    return _key_of(sent.action, target)


def _rig(
    *,
    semantic: Executor | None = None,
    physical: Executor | None = None,
    desk: Desk | None = None,
    world: World | None = None,
    interrupted: Callable[[], str | None] | None = None,
    keys: GateKeys | None = None,
) -> tuple[Rig, GateKeys]:
    w = World() if world is None else world
    s = Executor() if semantic is None else semantic
    p = Executor() if physical is None else physical
    d = Desk() if desk is None else desk
    p.desk = s.desk = d
    clock = Clock()
    k = GateKeys(_key_of) if keys is None else keys
    port = ActPort(
        world=w,
        semantic=s,
        physical=p,
        desk=d,
        interrupted=(lambda: None) if interrupted is None else interrupted,
        clock=clock,
        wall_left=lambda: 600.0,
        pause=clock.pause,
        keys=k,
    )
    return Rig(port, w, s, p, d, clock), k


def _send(risk: str = "R2") -> Dispatch:
    return _dispatch("click", GO, risk=risk)


def _enter() -> Dispatch:
    return _dispatch("press", FIELD, risk="R2", key="Enter")


def _armed_rig(
    sent: Dispatch, target: Element, *, checked_at: float = -50.0, **kw: object
) -> tuple[Rig, GateKeys]:
    """A rig whose key is armed for `sent` on `target`; `checked_at` is the instant of the
    gate's last input check (the fake desk's person last acted at -100 unless set)."""
    rig, keys = _rig(**kw)  # type: ignore[arg-type]  # the rig's own keywords
    keys.arm(_record(_key(sent, target)), checked_at=checked_at)
    return rig, keys


# ---- O32: the armed key -------------------------------------------------------------------------


@pytest.mark.parametrize("risk", ["R2", "R3"])
def test_a_gated_act_with_no_armed_key_is_unbound_before_any_input(risk: str) -> None:
    rig, _keys = _rig(semantic=Executor(ok("click")))
    result = rig.port.act(_send(risk))
    assert _refused(result, ErrorCode.GATE_BLOCKED, GATE_UNBOUND)
    assert _nothing_executed(rig)
    assert (rig.desk.taps, rig.desk.proofs, rig.desk.idle_stamps) == (0, 0, 0)


def test_an_armed_key_lets_one_act_through_and_is_spent() -> None:
    sent = _send()
    rig, _keys = _armed_rig(sent, GO, semantic=Executor(ok("click"), ok("click")))
    assert rig.port.act(sent).delivery is Delivery.DELIVERED_VERIFIED
    again = rig.port.act(sent)
    assert _refused(again, ErrorCode.GATE_BLOCKED, GATE_UNBOUND)
    assert len(rig.semantic.calls) == 1


def test_a_key_armed_for_another_action_key_is_unbound() -> None:
    rig, keys = _rig(semantic=Executor(ok("click")))
    keys.arm(_record("click:None:Button:Other"), checked_at=-50.0)
    result = rig.port.act(_send())
    assert _refused(result, ErrorCode.GATE_BLOCKED, GATE_UNBOUND)
    assert _nothing_executed(rig)


def test_a_disarmed_key_is_unbound() -> None:
    sent = _send()
    rig, keys = _armed_rig(sent, GO, semantic=Executor(ok("click")))
    keys.disarm()
    assert _refused(rig.port.act(sent), ErrorCode.GATE_BLOCKED, GATE_UNBOUND)
    assert _nothing_executed(rig)


def test_an_enter_send_goes_under_its_key() -> None:
    sent = _enter()
    rig, _keys = _armed_rig(sent, FIELD, physical=Executor(ok("press")))
    assert rig.port.act(sent).delivery is Delivery.DELIVERED_VERIFIED
    assert [c[0].chord for c in rig.physical.calls] == ["enter"]


def test_the_gates_retry_goes_once_after_a_call_that_sent_nothing() -> None:
    sent = _send()
    rig, _keys = _armed_rig(sent, GO, semantic=Executor(LEFT, LEFT, ok("click")))
    assert rig.port.act(sent).action == LEFT
    assert rig.port.act(sent).action == LEFT
    assert _refused(rig.port.act(sent), ErrorCode.GATE_BLOCKED, GATE_UNBOUND)
    assert len(rig.semantic.calls) == 2


@pytest.mark.parametrize(
    "first",
    [ok("click"), uncertain("click"), nothing_sent("click", code=ErrorCode.GATE_BLOCKED)],
    ids=["delivered", "uncertain", "not_a_retry_code"],
)
def test_no_second_act_after_a_call_that_may_have_sent(first: ActionResult) -> None:
    sent = _send()
    rig, _keys = _armed_rig(sent, GO, semantic=Executor(first, ok("click")))
    rig.port.act(sent)
    assert _refused(rig.port.act(sent), ErrorCode.GATE_BLOCKED, GATE_UNBOUND)
    assert len(rig.semantic.calls) == 1


def test_a_call_that_raised_after_sending_spends_the_key() -> None:
    sent = _send()
    rig, _keys = _armed_rig(sent, GO, semantic=Executor(ok("click"), ok("click")))
    rig.semantic.during = lambda: (_ for _ in ()).throw(PortInterrupted("killed"))
    with pytest.raises(PortInterrupted):
        rig.port.act(sent)
    rig.semantic.during = None
    assert _refused(rig.port.act(sent), ErrorCode.GATE_BLOCKED, GATE_UNBOUND)


def test_an_ungated_act_needs_no_key() -> None:
    rig, _keys = _rig(semantic=Executor(ok("click")))
    assert rig.port.act(_send("R1")).delivery is Delivery.DELIVERED_VERIFIED


@pytest.mark.parametrize("risk", ["R2", "R3"])
def test_with_no_keys_step_3_still_refuses_a_commit(risk: str) -> None:
    w, s, p, d, clock = World(), Executor(ok("click")), Executor(), Desk(), Clock()
    port = ActPort(
        world=w,
        semantic=s,
        physical=p,
        desk=d,
        interrupted=lambda: None,
        clock=clock,
        wall_left=lambda: 600.0,
        pause=clock.pause,
    )
    result = port.act(_send(risk))
    assert _refused(result, ErrorCode.GATE_BLOCKED, "commit_not_in_step")
    assert s.calls == []


# ---- [V2.158] (1), AG-01, AG-19: input since the gate's last check, never a rolling window ----


def test_the_answer_key_before_the_gates_check_does_not_refuse() -> None:
    """The person's answer keystroke 0.3 s before the gate's input check, none after: the act
    goes, with no wait (the rolling window would have refused it)."""
    sent = _send()
    rig, _keys = _armed_rig(
        sent, GO, semantic=Executor(ok("click")), desk=Desk(last_input=-0.3), checked_at=0.0
    )
    assert rig.port.act(sent).delivery is Delivery.DELIVERED_VERIFIED
    assert rig.clock.pauses == []
    assert rig.world.looks == 0


@pytest.mark.parametrize("who", ["takeover", "other_steer_input"])
def test_input_after_the_gates_check_refuses_at_once(who: str) -> None:
    sent = _send()
    desk = Desk(last_input=0.1)
    desk.who = who
    rig, _keys = _armed_rig(sent, GO, semantic=Executor(ok("click")), desk=desk, checked_at=0.0)
    rig.clock.now = 0.2
    result = rig.port.act(sent)
    assert _refused(result, ErrorCode.GATE_PENDING_USER, who)
    assert _nothing_executed(rig)
    assert rig.clock.pauses == []
    assert rig.world.looks == 0


def test_input_long_before_the_port_but_after_the_gates_check_refuses() -> None:
    """More than `IDLE_S` between the gate's check and the port's, with input in between: a
    rolling window would have missed it."""
    sent = _send()
    rig, _keys = _armed_rig(
        sent, GO, semantic=Executor(ok("click")), desk=Desk(last_input=1.0), checked_at=0.0
    )
    rig.clock.now = 1.0 + 2 * IDLE_S
    assert _refused(rig.port.act(sent), ErrorCode.GATE_PENDING_USER, "takeover")
    assert _nothing_executed(rig)


def test_a_gated_physical_act_reads_the_tap_then_input_since_the_check() -> None:
    sent = _enter()
    rig, _keys = _armed_rig(
        sent, FIELD, physical=Executor(ok("press")), desk=Desk(last_input=0.5), checked_at=0.0
    )
    rig.clock.now = 0.6
    result = rig.port.act(sent)
    assert _refused(result, ErrorCode.GATE_PENDING_USER, "takeover")
    assert rig.desk.taps == 1
    assert _nothing_executed(rig)
    assert rig.clock.pauses == []


def test_input_during_the_semantic_call_stops_the_gated_fallback() -> None:
    sent = _send()
    rig, _keys = _armed_rig(sent, GO, semantic=Executor(NO_INVOKE), physical=Executor(ok("click")))
    rig.semantic.during = lambda: setattr(rig.desk, "last", rig.clock.now + 0.01)
    result = rig.port.act(sent)
    assert _refused(result, ErrorCode.GATE_PENDING_USER, "takeover")
    assert rig.physical.calls == []
    assert rig.clock.pauses == []


def test_an_ungated_act_still_waits_the_person_out() -> None:
    rig, _keys = _rig(semantic=Executor(ok("click")), desk=Desk(last_input=0.0))
    rig.world.fresh = [observed([*rig.world.last.snapshot.elements])]  # type: ignore[union-attr]
    assert rig.port.act(_send("R1")).delivery is Delivery.DELIVERED_VERIFIED
    assert rig.clock.now >= IDLE_S
    assert rig.world.looks == 1


# ---- SA-13: a stop before any activating input is not delivered ----------------------------------


def _killed_on(read: int) -> Callable[[], str | None]:
    """The switch reads `killed` from its `read`-th read on (1-based)."""
    reads: list[int] = []

    def interrupted() -> str | None:
        reads.append(1)
        return "killed" if len(reads) >= read else None

    return interrupted


@pytest.mark.parametrize("read", [1, 2], ids=["at_the_call", "at_the_last_idle_check"])
def test_a_kill_before_any_input_is_not_delivered(read: int) -> None:
    sent = _send()
    rig, _keys = _armed_rig(sent, GO, semantic=Executor(ok("click")), interrupted=_killed_on(read))
    result = rig.port.act(sent)
    assert _refused(result, ErrorCode.GATE_BLOCKED, INTERRUPTED_BEFORE_SEND)
    assert _nothing_executed(rig)


def test_a_lost_monitor_before_any_input_is_not_delivered() -> None:
    sent = _send()
    desk = Desk()
    desk.lost = True
    rig, _keys = _armed_rig(sent, GO, semantic=Executor(ok("click")), desk=desk)
    result = rig.port.act(sent)
    assert _refused(result, ErrorCode.GATE_BLOCKED, INTERRUPTED_BEFORE_SEND)
    assert _nothing_executed(rig)


class _CoveredWorld(World):
    def read_secure(self, element: Element) -> bool | None:  # noqa: ARG002 - the port shape
        raise WindowCovered("minimised")


class _BrokenWorld(World):
    def read_secure(self, element: Element) -> bool | None:  # noqa: ARG002 - the port shape
        raise RuntimeError("boom")


def test_a_covered_window_before_any_input_is_not_delivered() -> None:
    sent = _enter()
    rig, _keys = _armed_rig(sent, FIELD, physical=Executor(ok("press")), world=_CoveredWorld())
    result = rig.port.act(sent)
    assert _refused(result, ErrorCode.ELEMENT_NOT_ACTIONABLE, COVERED_BEFORE_SEND)
    assert _nothing_executed(rig)


def test_an_error_before_any_input_is_not_delivered() -> None:
    sent = _enter()
    rig, _keys = _armed_rig(sent, FIELD, physical=Executor(ok("press")), world=_BrokenWorld())
    result = rig.port.act(sent)
    assert _refused(result, ErrorCode.VERIFY_FAILED, "port_error")
    assert _nothing_executed(rig)


def test_an_error_inside_the_executor_stays_uncertain() -> None:
    sent = _send()
    rig, _keys = _armed_rig(sent, GO, semantic=Executor(RuntimeError("mid-call")))
    result = rig.port.act(sent)
    assert result.delivery is Delivery.DELIVERY_UNCERTAIN


def test_a_kill_inside_the_executor_still_raises() -> None:
    sent = _send()
    rig, _keys = _armed_rig(sent, GO, semantic=Executor(PortInterrupted("killed")))
    with pytest.raises(PortInterrupted):
        rig.port.act(sent)


def test_an_ungated_kill_before_any_input_still_raises() -> None:
    rig, _keys = _rig(semantic=Executor(ok("click")), interrupted=lambda: "killed")
    with pytest.raises(PortInterrupted):
        rig.port.act(_send("R1"))


def test_an_ungated_covered_window_still_raises() -> None:
    rig, _keys = _rig(physical=Executor(ok("press")), world=_CoveredWorld())
    with pytest.raises(WindowCovered):
        rig.port.act(dataclasses.replace(_enter(), risk="R1"))
