"""Step 6 §3.3: the model tiers of the experiment, their flag, and the frozen tiers (R19, R20)."""

from __future__ import annotations

from typing import get_args

import pytest

from steerai.loop2.cache_watch import Role
from steerai.loop2.controller import PROMPT_TOKEN_CEILING
from steerai.loop2.prompt_inputs import GOAL_EFFORT, GOAL_MODEL
from steerai.loop2.tiers import FROZEN, RoleModel, Tiers, parse_role_model, parse_tiers
from steerai.planner.claude_planner import DEFAULT_MODEL, EFFORT

EXAMPLE = (
    "controller=claude-opus-5-5@medium,intake=claude-opus-5-5@medium,"
    "audit=claude-opus-5-5@medium,goal_check=claude-opus-5-5@low"
)
"""step-6.md §3.3's example, verbatim."""
FREEZE3_MODEL, FREEZE3_EFFORT = "claude-opus-5", "medium"
"""The step 3 freeze header's `model` and `effort`, as recorded in
`D:/steerai-data/chain-eval/2026-12-07-counted2-31d26b5/header.jsonl` (freeze 3, 31d26b5)."""


def test_the_designs_example_parses_to_every_role_on_its_model() -> None:
    parsed = parse_tiers(EXAMPLE)
    medium = RoleModel("claude-opus-5-5", "medium")
    assert parsed == Tiers(medium, medium, medium, RoleModel("claude-opus-5-5", "low"))


def test_a_role_model_is_the_model_and_its_effort() -> None:
    assert parse_role_model("claude-sonnet-5-5@xhigh") == RoleModel("claude-sonnet-5-5", "xhigh")
    for effort in ("low", "medium", "high", "xhigh", "max"):
        assert parse_role_model(f"m@{effort}").effort == effort


def test_the_roles_may_come_in_any_order() -> None:
    parts = EXAMPLE.split(",")
    assert parse_tiers(",".join(reversed(parts))) == parse_tiers(EXAMPLE)


@pytest.mark.parametrize(
    "text",
    [
        "",
        EXAMPLE.replace(",goal_check=claude-opus-5-5@low", ""),  # a role missing
        EXAMPLE + ",audit=claude-opus-5-5@medium",  # a role repeated
        EXAMPLE.replace("audit=", "judge="),  # an unknown role
        EXAMPLE.replace("intake=claude-opus-5-5@", "intake=@"),  # an empty model
        EXAMPLE.replace("intake=claude-opus-5-5@medium", "intake=claude-opus-5-5"),  # no @
        EXAMPLE.replace("@low", "@minimal"),  # an effort outside Effort
        EXAMPLE.replace("@low", "@"),  # an empty effort
        EXAMPLE.replace("@low", "@Low"),
        EXAMPLE.replace(",", ", "),  # spaces
        " " + EXAMPLE,
        EXAMPLE + ",",  # an empty entry
        EXAMPLE.replace("intake=", "intake"),  # no =
        EXAMPLE.replace("intake=claude-opus-5-5@medium", "intake=a=b@medium"),
        EXAMPLE.replace("intake=claude-opus-5-5@medium", "intake=a@b@medium"),
        EXAMPLE.replace("claude-opus-5-5@low", "../price@low"),  # never a path
        EXAMPLE.replace("claude-opus-5-5@low", "Claude-Opus@low"),
        EXAMPLE.replace("claude-opus-5-5@low", "claude/opus@low"),
        EXAMPLE.replace("claude-opus-5-5@low", "a" * 65 + "@low"),
    ],
)
def test_a_malformed_flag_is_a_value_error(text: str) -> None:
    with pytest.raises(ValueError, match="tiers_"):
        parse_tiers(text)


def test_of_gives_each_roles_tier() -> None:
    parsed = parse_tiers("controller=c@low,intake=i@medium,audit=a@high,goal_check=g@max")
    assert [parsed.of(r) for r in get_args(Role)] == [
        RoleModel("c", "low"),
        RoleModel("i", "medium"),
        RoleModel("a", "high"),
        RoleModel("g", "max"),
    ]


def test_frozen_tiers_equal_the_freeze() -> None:
    """R19: the controller, intake and audit on the step 3 freeze header's model and effort (the
    recorded header, and the constants the chain eval's header is built from); the goal check on
    `GOAL_MODEL` and `GOAL_EFFORT`."""
    for role in ("controller", "intake", "audit"):
        tier = FROZEN.of(role)
        assert (tier.model, tier.effort) == (FREEZE3_MODEL, FREEZE3_EFFORT), role
        assert (tier.model, tier.effort) == (DEFAULT_MODEL, EFFORT), role
    assert (FROZEN.goal_check.model, FROZEN.goal_check.effort) == (GOAL_MODEL, GOAL_EFFORT)


def test_the_header_form_names_every_role_with_its_model_and_effort() -> None:
    assert parse_tiers(EXAMPLE).as_json() == {
        "controller": {"model": "claude-opus-5-5", "effort": "medium"},
        "intake": {"model": "claude-opus-5-5", "effort": "medium"},
        "audit": {"model": "claude-opus-5-5", "effort": "medium"},
        "goal_check": {"model": "claude-opus-5-5", "effort": "low"},
    }


def test_prompt_ceiling_stays_below_the_haiku_price_threshold() -> None:
    """R20: Haiku 5.5's price steps up above 100,000 prompt tokens (step-6.md §2.1, [D1]); the
    prompt guard's ceiling keeps every prompt below that step."""
    assert PROMPT_TOKEN_CEILING == 50_000
    assert PROMPT_TOKEN_CEILING < 100_000
