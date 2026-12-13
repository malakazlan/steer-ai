"""[V2.68] Two (3): every refusal the model can avoid by following a stated rule is stated before
it errs. Each model-fault token (every `ValidateToken`, and every runner `RefusalWord` whose kind
is `model`) maps to a line of the system prompt (its rules or its listing legend) or to a
constraint of the schema the prompt shows; a token with no entry fails. The repair legend does
not count: it is shown only after a rejection.

Excluded, with a reason each (`EXCLUDED`): a step fact the model cannot avoid by a rule, and
step 4 tokens the runner cannot produce yet (it calls neither `consent.gate_pass` nor
`consent.commit_refusal`)."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any, Final

import pytest

from steerai.loop2.claims import T1_REASONS, ClaimToken
from steerai.loop2.controller import SYSTEM_RULES, SYSTEM_RULES_S4, _prompt_schema
from steerai.loop2.decision import (
    MAX_ACTIONS,
    MAX_DESC_CHARS,
    MAX_SUBGOALS,
    PARAM_NAME,
    SUBGOAL_ID,
)
from steerai.loop2.history import REFUSAL_TOKENS, RunnerClaim, Step4Claim, _words
from steerai.loop2.runner import REFUSAL_KIND
from steerai.loop2.verify import ClaimCheck

Schema = Mapping[str, Any]  # Any: a JSON schema document


def _defs(first: bool = True) -> Mapping[str, Any]:  # Any: JSON schema parts
    defs: Mapping[str, Any] = _prompt_schema(first_turn=first)["$defs"]  # Any: JSON parts
    return defs


def _requires(variant: str, field: str) -> Callable[[], bool]:
    return lambda: field in _defs()[variant]["required"]


def _omits(variant: str, field: str) -> Callable[[], bool]:
    def check() -> bool:
        part = _defs()[variant]
        return field not in part["properties"] and part["additionalProperties"] is False

    return check


def _later_turn_has_no_subgoals() -> bool:
    return "subgoals" not in _prompt_schema(first_turn=False)["properties"]


def _type_text_or_param() -> bool:
    return bool(
        _defs()["Action_type"]["oneOf"] == [{"required": ["text"]}, {"required": ["param"]}]
    )


def _top(field: str, key: str, value: object) -> Callable[[], bool]:
    def check() -> bool:
        prop = _prompt_schema(first_turn=True)["properties"][field]
        branch = next((b for b in prop.get("anyOf", [prop]) if b.get("type") != "null"), prop)
        return bool(branch.get(key) == value)

    return check


def _subgoal_id_pattern() -> bool:
    defs = _defs()
    referenced = defs["SubgoalDoc"]["properties"]["id"] == {"$ref": "#/$defs/SubgoalId"}
    return referenced and bool(defs["SubgoalId"]["pattern"] == f"^{SUBGOAL_ID.pattern}$")


def _param_names() -> bool:
    params = _defs()["SubgoalDoc"]["properties"]["params"]
    return bool(params["propertyNames"]["pattern"] == f"^{PARAM_NAME.pattern}$")


def _params_needed() -> bool:
    return bool(_defs()["SubgoalDoc"]["properties"]["params"].get("minProperties") == 1)


def _desc_length() -> bool:
    return bool(_defs()["SubgoalDoc"]["properties"]["desc"]["maxLength"] == MAX_DESC_CHARS)


Taught = tuple[str, str] | Callable[[], bool]
"""A rule: ("rule", the exact words of the system prompt that state it); a schema constraint: a
check on the schema the first turn shows."""

TAUGHT: Final[Mapping[str, Taught]] = {
    "ask_empty": _top("ask", "minLength", 1),
    "ask_with_actions": ("rule", "A reply either stops or asks, never both, and then has no "),
    "ask_with_stop": ("rule", "A reply either stops or asks, never both"),
    "desc_bad": _desc_length,
    "empty_decision": ("rule", "Every reply acts, claims, asks or stops."),
    "param_name_bad": _param_names,
    "param_not_span": (
        "rule",
        "When you declare a subgoal, each param's value is words copied exactly from the "
        "request, never an element's name.",
    ),
    "state_without_param": _params_needed,
    "stop_with_actions": ("rule", "A reply either stops or asks, never both, and then has no "),
    "subgoal_duplicate": ("rule", "Subgoal ids are unique"),
    "subgoal_id_bad": _subgoal_id_pattern,
    "subgoal_unknown": ("rule", "actions and claims name a declared subgoal id"),
    "subgoals_missing": ("rule", "A first reply that acts or claims declares its subgoals."),
    "text_bad": ("rule", "`type` text is one line of words from the request exactly"),
    "too_many_actions": _top("actions", "maxItems", MAX_ACTIONS),
    "too_many_subgoals": _top("subgoals", "maxItems", MAX_SUBGOALS),
    "value_without_param": _params_needed,
    "commit_cannot_apply": _omits("Action_wait", "commit"),
    "commit_undeclared": ("rule", "Declare `commit` for any action that changes someone else's"),
    "focus_needs_field": ("rule", "`focus` is for text fields only"),
    "id_not_listed": ("rule", "Act only on ids in the current listing."),
    "intake_insufficient": (
        "rule",
        "refused:intake_insufficient means your subgoals would not finish the request",
    ),
    "key_missing": _requires("Action_press", "key"),
    "not_own_text": ("rule", "Backspace edits only text you typed"),
    "option_missing": _requires("Action_choose", "option"),
    "page_without_param": ("rule", "A page subgoal needs at least one param."),
    "param_missing": _requires("Claim_value", "param"),
    "param_unknown": ("rule", "`param` names one of its subgoal's params by its name"),
    "repeat_send": ("rule", "Never repeat an action that had no effect."),
    "subgoals_after_first": _later_turn_has_no_subgoals,
    "target_missing": _requires("Action_click", "target"),
    "target_on_untargeted_verb": _omits("Action_press", "target"),
    "text_missing": _type_text_or_param,
    "type_text_and_param": ("rule", "A `type` gives `param` or `text`, never both."),
    "wanted_missing": (
        "rule",
        "state (an element is in a state; declare `wanted` with it: on, off, selected, "
        "expanded or collapsed; no other kind has one)",
    ),
    "wanted_not_state": (
        "rule",
        "state (an element is in a state; declare `wanted` with it: on, off, selected, "
        "expanded or collapsed; no other kind has one)",
    ),
    "field_missing": (
        "rule",
        "declare `field` with it: words of the request naming that field, or unnamed when the "
        "request names none; no other kind has one",
    ),
    "field_not_value": (
        "rule",
        "declare `field` with it: words of the request naming that field, or unnamed when the "
        "request names none; no other kind has one",
    ),
    "field_not_span": (
        "rule",
        "declare `field` with it: words of the request naming that field, or unnamed when the "
        "request names none; no other kind has one",
    ),
}

EXCLUDED: Final[Mapping[str, str]] = {}
"""4c.4c2b: empty: the runner calls `consent.gate_pass`, so `done_already` is taught."""
TAUGHT_S4: Final[Mapping[str, str]] = {
    "commit_conflict": "refused:commit_conflict: two commit kinds in one subgoal, a send "
    "declared under a subgoal not declared as that send, a send declared on anything but a "
    "click or an Enter",
    "send_not_typed": "refused:send_not_typed: the field does not hold that param as you typed",
    "done_already": "refused:done_already: that action was already made; never make it again.",
}
"""4c.4c1: the commit refusal's step 4 model faults, taught by the step 4 rules only (the runner
calls `consent.commit_refusal` at step 4 alone)."""
"""All three are step 4 tokens, taught when the runner calls the gate (4c.4c; the tripwire below
fails then). `consent.effective_commit` (4c.4b) gives none of them: two commits there are an
internal fault, raised, never a refusal. `done_already` is a `model` fault by [V2.74]
(repeating a delivered commit is the model's choice), and `send_not_typed` by [V2.90] (1) (the
content's record is missing or holds other text), so each needs its own legend line then.
`no_strict_shape` is a step limit ([V2.90] (1)), never a model fault, so it is not listed."""


def _model_faults() -> set[str]:
    return {t for t in REFUSAL_TOKENS if REFUSAL_KIND[t] == "model"}


def test_every_model_fault_is_taught_or_excluded_with_a_reason() -> None:
    untaught = sorted(_model_faults() - set(TAUGHT) - set(TAUGHT_S4) - set(EXCLUDED))
    assert untaught == [], f"no rule or schema line tells the model: {untaught}"


def test_no_entry_names_a_token_that_is_not_a_model_fault() -> None:
    faults = _model_faults()
    assert set(TAUGHT) <= faults
    assert set(EXCLUDED) <= faults
    assert not set(TAUGHT) & set(EXCLUDED)


@pytest.mark.parametrize("token", sorted(TAUGHT))
def test_each_entry_is_really_in_the_prompt_or_the_schema(token: str) -> None:
    taught = TAUGHT[token]
    if isinstance(taught, tuple):
        assert taught[1] in SYSTEM_RULES, token
    else:
        assert taught(), token


GATE_CALLS: Final = frozenset({"gate_pass"})
"""The consent function that gives the excluded token (4c.4c1: `commit_refusal` is called and its
tokens are taught, `TAUGHT_S4`)."""


@pytest.mark.parametrize("token", sorted(TAUGHT_S4))
def test_each_step_4_entry_is_in_the_step_4_rules(token: str) -> None:
    assert TAUGHT_S4[token] in SYSTEM_RULES_S4, token


def test_no_step_4_exclusion_remains_once_the_runner_calls_the_gate() -> None:
    """Tripwire, rewritten in 4c.4c2b: the runner names `gate_pass`, so none of its tokens may
    stay excluded (each is taught by the step 4 rules)."""
    import ast  # noqa: PLC0415
    import inspect  # noqa: PLC0415

    from steerai.loop2 import runner  # noqa: PLC0415

    tree = ast.parse(inspect.getsource(runner))
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    names |= {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    names |= {a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) for a in n.names}
    assert names & GATE_CALLS == GATE_CALLS
    assert EXCLUDED == {}


PARTLY_TAUGHT: Final[Mapping[str, str]] = {
    "desc_bad": (
        "#449: its length is taught by the schema (`maxLength`); its fence and control-character "
        "half stays validator-only. A desc in the model's own words holds neither unless it "
        "copies a fence line (an injection) or writes a raw control character; teaching it "
        "would change the prompt's wording (a controller version) for a fault no stage run is "
        "known to have hit (unmeasured)."
    ),
}
"""Tokens with more than one rule, only some of which are taught: each names what is taught,
what stays with the validator, and why."""


def test_a_partly_taught_token_is_taught_and_says_what_is_not() -> None:
    assert set(PARTLY_TAUGHT) <= set(TAUGHT)
    assert all(reason.strip() for reason in PARTLY_TAUGHT.values())


def test_the_desc_halves_left_to_the_validator_are_still_refused() -> None:
    """#449: the untaught half is enforced, so leaving it untaught costs a repair, never a pass."""
    from steerai.loop2.decision import Decision, validate  # noqa: PLC0415

    goal = "turn on Dark mode"
    for desc in ("line one\nline two", "a fence f1f1f1f1 inside"):
        decision = Decision.model_validate({
            "subgoals": [{"id": "s1", "desc": desc, "params": {"what": "Dark mode"},
                          "closes": "state", "wanted": "on"}],
            "stop": "cannot",
        })  # fmt: skip
        tokens = validate(decision, listed_ids=frozenset(), goal=goal, first_turn=True,
                          fences=frozenset({"f1f1f1f1"}))  # fmt: skip
        assert "desc_bad" in tokens


def test_every_refusal_token_declares_its_kind() -> None:
    """[V2.74] (#446): no default; a token without a kind is a missing fact, not a model fault."""
    assert sorted(REFUSAL_TOKENS - set(REFUSAL_KIND)) == []
    assert sorted(set(REFUSAL_KIND) - REFUSAL_TOKENS) == []


@pytest.mark.parametrize(
    "token",
    ["not_foreground", "screen_changed_during_ask", "composer_unreadable", "composer_differs"],
)
def test_a_consent_world_fact_is_world_and_names_the_ending_over_a_model_fault(token: str) -> None:
    from steerai.loop2.runner import refusal_of  # noqa: PLC0415

    assert REFUSAL_KIND[token] == "world"
    assert token not in _model_faults()
    assert refusal_of(["id_not_listed", token]) == ("world", token)
    assert refusal_of([token, "id_not_listed"]) == ("world", token)


def test_done_already_stays_a_model_fault() -> None:
    from steerai.loop2.runner import refusal_of  # noqa: PLC0415

    assert refusal_of(["done_already"]) == ("model", "done_already")


STRICT_ONLY: Final = _words(ClaimToken) - _words(ClaimCheck) - _words(RunnerClaim)
"""Claim results only step 4's checks (`loop2.consent` / `claims.py`) give: the step 3 runner does
not use them (the tripwire below), so no step 3 claim line carries them."""
STRICT_TIER: Final = frozenset(
    {
        "no_record",
        "param_not_sent",
        "inside_composer",
        "composer_not_cleared",
        "composer_unreadable",
        "extra_effect",
        "window_changed",
        "clock_stepped_back",
        "evaluate_failed",
        "windows_changed",
        "windows_unread",
        "dialog_outside",
    }
) | (frozenset(T1_REASONS) - {"no_scope"})
"""The strict tier's own results (4c.3, its marks kept until 4c.4); `no_scope` is the standard
tier's too."""
STANDARD_TIER: Final = _words(ClaimToken) - STRICT_TIER
"""What `claims.check_content` at the standard tier and `claims.closes` give (step 4b)."""


def _claim_results_the_model_can_get() -> frozenset[str]:
    """[V2.74] (i): the step 3 claim results (`claim:<id>:<result>` history lines), less the
    accepted proof, which is a success."""
    return (_words(ClaimCheck) | _words(RunnerClaim)) - {"accepted"}


def test_every_claim_result_the_model_can_get_is_explained_in_the_prompt() -> None:
    legend = next(r for r in SYSTEM_RULES.split("\n") if r.startswith("- claim:<subgoal>:"))
    unexplained = sorted(
        t for t in _claim_results_the_model_can_get() if not re.search(rf"\b{t}\b", legend)
    )
    assert unexplained == [], f"no meaning line in the prompt: {unexplained}"


def _s4_legend() -> str:
    return next(r for r in SYSTEM_RULES_S4.split("\n") if r.startswith("- claim:<subgoal>:"))


def test_every_step_4_only_claim_result_is_explained_in_the_step_4_prompt() -> None:
    """Rewritten in 4c.4b (packet F2): the runner imports `loop2.claims`, so every strict-tier
    result and the runner's step 4 results ([V2.103] Q14) have a meaning in controller-s4-1's
    claim legend; 4c.4d3 (O15) moved the strict tier's stub marks to the 4c.5 live step 4 port
    builder, so these results are built and no longer pending."""
    from steerai.loop2._stub import PENDING  # noqa: PLC0415

    legend = _s4_legend()
    wanted = STRICT_ONLY | _words(Step4Claim)
    unexplained = sorted(t for t in wanted if not re.search(rf"\b{t}\b", legend))
    assert unexplained == [], f"no meaning line in the step 4 prompt: {unexplained}"
    assert STRICT_TIER <= STRICT_ONLY
    strict = {"steerai.loop2.claims.check_strict", "steerai.loop2.claims.strict_reason"}
    assert not strict & PENDING
    assert "steerai.loop2.live_world.step4_ports" in PENDING


def test_no_step_4_only_claim_result_is_explained_in_the_step_3_prompt() -> None:
    """Step 3's claim legend stays as pinned: it explains none of step 4's own results."""
    legend = next(r for r in SYSTEM_RULES.split("\n") if r.startswith("- claim:<subgoal>:"))
    step_4_only = STRICT_ONLY | _words(Step4Claim)
    assert sorted(t for t in step_4_only if re.search(rf"\b{t}\b", legend)) == []


def test_every_standard_tier_claim_result_is_explained_in_the_step_4_prompt() -> None:
    """Step 4b: every result `content_present` at the standard tier can give (and
    `standard_only` from `closes`) has a meaning in controller-s4-1's claim legend."""
    legend = _s4_legend()
    unexplained = sorted(t for t in STANDARD_TIER if not re.search(rf"\b{t}\b", legend))
    assert unexplained == [], f"no meaning line in the step 4 prompt: {unexplained}"
    assert {"input_echo", "too_short", "standard_only"} <= STANDARD_TIER


def test_every_token_the_step_4_path_refuses_with_has_a_legend_line() -> None:
    """[V2.115] (4), [V2.116] GR-18: tripwire, whatever each token's kind."""
    from steerai.loop2.consent import CommitToken, RefusalToken  # noqa: PLC0415
    from steerai.loop2.history import Step4Refusal  # noqa: PLC0415

    # packet c2b O18: the gate's refusals ([V2.141] (8) SA-21: not `focus_would_activate`,
    # which the model never sees)
    tokens = _words(CommitToken) | _words(RefusalToken) | _words(Step4Refusal)
    assert "focus_would_activate" not in SYSTEM_RULES_S4
    named = {t for t in tokens if re.search(rf"(?<![a-z_]){t}(?![a-z_])", SYSTEM_RULES_S4)}
    assert sorted(tokens - named) == []  # `not_in_step` is step 3's own "Not allowed here" line
