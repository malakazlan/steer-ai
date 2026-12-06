"""Which subgoals are commits, the refusals before any ask, and the caution-R2 post-check
(packet v2-step4-claims §3.3; [V2.15] Q2, Q3, amendment 2), refreshed to [V2.88] L8:
`commit_undeclared` is a model fault only when the commit fact was on the row the model acted
on, else a limit. Red on the step 4 stub."""

from __future__ import annotations

import pytest

from steerai.loop2.claims import Sent
from steerai.loop2.consent import (
    WordClass,
    commit_refusal,
    effective_commit,
    needs_write_ahead,
    post_check,
    refusal_kind,
    tier_for,
)
from steerai.loop2.query import query_outcome
from steerai.loop2.task import Commit, GoalSpan
from steerai.orchestrator.contracts import Risk
from steerai.world.effects import EffectClass, Token
from tests.loop2.world_fakes import FIELD, GOAL, report

TEXT = GoalSpan.of(GOAL, 20, 29)
"""`red shoes`, the one content param."""
TYPED = Sent(field=FIELD.runtime_id, span=TEXT, read_back=True, landmark="no_landmark")
"""The field's pending-text record holding the param, the digest read back equal."""


def test_an_action_declared_send_raises_a_commit_none_subgoal() -> None:
    assert effective_commit("none", ["none", "send"]) == "send"


def test_a_commit_none_action_never_lowers_a_declared_commit() -> None:
    assert effective_commit("submit", ["none"]) == "submit"


def test_nothing_declared_stays_none() -> None:
    assert effective_commit("none", []) == "none"


@pytest.mark.parametrize(
    ("commit", "tier"), [("none", "standard"), ("send", "strict"), ("submit", "strict")]
)
def test_the_proof_tier_follows_the_effective_commit(commit: Commit, tier: str) -> None:
    assert tier_for(commit) == tier


def refusal(
    *,
    subgoal: Commit = "none",
    prior: tuple[Commit, ...] = (),
    action: Commit = "none",
    verb: str = "click",
    raised_by: WordClass | None = None,
    pending: Sent | None = TYPED,
    submits_pending: bool = False,
    key: str | None = None,
) -> str | None:
    return commit_refusal(
        subgoal_commit=subgoal,
        prior=prior,
        action_commit=action,
        verb=verb,
        key=key,
        raised_by=raised_by,
        params={"text": TEXT},
        pending=pending,
        submits_pending=submits_pending,
    )


@pytest.mark.parametrize("verb", ["click", "press", "type", "choose"])
@pytest.mark.parametrize("subgoal", ["none", "send"])
def test_an_undeclared_action_code_classes_as_submitting_the_pending_text_is_refused(
    verb: str, subgoal: Commit
) -> None:
    """[V2.97] (1): no path dispatches a send without the send checks, whatever the verb,
    the raise or the subgoal: refused, never passed unchecked."""
    assert refusal(verb=verb, subgoal=subgoal, submits_pending=True) == "commit_undeclared"


def test_a_declared_send_submitting_the_pending_text_takes_the_send_checks() -> None:
    assert refusal(subgoal="send", action="send", submits_pending=True) is None
    assert refusal(subgoal="send", action="send", submits_pending=True, pending=None) == (
        "send_not_typed"
    )


@pytest.mark.parametrize("verb", ["click", "press"])
def test_a_deny_word_raise_with_commit_none_is_commit_undeclared(verb: str) -> None:
    assert refusal(verb=verb, raised_by="deny") == "commit_undeclared"


@pytest.mark.parametrize("verb", ["check", "uncheck", "select", "choose", "expand", "collapse"])
def test_a_deny_word_raise_on_a_state_verb_is_asked_not_refused(verb: str) -> None:
    """[V2.113] (e), [V2.115] (2) amend the 4c.2 pin that refused a deny word on `check`: on a
    state verb an ask is consent and nothing dispatches without a yes."""
    assert refusal(verb=verb, raised_by="deny") is None


@pytest.mark.parametrize("subgoal", ["none", "submit"])
def test_a_send_declared_under_a_subgoal_not_frozen_as_that_send_is_commit_conflict(
    subgoal: Commit,
) -> None:
    """[V2.116] GR-05: a send may be declared only under a subgoal frozen as that send (two
    kinds on one subgoal are a conflict before the step limit)."""
    assert refusal(subgoal=subgoal, action="send", verb="click") == "commit_conflict"


@pytest.mark.parametrize(
    ("verb", "key", "refused"),
    [
        ("click", None, False),
        ("press", "Enter", False),
        ("press", "Space", True),
        ("press", None, True),
        ("type", None, True),
        ("check", None, True),
        ("choose", None, True),
    ],
)
def test_a_send_is_declared_only_on_a_click_or_an_enter(
    verb: str, key: str | None, refused: bool
) -> None:
    """[V2.116] GR-14."""
    got = refusal(subgoal="send", action="send", verb=verb, key=key)
    assert got == ("commit_conflict" if refused else None)


def test_a_deny_word_raise_with_a_declared_send_and_a_typed_param_is_allowed() -> None:
    assert refusal(raised_by="deny", action="send", subgoal="send", key="Enter") is None


def test_a_caution_raise_without_a_word_class_is_not_refused() -> None:
    assert refusal(raised_by=None, action="none") is None


@pytest.mark.parametrize("verb", ["click", "press"])
@pytest.mark.parametrize("word", ["control", "consent", "billing"])
def test_a_word_class_raise_on_a_click_or_press_needs_a_commit(verb: str, word: WordClass) -> None:
    assert refusal(verb=verb, raised_by=word) == "commit_undeclared"


@pytest.mark.parametrize("verb", ["check", "uncheck", "select"])
@pytest.mark.parametrize("word", ["control", "consent", "billing"])
def test_a_word_class_raise_on_a_state_verb_is_not_refused(verb: str, word: WordClass) -> None:
    assert refusal(verb=verb, raised_by=word) is None


def test_two_commit_kinds_on_one_subgoal_are_commit_conflict() -> None:
    assert refusal(subgoal="send", action="submit") == "commit_conflict"


def test_a_kind_other_than_an_earlier_actions_is_commit_conflict() -> None:
    assert refusal(prior=("send",), action="submit") == "commit_conflict"


@pytest.mark.parametrize("commit", ["submit", "delete", "pay"])
def test_submit_delete_and_pay_are_not_in_step(commit: Commit) -> None:
    """[V2.102] SC-25: step 4 is send only; a declared submit is a step limit too."""
    assert refusal(subgoal=commit, action=commit, raised_by="deny") == "not_in_step"


@pytest.mark.parametrize("commit", ["delete", "pay"])
def test_a_declared_delete_or_pay_of_the_pending_text_is_not_in_step(commit: Commit) -> None:
    """#522 re-review: a correct declaration is a step limit, never `commit_undeclared`."""
    assert refusal(subgoal=commit, action=commit, submits_pending=True) == "not_in_step"


def test_a_declared_submit_of_the_pending_text_is_not_in_step() -> None:
    assert refusal(subgoal="submit", action="submit", submits_pending=True) == "not_in_step"


def test_a_send_without_a_pending_text_record_is_send_not_typed() -> None:
    assert refusal(subgoal="send", action="send", raised_by="deny", pending=None) == (
        "send_not_typed"
    )


def test_commit_undeclared_with_the_commit_fact_on_the_acted_row_is_a_model_fault() -> None:
    assert refusal_kind("commit_undeclared", commit_on_row=True) == "model"


def test_commit_undeclared_without_the_commit_fact_on_the_acted_row_is_a_limit() -> None:
    assert refusal_kind("commit_undeclared", commit_on_row=False) == "step"


@pytest.mark.parametrize(
    ("risk", "needed"), [("R0", False), ("R1", False), ("R2", True), ("R3", True)]
)
def test_r2_and_r3_need_a_write_ahead_record(risk: Risk, needed: bool) -> None:
    assert needs_write_ahead(risk) is needed


def test_a_caution_r2_enter_takes_the_three_outcome_post_check() -> None:
    assert post_check(risk="R2", subgoal_commit="none", classified=True) == "query_outcome"


def test_an_r1_query_takes_the_three_outcome_post_check() -> None:
    assert post_check(risk="R1", subgoal_commit="none", classified=True) == "query_outcome"


def test_a_send_waits_for_a_strict_claim() -> None:
    assert post_check(risk="R2", subgoal_commit="send", classified=False) == "strict_claim"


def test_a_plain_click_has_no_post_check() -> None:
    assert post_check(risk="R0", subgoal_commit="none", classified=False) == "none"


def test_a_navigation_after_a_caution_enter_is_expected() -> None:
    assert query_outcome(report("navigated"), text_carried=True).outcome == "expected"


def test_results_carrying_the_text_after_a_caution_enter_are_expected() -> None:
    assert query_outcome(report("content_changed"), text_carried=True).outcome == "expected"


@pytest.mark.parametrize("effect", ["dialog_opened", "revealed"])
def test_a_dialog_or_reveal_with_no_carrier_after_a_caution_enter_is_unexpected(
    effect: EffectClass,
) -> None:
    """[V2.21] row 4 (a revealed list carrying the text is row 6, expected)."""
    assert query_outcome(report(effect), text_carried=False).outcome == "unexpected_effect"


def test_a_change_without_the_text_after_a_caution_enter_is_unexpected() -> None:
    outcome = query_outcome(report("content_changed"), text_carried=False)
    assert outcome.outcome == "unexpected_effect"


WEAK: list[tuple[tuple[EffectClass, ...], tuple[Token, ...]]] = [
    (("focus",), ()),
    (("own_state",), ()),
    ((), ("frame_changed",)),
    (("focus", "own_state"), ("frame_changed",)),
]


@pytest.mark.parametrize(("classes", "tokens"), WEAK, ids=["focus", "own_state", "frame", "all"])
def test_weak_only_after_a_caution_enter_goes_back_as_weak(
    classes: tuple[EffectClass, ...], tokens: tuple[Token, ...]
) -> None:
    """[V2.21] row 8: back to the controller with its own token, and the key stays consumed."""
    outcome = query_outcome(report(*classes, tokens=tokens), text_carried=False)
    assert (outcome.outcome, outcome.token) == ("back_to_controller", "weak")
    assert outcome.releases_key is False


def test_unknown_after_a_caution_enter_goes_back_as_unknown() -> None:
    """[V2.21] row 5: unknown is its own token now, never weak; the key stays consumed."""
    outcome = query_outcome(report("unknown"), text_carried=False)
    assert (outcome.outcome, outcome.token) == ("back_to_controller", "unknown")
    assert outcome.releases_key is False
