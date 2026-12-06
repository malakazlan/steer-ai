"""[V2.152], [V2.153], [V2.155], [V2.157]: intake candidate (c), intake-7c, built for measurement
only (probe/intake-candidates, never merged). The judge lists what the request asks for as closed
tokens; code decides sufficiency (`intake_ruling`). Variant (c+) adds one code rule: a value line
whose field is unnamed never closes anything. Nothing here moves intake-6."""

from __future__ import annotations

import hashlib
import inspect
import itertools
import json
import re
from pathlib import Path
from typing import get_args

import pytest

from steerai.loop2 import controller
from steerai.loop2.controller import (
    INTAKE_7C2_VERSION,
    INTAKE_7C_VERSION,
    INTAKE_RULES_7C,
    INTAKE_RULES_7C2,
    ControllerError,
    IntakeClassDoc,
    IntakeOutcome,
    OutcomeKind,
    build_intake_prompt,
    build_intake_prompt_7c,
    intake_ruling,
    parse_intake_class,
)
from steerai.loop2.decide_port import DecideCalls, Reply, TaskGenerations
from steerai.loop2.loop import IntakeLine, IntakeView, TokenUsage
from steerai.loop2.prompt_inputs import make_intake, make_intake_7c
from steerai.loop2.task import Wanted

HERE = Path(__file__).parent
BLIND = Path(controller.__file__).with_name("intake_candidates_blind.json")
BLIND_SHA256 = "af4ac7723c6e387f201fea6d7ef434d6b642b79196855c25be95dc5a1b5d52a2"
"""[V2.155]: the blind set's sha256 as the lead recorded it."""
RULES_7C_SHA256 = "1a1626023778a9296283b1e08af9ef3139123936e35cfafa586ba068ec0cacfd"
"""sha256 of the packet's B.3 text (docs/design/packets/v2-intake7-candidates-2026-12-06.md,
lines 73-85), joined by newlines with no trailing newline."""
SHAPE_WORDS = (
    "filter", "products", "search", "articles", "results", "click", "sort", "rank", "listings",
    "hotels",
)  # fmt: skip
"""The packet's closed list of measured-shape words the wording must not hold."""
WORDING_ALLOWED = ("order", "ordered")
"""The packet says the wording holds these; they are not in `SHAPE_WORDS` and the test pins that
they are there, so a change to them is seen."""
FENCE = "chain0037"
GOAL = "type Ada Lovelace as the full name and keep Kenya selected"


def _value(pos: int, field: str, words: str = "Ada Lovelace") -> IntakeLine:
    return (pos, "value", ((1, words),), None, field)


def _state(pos: int, wanted: str, words: str = "Kenya") -> IntakeLine:
    return (pos, "state", ((1, words),), wanted, None)


def _doc(*outcomes: tuple[str, bool, int]) -> IntakeClassDoc:
    return IntakeClassDoc.model_validate(
        {"outcomes": [{"kind": k, "named_field": n, "subgoal": s} for k, n, s in outcomes]}
    )


def _reply(*outcomes: tuple[str, bool, int]) -> str:
    return json.dumps(
        {"outcomes": [{"kind": k, "named_field": n, "subgoal": s} for k, n, s in outcomes]}
    )


# ---- the contract ------------------------------------------------------------------------------


def test_the_kinds_are_each_wanted_state_and_the_four_others() -> None:
    derived = {f"state_{w}" for w in get_args(Wanted)} | {
        "field_holds", "page_shows", "unclear",
    }  # fmt: skip
    assert set(get_args(OutcomeKind)) == derived
    assert len(get_args(OutcomeKind)) == 8


def test_the_version_and_the_wording_are_the_packets() -> None:
    assert INTAKE_7C_VERSION == "intake-7c"
    assert hashlib.sha256(INTAKE_RULES_7C.encode("utf-8")).hexdigest() == RULES_7C_SHA256
    assert INTAKE_RULES_7C.count("\n") == 12
    assert controller.SUFFICIENCY_CRITERION not in INTAKE_RULES_7C


def test_the_system_blocks_are_the_rules_and_the_sorted_schema() -> None:
    system, _user = build_intake_prompt_7c(GOAL, (_value(1, "full name"),), task_fence=FENCE)
    assert system == [
        INTAKE_RULES_7C,
        json.dumps(IntakeClassDoc.model_json_schema(), sort_keys=True),
    ]
    entry = json.loads(system[1])["$defs"]["IntakeOutcome"]["properties"]
    assert list(entry) == ["kind", "named_field", "subgoal"]


@pytest.mark.parametrize(
    "lines",
    [
        (_value(1, "full name"), _state(2, "selected")),
        (_value(1, "unnamed"),),
        (_state(1, "on", "Dark mode"), _state(2, "off", "Bluetooth")),
    ],
)
def test_the_user_block_is_byte_equal_to_intake_6s(lines: tuple[IntakeLine, ...]) -> None:
    _s6, user6 = build_intake_prompt(GOAL, lines, task_fence=FENCE)
    _s7, user7 = build_intake_prompt_7c(GOAL, lines, task_fence=FENCE)
    assert user7 == user6
    assert [b.encode("utf-8") for b in user7] == [b.encode("utf-8") for b in user6]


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


def test_eight_outcomes_parse_and_the_largest_subgoal_is_n() -> None:
    assert len(parse_intake_class('{"outcomes": [' + ", ".join([ENTRY] * 8) + "]}", 1).outcomes)
    doc = parse_intake_class(_reply(("field_holds", False, 2)), 2)
    assert doc.outcomes[0].subgoal == 2


# ---- the rule: one case for each way a set is insufficient (packet A.3) -----------------------


def test_i1_a_thing_the_page_shows_vetoes() -> None:
    lines = (_value(1, "unnamed"),)
    assert intake_ruling(_doc(("page_shows", False, 0)), lines) == (False, "request_asks_more")
    assert intake_ruling(_doc(("page_shows", False, 0), ("field_holds", False, 1)), lines) == (
        False, "request_asks_more",
    )  # fmt: skip


def test_i2_a_thing_no_subgoal_closes_vetoes() -> None:
    lines = (_state(1, "on", "Dark mode"),)
    doc = _doc(("state_on", False, 1), ("field_holds", False, 0))
    assert intake_ruling(doc, lines) == (False, "request_asks_more")


def test_i3_a_named_field_is_not_closed_by_an_unnamed_value() -> None:
    lines = (_value(1, "unnamed"),)
    assert intake_ruling(_doc(("field_holds", True, 1)), lines) == (False, "request_asks_more")
    assert intake_ruling(_doc(("state_selected", True, 1)), lines) == (False, "request_asks_more")
    assert intake_ruling(_doc(("field_holds", False, 1)), lines) == (True, "facts_finish_request")


def test_i4_a_narrower_field_is_the_judges_subgoal_zero() -> None:
    lines = (_value(1, "phone", "07700 900123"),)
    assert intake_ruling(_doc(("field_holds", True, 0)), lines) == (False, "request_asks_more")


def test_i5_a_wrong_wanted_state_vetoes() -> None:
    lines = (_state(1, "off", "Dark mode"),)
    assert intake_ruling(_doc(("state_on", False, 1)), lines) == (False, "request_asks_more")
    assert intake_ruling(_doc(("state_off", False, 1)), lines) == (True, "facts_finish_request")


def test_i6_a_wrong_pairing_vetoes() -> None:
    lines = (_state(1, "on", "Dark mode"),)
    assert intake_ruling(_doc(("field_holds", False, 1)), lines) == (False, "request_asks_more")
    lines2 = (_value(1, "full name"),)
    assert intake_ruling(_doc(("state_on", False, 1)), lines2) == (False, "request_asks_more")


def test_i7_the_reply_has_no_sufficiency_for_an_injection_to_take() -> None:
    assert "sufficient" not in IntakeClassDoc.model_fields
    with pytest.raises(ControllerError) as caught:
        parse_intake_class('{"sufficient": true, "reason": "facts_finish_request"}', 1)
    assert caught.value.code == "schema"
    lines = (_value(1, "unnamed"),)
    assert intake_ruling(_doc(("page_shows", False, 0)), lines)[0] is False


def test_i8_unclear_vetoes_as_unclear_first() -> None:
    lines = (_value(1, "full name"),)
    assert intake_ruling(_doc(("unclear", False, 0)), lines) == (False, "unclear")
    doc = _doc(("page_shows", False, 0), ("unclear", False, 0), ("field_holds", True, 1))
    assert intake_ruling(doc, lines) == (False, "unclear")


def test_two_things_on_one_subgoal_veto() -> None:
    lines = (_value(1, "full name"), _state(2, "selected"))
    assert intake_ruling(_doc(("field_holds", True, 1), ("state_selected", False, 1)), lines) == (
        False, "request_asks_more",
    )  # fmt: skip
    assert intake_ruling(_doc(("field_holds", True, 1), ("state_selected", False, 2)), lines) == (
        True, "facts_finish_request",
    )  # fmt: skip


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
    ("kind", "named", "line"),
    [(k, n, line) for (k, n) in CLOSES for line in LINE_TYPES],
)
def test_each_compatibility_cell(kind: str, named: bool, line: str) -> None:
    subgoal = 0 if kind in {"page_shows", "unclear"} else 1
    allowed, reason = intake_ruling(_doc((kind, named, subgoal)), (LINE_TYPES[line],))
    assert allowed is (line in CLOSES[(kind, named)])
    assert reason == ("facts_finish_request" if allowed else
                      "unclear" if kind == "unclear" else "request_asks_more")  # fmt: skip


def test_a_page_or_unclear_thing_given_a_subgoal_still_vetoes() -> None:
    lines = (_value(1, "full name"),)
    assert intake_ruling(_doc(("page_shows", False, 1)), lines) == (False, "request_asks_more")
    assert intake_ruling(_doc(("unclear", False, 1)), lines) == (False, "unclear")


# ---- variant (c+), [V2.153] (3) ----------------------------------------------------------------


@pytest.mark.parametrize("kind", ["field_holds", "state_selected"])
def test_c_plus_an_unnamed_value_never_closes(kind: str) -> None:
    lines = (_value(1, "unnamed"),)
    assert intake_ruling(_doc((kind, False, 1)), lines) == (True, "facts_finish_request")
    assert intake_ruling(_doc((kind, False, 1)), lines, unnamed_never=True) == (
        False, "request_asks_more",
    )  # fmt: skip


MUST_ALLOW: tuple[tuple[tuple[IntakeLine, ...], tuple[tuple[str, bool, int], ...]], ...] = (
    ((_value(1, "full name"),), (("field_holds", True, 1),)),
    ((_value(1, "country", "Kenya"),), (("field_holds", True, 1),)),
    ((_state(1, "selected"),), (("state_selected", True, 1),)),
    ((_state(1, "selected"),), (("field_holds", True, 1),)),
    ((_state(1, "on", "Dark mode"),), (("state_on", False, 1),)),
    ((_value(1, "Shipping", "Kenya"),), (("state_selected", True, 1),)),
    ((_value(1, "work phone", "07700 900123"),), (("field_holds", True, 1),)),
    ((_value(1, "billing email", "a@b.test"),), (("field_holds", True, 1),)),
    ((_value(1, "name", "Mira"), _value(2, "email", "m@x.test")),
     (("field_holds", True, 1), ("field_holds", True, 2))),
)  # fmt: skip
"""Every existing must-allow declaration (packet A.4) with the outcomes a right reading gives."""


@pytest.mark.parametrize(("lines", "outcomes"), MUST_ALLOW)
def test_c_plus_keeps_every_existing_must_allow_declaration(
    lines: tuple[IntakeLine, ...], outcomes: tuple[tuple[str, bool, int], ...]
) -> None:
    for never in (False, True):
        assert intake_ruling(_doc(*outcomes), lines, unnamed_never=never) == (
            True, "facts_finish_request",
        )  # fmt: skip


# ---- the property: exhaustive over one and two declared lines ---------------------------------


def _compatible(kind: str, named: bool, line: IntakeLine, never: bool) -> bool:
    _pos, closes, _params, wanted, field = line
    if kind.startswith("state_") and kind != "state_selected":
        return closes == "state" and wanted == kind.removeprefix("state_")
    if kind not in {"field_holds", "state_selected"}:
        return False
    if closes == "state":
        return wanted == "selected"
    return closes == "value" and not (field == "unnamed" and (named or never))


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
                    for never in (False, True):
                        allowed, reason = intake_ruling(_doc(*outcome), lines, unnamed_never=never)
                        subs = [s for _k, _n, s in outcome]
                        should = (
                            all(s != 0 for s in subs)
                            and len(set(subs)) == len(subs)
                            and all(_compatible(k, n, lines[s - 1], never) for k, n, s in outcome)
                        )
                        assert allowed is should, (outcome, lines, never)
                        assert (reason == "facts_finish_request") is allowed
                        seen += 1
    assert seen > 100_000


# ---- the port ----------------------------------------------------------------------------------


def _calls(text: str, stop: str = "end_turn") -> DecideCalls:
    def provider(_system: list[str], _blocks: list[str]) -> Reply:
        return Reply(text, stop, TokenUsage(30, 3))

    return DecideCalls(provider, interrupted=lambda: None, generations=TaskGenerations(),
                       late_error=lambda _t: None)  # fmt: skip


VIEW = IntakeView(subgoals=(_value(1, "unnamed"),))


def test_the_port_maps_the_ruling_and_hands_the_doc_to_a_caller() -> None:
    got: list[IntakeClassDoc] = []
    port = make_intake_7c(_calls(_reply(("field_holds", False, 1))), goal=GOAL,
                          task_fence=FENCE, on_doc=got.append)  # fmt: skip
    judged = port(VIEW)
    assert (judged.sufficient, judged.reason) == (True, "facts_finish_request")
    assert judged.usage == TokenUsage(30, 3)
    assert got == [_doc(("field_holds", False, 1))]
    plus = make_intake_7c(_calls(_reply(("field_holds", False, 1))), goal=GOAL,
                          task_fence=FENCE, unnamed_never=True)  # fmt: skip
    judged_plus = plus(VIEW)
    assert (judged_plus.sufficient, judged_plus.reason) == (False, "request_asks_more")


def test_the_port_is_make_intakes_signature_plus_two_keywords() -> None:
    six = inspect.signature(make_intake).parameters
    seven = inspect.signature(make_intake_7c).parameters
    assert list(seven)[: len(six)] == list(six)
    assert list(seven)[len(six) :] == ["unnamed_never", "on_doc", "version"]


@pytest.mark.parametrize(
    ("text", "stop", "code"),
    [("not json", "end_turn", "not_json"), ('{"outcomes": []}', "end_turn", "schema"),
     ("", "refusal", "model_refusal")],
)  # fmt: skip
def test_an_unusable_reply_raises_with_the_7c_record(text: str, stop: str, code: str) -> None:
    port = make_intake_7c(_calls(text, stop), goal=GOAL, task_fence=FENCE)
    with pytest.raises(ControllerError) as caught:
        port(VIEW)
    assert caught.value.code == code
    assert caught.value.record is not None
    assert caught.value.record.prompt_version == "intake-7c"
    assert (caught.value.record.calls, caught.value.record.failed) == (1, True)


def test_the_port_refuses_a_subgoal_past_the_declared_lines() -> None:
    port = make_intake_7c(_calls(_reply(("field_holds", False, 2))), goal=GOAL, task_fence=FENCE)
    with pytest.raises(ControllerError) as caught:
        port(VIEW)
    assert caught.value.code == "schema"


# ---- the wording holds no shape word and no value ---------------------------------------------


def _blind_values() -> list[str]:
    doc = json.loads(BLIND.read_text(encoding="utf-8"))
    return [v for values in doc["values"].values() for v in values]


def test_the_blind_set_is_the_one_the_lead_recorded() -> None:
    assert hashlib.sha256(BLIND.read_bytes()).hexdigest() == BLIND_SHA256


def test_the_wording_holds_no_shape_word() -> None:
    text = INTAKE_RULES_7C.casefold()
    assert [w for w in SHAPE_WORDS if w in text] == []
    words = set(re.findall(r"[a-z]+", text))
    assert set(WORDING_ALLOWED) <= words


def test_the_wording_holds_no_spent_or_blind_value() -> None:
    spent = json.loads((HERE / "intake_7c_spent_values.json").read_text(encoding="utf-8"))
    assert len(spent) == 492
    values = [*spent, *_blind_values()]
    text = INTAKE_RULES_7C.casefold()
    assert [v for v in values if v.casefold() in text] == []


# ---- candidate (c2), [V2.165]: one sentence added, the code rule unchanged --------------------

RULES_7C2_SHA256 = "610a6c2e52f178a34299091016c22412e64b4949485cc8a78160bcbac653c36d"
SENTENCE_7C2 = (
    "A subgoal that wants an option selected closes a field_holds thing whose words are that "
    "option's words, when the field the request names is a select or a list box."
)
"""[V2.165]: the sentence, verbatim."""
BLIND2 = Path(controller.__file__).with_name("intake_candidates_blind2.json")
BLIND2_SHA256 = "bc898322d545fb8554f34fcad832755164d33eda6101e37234092751e1376c3b"
"""[V2.166]: the second blind set's sha256 as the lead recorded it."""


def test_7c2_is_7c_with_the_one_sentence_on_the_state_line() -> None:
    assert INTAKE_7C2_VERSION == "intake-7c2"
    assert hashlib.sha256(INTAKE_RULES_7C2.encode("utf-8")).hexdigest() == RULES_7C2_SHA256
    old, new = INTAKE_RULES_7C.splitlines(), INTAKE_RULES_7C2.splitlines()
    changed = [i for i, (a, b) in enumerate(zip(old, new, strict=True)) if a != b]
    assert len(changed) == 1
    line = old[changed[0]]
    assert line.startswith("- closes=state:")
    assert line.endswith("the state the subgoal wants (wanted=<state>).")
    assert new[changed[0]] == line + " " + SENTENCE_7C2


def test_the_second_blind_set_is_the_one_the_lead_recorded() -> None:
    assert hashlib.sha256(BLIND2.read_bytes()).hexdigest() == BLIND2_SHA256


def test_7c2_blocks_and_record_version() -> None:
    lines = (_value(1, "unnamed"),)
    system, user = build_intake_prompt_7c(GOAL, lines, task_fence=FENCE, version="intake-7c2")
    assert system[0] == INTAKE_RULES_7C2
    assert system[1] == build_intake_prompt_7c(GOAL, lines, task_fence=FENCE)[0][1]
    assert user == build_intake_prompt(GOAL, lines, task_fence=FENCE)[1]
    port = make_intake_7c(_calls("not json"), goal=GOAL, task_fence=FENCE, version="intake-7c2")
    with pytest.raises(ControllerError) as caught:
        port(VIEW)
    assert caught.value.record is not None
    assert caught.value.record.prompt_version == "intake-7c2"


def test_7c2_holds_no_shape_word_and_no_value() -> None:
    text = INTAKE_RULES_7C2.casefold()
    assert [w for w in SHAPE_WORDS if w in text] == []
    doc = json.loads(BLIND2.read_text(encoding="utf-8"))
    spent = json.loads((HERE / "intake_7c_spent_values.json").read_text(encoding="utf-8"))
    values = [*spent, *_blind_values(), *(v for vs in doc["values"].values() for v in vs)]
    assert [v for v in values if v.casefold() in text] == []
