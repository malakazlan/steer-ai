"""The step 4 ask console (packet 4c.5 (B); [V2.180], [V2.181], [V2.187], [V2.189]): what the
person sees before an R2 or R3 act, and the answer token the gate gets back.

The console is the person's own screen, so it shows what a trace never carries: the control's
role, name and automation id, the window title (marked as the page's own words), the text that
would be sent with its length and who wrote it, the full request on a commit ask, the risk and
every reason in plain words, and a warning when an earlier attempt may have landed. Every
string that came from a page or the request is escaped first (`escape`), so a page cannot
rewrite the ask or fake a line of it ([V2.168] CB-13, [V2.187] (1), (6)); equality checks stay
on the folded form elsewhere, this module only displays. The reasons are a CLOSED table with no
default ([V2.114]): an unknown token raises, and the ask then answers `unanswered`.

Every line of a block starts with one fixed marker character (`MARKER`), which is escaped
inside every value, as are runs of spaces and leading or trailing spaces, so no part of a
value, wrapped at any width, can begin like a line of the block ([V2.187] (1)). The block is
parseable ([V2.121] VP-06): it opens with the `ASK <code> <verb> <risk>` line and closes with
the instruction line, and `parse_ask` reads the last complete block back into its facts.

The code ([V2.180] Q1 as amended by [V2.181] (1)): the ask shows the first four characters of
the decision id; the person types `yes <code>`; the console maps it to the gate's bound answer
`yes:<decision id>` for the open ask only.
"""

from __future__ import annotations

import os
import queue
import re
import sys
import threading
import time
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Final, Literal, Protocol, TextIO, runtime_checkable

from steerai.errors import ErrorCode, SteerError
from steerai.loop2.act_guards import KEY_CHORDS
from steerai.loop2.consent import ASK_TIMEOUT_S
from steerai.orchestrator.gate import Ask

if sys.platform == "win32":
    import ctypes
    import msvcrt

MARKER: Final = "|"
"""[V2.187] (1): the first character of every line the console writes; escaped in values."""
_LINE: Final = f"{MARKER} "
_SUB: Final = f"{MARKER}   "
ASK_LINE_PREFIX: Final = f"{_LINE}ASK "
INSTRUCTION_PREFIX: Final = f"{_LINE}click this console window first, then type yes "
"""[V2.181] (2): an answer typed while the target window is in front is a takeover, so the
ask tells the person to click this console before answering. The block's closing line."""
CODE_LENGTH: Final = 4
"""[V2.180] Q1: the short code is the decision id's first four characters."""
_DECISION_ID: Final = re.compile(r"[0-9a-f]{12}")
"""[V2.121] VP-27: the gate's decision id is twelve lower-case hex characters."""
_VERB: Final = re.compile(r"[a-z_]+")

RISK_LINES: Final[Mapping[str, str]] = {
    "R0": "this only reads or moves the view",
    "R1": "this changes something that can be changed back",
    "R2": "this may send or change something that cannot be taken back",
    "R3": "this may delete, pay or do something that cannot be undone",
}
"""[V2.187] (6) AC-36: the risk in one line of plain words."""
REASON_LINES: Final[Mapping[str, str]] = {
    "generated_text": "the text was written by the agent, not taken from your request",
    "text_changed": "the field's text changed after the agent typed it",
    "submit_pending_text": "this action submits text that is waiting in a field",
    "state_verb_deny": "the control's name carries a word that marks a risky setting",
    "query_caution": "this Enter submits a field that may do more than search",
    "foreign_draft": "a field this action submits holds text that is NOT shown in this ask:"
    " check that field on the screen before answering",
    "draft_filled": "that field's text was read, but it is not shown here",
    "draft_unread": "that field's text could not be read",
    "draft_secure": "that field is a secure field and its text was not read",
    "goal_unrelated": "a check found this action unrelated to your request",
    "goal_contrary": "a check found this action goes against your request",
    "goal_unknown": "the check of this action against your request gave no verdict",
    "goal_not_run": "the check of this action against your request did not run: no model"
    " calls were left",
    "recipient_unchecked": "Steer did not check who will receive this",
}
"""Every ask reason token, in plain words: the union of every producer's closed set (the
verdict's `loop.AskReason`, `runner.ROUTE_REASONS`, `runner.DRAFT_REASONS` with
`foreign_draft`, `consent.GOAL_REASONS` with `goal_not_run`, and the `generated_text` and
`recipient_unchecked` that `consent._ask` adds), pinned equal by a test. No default.
[V2.187] (2) AC-02: a foreign draft's text is never shown, and its lines say so."""
TEXT_FROM: Final[Mapping[str, str]] = {
    "request": "from your request",
    "agent": "written by the agent",
}
CAUTION_ENTER_NOTE: Final = (
    "only the text Steer typed: other fields of the form are submitted with it"
)
"""[V2.187] (2) AC-02: on a cautious Enter (a press with no commit) the text line says it
shows only what Steer typed."""
NO_TITLE: Final = "(no title)"
_PARAMS: Final = frozenset({"text", "text_from", "option", "key", "commit", "request"})
"""The ask params `consent._ask` sets; any other is refused (no default)."""
_INVISIBLE: Final[tuple[tuple[int, int], ...]] = (
    (0x00AD, 0x00AD),
    (0x034F, 0x034F),
    (0x061C, 0x061C),
    (0x115F, 0x1160),
    (0x17B4, 0x17B5),
    (0x180B, 0x180F),
    (0x200B, 0x200F),
    (0x202A, 0x202E),
    (0x2060, 0x206F),
    (0x2800, 0x2800),
    (0x3164, 0x3164),
    (0xFE00, 0xFE0F),
    (0xFEFF, 0xFEFF),
    (0xFFA0, 0xFFA0),
    (0xFFF0, 0xFFF8),
    (0x1BCA0, 0x1BCA3),
    (0x1D173, 0x1D17A),
    (0xE0000, 0xE0FFF),
)
"""[V2.187] (6) AC-08: characters that print as nothing or as blank although Python counts
some of them printable: Unicode's Default_Ignorable_Code_Point set (DerivedCoreProperties.txt:
the soft hyphen, the combining grapheme joiner, the Arabic letter mark, the Hangul fillers, the
Khmer inherent vowels, the Mongolian selectors, the zero-width and bidi marks, the invisible
operators, the variation selectors, the specials, the shorthand format controls, the musical
format controls and the tag block) plus the Braille blank U+2800. A closed list: each is shown
escaped."""
MARKER_LOOKALIKES: Final = frozenset(
    chr(point)
    for point in (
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
)
"""[V2.190] (4): characters drawn as one or more plain vertical strokes, as the marker is,
chosen from the Unicode names (vertical line, vertical bar, the box-drawing verticals, the
one-eighth blocks, divides and parallel, the click letters, the dandas and the paseq); each is
shown escaped inside a value, so no wrapped segment can begin with a look-alike of the marker.
Bars carrying another mark (a dot, a circle, a turnstile, an arrow) are not listed."""
COMBINING_CAP: Final = 2
"""[V2.187] (6) AC-08: at most this many combining marks are shown on one base character; the
rest are shown escaped, so stacked marks cannot paint over neighbouring lines."""


def _refuse(why: str) -> SteerError:
    return SteerError(ErrorCode.GATE_BLOCKED, why)


def _invisible(ch: str) -> bool:
    point = ord(ch)
    return any(low <= point <= high for low, high in _INVISIBLE)


def _code(ch: str) -> str:
    point = ord(ch)
    if point < 0x100:
        return f"\\x{point:02x}"
    if point <= 0xFFFF:
        return f"\\u{point:04x}"
    return f"\\U{point:08x}"


def escape(value: str) -> str:
    """`value` as console text: a backslash and a double quote escaped with a backslash; the
    marker, every character that is not printable (control, C1 included, format such as bidi
    and zero-width marks, separators other than the space, private use, unassigned), every
    character of `_INVISIBLE`, a space that is leading, trailing or next to another space, and
    each combining mark past `COMBINING_CAP` on one base, as `\\xNN`, `\\uNNNN` or
    `\\UNNNNNNNN` (v1's `orchestrator.console.escape_text` forms). `unescape` inverts it."""
    out: list[str] = []
    marks = 0
    last = len(value) - 1
    for i, ch in enumerate(value):
        combining = unicodedata.combining(ch) != 0
        marks = marks + 1 if combining else 0
        if ch in '\\"':
            out.append("\\" + ch)
        elif ch == " ":
            spaced = i in (0, last) or value[i - 1] == " " or value[i + 1] == " "
            out.append(_code(ch) if spaced else ch)
        elif (
            ch == MARKER
            or ch in MARKER_LOOKALIKES
            or not ch.isprintable()
            or _invisible(ch)
            or marks > COMBINING_CAP
        ):
            out.append(_code(ch))
        else:
            out.append(ch)
    return "".join(out)


_ESCAPED: Final = re.compile(r'\\(?:x([0-9a-f]{2})|u([0-9a-f]{4})|U([0-9a-f]{8})|(["\\]))')


def unescape(shown: str) -> str:
    """The raw string `escape` showed."""

    def one(match: re.Match[str]) -> str:
        literal = match.group(4)
        if literal is not None:
            return literal
        return chr(int(match.group(1) or match.group(2) or match.group(3), 16))

    return _ESCAPED.sub(one, shown)


def _q(value: str) -> str:
    return f'"{escape(value)}"'


def short_code(decision_id: str) -> str:
    """[V2.180] Q1: the code the ask shows and the person types after yes."""
    return decision_id[:CODE_LENGTH]


def _act(ask: Ask, control: str) -> str:
    """What the act does, in words: a press says which key in which named field, a choose
    shows the option, anything else names its verb and control. A key outside the act port's
    closed chord set is refused ([V2.187] (6) AC-32)."""
    if ask.verb == "press":
        key = ask.params.get("key")
        if key not in KEY_CHORDS:
            raise _refuse("ask_key_not_a_chord")
        return f"press {key} in {control}"
    if ask.verb == "choose":
        option = ask.params.get("option")
        if option is None:
            raise _refuse("choose_without_option")
        return f"choose {_q(option)} in {control}"
    return f"{ask.verb} {control}"


def _text_line(ask: Ask, text: str) -> str:
    source = TEXT_FROM.get(ask.params.get("text_from", "agent"))
    if source is None:
        raise _refuse("unknown_text_from")
    if ask.verb == "press" and "commit" not in ask.params:
        source = f"{source}; {CAUTION_ENTER_NOTE}"
    return f"{_SUB}text ({len(text)} characters): {_q(text)} ({source})"


def render_ask(ask: Ask) -> str:
    """The ask as console lines (see the module doc). Raises `SteerError` (`gate_blocked`) for
    anything outside the closed tables: an unknown reason token or param, a text source other
    than request or agent, a key outside the chord set, an ask kind other than yes, a decision
    id, verb or risk of another shape. Pure: nothing is written."""
    if ask.kind != "yes":
        raise _refuse("ask_kind_not_step4")
    if not _DECISION_ID.fullmatch(ask.decision_id):
        raise _refuse("decision_id_shape")
    if not _VERB.fullmatch(ask.verb) or ask.risk not in RISK_LINES:
        raise _refuse("ask_line_shape")
    if any(token not in REASON_LINES for token in ask.reasons):
        raise _refuse("unknown_ask_reason")
    if any(key not in _PARAMS for key in ask.params):
        raise _refuse("unknown_ask_param")
    code = short_code(ask.decision_id)
    control = f"{escape(ask.target_role)} {_q(ask.target_name)}"
    lines = [
        f"{ASK_LINE_PREFIX}{code} {ask.verb} {ask.risk}",
        f"{_SUB}risk: {ask.risk}, {RISK_LINES[ask.risk]}",
        f"{_SUB}action: {_act(ask, control)}",
    ]
    if ask.automation_id:
        control += f" [automation id {_q(ask.automation_id)}]"
    lines.append(f"{_SUB}control: {control}")
    if ask.window:
        lines.append(f"{_SUB}window title (the page's own words): {_q(ask.window)}")
    else:
        lines.append(f"{_SUB}window title: {NO_TITLE}")
    text = ask.params.get("text")
    if text is not None:
        lines.append(_text_line(ask, text))
    commit = ask.params.get("commit")
    if commit is not None:
        lines.append(f"{_SUB}commit: {escape(commit)}")
    request = ask.params.get("request")
    if request is not None:
        lines.append(f"{_SUB}request: {_q(request)}")
    lines += [f"{_SUB}reason {token}: {REASON_LINES[token]}" for token in ask.reasons]
    if ask.previous_attempt is not None:
        lines.append(
            f"{_SUB}WARNING: an earlier attempt of this action may already have landed "
            f"(phase: {escape(ask.previous_attempt)}); check the screen before answering"
        )
    lines.append(f"{INSTRUCTION_PREFIX}{code} to approve, or no to refuse")
    return "\n".join(lines) + "\n"


@dataclass(frozen=True)
class ShownAsk:
    """The facts one rendered block shows, read back from its text ([V2.121] VP-06: what the
    person saw is built from the rendered console text, never from the `Ask`)."""

    code: str
    verb: str
    risk: str
    role: str
    name: str
    automation_id: str | None
    window: str | None
    text: str | None
    text_from: str | None
    commit: str | None
    request: str | None
    option: str | None
    key: str | None
    reasons: tuple[str, ...]
    previous_attempt: str | None


_STR: Final = r'"((?:[^"\\]|\\.)*)"'
_ESC: Final = r'((?:[^\s"\\]|\\.)+)'
_ASK_LINE: Final = re.compile(
    rf"{re.escape(ASK_LINE_PREFIX)}([0-9a-f]{{{CODE_LENGTH}}}) ([a-z_]+) (R[0-3])"
)
_SUBLINE: Final = re.escape(_SUB)
_RISK: Final = re.compile(rf"{_SUBLINE}risk: (R[0-3]), (.+)")
_CONTROL: Final = re.compile(rf"{_SUBLINE}control: {_ESC} {_STR}(?: \[automation id {_STR}\])?")
_ACT: Final = re.compile(rf"{_SUBLINE}action: (?:press (\S+) in |choose {_STR} in |[a-z_]+ )")
_WINDOW: Final = re.compile(rf"{_SUBLINE}window title \(the page's own words\): {_STR}")
_NO_WINDOW: Final = re.compile(rf"{_SUBLINE}window title: {re.escape(NO_TITLE)}")
_TEXT: Final = re.compile(rf"{_SUBLINE}text \(([0-9]+) characters\): {_STR} \((.+)\)")
_COMMIT: Final = re.compile(rf"{_SUBLINE}commit: {_ESC}")
_REQUEST: Final = re.compile(rf"{_SUBLINE}request: {_STR}")
_REASON: Final = re.compile(rf"{_SUBLINE}reason ([a-z_]+): ")
_WARNING: Final = re.compile(rf"{_SUBLINE}WARNING: .*\(phase: (.*)\); check the screen")
_SOURCES: Final[Mapping[str, str]] = {
    **{words: token for token, words in TEXT_FROM.items()},
    **{f"{words}; {CAUTION_ENTER_NOTE}": token for token, words in TEXT_FROM.items()},
}


def _last_block(text: str) -> list[str]:
    """[V2.121] VP-20: the lines of the last complete block (an `ASK` line through its
    instruction line); raises when there is none."""
    lines = text.splitlines()
    end = next(
        (i for i in range(len(lines) - 1, -1, -1) if lines[i].startswith(INSTRUCTION_PREFIX)),
        None,
    )
    if end is not None:
        for start in range(end, -1, -1):
            if lines[start].startswith(ASK_LINE_PREFIX):
                return lines[start : end + 1]
    raise _refuse("no_complete_ask_block")


def _read_line(  # noqa: PLR0912 - one branch per line kind of the block
    line: str, found: dict[str, str | None], reasons: list[str]
) -> None:
    """One sub-line of a block into `found` or `reasons`; every value unescaped; any line of
    another shape raises the typed error ([V2.187] (6) AC-22)."""
    if (m := _RISK.fullmatch(line)) is not None:
        if RISK_LINES.get(m.group(1)) != m.group(2):
            raise _refuse("ask_block_risk")
    elif (m := _CONTROL.fullmatch(line)) is not None:
        found["role"], found["name"] = unescape(m.group(1)), unescape(m.group(2))
        found["automation_id"] = None if m.group(3) is None else unescape(m.group(3))
    elif (m := _ACT.match(line)) is not None:
        found["key"] = None if m.group(1) is None else unescape(m.group(1))
        found["option"] = None if m.group(2) is None else unescape(m.group(2))
    elif (m := _WINDOW.fullmatch(line)) is not None:
        found["window"] = unescape(m.group(1))
    elif _NO_WINDOW.fullmatch(line) is not None:
        found["window"] = ""
    elif (m := _TEXT.fullmatch(line)) is not None:
        text, source = unescape(m.group(2)), _SOURCES.get(m.group(3))
        if source is None or len(text) != int(m.group(1)):
            raise _refuse("ask_block_text")
        found["text"], found["text_from"] = text, source
    elif (m := _COMMIT.fullmatch(line)) is not None:
        found["commit"] = unescape(m.group(1))
    elif (m := _REQUEST.fullmatch(line)) is not None:
        found["request"] = unescape(m.group(1))
    elif (m := _REASON.match(line)) is not None:
        if m.group(1) not in REASON_LINES:
            raise _refuse("ask_block_reason")
        reasons.append(m.group(1))
    elif (m := _WARNING.match(line)) is not None:
        found["previous_attempt"] = unescape(m.group(1))
    else:
        raise _refuse("ask_block_line")


def parse_ask(text: str) -> ShownAsk:
    """The facts of the last complete ask block in `text` (`render_ask`'s inverse). Raises the
    typed error (`gate_blocked`), never a lookup error, for a block it cannot read."""
    lines = _last_block(text)
    head = _ASK_LINE.fullmatch(lines[0])
    if head is None:
        raise _refuse("ask_line_shape")
    found: dict[str, str | None] = {}
    reasons: list[str] = []
    for line in lines[1:-1]:
        _read_line(line, found, reasons)
    role, name = found.get("role"), found.get("name")
    if role is None or name is None:
        raise _refuse("ask_block_no_control")
    return ShownAsk(
        code=head.group(1),
        verb=head.group(2),
        risk=head.group(3),
        role=role,
        name=name,
        automation_id=found.get("automation_id"),
        window=found.get("window"),
        text=found.get("text"),
        text_from=found.get("text_from"),
        commit=found.get("commit"),
        request=found.get("request"),
        option=found.get("option"),
        key=found.get("key"),
        reasons=tuple(reasons),
        previous_attempt=found.get("previous_attempt"),
    )


# --- who is there ([V2.110] (7), [V2.187] (4)) --------------------------------------------------


@runtime_checkable
class _HasFileno(Protocol):
    def fileno(self) -> int: ...


if sys.platform == "win32":

    def _console_mode_ok(fd: int) -> bool:
        """Whether GetConsoleMode succeeds on the descriptor's OS handle: it reads the mode of
        a console input buffer or screen buffer and fails (returns zero) for any other handle
        (Microsoft Learn, GetConsoleMode). `os.isatty` alone is not enough on Windows: it is
        the C runtime's `_isatty`, true for every character device, the null device NUL
        included (Microsoft Learn, _isatty: "a terminal, console, printer, or serial port")."""
        mode = ctypes.c_ulong(0)
        handle = msvcrt.get_osfhandle(fd)
        return bool(ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(mode)))

else:

    def _console_mode_ok(fd: int) -> bool:  # noqa: ARG001 - a tty elsewhere is the console
        return True


def is_console(stream: object, mode_probe: Callable[[int], bool] = _console_mode_ok) -> bool:
    """[V2.187] (4) AC-18: whether `stream` is a real console: it has a descriptor, the runtime
    calls it a terminal (`os.isatty`), and on Windows the console mode read succeeds on its
    handle (`mode_probe`). Any failure to tell is False."""
    if not isinstance(stream, _HasFileno):
        return False
    try:
        fd = stream.fileno()
        return os.isatty(fd) and mode_probe(fd)
    except (OSError, ValueError):
        return False


# --- the transport -----------------------------------------------------------------------------

POLL_S: Final = 0.1
"""How often the wait reads the kill and the clock (unmeasured; v1's `KILL_POLL_S`)."""
GRACE_S: Final = 0.2
"""[V2.187] (3), [V2.189] (1): a line whose read completes before the block's write ended plus
this many seconds is dropped, so a line that sat in the input buffer while the block was
written never answers it (no person reads a four-character code and types it in this time).
Unmeasured against people; the real-pipe test measures the buffered case."""
SETTLE_QUIET_S: Final = 0.05
SETTLE_LIMIT_S: Final = 1.0
"""[V2.189] (1): before the block is written the reader must have been waiting in its read,
with nothing read, for `SETTLE_QUIET_S`, within `SETTLE_LIMIT_S`; else the ask answers
`unanswered` with nothing shown (input that never stops is not a person answering).
Unmeasured."""
QUEUE_LINES: Final = 64
"""[V2.187] (3) AC-27: the reader's queue is bounded; a line that finds it full is dropped."""
MAX_ANSWER_CHARS: Final = 4096
"""A line longer than this is no answer (v1's RN-42 bound)."""
READER_THREAD: Final = "steer-ask-console-read"
_OVERLONG: Final = "\x00overlong\n"
"""What the reader delivers for an overlong line: never an answer."""
_ENDED: Final = ""
"""The text of the `Line` that says the input has ended (a real line is never empty)."""


@dataclass(frozen=True)
class Line:
    """One line the reader read, stamped on its monotonic clock when the read completed."""

    text: str
    at: float


class LineSource(Protocol):
    """The console's input: one persistent reader feeding a bounded queue ([V2.121] VP-19)."""

    def start(self) -> bool:
        """Starts the reader once; True while it runs and the input has not ended. False for
        a second reader in the process, an ended input or a dead reader."""
        ...

    def now(self) -> float:
        """The clock the lines are stamped on."""
        ...

    def settle(self, quiet_s: float, limit_s: float, /) -> bool:
        """Waits (bounded by `limit_s`) until the reader has waited in its read with nothing
        read for `quiet_s`; False when it did not."""
        ...

    def get(self, timeout_s: float, /) -> Line | None:
        """The next line, waiting at most `timeout_s`; None when none came; a `Line` with an
        empty text once the input has ended."""
        ...


class LineStream(Protocol):
    """What the reader reads: a text stream's `readline` (`sys.stdin` in the product)."""

    def readline(self, size: int = -1, /) -> str: ...


_READERS_LOCK: Final = threading.Lock()
_LIVE: list[threading.Thread] = []
"""The reader thread of this process while it lives: at most one ever exists."""


class LineReader:
    """The one reader of a stream: a daemon thread, started by the first ask before anything
    is rendered, reads lines into a bounded queue, each stamped on the monotonic clock when its
    read completed. A blocking `readline` (which cannot be interrupted on Windows) is never
    owned by one ask, so a timed-out or killed ask leaves no thread of its own that could
    swallow the next ask's line. A second reader thread while one lives is refused. `clock` is
    the monotonic clock every stamp and wait is counted on (a test injects its own, #581)."""

    def __init__(
        self,
        stream: LineStream,
        *,
        capacity: int = QUEUE_LINES,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._stream = stream
        self._clock = clock
        self._queue: queue.Queue[Line] = queue.Queue(maxsize=capacity)
        self._thread: threading.Thread | None = None
        self._cond = threading.Condition()
        self._waiting_since: float | None = None
        self._ended = False
        self.dropped = 0
        """Lines dropped because the queue was full (read by the reader thread only)."""

    def start(self) -> bool:
        with _READERS_LOCK:
            if self._thread is None:
                if any(t.is_alive() for t in _LIVE):
                    return False
                _LIVE.clear()
                self._thread = threading.Thread(target=self._run, name=READER_THREAD, daemon=True)
                _LIVE.append(self._thread)
                self._thread.start()
        with self._cond:
            return self._thread.is_alive() and not self._ended

    def now(self) -> float:
        return self._clock()

    def _read(self) -> str:
        try:
            line = self._stream.readline(MAX_ANSWER_CHARS + 1)
            if len(line) > MAX_ANSWER_CHARS:
                while line and not line.endswith("\n"):  # the rest of the overlong line
                    line = self._stream.readline(MAX_ANSWER_CHARS + 1)
                line = _OVERLONG
        except (AttributeError, OSError, ValueError, UnicodeError):
            line = _ENDED  # no stdin, or an unreadable one, answers nothing more
        return line

    def _run(self) -> None:
        while True:
            with self._cond:
                self._waiting_since = self._clock()
                self._cond.notify_all()
            text = self._read()
            line = Line(text, self._clock())
            with self._cond:
                self._waiting_since = None
                if text == _ENDED:
                    self._ended = True
                self._cond.notify_all()
            try:
                self._queue.put_nowait(line)
            except queue.Full:  # AC-27: a line that finds the queue full is never an answer
                self.dropped += 1
            if text == _ENDED:
                return

    def settle(self, quiet_s: float, limit_s: float, /) -> bool:
        """Quiet is counted from the later of this call and the reader's last read, so a line
        already in the input buffer when the ask settles has time to be read (and stamped
        before the block) even when the reader had been waiting long before."""
        called = self._clock()
        end = called + limit_s
        with self._cond:
            while True:
                now = self._clock()
                since = self._waiting_since
                if self._ended:
                    return False
                quiet = None if since is None else now - max(since, called)
                if quiet is not None and quiet >= quiet_s:
                    return True
                if now >= end:
                    return False
                left = end - now if quiet is None else min(end - now, quiet_s - quiet)
                self._cond.wait(timeout=max(left, 0.001))

    def get(self, timeout_s: float, /) -> Line | None:
        with self._cond:
            if self._ended and self._queue.empty():
                return Line(_ENDED, self._clock())
        try:
            return self._queue.get(timeout=max(timeout_s, 0.0))
        except queue.Empty:
            with self._cond:
                return Line(_ENDED, self._clock()) if self._ended else None

    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def queued(self) -> int:
        return self._queue.qsize()

    def join(self, timeout_s: float) -> None:
        """For tests: wait for the thread to end after its stream ended."""
        if self._thread is not None:
            self._thread.join(timeout_s)


class ConsoleProcess:
    """[V2.187] (3), (5): the step 4 console's state for the whole process: the one reader,
    every code shown so far, and the one ask that may be open at a time."""

    def __init__(self, lines: LineSource) -> None:
        self.lines = lines
        self._shown: set[str] = set()
        self._open = threading.Lock()

    def shown(self, code: str) -> bool:
        return code in self._shown

    def show(self, code: str) -> None:
        self._shown.add(code)

    def claim(self) -> bool:
        """True when no other ask is open in this process (then this one is)."""
        return self._open.acquire(blocking=False)

    def release(self) -> None:
        self._open.release()


_PROCESS: list[ConsoleProcess] = []


def process_console() -> ConsoleProcess:
    """The process's console state, reading `sys.stdin`; made on first call. Nothing is read at
    import: the reader starts with the first ask."""
    with _READERS_LOCK:
        if not _PROCESS:
            _PROCESS.append(ConsoleProcess(LineReader(sys.stdin)))
        return _PROCESS[0]


@dataclass(frozen=True)
class Bounds:
    """The console's waits, each positive ([V2.187] (3) AC-26)."""

    timeout_s: float = ASK_TIMEOUT_S
    poll_s: float = POLL_S
    grace_s: float = GRACE_S
    settle_quiet_s: float = SETTLE_QUIET_S
    settle_limit_s: float = SETTLE_LIMIT_S

    def __post_init__(self) -> None:
        if min(self.timeout_s, self.poll_s, self.settle_quiet_s, self.settle_limit_s) <= 0:
            raise _refuse("ask_console_bounds")
        if self.grace_s < 0:
            raise _refuse("ask_console_bounds")


def _nothing() -> None:
    return None


Reply = Literal["bound", "no", "code_needed", "help"]
Closed = Literal["no answer in time", "stopped", "refused", "input ended"]
"""[V2.187] (3) AC-17: why an ask ended without a yes, on its one closing line."""


class AskConsole:
    """The step 4 ask port (`loop.AskPort`): shows one ask on the person's screen and returns
    the answer token: `yes:<decision id>`, `no`, `unanswered` or `killed`. Never a bare `yes`.

    In order ([V2.187] (3)): the kill read, before anything is rendered ([V2.114] GC-12:
    killed, nothing shown); the input AND the output must be real consoles, else `no` with
    nothing shown ([V2.110] (7), [V2.187] (4)); one open ask per process (a second answers
    `unanswered`, nothing shown); the reader started and checked (refused, ended or dead:
    `unanswered`, nothing shown); the render (anything outside its closed tables:
    `unanswered`, nothing shown); a code shown before in this process: `unanswered`, nothing
    shown; the reader settled; then `on_open`, the block, the wait, the closing line and
    `on_close`. `on_open` and `on_close` bracket the write and the wait and are each called
    exactly once, whatever ends it, a raising `on_open` included; a raising hook propagates and
    never yields a grant. The seam for the monitor's ask bracket (another PR). The ask's code is
    recorded as shown when the block's write is attempted, so a write that fails part-way (the
    person may have seen part of it), or even before its first byte, counts as shown.

    The wait runs on the injected monotonic `clock` to one fixed deadline (`unanswered`) and
    polls the kill (`killed`); a line read before the block's write ended plus `GRACE_S` is
    dropped; an ended input answers `unanswered`. Every ask that ends without a yes writes one
    closing line naming its code and why; at most one help line per ask.

    The code ([V2.180] Q1, [V2.181] (1), [V2.187] (5), [V2.189]): the answer line is
    normalised (NFKC) first; only `yes <code>` for the OPEN ask maps to `yes:<decision id>`; a
    wrong code answers `no` at once (one guess); a bare `yes` gets the help line and the wait
    goes on inside the same deadline; `no` answers no. A code equal to ANY code shown earlier
    in this process answers `unanswered` with nothing shown: a late answer to that ask would
    map to this one. The code binds an answer to an ask; it does not authenticate the person
    (any process of the same user can read the console and inject keys).

    What it writes may hold names and text (the person's own screen); what it returns is a
    closed token, and it logs nothing."""

    def __init__(  # noqa: PLR0913 - the world's reads and the hooks, keyword-only
        self,
        *,
        killed: Callable[[], bool],
        clock: Callable[[], float],
        process: ConsoleProcess | None = None,
        out: TextIO | None = None,
        input_is_console: Callable[[], bool] | None = None,
        output_is_console: Callable[[], bool] | None = None,
        bounds: Bounds | None = None,
        on_open: Callable[[], None] = _nothing,
        on_close: Callable[[], None] = _nothing,
    ) -> None:
        self._killed = killed
        self._clock = clock
        self._process = process_console() if process is None else process
        self._out = sys.stderr if out is None else out
        out_stream = self._out
        self._input_ok = input_is_console or (lambda: is_console(sys.stdin))
        self._output_ok = output_is_console or (lambda: is_console(out_stream))
        self._bounds = Bounds() if bounds is None else bounds
        self._on_open = on_open
        self._on_close = on_close

    def __call__(self, ask: Ask, /) -> str:
        if self._killed():
            return "killed"
        if not (self._input_ok() and self._output_ok()):
            return "no"
        if not self._process.claim():
            return "unanswered"
        try:
            return self._show(ask)
        finally:
            self._process.release()

    def _show(self, ask: Ask) -> str:
        lines, bounds = self._process.lines, self._bounds
        if not lines.start():
            return "unanswered"
        try:
            block = render_ask(ask)
        except SteerError:
            return "unanswered"
        code = short_code(ask.decision_id)
        if self._process.shown(code):
            return "unanswered"
        if not lines.settle(bounds.settle_quiet_s, bounds.settle_limit_s):
            return "unanswered"
        try:
            self._on_open()
            self._process.show(code)
            if not self._write(block):
                return "unanswered"
            cutoff = lines.now() + bounds.grace_s
            answer, closed = self._wait(ask.decision_id, code, cutoff)
            if closed is not None:
                self._write(f"{_LINE}ask {code} closed: {closed}\n")
            return answer
        finally:
            self._on_close()

    def _wait(  # noqa: PLR0911 - one return per way the wait ends
        self, decision_id: str, code: str, cutoff: float
    ) -> tuple[str, Closed | None]:
        lines, bounds = self._process.lines, self._bounds
        last = self._clock()
        deadline = last + bounds.timeout_s
        helped = False
        while True:
            if self._killed():
                return "killed", "stopped"
            now = self._clock()
            if now < last:
                return "unanswered", "stopped"  # AC-26: a clock that runs back ends the wait
            last = now
            if now >= deadline:
                return "unanswered", "no answer in time"
            line = lines.get(min(bounds.poll_s, deadline - now))
            if line is None:
                continue
            if line.text == _ENDED:
                return "unanswered", "input ended"
            if line.at < cutoff:
                continue  # read before the block was shown: never its answer
            if self._killed():
                return "killed", "stopped"
            reply = _reply(line.text, code)
            if reply == "bound":
                return f"yes:{decision_id}", None
            if reply == "no":
                return "no", "refused"
            if not helped:
                helped = True
                needed = "the code is needed: " if reply == "code_needed" else ""
                self._write(f"{_LINE}{needed}type yes {code} to approve, or no to refuse\n")

    def _write(self, text: str) -> bool:
        try:
            try:
                self._out.write(text)
            except UnicodeEncodeError:
                encoding = getattr(self._out, "encoding", None) or "ascii"
                self._out.write(text.encode(encoding, "backslashreplace").decode(encoding))
            self._out.flush()
        except (OSError, ValueError, UnicodeError):
            return False
        return True


def _reply(line: str, code: str) -> Reply:
    """One typed line against the open ask's code, after NFKC normalisation ([V2.187] (5)
    AC-21: full-width input works): `no` alone, in any case, is a no; `yes` and the code (any
    case, any whitespace around or between) is the bound yes; `yes` with anything else after
    it is a wrong code and a no at once (one guess); a bare `yes` needs the code; any other
    line gets help. Only the open ask's code is ever compared."""
    words = [word.lower() for word in unicodedata.normalize("NFKC", line).split()]
    if words == ["no"]:
        return "no"
    if not words or words[0] != "yes":
        return "help"
    if len(words) == 1:
        return "code_needed"
    return "bound" if words == ["yes", code] else "no"
