"""The step 4 ask console (packet 4c.5 (B); [V2.180], [V2.181]): what the person sees before an
R2 or R3 act, and the answer token the gate gets back.

The console is the person's own screen, so it shows what a trace never carries: the control's
role, name and automation id, the window title, the text that would be sent and who wrote it,
the full request on a commit ask, every reason in plain words, and a warning when an earlier
attempt may have landed. Every string that came from a page or the request is escaped first
(`escape`): control, bidi, zero-width and other invisible characters are shown as escapes, so
a page cannot rewrite the ask ([V2.168] CB-13); equality checks stay on the folded form
elsewhere, this module only displays. The reasons are a CLOSED table with no default
([V2.114]): an unknown token raises, and the ask then answers `unanswered`.

The block is parseable ([V2.121] VP-06): it opens with the `ASK <code> <verb> <risk>` line and
closes with the instruction line, and `parse_ask` reads it back into the facts it shows.

The code ([V2.180] Q1 as amended by [V2.181] (1)): the ask shows the first four characters of
the decision id; the person types `yes <code>`; the console maps it to the gate's bound answer
`yes:<decision id>` for the open ask only.
"""

from __future__ import annotations

import queue
import re
import sys
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Final, Literal, Protocol, TextIO

from steerai.errors import ErrorCode, SteerError
from steerai.loop2.consent import ASK_TIMEOUT_S
from steerai.orchestrator.gate import Ask

ASK_LINE_PREFIX: Final = "ASK "
_PREFIX: Final = "  "
INSTRUCTION_PREFIX: Final = f"{_PREFIX}click this console window first, then type yes "
"""[V2.181] (2): an answer typed while the target window is in front is a takeover, so the
ask tells the person to click this console before answering. The block's closing line."""
CODE_LENGTH: Final = 4
"""[V2.180] Q1: the short code is the decision id's first four characters."""
_DECISION_ID: Final = re.compile(r"[0-9a-f]{12}")
"""[V2.121] VP-27: the gate's decision id is twelve lower-case hex characters."""
_VERB: Final = re.compile(r"[a-z_]+")
_RISKS: Final = frozenset({"R0", "R1", "R2", "R3"})

REASON_LINES: Final[Mapping[str, str]] = {
    "generated_text": "the text was written by the agent, not taken from your request",
    "text_changed": "the field's text changed after the agent typed it",
    "submit_pending_text": "this action submits text that is waiting in a field",
    "state_verb_deny": "the control's name carries a word that marks a risky setting",
    "query_caution": "this Enter submits a field that may do more than search",
    "foreign_draft": "a field this action submits holds text the agent did not type",
    "draft_filled": "that text was read and is in the field now",
    "draft_unread": "that text could not be read, so it is not shown",
    "draft_secure": "that text is in a secure field and was not read",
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
`recipient_unchecked` that `consent._ask` adds), pinned equal by a test. No default."""
TEXT_FROM: Final[Mapping[str, str]] = {
    "request": "from your request",
    "agent": "written by the agent",
}
_PARAMS: Final = frozenset({"text", "text_from", "option", "key", "commit", "request"})
"""The ask params `consent._ask` sets; any other is refused (no default)."""


def _refuse(why: str) -> SteerError:
    return SteerError(ErrorCode.GATE_BLOCKED, why)


def escape(value: str) -> str:
    """`value` as console text: a backslash and a double quote escaped, and every character
    that is not printable (control, format such as bidi and zero-width marks, separators other
    than the space, private use, unassigned) as `\\xNN`, `\\uNNNN` or `\\UNNNNNNNN`, as v1's
    `orchestrator.console.escape_text` shows them. `unescape` inverts it."""
    out: list[str] = []
    for ch in value:
        if ch in '\\"':
            out.append("\\" + ch)
        elif ch.isprintable():
            out.append(ch)
        elif ord(ch) < 0x100:
            out.append(f"\\x{ord(ch):02x}")
        elif ord(ch) <= 0xFFFF:
            out.append(f"\\u{ord(ch):04x}")
        else:
            out.append(f"\\U{ord(ch):08x}")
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
    shows the option, anything else names its verb and control."""
    if ask.verb == "press":
        key = ask.params.get("key")
        if key is None:
            raise _refuse("press_without_key")
        return f"press {escape(key)} in {control}"
    if ask.verb == "choose":
        option = ask.params.get("option")
        if option is None:
            raise _refuse("choose_without_option")
        return f"choose {_q(option)} in {control}"
    return f"{ask.verb} {control}"


def render_ask(ask: Ask) -> str:
    """The ask as console lines (see the module doc). Raises `SteerError` (`gate_blocked`) for
    anything outside the closed tables: an unknown reason token or param, a text source other
    than request or agent, an ask kind other than yes, a decision id, verb or risk of another
    shape. Pure: nothing is written."""
    if ask.kind != "yes":
        raise _refuse("ask_kind_not_step4")
    if not _DECISION_ID.fullmatch(ask.decision_id):
        raise _refuse("decision_id_shape")
    if not _VERB.fullmatch(ask.verb) or ask.risk not in _RISKS:
        raise _refuse("ask_line_shape")
    if any(token not in REASON_LINES for token in ask.reasons):
        raise _refuse("unknown_ask_reason")
    if any(key not in _PARAMS for key in ask.params):
        raise _refuse("unknown_ask_param")
    code = short_code(ask.decision_id)
    control = f"{escape(ask.target_role)} {_q(ask.target_name)}"
    lines = [
        f"{ASK_LINE_PREFIX}{code} {ask.verb} {ask.risk}",
        f"{_PREFIX}action: {_act(ask, control)}",
    ]
    if ask.automation_id:
        control += f" [automation id {_q(ask.automation_id)}]"
    lines.append(f"{_PREFIX}control: {control}")
    if ask.window:
        lines.append(f"{_PREFIX}window: {_q(ask.window)}")
    text = ask.params.get("text")
    if text is not None:
        source = TEXT_FROM.get(ask.params.get("text_from", "agent"))
        if source is None:
            raise _refuse("unknown_text_from")
        lines.append(f"{_PREFIX}text: {_q(text)} ({source})")
    commit = ask.params.get("commit")
    if commit is not None:
        lines.append(f"{_PREFIX}commit: {escape(commit)}")
    request = ask.params.get("request")
    if request is not None:
        lines.append(f"{_PREFIX}request: {_q(request)}")
    lines += [f"{_PREFIX}reason {token}: {REASON_LINES[token]}" for token in ask.reasons]
    if ask.previous_attempt is not None:
        lines.append(
            f"{_PREFIX}WARNING: an earlier attempt of this action may already have landed "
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
_ASK_LINE: Final = re.compile(rf"{ASK_LINE_PREFIX}([0-9a-f]{{{CODE_LENGTH}}}) ([a-z_]+) (R[0-3])")
_CONTROL: Final = re.compile(rf"{_PREFIX}control: (\S+) {_STR}(?: \[automation id {_STR}\])?")
_ACT: Final = re.compile(rf"{_PREFIX}action: (?:press (\S+) in |choose {_STR} in )?")
_WINDOW: Final = re.compile(rf"{_PREFIX}window: {_STR}")
_TEXT: Final = re.compile(rf"{_PREFIX}text: {_STR} \((.+)\)")
_COMMIT: Final = re.compile(rf"{_PREFIX}commit: (\S+)")
_REQUEST: Final = re.compile(rf"{_PREFIX}request: {_STR}")
_REASON: Final = re.compile(rf"{_PREFIX}reason ([a-z_]+): ")
_WARNING: Final = re.compile(rf"{_PREFIX}WARNING: .*\(phase: (.*)\); check the screen")
_SOURCES: Final = {words: token for token, words in TEXT_FROM.items()}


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


def parse_ask(text: str) -> ShownAsk:
    """The facts of the last complete ask block in `text` (`render_ask`'s inverse)."""
    lines = _last_block(text)
    head = _ASK_LINE.fullmatch(lines[0])
    if head is None:
        raise _refuse("ask_line_shape")
    found: dict[str, str | None] = {}
    reasons: list[str] = []
    for line in lines[1:-1]:
        if (m := _CONTROL.fullmatch(line)) is not None:
            found["role"], found["name"] = m.group(1), unescape(m.group(2))
            found["automation_id"] = None if m.group(3) is None else unescape(m.group(3))
        elif (m := _ACT.match(line)) is not None:
            found["key"] = m.group(1)
            found["option"] = None if m.group(2) is None else unescape(m.group(2))
        elif (m := _WINDOW.fullmatch(line)) is not None:
            found["window"] = unescape(m.group(1))
        elif (m := _TEXT.fullmatch(line)) is not None:
            found["text"], found["text_from"] = unescape(m.group(1)), _SOURCES[m.group(2)]
        elif (m := _COMMIT.fullmatch(line)) is not None:
            found["commit"] = m.group(1)
        elif (m := _REQUEST.fullmatch(line)) is not None:
            found["request"] = unescape(m.group(1))
        elif (m := _REASON.match(line)) is not None:
            reasons.append(m.group(1))
        elif (m := _WARNING.match(line)) is not None:
            found["previous_attempt"] = unescape(m.group(1))
        else:
            raise _refuse("ask_block_line")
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


# --- the transport -----------------------------------------------------------------------------

POLL_S: Final = 0.1
"""How often the wait reads the kill and the clock (unmeasured; v1's `KILL_POLL_S`)."""
MAX_ANSWER_CHARS: Final = 4096
"""A line longer than this is no answer (v1's RN-42 bound)."""
READER_THREAD: Final = "steer-ask-console-read"
_OVERLONG: Final = "\x00overlong\n"
"""What the reader delivers for an overlong line: never an answer."""
_ENDED: Final = ""
"""What `LineSource.get` returns once stdin has ended (a real line is never empty)."""


class LineSource(Protocol):
    """The console's input: one persistent reader feeding a queue ([V2.121] VP-19, X7)."""

    def drain(self) -> None:
        """Drop every line that has arrived so far (type-ahead, answers to closed asks)."""
        ...

    def get(self, timeout_s: float, /) -> str | None:
        """The next line, waiting at most `timeout_s`; None when none came; `""` once the
        input has ended."""
        ...


class LineStream(Protocol):
    """What the reader reads: a text stream's `readline` (`sys.stdin` in the product)."""

    def readline(self, size: int = -1, /) -> str: ...


_READERS_LOCK: Final = threading.Lock()
_LIVE: list[threading.Thread] = []
"""The reader thread of this process while it lives: at most one ever exists."""


class LineReader:
    """The one reader of a stream: a daemon thread started on first use reads lines into a
    queue, so a blocking `readline` (which cannot be interrupted on Windows) is never owned by
    one ask: a timed-out or killed ask leaves no thread of its own that could swallow the next
    ask's line, and what arrives between asks is dropped when the next one opens. A second
    reader thread while one lives is refused (`gate_blocked`)."""

    def __init__(self, stream: LineStream) -> None:
        self._stream = stream
        self._queue: queue.Queue[str] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._ended = False

    def _start(self) -> None:
        with _READERS_LOCK:
            if self._thread is not None:
                return
            if any(t.is_alive() for t in _LIVE):
                raise _refuse("second_console_reader")
            _LIVE.clear()
            self._thread = threading.Thread(target=self._run, name=READER_THREAD, daemon=True)
            _LIVE.append(self._thread)
            self._thread.start()

    def _run(self) -> None:
        while True:
            try:
                line = self._stream.readline(MAX_ANSWER_CHARS + 1)
                if len(line) > MAX_ANSWER_CHARS:
                    while line and not line.endswith("\n"):  # the rest of the overlong line
                        line = self._stream.readline(MAX_ANSWER_CHARS + 1)
                    line = _OVERLONG
            except (AttributeError, OSError, ValueError, UnicodeError):
                line = _ENDED  # no stdin, or an unreadable one, answers nothing more
            self._queue.put(line)
            if line == _ENDED:
                return

    def drain(self) -> None:
        self._start()
        while True:
            try:
                line = self._queue.get_nowait()
            except queue.Empty:
                return
            self._ended = self._ended or line == _ENDED

    def get(self, timeout_s: float, /) -> str | None:
        self._start()
        if self._ended:
            return _ENDED
        try:
            line = self._queue.get(timeout=max(timeout_s, 0.0))
        except queue.Empty:
            return None
        self._ended = line == _ENDED
        return line

    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def join(self, timeout_s: float) -> None:
        """For tests: wait for the thread to end after its stream ended."""
        if self._thread is not None:
            self._thread.join(timeout_s)


_PROCESS: list[LineReader] = []


def process_reader() -> LineReader:
    """The process's one reader of `sys.stdin`, made on first call; its thread starts on the
    first ask that waits."""
    with _READERS_LOCK:
        if not _PROCESS:
            _PROCESS.append(LineReader(sys.stdin))
        return _PROCESS[0]


def _stdin_is_console() -> bool:
    """[V2.110] (7): whether stdin reads as an interactive console. Whether a pseudo-console
    reads as one is a later probe (packet 4c.5 P15)."""
    try:
        return bool(sys.stdin.isatty())
    except (AttributeError, ValueError, OSError):
        return False


def _nothing() -> None:
    return None


Reply = Literal["bound", "no", "code_needed", "help"]


class AskConsole:
    """The step 4 ask port (`loop.AskPort`): shows one ask on the person's screen and returns
    the answer token: `yes:<decision id>`, `no`, `unanswered` or `killed`. Never a bare `yes`.

    In order: the kill read, before anything is rendered ([V2.114] GC-12: killed, nothing is
    shown); a non-interactive stdin answers `no` with nothing shown ([V2.110] (7)); the render
    (an unknown reason token or any other value outside its closed tables answers
    `unanswered`, nothing shown); the block is written; every line that arrived before it is
    dropped; `on_open`; the wait on the injected clock, bounded by the console's own
    `timeout_s` (`unanswered` when it runs out) and polling the kill (`killed`); `on_close`.
    `on_open` and `on_close` are called exactly once each around the wait, whatever ends it:
    the seam for the monitor's ask bracket (another PR).

    The code ([V2.180] Q1, [V2.181] (1)): only `yes <code>` for the OPEN ask maps to
    `yes:<decision id>`; a wrong code answers `no` at once (one guess); a bare `yes` gets one
    line saying the code is needed and the wait goes on inside the same timeout; `no` answers
    no; any other line gets one line of help. Recorded edge ([V2.181] notes): when the open
    ask's code equals the code of the previous ask this console showed, a late answer to that
    ask would map to this one, so the ask answers `no` at once, with nothing shown (the gate
    may ask again under a new decision id). The code binds an answer to an ask; it does not
    authenticate the person (a process of the same user hosting Steer can answer).

    What it writes may hold names and text (the person's own screen); what it returns is a
    closed token, and it logs nothing."""

    def __init__(  # noqa: PLR0913 - the world's reads and the bounds, keyword-only
        self,
        *,
        killed: Callable[[], bool],
        clock: Callable[[], float],
        lines: LineSource | None = None,
        out: TextIO | None = None,
        interactive: Callable[[], bool] = _stdin_is_console,
        timeout_s: float = ASK_TIMEOUT_S,
        poll_s: float = POLL_S,
        on_open: Callable[[], None] = _nothing,
        on_close: Callable[[], None] = _nothing,
    ) -> None:
        self._killed = killed
        self._clock = clock
        self._lines = process_reader() if lines is None else lines
        self._out = sys.stderr if out is None else out
        self._interactive = interactive
        self._timeout_s = timeout_s
        self._poll_s = poll_s
        self._on_open = on_open
        self._on_close = on_close
        self._previous_code: str | None = None
        """The code of the last ask this console showed, in this process."""

    def __call__(self, ask: Ask, /) -> str:
        if self._killed():
            return "killed"
        if not self._interactive():
            return "no"
        try:
            block = render_ask(ask)
        except SteerError:
            return "unanswered"
        code = short_code(ask.decision_id)
        if code == self._previous_code:
            return "no"
        self._previous_code = code
        if not self._write(block):
            return "unanswered"
        self._lines.drain()
        self._on_open()
        try:
            return self._wait(ask.decision_id, code)
        finally:
            self._on_close()

    def _wait(self, decision_id: str, code: str) -> str:
        deadline = self._clock() + self._timeout_s
        while True:
            if self._killed():
                return "killed"
            left = deadline - self._clock()
            if left <= 0:
                return "unanswered"
            line = self._lines.get(min(self._poll_s, left))
            if line is None:
                continue
            if line == _ENDED:
                return "unanswered"
            if self._killed():
                return "killed"
            reply = _reply(line, code)
            if reply == "bound":
                return f"yes:{decision_id}"
            if reply == "no":
                return "no"
            needed = "the code is needed: " if reply == "code_needed" else ""
            self._write(f"{_PREFIX}{needed}type yes {code} to approve, or no to refuse\n")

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
    """One typed line against the open ask's code: `no` alone, in any case, is a no; `yes` and
    the code (any case, any whitespace around or between) is the bound yes; `yes` with anything
    else after it is a wrong code and a no at once (one guess); a bare `yes` needs the code;
    any other line gets help. Only the open ask's code is ever compared."""
    words = [word.lower() for word in line.split()]
    if words == ["no"]:
        return "no"
    if not words or words[0] != "yes":
        return "help"
    if len(words) == 1:
        return "code_needed"
    return "bound" if words == ["yes", code] else "no"
