"""The step 4 ask console (packet 4c.5 (B); [V2.114] GC-12; [V2.121] VP-06, VP-18 to VP-20;
[V2.168] CB-06, CB-13; [V2.180] Q1 as amended by [V2.181] (1), (2)): the closed reason table,
what an ask shows, the escaping, the parseable block, and (below) the wait."""

from __future__ import annotations

import ast
import dataclasses
import inspect
import io
import queue
import textwrap
import threading
from dataclasses import dataclass, field
from typing import get_args

import pytest

from steerai.errors import SteerError
from steerai.loop2 import ask_console, consent, runner
from steerai.loop2.ask_console import (
    INSTRUCTION_PREFIX,
    MARKER,
    MAX_ANSWER_CHARS,
    POLL_S,
    READER_THREAD,
    REASON_LINES,
    RISK_LINES,
    AskConsole,
    LineReader,
    escape,
    parse_ask,
    process_reader,
    render_ask,
    short_code,
    unescape,
)
from steerai.loop2.consent import ASK_TIMEOUT_S, GOAL_NOT_RUN, GOAL_REASONS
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


# --- the wait: one reader, the kill before showing, the console's own timeout -----------------


@dataclass
class World:
    """A fake clock and the order of everything the console touches."""

    now: float = 0.0
    events: list[str] = field(default_factory=list)
    kill_at: float | None = None

    def clock(self) -> float:
        return self.now

    def killed(self) -> bool:
        self.events.append("kill_read")
        return self.kill_at is not None and self.now >= self.kill_at


@dataclass
class Lines:
    """A scripted reader: each line typed at a time on the fake clock; `get` advances the clock
    by its timeout when nothing arrives before then (no real waiting)."""

    world: World
    typed: list[tuple[float, str]] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)

    def drain(self) -> None:
        self.world.events.append("drain")
        while self.typed and self.typed[0][0] <= self.world.now:
            self.dropped.append(self.typed.pop(0)[1])

    def get(self, timeout_s: float) -> str | None:
        self.world.events.append("get")
        if self.typed and self.typed[0][0] <= self.world.now + timeout_s:
            at, line = self.typed.pop(0)
            self.world.now = max(self.world.now, at)
            return line
        self.world.now += timeout_s
        return None


class Screen(io.StringIO):
    def __init__(self, world: World) -> None:
        super().__init__()
        self.world = world

    def write(self, text: str) -> int:
        self.world.events.append("write")
        return super().write(text)


@dataclass
class Rig:
    world: World = field(default_factory=World)
    interactive: bool = True
    typed: list[tuple[float, str]] = field(default_factory=list)
    lines: Lines = field(init=False)
    screen: Screen = field(init=False)
    console: AskConsole = field(init=False)

    def __post_init__(self) -> None:
        self.lines = Lines(self.world, sorted(self.typed))
        self.screen = Screen(self.world)
        self.console = AskConsole(
            killed=self.world.killed,
            clock=self.world.clock,
            lines=self.lines,
            out=self.screen,
            interactive=lambda: self.interactive,
            on_open=lambda: self.world.events.append("open"),
            on_close=lambda: self.world.events.append("close"),
        )

    def type(self, at: float, line: str) -> None:
        self.lines.typed.append((at, line))
        self.lines.typed.sort()


def _closed(answer: str, decision_id: str = DECISION) -> bool:
    """G2: the console returns closed tokens only."""
    return answer in ("no", "unanswered", "killed", f"yes:{decision_id}")


def test_the_open_asks_code_answers_with_the_bound_yes() -> None:
    rig = Rig(typed=[(5.0, f"yes {CODE}\n")])
    assert rig.console(SEND_ENTER) == f"yes:{DECISION}"
    assert rig.screen.getvalue() == render_ask(SEND_ENTER)


def test_a_bare_no_answers_no() -> None:
    rig = Rig(typed=[(5.0, "no\n")])
    assert rig.console(SEND_ENTER) == "no"


def test_a_kill_set_before_the_ask_shows_nothing_and_answers_killed() -> None:
    """[V2.114] GC-12: the kill read comes before anything is rendered or written."""
    rig = Rig(typed=[(0.0, f"yes {CODE}\n")])
    rig.world.kill_at = 0.0
    assert rig.console(SEND_ENTER) == "killed"
    assert rig.screen.getvalue() == ""
    assert rig.world.events == ["kill_read"]


def test_a_kill_during_the_wait_answers_killed_within_the_poll() -> None:
    """[V2.135] Q18, B9: the kill source is the world's kill read, polled while waiting."""
    rig = Rig()
    rig.world.kill_at = 30.0
    assert rig.console(SEND_ENTER) == "killed"
    assert 30.0 <= rig.world.now <= 30.0 + POLL_S
    assert rig.world.events.count("open") == rig.world.events.count("close") == 1


def test_a_kill_with_a_yes_in_the_same_poll_answers_killed() -> None:
    rig = Rig(typed=[(30.0, f"yes {CODE}\n")])
    rig.world.kill_at = 30.0
    assert rig.console(SEND_ENTER) == "killed"


def test_the_consoles_own_timeout_answers_unanswered() -> None:
    """[V2.110] (10), [V2.121] VP-18: the port's own bound, on the injected clock."""
    rig = Rig()
    assert rig.console(SEND_ENTER) == "unanswered"
    assert ASK_TIMEOUT_S <= rig.world.now <= ASK_TIMEOUT_S + POLL_S


def test_a_yes_after_the_timeout_is_never_read() -> None:
    rig = Rig(typed=[(ASK_TIMEOUT_S + 1.0, f"yes {CODE}\n")])
    assert rig.console(SEND_ENTER) == "unanswered"


def test_a_non_interactive_stdin_shows_nothing_and_answers_no() -> None:
    """[V2.110] (7): `echo yes | steer` is not consent."""
    rig = Rig(interactive=False, typed=[(0.0, f"yes {CODE}\n")])
    assert rig.console(SEND_ENTER) == "no"
    assert rig.screen.getvalue() == ""
    assert "drain" not in rig.world.events
    assert "open" not in rig.world.events


def test_a_line_typed_before_the_block_was_written_is_discarded() -> None:
    """[V2.121] VP-19: type-ahead never answers the ask it did not see."""
    rig = Rig(typed=[(0.0, f"yes {CODE}\n")])
    assert rig.console(SEND_ENTER) == "unanswered"
    assert rig.lines.dropped == [f"yes {CODE}\n"]
    events = rig.world.events
    assert events.index("write") < events.index("drain") < events.index("open")


def test_open_and_close_wrap_the_wait_once_each() -> None:
    rig = Rig(typed=[(5.0, "no\n")])
    rig.console(SEND_ENTER)
    events = rig.world.events
    assert events.count("open") == events.count("close") == 1
    assert events.index("open") < events.index("get") < events.index("close")
    assert events[-1] == "close"


@pytest.mark.parametrize("kill_at", [None, 10.0])
def test_close_is_called_on_a_timeout_and_a_kill(kill_at: float | None) -> None:
    rig = Rig()
    rig.world.kill_at = kill_at
    rig.console(SEND_ENTER)
    assert rig.world.events.count("close") == 1


def test_an_unknown_reason_token_shows_nothing_and_answers_unanswered() -> None:
    rig = Rig(typed=[(5.0, f"yes {CODE}\n")])
    answer = rig.console(ask(reasons=("made_up_token",)))
    assert answer == "unanswered"
    assert rig.screen.getvalue() == ""
    assert "open" not in rig.world.events


def test_stdin_that_ended_answers_unanswered() -> None:
    rig = Rig(typed=[(5.0, "")])
    assert rig.console(SEND_ENTER) == "unanswered"


class _Broken(io.StringIO):
    def write(self, text: str) -> int:  # noqa: ARG002 - the stream's shape
        raise OSError("closed")


def test_a_block_that_cannot_be_written_answers_unanswered() -> None:
    world = World()
    console = AskConsole(
        killed=world.killed,
        clock=world.clock,
        lines=Lines(world, [(1.0, f"yes {CODE}\n")]),
        out=_Broken(),
        interactive=lambda: True,
    )
    assert console(SEND_ENTER) == "unanswered"


def test_an_answer_for_a_closed_ask_never_answers_the_next() -> None:
    """[V2.121] VP-19/VP-20: ask one times out; its yes, typed late, is dropped when ask two
    opens."""
    rig = Rig()
    assert rig.console(SEND_ENTER) == "unanswered"
    rig.type(rig.world.now + 1.0, f"yes {CODE}\n")
    rig.world.now += 2.0
    second = dataclasses.replace(SEND_ENTER, decision_id="9b8a7c6d5e4f")
    assert rig.console(second) == "unanswered"
    assert rig.lines.dropped == [f"yes {CODE}\n"]


# --- the one reader thread --------------------------------------------------------------------


class _Held:
    """A stdin whose readline blocks until the test types a line or ends it (`end`)."""

    def __init__(self) -> None:
        self.typed: queue.Queue[str] = queue.Queue()

    def readline(self, size: int = -1, /) -> str:  # noqa: ARG002 - the stream's shape
        return self.typed.get(timeout=30.0)

    def type(self, line: str) -> None:
        self.typed.put(line)

    def end(self) -> None:
        self.typed.put("")


def test_the_reader_delivers_lines_in_order_then_the_end() -> None:
    reader = LineReader(io.StringIO("no\nyes 3f2a\n"))
    assert reader.get(5.0) == "no\n"
    assert reader.get(5.0) == "yes 3f2a\n"
    assert reader.get(5.0) == ""
    assert reader.get(5.0) == ""
    reader.join(5.0)
    assert not reader.alive()


def test_at_most_one_reader_thread_ever_exists() -> None:
    """[V2.181] (6): a second reader while one lives is refused."""
    held = _Held()
    first = LineReader(held)
    first.drain()
    second = LineReader(_Held())
    try:
        with pytest.raises(SteerError):
            second.drain()
        first.drain()  # the same reader again starts nothing new
        named = [t for t in threading.enumerate() if t.name == READER_THREAD]
        assert len(named) == 1
    finally:
        held.end()
        first.join(5.0)
    assert not first.alive()


def test_the_process_reader_is_one_object_and_starts_lazily() -> None:
    assert process_reader() is process_reader()
    assert not process_reader().alive()


def test_an_overlong_line_is_no_answer() -> None:
    padded = f"yes {CODE}" + " " * MAX_ANSWER_CHARS + "\n"
    reader = LineReader(io.StringIO(padded + "no\n"))
    first = reader.get(5.0)
    assert first is not None
    assert first.strip() != f"yes {CODE}"
    assert reader.get(5.0) == "no\n"
    reader.join(5.0)


def test_a_timed_out_ask_leaves_no_thread_to_swallow_the_next_asks_line() -> None:
    """X7: the one reader feeds a queue; a timed-out ask leaves no blocked reader of its own,
    so the line typed for the next ask reaches it."""
    held = _Held()
    reader = LineReader(held)
    ticks = iter([0.0, ASK_TIMEOUT_S + 1.0])
    world = World()
    console = AskConsole(
        killed=world.killed,
        clock=lambda: next(ticks),
        lines=reader,
        out=io.StringIO(),
        interactive=lambda: True,
    )
    second = dataclasses.replace(SEND_ENTER, decision_id="9b8a7c6d5e4f")
    frozen = AskConsole(
        killed=world.killed,
        clock=lambda: 0.0,
        lines=reader,
        out=io.StringIO(),
        interactive=lambda: True,
        on_open=lambda: held.type(f"yes 9b8a{NL}"),
    )
    try:
        assert console(SEND_ENTER) == "unanswered"
        assert frozen(second) == "yes:9b8a7c6d5e4f"
    finally:
        held.end()
        reader.join(5.0)
    assert [t for t in threading.enumerate() if t.name == READER_THREAD] == []


def test_the_console_never_prints_and_never_logs() -> None:
    """G2: the console writes to its injected stream only; it returns closed tokens."""
    source = inspect.getsource(ask_console)
    tree = ast.parse(source)
    calls = {
        n.func.id
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
    }
    assert "print" not in calls
    assert "logging" not in source


@pytest.mark.parametrize(
    "case",
    ["non_interactive", "typed_before", "closed_ask", "kill_before", "past_timeout", "unknown"],
)
def test_the_console_never_grants(case: str) -> None:
    """Packet 4c.5 invariant 6, 7: none of these ever returns the bound yes."""
    rig = Rig(interactive=case != "non_interactive")
    shown = SEND_ENTER
    if case in ("non_interactive", "typed_before", "kill_before"):
        rig.type(0.0, f"yes {CODE}\n")
    if case == "kill_before":
        rig.world.kill_at = 0.0
    if case == "past_timeout":
        rig.type(ASK_TIMEOUT_S + POLL_S + 1.0, f"yes {CODE}\n")
    if case == "unknown":
        rig.type(1.0, f"yes {CODE}\n")
        shown = ask(reasons=("made_up_token",))
    if case == "closed_ask":
        assert rig.console(SEND_ENTER) == "unanswered"
        rig.type(rig.world.now + 1.0, f"yes {CODE}\n")
        rig.world.now += 2.0
    answer = rig.console(shown)
    assert _closed(answer)
    assert not answer.startswith("yes")


# --- the code rule ([V2.180] Q1 as amended by [V2.181] (1)) -----------------------------------


@pytest.mark.parametrize(
    "line",
    [f"yes {CODE}\n", f"YES {CODE.upper()}\n", f"  Yes {CODE.upper()}  \r\n", f"yes\t{CODE}\n"],
)
def test_yes_and_the_code_in_any_case_answers_the_bound_yes(line: str) -> None:
    rig = Rig(typed=[(5.0, line)])
    assert rig.console(SEND_ENTER) == f"yes:{DECISION}"


@pytest.mark.parametrize(
    "line", ["yes 3f2b\n", "yes 9b8a\n", "yes 3f2a9c0b1d4e\n", "yes 3f2\n", "yes 3f2a extra\n"]
)
def test_a_wrong_code_answers_no_at_once(line: str) -> None:
    """One guess: the right code typed after a wrong one is never read."""
    rig = Rig(typed=[(5.0, line), (6.0, f"yes {CODE}\n")])
    assert rig.console(SEND_ENTER) == "no"
    assert rig.world.now == 5.0


def test_a_bare_yes_asks_for_the_code_and_keeps_waiting() -> None:
    rig = Rig(typed=[(5.0, "yes\n"), (9.0, f"yes {CODE}\n")])
    assert rig.console(SEND_ENTER) == f"yes:{DECISION}"
    after = rig.screen.getvalue().removeprefix(render_ask(SEND_ENTER))
    assert after == f"| the code is needed: type yes {CODE} to approve, or no to refuse\n"


def test_a_bare_yes_does_not_restart_the_timeout() -> None:
    rig = Rig(typed=[(100.0, "yes\n"), (100.5, "YES\n")])
    assert rig.console(SEND_ENTER) == "unanswered"
    assert ASK_TIMEOUT_S <= rig.world.now <= ASK_TIMEOUT_S + POLL_S


@pytest.mark.parametrize("line", ["no\n", "NO\n", " No \n"])
def test_a_bare_no_in_any_case_answers_no(line: str) -> None:
    rig = Rig(typed=[(5.0, line)])
    assert rig.console(SEND_ENTER) == "no"


@pytest.mark.parametrize(
    "line", ["\n", "y\n", "ok\n", f"yes:{DECISION}\n", f"yes{CODE}\n", f"{CODE}\n", "nope\n"]
)
def test_anything_else_gets_one_line_of_help_and_the_wait_goes_on(line: str) -> None:
    rig = Rig(typed=[(5.0, line), (9.0, "no\n")])
    assert rig.console(SEND_ENTER) == "no"
    after = rig.screen.getvalue().removeprefix(render_ask(SEND_ENTER))
    assert after == f"| type yes {CODE} to approve, or no to refuse\n"


def test_the_previous_asks_code_answers_the_next_ask_no() -> None:
    """A later ask whose code equals the previous one's answers no without waiting, since a
    late answer to the earlier ask would map to it."""
    rig = Rig(typed=[(5.0, "no\n")])
    assert rig.console(SEND_ENTER) == "no"
    shown = rig.screen.getvalue()
    rig.type(rig.world.now + 1.0, f"yes {CODE}\n")
    same_code = dataclasses.replace(SEND_ENTER, decision_id=CODE + "00000000")
    assert rig.console(same_code) == "no"
    assert rig.screen.getvalue() == shown
    assert rig.world.events.count("open") == 1


def test_the_code_of_the_previous_ask_typed_at_the_next_is_a_wrong_code() -> None:
    """The mapping from code to id happens only for the open ask."""
    rig = Rig(typed=[(5.0, "no\n")])
    rig.console(SEND_ENTER)
    second = dataclasses.replace(SEND_ENTER, decision_id="9b8a7c6d5e4f")
    rig.type(rig.world.now + 1.0, f"yes {CODE}\n")
    assert rig.console(second) == "no"


@pytest.mark.parametrize("case", ["wrong_code", "bare_yes"])
def test_the_console_never_grants_on_a_wrong_code_or_a_bare_yes(case: str) -> None:
    line = "yes 0000\n" if case == "wrong_code" else "yes\n"
    rig = Rig(typed=[(5.0, line)])
    answer = rig.console(SEND_ENTER)
    assert _closed(answer)
    assert not answer.startswith("yes")


class _Unreadable:
    def readline(self, size: int = -1, /) -> str:  # noqa: ARG002 - the stream's shape
        raise OSError("closed")


@pytest.mark.parametrize("stream", [_Unreadable(), None])
def test_an_unreadable_or_missing_stdin_ends_the_input(stream: _Unreadable | None) -> None:
    """No stdin (a windowed process) or an unreadable one ends the input: no answer."""
    reader = LineReader(stream)  # type: ignore[arg-type]  # None: `sys.stdin` without a console
    assert reader.get(5.0) == ""
    reader.join(5.0)
    assert not reader.alive()
