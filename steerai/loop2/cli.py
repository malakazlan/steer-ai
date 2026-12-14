"""`python -m steerai.run --loop v2`: the v2 loop switched on (slice 7b, [V2.53]).

`--loop v2 --goal TEXT (--hwnd N | --window TITLE)`, with the budgets and the price file. It
refuses to start unless step 3 is ready; it binds exactly one window through v1's matcher (the
console excluded, candidates listed otherwise); it reads the price file (`loop2.price`) and the
budgets, none unlimited; it prints the run header with every limit in force; it runs the task on
its own loop thread, where COM is released on every path; and it writes one JSON line on stdout
with the use against each limit, the limit that paused the task, the listing and focus counts
and the world's report. No `--plan`, no `--desktop` (step 7) and no debug trace flag
(invariant 4: only a probe that builds the config itself reaches the debug level).
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import time
import traceback
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final, Literal, TextIO, assert_never, get_args

from steerai.errors import (
    DETAIL_CLOAK_UNREADABLE,
    DETAIL_LOOP_V2_NOT_READY,
    DETAIL_MINIMIZED,
    DETAIL_NO_MATCH,
    DETAIL_USAGE,
    ErrorCode,
    SteerError,
)
from steerai.loop2 import ready as ready_step
from steerai.loop2.claims import ClaimToken, Withheld
from steerai.loop2.controller import AUDIT_PROMPT_VERSION_BY_STEP, PROMPT_VERSION_BY_STEP
from steerai.loop2.decide_port import TaskGenerations
from steerai.loop2.gate_key import GATED_PORT_DETAILS
from steerai.loop2.history import UIA_CONTROL_TYPES
from steerai.loop2.ledger_start import LedgerRoot as LedgerRoot  # noqa: PLC0414 - re-exported
from steerai.loop2.ledger_start import LedgerStartError
from steerai.loop2.live_world import (
    LIVE_STEPS,
    LiveConfig,
    LiveWorld,
    LossReport,
    Platform,
    run_on_loop_thread,
)
from steerai.loop2.loop import (
    AUDIT_COUNTS,
    INTAKE_COUNTS,
    STEP_PORTS_MISMATCH,
    Ports,
    RiskWhy,
    Step4Outcome,
    TaskOutcome,
)
from steerai.loop2.price import STALE_DAYS, PriceFile, load_price
from steerai.loop2.query import CommitText, GuardRule
from steerai.loop2.record import OUTCOMES
from steerai.loop2.runner import (
    DraftCause,
    SendConflict,
    SendOutcome,
    SendTypeWhy,
    UnboundWhy,
    run_task,
)
from steerai.loop2.send_verdict import VerdictToken
from steerai.loop2.task import Budgets, Envelope, Step, Task
from steerai.orchestrator.console import escape_text
from steerai.orchestrator.contracts import RISKS
from steerai.orchestrator.trace import JsonLinesTrace, NullTrace, Trace
from steerai.planner.claude_planner import DEFAULT_MODEL
from steerai.probes.windows import WindowInfo
from steerai.run import (
    EXIT_BLOCKED,
    EXIT_DONE,
    EXIT_ERROR,
    EXIT_PAUSED,
    EXIT_STOPPED,
    EXIT_USAGE,
    RunnerError,
    UsageError,
    _hwnd,
    _usable_goal,
    resolve_window,
)
from steerai.session.monitor import DEFAULT_KILL_KEY, parse_kill_key
from steerai.world.reads import ReadCost

DEFAULT_BUDGETS: Final = (20, 40, 400_000, 300.0)
"""[V2.53] (3), provisional: model calls, actions, tokens, wall seconds."""
STEPS: Final[tuple[Step, ...]] = (3, 4)
"""[V2.86] (4): the steps `--step` takes."""
BUDGET_TOKENS: Final = frozenset(
    {"max_actions", "max_model_calls", "max_tokens", "max_cost", "max_wall"}
)
EXIT_FOR: Final[Mapping[str, int]] = {
    "done": EXIT_DONE,
    "paused": EXIT_PAUSED,
    "asked": EXIT_PAUSED,
    "blocked": EXIT_BLOCKED,
    "stopped": EXIT_STOPPED,
    "cannot": EXIT_STOPPED,
}
"""The task's status as v1's exit codes; `asked` waits for the person as a pause does."""
Step4Form = Literal["count", "flag", "seconds", "tally", "send_outcome", "text_left"]
"""How a step 4 field is written ([V2.135] Q17): a whole count, a boolean, seconds (3 places),
a tally of (token, count) pairs as an object with its keys sorted, the closed `send_outcome`
set or null, and `text_left_in_field` (a count, `unknown`, or null when not counted)."""
STEP4_LINE: Final[Mapping[str, Step4Form]] = MappingProxyType(
    {
        "withheld": "tally",
        "selectable_cited": "tally",
        "submitted_unread": "count",
        "claims_ended": "count",
        "partial_matches": "count",
        "not_settled": "count",
        "latched_high": "tally",
        "state_verb_deny": "count",
        "send_types": "tally",
        "send_conflicts": "tally",
        "unbound_sends": "tally",
        "unnamed_targets": "count",
        "commit_guards": "tally",
        "asks": "count",
        "ask_wait_s": "seconds",
        "goal_check_errors": "count",
        "decision_ids_reused": "count",
        "gate_internal": "count",
        "void_failed": "count",
        "void_refused": "count",
        "settle_failed": "count",
        "send_outcome": "send_outcome",
        "gate_passes": "count",
        "ledger_errors": "count",
        "url_unread": "count",
        "foreign_drafts": "tally",
        "caution_closes": "tally",
        "unnamed_drafts": "count",
        "port_details": "tally",
        "verdict_tokens": "tally",
        "verdict_mid_tokens": "tally",
        "text_left_in_field": "text_left",
        "latch_lifted": "flag",
        "sends_after_send": "count",
        "send_claims": "count",
    }
)
"""[V2.135] Q17, [V2.103] Q10: every `Step4Outcome` field that is not a `TaskOutcome` field,
and how the final line writes it. Closed: a field with no row fails a test, and no field is
written by a default."""
SEND_OUTCOMES: Final = frozenset(get_args(SendOutcome))
TALLY_KEYS: Final[Mapping[str, frozenset[str]]] = MappingProxyType(
    {
        "withheld": frozenset(get_args(Withheld)),
        "selectable_cited": UIA_CONTROL_TYPES,
        "latched_high": frozenset(get_args(RiskWhy)),
        # the runner counts two words beyond `SendTypeWhy` at its counting sites
        "send_types": frozenset(get_args(SendTypeWhy)) | {"allowed", "focus_allowed"},
        "send_conflicts": frozenset(get_args(SendConflict)),
        "unbound_sends": frozenset(get_args(UnboundWhy)),
        "commit_guards": frozenset(get_args(CommitText)) | frozenset(get_args(GuardRule)),
        "foreign_drafts": frozenset(get_args(DraftCause)),
        "caution_closes": OUTCOMES,
        "port_details": frozenset(GATED_PORT_DETAILS),
        "verdict_tokens": frozenset(get_args(ClaimToken)) | frozenset(get_args(VerdictToken)),
        "verdict_mid_tokens": frozenset(get_args(ClaimToken)) | frozenset(get_args(VerdictToken)),
    }
)
"""[V2.184] (2): each tally's closed keys, from its producer's closed set; a key outside it is
a `FinalLineError`. `caution_closes` keeps the ledger's own outcome words ([V2.184])."""
NUMERIC_ROLE: Final = re.compile(r"[0-9]+")
"""[V2.184] (2): `selectable_cited` may also hold plain decimal digits, the snapshot's role for a
control type id it has no name for (`probes.uia_snapshot`)."""
DETAIL_FINAL_LINE_INVALID: Final = "final_line_invalid"
"""[V2.184] (1): the closed detail of the error line written when a step 4 field does not fit
its row; the ledger keeps the truth about any send."""


class FinalLineError(ValueError):
    """[V2.184] (1): a step 4 field that does not fit its row of `STEP4_LINE`. It carries the
    field's name (a closed key) and never the value."""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field


@dataclass(frozen=True)
class V2Options:
    goal: str
    window: str | None
    hwnd: int | None
    task_id: str
    kill_key: str
    trace: Path | None
    price_file: Path
    max_model_calls: int
    max_actions: int
    max_tokens: int
    max_wall_s: float
    hook_helper: bool = False
    """[V2.60]: the hooks in their own helper process (`--hook-helper`); off by default."""
    step: Step = 3
    """[V2.86] (4): the step the task runs under (`--step`); 3 unless chosen."""


@dataclass(frozen=True)
class V2Deps:
    """The run's collaborators, injected so the command line runs pure in tests."""

    list_windows: Callable[[], Sequence[WindowInfo]]
    exclusions: Callable[[], tuple[set[int], set[int]]]
    """(hwnds, pids) never to bind: this console and its process tree (v1's RN-15)."""
    platform: Callable[[], Platform]
    today: Callable[[], date]
    image_of: Callable[[int], str]
    """A process's image name, lower case (v1's `process_name`): bound with the listed pid."""
    input_methods: Callable[[], Sequence[int]]
    """[V2.63] Q3: the installed input locales (HKLs); OSError when unread."""
    ime_record: Callable[[], Mapping[str, Any] | None]
    """[V2.63] Q3: the open-IME probe's recorded pass on this machine (`ime_gate`)."""
    ready: Callable[[int], bool] = ready_step
    live_steps: frozenset[Step] = LIVE_STEPS
    """Packet 4c.4 A7: the steps the live world builds ports for."""
    clock: Callable[[], float] = field(default=time.monotonic)
    pause: Callable[[float], None] = field(default=time.sleep)
    ledger_root: Path | None = None
    """[V2.103] Q3, [V2.181] (4): a ledger root other than the default, set only where tests
    build the run (no flag sets it); the final line records `override`, never the path."""
    wrap_ports: Callable[[Ports], Ports] | None = None
    """[V2.208] (1): the Layer B probe's in-memory counts around the task's ports, set only by
    that probe and tests (no flag sets it); None runs the ports as the world built them."""


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> Any:  # Any: never returns; a usage error exits 1
        raise UsageError(message)


def _positive_int(text: str) -> int:
    try:
        value = int(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("expected a whole number") from exc
    if value <= 0:
        raise argparse.ArgumentTypeError("must be above zero: no budget is unlimited")
    return value


def _positive_seconds(text: str) -> float:
    try:
        value = float(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("expected a number of seconds") from exc
    if not (math.isfinite(value) and value > 0):
        raise argparse.ArgumentTypeError("must be finite and above zero")
    return value


def parse_v2(argv: Sequence[str]) -> V2Options:
    parser = _Parser(prog="python -m steerai.run --loop v2", allow_abbrev=False)
    parser.add_argument("--loop", choices=["v2"], required=True)
    parser.add_argument("--goal", required=True, help="what the person asks for")
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--window", help="title substring of the one window to act on")
    which.add_argument("--hwnd", type=_hwnd, help="the window handle instead of a title")
    parser.add_argument("--task-id", default=None)
    parser.add_argument("--kill-key", default=DEFAULT_KILL_KEY)
    parser.add_argument("--trace", type=Path, default=None, help="the clear JSON-lines trace")
    parser.add_argument("--price-file", type=Path, default=None)
    calls, actions, tokens, wall = DEFAULT_BUDGETS
    parser.add_argument("--max-model-calls", type=_positive_int, default=calls)
    parser.add_argument("--max-actions", type=_positive_int, default=actions)
    parser.add_argument("--max-tokens", type=_positive_int, default=tokens)
    parser.add_argument("--max-wall-s", type=_positive_seconds, default=wall)
    parser.add_argument(
        "--hook-helper",
        action="store_true",
        help="run the hooks and the kill key in a helper process ([V2.60])",
    )
    parser.add_argument(
        "--step",
        type=int,
        choices=STEPS,
        default=3,
        help="the V2 step to run under ([V2.86] (4)); 4 refuses until step 4 is built",
    )
    try:
        args = parser.parse_args(list(argv))
    except argparse.ArgumentError as exc:
        raise UsageError(str(exc)) from exc
    try:
        parse_kill_key(args.kill_key)
    except ValueError as exc:
        raise UsageError(str(exc)) from exc
    return V2Options(
        goal=_usable_goal(args.goal),
        window=args.window,
        hwnd=args.hwnd,
        task_id=args.task_id or f"task-{uuid.uuid4().hex[:12]}",
        kill_key=str(args.kill_key),
        trace=args.trace,
        price_file=args.price_file if args.price_file is not None else _default_price_file(),
        max_model_calls=args.max_model_calls,
        max_actions=args.max_actions,
        max_tokens=args.max_tokens,
        max_wall_s=args.max_wall_s,
        hook_helper=bool(args.hook_helper),
        step=4 if args.step == 4 else 3,  # argparse held it to `STEPS`
    )


def _default_price_file() -> Path:
    """`%LOCALAPPDATA%/steer/price.json`; with LOCALAPPDATA unset, a refusal, never the working
    directory (#361 H11)."""
    root = os.environ.get("LOCALAPPDATA")
    if not root:
        raise UsageError("LOCALAPPDATA is unset: give the price file with --price-file")
    return Path(root) / "steer" / "price.json"


def bind_window(
    windows: Sequence[WindowInfo],
    exclusions: tuple[set[int], set[int]],
    *,
    hwnd: int | None,
    title: str | None,
) -> WindowInfo:
    """[V2.53] (1): v1's matcher (`run._pick_window` without `--desktop`): exactly one window,
    never this console, never minimized or on an unreadable desktop. A test holds the two equal."""
    excluded_hwnds, excluded_pids = exclusions
    if hwnd is not None:
        listed = [w for w in windows if w.hwnd == hwnd]
        if not listed:
            raise RunnerError(ErrorCode.ELEMENT_NOT_FOUND, DETAIL_NO_MATCH, windows)
        window = listed[0]
        if window.hwnd in excluded_hwnds or window.pid in excluded_pids:
            raise UsageError("--hwnd names this runner's own console")
        if window.minimized:
            raise RunnerError(ErrorCode.ELEMENT_NOT_ACTIONABLE, DETAIL_MINIMIZED, listed)
        if window.cloak_unreadable:
            raise RunnerError(ErrorCode.WINDOW_OTHER_DESKTOP, DETAIL_CLOAK_UNREADABLE, listed)
        return window
    if title is None:
        raise UsageError("--window or --hwnd is required")
    return resolve_window(
        windows, title, excluded_hwnds=excluded_hwnds, excluded_pids=excluded_pids
    )


def real_deps() -> V2Deps:
    from steerai.loop2.ime_gate import read_record, steer_dir  # noqa: PLC0415
    from steerai.loop2.live_world import WindowsPlatform  # noqa: PLC0415 - Windows only
    from steerai.probes.ime_probe import installed_layouts  # noqa: PLC0415 - Windows only
    from steerai.probes.windows import (  # noqa: PLC0415 - Windows only
        console_exclusions,
        list_top_windows,
        process_name,
    )

    return V2Deps(
        list_windows=list_top_windows,
        exclusions=console_exclusions,
        platform=WindowsPlatform,
        today=date.today,
        image_of=lambda pid: process_name(pid).lower(),
        input_methods=installed_layouts,
        ime_record=lambda: read_record(steer_dir()),
    )


def main(
    argv: Sequence[str],
    *,
    deps: V2Deps | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    out = _Out(sys.stdout if stdout is None else stdout, sys.stderr if stderr is None else stderr)
    try:
        options = parse_v2(argv)
    except UsageError as exc:
        out.note(f"usage error: {exc}")
        return out.error(None, DETAIL_USAGE, task_id=None)
    return _run_parsed(options, real_deps() if deps is None else deps, out)


def run_parsed(options: V2Options, *, deps: V2Deps, stdout: TextIO, stderr: TextIO) -> int:
    """[V2.208] (1): the post-parse entry: everything `main` does after the parse, for a caller
    that holds parsed options (the Layer B probe, in process). Same refusals, same run."""
    return _run_parsed(options, deps, _Out(stdout, stderr))


def _run_parsed(  # noqa: PLR0911 - one return per start refusal, in order
    options: V2Options, deps: V2Deps, out: _Out
) -> int:
    if not deps.ready(options.step):  # [V2.86] (4): step 4 refuses until it is built
        out.note(f"error: loop v2 is not built yet: step {options.step}")
        return out.error(None, DETAIL_LOOP_V2_NOT_READY, task_id=options.task_id)
    if options.step not in deps.live_steps:  # packet 4c.4 A7: before any world is built
        out.note(f"error: the live world builds no ports for step {options.step}")
        return out.error(None, STEP_PORTS_MISMATCH, task_id=options.task_id)
    try:
        price = load_price(options.price_file, model=DEFAULT_MODEL, today=deps.today())
    except SteerError as exc:
        return out.error(exc.code, exc.message, task_id=options.task_id)
    refused = _ime_refused(deps)
    if refused is not None:
        out.note(
            "error: a Chinese, Japanese or Korean IME is installed and the open-IME probe has no "
            "recorded pass on this machine: run python -m steerai.probes.ime_probe first"
        )
        return out.error(ErrorCode.GATE_BLOCKED, refused, task_id=options.task_id)
    try:
        window = bind_window(
            deps.list_windows(), deps.exclusions(), hwnd=options.hwnd, title=options.window
        )
    except RunnerError as exc:
        out.candidates(exc.candidates)
        return out.error(exc.code, exc.detail, task_id=options.task_id)
    except UsageError as exc:
        out.note(f"usage error: {exc}")
        return out.error(None, DETAIL_USAGE, task_id=options.task_id)
    return _run(options, deps, out, price, window)


def _ime_refused(deps: V2Deps) -> str | None:
    """[V2.63] Q3, before anything is built: an installed input method list that cannot be read
    proves nothing either, so it refuses the same way."""
    from steerai.loop2.ime_gate import UNPROBED, ime_refusal  # noqa: PLC0415 - at start only

    try:
        installed = deps.input_methods()
    except OSError:
        return UNPROBED
    return ime_refusal(installed, deps.ime_record)


def _run(options: V2Options, deps: V2Deps, out: _Out, price: PriceFile, window: WindowInfo) -> int:
    task = Task(
        id=options.task_id,
        goal=options.goal,
        subgoals=(),
        envelope=Envelope(grants=(), mode="bootstrap"),
        budgets=Budgets(
            max_actions=options.max_actions,
            max_model_calls=options.max_model_calls,
            max_tokens=options.max_tokens,
            max_cost_usd=price.max_cost_usd,
            max_wall_s=options.max_wall_s,
            price=price.price,
        ),
        history=[],
        step=options.step,
    )
    trace: Trace = NullTrace() if options.trace is None else JsonLinesTrace(options.trace)
    config = LiveConfig(
        task_id=options.task_id,
        hwnd=window.hwnd,
        kill_key=options.kill_key,
        trace_level="redacted",
        trace=trace,
        generations=TaskGenerations(),
        clock=deps.clock,
        pause=deps.pause,
        bound_pid=window.pid,
        bound_image=deps.image_of(window.pid),
        hook_helper=options.hook_helper,
    )
    platform = deps.platform()

    done: dict[str, TaskOutcome] = {}
    started: list[bool] = []
    worlds: list[LiveWorld] = []
    opened: list[LedgerRoot] = []

    def work() -> tuple[TaskOutcome, dict[str, int | str | None]]:
        with LiveWorld(config, platform, watch_losses=True) as world:  # [V2.80]: only here
            worlds.append(world)  # [V2.64] Two: its loss watch is read after the final line
            if world.ledger_root is not None:  # [V2.184] (3): the root the ledger opened
                opened.append(world.ledger_root)
            world.bring_to_front()  # [V2.62]: a refusal here is a start refusal, its own reason
            started.append(True)
            limits = {**_limits_header(task.budgets, price), **_step_header(task.step)}
            out.note("header: " + json.dumps({**world.header(task), **limits}, sort_keys=True))
            if price.stale:
                out.note(
                    f"warning: the price was read on {price.price.read_on.isoformat()}, more "
                    f"than {STALE_DAYS} days ago; re-read it"
                )
            ports = world.ports(task, header=limits)  # the trace's one header record
            if deps.wrap_ports is not None:  # [V2.208] (1): the Layer B probe only
                ports = deps.wrap_ports(ports)
            outcome = run_task(task, ports)
            done["outcome"] = outcome
            del ports  # rev 4.0c: nothing holding COM outlives the world on this thread
            return outcome, world.report()

    try:
        return _run_and_emit(
            work,
            platform=platform,
            task=task,
            options=options,
            out=out,
            done=done,
            started=started,
            ledger_root=ledger_marker(deps.ledger_root),
            opened=opened,
        )
    finally:
        _after_the_final_line(worlds, out=out, options=options)


def _after_the_final_line(worlds: list[LiveWorld], *, out: _Out, options: V2Options) -> None:
    """[V2.64] Two, [V2.80]: after the final line, never before it: the loss watch's report (a
    verdict, or why there is none) as its own record. Nothing here ever replaces the task's exit
    code or its exception: a Ctrl+C or a write that fails ends the watch (the monitor is closed)
    and goes on."""
    world = worlds[0] if worlds else None
    if world is None:
        return
    watch = world.loss_watch
    try:
        report = world.loss_report if watch is None else watch.run()
        if report is not None:
            out.emit({"loss_watch": _loss_record(report)}, options)
    except (Exception, KeyboardInterrupt):  # noqa: BLE001 - see the docstring
        out.note("warning: the loss watch record was not written")
    finally:
        if watch is not None:
            try:
                watch.close()  # the backstop: a close that failed in the thread is tried again
            except (Exception, KeyboardInterrupt):  # noqa: BLE001 - never replaces the result
                out.note("warning: the monitor did not close after the loss watch")


def _loss_record(report: LossReport) -> dict[str, str | int | None]:
    if report.verdict is not None:
        return {"verdict": report.verdict, "after_ms": report.after_ms}
    return {"no_verdict": report.no_verdict}


def _run_and_emit(  # noqa: PLR0911, PLR0913 - the run's parts; one return per ending
    work: Callable[[], tuple[TaskOutcome, dict[str, int | str | None]]],
    *,
    platform: Platform,
    task: Task,
    options: V2Options,
    out: _Out,
    done: dict[str, TaskOutcome],
    started: list[bool],
    ledger_root: LedgerRoot,
    opened: Sequence[LedgerRoot] = (),
) -> int:
    """Run the task on the loop thread and emit its final line; the exit code. `opened` holds
    the marker of the root a step 4 ledger actually opened, which wins over `ledger_root`, the
    one the run was declared with ([V2.184] (3))."""
    interrupts: list[bool] = []
    try:
        outcome, report = run_on_loop_thread(
            work, release=platform.release_com, interrupted=lambda: interrupts.append(True)
        )
    except SteerError as exc:
        ledger_root = opened[-1] if opened else ledger_root
        if not started:  # the world refused to start: the session, the monitor, the window
            if isinstance(exc, LedgerStartError):  # packet 4c.5 A2: closed facts only
                out.emit({"status": "blocked", "code": exc.code.value, **exc.facts()}, options)
                return EXIT_BLOCKED
            out.emit({"status": "blocked", "code": exc.code.value, "detail": exc.message}, options)
            return EXIT_BLOCKED
        # #361 H5: after the start, the run's own shape, with what was counted
        kept = done.get("outcome")
        try:
            result = (
                _unfinished(task.budgets)
                if kept is None
                else _result(kept, task.budgets, {}, ledger_root=ledger_root)
            )
        except FinalLineError as fault:
            return _final_line_invalid(fault, out=out, options=options, ledger_root=ledger_root)
        except Exception as fault:  # noqa: BLE001 - #563: any build fault still ends in a line
            return _line_not_built(fault, out=out, options=options)
        result.update(
            status="stopped", reason=f"port_{exc.code.value}"[:64], error=exc.message, world=None
        )
        out.emit(result, options)
        return EXIT_STOPPED
    except Exception:  # noqa: BLE001 - as v1's run(): the last line of defence, one exit code
        for line in traceback.format_exc().splitlines():
            out.note(line)  # escaped: exception text can quote titles or page text
        out.emit({"status": "error", "code": None, "detail": "internal_error"}, options)
        return EXIT_ERROR
    ledger_root = opened[-1] if opened else ledger_root
    try:
        result = _result(outcome, task.budgets, report, ledger_root=ledger_root)
    except FinalLineError as fault:
        return _final_line_invalid(fault, out=out, options=options, ledger_root=ledger_root)
    except Exception as fault:  # noqa: BLE001 - #563: any build fault still ends in a line
        return _line_not_built(fault, out=out, options=options)
    if interrupts:  # #361 P2: Ctrl+C during the join; the outcome is still the task's own
        out.note("interrupted: Ctrl+C arrived while the task ran; the kill hot key is the stop")
        out.emit({**result, "interrupted": True}, options)
        return EXIT_STOPPED
    out.emit(result, options)
    return EXIT_FOR[outcome.status]


def _final_line_invalid(
    fault: FinalLineError, *, out: _Out, options: V2Options, ledger_root: LedgerRoot
) -> int:
    """[V2.184] (1): the last-defence shape for a step 4 line that does not fit its table: the
    field's name and the ledger marker, never the value, and no traceback."""
    out.note(f"error: the final line did not fit its table at {fault.field}")
    payload = {"status": "error", "code": None, "detail": DETAIL_FINAL_LINE_INVALID}
    out.emit({**payload, "field": fault.field, "ledger_root": ledger_root}, options)
    return EXIT_ERROR


def _line_not_built(fault: Exception, *, out: _Out, options: V2Options) -> int:
    """#563: the last-defence line for any other fault while building the final line: the
    fault's class name only, never its text or traceback (either can quote what was read)."""
    out.note(f"error: the final line could not be built ({type(fault).__name__})")
    out.emit({"status": "error", "code": None, "detail": "internal_error"}, options)
    return EXIT_ERROR


def _unfinished(budgets: Budgets) -> dict[str, Any]:  # Any: the final JSON
    """#361 H5: the run's shape when the task ended with no outcome: nothing was counted, so
    every use is null and said, never 0."""
    return {
        "paused_by": None,
        "monitor_lost": False,
        "used": dict.fromkeys(_limits(budgets)),
        "cache_tokens": dict.fromkeys(("write_5m", "write_1h", "read")),  # unknown, said
        "tokens_incomplete": True,
        "cost_incomplete": True,
        "wall_incomplete": True,
        "limits": _limits(budgets),
        "listings": [],
        "focus": None,
        **dict.fromkeys(RUN_FACTS),  # unknown, said
    }


RUN_FACTS: Final = (
    "read_cost",
    "strikes",
    "stale_observations",
    "unread_automation_ids",
    "url_reads",
    "combobox",
    "partial_page_calls",
    "refusals",
    "counts",
)
"""Stage 2 plan §6 (3), [V2.63]: the run facts the final line carries beside the use and the
listings; `counts` holds the counts that were on the outcome only."""


def read_cost_summary(costs: Sequence[ReadCost]) -> dict[str, float | int | None]:
    """The full-read cost per observation (each observation's milliseconds per full read, from
    the reads that produced it), summarised: never the list, so the line stays small."""
    per = sorted(c.full_ms / c.full_reads for c in costs if c.full_reads > 0)

    def at(q: float) -> float | None:
        return round(per[min(len(per) - 1, math.ceil(q * len(per)) - 1)], 1) if per else None

    return {
        "observations": len(per),
        "full_reads": sum(c.full_reads for c in costs),
        "p50_ms": at(0.5),
        "p95_ms": at(0.95),
        "max_ms": round(per[-1], 1) if per else None,
    }


def _counted(items: Iterable[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for item in items:
        out[item] = out.get(item, 0) + 1
    return out


def _limits(budgets: Budgets) -> dict[str, int | float]:
    return {
        "max_model_calls": budgets.max_model_calls,
        "max_actions": budgets.max_actions,
        "max_tokens": budgets.max_tokens,
        "max_wall_s": budgets.max_wall_s,
        "max_cost_usd": budgets.max_cost_usd,
    }


def _step_header(step: Step) -> dict[str, str]:
    """[V2.86] (4): the step and the wording versions it runs under; for step 3 the versions
    are the ones the world's header already names."""
    return {
        "step": str(step),
        "prompt_version": PROMPT_VERSION_BY_STEP[step],
        "audit_prompt_version": AUDIT_PROMPT_VERSION_BY_STEP[step],
    }


def _limits_header(budgets: Budgets, price: PriceFile) -> dict[str, str]:
    """[V2.53] (3): every limit in force, and whether the price's read date is old."""
    return {
        "max_model_calls": str(budgets.max_model_calls),
        "max_actions": str(budgets.max_actions),
        "max_tokens": str(budgets.max_tokens),
        "max_wall_s": str(budgets.max_wall_s),
        "max_cost_usd": str(budgets.max_cost_usd),
        "price_stale": "true" if price.stale else "false",
        "price_stale_after_days": str(STALE_DAYS),
    }


def _result(
    outcome: TaskOutcome,
    budgets: Budgets,
    report: Mapping[str, int | str | None],
    *,
    ledger_root: LedgerRoot = "default",
) -> dict[str, Any]:  # Any: the final JSON
    """[V2.53] (3): use against each limit, the limit that paused the task, the listing and
    focus counts, and the world's report. An unknown token count is `null` and said, never NaN.
    A step 4 outcome adds every step 4 field (`STEP4_LINE`) and the ledger root marker."""
    tokens_known = math.isfinite(outcome.tokens)
    cost = outcome.cost_usd
    cost_known = cost is not None and math.isfinite(cost)  # #361 P1: NaN once usage is unknown
    wall_known = math.isfinite(outcome.wall_s)
    reason = outcome.reason
    result: dict[str, Any] = {  # Any: the final JSON
        "status": outcome.status,
        "reason": reason,
        "paused_by": reason if outcome.status == "paused" and reason in BUDGET_TOKENS else None,
        "used": {
            "max_model_calls": outcome.model_calls,
            "max_actions": len(outcome.dispatched),
            "max_tokens": outcome.tokens if tokens_known else None,
            "max_wall_s": round(outcome.wall_s, 3) if wall_known else None,
            "max_cost_usd": cost if cost_known else None,
        },
        "monitor_lost": reason == "monitor_lost" or bool(report.get("monitor_lost")),
        "rejections": list(outcome.rejections),  # closed tokens: why a turn was rejected
        "audit": {  # [V2.64] One: the final audit, when every proof was self-written
            "ran": outcome.audit is not None,
            "result": None if outcome.audit is None else outcome.audit[0],
            "reason": None if outcome.audit is None else outcome.audit[1],
        },
        "exact_counts": outcome.exact_counts,  # [V2.61]: turns near the ceiling, counted exactly
        "estimates_low": outcome.estimates_low,  # [V2.61]: turns whose byte bound was low
        "cache_tokens": {  # [V2.218] (1): stage 1 asserts each is a count of zero or more
            "write_5m": outcome.usage.cache_write_5m,
            "write_1h": outcome.usage.cache_write_1h,
            "read": outcome.usage.cache_read,
        },
        "read_cost": read_cost_summary(outcome.read_costs),
        "strikes": {
            "count": len(outcome.strikes),
            "by_reason": _counted(r for reasons in outcome.strikes for r in reasons),
        },
        "stale_observations": outcome.stale_observations,
        "unread_automation_ids": outcome.unread_automation_ids,
        "url_reads": dict(outcome.url_reads),
        "combobox": {  # [V2.64] Two: two facts, no judgement
            "query_class_listed": outcome.query_combobox_listed,
            "typed_into": outcome.typed_into_combobox,
        },
        "partial_page_calls": outcome.partial_page_calls,  # [V2.35]
        "refusals": dict(outcome.refusals),  # [V2.46]: by closed token
        "counts": {  # [V2.63]: every count the rulings asked for, collected before stage 2
            "second_toggles": outcome.second_toggles,
            "second_toggles_refused": outcome.second_toggles_refused,
            "toggles_settled_on_reread": outcome.toggles_settled_on_reread,
            "fields_not_empty": outcome.fields_not_empty,
            "not_own_text": outcome.not_own_text,
            "evidence_taken": outcome.evidence_taken,  # [V2.73]
            "field_mismatch": outcome.field_mismatch,  # [V2.84]
            "rival_field": outcome.rival_field,  # [V2.89]: recorded, no behaviour
            "turns_to_claim": outcome.turns_to_claim,  # [V2.85] (i)
            "repeated_words_missing": outcome.repeated_words_missing,  # [V2.85] (iii)
            "rebased_open": outcome.rebased_open,  # [V2.74]
            "rebased_open_commit": outcome.rebased_open_commit,  # [V2.76]
            "target_changes": outcome.target_changes,
            "focus_losses": outcome.focus_losses,
            "history_dropped": outcome.history_dropped,
            "turn_trace_dropped": outcome.turn_trace_dropped,  # [V2.67] D
            "turn_trace_errors": outcome.turn_trace_errors,  # #463 (1)
            "pre_task_draft_clicks": outcome.pre_task_draft_clicks,  # [V2.64] Two
            **{name: getattr(outcome, name) for name in AUDIT_COUNTS},  # [V2.69] One
            **{name: getattr(outcome, name) for name in INTAKE_COUNTS},  # [V2.68] One
            "saved_calls": outcome.saved_calls,  # [V2.67] A
            "submit_parents": dict(outcome.submit_parents),
        },
        "watch_deadlines": {  # [V2.48]: per class, watches and those ended at the deadline
            kind: {"watches": watches, "deadline": hits}
            for kind, watches, hits in outcome.watch_deadlines
        },
        # [V2.65] (2): the dispatches by their rated risk; step 3 dispatches nothing at R2 or above
        "dispatch_risks": {r: sum(d.risk == r for d in outcome.dispatched) for r in RISKS},
        "tokens_incomplete": not tokens_known,
        "cost_incomplete": not cost_known,
        "wall_incomplete": not wall_known,
        "limits": _limits(budgets),
        "listings": [
            {
                "eligible": t.eligible,
                "shown": t.shown,
                "cut": t.cut,
                "keep_at_ceiling": t.keep_at_ceiling,
                "goal_at_subcap": t.goal_at_subcap,
                "prompt_cut": t.prompt_cut,
                "prompt_tokens": t.prompt_tokens,
                "root_depth": t.root_depth,
                "prompt_bytes": t.prompt_bytes,
                "acted": len(t.acted),  # #366 P5: dispatched under this turn's Decision
                "acted_listed": t.acted <= t.listed,
            }
            for t in outcome.listings
        ],
        "focus": {
            "observations_focus_unread": outcome.observations_focus_unread,
            "observations_focus_elsewhere": outcome.observations_focus_elsewhere,
            "type_unfocused": outcome.type_unfocused,
            "focus_moved_after_press": outcome.focus_moved_after_press,
        },
        "world": dict(report),
    }
    if isinstance(outcome, Step4Outcome):  # [V2.103] Q10: on step 4's final line only
        result["step4"] = {
            name: _step4_value(form, getattr(outcome, name), name=name)
            for name, form in STEP4_LINE.items()
        }
        result["ledger_root"] = ledger_root
    return result


def ledger_marker(root: Path | None) -> LedgerRoot:
    """[V2.180] Q6: the declared marker, `default` unless a test built the run with its own
    ledger root; a ledger the world opened gives its own (`LiveWorld.ledger_root`)."""
    return "default" if root is None else "override"


def _step4_value(form: Step4Form, value: object, *, name: str = "?") -> Any:  # Any: JSON value
    """One step 4 field as the final line writes it. Every value is a number, a boolean, null or
    a closed token; anything else is a wiring fault and raises (ValueError), never text on the
    line ([V2.118] (12))."""
    if form == "count":
        if not _whole(value):
            raise FinalLineError(name, f"step 4 count {name} is not a whole number")
        return value
    if form == "flag":
        if not isinstance(value, bool):
            raise FinalLineError(name, f"step 4 flag {name} is not a boolean")
        return value
    if form == "seconds":
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise FinalLineError(name, f"step 4 seconds {name} is not a number")
        if not math.isfinite(value) or value < 0:
            raise FinalLineError(name, f"step 4 seconds {name} is not finite and not negative")
        return round(value, 3)
    if form == "tally":
        return _tally(value, name=name)
    if form == "send_outcome":
        if value is not None and value not in SEND_OUTCOMES:
            raise FinalLineError(name, f"step 4 send_outcome {name} is outside its closed set")
        return value
    if form == "text_left":
        if value is None or value == "unknown" or _whole(value):
            return value
        raise FinalLineError(name, f"step 4 text_left {name} is not a count, unknown or null")
    assert_never(form)


def _closed_key(name: str, token: str) -> bool:
    keys = TALLY_KEYS.get(name)
    if keys is None:  # a tally with no closed set writes nothing
        return False
    if token in keys:
        return True
    return name == "selectable_cited" and NUMERIC_ROLE.fullmatch(token) is not None


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _tally(value: object, *, name: str) -> dict[str, int]:
    """(token, count) pairs as an object with its keys sorted; a repeated token is summed."""
    if not isinstance(value, tuple):
        raise FinalLineError(name, f"step 4 tally {name} is not a tuple of pairs")
    counts: dict[str, int] = {}
    for pair in value:
        if not isinstance(pair, tuple) or len(pair) != 2:
            raise FinalLineError(name, f"step 4 tally {name} holds something other than a pair")
        token, count = pair
        if not isinstance(token, str) or not _whole(count):
            raise FinalLineError(
                name, f"step 4 tally {name} holds a pair that is not (token, count)"
            )
        if not _closed_key(name, token):
            raise FinalLineError(name, f"step 4 tally {name} holds a key outside its closed set")
        counts[token] = counts.get(token, 0) + count
    return dict(sorted(counts.items()))


class _Out:
    def __init__(self, stdout: TextIO, stderr: TextIO) -> None:
        self._stdout = stdout
        self._stderr = stderr

    def note(self, text: str) -> None:
        self._stderr.write(escape_text(text) + "\n")

    def candidates(self, windows: Sequence[WindowInfo]) -> None:
        """As v1 lists them: other processes' titles, escaped (RN-05)."""
        if not windows:
            self.note("no visible window outside this console")
        for w in windows:
            flag = " (minimized)" if w.minimized else ""
            self.note(f"  hwnd 0x{w.hwnd:x} pid {w.pid}{flag}: {w.title}")

    def emit(self, payload: Mapping[str, Any], options: V2Options) -> None:  # Any: JSON values
        line = json.dumps({"task_id": options.task_id, **payload}, sort_keys=True, allow_nan=False)
        self._stdout.write(line + "\n")
        self._stdout.flush()  # [V2.64] Two: the line is out before any loss watch runs

    def error(self, code: ErrorCode | None, detail: str, *, task_id: str | None) -> int:
        payload = {
            "task_id": task_id,
            "status": "error",
            "code": None if code is None else code.value,
            "detail": detail,
        }
        self._stdout.write(json.dumps(payload, sort_keys=True) + "\n")
        return EXIT_USAGE
