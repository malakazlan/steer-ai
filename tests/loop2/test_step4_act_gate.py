"""4c.4c2d (packet v2-step4c4c2 O32; [V2.141] SA-01, SA-13; [V2.147]): the runner over the act
port's second layer. The fake act takes the key the runner's real ledger adapter armed
(`step4_fakes.Gate.full`), as `ActPort` does; a gated act that comes back not delivered before
any activating input releases its record, and the task ends as the stop would have ended it."""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import NoReturn

import pytest

from steerai.action.dispositions import ActionResult, Delivery
from steerai.errors import ErrorCode, SteerError
from steerai.loop2 import runner
from steerai.loop2.act_port import ActPort
from steerai.loop2.consent import InputClass
from steerai.loop2.gate_key import (
    COVERED_BEFORE_SEND,
    ERROR_BEFORE_SEND,
    GATE_UNBOUND,
    INTERRUPTED_BEFORE_SEND,
)
from steerai.loop2.gate_ledger import GateRecordLedger
from steerai.loop2.live_world import act_checked
from steerai.loop2.loop import ActResult, Dispatch, PortInterrupted, Ports, TaskOutcome
from steerai.loop2.record import V2Record
from steerai.loop2.wal import V2Ledger, WalError
from steerai.world.effects import Observed
from tests.loop2.step4_fakes import Gate, r2_spy
from tests.loop2.test_act_port import Desk as PortDesk
from tests.loop2.test_act_port import Executor as PortExecutor
from tests.loop2.test_act_port import World as PortReads
from tests.loop2.test_act_port import ok as port_ok
from tests.loop2.test_step3_commit_r1 import MESSAGE
from tests.loop2.test_step4_gate_refusals import _inner
from tests.loop2.test_step4_send_ask import (
    _closed,
    _enter,
    _restart,
    _results,
    _s4,
    _sends,
    _task,
)
from tests.loop2.world_fakes import World

pytestmark = pytest.mark.usefixtures("r2_spy")
_ = r2_spy  # the fixture, imported for `usefixtures`


def _not_sent(detail: str, code: ErrorCode) -> ActionResult:
    return ActionResult("press", Delivery.NOT_DELIVERED, code=code, evidence={"detail": detail})


def _go(gate: Gate, *, latch: str | None = None) -> TaskOutcome:
    """The run; `latch` is the switch's token from the gated act on (a stop that arrived while
    the act was being prepared)."""
    ports = gate.full()
    act, interrupted = ports.act, ports.interrupted
    latched: list[str] = []

    def acted(sent: Dispatch) -> ActResult:
        result = act(sent)
        if latch is not None and sent.risk in ("R2", "R3"):
            latched.append(latch)
        return result

    def switch() -> str | None:
        return latched[0] if latched else interrupted()

    return runner.run_task(_task(), dataclasses.replace(ports, act=acted, interrupted=switch))


def _released(gate: Gate, root: Path) -> None:
    gate.ledger.inner.close()
    assert _closed(root) == ["not_delivered"]
    assert isinstance(_restart(root), V2Ledger)


# ---- O32: the key the runner's adapter arms ------------------------------------------------------


def test_the_runners_send_takes_the_armed_key_and_it_is_gone_after(tmp_path: Path) -> None:
    gate = _enter(tmp_path)
    outcome = runner.run_task(_task(), gate.full())
    assert (outcome.status, outcome.reason) == ("blocked", "send_not_confirmed")
    assert _sends(gate.world) == ["press"]
    sent = next(d for d in gate.world.dispatched if d.risk == "R2")
    assert gate.full().act(sent).action.evidence["detail"] == GATE_UNBOUND
    assert _sends(gate.world) == ["press"]


@pytest.mark.usefixtures("injects_fault")
def test_an_adapter_that_never_arms_sends_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[V2.158] (4) AG-05: the adapter armed (it called `arm`) but the port found no key: a
    wiring fault, never a world refusal. Nothing reaches the world, the record is released,
    and the task ends stopped/gate_internal with no second ask."""
    monkeypatch.setattr("steerai.loop2.gate_key.GateKeys.arm", lambda _self, _record, **_kw: None)
    gate = _enter(tmp_path, answers=["yes", "yes"])
    outcome = runner.run_task(_task(), gate.full())
    assert _sends(gate.world) == []
    assert (outcome.status, outcome.reason) == ("stopped", "gate_internal")
    assert _s4(outcome).gate_internal == 1
    assert dict(_s4(outcome).port_details) == {GATE_UNBOUND: 1}
    assert len(gate.asks) == 1
    _released(gate, tmp_path)


# ---- SA-01: input since the answer, seen by the port -----------------------------------------


@pytest.mark.parametrize("who", ["takeover", "other_steer_input"])
def test_input_seen_by_the_port_ends_with_its_class_and_releases(tmp_path: Path, who: str) -> None:
    gate = _enter(tmp_path)
    gate.world.results = _results(_not_sent(who, ErrorCode.GATE_PENDING_USER))
    outcome = _go(gate)
    assert (outcome.status, outcome.reason) == ("stopped", who)
    assert _s4(outcome).send_outcome == "not_dispatched"
    _released(gate, tmp_path)


# ---- SA-13: a stop before any activating input releases the record ---------------------------


def test_a_kill_before_the_send_ends_killed_and_releases(tmp_path: Path) -> None:
    gate = _enter(tmp_path)
    gate.world.results = _results(_not_sent(INTERRUPTED_BEFORE_SEND, ErrorCode.GATE_BLOCKED))
    outcome = _go(gate, latch="killed")
    assert (outcome.status, outcome.reason) == ("stopped", "killed")
    assert _s4(outcome).send_outcome == "not_dispatched"
    _released(gate, tmp_path)


def test_an_unlatched_stop_before_the_send_ends_as_the_port_stop_and_releases(
    tmp_path: Path,
) -> None:
    gate = _enter(tmp_path)
    gate.world.results = _results(_not_sent(INTERRUPTED_BEFORE_SEND, ErrorCode.GATE_BLOCKED))
    outcome = _go(gate)
    assert (outcome.status, outcome.reason) == ("stopped", "port_interrupted_unlatched")
    _released(gate, tmp_path)


def test_a_covered_window_before_the_send_ends_window_covered_and_releases(
    tmp_path: Path,
) -> None:
    gate = _enter(tmp_path)
    gate.world.results = _results(_not_sent(COVERED_BEFORE_SEND, ErrorCode.ELEMENT_NOT_ACTIONABLE))
    outcome = _go(gate)
    assert (outcome.status, outcome.reason) == ("stopped", "window_covered")
    _released(gate, tmp_path)


def test_a_port_error_before_the_send_is_a_world_refusal_and_releases(tmp_path: Path) -> None:
    gate = _enter(tmp_path)
    gate.world.results = _results(_not_sent("port_error", ErrorCode.VERIFY_FAILED))
    outcome = _go(gate)
    assert dict(outcome.refusals) == {"not_delivered": 1}
    assert outcome.reason != "send_unverified"
    _released(gate, tmp_path)


# ---- [V2.154] (1), AG-16: the key is disarmed whatever the close or the settle did ----------


def _wal_error(*_args: object, **_kwargs: object) -> NoReturn:
    raise WalError("wal_unavailable", "the disk is gone")


def test_a_failed_close_then_a_failed_settle_leave_no_key_armed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The delivered send's effect close fails (and a settle would fail): the record stays open,
    and still nothing can act under it. [V2.205] (DW-05): no settle is tried behind the refused
    close, so none is counted failed."""
    gate = _enter(tmp_path)
    monkeypatch.setattr(gate.ledger, "close_record", _wal_error)
    monkeypatch.setattr(gate.ledger, "settle_on_kill", _wal_error)
    outcome = runner.run_task(_task(), gate.full())
    assert (outcome.status, outcome.reason) == ("blocked", "wal_unavailable")
    assert _s4(outcome).settle_failed == 0
    assert gate.armed.armed is False


def test_a_raise_before_the_call_with_a_failed_settle_leaves_no_key_armed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The last check raises after the acting mark (the key armed, not taken) and the settle
    fails: an untaken key would let a later R2 act through."""
    gate = _enter(tmp_path, inputs=[None, PortInterrupted("killed", sent=False)])
    monkeypatch.setattr(gate.ledger, "settle_on_kill", _wal_error)
    runner.run_task(_task(), gate.full())
    assert _sends(gate.world) == []
    assert gate.armed.armed is False


# ---- [V2.158] (7) AG-14: a key already armed when a pass arms -----------------------------------


@pytest.mark.usefixtures("injects_fault")
def test_a_key_already_armed_ends_the_pass_gate_internal(tmp_path: Path) -> None:
    gate = _enter(tmp_path)
    gate.armed.arm(_stale_record(), checked_at=0.0)
    outcome = runner.run_task(_task(), gate.full())
    assert (outcome.status, outcome.reason) == ("stopped", "gate_internal")
    assert _s4(outcome).gate_internal == 1
    assert _sends(gate.world) == []
    _released(gate, tmp_path)
    assert gate.armed.armed is False


def _stale_record() -> V2Record:
    return V2Record(
        action_key="stale",
        subgoal="s0",
        decision_id="0" * 12,
        verb="press",
        role="Edit",
        phase="acting",
        before=_inner().snapshot,
        kind="commit",
        digest=None,
    )


# ---- [V2.158] (6) AG-08: a kill or a takeover is never relabelled by a ledger failure -----------


@pytest.mark.parametrize(
    ("detail", "latch", "end"),
    [
        (INTERRUPTED_BEFORE_SEND, "killed", ("stopped", "killed")),
        ("takeover", None, ("stopped", "takeover")),
    ],
    ids=["kill_then_close_fails", "takeover_then_close_fails"],
)
def test_a_stop_before_the_send_keeps_its_class_when_the_close_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    detail: str,
    latch: str | None,
    end: tuple[str, str],
) -> None:
    gate = _enter(tmp_path)
    code = ErrorCode.GATE_BLOCKED if latch else ErrorCode.GATE_PENDING_USER
    gate.world.results = _results(_not_sent(detail, code))
    monkeypatch.setattr(gate.ledger, "close_record", _wal_error)
    outcome = _go(gate, latch=latch)
    assert (outcome.status, outcome.reason) == end
    assert _s4(outcome).ledger_errors == 1


def test_a_kill_at_the_retrys_check_keeps_its_class_when_the_close_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first call sent nothing (a retry code); the kill is seen at the retry's last check
    (the gate ends `killed`); then the close fails: still `killed`."""
    gate = _enter(tmp_path)
    left = _not_sent("target_gone", ErrorCode.ELEMENT_NOT_FOUND)
    gate.world.results = _results(left)
    monkeypatch.setattr(gate.ledger, "close_record", _wal_error)
    outcome = _go(gate, latch="killed")
    assert _sends(gate.world) == ["press"]
    assert (outcome.status, outcome.reason) == ("stopped", "killed")
    assert _s4(outcome).ledger_errors == 1


# ---- [V2.158] (7) AG-18: the port's hidden details are counted -----------------------------------


@pytest.mark.parametrize(
    ("detail", "code"),
    [
        (INTERRUPTED_BEFORE_SEND, ErrorCode.GATE_BLOCKED),
        (COVERED_BEFORE_SEND, ErrorCode.ELEMENT_NOT_ACTIONABLE),
        (ERROR_BEFORE_SEND, ErrorCode.VERIFY_FAILED),
    ],
)
def test_the_ports_hidden_details_are_counted(tmp_path: Path, detail: str, code: ErrorCode) -> None:
    gate = _enter(tmp_path)
    gate.world.results = _results(_not_sent(detail, code))
    outcome = _go(gate)
    assert dict(_s4(outcome).port_details) == {detail: 1}


# ---- [V2.158] AG-09: a real act port under a gated pass ----------------------------------------


class _PortWorld(PortReads):
    """The act port's reads over the runner's fake world: its last observation (None for the
    first `gone` gated reads, a target not found yet)."""

    def __init__(self, world: World, gone: int = 0) -> None:
        super().__init__()
        self._world = world
        self._gone = gone

    @property
    def last(self) -> Observed | None:
        if self._gone:
            self._gone -= 1
            return None
        return self._world.read_log[-1] if self._world.read_log else self._world.screen

    @last.setter
    def last(self, value: Observed | None) -> None:
        """The base class sets it once; the runner's world is the source."""


def _real_port(gate: Gate, press: PortExecutor, *, gone: int = 0, killed: bool = False) -> Ports:
    """The gate's ports with every R2 or R3 act sent through a real `ActPort` holding the
    same key object the step 4 ports arm."""
    ports = gate.full()
    world = gate.world
    desk = PortDesk(focus=MESSAGE.runtime_id, last_input=-100.0)
    desk.root = world.screen.snapshot.hwnd
    press.desk = desk
    port = ActPort(
        world=_PortWorld(world, gone),
        semantic=PortExecutor(),
        physical=press,
        desk=desk,
        interrupted=(lambda: "killed") if killed else ports.interrupted,
        clock=lambda: world.now,
        wall_left=lambda: 600.0,
        pause=lambda _s: None,
        keys=gate.armed,
    )
    base_act = ports.act

    def act(sent: Dispatch) -> ActResult:
        if sent.risk in ("R2", "R3"):
            world.dispatched.append(sent)
            return port.act(sent)
        return base_act(sent)

    return dataclasses.replace(ports, act=act)


def test_a_real_port_sends_once_after_a_resolve_failure_and_the_gates_retry(
    tmp_path: Path,
) -> None:
    gate = _enter(tmp_path)
    press = PortExecutor(port_ok("press"))
    outcome = runner.run_task(_task(), _real_port(gate, press, gone=1))
    assert [c[0].chord for c in press.calls] == ["enter"]
    assert _sends(gate.world) == ["press", "press"]  # the first call resolved nothing
    assert (outcome.status, outcome.reason) == ("blocked", "send_not_confirmed")
    gate.ledger.inner.close()
    assert _closed(tmp_path) == ["delivered"]


def test_a_real_port_killed_before_the_send_releases_the_record(tmp_path: Path) -> None:
    gate = _enter(tmp_path)
    press = PortExecutor(port_ok("press"))
    ports = _real_port(gate, press, killed=True)
    switch = ports.interrupted
    calls: list[int] = []

    def latched() -> str | None:  # the switch latches once the gated act was called
        return "killed" if calls else switch()

    act = ports.act

    def acted(sent: Dispatch) -> ActResult:
        if sent.risk == "R2":
            calls.append(1)
        return act(sent)

    outcome = runner.run_task(_task(), dataclasses.replace(ports, act=acted, interrupted=latched))
    assert press.calls == []
    assert (outcome.status, outcome.reason) == ("stopped", "killed")
    assert dict(_s4(outcome).port_details) == {INTERRUPTED_BEFORE_SEND: 1}
    _released(gate, tmp_path)


def test_a_window_change_before_the_port_releases_the_record(tmp_path: Path) -> None:
    """R23, packet 4c.5 A7: the live pre-port check (`act_checked`) sees the window replaced
    between the gate's last check and the act: nothing reaches the act port, the gated act
    comes back not delivered (`error_before_send`), the record is released and the next start
    is accepted; the next read sees the change and ends the task as a window change ends any
    task (`stopped/port_app_crashed`, the read's taxonomy code)."""
    gate = _enter(tmp_path)
    ports = gate.full()
    base_act, base_observe = ports.act, ports.observe
    changed: list[bool] = []

    def checks() -> None:
        changed.append(True)
        raise SteerError(ErrorCode.APP_CRASHED, "window_changed")

    def act(sent: Dispatch) -> ActResult:
        if sent.risk in ("R2", "R3"):
            return act_checked(base_act, sent, checks=checks, keys=gate.armed)
        return base_act(sent)

    def observe() -> Observed:
        if changed:  # the live poll read checks the same identity (`LiveWorld._same_window`)
            raise SteerError(ErrorCode.APP_CRASHED, "window_changed")
        return base_observe()

    outcome = runner.run_task(_task(), dataclasses.replace(ports, act=act, observe=observe))
    assert _sends(gate.world) == []
    assert changed
    assert dict(_s4(outcome).port_details) == {ERROR_BEFORE_SEND: len(changed)}
    assert _s4(outcome).send_outcome == "not_dispatched"
    assert (outcome.status, outcome.reason) == ("stopped", "port_app_crashed")  # as any read
    _released(gate, tmp_path)


# ---- the tester's F7 (#549): the check instant is read before the monitor -----------------


def test_input_after_the_gates_check_refuses_a_real_port_send(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[V2.158] (1): the key carries the instant the runner's gate check began, on the act
    port's clock (read before the monitor); input stamped after it refuses the real port's
    send, nothing reaches the executor, and the task ends with the input's class."""
    checked: list[float] = []
    real = GateRecordLedger.note_input_checked

    def noted(self: GateRecordLedger, at: float) -> None:
        checked.append(at)
        real(self, at)

    monkeypatch.setattr(GateRecordLedger, "note_input_checked", noted)
    gate = _enter(tmp_path)
    monkeypatch.setattr(PortDesk, "last_input", lambda _self: gate.world.now + 0.5)
    press = PortExecutor(port_ok("press"))
    outcome = runner.run_task(_task(), _real_port(gate, press))
    assert checked
    assert press.calls == []
    assert (outcome.status, outcome.reason) == ("stopped", "takeover")
    _released(gate, tmp_path)


def test_input_during_the_gates_own_input_read_refuses_a_real_port_send(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gate's input read takes 0.2 s and the person's key lands 0.1 s into it: the
    instant is the read's start, so that key is after it (an instant read after the monitor
    would let it through)."""
    gate = _enter(tmp_path)
    stamps: list[float] = []
    read = Gate._input

    def slow_read(self: Gate) -> InputClass | None:
        stamps.append(self.world.now + 0.1)
        self.world.now += 0.2
        return read(self)

    monkeypatch.setattr(Gate, "_input", slow_read)
    # the key lands during the gate's LAST input read ([V2.210] (2) added one before the raise;
    # the monitor's count since the close is cumulative, so earlier reads would see it there)
    monkeypatch.setattr(PortDesk, "last_input", lambda _self: stamps[-1])
    press = PortExecutor(port_ok("press"))
    outcome = runner.run_task(_task(), _real_port(gate, press))
    assert press.calls == []
    assert (outcome.status, outcome.reason) == ("stopped", "takeover")
    _released(gate, tmp_path)


# ---- the tester (#549): a failed effect close is counted ----------------------------------------


def test_a_failed_effect_close_counts_a_ledger_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = _enter(tmp_path)
    monkeypatch.setattr(gate.ledger, "close_record", _wal_error)
    outcome = runner.run_task(_task(), gate.full())
    assert (outcome.status, outcome.reason) == ("blocked", "wal_unavailable")
    assert _s4(outcome).ledger_errors == 1


@pytest.mark.parametrize(
    ("detail", "code"),
    [
        (COVERED_BEFORE_SEND, ErrorCode.ELEMENT_NOT_ACTIONABLE),
        (INTERRUPTED_BEFORE_SEND, ErrorCode.GATE_BLOCKED),
    ],
    ids=["covered", "unlatched_stop"],
)
def test_a_ledger_failure_on_a_pass_stopped_before_the_send_is_wal_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, detail: str, code: ErrorCode
) -> None:
    """[V2.168] (6) CB-09: only a kill or a takeover keeps its class when the close fails."""
    gate = _enter(tmp_path)
    gate.world.results = _results(_not_sent(detail, code))
    monkeypatch.setattr(gate.ledger, "close_record", _wal_error)
    outcome = _go(gate)
    assert (outcome.status, outcome.reason) == ("blocked", "wal_unavailable")
    assert _s4(outcome).ledger_errors == 1
