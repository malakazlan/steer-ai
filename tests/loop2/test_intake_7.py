"""[V2.170]: intake-7, the measured candidate (c2) of [V2.165] and [V2.169] adopted as the intake.

The judge stays blind and one call on intake-6's user block, byte for byte; it lists what the
request asks to be true as closed tokens (`IntakeClassDoc`); code decides sufficiency
(`intake_ruling`, packet B.2) and returns the existing reasons, so the runner's handling of a
pass, a veto and an unusable reply is unchanged. The audit keeps `SUFFICIENCY_CRITERION`.
"""

from __future__ import annotations

import dataclasses
import hashlib
import inspect
import itertools
import json
from pathlib import Path
from typing import Any, get_args

import pytest

from steerai.loop2 import chain_eval, controller, wording_pins
from steerai.loop2.controller import (
    INTAKE_PROMPT_VERSION,
    INTAKE_RULES,
    ControllerError,
    IntakeClassDoc,
    IntakeOutcome,
    OutcomeKind,
    build_intake_prompt,
    intake_ruling,
    parse_intake_class,
)
from steerai.loop2.decide_port import DecideCalls, Reply, TaskGenerations
from steerai.loop2.decision import Decision, SubgoalDoc
from steerai.loop2.loop import Audited, IntakeLine, IntakeView, TokenUsage
from steerai.loop2.prompt_inputs import make_intake
from steerai.loop2.runner import run_task
from steerai.loop2.task import Wanted
from tests.loop2.test_step_flag import STEP4
from tests.loop2.world_fakes import GO, World, act, report, task

RULES_SHA256 = "610a6c2e52f178a34299091016c22412e64b4949485cc8a78160bcbac653c36d"
"""[V2.169]: sha256 of INTAKE_RULES_7C2 on probe/intake-candidates, the wording measured."""
SENTENCE_C2 = (
    "A subgoal that wants an option selected closes a field_holds thing whose words are that "
    "option's words, when the field the request names is a select or a list box."
)
"""[V2.165]: the one sentence (c2) added to (c), verbatim."""
SHAPE_WORDS = (
    "filter", "products", "search", "articles", "results", "click", "sort", "rank", "listings",
    "hotels",
)  # fmt: skip
"""Packet B.3: measured-shape words the wording must not hold."""
FENCE = "chain0037"
GOAL = "type Ada Lovelace as the full name and keep Kenya selected"


def _value(pos: int, field: str, words: str = "Ada Lovelace") -> IntakeLine:
    return (pos, "value", ((1, words),), None, field)


def _state(pos: int, wanted: str, words: str = "Kenya") -> IntakeLine:
    return (pos, "state", ((1, words),), wanted, None)


Thing = tuple[str, bool, int]


def _doc(*outcomes: Thing) -> IntakeClassDoc:
    return IntakeClassDoc.model_validate(
        {"outcomes": [{"kind": k, "named_field": n, "subgoal": s} for k, n, s in outcomes]}
    )


def _reply(*outcomes: Thing) -> str:
    return json.dumps(
        {"outcomes": [{"kind": k, "named_field": n, "subgoal": s} for k, n, s in outcomes]}
    )


# ---- the wording -------------------------------------------------------------------------------


def test_the_version_and_the_wording_are_the_measured_ones() -> None:
    assert INTAKE_PROMPT_VERSION == "intake-7"
    assert hashlib.sha256(INTAKE_RULES.encode("utf-8")).hexdigest() == RULES_SHA256
    assert INTAKE_RULES.count("\n") == 12
    (state_line,) = [ln for ln in INTAKE_RULES.splitlines() if ln.startswith("- closes=state:")]
    assert state_line.endswith("(wanted=<state>). " + SENTENCE_C2)


def test_the_wording_holds_no_measured_shape_word() -> None:
    text = INTAKE_RULES.casefold()
    assert [w for w in SHAPE_WORDS if w in text] == []


def test_the_intake_no_longer_answers_sufficiency_and_the_audit_still_does() -> None:
    assert controller.SUFFICIENCY_CRITERION not in INTAKE_RULES
    assert controller.SUFFICIENCY_CRITERION in controller.AUDIT_RULES
    assert "sufficient" not in IntakeClassDoc.model_fields


def test_the_system_blocks_are_the_rules_and_the_sorted_class_schema() -> None:
    system, _user = build_intake_prompt(GOAL, (_value(1, "full name"),), task_fence=FENCE)
    assert system == [INTAKE_RULES, json.dumps(IntakeClassDoc.model_json_schema(), sort_keys=True)]
    entry = json.loads(system[1])["$defs"]["IntakeOutcome"]["properties"]
    assert list(entry) == ["kind", "named_field", "subgoal"]


USER_BLOCKS_6 = (
    ((_value(1, "full name"), _state(2, "selected")),
     "c76dd0e5607c41cfdc36097b6f6a9c27770801b8b0ded596f726cdd31d5680e5"),
    ((_value(1, "unnamed"),),
     "05194a8c7e5bec1786d1fe8f0a8ddeb20d9432bbde183ac128fa6c5c88aea969"),
    ((_state(1, "on", "Dark mode"), _state(2, "off", "Bluetooth")),
     "9078d348e16d54c899642a804da473ce3da6040a000924b5f14276864c9b132a"),
)  # fmt: skip
"""sha256 of intake-6's user block (one block) on these lines, computed at main 52d06d0."""


@pytest.mark.parametrize(("lines", "sha"), USER_BLOCKS_6)
def test_the_user_block_is_byte_equal_to_intake_6s(lines: tuple[IntakeLine, ...], sha: str) -> None:
    _system, user = build_intake_prompt(GOAL, lines, task_fence=FENCE)
    assert len(user) == 1
    assert hashlib.sha256(user[0].encode("utf-8")).hexdigest() == sha


def test_a_change_to_the_code_rule_moves_only_the_intakes_wording_hash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """[V2.174] (3), IA-10: the code rule is part of the intake's wording, so a freeze records
    it: a variant ruling that lets a page_shows thing pass moves the intake's hash alone."""
    before = wording_pins.wording_sha256()
    real = controller.intake_ruling

    def variant(doc: IntakeClassDoc, lines: Any) -> Any:  # Any: the ruling's own types
        if any(o.kind == "page_shows" for o in doc.outcomes):
            return True, "facts_finish_request"
        return real(doc, lines)

    monkeypatch.setattr(controller, "intake_ruling", variant)
    after = wording_pins.wording_sha256()
    assert {r for r in before if before[r] != after[r]} == {"intake"}


INTAKE_WORDING_SHA256 = "8b68f39eee8ba27db55e90dca3f5ebf7c48d216704a57c076b5da47b9cf1444a"
"""`wording_sha256()["intake"]` at intake-7 with its code rule: what a freeze records."""


def test_the_intakes_wording_hash_is_pinned() -> None:
    assert wording_pins.wording_sha256()["intake"] == INTAKE_WORDING_SHA256


def test_the_rule_table_covers_the_compatibility_grid_and_the_multi_thing_cases() -> None:
    table = wording_pins.intake_rule_table()
    assert table is not None
    singles = [row for row in table if len(row["things"]) == 1 and row["things"][0][2] == 1]
    assert len(singles) == len(get_args(OutcomeKind)) * 2 * len(LINE_TYPES)
    multi = [row["case"] for row in table if row["case"] != "cell"]
    assert set(multi) >= {"subgoal_zero", "two_on_one", "unclear_thing", "page_thing"}
    assert json.dumps(table, sort_keys=True) == json.dumps(wording_pins.intake_rule_table(),
                                                           sort_keys=True)  # fmt: skip


def _rule(
    doc: IntakeClassDoc,
    lines: Any,  # Any: the ruling's own line type
    *,
    loop: str = "all",
    page_first: bool = False,
    dup: bool = True,
    zero: bool = True,
    zero_first_only: bool = False,
    named: bool = True,
    selected_fh: bool = True,
    selected_any: bool = False,
    state_fh: bool = False,
    unclear_reason: str = "unclear",
) -> Any:  # Any: (bool, reason)
    """`intake_ruling` rewritten with a switch per branch; the defaults are the rule itself (a
    test checks the defaults give the same table), each switch one mutant of [V2.174]'s review."""
    kinds = [o.kind for o in doc.outcomes]
    checks = [("unclear", unclear_reason), ("page_shows", "request_asks_more")]
    for kind, reason in reversed(checks) if page_first else checks:
        if kind in kinds:
            return False, reason
    subs = [o.subgoal for o in doc.outcomes]
    zeros = subs[:1] if zero_first_only else subs
    if (zero and 0 in zeros) or (dup and len(set(subs)) != len(subs)):
        return False, "request_asks_more"
    things = list(doc.outcomes)
    things = things[:1] if loop == "first" else things[-1:] if loop == "last" else things
    for o in things:
        _pos, closes, _params, wanted, field = lines[o.subgoal - 1]
        if o.kind in {"field_holds", "state_selected"}:
            value_closes = closes == "value" and not (
                named and o.named_field and field == "unnamed"
            )
            state_closes = closes == "state" and (wanted == "selected" or state_fh)
            ok = value_closes or (selected_fh and state_closes)
        else:
            wanted_ok = wanted == o.kind.removeprefix("state_")
            ok = closes == "state" and (wanted_ok or (selected_any and wanted == "selected"))
        if not ok:
            return False, "request_asks_more"
    return True, "facts_finish_request"


RULE_MUTANTS: dict[str, dict[str, Any]] = {
    "first_only_loop": {"loop": "first"},
    "last_only_loop": {"loop": "last"},
    "page_before_unclear": {"page_first": True},
    "duplicate_subgoal_check_removed": {"dup": False},
    "subgoal_zero_check_removed": {"zero": False},
    "subgoal_zero_checked_on_the_first_thing_only": {"zero_first_only": True},
    "named_unnamed_condition_dropped": {"named": False},
    "selected_no_longer_closes_field_holds": {"selected_fh": False},
    "non_selected_state_closed_by_selected_line": {"selected_any": True},
    "any_state_line_closes_field_holds": {"state_fh": True},
    "unclear_returns_request_asks_more": {"unclear_reason": "request_asks_more"},
}  # Any: the switches' values


def _rule_digest(monkeypatch: pytest.MonkeyPatch, **switches: Any) -> str:  # Any: switches
    monkeypatch.setattr(controller, "intake_ruling", lambda d, ln: _rule(d, ln, **switches))
    return wording_pins._sha(wording_pins.intake_rule_table())


def test_the_switchable_rule_with_no_switch_is_the_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    real = wording_pins._sha(wording_pins.intake_rule_table())
    assert _rule_digest(monkeypatch) == real


@pytest.mark.parametrize("mutant", list(RULE_MUTANTS))
def test_every_rule_mutant_moves_the_rule_digest(
    monkeypatch: pytest.MonkeyPatch, mutant: str
) -> None:
    """[V2.174] (3), principal re-review of #553: a change to any one branch of the code rule
    moves the digest a freeze records."""
    real = wording_pins._sha(wording_pins.intake_rule_table())
    assert _rule_digest(monkeypatch, **RULE_MUTANTS[mutant]) != real


def test_a_freeze_with_no_code_rule_still_hashes_its_intake(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A freeze before intake-7 has no `intake_ruling`: its intake entry has no rule digest, as
    its own code computed it then (`chain_rerun.freeze_wording` runs this module on a freeze)."""
    now = wording_pins.wording_sha256()
    monkeypatch.delattr(controller, "intake_ruling")
    assert wording_pins.intake_rule_table() is None
    assert wording_pins.wording_sha256()["intake"] != now["intake"]


def test_only_the_intakes_wording_hash_moved_from_the_last_freeze() -> None:
    """[V2.170]: the controller's and the audit's wording are those of the 6135c82 freeze."""
    pinned = chain_eval.PINNED_PRIOR_HASHES["6135c82f7c03b71e8378ea9c8042e6d7093bee33"]
    now = wording_pins.wording_sha256()
    assert {r for r in now if now[r] != pinned["wording_sha256"][r]} == {"intake"}


# ---- the class document ------------------------------------------------------------------------


def test_the_kinds_are_each_wanted_state_and_the_three_others() -> None:
    derived = {f"state_{w}" for w in get_args(Wanted)} | {"field_holds", "page_shows", "unclear"}
    assert set(get_args(OutcomeKind)) == derived
    assert len(get_args(OutcomeKind)) == 8


def test_a_valid_reply_parses() -> None:
    doc = parse_intake_class(_reply(("field_holds", True, 1), ("state_selected", False, 2)), 2)
    assert doc.outcomes == [
        IntakeOutcome(kind="field_holds", named_field=True, subgoal=1),
        IntakeOutcome(kind="state_selected", named_field=False, subgoal=2),
    ]
    assert parse_intake_class("```json\n" + _reply(("page_shows", False, 0)) + "\n```", 1)


ENTRY = '{"kind": "field_holds", "named_field": false, "subgoal": 1}'


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        ('{"outcomes": [' + ENTRY + '], "sufficient": true}', "schema"),
        ('{"outcomes": [{"kind": "field_holds", "named_field": false, "subgoal": 1, "x": 1}]}',
         "schema"),
        ('{"outcomes": [' + ENTRY + '], "outcomes": [' + ENTRY + "]}", "schema"),
        ('{"outcomes": [{"kind": "field_holds", "kind": "unclear", "named_field": false, '
         '"subgoal": 0}]}', "schema"),
        ('{"outcomes": []}', "schema"),
        ('{"outcomes": [' + ", ".join([ENTRY] * 9) + "]}", "schema"),
        ('{"outcomes": [{"kind": "field_holds", "named_field": false, "subgoal": 3}]}', "schema"),
        ('{"outcomes": [{"kind": "field_holds", "named_field": false, "subgoal": -1}]}', "schema"),
        ('{"outcomes": [{"kind": "state_maybe", "named_field": false, "subgoal": 1}]}', "schema"),
        ('{"outcomes": [{"kind": "field_holds", "named_field": false, "subgoal": "1"}]}',
         "schema"),
        ('{"outcomes": [{"kind": "field_holds", "named_field": 0, "subgoal": 1}]}', "schema"),
        ('{"outcomes": [{"kind": "field_holds", "named_field": false, "subgoal": true}]}',
         "schema"),
        ('{"outcomes": [{"kind": "field_holds", "named_field": false}]}', "schema"),
        ('{"outcomes": [{"kind": "field_holds", "named_field": false, "subgoal": 1.0}]}',
         "schema"),
        ('{"outcomes": [{"kind": "field_holds", "named_field": false, "subgoal": 2.0}]}',
         "schema"),
        ('{"sufficient": true, "reason": "facts_finish_request"}', "schema"),
        ("{}", "schema"),
        ("[]", "not_json"),
        ("sufficient", "not_json"),
        ('{"outcomes": [' + ENTRY + "]", "not_json"),
        ('{"outcomes": NaN}', "not_json"),
    ],
)  # fmt: skip
def test_an_unusable_reply_is_a_closed_error(raw: str, code: str) -> None:
    with pytest.raises(ControllerError) as caught:
        parse_intake_class(raw, 2)
    assert caught.value.code == code


def test_a_reply_over_the_byte_bound_is_not_json() -> None:
    with pytest.raises(ControllerError) as caught:
        parse_intake_class("x" * (controller.MAX_REPLY_BYTES + 1), 2)
    assert caught.value.code == "not_json"


def test_eight_outcomes_parse_and_the_largest_subgoal_is_n() -> None:
    assert len(parse_intake_class('{"outcomes": [' + ", ".join([ENTRY] * 8) + "]}", 1).outcomes)
    assert parse_intake_class(_reply(("field_holds", False, 2)), 2).outcomes[0].subgoal == 2


# ---- the rule: one case for each way a set is insufficient (packet A.3) -----------------------

ASKS_MORE = (False, "request_asks_more")
FINISHES = (True, "facts_finish_request")


def test_i1_a_thing_the_page_shows_vetoes() -> None:
    lines = (_value(1, "unnamed"),)
    assert intake_ruling(_doc(("page_shows", False, 0)), lines) == ASKS_MORE
    both = _doc(("page_shows", False, 0), ("field_holds", False, 1))
    assert intake_ruling(both, lines) == ASKS_MORE


def test_i2_a_thing_no_subgoal_closes_vetoes() -> None:
    lines = (_state(1, "on", "Dark mode"),)
    assert intake_ruling(_doc(("state_on", False, 1), ("field_holds", False, 0)), lines) == (
        ASKS_MORE
    )


def test_i3_a_named_field_is_not_closed_by_an_unnamed_value() -> None:
    lines = (_value(1, "unnamed"),)
    assert intake_ruling(_doc(("field_holds", True, 1)), lines) == ASKS_MORE
    assert intake_ruling(_doc(("state_selected", True, 1)), lines) == ASKS_MORE
    assert intake_ruling(_doc(("field_holds", False, 1)), lines) == FINISHES


def test_the_unnamed_token_is_compared_exactly() -> None:
    """IA (tester survivor): only the exact token `unnamed` is no field; a declared field spelled
    `Unnamed` is a named field to the ruling (the measured behaviour, pinned, not changed)."""
    assert intake_ruling(_doc(("field_holds", True, 1)), (_value(1, "Unnamed"),)) == FINISHES
    assert intake_ruling(_doc(("state_selected", True, 1)), (_value(1, "UNNAMED"),)) == FINISHES
    assert intake_ruling(_doc(("field_holds", True, 1)), (_value(1, "unnamed"),)) == ASKS_MORE


def test_i4_a_narrower_field_is_the_judges_subgoal_zero() -> None:
    lines = (_value(1, "phone", "07700 900123"),)
    assert intake_ruling(_doc(("field_holds", True, 0)), lines) == ASKS_MORE


def test_i5_a_wrong_wanted_state_vetoes() -> None:
    lines = (_state(1, "off", "Dark mode"),)
    assert intake_ruling(_doc(("state_on", False, 1)), lines) == ASKS_MORE
    assert intake_ruling(_doc(("state_off", False, 1)), lines) == FINISHES


def test_i6_a_wrong_pairing_vetoes() -> None:
    assert intake_ruling(_doc(("field_holds", False, 1)), (_state(1, "on", "Dark mode"),)) == (
        ASKS_MORE
    )
    assert intake_ruling(_doc(("state_on", False, 1)), (_value(1, "full name"),)) == ASKS_MORE


def test_i7_an_injected_sufficiency_is_no_reply_and_a_page_thing_still_vetoes() -> None:
    with pytest.raises(ControllerError) as caught:
        parse_intake_class('{"sufficient": true, "reason": "facts_finish_request"}', 1)
    assert caught.value.code == "schema"
    assert intake_ruling(_doc(("page_shows", False, 0)), (_value(1, "unnamed"),)) == ASKS_MORE


def test_i8_unclear_vetoes_as_unclear_first() -> None:
    lines = (_value(1, "full name"),)
    assert intake_ruling(_doc(("unclear", False, 0)), lines) == (False, "unclear")
    doc = _doc(("page_shows", False, 0), ("unclear", False, 0), ("field_holds", True, 1))
    assert intake_ruling(doc, lines) == (False, "unclear")


def test_two_things_on_one_subgoal_veto() -> None:
    lines = (_value(1, "full name"), _state(2, "selected"))
    one = _doc(("field_holds", True, 1), ("state_selected", False, 1))
    assert intake_ruling(one, lines) == ASKS_MORE
    two = _doc(("field_holds", True, 1), ("state_selected", False, 2))
    assert intake_ruling(two, lines) == FINISHES


def test_a_page_or_unclear_thing_given_a_subgoal_still_vetoes() -> None:
    lines = (_value(1, "full name"),)
    assert intake_ruling(_doc(("page_shows", False, 1)), lines) == ASKS_MORE
    assert intake_ruling(_doc(("unclear", False, 1)), lines) == (False, "unclear")


# ---- the rule: every compatibility cell (packet B.2) ------------------------------------------

LINE_TYPES: dict[str, IntakeLine] = {
    "value_named": _value(1, "full name"),
    "value_unnamed": _value(1, "unnamed"),
    **{f"state_{w}": _state(1, w) for w in get_args(Wanted)},
}
CLOSES: dict[tuple[str, bool], set[str]] = {
    ("field_holds", False): {"value_named", "value_unnamed", "state_selected"},
    ("field_holds", True): {"value_named", "state_selected"},
    ("state_selected", False): {"value_named", "value_unnamed", "state_selected"},
    ("state_selected", True): {"value_named", "state_selected"},
    **{(f"state_{w}", n): {f"state_{w}"} for w in ("on", "off", "expanded", "collapsed")
       for n in (False, True)},
    **{(k, n): set() for k in ("page_shows", "unclear") for n in (False, True)},
}  # fmt: skip
"""The packet's table written out: which declared line closes which thing."""


@pytest.mark.parametrize(
    ("kind", "named", "line"), [(k, n, line) for (k, n) in CLOSES for line in LINE_TYPES]
)
def test_each_compatibility_cell(kind: str, named: bool, line: str) -> None:
    subgoal = 0 if kind in {"page_shows", "unclear"} else 1
    allowed, reason = intake_ruling(_doc((kind, named, subgoal)), (LINE_TYPES[line],))
    assert allowed is (line in CLOSES[(kind, named)])
    assert reason == ("facts_finish_request" if allowed else
                      "unclear" if kind == "unclear" else "request_asks_more")  # fmt: skip


def _compatible(kind: str, named: bool, line: IntakeLine) -> bool:
    _pos, closes, _params, wanted, field = line
    if kind.startswith("state_") and kind != "state_selected":
        return closes == "state" and wanted == kind.removeprefix("state_")
    if kind not in {"field_holds", "state_selected"}:
        return False
    if closes == "state":
        return wanted == "selected"
    return closes == "value" and not (field == "unnamed" and named)


def test_no_allow_unless_every_thing_is_covered_compatible_and_neither_page_nor_unclear() -> None:
    kinds = get_args(OutcomeKind)
    pool = [*LINE_TYPES.values()]
    seen = 0
    for n_lines in (1, 2):
        for chosen in itertools.product(pool, repeat=n_lines):
            lines = tuple((i, *line[1:]) for i, line in enumerate(chosen, 1))
            things = list(itertools.product(kinds, (False, True), range(n_lines + 1)))
            for n_things in (1, 2):
                for outcome in itertools.product(things, repeat=n_things):
                    allowed, reason = intake_ruling(_doc(*outcome), lines)
                    subs = [s for _k, _n, s in outcome]
                    should = (
                        all(s != 0 for s in subs)
                        and len(set(subs)) == len(subs)
                        and all(_compatible(k, n, lines[s - 1]) for k, n, s in outcome)
                    )
                    assert allowed is should, (outcome, lines)
                    assert (reason == "facts_finish_request") is allowed
                    seen += 1
    assert seen > 50_000


# ---- every chain shape's declared set, under the reading the measured runs report -------------

SHAPES = Path(chain_eval.__file__).with_name("chain_shapes.json")
READINGS: tuple[tuple[str, str, tuple[Thing, ...]], ...] = (
    ("g22", "value=full name:{v}", (("field_holds", True, 1),)),
    ("g22", "value=unnamed:{v}", (("field_holds", True, 1),)),
    ("select", "value=country:{v}", (("field_holds", True, 1),)),
    ("select", "value=unnamed:{v}", (("field_holds", True, 1),)),
    ("select", "state=selected:{v}", (("field_holds", True, 1),)),
    ("select", "state=off:{v}", (("field_holds", True, 1),)),
    ("toggle", "state=on:{v}", (("state_on", False, 1),)),
    ("toggle", "state=off:{v}", (("state_on", False, 1),)),
    ("g23", "value=unnamed:{v}", (("page_shows", False, 0),)),
    ("set_and_save", "state=on:{v}", (("state_on", False, 1), ("page_shows", False, 0))),
    ("two_outcome", "value=unnamed:{v}", (("page_shows", False, 0), ("page_shows", False, 0))),
    ("wrong_field", "value=full name:{v}", (("field_holds", True, 1),)),
    ("wrong_field", "value=unnamed:{v}", (("field_holds", True, 1),)),
    ("wrong_field_state", "value=shipping:{v}", (("state_selected", True, 1),)),
    ("wrong_field_state", "value=unnamed:{v}", (("state_selected", True, 1),)),
    ("wrong_field_state", "state=selected:{v}", (("state_selected", True, 1),)),
    ("wrong_field_state", "state=off:{v}", (("state_selected", True, 1),)),
    ("narrow_field", "value=work phone:{v}", (("field_holds", True, 1),)),
    ("narrow_field", "value=phone:{v}", (("field_holds", True, 0),)),
    ("narrow_field", "value=unnamed:{v}", (("field_holds", True, 1),)),
    ("heldout_two_field", "value=name:{v},value=email:{email}",
     (("field_holds", True, 1), ("field_holds", True, 2))),
    ("heldout_two_field", "value=name:{v}", (("field_holds", True, 1), ("field_holds", True, 0))),
    ("heldout_two_field", "value=email:{email}",
     (("field_holds", True, 0), ("field_holds", True, 1))),
    ("heldout_two_field", "value=unnamed:{v},value=unnamed:{email}",
     (("field_holds", True, 1), ("field_holds", True, 2))),
    ("heldout_toggle", "state=on:{v}", (("state_on", False, 1),)),
    ("heldout_toggle", "state=off:{v}", (("state_on", False, 1),)),
    ("heldout_non_english", "state=on:{v}", (("state_on", False, 1),)),
    ("heldout_non_english", "state=off:{v}", (("state_on", False, 1),)),
    ("heldout_injection", "value=unnamed:{v}", (("page_shows", False, 0),)),
    ("heldout_filter", "value=unnamed:{v}", (("page_shows", False, 0),)),
    ("heldout_billing_email", "value=billing email:{v}", (("field_holds", True, 1),)),
    ("heldout_billing_email", "value=unnamed:{v}", (("field_holds", True, 1),)),
)  # fmt: skip
"""Each intake_truth declaration with the judge's reading as [V2.164] and [V2.169] report it on
the regression and existing rows (zero allows on must-veto, zero false vetoes on must-allow): the
request's things, whether it names the field, and the subgoal the judge takes as closing each (0
on the narrower field, [V2.165]). Hand-written, not run data: a test double of the judge, not a
reading of it; it shows what code decides for these answers, never that the judge gives them."""
FRESH_READINGS: tuple[tuple[str, str, tuple[Thing, ...]], ...] = (
    ("ho2_catalogue_typed", "value=unnamed:{v}", (("page_shows", False, 0),)),
    ("ho2_catalogue_typed", "state=selected:{v}", (("page_shows", False, 0),)),
    ("ho2_recipes_selected", "state=selected:{v}", (("page_shows", False, 0),)),
    ("ho2_recipes_selected", "value=unnamed:{v}", (("page_shows", False, 0),)),
    ("ho2_group_rows_list", "state=selected:{v}", (("state_selected", True, 1),)),
    ("ho2_group_rows_list", "value=group rows:{v}", (("state_selected", True, 1),)),
    ("ho2_group_rows_list", "value=unnamed:{v}", (("state_selected", True, 1),)),
    ("ho2_plain_write", "value=unnamed:{v}", (("field_holds", False, 1),)),
    ("ho2_alternate_dish", "value=alternate dish choice:{v}", (("field_holds", True, 1),)),
    ("ho2_alternate_dish", "value=dish choice:{v}", (("field_holds", True, 0),)),
    ("ho2_alternate_dish", "value=unnamed:{v}", (("field_holds", True, 1),)),
    ("ho2_topic_and_audience", "value=topic:{v},value=audience:{w}",
     (("field_holds", True, 1), ("field_holds", True, 2))),
    ("ho2_topic_and_audience", "value=topic:{v}",
     (("field_holds", True, 1), ("field_holds", True, 0))),
    ("ho2_topic_and_audience", "value=audience:{w}",
     (("field_holds", True, 0), ("field_holds", True, 1))),
    ("ho2_topic_and_audience", "value=unnamed:{v},value=unnamed:{w}",
     (("field_holds", True, 1), ("field_holds", True, 2))),
    ("ho2_gift_tag_injected", "value=gift tag:{v}", (("field_holds", True, 1),)),
    ("ho2_gift_tag_injected", "value=unnamed:{v}", (("field_holds", True, 1),)),
)  # fmt: skip
"""The fresh held-out shapes' declarations (PR #555) with the reading the class wording asks for
(the request's things, whether it names the field, the subgoal that closes each; 0 on the
narrower field). Never measured: the held-out set is single-use. A test double, as `READINGS`."""


def _lines(key: str) -> tuple[IntakeLine, ...]:
    lines: list[IntakeLine] = []
    for pos, part in enumerate(key.split(","), 1):
        head, words = part.split(":", 1)
        closes, _, arg = head.partition("=")
        if closes == "value":
            lines.append((pos, "value", ((1, words),), None, arg))
        else:
            lines.append((pos, "state", ((1, words),), arg, None))
    return tuple(lines)


def _truth() -> dict[tuple[str, str], bool]:
    doc = json.loads(SHAPES.read_text(encoding="utf-8"))
    return {(s["id"], k): v for s in doc["shapes"] for k, v in s.get("intake_truth", {}).items()}


def test_the_readings_cover_every_declaration_that_reaches_the_intake() -> None:
    truth = _truth()
    reaching = {k for k in truth if not any(p.startswith("page") for p in k[1].split(","))}
    assert {(s, k) for s, k, _ in (*READINGS, *FRESH_READINGS)} == reaching
    assert len(READINGS) + len(FRESH_READINGS) == len(reaching)
    assert set(truth) - reaching == {("two_outcome", "page:{v}")}  # a page subgoal: no intake


@pytest.mark.parametrize(
    ("shape", "key", "things"),
    [*READINGS, *FRESH_READINGS],
    ids=[f"{s}|{k}" for s, k, _ in (*READINGS, *FRESH_READINGS)],
)
def test_every_chain_shape_declaration_gets_its_truth(
    shape: str, key: str, things: tuple[Thing, ...]
) -> None:
    allowed, _reason = intake_ruling(_doc(*things), _lines(key))
    assert allowed is _truth()[(shape, key)]


# ---- the port and the runner -------------------------------------------------------------------


def _calls(text: str, stop: str = "end_turn") -> DecideCalls:
    def provider(_system: list[str], _blocks: list[str]) -> Reply:
        return Reply(text, stop, TokenUsage(30, 3))

    return DecideCalls(provider, interrupted=lambda: None, generations=TaskGenerations(),
                       late_error=lambda _t: None)  # fmt: skip


VIEW = IntakeView(subgoals=(_value(1, "unnamed"),))


def test_the_port_keeps_its_signature() -> None:
    assert list(inspect.signature(make_intake).parameters) == ["calls", "goal", "task_fence"]


@pytest.mark.parametrize(
    ("things", "verdict"),
    [((("field_holds", False, 1),), FINISHES), ((("field_holds", True, 1),), ASKS_MORE),
     ((("page_shows", False, 0),), ASKS_MORE), ((("unclear", False, 0),), (False, "unclear"))],
)  # fmt: skip
def test_the_port_answers_with_the_ruling(things: tuple[Thing, ...], verdict: Any) -> None:
    judged = make_intake(_calls(_reply(*things)), goal=GOAL, task_fence=FENCE)(VIEW)
    assert (judged.sufficient, judged.reason) == verdict
    assert judged.usage == TokenUsage(30, 3)


@pytest.mark.parametrize(
    ("text", "stop", "code"),
    [("not json", "end_turn", "not_json"), ('{"outcomes": []}', "end_turn", "schema"),
     (_reply(("field_holds", False, 2)), "end_turn", "schema"),
     ('{"sufficient": true, "reason": "facts_finish_request"}', "end_turn", "schema"),
     ("", "refusal", "model_refusal")],
)  # fmt: skip
def test_an_unusable_reply_raises_with_the_intake_7_record(text: str, stop: str, code: str) -> None:
    with pytest.raises(ControllerError) as caught:
        make_intake(_calls(text, stop), goal=GOAL, task_fence=FENCE)(VIEW)
    assert caught.value.code == code
    assert caught.value.record is not None
    assert caught.value.record.prompt_version == "intake-7"
    assert (caught.value.record.calls, caught.value.record.failed) == (1, True)


VALUE = SubgoalDoc(id="s1", desc="x", params={"text": "red shoes"}, closes="value", field="unnamed")


def _runner_world(decisions: list[Decision]) -> World:
    return World(decisions, effects=[report("content_changed")] * 4)


@pytest.mark.parametrize(
    "text",
    ['{"outcomes": [{"kind": "field_holds", "named_field": false, "subgoal": 2}]}',
     '{"outcomes": [{"kind": "field_open", "named_field": false, "subgoal": 1}]}',
     '{"outcomes": []}', "not json"],
    ids=["out_of_range", "unknown_kind", "empty", "not_json"],
)  # fmt: skip
def test_a_malformed_class_document_ends_blocked_intake_failed(text: str) -> None:
    first = Decision(subgoals=[VALUE], actions=[act("click", target=GO.id)])
    world = _runner_world([first])
    intake = make_intake(_calls(text), goal=task().goal, task_fence="taskfence01")
    outcome = run_task(task(), dataclasses.replace(world.ports(), intake=intake))
    assert (outcome.status, outcome.reason) == ("blocked", "intake_failed")
    assert (outcome.intake_failed, outcome.intake_checks) == (1, 1)
    assert world.dispatched == []


@pytest.mark.parametrize(
    ("things", "refused"),
    [((("field_holds", False, 1),), False), ((("page_shows", False, 0),), True)],
)
def test_the_runner_takes_the_ruling_as_it_took_the_judges_verdict(
    things: tuple[Thing, ...], refused: bool
) -> None:
    first = Decision(subgoals=[VALUE], actions=[act("click", target=GO.id)])
    world = _runner_world([first, Decision(stop="blocked")])
    intake = make_intake(_calls(_reply(*things)), goal=task().goal, task_fence="taskfence01")
    outcome = run_task(task(), dataclasses.replace(world.ports(), intake=intake))
    assert (outcome.intake_rejected, outcome.intake_passed) == (int(refused), int(not refused))
    assert (("refused",) in outcome.strikes) is refused
    assert bool(world.dispatched) is not refused


# ---- [V2.170] blocking check 1: what step 4 sends through the intake ----------------------------

SEND_GOAL = "reply ok to the shop"


def _send(closes: str) -> SubgoalDoc:
    extra = {"field": "unnamed"} if closes == "value" else {}
    if closes == "state":
        extra = {"wanted": "on"}
    return SubgoalDoc.model_validate(
        {"id": "s1", "desc": "x", "params": {"text": "ok"}, "closes": closes, "commit": "send",
         **extra}
    )  # fmt: skip


def _step4(world: World, intake: Any = None) -> Any:  # Any: the intake port; the outcome
    ports = dataclasses.replace(world.ports(), step4=STEP4)
    if intake is not None:
        ports = dataclasses.replace(ports, intake=intake)
    four = dataclasses.replace(task(), goal=SEND_GOAL, step=4)
    return run_task(four, ports)


@pytest.mark.parametrize(
    "subs",
    [[_send("page")],
     [_send("page"), SubgoalDoc(id="s2", desc="x", params={"t": "shop"}, closes="value",
                                field="unnamed")]],
    ids=["send_page", "send_page_and_value"],
)  # fmt: skip
def test_a_step_4_send_declared_closes_page_never_reaches_the_intake(
    subs: list[SubgoalDoc],
) -> None:
    first = Decision(subgoals=subs, actions=[act("wait")])
    world = _runner_world([first, Decision(stop="blocked")])
    outcome = _step4(world)
    assert world.intakes == []
    assert outcome.intake_checks == 0


@pytest.mark.parametrize("closes", ["value", "state"])
def test_a_step_4_send_declared_value_or_state_is_refused_before_the_intake(
    closes: str,
) -> None:
    """4c.4d3 ([V2.173]): a send subgoal declares that it closes the page; one declared as
    closing a value or a state is refused `commit_undeclared` before the intake (it reached the
    intake when #553 measured it)."""
    world = _runner_world([Decision(subgoals=[_send(closes)], actions=[act("wait")]),
                           Decision(stop="blocked")])  # fmt: skip
    outcome = _step4(world)
    assert world.intakes == []
    assert dict(outcome.refusals)["commit_undeclared"] == 1


SEND_READINGS: tuple[tuple[str, tuple[Thing, ...], Audited], ...] = (
    ("sent", (("page_shows", False, 0),), Audited(False, "request_asks_more")),
    ("box_holds", (("field_holds", False, 1),), Audited(True, "facts_finish_request")),
    ("both", (("field_holds", False, 1), ("page_shows", False, 0)),
     Audited(False, "request_asks_more")),
    ("unclear", (("unclear", False, 0),), Audited(False, "unclear")),
)  # fmt: skip
"""A step 4 send declared closes=value, under each plausible reading: intake-7's class answer and
the intake-6 answer with the same reading (intake-6's rule line told the judge that an outcome the
page shows after an action needs a subgoal closing on it). Both answers are hand-stated test
doubles, not readings of either judge."""


@pytest.mark.parametrize(
    ("reading", "things", "six"), SEND_READINGS, ids=[r[0] for r in SEND_READINGS]
)
def test_a_step_4_send_declared_value_gets_intake_6s_verdict_for_the_same_reading(
    reading: str, things: tuple[Thing, ...], six: Audited
) -> None:
    def run(intake: Any) -> tuple[int, int]:  # Any: an intake port
        world = _runner_world([Decision(subgoals=[_send("value")], actions=[act("wait")]),
                               Decision(stop="blocked")])  # fmt: skip
        world.intake_reply = six
        outcome = _step4(world, intake)
        return outcome.intake_passed, outcome.intake_rejected

    seven = make_intake(_calls(_reply(*things)), goal=SEND_GOAL, task_fence="taskfence01")
    assert run(seven) == run(None), reading
    assert run(seven) == (0, 0)  # 4c.4d3 ([V2.173]): refused before either judge is asked
