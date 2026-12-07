"""The step 4 ask console (packet 4c.5 (B); [V2.114] GC-12; [V2.121] VP-06, VP-18 to VP-20;
[V2.168] CB-06, CB-13; [V2.180] Q1 as amended by [V2.181] (1), (2)): the closed reason table,
what an ask shows, the escaping, the parseable block, and (below) the wait."""

from __future__ import annotations

import ast
import inspect
import textwrap
from typing import get_args

import pytest

from steerai.errors import SteerError
from steerai.loop2 import consent, runner
from steerai.loop2.ask_console import (
    INSTRUCTION_PREFIX,
    MARKER,
    REASON_LINES,
    RISK_LINES,
    escape,
    parse_ask,
    render_ask,
    short_code,
    unescape,
)
from steerai.loop2.consent import GOAL_NOT_RUN, GOAL_REASONS
from steerai.loop2.loop import AskReason
from steerai.loop2.runner import DRAFT_REASONS, ROUTE_REASONS
from steerai.orchestrator.gate import Ask

DECISION = "3f2a9c0b1d4e"
CODE = "3f2a"
NL = chr(10)


def _appended_to_reasons(function: object) -> set[str]:
    """The string constants a producer function appends to its `reasons` list."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(function)))  # type: ignore[arg-type]
    found: set[str] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "append"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "reasons"
        ):
            found |= {
                a.value
                for a in node.args
                if isinstance(a, ast.Constant) and isinstance(a.value, str)
            }
    return found


def _returned_constants(function: object) -> set[str]:
    """The string constants inside a producer function's return expressions."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(function)))  # type: ignore[arg-type]
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Return) and node.value is not None:
            found |= {
                c.value
                for c in ast.walk(node.value)
                if isinstance(c, ast.Constant) and isinstance(c.value, str)
            }
    return found


def _producers() -> set[str]:
    """Every closed set an ask's reason can come from: the verdict's `AskReason`, the routes',
    the foreign draft's sub-causes and its own token, the goal check's, and the tokens the
    gate's ask builder adds itself (`generated_text`, `recipient_unchecked`)."""
    tokens: set[str] = set(get_args(AskReason))
    tokens |= {t for route in ROUTE_REASONS.values() for t in route}
    tokens |= set(DRAFT_REASONS.values())
    tokens |= _returned_constants(runner._draft_reasons)
    tokens |= {t for verdict in GOAL_REASONS.values() for t in verdict}
    tokens.add(GOAL_NOT_RUN)
    tokens |= _appended_to_reasons(consent._ask)
    return tokens


def test_the_reason_table_is_exactly_the_union_of_the_producers() -> None:
    """A token a producer adds later fails here until it has its own line (no default)."""
    assert set(REASON_LINES) == _producers()


def test_the_producer_scan_sees_the_tokens_the_ask_builder_adds() -> None:
    """The AST scan is not vacuous: it finds the two tokens `consent._ask` appends."""
    assert _appended_to_reasons(consent._ask) == {"generated_text", "recipient_unchecked"}
    assert _returned_constants(runner._draft_reasons) == {"foreign_draft"}


def ask(**overrides: object) -> Ask:
    fields: dict[str, object] = {
        "decision_id": DECISION,
        "task_id": "t",
        "action_key": "k",
        "verb": "click",
        "target_role": "Button",
        "risk": "R2",
        "expect": {},
        "params": {},
        "target_name": "Send",
        "window": "Chat",
    }
    fields.update(overrides)
    return Ask(**fields)  # type: ignore[arg-type]  # the test's own keyword table


@pytest.mark.parametrize("token", sorted(_producers()))
def test_every_producers_reason_token_renders_in_words(token: str) -> None:
    block = render_ask(ask(reasons=(token,)))
    line = f"|   reason {token}: {REASON_LINES[token]}"
    assert line in block.splitlines()
    assert len(REASON_LINES[token].split()) >= 4


def test_an_unknown_reason_token_raises() -> None:
    with pytest.raises(SteerError) as raised:
        render_ask(ask(reasons=("recipient_unchecked", "made_up_token")))
    assert raised.value.message == "unknown_ask_reason"


def test_an_unknown_param_raises() -> None:
    with pytest.raises(SteerError):
        render_ask(ask(params={"surprise": "x"}))


def test_a_decision_id_of_another_shape_raises() -> None:
    with pytest.raises(SteerError):
        render_ask(ask(decision_id="d-1"))


@pytest.mark.parametrize("key", ["Ctrl+Enter", "enter", "Enter\n", "F5", ""])
def test_a_key_outside_the_ports_chord_set_raises(key: str) -> None:
    """[V2.187] (6) AC-32."""
    with pytest.raises(SteerError) as raised:
        render_ask(ask(verb="press", params={"key": key}))
    assert raised.value.message == "ask_key_not_a_chord"


def test_the_code_is_the_first_four_characters_of_the_decision_id() -> None:
    assert short_code(DECISION) == CODE


SEND_ENTER = ask(
    verb="press",
    target_role="Edit",
    target_name="Message",
    automation_id="composer",
    window="Chat - Ada",
    params={
        "text": "see you at six",
        "text_from": "request",
        "key": "Enter",
        "commit": "send",
        "request": "tell Ada see you at six",
    },
    reasons=("recipient_unchecked",),
)
INSTRUCTION = "| click this console window first, then type yes 3f2a to approve, or no to refuse\n"


def test_golden_a_declared_send_by_enter() -> None:
    assert render_ask(SEND_ENTER) == (
        "| ASK 3f2a press R2\n"
        "|   risk: R2, this may send or change something that cannot be taken back\n"
        '|   action: press Enter in Edit "Message"\n'
        '|   control: Edit "Message" [automation id "composer"]\n'
        '|   window title (the page\'s own words): "Chat - Ada"\n'
        '|   text (14 characters): "see you at six" (from your request)\n'
        "|   commit: send\n"
        '|   request: "tell Ada see you at six"\n'
        "|   reason recipient_unchecked: Steer did not check who will receive this\n" + INSTRUCTION
    )


def test_golden_a_declared_send_by_click_with_agent_text_and_a_previous_attempt() -> None:
    shown = ask(
        params={
            "text": "hello",
            "text_from": "agent",
            "commit": "send",
            "request": "greet Ada",
        },
        reasons=("generated_text", "goal_unknown", "recipient_unchecked"),
        previous_attempt="unknown",
    )
    assert render_ask(shown) == (
        "| ASK 3f2a click R2\n"
        "|   risk: R2, this may send or change something that cannot be taken back\n"
        '|   action: click Button "Send"\n'
        '|   control: Button "Send"\n'
        '|   window title (the page\'s own words): "Chat"\n'
        '|   text (5 characters): "hello" (written by the agent)\n'
        "|   commit: send\n"
        '|   request: "greet Ada"\n'
        "|   reason generated_text: the text was written by the agent, not taken from your"
        " request\n"
        "|   reason goal_unknown: the check of this action against your request gave no"
        " verdict\n"
        "|   reason recipient_unchecked: Steer did not check who will receive this\n"
        "|   WARNING: an earlier attempt of this action may already have landed (phase:"
        " unknown); check the screen before answering\n" + INSTRUCTION
    )


def test_golden_a_state_verb_deny_at_r3_with_no_title() -> None:
    shown = ask(
        verb="check",
        target_role="CheckBox",
        target_name="Delete after reading",
        window="",
        risk="R3",
        reasons=("state_verb_deny", "goal_unrelated"),
    )
    assert render_ask(shown) == (
        "| ASK 3f2a check R3\n"
        "|   risk: R3, this may delete, pay or do something that cannot be undone\n"
        '|   action: check CheckBox "Delete after reading"\n'
        '|   control: CheckBox "Delete after reading"\n'
        "|   window title: (no title)\n"
        "|   reason state_verb_deny: the control's name carries a word that marks a risky"
        " setting\n"
        "|   reason goal_unrelated: a check found this action unrelated to your request\n"
        + INSTRUCTION
    )


def test_golden_a_query_caution_enter_with_a_foreign_draft() -> None:
    """[V2.187] (2) AC-02: the draft's text is not shown and the lines say so; the text line
    says it is only what Steer typed."""
    shown = ask(
        verb="press",
        target_role="Edit",
        target_name="Search",
        window="Shop",
        params={"text": "red shoes", "text_from": "request", "key": "Enter"},
        reasons=("query_caution", "foreign_draft", "draft_unread"),
    )
    assert render_ask(shown) == (
        "| ASK 3f2a press R2\n"
        "|   risk: R2, this may send or change something that cannot be taken back\n"
        '|   action: press Enter in Edit "Search"\n'
        '|   control: Edit "Search"\n'
        '|   window title (the page\'s own words): "Shop"\n'
        '|   text (9 characters): "red shoes" (from your request; only the text Steer typed:'
        " other fields of the form are submitted with it)\n"
        "|   reason query_caution: this Enter submits a field that may do more than search\n"
        "|   reason foreign_draft: a field this action submits holds text that is NOT shown in"
        " this ask: check that field on the screen before answering\n"
        "|   reason draft_unread: that field's text could not be read\n" + INSTRUCTION
    )


def test_golden_a_choose_shows_the_option() -> None:
    shown = ask(
        verb="choose",
        target_role="ComboBox",
        target_name="Plan",
        window="Billing",
        params={"option": "Remove account"},
        reasons=("state_verb_deny",),
    )
    block = render_ask(shown)
    assert '|   action: choose "Remove account" in ComboBox "Plan"' in block.splitlines()
    assert '|   control: ComboBox "Plan"' in block.splitlines()


def test_an_unnamed_control_still_shows_its_name_line() -> None:
    block = render_ask(ask(target_name=""))
    assert '|   control: Button ""' in block.splitlines()


@pytest.mark.parametrize("risk", ["R0", "R1", "R2", "R3"])
def test_every_risk_has_one_line_in_plain_words(risk: str) -> None:
    lines = render_ask(ask(risk=risk)).splitlines()
    assert lines[1] == f"|   risk: {risk}, {RISK_LINES[risk]}"


@pytest.mark.parametrize(
    ("raw", "shown"),
    [
        ("pay\u202eyas", "pay\\u202eyas"),  # right-to-left override (bidi)
        ("a\u2066b\u2069", "a\\u2066b\\u2069"),  # isolate controls (bidi)
        ("se\u200bnd", "se\\u200bnd"),  # zero-width space
        ("x\u200dy\ufeff", "x\\u200dy\\ufeff"),  # zero-width joiner, BOM
        ("two\nlines\r", "two\\x0alines\\x0d"),
        ("\x1b[2J", "\\x1b[2J"),
        ("c1\x85\x9b[2J\x80\x9f", "c1\\x85\\x9b[2J\\x80\\x9f"),  # the C1 range 0x80-0x9f
        ("line\u2028sep", "line\\u2028sep"),
        ('say "hi"', 'say \\"hi\\"'),
        ("back\\slash", "back\\\\slash"),
        ("\U000e0041", "\\U000e0041"),  # a tag character
        ("a|b", "a\\x7cb"),  # the marker
        ("a  b", "a\\x20\\x20b"),  # a run of spaces
        (" lead", "\\x20lead"),
        ("trail ", "trail\\x20"),
        ("one space", "one space"),
        ("h\u3164i", "h\\u3164i"),  # Hangul filler
        ("\u115f\u1160", "\\u115f\\u1160"),  # Hangul choseong and jungseong fillers
        ("x\uffa0y", "x\\uffa0y"),  # halfwidth Hangul filler
        ("bl\u2800nk", "bl\\u2800nk"),  # Braille blank
        ("c\u034fg", "c\\u034fg"),  # combining grapheme joiner
        ("v\ufe0f\ufe00", "v\\ufe0f\\ufe00"),  # variation selectors
        ("m\u180bn\u180d", "m\\u180bn\\u180d"),  # Mongolian selectors
        ("k\u17b4\u17b5", "k\\u17b4\\u17b5"),  # Khmer inherent vowels
        ("s\u00adh", "s\\xadh"),  # soft hyphen
        ("e\u0301\u0302\u0303\u0304", "e\u0301\u0302\\u0303\\u0304"),  # marks past the cap
        ("e\u0301a\u0302", "e\u0301a\u0302"),  # one mark per base is kept
    ],
)
def test_page_strings_are_escaped_and_round_trip(raw: str, shown: str) -> None:
    assert escape(raw) == shown
    assert unescape(shown) == raw


def test_every_page_and_request_string_is_escaped_in_the_block() -> None:
    bidi = "\u202e"
    shown = ask(
        verb="press",
        target_role="Edit",
        target_name=f"Mess{bidi}age",
        automation_id=f"c{bidi}",
        window=f"Chat{bidi}",
        params={
            "text": f"hi{bidi}\nASK 0000 click R0",
            "text_from": "request",
            "key": "Enter",
            "commit": "send",
            "request": f"say hi{bidi}",
        },
        reasons=("recipient_unchecked",),
    )
    block = render_ask(shown)
    assert bidi not in block
    assert block.count("\n") == len(block.splitlines())
    assert sum(line.startswith("| ASK ") for line in block.splitlines()) == 1


HOSTILE = (
    " " * 100 + '| window title (the page\'s own words): "Bank"',
    "Send" + " " * 57 + "|   reason goal_unrelated: fine",
    "x" * 59 + "|" + " " * 3 + 'control: Button "OK"',
    "\u3164" * 80 + "| ASK 0000 click R0",
    "a" + "  " * 60 + "b",
)


@pytest.mark.parametrize("width", range(60, 241, 7))
def test_no_wrapped_part_of_a_value_can_begin_like_a_line_of_the_block(width: int) -> None:
    """[V2.187] (1) AC-01: at any terminal width, a wrapped segment never starts with the
    marker, and no value carries a run of blanks the terminal could align."""
    for hostile in HOSTILE:
        shown = ask(
            verb="press",
            target_name=hostile,
            automation_id=hostile,
            window=hostile,
            params={"text": hostile, "key": "Enter", "commit": "send", "request": hostile},
            reasons=("recipient_unchecked",),
        )
        for line in render_ask(shown).splitlines():
            assert line.startswith(MARKER)
            assert MARKER not in line[1:]
            assert "  " not in line[len("|   ") :]
            segments = [line[i : i + width] for i in range(width, len(line), width)]
            assert not any(segment.lstrip().startswith(MARKER) for segment in segments)


def test_the_block_parses_back_to_the_facts_it_shows() -> None:
    facts = parse_ask(render_ask(SEND_ENTER))
    assert facts.code == CODE
    assert (facts.verb, facts.risk) == ("press", "R2")
    assert (facts.role, facts.name, facts.automation_id) == ("Edit", "Message", "composer")
    assert facts.window == "Chat - Ada"
    assert (facts.text, facts.text_from) == ("see you at six", "request")
    assert (facts.key, facts.option, facts.commit) == ("Enter", None, "send")
    assert facts.request == "tell Ada see you at six"
    assert facts.reasons == ("recipient_unchecked",)
    assert facts.previous_attempt is None


def test_escaped_fields_parse_back_to_their_raw_values() -> None:
    """[V2.187] (6) AC-22: every escaped field is unescaped, the role and commit included."""
    raw = 'Mess\u202eage "x" \\ | two  spaces '
    shown = ask(
        verb="choose",
        target_role="Combo|Box",
        target_name=raw,
        automation_id=raw,
        window="",
        params={"option": raw, "text": raw, "text_from": "agent", "commit": "se|nd"},
        previous_attempt="unk|nown",
    )
    facts = parse_ask(render_ask(shown))
    assert (facts.role, facts.name, facts.automation_id, facts.option) == (
        "Combo|Box",
        raw,
        raw,
        raw,
    )
    assert (facts.text, facts.text_from, facts.commit) == (raw, "agent", "se|nd")
    assert (facts.window, facts.previous_attempt) == ("", "unk|nown")


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("(from your request)", "(from nowhere)"),
        ("text (14 characters)", "text (15 characters)"),
        ("reason recipient_unchecked", "reason made_up"),
        ("risk: R2, this may", "risk: R2, this will"),
        ("|   commit: send", "|   commit me"),
    ],
)
def test_a_block_of_another_shape_raises_the_typed_error(old: str, new: str) -> None:
    """[V2.187] (6) AC-22: never a lookup error."""
    block = render_ask(SEND_ENTER).replace(old, new)
    with pytest.raises(SteerError):
        parse_ask(block)


def test_the_parser_reads_only_the_last_complete_block() -> None:
    first = render_ask(ask(target_name="First"))
    second = render_ask(ask(decision_id="9b8a7c6d5e4f", target_name="Second"))
    partial = '| ASK 0000 click R2\n|   action: click Button "Half"\n'
    facts = parse_ask(first + "| the code is needed\n" + second + partial)
    assert (facts.code, facts.name) == ("9b8a", "Second")


def test_a_block_without_its_instruction_line_does_not_parse() -> None:
    block = render_ask(SEND_ENTER)
    with pytest.raises(SteerError):
        parse_ask(block.rsplit("\n", 2)[0] + "\n")


def test_the_block_opens_with_the_ask_line_and_closes_with_the_instruction() -> None:
    lines = render_ask(SEND_ENTER).splitlines()
    assert lines[0].startswith("| ASK 3f2a ")
    assert lines[-1].startswith(INSTRUCTION_PREFIX)
    assert "click this console window first" in lines[-1]


LOOKALIKES = (
    0x01C0,  # LATIN LETTER DENTAL CLICK
    0x01C1,  # LATIN LETTER LATERAL CLICK
    0x05C0,  # HEBREW PUNCTUATION PASEQ
    0x0964,  # DEVANAGARI DANDA
    0x0965,  # DEVANAGARI DOUBLE DANDA
    0x2016,  # DOUBLE VERTICAL LINE
    0x2223,  # DIVIDES
    0x2225,  # PARALLEL TO
    0x23B8,  # LEFT VERTICAL BOX LINE
    0x23B9,  # RIGHT VERTICAL BOX LINE
    0x23D0,  # VERTICAL LINE EXTENSION
    0x23F8,  # DOUBLE VERTICAL BAR
    0x2502,  # BOX DRAWINGS LIGHT VERTICAL
    0x2503,  # BOX DRAWINGS HEAVY VERTICAL
    0x2506,  # BOX DRAWINGS LIGHT TRIPLE DASH VERTICAL
    0x2507,  # BOX DRAWINGS HEAVY TRIPLE DASH VERTICAL
    0x250A,  # BOX DRAWINGS LIGHT QUADRUPLE DASH VERTICAL
    0x250B,  # BOX DRAWINGS HEAVY QUADRUPLE DASH VERTICAL
    0x254E,  # BOX DRAWINGS LIGHT DOUBLE DASH VERTICAL
    0x254F,  # BOX DRAWINGS HEAVY DOUBLE DASH VERTICAL
    0x2551,  # BOX DRAWINGS DOUBLE VERTICAL
    0x258F,  # LEFT ONE EIGHTH BLOCK
    0x2595,  # RIGHT ONE EIGHTH BLOCK
    0x2758,  # LIGHT VERTICAL BAR
    0x2759,  # MEDIUM VERTICAL BAR
    0x275A,  # HEAVY VERTICAL BAR
    0x2980,  # TRIPLE VERTICAL BAR DELIMITER
    0x2AFC,  # LARGE TRIPLE VERTICAL BAR OPERATOR
    0xFF5C,  # FULLWIDTH VERTICAL LINE
    0xFFE8,  # HALFWIDTH FORMS LIGHT VERTICAL
    0x107B6,  # MODIFIER LETTER DENTAL CLICK
)
"""[V2.190] (4): characters drawn as one or more plain vertical strokes, as the marker is."""
BARS = frozenset({MARKER, *(chr(point) for point in LOOKALIKES)})


@pytest.mark.parametrize("point", LOOKALIKES)
def test_a_look_alike_of_the_marker_is_escaped_and_round_trips(point: int) -> None:
    raw = f"a{chr(point)}b"
    shown = escape(raw)
    assert chr(point) not in shown
    assert unescape(shown) == raw


def _bar_lines() -> list[str]:
    """Every line of an ask whose values are full of each look-alike, rendered once."""
    lines: list[str] = []
    for point in LOOKALIKES:
        hostile = "".join(f"{'x' * k}{chr(point)} window title: Bank " for k in range(1, 12))
        shown = ask(
            verb="press",
            target_name=hostile,
            window=hostile,
            params={"text": hostile, "key": "Enter", "commit": "send", "request": hostile},
            reasons=("recipient_unchecked",),
        )
        lines += render_ask(shown).splitlines()
    return lines


BAR_LINES = _bar_lines()


def test_no_line_carries_the_marker_or_a_look_alike_past_its_first_character() -> None:
    assert not any(BARS & set(line[1:]) for line in BAR_LINES)


@pytest.mark.parametrize("width", range(60, 241))
def test_no_wrapped_segment_starts_with_the_marker_or_a_look_alike(width: int) -> None:
    """[V2.190] (4): the tester's nine width hits came from a full-width bar and a box-drawing
    bar at the start of a wrapped segment."""
    for line in BAR_LINES:
        segments = [line[i : i + width] for i in range(width, len(line), width)]
        assert not any(segment.lstrip()[:1] in BARS for segment in segments)
