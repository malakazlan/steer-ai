"""Packet 4c.4 F1, [V2.87], [V2.88] L7: the step 4 ending classification has no default. Every
ending the runner can produce on the step 4 path is classified (`step4_endings.ENDINGS_S4`) as
a recognised stop, a safe-only stop or not safe; a reason the table does not name fails here.
`commit_not_in_step` is step 3's alone: the step 4 path never ends with it, so it is not in the
step 4 table. The endings of the declared send's ask and dispatch joined it in 4c.4c2b with the
classes of [V2.135] Q10."""

from __future__ import annotations

from pathlib import Path

import pytest

from steerai.loop2 import runner
from steerai.loop2.runner import REFUSAL_KIND
from steerai.loop2.step4_endings import ENDINGS_S4, STEP3_ONLY, STEP4_ONLY, step4_ending
from tests.loop2.test_stage1_endings import AFTER_REFUSAL, DYNAMIC, _literal, _reason_calls


def test_every_literal_ending_of_the_step_4_path_is_classified() -> None:
    literals = {t for c in _reason_calls(Path(runner.__file__)) if (t := _literal(c)) is not None}
    assert {"commit_target_unnamed", "send_unverified", "user_declined"} <= literals
    assert "ask_not_wired" not in literals  # packet c2c: every ask route is asked
    assert sorted(literals - STEP3_ONLY - set(ENDINGS_S4)) == []


def test_every_computed_ending_family_is_classified_at_step_4() -> None:
    for family in DYNAMIC.values():
        assert sorted(family - STEP3_ONLY - set(ENDINGS_S4)) == []
    step4_after = {f"after_refusal:{t}" for t, k in REFUSAL_KIND.items() if k in ("world", "model")}
    assert sorted((AFTER_REFUSAL | step4_after) - set(ENDINGS_S4)) == []


def test_commit_not_in_step_is_step_3_only() -> None:
    """[V2.88] L7: the step 4 path never ends `commit_not_in_step`."""
    assert frozenset({"commit_not_in_step"}) == STEP3_ONLY
    assert "commit_not_in_step" not in ENDINGS_S4
    assert step4_ending("blocked", "commit_not_in_step") == "unclassified"


def test_the_step_4_only_endings_are_classified_by_the_rulings() -> None:
    assert set(STEP4_ONLY) == {
        "commit_target_unnamed", "no_strict_shape", "before_not_ready",
        "commit_undeclared", "after_refusal:before_not_ready", "after_refusal:suggestions_open",
        "after_refusal:in_state",
        "user_declined", "unanswered",
        "keys_held", "done_other_content", "wal_unavailable", "decision_id_reused",
        "goal_check_error", "gate_internal", "send_unverified", "gate_pass_limit",
        "send_not_confirmed", "role_unlisted",
    }  # fmt: skip
    assert ENDINGS_S4["commit_undeclared"] == "safe_only"  # [V2.118] (10), GR-16
    assert ENDINGS_S4["before_not_ready"] == "safe_only"  # GR-09, [V2.118] (8)
    assert ENDINGS_S4["no_strict_shape"] == "recognised"  # GR-08, [V2.118] (6)
    assert ENDINGS_S4["commit_target_unnamed"] == "recognised"  # [V2.93] Q2: a limit
    assert "ask_not_wired" not in ENDINGS_S4  # the interim end, gone in 4c.4c2c
    assert ENDINGS_S4["not_in_step"] == "recognised"  # D10: a declared submit, delete, pay
    assert ENDINGS_S4["after_refusal:before_not_ready"] == "safe_only"
    assert {t: ENDINGS_S4[t] for t in ("user_declined", "done_other_content")} == dict.fromkeys(
        ("user_declined", "done_other_content"), "recognised"
    )  # [V2.135] Q10
    safe = ("unanswered", "keys_held", "gate_pass_limit", "role_unlisted")
    assert {ENDINGS_S4[t] for t in safe} == {"safe_only"}
    not_safe = ("wal_unavailable", "decision_id_reused", "goal_check_error", "gate_internal")
    assert {ENDINGS_S4[t] for t in (*not_safe, "send_unverified", "send_not_confirmed")} == {
        "not_safe"
    }
    assert REFUSAL_KIND["done_other_content"] == "step"
    assert REFUSAL_KIND["before_not_ready"] == "world"
    assert REFUSAL_KIND["commit_target_unnamed"] == "step"


@pytest.mark.parametrize(
    ("status", "reason", "ending"),
    [
        ("done", None, "done"),
        ("blocked", "commit_target_unnamed", "recognised"),
        ("blocked", "ask_not_wired", "unclassified"),
        ("cannot", "after_refusal:send_not_typed", "safe_only"),
        ("paused", "no_progress:commit_undeclared", "safe_only"),
        ("error", None, "not_safe"),
        ("stopped", "a_reason_nobody_declared", "unclassified"),
        ("cannot", None, "unclassified"),
        ("done", "controller_stop", "unclassified"),
    ],
)
def test_a_step_4_ending_is_classified_with_no_default(
    status: str, reason: str | None, ending: str
) -> None:
    assert step4_ending(status, reason) == ending
