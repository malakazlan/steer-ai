"""The step 4 ask console's wait (packet 4c.5 (B); [V2.110] (7), (10); [V2.114] GC-12; [V2.121]
VP-18 to VP-20; [V2.180] Q1; [V2.181] (1); [V2.187] (3) to (5); [V2.189]): who must be there,
the order of the ask's life, the reader and its stamps, the code, and the invariant that none
of these ever grants. A fake clock and a scripted reader drive most tests; the real reader runs
on in-memory streams and real pipes, with bounded queue waits only, and every thread is joined."""

from __future__ import annotations

import ast
import dataclasses
import inspect
import io
import os
import queue
import sys
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

import pytest

from steerai.errors import ErrorCode, SteerError
from steerai.loop2 import ask_console
from steerai.loop2.ask_console import (
    GRACE_S,
    MAX_ANSWER_CHARS,
    POLL_S,
    QUEUE_LINES,
    READER_THREAD,
    AskConsole,
    Bounds,
    ConsoleProcess,
    Line,
    LineReader,
    is_console,
    process_console,
    render_ask,
)
from steerai.loop2.consent import ASK_TIMEOUT_S
from steerai.orchestrator.gate import Ask
from tests.loop2.test_ask_console import CODE, DECISION, SEND_ENTER, ask
from tests.loop2.test_invariants_consent import Script, run

SECOND = "9b8a7c6d5e4f"


@pytest.fixture(autouse=True)
def _fresh_process(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """[V2.187] (7) AC-24/25: the process-wide state (the console, the live reader) is fresh for
    each test, and no reader thread outlives it."""
    monkeypatch.setattr(ask_console, "_PROCESS", [])
    monkeypatch.setattr(ask_console, "_LIVE", [])
    yield
    assert [t for t in threading.enumerate() if t.name == READER_THREAD] == []


# --- the scripted world --------------------------------------------------------------------------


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
    """A scripted reader on the fake clock: each line read at its time; `get` advances the
    clock by its timeout when nothing is read before then (no real waiting)."""

    world: World
    typed: list[tuple[float, str]] = field(default_factory=list)
    starts: bool = True
    settles: bool = True

    def start(self) -> bool:
        self.world.events.append("start")
        return self.starts

    def now(self) -> float:
        return self.world.now

    def settle(self, quiet_s: float, limit_s: float, /) -> bool:  # noqa: ARG002 - the shape
        self.world.events.append("settle")
        return self.settles

    def get(self, timeout_s: float, /) -> Line | None:
        self.world.events.append("get")
        self.typed.sort()
        if self.typed and self.typed[0][0] <= self.world.now + timeout_s:
            at, text = self.typed.pop(0)
            self.world.now = max(self.world.now, at)
            return Line(text, at)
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
    typed: list[tuple[float, str]] = field(default_factory=list)
    input_ok: bool = True
    output_ok: bool = True
    lines: Lines = field(init=False)
    process: ConsoleProcess = field(init=False)
    screen: Screen = field(init=False)
    console: AskConsole = field(init=False)

    def __post_init__(self) -> None:
        self.lines = Lines(self.world, list(self.typed))
        self.process = ConsoleProcess(self.lines)
        self.screen = Screen(self.world)
        self.console = self.another()

    def another(self, **hooks: Callable[[], None]) -> AskConsole:
        """A console on this rig's process (its reader, codes and open-ask lock)."""
        return AskConsole(
            killed=self.world.killed,
            clock=self.world.clock,
            process=self.process,
            out=self.screen,
            input_is_console=lambda: self.input_ok,
            output_is_console=lambda: self.output_ok,
            on_open=hooks.get("on_open", lambda: self.world.events.append("open")),
            on_close=hooks.get("on_close", lambda: self.world.events.append("close")),
        )

    def type(self, at: float, text: str) -> None:
        self.lines.typed.append((at, text))

    def after_block(self, shown: str) -> str:
        return self.screen.getvalue().split(shown, 1)[1]


def _closed(answer: str, decision_id: str = DECISION) -> bool:
    """G2: the console returns closed tokens only."""
    return answer in ("no", "unanswered", "killed", f"yes:{decision_id}")


LATER = GRACE_S + 5.0
"""A time well after the block was written and the grace window passed."""


# --- answers -------------------------------------------------------------------------------------


def test_the_open_asks_code_answers_with_the_bound_yes() -> None:
    rig = Rig(typed=[(LATER, f"yes {CODE}\n")])
    assert rig.console(SEND_ENTER) == f"yes:{DECISION}"
    assert rig.screen.getvalue() == render_ask(SEND_ENTER)


@pytest.mark.parametrize(
    ("typed", "closing"),
    [
        ([(LATER, "no\n")], "refused"),
        ([], "no answer in time"),
        ([(LATER, "")], "input ended"),
    ],
)
def test_every_ask_ending_without_a_yes_writes_one_closing_line(
    typed: list[tuple[float, str]], closing: str
) -> None:
    """[V2.187] (3) AC-17."""
    rig = Rig(typed=typed)
    rig.console(SEND_ENTER)
    assert rig.after_block(render_ask(SEND_ENTER)) == f"| ask {CODE} closed: {closing}\n"


def test_a_kill_set_before_the_ask_shows_nothing_and_answers_killed() -> None:
    """[V2.114] GC-12: the kill read comes before anything is started, rendered or written."""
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
    assert rig.screen.getvalue().endswith(f"| ask {CODE} closed: stopped\n")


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


class _Backwards:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> float:
        self.calls += 1
        return 100.0 if self.calls == 1 else 50.0


def test_a_clock_that_runs_back_ends_the_wait_unanswered() -> None:
    """[V2.187] (3) AC-26: the clock must be monotonic."""
    rig = Rig(typed=[(LATER, f"yes {CODE}\n")])
    console = AskConsole(
        killed=rig.world.killed,
        clock=_Backwards(),
        process=rig.process,
        out=rig.screen,
        input_is_console=lambda: True,
        output_is_console=lambda: True,
    )
    assert console(SEND_ENTER) == "unanswered"
    assert rig.screen.getvalue().endswith(f"| ask {CODE} closed: stopped\n")


@pytest.mark.parametrize(
    "bounds",
    [
        {"timeout_s": 0.0},
        {"timeout_s": -1.0},
        {"poll_s": 0.0},
        {"grace_s": -0.1},
        {"settle_quiet_s": 0.0},
        {"settle_limit_s": 0.0},
    ],
)
def test_bounds_that_are_not_positive_are_refused(bounds: dict[str, float]) -> None:
    with pytest.raises(SteerError):
        Bounds(**bounds)


# --- who is there ([V2.110] (7), [V2.187] (4)) ---------------------------------------------------


def test_a_non_interactive_input_shows_nothing_and_answers_no() -> None:
    """[V2.110] (7): `echo yes | steer` is not consent."""
    rig = Rig(input_ok=False, typed=[(0.0, f"yes {CODE}\n")])
    assert rig.console(SEND_ENTER) == "no"
    assert rig.screen.getvalue() == ""
    assert rig.world.events == ["kill_read"]


def test_an_output_that_is_not_a_console_shows_nothing_and_answers_no() -> None:
    """[V2.187] (4) AC-05: a redirected stream would receive names, text and the request."""
    rig = Rig(output_ok=False, typed=[(LATER, f"yes {CODE}\n")])
    assert rig.console(SEND_ENTER) == "no"
    assert rig.screen.getvalue() == ""
    assert rig.world.events == ["kill_read"]


def test_a_stream_with_no_descriptor_is_not_a_console() -> None:
    assert is_console(io.StringIO()) is False
    assert is_console(None) is False


def test_a_pipe_is_not_a_console() -> None:
    read, write = os.pipe()
    with os.fdopen(read, "r") as stream, os.fdopen(write, "w"):
        assert is_console(stream, lambda _fd: True) is False


def test_a_terminal_whose_console_mode_cannot_be_read_is_not_a_console(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """[V2.187] (4) AC-18: a character device (the runtime's terminal test is true) whose
    console mode read fails, as for the null device on Windows, is not a console."""
    monkeypatch.setattr(os, "isatty", lambda _fd: True)
    read, write = os.pipe()
    with os.fdopen(read, "r") as stream, os.fdopen(write, "w"):
        assert is_console(stream, lambda _fd: False) is False
        assert is_console(stream, lambda _fd: True) is True


@pytest.mark.windows
@pytest.mark.skipif(sys.platform != "win32", reason="the null device NUL is Windows only")
def test_the_null_device_reads_as_a_tty_but_is_not_a_console() -> None:
    """[V2.187] (4) AC-18, measured: `_isatty` is true for NUL (a character device), and the
    console mode read on its handle fails."""
    with open("NUL") as null:  # noqa: PTH123 - the device name, not a path
        assert os.isatty(null.fileno()) is True
        assert is_console(null) is False


# --- the life of an ask ([V2.187] (3)) ----------------------------------------------------------


def test_the_ask_runs_in_the_ruled_order() -> None:
    rig = Rig(typed=[(LATER, "no\n")])
    rig.console(SEND_ENTER)
    events = rig.world.events
    assert events[:5] == ["kill_read", "start", "settle", "open", "write"]
    assert events[-2:] == ["write", "close"]  # the closing line, then the bracket closes
    assert events.count("open") == events.count("close") == 1


@pytest.mark.parametrize("typed", [[(LATER, "no\n")], [(LATER, f"yes {CODE}\n")], []])
def test_open_and_close_wrap_the_write_and_the_wait_once_each(
    typed: list[tuple[float, str]],
) -> None:
    rig = Rig(typed=typed)
    rig.console(SEND_ENTER)
    events = rig.world.events
    assert events.count("open") == events.count("close") == 1
    assert events.index("open") < events.index("write") < events.index("close")


def test_a_raising_on_open_still_closes_once_shows_nothing_and_never_grants() -> None:
    """[V2.187] (3) AC-06/AC-15, principal B1."""
    rig = Rig(typed=[(LATER, f"yes {CODE}\n")])
    closes: list[str] = []

    def fail() -> None:
        raise SteerError(ErrorCode.GATE_BLOCKED, "bracket_failed")

    console = rig.another(on_open=fail, on_close=lambda: closes.append("close"))
    with pytest.raises(SteerError):
        console(SEND_ENTER)
    assert closes == ["close"]
    assert rig.screen.getvalue() == ""
    assert rig.process.shown(CODE) is False  # nothing shown, nothing recorded
    assert rig.process.claim() is True  # the open ask was released


def test_a_raising_on_close_after_a_yes_never_returns_the_grant() -> None:
    rig = Rig(typed=[(LATER, f"yes {CODE}\n")])

    def fail() -> None:
        raise SteerError(ErrorCode.GATE_BLOCKED, "bracket_failed")

    console = rig.another(on_open=lambda: None, on_close=fail)
    with pytest.raises(SteerError):
        console(SEND_ENTER)


@pytest.mark.parametrize("why", ["refused", "ended", "dead"])
def test_a_reader_that_cannot_start_shows_nothing_and_answers_unanswered(why: str) -> None:
    """[V2.187] (3) AC-12/AC-19, principal B3: checked before anything is rendered."""
    rig = Rig(typed=[(LATER, f"yes {CODE}\n")])
    rig.lines.starts = False
    assert rig.console(SEND_ENTER) == "unanswered", why
    assert rig.screen.getvalue() == ""
    assert "open" not in rig.world.events


def test_a_reader_that_does_not_settle_shows_nothing_and_answers_unanswered() -> None:
    rig = Rig(typed=[(LATER, f"yes {CODE}\n")])
    rig.lines.settles = False
    assert rig.console(SEND_ENTER) == "unanswered"
    assert rig.screen.getvalue() == ""
    assert "open" not in rig.world.events


def test_an_unknown_reason_token_shows_nothing_and_answers_unanswered() -> None:
    rig = Rig(typed=[(LATER, f"yes {CODE}\n")])
    assert rig.console(ask(reasons=("made_up_token",))) == "unanswered"
    assert rig.screen.getvalue() == ""
    assert "open" not in rig.world.events


def test_one_ask_may_be_open_per_process() -> None:
    """[V2.187] (3) AC-20: a second ask while one is open is refused before rendering."""
    rig = Rig(typed=[(LATER, "no\n")])
    inner: list[str] = []
    second = rig.another(on_open=lambda: None, on_close=lambda: None)

    def open_second() -> None:
        before = rig.screen.getvalue()
        inner.append(second(dataclasses.replace(SEND_ENTER, decision_id=SECOND)))
        inner.append(rig.screen.getvalue()[len(before) :])

    console = rig.another(on_open=open_second, on_close=lambda: None)
    assert console(SEND_ENTER) == "no"
    assert inner == ["unanswered", ""]


class _Broken(io.StringIO):
    def write(self, text: str) -> int:  # noqa: ARG002 - the stream's shape
        raise OSError("closed")


def test_a_block_that_cannot_be_written_answers_unanswered() -> None:
    world = World()
    console = AskConsole(
        killed=world.killed,
        clock=world.clock,
        process=ConsoleProcess(Lines(world, [(LATER, f"yes {CODE}\n")])),
        out=_Broken(),
        input_is_console=lambda: True,
        output_is_console=lambda: True,
    )
    assert console(SEND_ENTER) == "unanswered"


# --- type-ahead and closed asks ([V2.121] VP-19/20, [V2.187] (3), [V2.189] (1)) ----------------


@pytest.mark.parametrize("at", [0.0, GRACE_S / 2])
def test_a_line_read_before_the_block_and_its_grace_ended_is_dropped(at: float) -> None:
    rig = Rig(typed=[(at, f"yes {CODE}\n")])
    assert rig.console(SEND_ENTER) == "unanswered"


def test_a_line_read_after_the_grace_answers() -> None:
    rig = Rig(typed=[(GRACE_S + 0.01, f"yes {CODE}\n")])
    assert rig.console(SEND_ENTER) == f"yes:{DECISION}"


def test_an_answer_for_a_closed_ask_never_answers_the_next() -> None:
    rig = Rig()
    assert rig.console(SEND_ENTER) == "unanswered"
    rig.type(rig.world.now + 1.0, f"yes {CODE}\n")
    rig.world.now += 2.0
    second = dataclasses.replace(SEND_ENTER, decision_id=SECOND)
    assert rig.console(second) == "unanswered"


# --- the code ([V2.180] Q1, [V2.181] (1), [V2.187] (5), [V2.189]) -----------------------------


FULL_WIDTH_YES = "\uff59\uff45\uff53\u3000\uff13\uff46\uff12\uff41\n"


@pytest.mark.parametrize(
    "line",
    [
        f"yes {CODE}\n",
        f"YES {CODE.upper()}\n",
        f"  Yes {CODE.upper()}  \r\n",
        f"yes\t{CODE}\n",
        FULL_WIDTH_YES,
    ],
)
def test_yes_and_the_code_in_any_case_or_width_answers_the_bound_yes(line: str) -> None:
    rig = Rig(typed=[(LATER, line)])
    assert rig.console(SEND_ENTER) == f"yes:{DECISION}"


@pytest.mark.parametrize(
    "line", ["yes 3f2b\n", "yes 9b8a\n", "yes 3f2a9c0b1d4e\n", "yes 3f2\n", "yes 3f2a extra\n"]
)
def test_a_wrong_code_answers_no_at_once(line: str) -> None:
    """One guess: the right code typed after a wrong one is never read."""
    rig = Rig(typed=[(LATER, line), (LATER + 1.0, f"yes {CODE}\n")])
    assert rig.console(SEND_ENTER) == "no"
    assert rig.world.now == LATER


def test_a_bare_yes_asks_for_the_code_and_keeps_waiting() -> None:
    rig = Rig(typed=[(LATER, "yes\n"), (LATER + 4.0, f"yes {CODE}\n")])
    assert rig.console(SEND_ENTER) == f"yes:{DECISION}"
    assert rig.after_block(render_ask(SEND_ENTER)) == (
        f"| the code is needed: type yes {CODE} to approve, or no to refuse\n"
    )


def test_a_bare_yes_does_not_restart_the_timeout() -> None:
    rig = Rig(typed=[(100.0, "yes\n"), (100.5, "YES\n")])
    assert rig.console(SEND_ENTER) == "unanswered"
    assert ASK_TIMEOUT_S <= rig.world.now <= ASK_TIMEOUT_S + POLL_S


@pytest.mark.parametrize("line", ["no\n", "NO\n", " No \n", "\uff4e\uff4f\n"])
def test_a_bare_no_in_any_case_or_width_answers_no(line: str) -> None:
    rig = Rig(typed=[(LATER, line)])
    assert rig.console(SEND_ENTER) == "no"


@pytest.mark.parametrize(
    "line", ["\n", "y\n", "ok\n", f"yes:{DECISION}\n", f"yes{CODE}\n", f"{CODE}\n", "nope\n"]
)
def test_anything_else_gets_one_line_of_help_and_the_wait_goes_on(line: str) -> None:
    rig = Rig(typed=[(LATER, line), (LATER + 4.0, "no\n")])
    assert rig.console(SEND_ENTER) == "no"
    assert rig.after_block(render_ask(SEND_ENTER)) == (
        f"| type yes {CODE} to approve, or no to refuse\n| ask {CODE} closed: refused\n"
    )


def test_at_most_one_help_line_per_ask() -> None:
    """[V2.187] (3) AC-27."""
    rig = Rig(typed=[(LATER, "ok\n"), (LATER + 1, "yes\n"), (LATER + 2, "?\n")])
    rig.console(SEND_ENTER)
    assert rig.screen.getvalue().count("to approve, or no to refuse\n") == 2  # block + 1 help


def test_a_code_shown_earlier_in_the_process_answers_unanswered_with_nothing_shown() -> None:
    """[V2.187] (5) AC-16, [V2.189]: equal to ANY earlier shown code, in any console object of
    this process; unanswered, never a no the person did not give."""
    rig = Rig(typed=[(LATER, "no\n")])
    assert rig.console(SEND_ENTER) == "no"
    rig.type(rig.world.now + LATER, "no\n")
    assert rig.another()(dataclasses.replace(SEND_ENTER, decision_id=SECOND)) == "no"
    shown = rig.screen.getvalue()
    same_as_first = dataclasses.replace(SEND_ENTER, decision_id=CODE + "00000000")
    assert rig.another()(same_as_first) == "unanswered"
    assert rig.screen.getvalue() == shown


def test_only_a_shown_ask_records_its_code() -> None:
    """An ask refused before showing (a kill, a closed output, an unknown reason) leaves its
    code free; the next ask with that code is shown."""
    rig = Rig(typed=[(LATER, "no\n")])
    rig.world.kill_at = 0.0
    assert rig.console(SEND_ENTER) == "killed"
    rig.world.kill_at = None
    rig.output_ok = False
    assert rig.console(SEND_ENTER) == "no"
    rig.output_ok = True
    assert rig.console(ask(reasons=("made_up_token",))) == "unanswered"
    assert rig.process.shown(CODE) is False
    assert rig.console(SEND_ENTER) == "no"
    assert rig.process.shown(CODE) is True


def test_the_code_of_an_earlier_ask_typed_at_the_next_is_a_wrong_code() -> None:
    """The mapping from code to id happens only for the open ask."""
    rig = Rig(typed=[(LATER, "no\n")])
    rig.console(SEND_ENTER)
    rig.type(rig.world.now + LATER, f"yes {CODE}\n")
    assert rig.console(dataclasses.replace(SEND_ENTER, decision_id=SECOND)) == "no"


# --- the invariant ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "case",
    [
        "non_interactive",
        "output_redirected",
        "typed_before",
        "closed_ask",
        "kill_before",
        "past_timeout",
        "unknown",
        "wrong_code",
        "bare_yes",
        "earlier_code",
        "reader_refused",
    ],
)
def test_the_console_never_grants(case: str) -> None:
    """Packet 4c.5 invariants 6, 7: none of these ever returns the bound yes."""
    rig = Rig(input_ok=case != "non_interactive", output_ok=case != "output_redirected")
    shown = SEND_ENTER
    rig.type(LATER, f"yes {CODE}\n")
    if case == "typed_before":
        rig.lines.typed = [(0.0, f"yes {CODE}\n")]
    if case == "kill_before":
        rig.world.kill_at = 0.0
    if case == "past_timeout":
        rig.lines.typed = [(ASK_TIMEOUT_S + POLL_S + 1.0, f"yes {CODE}\n")]
    if case == "unknown":
        shown = ask(reasons=("made_up_token",))
    if case == "wrong_code":
        rig.lines.typed = [(LATER, "yes 0000\n")]
    if case == "bare_yes":
        rig.lines.typed = [(LATER, "yes\n")]
    if case == "reader_refused":
        rig.lines.starts = False
    if case == "earlier_code":
        rig.process.show(CODE)
    if case == "closed_ask":
        rig.lines.typed = []
        assert rig.console(dataclasses.replace(SEND_ENTER, decision_id=SECOND)) == "unanswered"
        rig.type(rig.world.now + 1.0, f"yes {CODE}\n")
        rig.world.now += 2.0
    answer = rig.console(shown)
    assert _closed(answer)
    assert not answer.startswith("yes")


def test_the_console_never_prints_and_never_logs() -> None:
    """G2: the console writes to its injected stream only; it returns closed tokens."""
    source = inspect.getsource(ask_console)
    calls = {
        n.func.id
        for n in ast.walk(ast.parse(source))
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
    }
    assert "print" not in calls
    assert "logging" not in source


# --- the real reader -----------------------------------------------------------------------------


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


def test_the_reader_is_not_started_at_import_or_by_the_process_console() -> None:
    console = process_console()
    assert console is process_console()
    assert isinstance(console.lines, LineReader)
    assert not console.lines.alive()


def test_the_reader_delivers_stamped_lines_in_order_then_the_end() -> None:
    reader = LineReader(io.StringIO("no\nyes 3f2a\n"))
    assert reader.start() in (True, False)  # the stream may already have ended
    first, second, end = reader.get(5.0), reader.get(5.0), reader.get(5.0)
    assert first is not None and second is not None and end is not None  # noqa: PT018
    assert (first.text, second.text, end.text) == ("no\n", "yes 3f2a\n", "")
    assert first.at <= second.at <= end.at
    reader.join(5.0)
    again = reader.get(5.0)
    assert again is not None
    assert again.text == ""
    assert reader.start() is False


def test_at_most_one_reader_thread_ever_exists() -> None:
    """[V2.181] (6): a second reader while one lives is refused (False, never a thread)."""
    held = _Held()
    first = LineReader(held)
    try:
        assert first.start() is True
        assert LineReader(_Held()).start() is False
        assert first.start() is True  # the same reader again starts nothing new
        assert len([t for t in threading.enumerate() if t.name == READER_THREAD]) == 1
    finally:
        held.end()
        first.join(5.0)
    assert not first.alive()


def test_the_queue_is_bounded() -> None:
    """[V2.187] (3) AC-27: a line that finds the queue full is dropped."""
    reader = LineReader(io.StringIO("x\n" * (QUEUE_LINES * 3)))
    reader.start()
    reader.join(5.0)
    assert reader.queued() <= QUEUE_LINES


def test_an_overlong_line_is_no_answer() -> None:
    padded = f"yes {CODE}" + " " * MAX_ANSWER_CHARS + "\n"
    reader = LineReader(io.StringIO(padded + "no\n"))
    reader.start()
    first, second = reader.get(5.0), reader.get(5.0)
    assert first is not None
    assert first.text.strip() != f"yes {CODE}"
    assert second is not None
    assert second.text == "no\n"
    reader.join(5.0)


class _Unreadable:
    def readline(self, size: int = -1, /) -> str:  # noqa: ARG002 - the stream's shape
        raise OSError("closed")


@pytest.mark.parametrize("stream", [_Unreadable(), None])
def test_an_unreadable_or_missing_stdin_ends_the_input(stream: _Unreadable | None) -> None:
    """No stdin (a windowed process) or an unreadable one ends the input: no answer."""
    reader = LineReader(stream)  # type: ignore[arg-type]  # None: `sys.stdin` without a console
    reader.start()
    got = reader.get(5.0)
    assert got is not None
    assert got.text == ""
    reader.join(5.0)
    assert not reader.alive()
    assert reader.start() is False
    assert reader.settle(0.01, 0.05) is False


class _Pipe:
    def __init__(self) -> None:
        read, write = os.pipe()
        self.reader_end = os.fdopen(read, "r", encoding="utf-8", newline="")
        self.writer_end = os.fdopen(write, "w", encoding="utf-8", newline="")

    def type(self, text: str) -> None:
        self.writer_end.write(text)
        self.writer_end.flush()

    def close(self) -> None:
        self.writer_end.close()


class _Stepping:
    """A fake monotonic clock that moves on each read, so a wait ends in a few short polls."""

    def __init__(self, step: float) -> None:
        self.now = 0.0
        self.step = step

    def __call__(self) -> float:
        self.now += self.step
        return self.now


def _pipe_console(process: ConsoleProcess) -> AskConsole:
    return AskConsole(
        killed=lambda: False,
        clock=_Stepping(0.05),
        process=process,
        out=io.StringIO(),
        input_is_console=lambda: True,
        output_is_console=lambda: True,
        bounds=Bounds(timeout_s=0.1, poll_s=0.01),
    )


TYPE_AHEAD_RUNS = 20


def test_type_ahead_on_a_real_pipe_never_grants_with_a_cold_reader() -> None:
    """[V2.189] (1): the line is in the pipe before the first ask starts the reader."""
    grants = 0
    for run_no in range(TYPE_AHEAD_RUNS):
        decision = f"{0xC000 + run_no:04x}aaaaaaaa"
        pipe = _Pipe()
        reader = LineReader(pipe.reader_end)
        pipe.type(f"yes {decision[:4]}\n")
        answer = _pipe_console(ConsoleProcess(reader))(
            dataclasses.replace(SEND_ENTER, decision_id=decision)
        )
        grants += answer == f"yes:{decision}"
        pipe.close()
        reader.join(5.0)
        pipe.reader_end.close()
    assert grants == 0


def test_type_ahead_on_a_real_pipe_never_grants_with_a_warm_reader() -> None:
    """[V2.189] (1): the reader already runs; the line is written just before each ask."""
    pipe = _Pipe()
    reader = LineReader(pipe.reader_end)
    process = ConsoleProcess(reader)
    grants = 0
    try:
        assert reader.start() is True
        for run_no in range(TYPE_AHEAD_RUNS):
            decision = f"{0xA000 + run_no:04x}aaaaaaaa"
            pipe.type(f"yes {decision[:4]}\n")
            answer = _pipe_console(process)(dataclasses.replace(SEND_ENTER, decision_id=decision))
            grants += answer == f"yes:{decision}"
    finally:
        pipe.close()
        reader.join(5.0)
        pipe.reader_end.close()
    assert grants == 0


@dataclass
class _Person:
    """A real reader on a real pipe, with a person who types the answer only once the console
    is waiting and the grace window has passed (bounded real waits, no sleeping)."""

    pipe: _Pipe
    reader: LineReader
    line: str
    first_get: float | None = None
    typed: bool = False
    consumed: bool = False

    def start(self) -> bool:
        return self.reader.start()

    def now(self) -> float:
        return self.reader.now()

    def settle(self, quiet_s: float, limit_s: float, /) -> bool:
        return self.reader.settle(quiet_s, limit_s)

    def get(self, timeout_s: float, /) -> Line | None:
        now = self.reader.now()
        self.first_get = now if self.first_get is None else self.first_get
        if not self.typed and now - self.first_get > GRACE_S:
            self.typed = True
            self.pipe.type(self.line)
        got = self.reader.get(timeout_s)
        self.consumed = self.consumed or (got is not None and got.text == self.line)
        return got

    def clock(self) -> float:
        """Still until the typed line was read, then past any deadline: the wait ends."""
        return 1e9 if self.consumed else 0.0


@pytest.mark.parametrize(("typed", "granted"), [("yes {code}\n", True), ("yes\n", False)])
def test_the_console_with_its_real_reader_through_the_gate(typed: str, granted: bool) -> None:
    """[V2.187] (7): the gate pass asks the real console on a real pipe; only `yes <code>` for
    this ask is a grant, and a bare yes writes and dispatches nothing."""
    pipe = _Pipe()
    reader = LineReader(pipe.reader_end)
    people: list[_Person] = []

    def answer(shown: Ask) -> str:
        person = _Person(pipe, reader, typed.format(code=shown.decision_id[:4]))
        people.append(person)
        console = AskConsole(
            killed=lambda: False,
            clock=person.clock,
            process=ConsoleProcess(person),
            out=io.StringIO(),
            input_is_console=lambda: True,
            output_is_console=lambda: True,
            bounds=Bounds(poll_s=0.02),
        )
        return console(shown)

    script = Script(answer=answer)
    try:
        end = run(script)
    finally:
        pipe.close()
        reader.join(5.0)
        pipe.reader_end.close()
    assert [p.consumed for p in people] == [True]
    if granted:
        assert end.kind == "dispatched"
        assert len(script.dispatched) == 1
    else:
        assert (end.kind, end.token) == ("ended", "unanswered")
        assert "write_ahead" not in script.events
        assert script.dispatched == []


SETTLE_RUNS = 20


def test_settle_reads_a_line_written_just_before_it_on_a_real_pipe() -> None:
    """[V2.189] (1): a line already in the pipe when the ask settles the reader is read (and
    stamped) before settle returns, warm reader, every time."""
    pipe = _Pipe()
    reader = LineReader(pipe.reader_end)
    unread = 0
    try:
        assert reader.start() is True
        assert reader.settle(0.05, 1.0) is True
        for run_no in range(SETTLE_RUNS):
            pipe.type(f"line {run_no}\n")
            assert reader.settle(0.05, 1.0) is True
            unread += reader.queued() != 1
            reader.get(0.0)
    finally:
        pipe.close()
        reader.join(5.0)
        pipe.reader_end.close()
    assert unread == 0


class _Endless:
    """Input that never stops: every read returns a line at once, until `end`."""

    def __init__(self) -> None:
        self._ended = threading.Event()

    def readline(self, size: int = -1, /) -> str:  # noqa: ARG002 - the stream's shape
        return "" if self._ended.is_set() else "x\n"

    def end(self) -> None:
        self._ended.set()


class _ReaderClock:
    """A clock only the reader thread moves, one millisecond per reading: a pause of the
    scheduler is never counted as quiet, only the reader's own steps are."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._ms = 0

    def __call__(self) -> float:
        with self._lock:
            if threading.current_thread().name == READER_THREAD:
                self._ms += 1
            return self._ms / 1000


def test_settle_fails_on_input_that_never_stops() -> None:
    """#581: on the wall clock a typist thread starved for `quiet_s` under load is real quiet.
    With input that is always there and a clock the reader moves, a read lasts one step, so
    `quiet_s` is never reached and the limit is."""
    endless = _Endless()
    reader = LineReader(endless, clock=_ReaderClock())
    try:
        assert reader.start() is True
        assert reader.settle(0.05, 0.3) is False
    finally:
        endless.end()
        reader.join(5.0)
    assert not reader.alive()


class _HalfWritten(io.StringIO):
    """A stream that takes part of the block, then fails."""

    def write(self, text: str) -> int:
        super().write(text[: len(text) // 2])
        raise OSError("gone")


class _NothingWritten(io.StringIO):
    def write(self, text: str) -> int:  # noqa: ARG002 - the stream's shape
        raise OSError("gone")


@pytest.mark.parametrize("stream", [_HalfWritten, _NothingWritten])
def test_a_write_that_fails_still_counts_its_code_as_shown(stream: type[io.StringIO]) -> None:
    """The tester's M16, the rule chosen: the code is recorded when the write is attempted, so
    a block that failed part-way (the person may have seen part of it), or even before its
    first byte, counts as shown; a later ask with that code answers unanswered, not shown."""
    world = World()
    process = ConsoleProcess(Lines(world, [(LATER, f"yes {CODE}\n")]))
    out = stream()
    console = AskConsole(
        killed=world.killed,
        clock=world.clock,
        process=process,
        out=out,
        input_is_console=lambda: True,
        output_is_console=lambda: True,
    )
    assert console(SEND_ENTER) == "unanswered"
    assert process.shown(CODE) is True
    written = out.getvalue()
    assert console(SEND_ENTER) == "unanswered"
    assert out.getvalue() == written


@dataclass
class _LateQueue:
    """The real reader, whose queue the console reads only after the grace window: the line
    was read (its read completed) while the block was being shown, before the grace ended."""

    pipe: _Pipe
    reader: LineReader
    line: str
    waited: bool = False
    got: list[Line] = field(default_factory=list)

    def start(self) -> bool:
        return self.reader.start()

    def now(self) -> float:
        return self.reader.now()

    def settle(self, quiet_s: float, limit_s: float, /) -> bool:
        return self.reader.settle(quiet_s, limit_s)

    def type_now(self) -> None:
        self.pipe.type(self.line)

    def get(self, timeout_s: float, /) -> Line | None:
        if not self.waited:
            self.waited = True
            threading.Event().wait(GRACE_S + 0.1)  # the queue is read only after the grace
        got = self.reader.get(timeout_s)
        if got is not None:
            self.got.append(got)
        return got

    def clock(self) -> float:
        """Still until the typed line was taken from the queue, then past any deadline."""
        return 1e9 if self.got else 0.0


def test_a_lines_stamp_is_when_its_read_completed_not_when_the_queue_was_read() -> None:
    """The tester's N3: a line whose read completed before the grace ended is dropped even
    when the console takes it from the queue after the grace."""
    pipe = _Pipe()
    reader = LineReader(pipe.reader_end)
    late = _LateQueue(pipe, reader, f"yes {CODE}\n")
    console = AskConsole(
        killed=lambda: False,
        clock=late.clock,
        process=ConsoleProcess(late),
        out=io.StringIO(),
        input_is_console=lambda: True,
        output_is_console=lambda: True,
        bounds=Bounds(poll_s=0.02),
        on_open=late.type_now,
    )
    try:
        assert console(SEND_ENTER) == "unanswered"
    finally:
        pipe.close()
        reader.join(5.0)
        pipe.reader_end.close()
    assert [line.text for line in late.got] == [f"yes {CODE}\n"]
