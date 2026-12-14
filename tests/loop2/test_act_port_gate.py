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

from steerai.action.dispositions import ALREADY_IN_STATE, ActionResult, Delivery, Step
from steerai.errors import ErrorCode
from steerai.loop2.act_port import ActPort
from steerai.loop2.decision import ActionDoc
from steerai.loop2.gate_key import (
    COVERED_BEFORE_SEND,
    ERROR_BEFORE_SEND,
    GATE_UNBOUND,
    INTERRUPTED_BEFORE_SEND,
    GateKeys,
)
from steerai.loop2.loop import Dispatch, PortInterrupted, WindowCovered
from steerai.loop2.record import V2Record
from steerai.orchestrator.loop import IDLE_S
from steerai.world.effects import Observed
from steerai.world.elements import Element
from tests.loop2.test_act_port import (
    COMBO,
    NO_INVOKE,
    ROW,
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
    assert rig.desk.pointer_proofs == 0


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


# ---- [V2.158] (2) AG-02, (3) AG-03: the fallback ---------------------------------------------


def test_a_kill_on_the_gated_fallbacks_boundary_is_before_send() -> None:
    """The semantic refusal for no Invoke tried nothing: a stop after it is still before any
    activating input, so not delivered (the record is released), never a raise."""
    latched: list[str] = []
    sent = _send()
    rig, _keys = _armed_rig(
        sent,
        GO,
        semantic=Executor(NO_INVOKE),
        physical=Executor(ok("click")),
        interrupted=lambda: latched[0] if latched else None,
    )
    rig.semantic.during = lambda: latched.append("killed")
    result = rig.port.act(sent)
    assert _refused(result, ErrorCode.GATE_BLOCKED, INTERRUPTED_BEFORE_SEND)
    assert rig.physical.calls == []


def test_the_hooks_are_proven_again_right_before_the_gated_fallback_click() -> None:
    sent = _send()
    rig, _keys = _armed_rig(sent, GO, semantic=Executor(NO_INVOKE), physical=Executor(ok("click")))
    rig.semantic.during = lambda: setattr(rig.desk, "lost", True)
    result = rig.port.act(sent)
    assert _refused(result, ErrorCode.GATE_BLOCKED, INTERRUPTED_BEFORE_SEND)
    assert rig.physical.calls == []
    assert (rig.desk.proofs, rig.desk.pointer_proofs) == (0, 2)


def test_a_gated_fallback_click_goes_after_both_proofs() -> None:
    sent = _send()
    rig, _keys = _armed_rig(sent, GO, semantic=Executor(NO_INVOKE), physical=Executor(ok("click")))
    assert rig.port.act(sent).delivery is Delivery.DELIVERED_VERIFIED
    assert (rig.desk.proofs, rig.desk.pointer_proofs) == (0, 2)
    assert len(rig.physical.calls) == 1


# ---- [V2.240] (6): the gated proof before the executor is pointer-only --------------------------


def test_a_gated_act_proves_the_pointer_hook_alone_and_sends_no_key_up() -> None:
    """[V2.222] (1), [V2.240] (6): the tagged key-up moved to the gate's after-yes step; the act
    port's proof just before the executor is the pointer probe alone."""
    sent = _send()
    rig, _keys = _armed_rig(sent, GO, semantic=Executor(ok("click")))
    assert rig.port.act(sent).delivery is Delivery.DELIVERED_VERIFIED
    assert (rig.desk.proofs, rig.desk.pointer_proofs) == (0, 1)


def test_an_ungated_act_still_proves_both_hooks() -> None:
    """Step 3 unchanged: an ungated act's proof is the full probe, as on main."""
    rig, _keys = _rig(semantic=Executor(ok("click")))
    assert rig.port.act(_send("R1")).delivery is Delivery.DELIVERED_VERIFIED
    assert (rig.desk.proofs, rig.desk.pointer_proofs) == (1, 0)


# ---- [V2.158] (5) AG-07: a refusal after the started mark is uncertain ---------------------


def test_a_gated_refusal_after_an_executed_step_is_uncertain() -> None:
    """A choose that expanded its list and then was refused (the list read open or unread):
    something activating was sent, so the act is delivery uncertain with its steps."""
    expanded = ActionResult(
        "choose",
        Delivery.NOT_DELIVERED,
        steps=[
            Step("Expand", "semantic", "succeeded"),
            Step(ALREADY_IN_STATE, "semantic", "skipped"),
        ],
    )
    combo = dataclasses.replace(COMBO, caps=("collapsed",))
    world = World(observed([*PAGE, combo]))
    world.states[(combo.runtime_id, "collapsed")] = False  # the list reads open after it
    sent = _dispatch("choose", combo, risk="R2", option="Large")
    rig, _keys = _armed_rig(sent, combo, semantic=Executor(expanded), world=world)
    result = rig.port.act(sent)
    assert result.delivery is Delivery.DELIVERY_UNCERTAIN
    assert [s.label for s in result.action.steps] == ["Expand", ALREADY_IN_STATE]
    assert result.action.evidence["detail"] == "control_expanded"


# ---- [V2.158] (7) AG-12: a programming error before the first call -----------------------


def test_an_error_before_any_input_keeps_its_class_and_code() -> None:
    sent = _enter()
    rig, _keys = _armed_rig(sent, FIELD, physical=Executor(ok("press")), world=_BrokenWorld())
    result = rig.port.act(sent)
    assert _refused(result, ErrorCode.VERIFY_FAILED, ERROR_BEFORE_SEND)
    assert result.action.evidence["error"] == "RuntimeError"
    assert _nothing_executed(rig)


# ---- AG-13 and [V2.154] (4): a gated wait; one resolve ---------------------------------------


def test_a_gated_wait_is_refused_before_anything() -> None:
    sent = _dispatch("wait", None, risk="R2")
    rig, keys = _rig()
    result = rig.port.act(sent)
    assert _refused(result, ErrorCode.GATE_BLOCKED, "shape")
    assert (rig.desk.taps, rig.desk.proofs) == (0, 0)
    assert keys.armed is False


class _CountedWorld(World):
    """Counts each read of the last observation (one per resolve, here)."""

    reads_of_last = 0

    @property
    def last(self) -> Observed | None:
        self.reads_of_last += 1
        return self._last

    @last.setter
    def last(self, value: Observed | None) -> None:
        self._last = value


def test_a_gated_act_resolves_its_target_once() -> None:
    sent = _send()
    world = _CountedWorld()
    rig, _keys = _armed_rig(sent, GO, semantic=Executor(ok("click")), world=world)
    assert rig.port.act(sent).delivery is Delivery.DELIVERED_VERIFIED
    assert world.reads_of_last == 1


# ---- the tester's three (#549): the per-act take and started marks, the unkeyable take --------


def test_a_refusal_before_the_take_after_a_delivered_act_opens_no_retry() -> None:
    """The take flag is per act: an act refused `target_gone` (a retry code, no step) before
    it took the key must not report back as the taken act's retry."""
    sent = _send()
    rig, _keys = _armed_rig(sent, GO, semantic=Executor(ok("click"), ok("click")))
    assert rig.port.act(sent).delivery is Delivery.DELIVERED_VERIFIED
    gone = dataclasses.replace(sent, runtime_id=(9, 999))
    assert _refused(rig.port.act(gone), ErrorCode.ELEMENT_NOT_FOUND, "target_gone")
    assert _refused(rig.port.act(sent), ErrorCode.GATE_BLOCKED, GATE_UNBOUND)
    assert len(rig.semantic.calls) == 1


def test_the_retry_killed_before_its_own_executor_call_is_not_delivered() -> None:
    """SA-13 is per act: the retry after a first call that sent nothing, stopped before its
    own executor call, is not delivered (the record is released), not a raise."""
    sent = _send()
    rig, _keys = _armed_rig(sent, GO, semantic=Executor(LEFT, ok("click")))
    assert rig.port.act(sent).action == LEFT
    rig.desk.lost = True  # the monitor is lost before the retry's executor call
    result = rig.port.act(sent)
    assert _refused(result, ErrorCode.GATE_BLOCKED, INTERRUPTED_BEFORE_SEND)
    assert len(rig.semantic.calls) == 1


# ---- [V2.163]: a call that executed no step activated nothing -----------------------------------


def test_a_gated_expand_that_needs_a_click_is_not_delivered() -> None:
    """v1 asked for a click and tried nothing: a before-send refusal, so the record is released
    (not delivery uncertain)."""
    asks_click = nothing_sent("expand", detail="expand_by_click")
    sent = _dispatch("expand", ROW, risk="R2")
    rig, _keys = _armed_rig(
        sent, ROW, semantic=Executor(asks_click), physical=Executor(ok("click"))
    )
    result = rig.port.act(sent)
    assert _refused(result, ErrorCode.ELEMENT_NOT_ACTIONABLE, "expand_needs_click")
    assert rig.physical.calls == []


def test_a_gated_choose_skipped_with_its_list_open_is_not_delivered() -> None:
    """Skipped only (nothing executed), then the list reads open: before-send, released."""
    skipped = ActionResult(
        "choose", Delivery.NOT_DELIVERED, steps=[Step(ALREADY_IN_STATE, "semantic", "skipped")]
    )
    combo = dataclasses.replace(COMBO, caps=("collapsed",))
    world = World(observed([*PAGE, combo]))
    world.states[(combo.runtime_id, "collapsed")] = False
    sent = _dispatch("choose", combo, risk="R2", option="Large")
    rig, _keys = _armed_rig(sent, combo, semantic=Executor(skipped), world=world)
    result = rig.port.act(sent)
    assert _refused(result, ErrorCode.ELEMENT_NOT_ACTIONABLE, "control_expanded")
