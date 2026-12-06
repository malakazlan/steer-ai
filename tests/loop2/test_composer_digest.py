"""Packet 4c.4d O7, [V2.102] SC-22, [V2.135] Q14 (D11), recorded in 4c.4d1: the composer's
digest (`claims.composer_digest`) is recorded when the value read just before a type shows the
field empty, kept on the field's pending-text record and carried on the send record. None when
that read was unread or the field held text. Nothing reads it yet (4c.4d2, 4c.4d3)."""

from __future__ import annotations

import dataclasses
from typing import Literal

import pytest

from steerai.loop2.claims import composer_digest
from steerai.loop2.runner import _Run
from steerai.world.effects import ValueFact
from tests.loop2.step4_fakes import gate_for, r2_spy
from tests.loop2.test_step3_commit_r1 import MESSAGE, REPLY_GOAL
from tests.loop2.test_step4_gate_refusals import _screen, _typed_then
from tests.loop2.world_fakes import World, task

pytestmark = pytest.mark.usefixtures("r2_spy")  # packet c2b E3: every R2 dispatch is checked
_ = r2_spy  # the fixture, imported for `usefixtures`

FILLED = ValueFact(filled=True, digest="someone else's draft")


def _ran(world: World, *, step: Literal[3, 4] = 4) -> _Run:
    ports = gate_for(world, answers=["no"]).full() if step == 4 else world.ports()
    run = _Run(dataclasses.replace(task(), goal=REPLY_GOAL, step=step), ports)
    run.go()
    return run


def test_a_field_read_empty_before_the_type_records_its_digest() -> None:
    world = _typed_then()
    run = _ran(world)
    (typed,) = run.typed
    expected = composer_digest(_screen().snapshot, MESSAGE.runtime_id)
    assert expected is not None
    assert typed.empty_digest == expected
    sent = run.send_record(run.subgoals[0])
    assert sent is not None
    assert sent.empty_digest == expected


def test_a_field_holding_text_before_the_type_records_none() -> None:
    world = _typed_then()
    world.values[MESSAGE.runtime_id] = FILLED
    run = _ran(world)
    (typed,) = run.typed
    assert typed.empty_digest is None
    sent = run.send_record(run.subgoals[0])
    assert sent is not None
    assert sent.empty_digest is None


def test_a_field_unread_before_the_type_records_none() -> None:
    world = _typed_then()
    world.values[MESSAGE.runtime_id] = None  # the live value read failed
    run = _ran(world)
    (typed,) = run.typed
    assert typed.empty_digest is None


def test_step_3_records_none() -> None:
    """Recorded at step 4 only: step 3's path does no new work."""
    world = _typed_then()
    run = _ran(world, step=3)
    (typed,) = run.typed
    assert typed.empty_digest is None
