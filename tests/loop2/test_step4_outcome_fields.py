"""Packet 4c.4d O5, O10, O16, [V2.171] Q-D (4c.4d1): the step 4 outcome's fields for the verdict,
added with defaults that change nothing on a path that runs today. The verdict, the latch lift
and the second-send refusal that set them are 4c.4d3; 4c.5 serialises them ([V2.135] Q17,
test_step4_final_line.py)."""

from __future__ import annotations

import dataclasses
from typing import get_args, get_type_hints

from steerai.loop2 import cli, runner
from steerai.loop2.loop import Step4Outcome, TaskOutcome
from tests.loop2.world_fakes import task

SEND_OUTCOMES = ("appeared", "dispatched_not_confirmed", "unknown", "not_dispatched")
"""[V2.103] Q10: the closed set, with no default."""


def _bare(**fields: object) -> Step4Outcome:
    return Step4Outcome(
        status="cannot",
        cause=None,
        dispatched=(),
        model_calls=0,
        strikes=(),
        **fields,  # type: ignore[arg-type]  # each test passes Step4Outcome's own fields
    )


def test_send_outcome_is_the_closed_set_with_appeared_in_both_places() -> None:
    assert set(get_args(runner.SendOutcome)) == set(SEND_OUTCOMES)
    hint = get_type_hints(Step4Outcome)["send_outcome"]
    words = {w for arm in get_args(hint) for w in get_args(arm)}
    assert words == set(SEND_OUTCOMES)


def test_the_new_fields_default_to_what_is_true_today() -> None:
    outcome = _bare()
    assert outcome.verdict_tokens == ()
    assert outcome.verdict_mid_tokens == ()
    assert outcome.text_left_in_field is None, "not counted until 4c.4d3"
    assert outcome.latch_lifted is False, "nothing lifts the latch before 4c.4d3"
    assert outcome.sends_after_send == 0, "nothing refuses a second send before 4c.4d3"


def test_the_new_fields_are_step_4s_only() -> None:
    new = {"verdict_tokens", "verdict_mid_tokens", "text_left_in_field", "latch_lifted"}
    new |= {"sends_after_send"}
    assert new <= {f.name for f in dataclasses.fields(Step4Outcome)}
    assert not new & {f.name for f in dataclasses.fields(TaskOutcome)}


def test_the_final_line_writes_the_new_fields() -> None:
    outcome = _bare(
        send_outcome="appeared",
        verdict_tokens=(("extra_effect", 1),),
        verdict_mid_tokens=(("extra_effect", 2),),
        text_left_in_field="unknown",
        latch_lifted=True,
        sends_after_send=2,
    )
    assert (
        cli._result(outcome, task().budgets, {})["step4"].items()
        >= {
            "send_outcome": "appeared",
            "verdict_tokens": {"extra_effect": 1},
            "verdict_mid_tokens": {"extra_effect": 2},
            "text_left_in_field": "unknown",
            "latch_lifted": True,
            "sends_after_send": 2,
        }.items()
    )
