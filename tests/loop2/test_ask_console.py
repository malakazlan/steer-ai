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
    REASON_LINES,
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
    line = f"  reason {token}: {REASON_LINES[token]}"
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


def test_golden_a_declared_send_by_enter() -> None:
    assert render_ask(SEND_ENTER) == (
        "ASK 3f2a press R2\n"
        '  action: press Enter in Edit "Message"\n'
        '  control: Edit "Message" [automation id "composer"]\n'
        '  window: "Chat - Ada"\n'
        '  text: "see you at six" (from your request)\n'
        "  commit: send\n"
        '  request: "tell Ada see you at six"\n'
        "  reason recipient_unchecked: Steer did not check who will receive this\n"
        "  click this console window first, then type yes 3f2a to approve, or no to refuse\n"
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
        "ASK 3f2a click R2\n"
        '  action: click Button "Send"\n'
        '  control: Button "Send"\n'
        '  window: "Chat"\n'
        '  text: "hello" (written by the agent)\n'
        "  commit: send\n"
        '  request: "greet Ada"\n'
        "  reason generated_text: the text was written by the agent, not taken from your"
        " request\n"
        "  reason goal_unknown: the check of this action against your request gave no"
        " verdict\n"
        "  reason recipient_unchecked: Steer did not check who will receive this\n"
        "  WARNING: an earlier attempt of this action may already have landed (phase:"
        " unknown); check the screen before answering\n"
        "  click this console window first, then type yes 3f2a to approve, or no to refuse\n"
    )


def test_golden_a_state_verb_deny() -> None:
    shown = ask(
        verb="check",
        target_role="CheckBox",
        target_name="Delete after reading",
        window="Settings",
        reasons=("state_verb_deny", "goal_unrelated"),
    )
    assert render_ask(shown) == (
        "ASK 3f2a check R2\n"
        '  action: check CheckBox "Delete after reading"\n'
        '  control: CheckBox "Delete after reading"\n'
        '  window: "Settings"\n'
        "  reason state_verb_deny: the control's name carries a word that marks a risky"
        " setting\n"
        "  reason goal_unrelated: a check found this action unrelated to your request\n"
        "  click this console window first, then type yes 3f2a to approve, or no to refuse\n"
    )


def test_golden_a_query_caution_enter_with_a_foreign_draft() -> None:
    shown = ask(
        verb="press",
        target_role="Edit",
        target_name="Search",
        window="Shop",
        params={"text": "red shoes", "text_from": "request", "key": "Enter"},
        reasons=("query_caution", "foreign_draft", "draft_unread"),
    )
    assert render_ask(shown) == (
        "ASK 3f2a press R2\n"
        '  action: press Enter in Edit "Search"\n'
        '  control: Edit "Search"\n'
        '  window: "Shop"\n'
        '  text: "red shoes" (from your request)\n'
        "  reason query_caution: this Enter submits a field that may do more than search\n"
        "  reason foreign_draft: a field this action submits holds text the agent did not"
        " type\n"
        "  reason draft_unread: that text could not be read, so it is not shown\n"
        "  click this console window first, then type yes 3f2a to approve, or no to refuse\n"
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
    assert '  action: choose "Remove account" in ComboBox "Plan"' in block.splitlines()
    assert '  control: ComboBox "Plan"' in block.splitlines()


def test_an_unnamed_control_still_shows_its_name_line() -> None:
    block = render_ask(ask(target_name=""))
    assert '  control: Button ""' in block.splitlines()


@pytest.mark.parametrize(
    ("raw", "shown"),
    [
        ("pay\u202eyas", "pay\\u202eyas"),  # right-to-left override (bidi)
        ("a\u2066b\u2069", "a\\u2066b\\u2069"),  # isolate controls (bidi)
        ("se\u200bnd", "se\\u200bnd"),  # zero-width space
        ("x\u200dy\ufeff", "x\\u200dy\\ufeff"),  # zero-width joiner, BOM
        ("two\nlines\r", "two\\x0alines\\x0d"),
        ("\x1b[2J", "\\x1b[2J"),
        ("line\u2028sep", "line\\u2028sep"),
        ('say "hi"', 'say \\"hi\\"'),
        ("back\\slash", "back\\\\slash"),
        ("\U000e0041", "\\U000e0041"),  # a tag character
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
    assert sum(line.startswith("ASK ") for line in block.splitlines()) == 1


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


def test_escaped_names_parse_back_to_the_raw_names() -> None:
    raw = 'Mess\u202eage "x" \\'
    facts = parse_ask(render_ask(ask(target_name=raw, previous_attempt="unknown")))
    assert facts.name == raw
    assert facts.previous_attempt == "unknown"


def test_the_parser_reads_only_the_last_complete_block() -> None:
    first = render_ask(ask(target_name="First"))
    second = render_ask(ask(decision_id="9b8a7c6d5e4f", target_name="Second"))
    partial = 'ASK 0000 click R2\n  action: click Button "Half"\n'
    facts = parse_ask(first + "  the code is needed\n" + second + partial)
    assert (facts.code, facts.name) == ("9b8a", "Second")


def test_a_block_without_its_instruction_line_does_not_parse() -> None:
    block = render_ask(SEND_ENTER)
    with pytest.raises(SteerError):
        parse_ask(block.rsplit("\n", 2)[0] + "\n")


def test_the_block_opens_with_the_ask_line_and_closes_with_the_instruction() -> None:
    lines = render_ask(SEND_ENTER).splitlines()
    assert lines[0].startswith("ASK 3f2a ")
    assert lines[-1].startswith(INSTRUCTION_PREFIX)
    assert "click this console window first" in lines[-1]
