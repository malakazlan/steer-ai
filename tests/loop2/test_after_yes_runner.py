"""[V2.240], G1b wiring, through the runner with the step 4 fakes.

- The runner passes the step 4 port's keyboard proof to the gate, after `keys_released`.
- A proof never sent ends the task exactly as input after the answer does: the same outcome and,
  byte for byte, the same text the model saw; nothing new reaches the model's wording.
- A key-up sent with no valid record ends the task stopped `monitor_lost`.
- The runner tells the port when each gate pass is over (the periodic probe's key-up again)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from steerai.loop2.loop import TaskOutcome
from tests.loop2.step4_fakes import Gate, r2_spy
from tests.loop2.test_step4_send_ask import _closed, _enter, _go, _sends

pytestmark = pytest.mark.usefixtures("r2_spy")
_ = r2_spy  # the fixture, imported for `usefixtures`


def _model_saw(gate: Gate) -> str:
    """Everything the controller was shown, as one string (each turn's view, in order)."""
    return json.dumps([repr(view) for view in gate.world.views])


def _ended(gate: Gate) -> tuple[TaskOutcome, str]:
    outcome = _go(gate)
    return outcome, _model_saw(gate)


def test_the_runner_proves_the_keyboard_after_keys_released(tmp_path: Path) -> None:
    gate = _enter(tmp_path)
    _go(gate)
    events = gate.world.events
    assert events.index("keys") < events.index("keyboard_proof") < events.index("raise")
    assert _sends(gate.world) == ["press"]


@pytest.mark.parametrize("proof", ["target_in_front", "foreground_unread", "not_sent"])
def test_a_proof_never_sent_ends_as_input_after_the_answer_byte_for_byte(
    tmp_path: Path, proof: str
) -> None:
    unproven, seen_unproven = _ended(_enter(tmp_path / "a", proofs=[proof]))
    as_input, seen_input = _ended(_enter(tmp_path / "b", inputs=["takeover"]))
    assert (unproven.status, unproven.reason) == (as_input.status, as_input.reason)
    assert (unproven.status, unproven.reason) == ("stopped", "takeover")
    assert seen_unproven == seen_input, "the model's text is byte-identical"
    assert "hook_unproven" not in seen_unproven
    assert _closed(tmp_path / "a") == _closed(tmp_path / "b") == []


def test_a_key_up_sent_with_no_record_ends_stopped_monitor_lost(tmp_path: Path) -> None:
    gate = _enter(tmp_path, proofs=["unproven"])
    outcome = _go(gate)
    assert (outcome.status, outcome.reason) == ("stopped", "monitor_lost")
    assert _sends(gate.world) == []
    assert "raise" not in gate.world.events


def test_the_runner_ends_each_gated_act_for_the_periodic_probe(tmp_path: Path) -> None:
    gate = _enter(tmp_path)
    _go(gate)
    assert gate.gated_ended == 1
    refused = _enter(tmp_path / "r", proofs=["target_in_front"])
    _go(refused)
    assert refused.gated_ended == 1, "also when the pass ended without a dispatch"
