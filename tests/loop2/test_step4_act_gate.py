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
from steerai.errors import ErrorCode
from steerai.loop2 import runner
from steerai.loop2.gate_key import (
    COVERED_BEFORE_SEND,
    GATE_UNBOUND,
    INTERRUPTED_BEFORE_SEND,
)
from steerai.loop2.loop import ActResult, Dispatch, PortInterrupted, TaskOutcome
from steerai.loop2.wal import V2Ledger, WalError
from tests.loop2.step4_fakes import Gate, r2_spy
from tests.loop2.test_step4_send_ask import (
    _closed,
    _enter,
    _restart,
    _results,
    _s4,
    _sends,
    _task,
)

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
    assert (outcome.status, outcome.reason) == ("blocked", "send_unverified")
    assert _sends(gate.world) == ["press"]
    sent = next(d for d in gate.world.dispatched if d.risk == "R2")
    assert gate.full().act(sent).action.evidence["detail"] == GATE_UNBOUND
    assert _sends(gate.world) == ["press"]


def test_an_adapter_that_never_arms_sends_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the arming taken out, the second layer refuses the send before it reaches the
    world; the record is released (nothing was sent)."""
    monkeypatch.setattr("steerai.loop2.gate_key.GateKeys.arm", lambda _self, _record, **_kw: None)
    gate = _enter(tmp_path)
    outcome = runner.run_task(_task(), gate.full())
    assert _sends(gate.world) == []
    assert dict(outcome.refusals) == {"not_delivered": 1}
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
    """The delivered send's effect close fails, then the settle fails: the record stays open,
    and still nothing can act under it."""
    gate = _enter(tmp_path)
    monkeypatch.setattr(gate.ledger, "close_record", _wal_error)
    monkeypatch.setattr(gate.ledger, "settle_on_kill", _wal_error)
    outcome = runner.run_task(_task(), gate.full())
    assert (outcome.status, outcome.reason) == ("blocked", "wal_unavailable")
    assert _s4(outcome).settle_failed == 1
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
