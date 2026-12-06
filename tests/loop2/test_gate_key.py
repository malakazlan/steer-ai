"""4c.4c2d (packet v2-step4c4c2 O32, A6; [V2.135] Q13): the act port's second layer. The gate
adapter arms a one-shot key bound to the acting record's action key; the act port takes it on
the act call. Without it, with another key, once taken, or once the record left `acting`, an R2
or R3 act is refused before any input. The one exception is the gate's own retry: one more take
only after a first call that provably sent nothing ([V2.92] W3, `consent.retry_allowed`)."""

from __future__ import annotations

import dataclasses

import pytest

from steerai.action.dispositions import ActionResult, Delivery, Step
from steerai.errors import ErrorCode
from steerai.loop2.consent import RETRY_CODES, retry_allowed
from steerai.loop2.decision import ActionDoc
from steerai.loop2.gate_key import GateKeys
from steerai.loop2.loop import ArmKeyPort, Dispatch, Step4Ports
from steerai.loop2.record import V2Record
from steerai.world.elements import Element
from tests.loop2.world_fakes import GO, PAGE, act, observed

SEND = GO


def _key_of(action: ActionDoc, target: Element) -> str:
    if not target.name:
        raise ValueError("an action key needs a named target")
    return f"{action.verb}:{target.role}:{target.name}"


def _sent(target: Element = SEND, verb: str = "click") -> Dispatch:
    return Dispatch(
        action=act(verb, target=target.id),
        runtime_id=target.runtime_id,
        role=target.role,
        name=target.name,
        risk="R2",
        provenance=None,
    )


def _record(key: str = "click:Button:Go", phase: str = "acting") -> V2Record:
    return V2Record(
        action_key=key,
        subgoal="s1",
        decision_id="0123456789ab",
        verb="click",
        role="Button",
        phase=phase,  # type: ignore[arg-type]  # a str: the tests drive the phase check
        before=observed(PAGE).snapshot,
        kind="commit",
        digest=None,
    )


def _armed(record: V2Record | None = None) -> GateKeys:
    keys = GateKeys(_key_of)
    keys.arm(_record() if record is None else record, checked_at=CHECKED)
    return keys


CHECKED = 5.0
"""The instant of the gate's last input check, on the act port's clock."""

LEFT = ActionResult("click", Delivery.NOT_DELIVERED, code=ErrorCode.ELEMENT_NOT_FOUND)
"""Nothing sent, a retry code, no step tried: the gate's retry follows."""


def test_an_unarmed_key_refuses() -> None:
    assert GateKeys(_key_of).take(_sent(), SEND) is False


def test_an_armed_key_is_taken_once() -> None:
    keys = _armed()
    assert keys.take(_sent(), SEND) is True
    assert keys.take(_sent(), SEND) is False


def test_a_key_for_another_action_key_refuses_and_is_spent() -> None:
    """Fail closed: a take with another key spends the key, so the right act after it is
    refused too."""
    keys = _armed(_record(key="click:Button:Other"))
    assert keys.take(_sent(), SEND) is False
    assert keys.take(_sent(), SEND) is False


def test_an_unkeyable_target_refuses() -> None:
    keys = _armed()
    unnamed = dataclasses.replace(SEND, name="")
    assert keys.take(_sent(unnamed), unnamed) is False


def test_only_an_acting_record_arms() -> None:
    keys = GateKeys(_key_of)
    with pytest.raises(ValueError, match="acting"):
        keys.arm(_record(phase="written"), checked_at=CHECKED)
    assert keys.take(_sent(), SEND) is False


def test_a_disarmed_key_refuses() -> None:
    keys = _armed()
    keys.disarm()
    assert keys.take(_sent(), SEND) is False


def test_the_gates_retry_takes_the_key_once_more_after_nothing_was_sent() -> None:
    keys = _armed()
    assert keys.take(_sent(), SEND) is True
    keys.returned(LEFT)
    assert keys.take(_sent(), SEND) is True
    keys.returned(LEFT)
    assert keys.take(_sent(), SEND) is False  # one retry only, as the gate's


@pytest.mark.parametrize(
    "first",
    [
        ActionResult("click", Delivery.DELIVERED_VERIFIED),
        ActionResult("click", Delivery.DELIVERED_UNVERIFIED, code=ErrorCode.ELEMENT_NOT_FOUND),
        ActionResult("click", Delivery.DELIVERY_UNCERTAIN, code=ErrorCode.ELEMENT_NOT_FOUND),
        ActionResult("click", Delivery.NOT_DELIVERED, code=ErrorCode.GATE_BLOCKED),
        ActionResult(
            "click",
            Delivery.NOT_DELIVERED,
            code=ErrorCode.ELEMENT_NOT_FOUND,
            steps=[Step("invoke", "semantic", "failed")],
        ),
    ],
    ids=["delivered", "unverified", "uncertain", "other_code", "step_tried"],
)
def test_no_retry_after_a_call_that_may_have_sent_or_is_not_the_gates_retry(
    first: ActionResult,
) -> None:
    keys = _armed()
    assert keys.take(_sent(), SEND) is True
    keys.returned(first)
    assert keys.take(_sent(), SEND) is False


def test_a_call_that_returned_nothing_leaves_the_key_spent() -> None:
    """A take whose act raised never reports back: no retry."""
    keys = _armed()
    assert keys.take(_sent(), SEND) is True
    assert keys.take(_sent(), SEND) is False


def test_a_result_reported_without_a_take_allows_nothing() -> None:
    keys = _armed()
    keys.returned(LEFT)  # a call refused before it took the key
    assert keys.take(_sent(), SEND) is True
    keys.returned(ActionResult("click", Delivery.DELIVERED_VERIFIED))
    assert keys.take(_sent(), SEND) is False


def test_arming_after_a_disarm_binds_the_new_record_only() -> None:
    keys = _armed(_record(key="click:Button:Other"))
    keys.disarm()
    keys.arm(_record(), checked_at=CHECKED)
    assert keys.take(_sent(), SEND) is True


def test_the_retry_rule_is_the_gates() -> None:
    """One rule: the key's retry is `consent.retry_allowed`, the gate's own (v1's codes)."""
    assert ErrorCode.ELEMENT_NOT_FOUND in RETRY_CODES
    assert retry_allowed(LEFT)
    assert not retry_allowed(dataclasses.replace(LEFT, code=ErrorCode.GATE_BLOCKED))


def test_the_task_key_is_the_arming_port() -> None:
    port: ArmKeyPort = GateKeys(_key_of)  # mypy checks the structure here
    assert "gate_key" in {f.name for f in dataclasses.fields(Step4Ports)}
    assert callable(port.arm)


# ---- [V2.158] (1): input since the gate's last check ------------------------------------------


def test_input_strictly_before_the_gates_check_is_not_since_it() -> None:
    assert _armed().input_after_check(CHECKED - 0.3) is False


def test_input_stamped_at_the_gates_check_refuses() -> None:
    """The lead's ruling on #549: `>=`, fail closed on tick-based stamps."""
    assert _armed().input_after_check(CHECKED) is True


def test_input_after_the_gates_check_is_since_it() -> None:
    assert _armed().input_after_check(CHECKED + 0.001) is True


def test_with_no_key_armed_any_input_counts() -> None:
    """Fail closed: no instant to compare with."""
    assert GateKeys(_key_of).input_after_check(-1e9) is True


def test_a_key_armed_with_no_check_counts_any_input() -> None:
    keys = GateKeys(_key_of)
    keys.arm(_record(), checked_at=None)
    assert keys.input_after_check(-1e9) is True


def test_an_unkeyable_take_spends_the_key() -> None:
    """Every take while armed spends the key, an unkeyable target's too (fail closed)."""
    keys = _armed()
    unnamed = dataclasses.replace(SEND, name="")
    assert keys.take(_sent(unnamed), unnamed) is False
    assert keys.take(_sent(), SEND) is False


def test_arming_while_a_key_is_armed_is_refused() -> None:
    """[V2.158] (7) AG-14: never silently replaced."""
    keys = _armed()
    with pytest.raises(ValueError, match="armed"):
        keys.arm(_record(key="click:Button:Other"), checked_at=CHECKED)
    assert keys.take(_sent(), SEND) is True  # the first key stands
