"""[V2.240], G1b wiring: the after-yes keyboard proof in the gate pass.

Order after the yes: the bracket closes on the answer; `keys_released`; the keyboard proof; the
input read immediately before the raise (after the proof returns, still counting from the
answer); the raise; the pointer-only proof just before the executor (the act port's); dispatch.
- Not sent (the target in front, the foreground unread, not sent): the consent is void and nothing
  is sent, through the SAME gate end and closed reason as input after the answer, no latch.
- Sent with no valid record: the monitor latched as lost (the monitor's side), the task ends
  stopped `monitor_lost`.
- More than `HOOK_PROOF_MAX_AGE_S` between the proof and the dispatch: refused, cause `stale`.
- `hook_unproven:<cause>` rides on the `GateEnd` only; nothing new reaches the model."""

from __future__ import annotations

import dataclasses
from typing import get_args

import pytest

from steerai.loop2 import consent
from steerai.loop2.consent import (
    HOOK_PROOF_MAX_AGE_S,
    Consents,
    GateEnd,
    GateSteps,
    HookCause,
    KeyboardProof,
    gate_pass,
)
from steerai.session.helper_monitor import KeyProof
from tests.loop2.test_invariants_consent import LEFT, REQUEST, Script, run
from tests.loop2.world_fakes import GOAL

NOT_SENT = ["target_in_front", "foreground_unread", "not_sent"]


def test_the_proofs_tokens_are_the_monitors() -> None:
    assert get_args(KeyboardProof) == get_args(KeyProof)
    assert set(get_args(HookCause)) == {"no_record", "stale", *NOT_SENT}


def test_the_order_after_the_yes() -> None:
    """[V2.240] (1): keys released, the proof, the input read right before the raise, the
    raise, the recheck; the dispatch last."""
    script = Script()
    end = run(script)
    assert end.kind == "dispatched"
    after = script.events[script.events.index("ask") + 1 :]
    assert after[:5] == ["keys_up", "keyboard_proof", "input_check", "raise_window", "after_yes"]
    assert after[-1] == "dispatch"


def test_with_no_raise_the_proof_still_follows_keys_released() -> None:
    script = Script(foreground_at_ask=False)
    run(script)
    after = script.events[script.events.index("ask") + 1 :]
    assert after[:3] == ["keys_up", "keyboard_proof", "after_yes"]


def test_keys_held_sends_no_proof() -> None:
    script = Script(keys_up=False)
    end = run(script)
    assert end.token == "keys_held"  # noqa: S105 - a refusal token
    assert "keyboard_proof" not in script.events


def test_a_refused_answer_sends_no_proof() -> None:
    script = Script(answer=lambda _ask: "no")
    run(script)
    assert "keyboard_proof" not in script.events


@pytest.mark.parametrize("proof", NOT_SENT)
def test_a_proof_never_sent_ends_as_input_after_the_answer_does(proof: str) -> None:
    """[V2.240] (2), (3) (ii): not proven, refused, the consent void; the same gate end and
    closed reason as input after the answer (`takeover`, stopped); nothing written or sent."""
    script = Script(proof=proof)
    consents = Consents()
    end = run(script, consents=consents)
    assert end == GateEnd("ended", "takeover", "stopped", hook_unproven=proof)  # type: ignore[arg-type]
    assert "raise_window" not in script.events
    assert "write_ahead" not in script.events
    assert script.dispatched == []
    assert consents._granted == {}, "the consent is void"
    took_input = Script(inputs=["takeover"])
    as_input = run(took_input)
    assert dataclasses.replace(end, hook_unproven=None) == as_input


def test_a_proof_never_sent_keeps_a_real_input_class() -> None:
    """A takeover is never relabelled: other Steer input after the answer keeps its class."""
    script = Script(proof="target_in_front", inputs=["other_steer_input"])
    end = run(script)
    assert (end.token, end.hook_unproven) == ("other_steer_input", "target_in_front")


def test_a_key_up_sent_with_no_valid_record_ends_monitor_lost() -> None:
    """[V2.240] (3) (i): the monitor latched itself; the task ends stopped `monitor_lost`."""
    script = Script(proof="unproven")
    end = run(script)
    assert end == GateEnd("ended", "monitor_lost", "stopped", hook_unproven="no_record")
    assert "input_check" not in script.events[script.events.index("keyboard_proof") :]
    assert script.dispatched == []


def test_an_unwired_proof_fails_closed() -> None:
    script = Script()
    script.request = REQUEST
    full = script.steps()
    kept = {f.name: getattr(full, f.name) for f in dataclasses.fields(full)}
    del kept["prove_keyboard"]
    steps = GateSteps(**kept)
    end = gate_pass(REQUEST, steps, Consents(), task_id="t", goal=GOAL)
    assert (end.token, end.hook_unproven) == ("takeover", "not_sent")
    assert script.dispatched == []


# ---- the proof's maximum age -------------------------------------------------------------------


def test_the_maximum_age_is_unset_before_the_session() -> None:
    """Pre-session None: the act port's `_proven_just_now` has no freshness bound to take it
    from; the refusal path is built and tested with an injected value below."""
    assert HOOK_PROOF_MAX_AGE_S is None
    script = Script(clock=[0.0, 1e9])
    assert run(script).kind == "dispatched"


@pytest.mark.parametrize(("at_dispatch", "dispatched"), [(10.5, True), (10.5001, False)])
def test_a_proof_older_than_the_bound_refuses_stale(
    monkeypatch: pytest.MonkeyPatch, at_dispatch: float, dispatched: bool
) -> None:
    monkeypatch.setattr(consent, "HOOK_PROOF_MAX_AGE_S", 0.5)
    script = Script(clock=[10.0, at_dispatch])
    end = run(script)
    if dispatched:
        assert end.kind == "dispatched"
        return
    assert end == GateEnd("ended", "takeover", "stopped", hook_unproven="stale")
    assert script.dispatched == []
    assert script.events[-1] == "void", "the record was written: voided in-process"


def test_the_retry_is_bounded_by_the_same_age(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(consent, "HOOK_PROOF_MAX_AGE_S", 0.5)
    script = Script(clock=[10.0, 10.1, 10.9], results=[LEFT])
    end = run(script)
    assert (end.token, end.hook_unproven) == ("takeover", "stale")
    assert len(script.dispatched) == 1
    assert end.result == LEFT
