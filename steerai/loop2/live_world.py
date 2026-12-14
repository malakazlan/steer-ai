"""Adapter slice 7a: `LiveWorld`, the v2 loop's `Ports` over the live window, one per task
(packet §1, §2, rev 4.0 design, rev 3.10 contract).

`LiveWorld(config, platform)` builds everything a task needs from existing modules, over an
injected `Platform` (the Windows side; `WindowsPlatform` is the real one), so construction, the
switch, the wiring of v1's executors and the run header are tested off Windows.

Construction fails closed, so the task never starts, in this order (packet §1, principal 6):
1. the process is not Per-Monitor-V2 DPI aware: `PERCEPTION_DEGRADED` / `dpi_context`;
2. UIA cannot be created: `PERCEPTION_DEGRADED` / `uia_unavailable`;
3. the hook monitor or the kill hot key cannot start: `GATE_BLOCKED` / `monitor_unavailable`;
   then, only for a world built with a `LedgerStart` (step 4), the write-ahead ledger's start
   (`ledger_start`): `GATE_BLOCKED` / its closed token, before the start probe or any raise;
4. at trace level `debug` (names, the prompt), DPAPI cannot protect: `GATE_BLOCKED` /
   `trace_needs_dpapi`. A plaintext trace holds closed tokens and counts only.
A failure after the monitor started closes it.

Then: the shared `TaskGenerations` is bumped (a previous task's late reply is never used, §2.9);
the task fence is `secrets.token_hex(16)`; the value-digest key is 32 random bytes in memory only;
v1's executors are built on the one monotonic clock with `blocker = interrupted` (AP-31), the
semantic one over `ToggleGuard` and `UiaOptions(client)` (AP-54), the physical one over
`InputGuard` (rev 3.10 (d)).
"""

from __future__ import annotations

import gc
import math
import os
import secrets
import sys
import threading
import time
import traceback
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import Any, Final, Literal, Protocol, TypeVar, cast

from steerai.action.execution import (
    UIA_VALUE_PATTERN,
    RefusalError,
    UiaBindings,
    WindowState,
    code_for,
)
from steerai.action.executor import Executor
from steerai.action.live_reads import UiaLiveReads
from steerai.action.options import UiaOptions
from steerai.action.physical import InputPort, PhysicalExecutor
from steerai.debug_trace import BufferedDebugSink, DebugSink, NullDebugSink
from steerai.errors import ErrorCode, SteerError
from steerai.loop2._stub import stub
from steerai.loop2.act_guards import GuardDesk, InputGuard, ToggleGuard
from steerai.loop2.act_port import ActPort, error_before_send
from steerai.loop2.controller import (
    AUDIT_PROMPT_VERSION_BY_STEP,
    INTAKE_PROMPT_VERSION,
    PROMPT_VERSION_BY_STEP,
)
from steerai.loop2.decide_port import Call, Counter, DecideCalls, TaskGenerations
from steerai.loop2.focus_hit import ACTING_PATTERN_IDS, UIA_TEXT_PATTERN
from steerai.loop2.gate_key import GATED_RISKS, GateKeys
from steerai.loop2.ledger_start import LedgerRoot, LedgerStart, open_ledger
from steerai.loop2.listing import LISTING_CAP
from steerai.loop2.loop import (
    ActResult,
    Dispatch,
    GoalCheckPort,
    PatternRead,
    PortInterrupted,
    Ports,
    RawValueRead,
    Step4Ports,
)
from steerai.loop2.prompt_inputs import make_audit, make_decide, make_goal_check, make_intake
from steerai.loop2.task import Step, Task
from steerai.loop2.turn_trace import TURN_FACTS
from steerai.loop2.wal import V2Ledger
from steerai.loop2.world_ports import (
    KILL_POLL_S,
    RawValueFacts,
    WorldPorts,
    WorldTimes,
    kill_sleep,
)
from steerai.orchestrator.loop import IDLE_S, WAIT_POLL_S
from steerai.orchestrator.trace import Trace
from steerai.planner.claude_planner import DEFAULT_MODEL, EFFORT
from steerai.session.hook_classifier import InputKind, WindowReads, resolve_process, valid_id
from steerai.session.monitor import probe_deadline_s
from steerai.world.cover import CoverFacts, CoverToken, above_counts, cover_of
from steerai.world.effects import Observed, ValueFact, poll_tier, top_document
from steerai.world.elements import Element
from steerai.world.model import Snapshot
from steerai.world.observe2 import (
    DocumentSince,
    FactReader,
    FirstTouches,
    document_nodes,
    read_observed,
)
from steerai.world.secure import SecureMemory

LIVE_STEPS: Final[frozenset[Step]] = frozenset({3})
"""Packet 4c.4 A7: the steps whose ports `LiveWorld.ports` builds. It never sets `Ports.step4`,
so step 4 is not here until its live ports are built (4c.5); the command line refuses any other
step before a world is built."""
TraceLevel = Literal["redacted", "debug"]
"""`redacted`: a clear trace of closed tokens and counts only. `debug`: also the DPAPI debug
sink, which may hold names and titles; it never starts without DPAPI (packet §1 traces)."""
SESSION_MUTEX = "Local\\SteerV2Session"
"""[V2.57] LW-02: one Steer per Windows session (the `Local\\` namespace)."""
_WAIT_OBJECT_0 = 0x0
_WAIT_ABANDONED = 0x80
COINIT_MULTITHREADED = 0x0
"""`CoInitializeEx`'s MTA flag (objbase.h)."""
DPAPI_PROBE = b"steer-v2-dpapi-probe"
ShowCommand = Literal["minimize"]
NudgeKind = Literal["move1px", "minrestore"]
COVER_DETAILS: Final[Mapping[CoverToken, str]] = {
    "covered": "window_covered",
    "minimized": "window_minimized",
    "cloaked": "window_cloaked",
    "unread": "cover_unread",
}
"""[V2.67] C: a start refused for a cover names which one (never an unread cloak as cloaked)."""
DEFAULT_NUDGE: NudgeKind = "move1px"
"""[V2.64] (5): the gentle nudge first; it worked on 10 of 10 normal and snapped windows in the
evidence run (2026-11-15, Chrome 157). A maximised window still gets `minrestore`."""
SW_SHOWNORMAL = 1
WPF_SETMINPOSITION = 0x0001
"""WINDOWPLACEMENT.flags: "This flag must be specified if the coordinates are set in the
ptMinPosition member" (learn.microsoft.com, ns-winuser-windowplacement, read 2026-11-15);
without it the set-back left ptMinPosition at the parking point (measured 2026-11-15)."""
RESTORE_TRIES = 2
"""#400 REVISE 1: a put-back that fails is tried once more; failing again is `restore_failed`."""
DOCUMENT_WAIT_S = 1.0
"""[V2.64] (1): how long the start waits after the raise for the page before the nudge.
Measured (degenerate distribution), floor 1.0 s: 24 starts on 2026-11-15 (12 cold, 12 loaded,
Chrome 157, no trigger) had the page at the first read after the raise in every one (p99 0.0
s); max(p99 + 0.5 s, 1.0 s), the floor from the diagnosis run in which a raised window turned
visible unaided in about 1 s. A late nudge costs a 1-px move."""
DOCUMENT_POLL_S = 0.25
NUDGE_PAUSE_S = 0.2
"""[V2.62] addendum: the pause between the minimise and the restore of the start's nudge (the
value the diagnosis used; one run per nudge, provisional)."""
START_IDLE_S = 10.0
"""[V2.62] how long the task start waits for the person to go idle (they have usually just
typed the command) before the window is brought in front; provisional, unmeasured. Past it
the task does not start (`person_active`)."""
"""Protected once at construction at level `debug`: DPAPI must work before a name is kept."""


class Monitor(Protocol):
    """The takeover monitor as the v2 adapter reads it (`session.monitor.HookMonitor`)."""

    def kill_requested(self) -> bool: ...
    def healthy(self) -> bool: ...
    def maintain(self) -> None: ...
    def last_user_input(self) -> float: ...
    def takeover_token(self) -> str: ...
    def probe_now(self, *, hooks: Literal["both", "mouse"] = "both") -> None:
        """A fresh probe to both hooks, or ([V2.240] (6)) the pointer half alone."""
        ...

    def probe_seen(self) -> bool:
        """[V2.57] LW-01, [V2.81]: every hook the last probe was sent to saw its own tag, within
        its deadline."""
        ...

    def latency(self) -> tuple[int, int | None, int | None]:
        """LW-01: (callbacks timed, p95 ms, p99 ms)."""
        ...

    def mark_ask_open(self, target: int) -> None:
        """[V2.193], [V2.194], B10, X13: the step 4 ask's answer bracket, bound to the application
        of the target window (the process of its root owner, resolved at the open). Refused (a
        second open, a target that is not a window handle or whose root owner or process cannot
        be read, a monitor that is
        not running) as `SteerError(GATE_BLOCKED, "ask_bracket_failed")`. No caller opens one
        yet (the wiring PR)."""
        ...

    def mark_ask_closed(self) -> None:
        """The ask is over; with no bracket open (an open that failed, or none) it does nothing
        and never raises."""
        ...

    def input_since_answer(self) -> InputKind | None:
        """[V2.193], [V2.90] (3), C2: the strictest class of takeover input since the bracket
        opened (the answer key's own key-up after the close excluded); None when there was none.
        A monitor that cannot vouch (closed, lost, restarted, no bracket opened) raises
        `SteerError(GATE_BLOCKED, "ask_bracket_failed")`, never no-input."""
        ...

    def close(self) -> None: ...


class HelperWorldMonitor(Monitor, Protocol):
    """[V2.60]: the helper monitor (`session.helper_monitor.HelperMonitor`): a `Monitor`, plus the
    watchdog's session and desktop transitions (§5.6) and a wait on the helper (HH-08)."""

    def session_change(self) -> str | None: ...
    def wait(self, seconds: float) -> None: ...


class Platform(Protocol):
    """The Windows side of one task. A COM client and bindings are opaque here (Any): built,
    used and released on the loop thread (packet §1 threads)."""

    def dpi_aware(self) -> bool: ...
    def uia(self) -> tuple[Any, UiaBindings]: ...  # Any: the UiaClient
    def apartment(self) -> str:
        """The calling thread's COM apartment after `uia()`: `MTA`, `STA`, `MAINSTA` or `NA`."""
        ...

    def release_com(self) -> None:
        """Balance `uia()`'s `CoInitializeEx` on this thread: one `CoUninitialize`, once."""
        ...

    def start_monitor(
        self, kill_key: str, clock: Callable[[], float], extra_info: int, deadline_s: float
    ) -> Monitor:
        """The hook monitor on the world's clock (its `last_user_input` feeds the idle rule),
        counting only input tagged `extra_info` as Steer's own."""
        ...

    def start_helper_monitor(
        self,
        kill_key: str,
        clock: Callable[[], float],
        extra_info: int,
        deadline_s: float,
        hook_timeout_ms: int | None,
    ) -> HelperWorldMonitor:
        """[V2.60]: the hook helper and its monitor; a start failure is a refusal (K16)."""
        ...

    def use_extra_info(self, tag: int) -> None:
        """[V2.57] LW-02: every input this process sends from now on carries `tag`."""
        ...

    def restore_extra_info(self) -> None:
        """#361 B3: v1's tag back on the process's input, at close and on a failed start."""
        ...

    def acquire_session(self) -> str:
        """[V2.57] LW-02: the session-local single-instance mutex, before the monitor starts:
        `acquired`, or `abandoned` (a previous holder died; acquired too). Already held raises
        `GATE_BLOCKED` / `steer_already_running`."""
        ...

    def release_session(self) -> None: ...

    def protect(self, data: bytes) -> bytes: ...
    def session_locked(self) -> bool | None: ...
    def input_desktop(self) -> str: ...
    def observer(  # Any: the UiaClient
        self, client: Any, clock: Callable[[], float], sleep: Callable[[float], None]
    ) -> Callable[[int], Snapshot]:
        """One task's window reader, stamping `Snapshot.taken_at` on `clock` (packet §1); its own
        stability loop polls on `clock` and pauses through `sleep`, the kill-aware one."""
        ...

    def facts(self, client: Any) -> FactReader: ...  # Any: the UiaClient
    def windows(self, pid: int) -> tuple[int, ...]: ...
    def hook_timeout_ms(self) -> int | None:
        """LW-01: the effective LowLevelHooksTimeout in ms, or None when it is not set."""
        ...

    def window_identity(self, hwnd: int) -> WindowIdentity | None:
        """LW-03: what `hwnd` is now; None when any part of it cannot be read."""
        ...

    def window_cover(self, hwnd: int) -> CoverFacts:
        """[V2.62] one read of `hwnd`'s cover facts (`probes.windows.window_cover`)."""
        ...

    def process_image(self, pid: int) -> str:
        """[V2.67] C: a process's image name, read only for the debug trace."""
        ...

    def window_placement(self, hwnd: int) -> WindowPlacement:
        """GetWindowPlacement; an OSError when it fails."""
        ...

    def set_window_placement(self, hwnd: int, placement: WindowPlacement) -> None:
        """SetWindowPlacement on the bound window only; an OSError when it fails."""
        ...

    def window_rect(self, hwnd: int) -> tuple[int, int, int, int]:
        """GetWindowRect; an OSError when it fails."""
        ...

    def set_window_rect(self, hwnd: int, rect: tuple[int, int, int, int]) -> None:
        """SetWindowPos to `rect`, no activation, no z-order change; the bound window only."""
        ...

    def on_primary_monitor(self, hwnd: int) -> bool:
        """Whether the window's nearest monitor is the primary one; an OSError when unread."""
        ...

    def show_window(self, hwnd: int, command: ShowCommand) -> None:
        """ShowWindow on the bound window only; an OSError when it is no window."""
        ...

    def focused(  # Any: the UiaClient
        self, client: Any
    ) -> Callable[[], tuple[tuple[int, ...], bool | None]]: ...
    def inputs(self, client: Any) -> InputPort: ...  # Any: the UiaClient
    def window_state(self) -> WindowState: ...
    def provider(self) -> Call: ...
    def counter(self) -> Counter: ...
    def goal_provider(self) -> Call:
        """[V2.113] (d): the goal check's own provider call, on a client with
        `GOAL_TIMEOUT_S` and `GOAL_MAX_RETRIES` (packet 4c.5 A6)."""
        ...


@dataclass(frozen=True, slots=True)
class WindowPlacement:
    """[V2.64] (3) a window's placement (WINDOWPLACEMENT): its flags, its show state and its
    normal, minimised and maximised positions, saved before a nudge and set back after it with
    WPF_SETMINPOSITION added. A window never minimised before reads `min_pos` (-1, -1), unset:
    Windows fills in its parking point on that first minimise even with the flag (measured
    2026-11-15, 1 of 5; the other 4 byte-identical), so the put-back is compared on flags, show
    state, normal and maximised positions and the rect."""

    flags: int
    show_cmd: int
    normal: tuple[int, int, int, int]
    min_pos: tuple[int, int]
    max_pos: tuple[int, int]


@dataclass(frozen=True)
class WindowIdentity:
    """LW-03 ([V2.53] (1)): what the bound window is, read at binding: its process (pid and start
    time, so a reused pid is not the same process), the image, whether the handle is a top-level
    root (a reused handle can come back as a child window) and whether it is visible. The title,
    minimized and cloaked states change in normal use and are not part of it."""

    pid: int
    started: int
    image: str
    root: bool
    visible: bool


@dataclass(frozen=True)
class LiveConfig:
    task_id: str
    hwnd: int
    kill_key: str
    trace_level: TraceLevel
    trace: Trace
    """The clear trace: closed tokens, counts and the run header only."""
    generations: TaskGenerations
    """Shared by every task of the process: bumped when a task starts (§2.9)."""
    clock: Callable[[], float] = time.monotonic
    """The one monotonic clock (packet §1): the loop, the stamp, the watch, admission."""
    pause: Callable[[float], None] = time.sleep
    times: WorldTimes = field(default_factory=WorldTimes)
    debug_path: Path | None = None
    """Where the DPAPI debug file goes at level `debug`; none: no debug records are kept."""
    bound_pid: int | None = None
    """#361 H6: the pid of the window as it was listed; the binding's identity must match."""
    bound_image: str | None = None
    """#361 H6: the image of the listed window's process, lower case."""
    hook_helper: bool = False
    """[V2.60]: the hooks and the kill hot key in their own helper process (`HelperMonitor`)
    instead of a thread in this one. Off by default until the switch (packet rev 2b §10.1)."""
    gap_clock: Callable[[], float] = time.perf_counter
    """#383 blocker 3: the guard's re-read gap clock, QPC (`perf_counter` on CPython 3.12
    Windows), not the 15.625 ms world clock."""


def close_noting(close: Callable[[], None], cause: BaseException) -> None:
    """#385 HH4-06: a cleanup after a failure; a cleanup that raises is noted on `cause`, the
    error being raised, never put in its place."""
    try:
        close()
    except Exception as exc:  # noqa: BLE001 - noted on the cause, which is what propagates
        cause.add_note(f"the cleanup after this failure also failed: {exc!r}")


def bound_probe(
    *,
    vk: int,
    nudge: Callable[..., None],
    key_up: Callable[..., None],
) -> Callable[[int], None]:
    """LW-01: the helper's probe, the mouse nudge then the keyboard probe, both carrying the
    probe's own tag ([V2.81] #492), never the process tag read at call time (#385 HH4-11)."""

    def probe(tag: int) -> None:
        nudge(tag=tag)
        key_up(vk, tag=tag)

    return probe


def enter_mta(co_initialize_ex: Callable[[int], int]) -> None:
    """Put the calling thread in the COM MTA before any UIA object exists on it (packet §1).

    `CoInitializeEx(COINIT_MULTITHREADED)` returns S_OK (0) or S_FALSE (1, already in the MTA).
    Anything else is never the MTA: RPC_E_CHANGED_MODE means the thread is already an STA. That
    is refused (`com_apartment`), never worked around. Root cause of #355's CI failure: v1's
    `uia_snapshot._create_client` imports comtypes before `load_uia_module` sets
    `sys.coinit_flags`, so comtypes makes its importing thread an STA (a fresh interpreter reads
    MAINSTA after `UiaClient()`); the v2 loop thread enters the MTA itself first."""
    result = co_initialize_ex(COINIT_MULTITHREADED) & 0xFFFFFFFF
    if result not in (0, 1):
        raise SteerError(ErrorCode.PERCEPTION_DEGRADED, "com_apartment")


T = TypeVar("T")

UIA_RUNTIME_ID: Final = 30000
UIA_CONTROL_TYPE_ID: Final = 30003
UIA_NAME_ID: Final = 30005
IS_PASSWORD_ID: Final = 30019
VALUE_VALUE_ID: Final = 30045
"""UIAutomationClient.h property ids (Microsoft Learn, Automation Element Property Identifiers
and Value; equal to the typelib's `UIA_*PropertyId`, read 2026-12-14)."""
AVAILABILITY_IDS: Final = (30031, 30041, 30036, 30028, 30043)
"""[V2.172] (3): IsInvoke, IsToggle, IsSelectionItem, IsExpandCollapse and IsValue pattern
availability (Microsoft Learn, Control Pattern Availability Property Identifiers: VT_BOOL,
default FALSE), in `PatternRead`'s order."""
VALUE_AVAILABLE_ID: Final = AVAILABILITY_IDS[4]
_IDENTITY_IDS: Final = (UIA_CONTROL_TYPE_ID, UIA_NAME_ID, UIA_RUNTIME_ID)
PATTERN_READ_IDS: Final = (*_IDENTITY_IDS, *AVAILABILITY_IDS)
RAW_VALUE_IDS: Final = (*_IDENTITY_IDS, IS_PASSWORD_ID, VALUE_AVAILABLE_ID)
"""[V2.214] (1): the raw read's cached request: never the Value property itself."""


class UiaElements:
    """`world_ports.LiveElements` over UIA: v1's live reads plus the identity read (role, name,
    IsPassword) the world ports re-check before any read (packet §2.7)."""

    def __init__(self, client: Any, bindings: UiaBindings) -> None:  # Any: the UiaClient
        self._reads = UiaLiveReads(client, bindings)
        self._bindings = bindings
        self._client = client

    def identity(self, handle: Any) -> tuple[str, str, bool | None]:  # Any: a COM element
        try:
            type_id = int(handle.CurrentControlType)
            name = str(handle.CurrentName or "")
            secure = bool(handle.CurrentIsPassword)
        except Exception as exc:  # a COMError has no stubs: mapped by its code, or re-raised
            code, _extra = code_for(exc)
            if code is None:
                raise
            raise SteerError(code, "identity_unread") from exc
        return self._bindings.control_types.get(type_id, str(type_id)), name, secure

    def value(self, handle: Any) -> str | None:  # Any: a COM element
        return self._reads.value(handle)

    def toggle_state(self, handle: Any) -> int | None:  # Any: a COM element
        return self._reads.toggle_state(handle)

    def is_selected(self, handle: Any) -> bool | None:  # Any: a COM element
        return self._reads.is_selected(handle)

    def expand_state(self, handle: Any) -> int | None:  # Any: a COM element
        return self._reads.expand_state(handle)

    def acting_patterns(self, handle: Any) -> frozenset[str]:  # Any: a COM element
        """[V2.122] SL-02: the acting patterns the element exposes now (`GetCurrentPattern`
        non-null, as `UiaBindings.pattern` reads availability)."""
        return self._focus_read(
            lambda: frozenset(
                token
                for token, pattern_id in ACTING_PATTERN_IDS
                if handle.GetCurrentPattern(pattern_id)
            )
        )

    def value_editable(self, handle: Any) -> bool:  # Any: a COM element
        """[V2.125]: Value present and IsReadOnly false, now; no Value pattern is False."""

        def read() -> bool:
            try:
                pattern = self._bindings.pattern(handle, UIA_VALUE_PATTERN, "ValuePattern")
            except RefusalError:
                return False  # no Value pattern: not editable
            return not bool(pattern.CurrentIsReadOnly)

        return self._focus_read(read)

    def text_pattern(self, handle: Any) -> bool:  # Any: a COM element
        """The element supports the Text pattern (`GetCurrentPattern` non-null), now."""
        return self._focus_read(lambda: bool(handle.GetCurrentPattern(UIA_TEXT_PATTERN)))

    def raw_parent(self, handle: Any) -> tuple[int, ...]:  # Any: a COM element
        """[V2.125] FH-06/FH-08: the raw-view parent's RuntimeId, now."""
        return self._focus_read(lambda: self._client.raw_parent_runtime_id(handle))

    def pattern_facts(self, handle: Any) -> PatternRead:  # Any: a COM element
        """[V2.172] (3), packet 4c.5 A3: one cached call on the handle (`PATTERN_READ_IDS`).
        Unreadable versus absent (Microsoft Learn, IUIAutomationElement::
        GetCachedPropertyValueEx): a read that fails returns an HRESULT error, so that property
        is None (unread); a property the provider does not supply gives UI Automation's default
        with ignoreDefaultValue FALSE, which for an availability is FALSE (not available).
        Measured on Chrome (`test_live_uia_reads_live.py`): every pattern an element lacks is
        exactly the one the provider does not supply. Only a VT_BOOL is a read; any other value
        is None. A failed call or an unreadable identity raises (`patterns_unread`,
        `identity_unread`): the read is unread as a whole."""
        cached = self._focus_read(lambda: self._client.cached_properties(handle, PATTERN_READ_IDS))
        role, name, runtime_id = self._cached_identity(cached)
        invoke, toggle, selection, expand, value = (
            _cached_bool(cached, prop, ignore_default=False) for prop in AVAILABILITY_IDS
        )
        return PatternRead(role, name, runtime_id, invoke, toggle, selection, expand, value)

    def raw_value(self, handle: Any) -> RawValueFacts:  # Any: a COM element
        """[V2.172] (2), [V2.196] (3), [V2.214] (1), packet 4c.5 A4: one cached call
        (`RAW_VALUE_IDS`: identity, IsPassword, Value availability, never the value), then the
        value by ONE separate current read on the same handle, only when the cached IsPassword
        reads exactly False with the default ignored ([V2.26] (2): not supported is unread) and
        the Value pattern reads available. IsPassword is read once more after the fetch, the
        default ignored, and the value is dropped as unread unless it is still exactly False.
        Accepted and unmeasured ([V2.214] (1)): the field can turn into a password field between
        the cached check and the fetch; the re-check catches it after the fetch only. The value
        stays in memory; a failed fetch raises the closed `value_unread` with no cause and no
        context ([V2.214] (2)), so no message holding field text leaves."""
        cached = self._focus_read(lambda: self._client.cached_properties(handle, RAW_VALUE_IDS))
        role, name, runtime_id = self._cached_identity(cached)
        secure = _cached_bool(cached, IS_PASSWORD_ID, ignore_default=True)
        if secure is not False or not _cached_bool(
            cached, VALUE_AVAILABLE_ID, ignore_default=False
        ):
            return RawValueFacts(role, name, runtime_id, secure, None)
        text = _fetched_value(handle)
        still = _password_now(handle)
        if still is not False:
            return RawValueFacts(role, name, runtime_id, still, None)
        return RawValueFacts(role, name, runtime_id, False, text)

    def _cached_identity(self, cached: Any) -> tuple[str, str, tuple[int, ...]]:  # Any: COM
        """The control-type role, the raw name and the RuntimeId of a cached element; a failed
        or malformed read raises (`identity_unread`)."""
        type_id, name, runtime_id = (
            self._focus_read(partial(cached.GetCachedPropertyValue, prop)) for prop in _IDENTITY_IDS
        )
        ids = tuple(runtime_id) if isinstance(runtime_id, tuple | list) else ()
        if (
            not isinstance(type_id, int)
            or isinstance(type_id, bool)
            or not isinstance(name, str)
            or not ids
            or not all(isinstance(v, int) and not isinstance(v, bool) for v in ids)
        ):
            raise SteerError(ErrorCode.PERCEPTION_DEGRADED, "identity_unread")
        return self._bindings.control_types.get(type_id, str(type_id)), name, ids

    def _focus_read(self, read: Callable[[], T]) -> T:
        """A focus rule read: a COM failure raises its taxonomy code (`patterns_unread`), never
        a value."""
        try:
            return read()
        except SteerError:
            raise
        except Exception as exc:  # a COMError has no stubs: mapped by its code, or re-raised
            code, _extra = code_for(exc)
            if code is None:
                raise
            raise SteerError(code, "patterns_unread") from exc


def _cached(cached: Any, prop: int, *, ignore_default: bool) -> Any:  # Any: COM; a VARIANT
    """One cached property (`GetCachedPropertyValueEx`); a COM failure is None (unread), a
    programming error raises."""
    try:
        return cached.GetCachedPropertyValueEx(prop, ignore_default)
    except Exception as exc:  # a COMError has no stubs: mapped by its code, or re-raised
        code, _extra = code_for(exc)
        if code is None:
            raise
        return None


def _cached_bool(cached: Any, prop: int, *, ignore_default: bool) -> bool | None:  # Any: COM
    """A cached VT_BOOL property: its value; None when the read failed or gave anything else
    (with `ignore_default`, UI Automation's reserved not-supported value is not a bool)."""
    value = _cached(cached, prop, ignore_default=ignore_default)
    return value if isinstance(value, bool) else None


def _fetched_value(handle: Any) -> str | None:  # Any: a COM element
    """[V2.214] (1), (2): the field's Value by one current read; None when it is not text. Any
    failure (a COM error, a conversion error whose message may hold the text) raises the closed
    `value_unread` outside the handler, so it carries no cause and no context."""
    failed: ErrorCode | None = None
    try:
        raw = handle.GetCurrentPropertyValue(VALUE_VALUE_ID)
    except Exception as exc:  # noqa: BLE001 - [V2.214] (2): re-raised closed, below
        failed = code_for(exc)[0] or ErrorCode.PERCEPTION_DEGRADED
    if failed is not None:
        raise SteerError(failed, "value_unread")
    return raw if isinstance(raw, str) else None


def _password_now(handle: Any) -> bool | None:  # Any: a COM element
    """[V2.214] (1): IsPassword read current after the fetch, the default ignored; None when
    the read fails or is not a bool (the value is then dropped as unread)."""
    try:
        value = handle.GetCurrentPropertyValueEx(IS_PASSWORD_ID, True)
    except Exception:  # noqa: BLE001 - [V2.214] (1), (2): unread, the value dropped, no text out
        return None
    return value if isinstance(value, bool) else None


@dataclass(frozen=True)
class Step4UiaReads:
    """`LiveWorld.step4_uia_reads`: the goal check and the live UIA reads `Step4Ports` takes (the
    input and window members are D1's `LiveStep4Reads`)."""

    goal_check: GoalCheckPort
    read_editable: Callable[[Element], bool | None]
    read_pattern_facts: Callable[[Element], PatternRead | None]
    read_raw_value: Callable[[Element], RawValueRead]


def act_checked(
    act: Callable[[Dispatch], ActResult],
    dispatch: Dispatch,
    *,
    checks: Callable[[], None],
    keys: GateKeys | None,
) -> ActResult:
    """The act port behind `checks` (the loop thread, the bound window). Packet 4c.5 A7,
    [V2.158] AG-04, AG-12: with the task's `keys` (step 4), an R2 or R3 act that `checks` stops
    is not delivered with the act port's own closed detail for an error before any executor
    call (`error_before_send`: its class and taxonomy code kept), never a raise, so the gate
    releases its record; the next read sees the same change. Without keys (step 3) or below R2,
    the stop raises as before."""
    try:
        checks()
    except Exception as exc:
        if keys is None or dispatch.risk not in GATED_RISKS:
            raise
        code, _extra = code_for(exc)
        return ActResult(error_before_send(dispatch.action.verb, exc, code), None)
    return act(dispatch)


@stub(4)
def step4_ports(world: LiveWorld) -> Step4Ports:
    """Packet 4c.4d O15, [V2.103] Q9: the live step 4 ports of `world` (the ask console, the goal
    check, the ledger start, the gate key, the input and foreground reads, the pattern and raw
    value reads), built by 4c.5. Until then it is the step 4 stub that keeps `ready(4)` False,
    and nothing imports it."""
    raise NotImplementedError("step 4: the live step 4 ports are built in 4c.5")


KEYS_POLL_S: Final = 0.01
"""C1: how often `keys_released` re-reads the key state inside its wait (unmeasured; the wait
itself is `consent.KEYS_UP_WAIT_S`, set from P1)."""
KEYS_MIN_PAUSE_S: Final = 0.001
"""The shortest pause in that wait, so a remainder too small to move the clock still ends it."""


def scan_when_readable(
    *,
    desktop: Callable[[], str | None],
    foreground: Callable[[], int | None],
    readable: Callable[[int], bool],
    scan: Callable[[], frozenset[int]],
) -> frozenset[int] | None:
    """[V2.210] (1), (2): the key scan, or None (unread, so held). `GetAsyncKeyState` returns
    zero, "up", when the desktop is not the active one or UIPI hides the foreground thread
    (Microsoft Learn), so the scan counts only between two reads that agree: the input desktop
    is Default, the same foreground window is in front, and that window's process passes
    `readable` (its integrity level at or below Steer's own) both before and after it. Any
    failed read is None."""
    before = _scan_frame(desktop, foreground, readable)
    if before is None:
        return None
    keys = scan()
    after = _scan_frame(desktop, foreground, readable)
    return keys if after == before else None


def _scan_frame(
    desktop: Callable[[], str | None],
    foreground: Callable[[], int | None],
    readable: Callable[[int], bool],
) -> tuple[str, int] | None:
    try:
        name, front = desktop(), foreground()
        if name != "Default" or type(front) is not int or front <= 0 or not readable(front):
            return None
    except OSError:
        return None
    return name, front


class LiveStep4Reads:
    """4c.5d D1: the live input and window members of `Step4Ports` (`keys_released`,
    `foreground`, `same_foreground`, `raise_window`), over injected reads, so their rules are
    tested off Windows. `step4_ports` (the go-live PR) builds one per task with
    `windows_step4_reads`; nothing builds one while step 4 is off.

    - C1 ([V2.97] (2), [V2.99] (1)): `keys_released` waits up to its seconds for every key and
      mouse button to be up; an unread key state (None, or a read that raised OSError) is held.
    - C8 ([V2.138] (6)): `foreground` and `same_foreground` compare the foreground window's
      handle with the bound one and are False on any failed read.
    - C6 ([V2.88] L4, AG-11): `raise_window` is the narrow exception to never-raise. The port
      itself allows it only after `foreground` read the same handle in front (before the ask)
      and then `keys_released` found every key up (after the yes), once per such pair; any other
      call is False and sends nothing. True only when that handle is in front afterwards.
    - [V2.210] (3): `same_foreground`, and the raise before it sends anything, also require the
      handle's root owner to belong to the process resolved at the bracket's open
      (`bound_process`); a mismatch or an unread value is False. `foreground` (read before the
      ask, before any bracket) compares handles only.
    - [V2.210] (4): no raise while a bracket is open (`bracket_open`); unread counts as open."""

    def __init__(  # noqa: PLR0913 - every read injected, keyword-only
        self,
        *,
        keys_down: Callable[[], frozenset[int] | None],
        foreground: Callable[[], int | None],
        raise_to_front: Callable[[int], object],
        clock: Callable[[], float],
        pause: Callable[[float], None],
        windows: WindowReads,
        bound_process: Callable[[], int | None],
        bracket_open: Callable[[], bool | None],
    ) -> None:
        self._keys_down = keys_down
        self._windows = windows
        """The root-owner and process reads ([V2.194]): `Win32WindowReads` live."""
        self._bound_process = bound_process
        """The process the monitor resolved at the bracket's open; None when unread."""
        self._bracket_open = bracket_open
        """Whether an answer bracket is open now; None when unread (counts as open)."""
        """The virtual keys and buttons down now; None when unread (fail closed)."""
        self._front = foreground
        self._raise_to_front = raise_to_front
        """v1's rungs (`win_input.acquire_foreground`); OSError when it could not."""
        self._clock = clock
        self._pause = pause
        self._front_at_ask: int | None = None
        """The handle the last `foreground` read found in front; None: none, or spent."""
        self._keys_up = False
        """Every key was up at a `keys_released` after that read."""

    def keys_released(self, wait_s: float) -> bool:
        started = self._clock()
        while True:
            try:
                held = self._keys_down()
            except OSError:  # an unread key state is held: never a raise after it
                held = None
            if held is not None and not held:
                self._keys_up = self._front_at_ask is not None
                return True
            left = wait_s - (self._clock() - started)
            if left <= 0:
                self._keys_up = False
                return False
            self._pause(max(KEYS_MIN_PAUSE_S, min(KEYS_POLL_S, left)))

    def foreground(self, hwnd: int) -> bool:
        """Read before the ask: also arms (or disarms) the one raise for this pass."""
        front = self._in_front(hwnd)
        self._front_at_ask = hwnd if front else None
        self._keys_up = False
        return front

    def same_foreground(self, hwnd: int) -> bool:
        return self._in_front(hwnd) and self._of_bound_process(hwnd)

    def raise_window(self, hwnd: int) -> bool:
        armed = self._front_at_ask == hwnd and self._keys_up
        self._front_at_ask, self._keys_up = None, False  # once: every call spends it
        if not armed or self._bracket_may_be_open() or not self._of_bound_process(hwnd):
            return False
        try:
            self._raise_to_front(hwnd)
        except OSError:
            return False
        return self.same_foreground(hwnd)

    def _in_front(self, hwnd: int) -> bool:
        try:
            front = self._front()
        except OSError:
            return False
        return type(front) is int and front > 0 and front == hwnd

    def _of_bound_process(self, hwnd: int) -> bool:
        """[V2.210] (3): the handle's root owner (a message-only one refused by the live reads),
        then its process, equals the bracket's; anything unread is not."""
        try:
            bound = self._bound_process()
        except (OSError, SteerError):
            return False
        process = resolve_process(self._windows, hwnd)
        return valid_id(bound) and process == bound

    def _bracket_may_be_open(self) -> bool:
        try:
            state = self._bracket_open()
        except (OSError, SteerError):
            return True
        return state is not False


class LiveWorld:
    """One task's live world: build it (fail closed), take `ports(task)` once, `close()`."""

    def __init__(
        self,
        config: LiveConfig,
        platform: Platform,
        *,
        watch_losses: bool = False,
        ledger: LedgerStart | None = None,
    ) -> None:
        """`ledger`: step 4's write-ahead ledger is started (packet 4c.5 A2); None, the default,
        starts none (step 3). No product path passes it while step 4 is not live."""
        self._config = config
        self._platform = platform
        self._watch_losses = watch_losses
        """[V2.80]: only the CLI sets it; every other world tears its monitor down at `close`."""
        self.clock = config.clock
        self._helper_monitor: HelperWorldMonitor | None = None
        if not platform.dpi_aware():
            raise SteerError(ErrorCode.PERCEPTION_DEGRADED, "dpi_context")
        try:
            client, bindings = platform.uia()
        except SteerError:
            raise  # `com_apartment` from `enter_mta`, as it is
        except Exception as exc:  # creation fails as a COMError (no stubs) or OSError
            raise SteerError(ErrorCode.PERCEPTION_DEGRADED, "uia_unavailable") from exc
        if platform.apartment() != "MTA":  # LW-12, packet §1 threads
            del client, bindings
            raise SteerError(ErrorCode.PERCEPTION_DEGRADED, "com_apartment")
        self._thread = threading.get_ident()
        bound = platform.window_identity(config.hwnd)  # LW-03: the binding's identity
        if bound is None:
            del client, bindings
            raise SteerError(ErrorCode.APP_CRASHED, "window_unreadable")
        if (config.bound_pid is not None and bound.pid != config.bound_pid) or (
            config.bound_image is not None and bound.image != config.bound_image
        ):  # #361 H6: the handle now names another process than the one listed
            del client, bindings
            raise SteerError(ErrorCode.APP_CRASHED, "window_changed")
        self._bound = bound
        try:
            held, monitor = self._take_session(platform, config)
        except BaseException:
            del client, bindings  # released here, before the refusal leaves the loop thread
            raise
        self._monitor = monitor
        try:  # #362: everything after the monitor started closes the world on a failure
            self._init_state()
            if ledger is not None:  # [V2.103] Q3: after the session, before anything is sent
                self._start_ledger(ledger)
            if held == "abandoned":
                self._token("session_abandoned")  # a previous Steer died holding it
            debug = self._debug_sink()
            self._build(client, bindings, debug)
            self._self_check()
        except BaseException as exc:
            close_noting(self.close, exc)  # #385 HH4-06: never in place of the refusal
            raise

    def _self_check(self) -> None:
        """[V2.81] #492: the first probe at start must be proven, on both hooks, within the
        derived deadline: else Steer refuses to start, before any action. Only a kill ends the
        wait without a verdict (the first send's own check reads the switch). A probe that was
        sent, whose deadline passed with its tag unseen, is `probe_unproven_at_start`, separate
        from a mid-task `monitor_lost`: the world does not latch a loss here, whatever the
        monitor itself does on the deadline. A fault of the monitor (a failed send, a dead
        thread, a callback error) keeps its own reason, `monitor_unavailable`. There is no retry:
        a monitor that has seen a deadline loss is closed. If the person was active within
        `IDLE_S` while the probe was out, that is a separate trace fact,
        `person_active_during_probe` (their move can merge with the probe's)."""
        monitor = self._monitor
        monitor.probe_now()
        started = self._config.clock()
        while not monitor.probe_seen():
            if self._kill_token() is not None:
                return
            if cast(HookWorldMonitor, monitor).lost_hooks():  # read before `healthy` latches
                break
            if not monitor.healthy():
                raise SteerError(ErrorCode.GATE_BLOCKED, "monitor_unavailable")
            if self._config.clock() - started >= self._probe_deadline_s:
                break
            self._pause(PROVE_POLL_S)  # ends early only for a kill, read at the loop's top
        else:
            return
        if self._config.clock() - monitor.last_user_input() < IDLE_S:
            self._write({"event": "start_probe", "token": "person_active_during_probe"})
        raise SteerError(ErrorCode.GATE_BLOCKED, "probe_unproven_at_start")

    def _take_session(self, platform: Platform, config: LiveConfig) -> tuple[str, Monitor]:
        """[V2.57] LW-02: the session, then the run's tag, then the monitor on it. Any failure
        after the session was taken releases it (#361 H12)."""
        # [V2.59]: the probe deadline from the system's hook timeout, read once at start
        self._hook_timeout_ms = platform.hook_timeout_ms()  # #385: the one read, passed on
        self._probe_deadline_s = probe_deadline_s(self._hook_timeout_ms)
        held = platform.acquire_session()  # one Steer per session
        try:
            self._input_tag = _run_tag()
            platform.use_extra_info(self._input_tag)
            try:
                monitor = self._start_monitor(platform, config)
            except SteerError:
                raise  # HookMonitor's own GATE_BLOCKED monitor_unavailable, with its reason
            except Exception as exc:  # any other start failure: no kill switch, no task
                raise SteerError(ErrorCode.GATE_BLOCKED, "monitor_unavailable") from exc
        except BaseException:
            try:
                platform.restore_extra_info()  # #361 B3: no run's tag outlives its start
            finally:
                platform.release_session()
            raise
        return held, monitor

    def _init_state(self) -> None:
        """The world's own state, set once the monitor runs."""
        self._closed = False
        self._ledger: V2Ledger | None = None
        """Step 4's write-ahead ledger, held under its task lock until `close`."""
        self.ledger_root: LedgerRoot | None = None
        """[V2.184] (3): the marker of the root the ledger opened; None with no ledger."""
        self._ported = False
        self._trace_lock = threading.Lock()
        """One lock for every clear-trace write: the decide worker writes late errors."""
        self.debug_failure: str | None = None
        self.trace_unwritable = 0
        self.late_sink_failures = 0
        self._latched: str | None = None
        self._lost = False
        """[V2.57] LW-01: monitor_lost is final for the task: never re-installed and resumed."""
        self.monitor_lost = 0
        self._loss_at: float | None = None
        """[V2.80]: the world clock's instant of the first loss, stamped in `_lose`."""
        self._loss_cause: NoVerdict | None = None
        """[V2.80]: None for a watchable loss (a deadline loss after a real probe); else why not."""
        self.loss_watch: LossWatch | None = None
        self.loss_report: LossReport | None = None
        """[V2.80]: the verdict record of a loss that is not watched (`no_verdict`)."""
        self.front_nudged: NudgeKind | None = None
        self.cover_seen: tuple[CoverToken, dict[str, int] | None] | None = None
        """[V2.67] C: the last cover read (token, the windows above), for the report."""
        """[V2.64] the nudge the start applied, or None."""

    def _start_ledger(self, start: LedgerStart) -> None:
        """Packet 4c.5 A2, [V2.135] Q13: step 4's ledger, on this (the loop) thread, held for
        the task and released at `close`. A refusal raises `LedgerStartError` (a blocked start:
        nothing was raised, probed or asked yet)."""
        opened = open_ledger(self._config.task_id, start)
        self._ledger = opened.ledger
        self.ledger_root = opened.marker

    def _debug_sink(self) -> DebugSink:
        config = self._config
        if config.trace_level != "debug":
            return NullDebugSink()
        try:
            self._platform.protect(DPAPI_PROBE)
        except Exception as exc:  # DPAPI unreachable: names are never kept in clear
            raise SteerError(ErrorCode.GATE_BLOCKED, "trace_needs_dpapi") from exc
        if config.debug_path is None:
            return NullDebugSink()
        return BufferedDebugSink(config.debug_path, protect=self._platform.protect)

    def _build(self, client: Any, bindings: UiaBindings, debug: DebugSink) -> None:  # Any: COM
        config, platform = self._config, self._platform
        config.generations.bump()  # a reply asked under an earlier task is never used (§2.9)
        self.task_fence = secrets.token_hex(16)
        self._key = secrets.token_bytes(32)
        self._client = client
        self._observe = platform.observer(client, config.clock, self._kill_aware_sleep)
        self._facts = platform.facts(client)
        self._secure = SecureMemory()
        self._stamp = DocumentSince(clock=config.clock)
        self._inputs = platform.inputs(client)
        guard = InputGuard(
            self._inputs,
            interrupted=self.interrupted,
            focused=platform.focused(client),
            clock=config.clock,
            pause=self._pause,
            last_input=self._monitor.last_user_input,
            takeover_token=self._monitor.takeover_token,
            gap_clock=config.gap_clock,
        )
        self.desk = GuardDesk(
            guard,
            last_input=self._monitor.last_user_input,
            takeover_token=self._monitor.takeover_token,
            prove=self._prove_hooks,
            prove_pointer=self._prove_pointer,
        )
        self.semantic = Executor(
            uia=ToggleGuard(control_types=bindings.control_types, interfaces=bindings.interfaces),
            windows=platform.window_state(),
            clock=config.clock,
            blocker=self.interrupted,
            options=UiaOptions(client),
        )
        self.physical = PhysicalExecutor(
            uia=bindings,
            windows=platform.window_state(),
            clock=config.clock,
            inputs=guard,
            blocker=self.interrupted,
            debug=debug,
        )
        self._debug = debug
        self.world = WorldPorts(
            poll_read=self._poll_read,
            full_from=self._full_from,
            interrupted=self.interrupted,
            clock=config.clock,
            pause=self._pause,
            touches=FirstTouches(),
            times=config.times,
            live=UiaElements(client, bindings),
            key=self._key,
            trace=self._token,
            cover=self._cover,
        )

    # ---- [V2.62] the task start: the bound window in front -------------------------------------

    def bring_to_front(self, *, nudge: NudgeKind = DEFAULT_NUDGE) -> None:
        """Before the task ([V2.62], [V2.64]): wait, kill-aware and bounded by `START_IDLE_S`, for
        the person to be idle `IDLE_S` (v1's rule); bring the bound window in front through v1's
        `acquire_foreground` (a code action, never a model verb); check it is the foreground and
        uncovered; then wait up to `DOCUMENT_WAIT_S` for its page. Only a window still showing a
        browser frame with no Document while in front and uncovered is nudged, once (`_nudge`,
        the last resort), and its page waited for again; still missing, the start is refused
        (`page_hidden`); a window off the primary monitor is never nudged (unmeasured there) and
        is refused `page_hidden` at once. A refusal is a start refusal with its own reason. A
        switch token (a kill, the lock, a lost monitor) stops the start without sending anything
        more and is left to the task ([V2.59]). Mid-task Steer never raises or nudges the window
        (`InputGuard.acquire_foreground`). The CLI calls it once, before the task starts."""
        hwnd = self._config.hwnd
        if not self._idle_to_start():
            return
        try:
            self._inputs.acquire_foreground(hwnd)
        except OSError as exc:
            raise SteerError(ErrorCode.FOCUS_LOST, "foreground_refused") from exc
        if self.interrupted() is not None:
            return  # the lock or a kill during the acquire (SW-07's re-check): the task's own
        self._check_in_front(hwnd)
        needs = self._needs_nudge(hwnd)
        if not needs:
            return  # a page, a native window, or a switch token (None): nothing more here
        if not self._on_primary_monitor(hwnd):
            # #400 REVISE 3: a nudge on another monitor is unmeasured; never nudged there
            raise SteerError(ErrorCode.FOCUS_LOST, "page_hidden")
        self._nudge(hwnd, nudge)
        if self.interrupted() is not None:
            return  # a kill during the nudge: the placement is back, the task's own
        self._check_in_front(hwnd)
        if self._needs_nudge(hwnd):
            raise SteerError(ErrorCode.FOCUS_LOST, "page_hidden")

    def _check_in_front(self, hwnd: int) -> None:
        if self._inputs.foreground_hwnd() != hwnd:
            raise SteerError(ErrorCode.FOCUS_LOST, "not_in_front")
        cover = self._cover()
        if cover is not None:
            raise SteerError(ErrorCode.FOCUS_LOST, COVER_DETAILS[cover])

    def _needs_nudge(self, hwnd: int) -> bool | None:
        """[V2.64] (4) the trigger, a shape and never a name: a browser frame (its address bar
        reads) with no Document at all, after waiting up to `DOCUMENT_WAIT_S` on the world's
        clock. False on any Document (an empty one is a slow first paint, left to the task's
        first observation: #400 REVISE 2) or on a native window (no Document and no address
        bar, decided on the first read); None on a switch token."""
        clock = self._config.clock
        started = clock()
        first = True
        while True:
            if self.interrupted() is not None:
                return None
            inside = document_nodes(self._full_from(self._poll_read()).snapshot)
            if inside is not None:
                return False
            if first:
                first = False
                if inside is None and not self._address_bar_reads(hwnd):
                    return False
            if clock() - started >= DOCUMENT_WAIT_S:
                return self._address_bar_reads(hwnd)
            self._config.pause(DOCUMENT_POLL_S)

    def _address_bar_reads(self, hwnd: int) -> bool:
        try:
            return self._facts.address_bar(hwnd) is not None
        except OSError:
            return False

    def _nudge(self, hwnd: int, nudge: NudgeKind) -> None:
        """[V2.64] one nudge of our own bound window, the last resort. `move1px` (one pixel
        across and back to the rect saved before it, the default) applies to a window in its
        normal state; any other, and every window when `minrestore` is chosen, is minimised then
        put back with its placement (GetWindowPlacement before, SetWindowPlacement after, with
        WPF_SETMINPOSITION) and, for a normal window that the placement moved (a snapped window's
        placement holds its pre-snap rect), its saved rect. The putting back runs whatever
        happens after the first call, is tried `RESTORE_TRIES` times, and a put-back that still
        fails refuses the start `restore_failed` (never `nudge_refused`: the window may be left
        moved or minimised). A failed read or first call is `nudge_refused`. Recorded in
        `front_nudged`."""
        platform = self._platform
        try:
            placement = platform.window_placement(hwnd)
            rect = platform.window_rect(hwnd)
        except OSError as exc:
            raise SteerError(ErrorCode.FOCUS_LOST, "nudge_refused") from exc
        kind: NudgeKind = (
            "move1px"
            if nudge == "move1px" and placement.show_cmd == SW_SHOWNORMAL
            else "minrestore"
        )
        left, top, right, bottom = rect
        try:
            if kind == "move1px":
                platform.set_window_rect(hwnd, (left + 1, top, right + 1, bottom))
            else:
                platform.show_window(hwnd, "minimize")
        except OSError as exc:
            raise SteerError(ErrorCode.FOCUS_LOST, "nudge_refused") from exc
        try:
            self._config.pause(NUDGE_PAUSE_S)
        finally:
            if kind == "move1px":
                _restored(lambda: platform.set_window_rect(hwnd, rect))
            else:
                put_back = replace(placement, flags=placement.flags | WPF_SETMINPOSITION)
                _restored(lambda: platform.set_window_placement(hwnd, put_back))
        if kind == "minrestore" and placement.show_cmd == SW_SHOWNORMAL:
            _restored(lambda: self._rect_back(hwnd, rect))
        self.front_nudged = kind

    def _rect_back(self, hwnd: int, rect: tuple[int, int, int, int]) -> None:
        if self._platform.window_rect(hwnd) != rect:
            self._platform.set_window_rect(hwnd, rect)

    def _on_primary_monitor(self, hwnd: int) -> bool:
        """A monitor read that fails is not the primary monitor (fails closed: no nudge)."""
        try:
            return self._platform.on_primary_monitor(hwnd)
        except OSError:
            return False

    def _idle_to_start(self) -> bool:
        """True once the person is idle; False on a switch token (nothing sent); a person
        still active at `START_IDLE_S` refuses the start (`person_active`)."""
        clock = self._config.clock
        started = clock()
        while True:
            if self.interrupted() is not None:
                return False
            now = clock()
            if now - self._monitor.last_user_input() >= IDLE_S:
                return True
            if now - started >= START_IDLE_S:
                raise SteerError(ErrorCode.GATE_PENDING_USER, "person_active")
            try:
                self._kill_aware_sleep(min(WAIT_POLL_S, START_IDLE_S - (now - started)))
            except PortInterrupted:
                return False

    def _cover(self) -> CoverToken | None:
        """[V2.62] why the bound window is covered (`world.cover.cover_of`), or None; a read that
        fails is `unread`, never "visible" and never "cloaked" ([V2.67] C). A cover is kept for
        the report and written to the clear trace with closed facts about the windows above
        (how many, how many ours); their image names go only to the debug trace."""
        try:
            facts = self._platform.window_cover(self._config.hwnd)
        except Exception:  # noqa: BLE001 - any failed read fails closed: a cover
            return self._covered("unread", None)
        token = cover_of(facts)
        return None if token is None else self._covered(token, facts)

    def _covered(self, token: CoverToken, facts: CoverFacts | None) -> CoverToken:
        ours = frozenset(p for p in (self._config.bound_pid, os.getpid()) if p)
        counts = None if facts is None else above_counts(facts, ours=ours)
        self.cover_seen = (token, counts)
        self._write({"event": "cover", "token": token, **(counts or {})})
        if facts is not None and self._config.trace_level == "debug":
            pids = facts.above_pids  # the sink's `capture` guards the reads: a failure is its
            self._debug.capture(  # `build_failed` token in the report, never raised here
                "cover_above", lambda: {"images": [self._image(pid) for pid in pids]}
            )
        return token

    def _image(self, pid: int) -> str:
        return self._platform.process_image(pid) if pid else "unread"

    # ---- the switch (packet §2.10) ---------------------------------------------------------------

    def interrupted(self) -> str | None:
        """The latched kill first; then the lock and the input desktop (latched for the task,
        each failing closed: unread is `secure_desktop`, LW-17/18: the lock is the cause, a
        probe lost behind it only a symptom); then the monitor's health, kept up by `maintain`.
        Never raises. The act port's idle rule owns `takeover` (rev 3.10 (b))."""
        killed = self._kill_token()
        if killed is not None:
            return killed
        monitor = self._monitor
        if self._latched is None:
            self._latched = self._session_signal() or self._helper_session_change()
        if self._latched is not None:
            return self._latched
        if self._lost:
            return "monitor_lost"
        try:
            monitor.maintain()
            healthy = monitor.healthy()
        except Exception:  # noqa: BLE001 - a monitor that cannot answer is lost (fail closed)
            healthy = False
        if healthy:
            return None
        self._lose()
        return "monitor_lost"

    def _kill_token(self) -> str | None:
        """The one kill read (#385 HH4-01): `killed`, or `monitor_lost` (latched) when the kill
        cannot be read (fail closed), else None. No kill-path read ever raises."""
        try:
            killed = self._monitor.kill_requested()
        except Exception:  # noqa: BLE001 - an unread kill is a lost monitor, latched and counted
            self._lose()
            return "monitor_lost"
        return "killed" if killed else None

    def _lose(self) -> None:
        """LW-01: latch monitor_lost for the task, counted once. [V2.80]: the first loss stamps
        its instant and, in a world that watches losses, whether it is watchable."""
        if not self._lost:
            self._lost = True
            self.monitor_lost += 1
            try:
                self._loss_at = self._config.clock()
            except Exception:  # noqa: BLE001 - #385 HH4-01: no kill-path read ever raises
                self._loss_at = None
                self._write(
                    {
                        "event": "loss_watch",
                        "code": ErrorCode.PERCEPTION_DEGRADED.value,
                        "token": "loss_clock_unread",
                    }
                )
            if self._watch_losses:
                self._loss_cause = (
                    "read_failed" if self._loss_at is None else self._unwatchable_cause()
                )

    def _unwatchable_cause(self) -> NoVerdict | None:
        """None for a deadline loss after a real probe (some hook is named lost, so a probe was
        sent and its deadline passed) in hook mode; else the closed reason it is not watched."""
        if self._helper_monitor is not None:
            return "helper_mode"
        try:
            lost = cast(HookWorldMonitor, self._monitor).lost_hooks()
        except Exception:  # noqa: BLE001 - an unread fact is no verdict; the loss stands
            self._write(
                {
                    "event": "loss_watch",
                    "code": ErrorCode.PERCEPTION_DEGRADED.value,
                    "token": "lost_hooks_unread",
                }
            )
            return "read_failed"
        return None if lost else "not_deadline"

    def _prove_hooks(self) -> None:
        """[V2.57] LW-01: just before each send, a fresh probe both hooks must see within the
        derived deadline ([V2.59]) on the world's clock, waited out kill-aware; else the monitor
        is lost and the send never happens."""
        self._prove("both")

    def _prove_pointer(self) -> None:
        """[V2.240] (6): the gated act's proof just before the executor: the pointer probe alone,
        under the same deadline and loss rules; its key-up was the gate's after-yes proof."""
        self._prove("mouse")

    def _prove(self, hooks: Literal["both", "mouse"]) -> None:
        monitor = self._monitor
        token = self._kill_token()  # #364 H3: the kill wins at every point
        if token is not None:
            raise PortInterrupted(token)
        if self._lost:  # #364 H1: a hook that answers again after a loss is not trusted
            raise PortInterrupted("monitor_lost")
        if hooks == "both":
            monitor.probe_now()  # step 3 and every ungated act: exactly as on main
        else:
            monitor.probe_now(hooks=hooks)
        started = self._config.clock()
        while True:
            token = self._kill_token()
            if token is not None:
                raise PortInterrupted(token)
            if not monitor.healthy():  # #364 H2, H5: errors, a dead thread, a failed send
                self._lose()
                raise PortInterrupted("monitor_lost")
            if monitor.probe_seen():
                return
            if self._config.clock() - started >= self._probe_deadline_s:
                token = self._kill_token()  # a kill after the last poll still wins
                if token is not None:
                    raise PortInterrupted(token)
                self._lose()
                raise PortInterrupted("monitor_lost")
            self._kill_aware_sleep(PROVE_POLL_S)

    def _session_signal(self) -> str | None:
        """The lock, then the input desktop; a read that fails (any error) or is unknown is the
        secure desktop (fail closed): the switch never raises out of the loop."""
        try:
            locked = self._platform.session_locked()
            desktop = None if locked is not False else self._platform.input_desktop()
        except Exception:  # noqa: BLE001 - unread is the secure desktop (fail closed)
            return "secure_desktop"
        if locked is True:
            return "session_locked"
        return None if desktop == "Default" else "secure_desktop"

    # ---- the reads -------------------------------------------------------------------------------

    def _on_loop_thread(self) -> None:
        """LW-12: COM elements are used only on the thread that built them (packet §1)."""
        if threading.get_ident() != self._thread:
            raise SteerError(ErrorCode.PERCEPTION_DEGRADED, "wrong_thread")

    def _poll_read(self) -> Observed:
        """The window's snapshot with the task's sticky secure flags (packet §1)."""
        self._on_loop_thread()
        try:
            snapshot = self._observe(self._config.hwnd)
        except (
            Exception
        ) as exc:  # re-raised: as `window_changed` if the window is not the bound one
            self._same_window(exc)
            raise
        self._same_window(None)
        return poll_tier(self._secure.apply(snapshot))

    def _same_window(self, cause: Exception | None) -> None:
        """LW-03: one identity read per snapshot read, so no snapshot of another window is ever
        used; changed or unreadable ends the task."""
        if self._platform.window_identity(self._config.hwnd) != self._bound:
            raise SteerError(ErrorCode.APP_CRASHED, "window_changed") from cause

    def _full_from(self, observed: Observed) -> Observed:
        """The full read's facts on a poll read's snapshot (packet §2.1)."""
        snapshot = observed.snapshot
        return read_observed(
            snapshot,
            self._facts,
            key=self._key,
            windows=lambda: self._platform.windows(snapshot.pid),
            page_facts=top_document(snapshot) is not None,
        )

    # ---- the trace -------------------------------------------------------------------------------

    def _kill_aware_sleep(self, seconds: float) -> None:
        helper = self._helper_monitor
        if helper is None:
            kill_sleep(seconds, interrupted=self.interrupted, pause=self._config.pause)
            return
        # HH-08: wait on the helper (its wake or its exit) in steps, re-reading the switch
        # between them. #398 HH4-05, HH4-04: the steps are `kill_sleep`'s own, counted down
        # rather than timed on the world's 15.625 ms clock, so they add up to the time asked
        kill_sleep(seconds, interrupted=self.interrupted, pause=partial(self._helper_step, helper))

    def _pause(self, seconds: float) -> None:
        """[V2.60] HH-08 for every hold (#385 principal 3: WorldPorts, the input guard, the act
        port): with the helper, a pause waits on it in kill-aware steps for its whole time,
        counted down as `kill_sleep` counts (#398 HH4-05), ending early only for a kill, which
        the caller's next switch read raises. Without it, the plain `config.pause`."""
        helper = self._helper_monitor
        if helper is None:
            self._config.pause(seconds)
            return
        left = seconds if math.isfinite(seconds) else 0.0
        while left > 0 and self._kill_token() is None:
            step = min(left, KILL_POLL_S)
            self._helper_step(helper, step)
            left -= step

    def _helper_step(self, helper: HelperWorldMonitor, step: float) -> None:
        """One kill-aware step on the helper (HH-08). A wait that returns early with no kill
        (a probe's wake, the helper's exit, a stuck event) sleeps the rest of the step plainly,
        so no wait spins (#385 HH4-03); a kill returns at once for the caller's switch read.
        #398 HH4-05: the step is timed on the gap clock (QPC), and the rest is never more than
        the step, whatever that clock reads."""
        gap = self._config.gap_clock
        started = gap()
        helper.wait(step)
        if self._kill_token() is not None:
            return
        rest = min(step, step - (gap() - started))
        if rest > 0:
            self._config.pause(rest)

    def _start_monitor(self, platform: Platform, config: LiveConfig) -> Monitor:
        """The in-process hook monitor, or with `hook_helper` the helper's ([V2.60])."""
        if not config.hook_helper:
            return platform.start_monitor(
                config.kill_key, config.clock, self._input_tag, self._probe_deadline_s
            )
        helper = platform.start_helper_monitor(
            config.kill_key,
            config.clock,
            self._input_tag,
            self._probe_deadline_s,
            self._hook_timeout_ms,
        )
        self._helper_monitor = helper
        return helper

    def _helper_session_change(self) -> str | None:
        """§5.6: a session or desktop transition the helper's watchdog saw during the task."""
        helper = self._helper_monitor
        return None if helper is None else helper.session_change()

    def _write(self, record: Mapping[str, Any]) -> None:  # Any: closed tokens and counts
        """One clear-trace line under the one lock (LW-24). A write that fails is counted as
        `trace_unwritable` and never raised raw into the task (LW-16)."""
        with self._trace_lock:
            try:
                self._config.trace.write(record)
            except Exception:  # noqa: BLE001 - a trace failure never stops a task; counted
                self.trace_unwritable += 1

    def _token(self, token: str) -> None:
        self._write({"event": "read", "token": token})

    def late_error(self, token: str) -> None:
        """#346: an abandoned call's failure, as its closed token. It may run on the decide
        worker's thread, so it never raises there: a sink that fails is counted, not re-raised."""
        with self._trace_lock:
            try:
                self._config.trace.write({"event": "late_error", "token": token})
            except Exception:  # noqa: BLE001 - the worker thread must never raise; counted
                self.late_sink_failures += 1

    def report(self) -> dict[str, int | str | None]:
        """The world's own counters for the run's final JSON (LW-26/27)."""
        return {
            "trace_unwritable": self.trace_unwritable,
            "late_sink_failures": self.late_sink_failures,
            "debug_failure": self.debug_failure,
            "monitor_lost": self.monitor_lost,
            "front_nudged": self.front_nudged,  # [V2.64] Three: the start's one nudge, or None
            **self._cover_report(),  # [V2.67] C: the last cover seen, closed facts only
            **dict(zip(_LATENCY_KEYS, self._monitor.latency(), strict=True)),
        }

    def _cover_report(self) -> dict[str, int | str | None]:
        if self.cover_seen is None:
            return {"cover": None, "cover_above": None, "cover_above_ours": None}
        token, counts = self.cover_seen
        return {
            "cover": token,
            "cover_above": None if counts is None else counts["above"],
            "cover_above_ours": None if counts is None else counts["above_ours"],
        }

    def header(self, task: Task) -> Mapping[str, str]:
        """The run header ([V2.40] Q5): model, effort, prompt version, trace level, and the
        price as `configured` (with where and when it was read) or `not configured`."""
        price = task.budgets.price
        record = {
            "event": "run_header",
            "loop": "v2",
            "model": DEFAULT_MODEL,
            "effort": EFFORT,
            "prompt_version": PROMPT_VERSION_BY_STEP[task.step],  # packet 4c.4 A4
            "audit_prompt_version": AUDIT_PROMPT_VERSION_BY_STEP[task.step],  # [V2.69]
            "intake_prompt_version": INTAKE_PROMPT_VERSION,  # [V2.68] One
            "trace_level": self._config.trace_level,
            "price": "not configured" if price is None else "configured",
            "listing_cap": str(LISTING_CAP),
            "always_keep_ceiling": str(2 * LISTING_CAP),
            "goal_word_subcap": str(LISTING_CAP // 3),
            "hook_timeout_ms": _shown(self._hook_timeout_ms),
            "probe_deadline_ms": str(round(self._probe_deadline_s * 1000)),
            "probe_key_ime": "closed_only",  # [V2.59]: verified with the IME closed only
            "hook_monitor": "helper" if self._config.hook_helper else "in_process",  # [V2.60]
            "turn_facts": TURN_FACTS,  # [V2.109] (1): written with the commit facts
        }
        if price is not None:
            record["price_source"] = price.source
            record["price_read_on"] = price.read_on.isoformat()
        return record

    # ---- the ports -------------------------------------------------------------------------------

    def ports(self, task: Task, *, header: Mapping[str, str] | None = None) -> Ports:
        """The task's `Ports`, built once; the header, with the caller's own fields (the CLI's
        limits), is the trace's first record, written once (#361 H13)."""
        if self._ported or self._closed:
            raise RuntimeError("a LiveWorld builds its ports once, for one task, before close")
        self._ported = True
        config = self._config
        clock = config.clock
        started = clock()
        self._write({**self.header(task), **(header or {})})
        act = ActPort(
            world=self.world,
            semantic=self.semantic,
            physical=self.physical,
            desk=self.desk,
            interrupted=self.interrupted,
            clock=clock,
            wall_left=lambda: task.budgets.max_wall_s - (clock() - started),
            pause=self._pause,
        )
        calls = self._calls(self._platform.provider(), counter=self._platform.counter())
        self.decide_calls = calls
        world = self.world
        check = self._on_loop_thread

        def act_here(dispatch: Dispatch) -> ActResult:
            return act_checked(act.act, dispatch, checks=self._before_port, keys=None)

        def read_value_here(element: Element) -> ValueFact | None:
            check()
            return world.read_value(element)

        def read_state_here(element: Element, wanted: str) -> bool | None:
            check()
            return world.read_state(element, wanted)

        return Ports(
            audit=make_audit(calls, goal=task.goal, task_fence=self.task_fence, step=task.step),
            intake=make_intake(calls, goal=task.goal, task_fence=self.task_fence),
            decide=make_decide(
                calls,
                goal=task.goal,
                task_fence=self.task_fence,
                on_rejected=lambda shape: self._write({"event": "decision_rejected", **shape}),
                step=task.step,
            ),
            observe=world.observe,
            act=act_here,
            watch=world.watch,
            write_ahead=_write_ahead_closed,
            interrupted=self.interrupted,
            clock=clock,
            stamp=self._stamp,
            settle=world.settle,
            read_value=read_value_here,
            read_state=read_state_here,
            fact_of=world.fact_of,
            turn_trace=self._write,  # [V2.67] D: each turn, closed, at every trace level
        )

    def _calls(self, call: Call, *, counter: Counter | None = None) -> DecideCalls:
        """One `DecideCalls` on the world's switch and the task's shared generations; the
        decide calls and the goal check's are both built here (packet 4c.5 A6)."""
        return DecideCalls(
            call,
            interrupted=self.interrupted,
            generations=self._config.generations,
            late_error=self.late_error,
            counter=counter,
        )

    def _before_port(self) -> None:
        """The checks before the act port: the loop thread (LW-12), then the bound window still
        the one read last (#361 H7: it may be replaced after the last read)."""
        self._on_loop_thread()
        self._same_window(None)

    # ---- the step 4 reads (D2, 4c.5d part 2) ----------------------------------------------------

    def step4_uia_reads(self, task: Task) -> Step4UiaReads:
        """The live parts of `Step4Ports` this world owns, for the go-live builder (4c.5f):
        the goal check on its own `DecideCalls` over the platform's goal provider, sharing the
        decide calls' switch and generations (A6, [V2.113]), and the three live reads, each on
        the loop thread only. Nothing here sets `Ports.step4`; `step4_ports` still refuses."""
        self.goal_calls = self._calls(self._platform.goal_provider())
        return Step4UiaReads(
            goal_check=make_goal_check(self.goal_calls, goal=task.goal),
            read_editable=self._read_editable,
            read_pattern_facts=self._read_pattern_facts,
            read_raw_value=self._read_raw_value,
        )

    def _read_editable(self, element: Element) -> bool | None:
        self._on_loop_thread()
        return self.world.read_editable(element)

    def _read_pattern_facts(self, element: Element) -> PatternRead | None:
        """[V2.214] (3), WIN-01: the loop thread and the bound window first, as the act port."""
        self._before_port()
        return self.world.read_pattern_facts(element)

    def _read_raw_value(self, element: Element) -> RawValueRead:
        """[V2.214] (3), WIN-01: the loop thread and the bound window first, as the act port."""
        self._before_port()
        return self.world.read_raw_value(element)

    def __enter__(self) -> LiveWorld:
        return self

    def __exit__(self, *_exc: object) -> None:
        """LW-06: any exception in the task still stops the hooks and the hot key."""
        self.close()

    def _hand_off(self) -> bool:
        """[V2.80]: True when the open monitor now belongs to a `LossWatch` (only a world built
        with `watch_losses`, after a watchable loss). A loss that is not watched leaves its
        `no_verdict` in `loss_report`; any failure to hand off tears down."""
        if not self._watch_losses or not self._lost:
            return False
        if self._loss_cause is not None or self._loss_at is None:
            self.loss_report = LossReport(None, None, self._loss_cause or "read_failed")
            return False
        try:
            self.loss_watch = LossWatch(
                self._monitor,
                loss_at=self._loss_at,
                probe_deadline_s=self._probe_deadline_s,
                clock=self._config.clock,
                pause=self._config.pause,
                trace=self._write,
            ).start()
        except Exception:  # noqa: BLE001 - no thread, no watch: tear down, no verdict
            self.loss_watch = None
            self.loss_report = LossReport(None, None, "read_failed")
            return False
        return True

    def close(self) -> None:
        """Task end, on the loop thread only (rev 4.0c): the debug records are protected and
        written, every attribute holding a COM object is dropped (so they are released here, on
        their own thread, with no collection needed), and the monitor stops once."""
        if threading.get_ident() != getattr(self, "_thread", threading.get_ident()):
            raise SteerError(ErrorCode.PERCEPTION_DEGRADED, "wrong_thread")
        if getattr(self, "_closed", False):  # unset: `_init_state` itself failed
            return
        self._closed = True
        try:
            held = getattr(self, "_ledger", None)  # LS-19: read defensively
            self._ledger = None
            if held is not None:  # never raises; the task lock is free before the session is
                held.close()
            debug = getattr(self, "_debug", None)
            if debug is not None:
                self.debug_failure = debug.flush()  # its closed failure token, or None
        finally:
            for name in _COM_HOLDERS:
                if hasattr(self, name):
                    delattr(self, name)
            try:
                if not self._hand_off():  # [V2.80]: teardown is the default
                    self._monitor.close()
            finally:
                try:
                    self._platform.restore_extra_info()  # #361 B3: v1's tag for the process
                finally:
                    self._platform.release_session()


_COM_HOLDERS = ("world", "semantic", "physical", "desk", "_observe", "_facts", "_client", "_debug")
"""Rev 4.0c: the attributes that hold COM objects (directly, or through an executor, the guard
or the world ports); `close` drops them on the loop thread."""


LOSS_WATCH_S = 3.0
"""[V2.64] Two, [V2.80]: how long after the loss instant the monitor may stay open to watch it."""
LOSS_WATCH_JOIN_S = LOSS_WATCH_S + 2.0
"""How long `run` waits for the watch thread: the window plus the monitor's bounded close."""
LossVerdict = Literal["slow", "gone"]
"""[V2.64] Two: a watch probe seen within its deadline is a slow hook; not seen, a gone one."""
NoVerdict = Literal[
    "not_deadline", "no_probe", "helper_mode", "killed", "late_handoff", "read_failed", "overrun"
]
"""[V2.80]: why a loss has no verdict (closed): the loss was not a deadline loss, the watch probe
could not complete inside the window, a helper monitor, a kill, a handoff past the window, a fact
that could not be read, or a watch that outran its iterations. Never read as slow or gone."""


@dataclass(frozen=True)
class LossReport:
    """[V2.80]: the loss record: a verdict (with ms from the watch probe), or why there is none."""

    verdict: LossVerdict | None
    after_ms: int | None
    no_verdict: NoVerdict | None


class HookWorldMonitor(Monitor, Protocol):
    """The hook monitor (`session.monitor.HookMonitor`): a `Monitor`, plus which hooks missed the
    last probe past its deadline."""

    def lost_hooks(self) -> tuple[str, ...]: ...


class LossWatch:
    """[V2.80]: a monitor kept open past the task after a deadline loss, owned by a thread of its
    own from the handoff. The thread sends one watch probe after the loss, waits its deadline and
    closes the monitor by `loss_at + LOSS_WATCH_S` whatever any caller does; a handoff after that
    instant closes at once with no verdict. `run` only joins and returns the report. The kill
    key stays live and ends the watch with no verdict. Nothing else is sent: no `maintain`, no
    other probe."""

    def __init__(  # noqa: PLR0913 - the watch's parts, passed on as they are
        self,
        monitor: Monitor,
        *,
        loss_at: float,
        probe_deadline_s: float,
        clock: Callable[[], float],
        pause: Callable[[float], None],
        trace: Callable[[Mapping[str, Any]], None] | None = None,  # Any: closed tokens
    ) -> None:
        self._monitor = monitor
        self._loss_at = loss_at
        self._probe_deadline_s = probe_deadline_s
        self._clock = clock
        self._pause = pause
        self._trace = trace
        self._lock = threading.Lock()
        self._closed = False
        self.hooks_may_be_live = False
        """The monitor's close returned with its hook thread still alive ([V2.80])."""
        self._report = LossReport(None, None, "read_failed")
        self._thread = threading.Thread(target=self._work, name="steer-loss-watch", daemon=True)

    def start(self) -> LossWatch:
        self._thread.start()
        return self

    def run(self) -> LossReport:
        """Wait for the watch thread (bounded) and give its report. After the bound the watch has
        outrun its window: no verdict, and the monitor is closed here."""
        self._thread.join(timeout=LOSS_WATCH_JOIN_S)
        if self._thread.is_alive():
            self.close()
            return LossReport(None, None, "overrun")
        return self._report

    def close(self) -> None:
        """Close the monitor once, from any thread. Marked closed only after the monitor's close
        returned: a close that raised is tried again by the next caller."""
        with self._lock:
            if not self._closed:
                self._monitor.close()
                self._closed = True
                # `HookMonitor.close` joins its thread for 2 s: a thread still alive after it
                # may still hold the hooks and the kill key. Recorded, never hidden.
                self.hooks_may_be_live = bool(getattr(self._monitor, "stop_timed_out", False))
                if self.hooks_may_be_live:
                    self._note(ErrorCode.GATE_BLOCKED, "monitor_stop_timed_out")

    def _work(self) -> None:
        try:
            self._report = self._watch()
        except Exception:  # noqa: BLE001 - an unread fact is no verdict; traced, never raised
            self._note(ErrorCode.PERCEPTION_DEGRADED, "watch_unread")
            self._report = LossReport(None, None, "read_failed")
        finally:
            self._end()

    def _watch(self) -> LossReport:
        clock, monitor = self._clock, self._monitor
        sent = clock()
        refused: NoVerdict | None = None
        if sent >= self._loss_at + LOSS_WATCH_S:
            refused = "late_handoff"
        elif monitor.kill_requested():
            refused = "killed"
        elif sent + self._probe_deadline_s > self._loss_at + LOSS_WATCH_S:
            refused = "no_probe"  # its deadline would not elapse inside the window
        if refused is not None:
            return LossReport(None, None, refused)
        with self._lock:  # a backstop close never has a probe sent after it
            if self._closed:
                return LossReport(None, None, "overrun")
            monitor.probe_now()  # the one probe after the loss, with its own fresh tag
        return self._poll(sent)

    def _poll(self, sent: float) -> LossReport:
        """Until the watch probe is seen (slow) or its deadline passes (gone); the kill ends it."""
        due = sent + self._probe_deadline_s
        for _ in range(math.ceil(LOSS_WATCH_S / KILL_POLL_S) + 2):
            if self._monitor.kill_requested():
                return LossReport(None, None, "killed")
            now = self._clock()
            ms = round((now - sent) * 1000)
            if self._monitor.probe_seen():
                return LossReport("slow", ms, None)
            if now >= due:
                return LossReport("gone", ms, None)
            self._pause(min(KILL_POLL_S, due - now))
        return LossReport(None, None, "overrun")

    def _end(self) -> None:
        for attempt in range(2):
            try:
                self.close()
            except Exception:  # noqa: BLE001 - traced; the next caller of `close` is the backstop
                self._note(ErrorCode.GATE_BLOCKED, "monitor_close_failed", attempt=attempt)
            else:
                return

    def _note(self, code: ErrorCode, token: str, **facts: int) -> None:
        if self._trace is not None:  # the world's `_write`: a sink that fails is counted there
            self._trace({"event": "loss_watch", "code": code.value, "token": token, **facts})


_LATENCY_KEYS = ("hook_events", "hook_latency_p95_ms", "hook_latency_p99_ms")
PROVE_POLL_S = 0.01
"""LW-01: how often the fresh probe's arrival is checked (unmeasured; the deadline decides)."""


def _shown(value: int | None) -> str:
    return "unset" if value is None else str(value)


def _run_tag() -> int:
    """[V2.57] LW-02: a random nonzero 32-bit input tag for this run, never v1's."""
    while True:
        tag = secrets.randbits(32)
        if tag not in {0, _V1_TAG} and tag & 0xFFFF_FF00 != 0xFF51_5700:  # not pen or touch
            return tag


_V1_TAG = 0x5354_4545
"""v1's input tag (`win_input.STEER_EXTRA_INFO`); a v2 run never uses it."""


def _without_frames(error: BaseException) -> BaseException:
    """#361 H4: the error and every error chained to it, without their tracebacks, so no frame
    of the task (nor a COM object it held) outlives the release. The caller re-raises it as
    itself; its own traceback then starts at the caller."""
    seen: set[int] = set()
    pending: list[BaseException | None] = [error]
    while pending:
        link = pending.pop()
        if link is None or id(link) in seen:
            continue
        seen.add(id(link))
        link.__traceback__ = None
        pending += [link.__cause__, link.__context__]
    return error


def _restored(put_back: Callable[[], None]) -> None:
    """#400 REVISE 1: one put-back of the bound window, tried `RESTORE_TRIES` times; still
    failing, the start is refused `restore_failed`."""
    for attempt in range(RESTORE_TRIES):
        try:
            put_back()
        except OSError as exc:
            if attempt == RESTORE_TRIES - 1:
                raise SteerError(ErrorCode.FOCUS_LOST, "restore_failed") from exc
        else:
            return


def run_on_loop_thread[T](
    work: Callable[[], T],
    *,
    release: Callable[[], None],
    interrupted: Callable[[], None] | None = None,
) -> T:
    """Run one task's `work` on its own loop thread (packet §1, rev 4.0c, rev 4.2).

    `work` builds and closes its `LiveWorld` and returns plain data only, never an object
    holding COM. When it ends, on that thread: a collection (a backstop for a COM object kept
    alive by a cycle), then `release`, the platform's one `CoUninitialize`, exactly once and
    never before the release step. An exception from `work` is re-raised here as itself, so a
    decide worker's `SystemExit`, raised on the loop thread, ends the process from the caller
    (#346 (2)). A Ctrl+C while joining is heard (`interrupted`) and the join goes on: the kill
    hot key is the stop; the task's thread is never left running (#361 P2)."""
    result: list[T] = []
    failure: list[BaseException] = []

    def loop() -> None:
        try:
            result.append(work())
        except BaseException as exc:  # noqa: BLE001 - re-raised in the caller as itself
            # #361 B2: the loop thread's frames as text (no frame, no COM object kept), so the
            # caller's traceback still shows where the task failed
            exc.add_note("".join(traceback.format_exception(exc)))
            failure.append(_without_frames(exc))
        finally:
            gc.collect()
            release()

    thread = threading.Thread(target=loop, name="steer-v2-loop")
    thread.start()
    while True:
        try:
            thread.join()
            break
        except KeyboardInterrupt:  # #361 P2: never abandon the thread that holds COM
            if interrupted is not None:
                interrupted()
    if failure:
        raise failure[0]
    return result[0]


def _write_ahead_closed(_dispatch: Dispatch) -> str:
    """Packet §2.6: closed in step 3; step 4c binds it to the DPAPI ledger."""
    raise SteerError(ErrorCode.GATE_BLOCKED, "write_ahead_in_step_3")


class WindowsPlatform:  # pragma: no cover - live, Windows only (the windows-marked tests)
    """`Platform` over Windows: UIA, the hook monitor, DPAPI and the Win32 reads. Every import is
    local, so the module loads off Windows and on the v1 path nothing of this runs."""

    def dpi_aware(self) -> bool:
        from steerai.probes.win_input import ensure_per_monitor_v2  # noqa: PLC0415 - Windows

        return ensure_per_monitor_v2()

    def uia(self) -> tuple[Any, UiaBindings]:  # Any: the UiaClient
        """UIA on this (the loop) thread, in the MTA: the thread enters the MTA first, and a
        comtypes not yet imported is told to initialise as MTA too (it reads the flag once)."""
        ole32 = _ole32()
        enter_mta(lambda flags: int(ole32.CoInitializeEx(None, flags)))
        self._entered = True
        if "comtypes" not in sys.modules:
            sys.coinit_flags = COINIT_MULTITHREADED  # type: ignore[attr-defined]  # comtypes reads it
        from steerai.probes.uia_snapshot import UiaClient  # noqa: PLC0415 - Windows only

        return UiaClient(), UiaBindings.load()

    def use_extra_info(self, tag: int) -> None:
        from steerai.probes.win_input import use_extra_info  # noqa: PLC0415 - Windows only

        use_extra_info(tag)

    def restore_extra_info(self) -> None:
        from steerai.probes.win_input import STEER_EXTRA_INFO, use_extra_info  # noqa: PLC0415

        use_extra_info(STEER_EXTRA_INFO)

    def acquire_session(self) -> str:
        import ctypes  # noqa: PLC0415 - Windows only

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel32.WaitForSingleObject.restype = ctypes.c_uint32
        handle = kernel32.CreateMutexW(None, 0, SESSION_MUTEX)
        if not handle:
            raise SteerError(ErrorCode.GATE_BLOCKED, "session_mutex_unavailable")
        waited = kernel32.WaitForSingleObject(handle, 0)
        if waited == _WAIT_OBJECT_0:
            self._session = handle
            return "acquired"
        if waited == _WAIT_ABANDONED:
            self._session = handle
            return "abandoned"
        kernel32.CloseHandle(handle)
        raise SteerError(ErrorCode.GATE_BLOCKED, "steer_already_running")

    def release_session(self) -> None:
        import ctypes  # noqa: PLC0415 - Windows only

        handle = getattr(self, "_session", None)
        if handle is None:
            return
        self._session = None
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.ReleaseMutex.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.ReleaseMutex(handle)
        kernel32.CloseHandle(handle)

    def release_com(self) -> None:
        if getattr(self, "_entered", False):
            self._entered = False
            _ole32().CoUninitialize()

    def start_monitor(
        self, kill_key: str, clock: Callable[[], float], extra_info: int, deadline_s: float
    ) -> Monitor:
        from steerai.session.monitor import PROBE_VK, HookMonitor  # noqa: PLC0415 - Windows hooks
        from steerai.session.window_reads import Win32WindowReads, load_user32  # noqa: PLC0415

        monitor = HookMonitor(
            kill_key=kill_key,
            monotonic=clock,  # C4: the world's clock, `Ports.clock`, stamps every event
            extra_info=extra_info,
            per_hook=True,  # [V2.57] LW-01
            probe_vk=PROBE_VK,
            probe_deadline_s=deadline_s,  # [V2.59]
            answer_bracket=True,  # [V2.181] (2)
            window_reads=Win32WindowReads(load_user32()),  # [V2.193], [V2.194]: 4c.5d D1
        )
        monitor.start()
        return monitor

    def start_helper_monitor(
        self,
        kill_key: str,
        clock: Callable[[], float],
        extra_info: int,
        deadline_s: float,
        hook_timeout_ms: int | None,
    ) -> HelperWorldMonitor:
        """[V2.60]: the hook helper in its job, then its monitor and watchdog; a failure closes
        the helper and refuses (K16)."""
        import os  # noqa: PLC0415 - Windows only

        from steerai.probes.win_input import key_up_probe, nudge_in_place  # noqa: PLC0415
        from steerai.session.helper_launch import (  # noqa: PLC0415 - Windows only
            HelperProcess,
            WindowsLaunch,
            kill_chord,
            this_interpreter,
        )
        from steerai.session.helper_monitor import (  # noqa: PLC0415 - Windows only
            HelperMonitor,
            WindowsSessionReads,
            end_this_process,
            qpc_clock,
        )
        from steerai.session.monitor import HOOK_TIMEOUT_CAP_MS, PROBE_VK  # noqa: PLC0415
        from steerai.session.window_reads import Win32WindowReads, load_user32  # noqa: PLC0415

        mods, vk = kill_chord(kill_key)
        interpreter, launcher = this_interpreter()
        helper = HelperProcess(
            WindowsLaunch(),
            interpreter=interpreter,
            launcher=launcher,
            system_root=os.environ["SYSTEMROOT"],
            run_tag=extra_info,
            probe_vk=PROBE_VK,
            kill_mods=mods,
            kill_vk=vk,
            hook_timeout_ms=HOOK_TIMEOUT_CAP_MS if hook_timeout_ms is None else hook_timeout_ms,
        )
        helper.start()

        probe = bound_probe(vk=PROBE_VK, nudge=nudge_in_place, key_up=key_up_probe)
        try:
            qpc, freq = qpc_clock()
            return HelperMonitor(
                helper,
                session=WindowsSessionReads(),
                clock=clock,
                qpc=qpc,
                freq=freq,
                deadline_s=deadline_s,
                probe=probe,
                terminate_self=end_this_process,
                reads=Win32WindowReads(load_user32()),  # [V2.193], [V2.194]: 4c.5d D1
            )
        except BaseException as exc:
            close_noting(helper.close, exc)
            raise

    def hook_timeout_ms(self) -> int | None:
        from steerai.session.monitor import read_hook_timeout_ms  # noqa: PLC0415 - Windows only

        return read_hook_timeout_ms()

    def protect(self, data: bytes) -> bytes:
        from steerai.debug_trace import protect_for_user  # noqa: PLC0415 - DPAPI

        return protect_for_user(data)

    def session_locked(self) -> bool | None:
        from steerai.probes.windows import session_locked  # noqa: PLC0415 - Windows only

        return session_locked()

    def input_desktop(self) -> str:
        from steerai.probes.windows import input_desktop_name  # noqa: PLC0415 - Windows only

        return input_desktop_name()

    def apartment(self) -> str:
        """`CoGetApartmentType` for this thread (APTTYPE: 0 STA, 1 MTA, 2 NA, 3 MAINSTA)."""
        import ctypes  # noqa: PLC0415 - Windows only

        kind, qualifier = ctypes.c_int(-1), ctypes.c_int(0)
        result = ctypes.windll.ole32.CoGetApartmentType(ctypes.byref(kind), ctypes.byref(qualifier))
        if result != 0:
            return "unknown"
        return {0: "STA", 1: "MTA", 2: "NA", 3: "MAINSTA"}.get(kind.value, "unknown")

    def observer(  # Any: the UiaClient
        self, client: Any, clock: Callable[[], float], sleep: Callable[[float], None]
    ) -> Callable[[int], Snapshot]:
        """`WorldModel.observe` with its own defaults (`CAP_S` 1.5 s, packet §2.1)."""
        from steerai.world.model import WorldModel  # noqa: PLC0415 - Windows only

        model = WorldModel(client, clock=clock, sleep=sleep)
        return model.observe

    def facts(self, client: Any) -> FactReader:  # Any: the UiaClient
        return _ComFacts(client)

    def window_placement(self, hwnd: int) -> WindowPlacement:
        from steerai.probes.windows import get_placement  # noqa: PLC0415 - Windows only

        flags, show, normal, min_pos, max_pos = get_placement(hwnd)
        return WindowPlacement(
            flags=flags, show_cmd=show, normal=normal, min_pos=min_pos, max_pos=max_pos
        )

    def set_window_placement(self, hwnd: int, placement: WindowPlacement) -> None:
        from steerai.probes.windows import set_placement  # noqa: PLC0415 - Windows only

        set_placement(
            hwnd,
            flags=placement.flags,
            show_cmd=placement.show_cmd,
            normal=placement.normal,
            min_pos=placement.min_pos,
            max_pos=placement.max_pos,
        )

    def window_rect(self, hwnd: int) -> tuple[int, int, int, int]:
        from steerai.probes.windows import get_window_rect  # noqa: PLC0415 - Windows only

        return get_window_rect(hwnd)

    def set_window_rect(self, hwnd: int, rect: tuple[int, int, int, int]) -> None:
        from steerai.probes.windows import set_window_rect  # noqa: PLC0415 - Windows only

        set_window_rect(hwnd, rect)

    def on_primary_monitor(self, hwnd: int) -> bool:
        from steerai.probes.windows import on_primary_monitor  # noqa: PLC0415 - Windows only

        return on_primary_monitor(hwnd)

    def show_window(self, hwnd: int, command: ShowCommand) -> None:
        import ctypes  # noqa: PLC0415 - Windows only

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        # SW_MINIMIZE 6 (the restore is SetWindowPlacement); ShowWindow's return is the previous
        # visibility, never a failure, so only a dead handle is refused
        if not user32.IsWindow(hwnd):
            raise OSError("not_a_window")
        user32.ShowWindow(hwnd, {"minimize": 6}[command])

    def window_cover(self, hwnd: int) -> CoverFacts:
        from steerai.probes.windows import window_cover  # noqa: PLC0415 - Windows only

        return window_cover(hwnd)

    def process_image(self, pid: int) -> str:
        from steerai.probes.windows import process_name  # noqa: PLC0415 - Windows only

        return process_name(pid)

    def window_identity(self, hwnd: int) -> WindowIdentity | None:
        from steerai.probes.windows import window_identity  # noqa: PLC0415 - Windows only

        facts = window_identity(hwnd)
        if facts is None:
            return None
        pid, started, image = facts["pid"], facts["start"], facts["image"]
        if not (isinstance(pid, int) and isinstance(started, int) and isinstance(image, str)):
            return None  # the process start time or its image could not be read
        if not image:
            return None
        return WindowIdentity(
            pid=pid,
            started=started,
            image=image,
            root=facts["root"] is True,
            visible=facts["visible"] is True,
        )

    def windows(self, pid: int) -> tuple[int, ...]:
        from steerai.probes.windows import list_top_windows  # noqa: PLC0415 - Windows only

        return tuple(sorted(w.hwnd for w in list_top_windows() if w.pid == pid))

    def focused(self, client: Any) -> Callable[[], tuple[tuple[int, ...], bool | None]]:
        return client.focused_facts  # type: ignore[no-any-return]  # UiaClient, rev 3.10 (a)

    def inputs(self, client: Any) -> InputPort:  # Any: the UiaClient
        from steerai.action.physical import LiveInput  # noqa: PLC0415 - Windows only

        return LiveInput(client)

    def window_state(self) -> WindowState:
        from steerai.action.execution import LiveWindows  # noqa: PLC0415 - Windows only

        return LiveWindows()

    def provider(self) -> Call:
        """[V2.40] Q5: v1's planner timeout and one SDK retry; the key comes from the SDK's own
        environment variables, never from this code."""
        import anthropic  # noqa: PLC0415 - the SDK, only when a real task runs

        from steerai.loop2.decide_port import anthropic_call  # noqa: PLC0415
        from steerai.planner.claude_planner import (  # noqa: PLC0415
            DEFAULT_MAX_RETRIES,
            DEFAULT_TIMEOUT_S,
        )

        client = anthropic.Anthropic(timeout=DEFAULT_TIMEOUT_S, max_retries=DEFAULT_MAX_RETRIES)
        return anthropic_call(client)

    def counter(self) -> Counter:
        """[V2.61]: count_tokens with no retry and the count's own timeout: a late count is cut
        by the bound, so a retry could only arrive after the wait has ended."""
        import anthropic  # noqa: PLC0415 - the SDK, only when a real task runs

        from steerai.loop2.decide_port import (  # noqa: PLC0415
            COUNT_TIMEOUT_S,
            anthropic_count,
        )

        return anthropic_count(anthropic.Anthropic(timeout=COUNT_TIMEOUT_S, max_retries=0))

    def goal_provider(self) -> Call:
        """[V2.113] (d): v1's goal matcher client timeout and one retry (`GOAL_TIMEOUT_S`,
        `GOAL_MAX_RETRIES`), the goal call's effort, cap and output format
        (`goal_check_call`); the key comes from the SDK's own environment variables."""
        import anthropic  # noqa: PLC0415 - the SDK, only when a real task runs

        from steerai.loop2.prompt_inputs import (  # noqa: PLC0415
            GOAL_MAX_RETRIES,
            GOAL_TIMEOUT_S,
            goal_check_call,
        )

        client = anthropic.Anthropic(timeout=GOAL_TIMEOUT_S, max_retries=GOAL_MAX_RETRIES)
        return goal_check_call(client)


def windows_step4_reads(  # pragma: no cover - live, Windows only (the windows-marked tests)
    clock: Callable[[], float],
    pause: Callable[[float], None],
    *,
    bound_process: Callable[[], int | None],
    bracket_open: Callable[[], bool | None],
) -> LiveStep4Reads:
    """4c.5d D1: `LiveStep4Reads` over Win32: every key and button by `GetAsyncKeyState`, read
    only while the input desktop is `Default` (the call returns zero, "up", when the current
    desktop is not the active one: Microsoft Learn), the foreground by `GetForegroundWindow`,
    and the raise by v1's rungs (`acquire_foreground`: direct, the tagged nudge,
    AttachThreadInput; never an ALT tap). Built by the go-live PR only."""
    from steerai.action.actionability import process_integrity_level  # noqa: PLC0415
    from steerai.probes.win_input import acquire_foreground, keys_down  # noqa: PLC0415
    from steerai.probes.windows import input_desktop_name  # noqa: PLC0415 - Windows only
    from steerai.session.window_reads import Win32WindowReads, load_user32  # noqa: PLC0415

    reads = Win32WindowReads(load_user32())

    def readable(hwnd: int) -> bool:
        """[V2.210] (1): the foreground process opens for PROCESS_QUERY_LIMITED_INFORMATION, its
        token for TOKEN_QUERY, and its TokenIntegrityLevel RID is at or below Steer's own."""
        pid = reads.process_of(hwnd)
        if pid is None:
            return False
        theirs, ours = process_integrity_level(pid), process_integrity_level(os.getpid())
        return theirs is not None and ours is not None and theirs <= ours

    def keys() -> frozenset[int] | None:
        return scan_when_readable(
            desktop=input_desktop_name, foreground=reads.foreground, readable=readable,
            scan=keys_down,
        )  # fmt: skip

    return LiveStep4Reads(
        keys_down=keys,
        foreground=reads.foreground,
        raise_to_front=acquire_foreground,
        clock=clock,
        pause=pause,
        windows=reads,
        bound_process=bound_process,
        bracket_open=bracket_open,
    )


def _ole32() -> Any:  # pragma: no cover - live, Windows only; Any: the ctypes DLL
    """ole32 with the two calls the loop thread makes typed (argtypes, restype)."""
    import ctypes  # noqa: PLC0415 - Windows only

    ole32 = ctypes.windll.ole32
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    ole32.CoInitializeEx.restype = ctypes.c_long
    ole32.CoUninitialize.argtypes = []
    ole32.CoUninitialize.restype = None
    return ole32


class _ComFacts:  # pragma: no cover - live, Windows only
    """`UiaClient` as a `FactReader` whose COM failures are all OSError, so `read_observed`
    reads them as not read (as the shadow probe's reader does)."""

    def __init__(self, client: Any) -> None:  # Any: the UiaClient
        self._client = client

    def document_url_in(self, snapshot: Snapshot, document_id: int) -> Any:  # Any: DocumentUrl
        return _com(lambda: self._client.document_url_in(snapshot, document_id))

    def address_bar(self, hwnd: int) -> str | None:
        return _com(lambda: self._client.address_bar(hwnd))  # type: ignore[no-any-return]

    def focused_runtime_id(self) -> tuple[int, ...]:
        return _com(self._client.focused_runtime_id)  # type: ignore[no-any-return]

    def page_facts(self, hwnd: int) -> Any:  # Any: PageFacts
        return _com(lambda: self._client.page_facts(hwnd))


def _com(read: Callable[[], Any]) -> Any:  # pragma: no cover - live; Any: the read's value
    from _ctypes import COMError  # noqa: PLC0415 - CPython on Windows

    try:
        return read()
    except COMError as exc:
        raise OSError("uia read failed") from exc
