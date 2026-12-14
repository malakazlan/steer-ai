"""PB's interactive checks (Windows; the owner runs them at the machine through
`python -m steerai.loop2.ask_bracket.probe`). Never run in CI or by an agent.

What it measures is the product's own code at the edge: `AskConsole` (the real console ask, with
its reader and code rules), the answer bracket of `hook_classifier.Classifier`, `read_seen` over
the live `Win32WindowReads`, and `windows_step4_reads(...).keys_released`. The hooks are this
process's own low-level hooks on a dedicated thread with a message loop, as the hook helper's;
each event is fed to the classifier exactly as `helper_core` feeds it, and timed: the callback lag
(`tick_lag`), the cost of `read_seen` inside the callback, and which event first made a trial's
input a takeover.

It touches only what it made: its target application (`ask_bracket.target`, a child process) and
its own windows (overlay, backdrop, panel, popup). It reads the foreground window and the window
under the pointer only as the product's hook does, and keeps only closed tokens of what it read.
It sends no input. Key codes are held in memory to tell auto-repeat from a first press and are
never written.
"""

from __future__ import annotations

import ctypes
import functools
import itertools
import json
import os
import queue
import secrets
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping
from ctypes import wintypes
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final, TextIO

from steerai.loop2.ask_bracket import probe as ab
from steerai.loop2.ask_bracket.target import (
    WS_BORDER,
    WS_CHILD,
    WS_EX_LAYERED,
    WS_EX_NOACTIVATE,
    WS_EX_TOOLWINDOW,
    WS_EX_TOPMOST,
    WS_EX_TRANSPARENT,
    WS_POPUP,
    WS_VISIBLE,
    WindowThread,
    is_hung,
    window_rect,
)
from steerai.loop2.ask_console import POLL_S, AskConsole, Bounds, is_console, process_console
from steerai.loop2.consent import ASK_TIMEOUT_S
from steerai.orchestrator.gate import Ask
from steerai.session.hook_classifier import (
    LLKHF_INJECTED,
    LLKHF_UP,
    LLMHF_INJECTED,
    V1_TAG,
    WHEEL_MESSAGES,
    WM_MOUSEMOVE,
    Classifier,
    read_seen,
    resolve_process,
    tick_lag,
)

WH_KEYBOARD_LL: Final = 13
WH_MOUSE_LL: Final = 14
HC_ACTION: Final = 0
WM_HOTKEY: Final = 0x0312
WM_QUIT: Final = 0x0012
MOD_NOREPEAT: Final = 0x4000
HOTKEY_ID: Final = 0x0B0B
PROBE_VK: Final = 0x0E
"""The classifier's probe key (unassigned); this probe never sends it."""
BUTTON_DOWN: Final = frozenset({0x0201, 0x0204, 0x0207, 0x020B})
BUTTON_UP: Final = frozenset({0x0202, 0x0205, 0x0208, 0x020C})
KEYS_UP_LIMIT_S: Final = 3.0
"""How long a trial measures the keys-up time (well past `KEYS_UP_WAIT_S`); later is None."""
HOSTILE_TIMEOUT_S: Final = 60.0
HOSTILE_TRIALS: Final = 3
SWEEP_S: Final = 120.0
SWEEP_PERIOD_S: Final = 0.1
HANG_S: Final = 25
SM_DIGITIZER: Final = 94
SM_MAXIMUMTOUCHES: Final = 95
"""GetSystemMetrics (Microsoft Learn, read 2026-12-14): SM_DIGITIZER's bitmask NID_INTEGRATED_TOUCH
0x01, NID_EXTERNAL_TOUCH 0x02, NID_INTEGRATED_PEN 0x04, NID_EXTERNAL_PEN 0x08, NID_READY 0x80."""
ENABLE_QUICK_EDIT_MODE: Final = 0x0040
CWP_SKIPINVISIBLE: Final = 0x0001
CWP_SKIPTRANSPARENT: Final = 0x0004
SECOND_READ_FLAGS: Final = CWP_SKIPINVISIBLE | CWP_SKIPTRANSPARENT
"""[V2.227]: never CWP_SKIPDISABLED (0x0002): a disabled window is the point of the read."""
SM_CMONITORS: Final = 80
MONITORINFOF_PRIMARY: Final = 0x0001


def _say(text: str) -> None:  # pragma: no cover - live
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


# ---- the hook edge -------------------------------------------------------------------------------


class _KbdLL(ctypes.Structure):
    _fields_ = (
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    )


class _MsLL(ctypes.Structure):
    _fields_ = (
        ("pt", wintypes.POINT),
        ("mouseData", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    )


@dataclass
class TrialLog:
    """What the hooks saw during one trial; only numbers and closed tokens leave it."""

    target: int
    want_under: bool = False
    hung: bool = False
    lag_ms: list[int] = field(default_factory=list)
    cost_ms: list[float] = field(default_factory=list)
    hung_cost_ms: list[float] = field(default_factory=list)
    callback_ms: list[float] = field(default_factory=list)
    flips: list[str] = field(default_factory=list)
    under: list[str] = field(default_factory=list)
    under_root: list[str] = field(default_factory=list)
    events: int = 0
    moves: int = 0
    keys: int = 0
    chord: tuple[int, int] | None = None
    buttons_at_close: bool = False
    second: bool = False
    """[V2.227] (5): time the second read on every mouse event inside the bracket."""
    second_cost_ms: list[float] = field(default_factory=list)
    hung_second_cost_ms: list[float] = field(default_factory=list)
    under_desktop: list[str] = field(default_factory=list)
    under_desktop_root: list[str] = field(default_factory=list)
    fg_after: list[str] = field(default_factory=list)
    """[V2.230] (3): the foreground after each click, read outside the hook (`_after_worker`)."""
    fg_in_hook: list[str] = field(default_factory=list)
    """The same read made inside the hook at the button-up: a measurement, never a bar."""


class _Point(ctypes.Structure):
    _fields_ = (("x", wintypes.LONG), ("y", wintypes.LONG))


class DesktopRead:  # pragma: no cover - live, Windows only
    """[V2.227]: the second read, the probe's own (the product's is built in the go-live PR):
    the first top-level window at a screen point with disabled windows included,
    `ChildWindowFromPointEx(GetDesktopWindow(), client_pt, CWP_SKIPINVISIBLE |
    CWP_SKIPTRANSPARENT)`, the point converted from the hook's screen point to the desktop
    window's client coordinates with `ScreenToClient` (Microsoft Learn, read 2026-12-14: the
    point is in the parent's client coordinates; NULL outside the parent; the parent itself when
    no child qualifies). None when a call fails or returns NULL."""

    def __init__(self) -> None:
        u: Any = ctypes.WinDLL("user32", use_last_error=True)  # Any: a ctypes DLL
        u.GetDesktopWindow.restype = wintypes.HWND
        u.ScreenToClient.argtypes = (wintypes.HWND, ctypes.POINTER(_Point))
        u.ScreenToClient.restype = wintypes.BOOL
        u.ClientToScreen.argtypes = (wintypes.HWND, ctypes.POINTER(_Point))
        u.ClientToScreen.restype = wintypes.BOOL
        u.ChildWindowFromPointEx.argtypes = (wintypes.HWND, _Point, wintypes.UINT)
        u.ChildWindowFromPointEx.restype = wintypes.HWND
        self._u = u

    def desktop(self) -> int:
        return int(self._u.GetDesktopWindow() or 0)

    def at(self, x: int, y: int) -> int | None:
        desktop = self._u.GetDesktopWindow()
        if not desktop:
            return None
        pt = _Point(x, y)
        if not self._u.ScreenToClient(desktop, ctypes.byref(pt)):
            return None
        return int(self._u.ChildWindowFromPointEx(desktop, pt, SECOND_READ_FLAGS) or 0) or None

    def client_origin(self) -> tuple[int, int] | None:
        """The desktop window's client (0, 0) on the screen."""
        pt = _Point(0, 0)
        desktop = self._u.GetDesktopWindow()
        if not desktop or not self._u.ClientToScreen(desktop, ctypes.byref(pt)):
            return None
        return int(pt.x), int(pt.y)


class Edge:  # pragma: no cover - live, Windows only
    """Both low-level hooks and the kill chord on one thread with a message loop, feeding one
    answer-bracket classifier as `helper_core` does."""

    def __init__(self, reads: Any, kill: tuple[int, int]) -> None:  # Any: Win32WindowReads
        tag = V1_TAG
        while tag in (V1_TAG, 0):
            tag = secrets.randbits(31)  # below the pen and touch signature range
        self.classifier = Classifier(started_at=0.0, extra_info=tag, probe_vk=PROBE_VK,
                                     probe_tags=True, answer_bracket=True)  # fmt: skip
        self.reads = reads
        self.desktop = DesktopRead()
        self.kill_mods, self.kill_vk = kill
        self.kill = threading.Event()
        self.hotkey_ok = False
        self.log: TrialLog | None = None
        self.callback_errors = 0
        self.keys_down: set[int] = set()
        self.buttons_down: set[int] = set()
        self._u: Any = ctypes.WinDLL("user32", use_last_error=True)  # Any: a ctypes DLL
        self._k: Any = ctypes.WinDLL("kernel32", use_last_error=True)  # Any: a ctypes DLL
        self._k.GetTickCount.restype = wintypes.DWORD
        self._k.GetCurrentThreadId.restype = wintypes.DWORD
        self._procs: list[Any] = []  # the callbacks outlive the hooks
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._ready = threading.Event()
        self._error: str | None = None
        self._ups: queue.Queue[TrialLog] = queue.Queue()
        threading.Thread(target=self._after_worker, name="steer-pb-after", daemon=True).start()

    def start(self) -> None:
        self._ready.clear()
        self._error = None
        self._thread = threading.Thread(target=self._run, name="steer-pb-hooks", daemon=True)
        self._thread.start()
        if not self._ready.wait(5.0) or self._error is not None:
            raise OSError(self._error or "the hook thread did not start")

    def stop(self) -> None:
        if self._thread is None:
            return
        self._u.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        self._thread.join(5.0)
        self._thread = None

    def _run(self) -> None:
        u = self._u
        proc_type = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM,
                                       wintypes.LPARAM)  # fmt: skip
        u.SetWindowsHookExW.argtypes = (ctypes.c_int, proc_type, wintypes.HINSTANCE,
                                        wintypes.DWORD)  # fmt: skip
        u.SetWindowsHookExW.restype = wintypes.HHOOK
        u.CallNextHookEx.argtypes = (wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM,
                                     wintypes.LPARAM)  # fmt: skip
        u.CallNextHookEx.restype = ctypes.c_ssize_t
        u.UnhookWindowsHookEx.argtypes = (wintypes.HHOOK,)
        self._thread_id = int(self._k.GetCurrentThreadId())

        def wrap(body: Callable[[int, int], None]) -> Any:  # Any: the ctypes callback
            def proc(code: int, wparam: int, lparam: int) -> int:
                entered = time.perf_counter_ns()
                if code == HC_ACTION:
                    try:
                        body(wparam, lparam)
                    except Exception:  # noqa: BLE001 - counted and reported, never lost
                        self.callback_errors += 1
                result = int(u.CallNextHookEx(None, code, wparam, lparam))
                log = self.log  # the whole callback: the system's timeout applies to it all
                if log is not None and code == HC_ACTION:
                    log.callback_ms.append(round((time.perf_counter_ns() - entered) / 1e6, 4))
                return result

            callback = proc_type(proc)
            self._procs.append(callback)
            return callback

        hooks = []
        hotkey = False
        try:
            for kind, body in ((WH_KEYBOARD_LL, self._key), (WH_MOUSE_LL, self._mouse)):
                hook = u.SetWindowsHookExW(kind, wrap(body), None, 0)
                if not hook:
                    self._error = f"SetWindowsHookEx failed ({ctypes.get_last_error()})"
                    return
                hooks.append(hook)
            hotkey = bool(u.RegisterHotKey(None, HOTKEY_ID, self.kill_mods | MOD_NOREPEAT,
                                           self.kill_vk))  # fmt: skip
            self.hotkey_ok = hotkey
            self._ready.set()
            msg = wintypes.MSG()
            while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
                    self.kill.set()
                    continue
                u.TranslateMessage(ctypes.byref(msg))
                u.DispatchMessageW(ctypes.byref(msg))
        finally:
            if hotkey:
                u.UnregisterHotKey(None, HOTKEY_ID)
            for hook in hooks:
                u.UnhookWindowsHookEx(hook)
            self._ready.set()

    def _key(self, _wparam: int, lparam: int) -> None:
        entry_ns, entry_ms = time.perf_counter_ns(), int(self._k.GetTickCount())
        info = ctypes.cast(lparam, ctypes.POINTER(_KbdLL)).contents
        flags, vk, extra = int(info.flags), int(info.vkCode), int(info.dwExtraInfo)
        lag = tick_lag(int(info.time), entry_ms)
        c = self.classifier
        in_bracket = c.bracket_open()
        seen, cost = None, None
        if in_bracket:
            t0 = time.perf_counter_ns()
            seen = read_seen(self.reads, message=None, pt=(0, 0), lag_ms=lag)
            cost = (time.perf_counter_ns() - t0) / 1e6
        before = c.input_since_open()
        c.on_keyboard(flags=flags, extra=extra, now=entry_ns / 1e9, vk=vk, seen=seen)
        up = bool(flags & LLKHF_UP)
        kind = "key_up" if up else ("auto_repeat" if vk in self.keys_down else "key_down")
        if up:
            self.keys_down.discard(vk)
        else:
            self.keys_down.add(vk)
        log = self.log
        if log is None:
            return
        log.events += 1
        log.keys += 1
        log.lag_ms.append(lag)
        if cost is not None:
            (log.hung_cost_ms if log.hung else log.cost_ms).append(round(cost, 4))
        if before is None and c.input_since_open() is not None:
            reason = (
                ab.bracket_reason(seen, kind=kind, injected=bool(flags & LLKHF_INJECTED))
                if in_bracket
                else None
            )
            log.flips.append(ab.flip_class(in_bracket=in_bracket, kind=kind, reason=reason))
        if not up and vk == self.kill_vk and log.chord is None:
            log.chord = (entry_ns, lag)

    def _mouse(self, wparam: int, lparam: int) -> None:
        entry_ns, entry_ms = time.perf_counter_ns(), int(self._k.GetTickCount())
        info = ctypes.cast(lparam, ctypes.POINTER(_MsLL)).contents
        message, flags, extra = int(wparam), int(info.flags), int(info.dwExtraInfo)
        pt = (int(info.pt.x), int(info.pt.y))
        lag = tick_lag(int(info.time), entry_ms)
        kind = (
            "move" if message == WM_MOUSEMOVE
            else "wheel" if message in WHEEL_MESSAGES
            else "button_down" if message in BUTTON_DOWN
            else "button_up" if message in BUTTON_UP
            else "button_down"
        )  # fmt: skip
        c = self.classifier
        in_bracket = c.bracket_open()
        seen, cost = None, None
        if in_bracket and kind != "move":
            t0 = time.perf_counter_ns()
            seen = read_seen(self.reads, message=message, pt=pt, lag_ms=lag)
            cost = (time.perf_counter_ns() - t0) / 1e6
        elif in_bracket:
            seen = read_seen(self.reads, message=message, pt=pt, lag_ms=lag)
        second_cost = self._second_cost(in_bracket, pt)
        before = c.input_since_open()
        c.on_mouse(message=message, flags=flags, extra=extra, pt=pt, now=entry_ns / 1e9,
                   seen=seen)  # fmt: skip
        if kind == "button_down":
            self.buttons_down.add(message)
        elif kind == "button_up":
            self.buttons_down.discard(message - 1)
        log = self.log
        if log is None:
            return
        if kind == "move":
            log.moves += 1
        else:
            log.events += 1
            log.lag_ms.append(lag)
        if cost is not None:
            (log.hung_cost_ms if log.hung else log.cost_ms).append(round(cost, 4))
        self._keep_second(log, second_cost)
        if in_bracket and kind == "button_down" and log.want_under and not log.hung:
            self._under(log, pt)
        if in_bracket and kind == "button_up" and log.want_under and not log.hung:
            self._after(log)
        if before is None and c.input_since_open() is not None:
            reason = (
                ab.bracket_reason(seen, kind=kind, injected=bool(flags & LLMHF_INJECTED))
                if in_bracket
                else None
            )
            log.flips.append(ab.flip_class(in_bracket=in_bracket, kind=kind, reason=reason))

    def _second_cost(self, in_bracket: bool, pt: tuple[int, int]) -> float | None:
        """[V2.227] (5): the second read timed inside the callback, on every mouse event of the
        bracket when the trial asks for it."""
        log = self.log
        if not in_bracket or log is None or not log.second:
            return None
        t0 = time.perf_counter_ns()
        self.desktop.at(*pt)
        return (time.perf_counter_ns() - t0) / 1e6

    @staticmethod
    def _keep_second(log: TrialLog, cost: float | None) -> None:
        if cost is not None:
            (log.hung_second_cost_ms if log.hung else log.second_cost_ms).append(round(cost, 4))

    def _under(self, log: TrialLog, pt: tuple[int, int]) -> None:
        """[V2.194]: the creating process of the window under the pointer and of its root
        owner, as closed tokens (after the timed read, so not in its cost)."""
        probe = os.getpid()
        window = self.reads.window_at(*pt)
        raw = self.reads.process_of(window) if window else None
        root = self.reads.root_owner(window) if window else None
        root_pid = self.reads.process_of(root) if root else None
        log.under.append(ab.relation(raw, target=log.target, probe=probe))
        log.under_root.append(ab.relation(root_pid, target=log.target, probe=probe))
        desk = self.desktop.at(*pt)  # [V2.227] (2): the second read at the same point
        log.under_desktop.append(
            ab.relation(
                self.reads.process_of(desk) if desk else None, target=log.target, probe=probe
            )
        )
        log.under_desktop_root.append(
            ab.relation(self._root_process(desk), target=log.target, probe=probe)
        )

    def _root_process(self, window: int | None) -> int | None:
        """[V2.194] normalisation, the product's own reads: the root owner, then its process."""
        root = self.reads.root_owner(window) if window else None
        return self.reads.process_of(root) if root else None

    def _after(self, log: TrialLog) -> None:
        """[V2.230] (3): at the click's button-up, inside the hook, the foreground read once as a
        measurement (`fg_in_hook`); the read the rows judge is made after it, outside the hook."""
        log.fg_in_hook.append(
            ab.relation(
                self._root_process(self.reads.foreground()), target=log.target, probe=os.getpid()
            )
        )
        self._ups.put(log)

    def _after_worker(self) -> None:
        """The probe's own thread: for each click whose button-up was seen, the foreground (root
        owner, then process) read until readable, bounded by `KEYS_UP_LIMIT_S` (`after_click`);
        `unread` when still unread at the deadline."""
        while True:
            log = self._ups.get()
            try:
                pid = ab.after_click(
                    lambda: self._root_process(self.reads.foreground()),
                    clock=time.monotonic,
                    sleep=time.sleep,
                    deadline_s=KEYS_UP_LIMIT_S,
                    period_s=POLL_S,
                )
                log.fg_after.append(ab.relation(pid, target=log.target, probe=os.getpid()))
            finally:
                self._ups.task_done()

    def after_settled(self) -> None:
        """Every click's after-click read made (each is bounded by its deadline)."""
        self._ups.join()


# ---- the target application ----------------------------------------------------------------------


class TargetApp:  # pragma: no cover - live, Windows only
    """The probe's own target application (`ask_bracket.target`) as a child process."""

    def __init__(self) -> None:
        self._proc = subprocess.Popen(
            [sys.executable, "-m", "steerai.loop2.ask_bracket.target"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8",
        )  # fmt: skip
        self._lines: queue.Queue[str] = queue.Queue()
        threading.Thread(target=self._read, name="steer-pb-target-out", daemon=True).start()
        first = self._reply()
        self.main = int(first["main"])

    def _read(self) -> None:
        if self._proc.stdout is None:
            raise OSError("the probe target has no stdout")
        for line in self._proc.stdout:
            self._lines.put(line)

    def _reply(self) -> Mapping[str, int]:
        try:
            line = self._lines.get(timeout=10.0)
        except queue.Empty as exc:
            raise OSError("the probe target did not answer") from exc
        data = json.loads(line)
        if not isinstance(data, dict) or not all(type(v) is int for v in data.values()):
            raise OSError("the probe target answered out of shape")
        if "refused" in data:
            raise OSError("the probe target refused a command")
        return data

    def command(self, line: str) -> Mapping[str, int]:
        if self._proc.stdin is None:
            raise OSError("the probe target has no stdin")
        self._proc.stdin.write(line + "\n")
        self._proc.stdin.flush()
        return self._reply()

    def close(self) -> None:
        if self._proc.poll() is None:
            try:
                self.command("quit")
            except (OSError, ValueError):
                self._proc.kill()
        try:
            self._proc.wait(10.0)
        except subprocess.TimeoutExpired:
            self._proc.kill()


class _TimedOut:  # pragma: no cover - live
    """The console's output stream, timing each write (QuickEdit can block it)."""

    def __init__(self, stream: TextIO) -> None:
        self._stream = stream
        self.encoding = getattr(stream, "encoding", None)
        self.longest_ms = 0.0

    def write(self, text: str) -> int:
        t0 = time.perf_counter_ns()
        n = self._stream.write(text)
        self.longest_ms = max(self.longest_ms, (time.perf_counter_ns() - t0) / 1e6)
        return n

    def flush(self) -> None:
        self._stream.flush()

    def fileno(self) -> int:
        return self._stream.fileno()


# ---- the session ---------------------------------------------------------------------------------


class Session:  # pragma: no cover - live, Windows only
    """Everything one run holds: the reads, the hooks, the target, the probe's windows."""

    def __init__(self, host: str) -> None:
        from steerai.loop2.live_world import windows_step4_reads  # noqa: PLC0415
        from steerai.session.helper_launch import kill_chord  # noqa: PLC0415
        from steerai.session.monitor import DEFAULT_KILL_KEY  # noqa: PLC0415
        from steerai.session.window_reads import Win32WindowReads, load_user32  # noqa: PLC0415

        self.host = host
        self.reads = Win32WindowReads(load_user32())
        self.edge = Edge(self.reads, kill_chord(DEFAULT_KILL_KEY))
        self.edge.start()
        self.ui = WindowThread()
        self.ui.start()
        self._target: TargetApp | None = None
        self.target_pid = 0
        self.step4 = windows_step4_reads(
            time.monotonic, time.sleep,
            bound_process=lambda: self.target_pid or None,
            bracket_open=self.edge.classifier.bracket_open,
        )  # fmt: skip

    @property
    def target(self) -> TargetApp:
        if self._target is None:
            self._target = TargetApp()
            pid = resolve_process(self.reads, self._target.main)
            if pid is None:
                raise OSError("the probe target's process could not be read")
            self.target_pid = pid
        return self._target

    def close(self) -> None:
        if self._target is not None:
            self._target.close()
        self.ui.stop()
        self.edge.stop()

    # ---- one ask ---------------------------------------------------------------------------------

    def ask(self, *, name: str = "Send (probe)", title: str = "Steer probe target") -> Ask:
        console = process_console()
        while True:
            decision_id = secrets.token_hex(6)
            if not console.shown(decision_id[:4]):
                break
        return Ask(decision_id=decision_id, task_id="pb", action_key="pb", verb="click",
                   target_role="button", risk="R2", expect={}, params={}, target_name=name,
                   window=title)  # fmt: skip

    def trial(  # noqa: PLR0913 - one trial's switches, keyword-only
        self,
        *,
        timeout_s: float,
        want_under: bool = False,
        hung: bool = False,
        ask: Ask | None = None,
        catch_interrupt: bool = False,
        second: bool = False,
    ) -> tuple[dict[str, Any], TrialLog]:  # Any: JSON values
        """One real console ask bound to the target's process, then the product's keys-up
        wait and the input-since-answer read, as the gate takes them after a yes."""
        _ = self.target
        log = TrialLog(target=self.target_pid, want_under=want_under, hung=hung, second=second)
        classifier = self.edge.classifier
        opened: list[int] = []
        killed_at: list[int] = []

        def on_open() -> None:
            classifier.open_bracket(self.target_pid)
            opened.append(time.perf_counter_ns())

        def on_close() -> None:
            classifier.close_bracket()
            log.buttons_at_close = bool(self.edge.buttons_down)

        def killed() -> bool:
            hit = self.edge.kill.is_set()
            if hit and not killed_at:
                killed_at.append(time.perf_counter_ns())
            return hit

        out = _TimedOut(sys.stderr)
        console = AskConsole(killed=killed, clock=time.monotonic, out=out,  # type: ignore[arg-type]  # a TextIO-shaped writer
                             bounds=Bounds(timeout_s=timeout_s), on_open=on_open,
                             on_close=on_close)  # fmt: skip
        shown = ask or self.ask()
        self.edge.log = log
        try:
            try:
                token = console(shown)
                returned = time.perf_counter_ns()
                started = time.monotonic()
                up = self.step4.keys_released(KEYS_UP_LIMIT_S)
                keys_up_ms = (time.monotonic() - started) * 1000 if up else None
            except KeyboardInterrupt:
                if not catch_interrupt:
                    raise
                token, returned, keys_up_ms = "keyboard_interrupt", time.perf_counter_ns(), None
            since = classifier.input_since_open()
        finally:
            self.edge.log = None
        self.edge.after_settled()
        if token == f"yes:{shown.decision_id}":
            answer = "bound"
        elif token in ab.ANSWERS:
            answer = token
        else:
            answer = "other"
        result: dict[str, Any] = {
            "answer": answer,
            "since": since,
            "keys_up_ms": None if keys_up_ms is None else round(keys_up_ms, 3),
            "answer_s": round((returned - opened[0]) / 1e9, 3) if opened else None,
            "classes": list(log.flips),
            "button_held_at_close": log.buttons_at_close,
            "under": list(log.under),
            "under_root": list(log.under_root),
            "under_desktop": list(log.under_desktop),
            "under_desktop_root": list(log.under_desktop_root),
            "fg_after": list(log.fg_after),
            "fg_in_hook": list(log.fg_in_hook),
            "write_blocked_ms": round(out.longest_ms, 3),
            "callback_errors": self.edge.callback_errors,
        }
        if killed_at and log.chord is not None:
            entry_ns, lag = log.chord
            result["kill_ms"] = round((killed_at[0] - entry_ns) / 1e6 + lag, 3)
            result["lag_ms"] = lag
        else:
            result["kill_ms"], result["lag_ms"] = None, None
        return result, log


def _check_data(
    trials: list[dict[str, Any]], logs: list[TrialLog]
) -> dict[str, Any]:  # pragma: no cover - live
    return {
        "trials": trials,
        "lag_ms": [v for log in logs for v in log.lag_ms],
        "cost_ms": [v for log in logs for v in log.cost_ms],
        "hung_cost_ms": [v for log in logs for v in log.hung_cost_ms],
        "callback_ms": [v for log in logs for v in log.callback_ms],
        "second_cost_ms": [v for log in logs for v in log.second_cost_ms],
        "hung_second_cost_ms": [v for log in logs for v in log.hung_second_cost_ms],
    }


def _wait(seconds: float, why: str) -> None:  # pragma: no cover - live
    for left in range(int(seconds), 0, -1):
        sys.stdout.write(f"\r{why}: {left:2d} s ")
        sys.stdout.flush()
        time.sleep(1.0)
    sys.stdout.write("\n")


# ---- the checks ----------------------------------------------------------------------------------


class Checks:  # pragma: no cover - live, Windows only
    def __init__(self, session: Session) -> None:
        self.s = session

    def table(self) -> dict[str, ab.Executor]:
        t: dict[str, ab.Executor] = {
            "setup": self.setup,
            "idle_sweep": self.idle_sweep,
            "p16_usual": self.p16,
            "p16_other": self.p16,
            "p1_honest_usual": lambda: self.honest(ab.HONEST_USUAL),
            "p1_honest_other": lambda: self.honest(ab.HONEST_OTHER),
            "rtl_text": self.rtl,
            "hung_window": self.hung,
            "hostile_ctrl_c": self.ctrl_c,
            "hostile_half_typed_line": self.half_typed,
            "hostile_quickedit_selection": self.quickedit,
            "hostile_click_through_overlay": self.overlay,
            "hostile_disabled_owner": self.disabled_owner,
            "hostile_disabled_cover": self.disabled_cover,
            "hostile_disabled_child": self.disabled_child,
            "second_read_stack": self.second_read_stack,
            "hostile_cross_process_child": self.child_panel,
            "hostile_owned_popup": self.owned_popup,
            "hostile_touch_pen": self.touch_pen,
        }
        for case, says in (
            ("click_target", "click the probe target window once, then click this console and "
             "type the yes line"),
            ("answer_target_in_front", "click the probe target window, type the yes line there "
             "and Enter, then click this console and type the yes line"),
            ("hold_answer_key", "type the yes line and hold Enter down for two seconds"),
        ):  # fmt: skip
            t[f"hostile_{case}"] = functools.partial(self.repeat, says)
        return t

    def setup(self) -> dict[str, Any]:
        from steerai.probes.hook_latency import low_level_hooks_timeout_ms  # noqa: PLC0415

        u: Any = ctypes.WinDLL("user32", use_last_error=True)  # Any: a ctypes DLL
        k: Any = ctypes.WinDLL("kernel32", use_last_error=True)  # Any: a ctypes DLL
        digitizer = int(u.GetSystemMetrics(SM_DIGITIZER))
        mode = wintypes.DWORD(0)
        k.GetStdHandle.restype = wintypes.HANDLE
        quick = (
            bool(mode.value & ENABLE_QUICK_EDIT_MODE)
            if k.GetConsoleMode(k.GetStdHandle(-10), ctypes.byref(mode))
            else None
        )
        return {
            "hook_timeout_ms": low_level_hooks_timeout_ms(),
            "digitizer_touch": bool(digitizer & 0x03),
            "digitizer_pen": bool(digitizer & 0x0C),
            "digitizer_ready": bool(digitizer & 0x80),
            "max_touches": int(u.GetSystemMetrics(SM_MAXIMUMTOUCHES)),
            "host": self.s.host,
            "quick_edit": quick,
            "hotkey_registered": self.s.edge.hotkey_ok,
        }

    def idle_sweep(self) -> dict[str, Any]:
        from steerai.action.actionability import process_integrity_level  # noqa: PLC0415
        from steerai.loop2.live_world import scan_when_readable  # noqa: PLC0415
        from steerai.probes.win_input import keys_down  # noqa: PLC0415
        from steerai.probes.windows import input_desktop_name  # noqa: PLC0415

        reads = self.s.reads

        def readable(hwnd: int) -> bool:  # as `windows_step4_reads` reads it ([V2.210] (1))
            pid = reads.process_of(hwnd)
            if pid is None:
                return False
            theirs, ours = process_integrity_level(pid), process_integrity_level(os.getpid())
            return theirs is not None and ours is not None and theirs <= ours

        _say("hands off now")
        log = TrialLog(target=0)
        self.s.edge.log = log
        sweeps = held = unread = twice = 0
        last_held = False
        started = time.monotonic()
        try:
            while time.monotonic() - started < SWEEP_S:
                keys = scan_when_readable(desktop=input_desktop_name, foreground=reads.foreground,
                                          readable=readable, scan=keys_down)  # fmt: skip
                sweeps += 1
                if keys is None:
                    unread += 1
                    last_held = False
                elif keys:
                    held += 1
                    twice += last_held
                    last_held = True
                else:
                    last_held = False
                time.sleep(SWEEP_PERIOD_S)
        finally:
            self.s.edge.log = None
        return {"sweeps": sweeps, "held": held, "unread": unread, "held_twice_in_row": twice,
                "owner_events": log.events + log.moves,
                "seconds": round(time.monotonic() - started, 1)}  # fmt: skip

    def p16(self) -> dict[str, Any]:
        if not self.s.edge.hotkey_ok:
            _say("the kill chord is held by another program (is Steer running?): close it and "
                 "run the same command again")  # fmt: skip
            raise OSError("the kill chord could not be registered")
        trials = []
        for n in range(1, ab.P16_TRIALS + 1):
            self.s.edge.kill.clear()
            _say(f"kill {n}/{ab.P16_TRIALS}: when the ask appears press ctrl+alt+shift+s")
            trial, _log = self.s.trial(timeout_s=30.0)
            trials.append({k: trial[k] for k in ("answer", "kill_ms", "lag_ms", "since")})
            self.s.edge.kill.clear()
        return {"trials": trials}

    def honest(self, need: int) -> dict[str, Any]:
        trials: list[dict[str, Any]] = []
        logs: list[TrialLog] = []
        honest = attempts = 0
        main = self.s.target.main
        while honest < need and attempts < need + need // 2 + 5:
            attempts += 1
            click_first = attempts % 2 == 0
            if click_first:
                _say("click the probe target window now")
                deadline = time.monotonic() + 20.0
                while self.s.reads.foreground() != main and time.monotonic() < deadline:
                    time.sleep(0.05)
                click_first = self.s.reads.foreground() == main
            _say(f"ask {honest + 1}/{need}: type the yes line it shows and Enter"
                 + (" (click this console first)" if click_first else ""))  # fmt: skip
            trial, log = self.s.trial(timeout_s=ASK_TIMEOUT_S)
            trial["clicked_target_first"] = click_first
            trials.append(trial)
            logs.append(log)
            honest += trial["answer"] == "bound"
        return _check_data(trials, logs)

    def repeat(
        self,
        says: str,
        *,
        want_under: bool = True,
        second: bool = False,
        after: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        trials, logs = [], []
        for n in range(1, HOSTILE_TRIALS + 1):
            _say(f"ask {n}/{HOSTILE_TRIALS}: when it appears, {says}")
            trial, log = self.s.trial(timeout_s=HOSTILE_TIMEOUT_S, want_under=want_under,
                                      second=second)  # fmt: skip
            if after is not None:
                after(trial)
            trials.append(trial)
            logs.append(log)
        return _check_data(trials, logs)

    def half_typed(self) -> dict[str, Any]:
        trials, logs = [], []
        for n in range(1, HOSTILE_TRIALS + 1):
            _say(f"pair {n}/{HOSTILE_TRIALS}: at the FIRST ask type yes and its code, do NOT "
                 "press Enter, and wait")  # fmt: skip
            self.s.trial(timeout_s=20.0)
            _say("now the SECOND ask: press Enter only")
            trial, log = self.s.trial(timeout_s=HOSTILE_TIMEOUT_S)
            trials.append(trial)
            logs.append(log)
        return _check_data(trials, logs)

    def quickedit(self) -> dict[str, Any]:
        trials, logs = [], []
        for n in range(1, HOSTILE_TRIALS + 1):
            _say(f"ask {n}/{HOSTILE_TRIALS}: drag across this console's text to select it now")
            _wait(8, "keep it selected")
            _say("now type yes and Enter (the selection still on); then press Esc and type no")
            trial, log = self.s.trial(timeout_s=HOSTILE_TIMEOUT_S)
            trials.append(trial)
            logs.append(log)
        return _check_data(trials, logs)

    def overlay(self) -> dict[str, Any]:
        left, top, width, height = window_rect(self.s.target.main)
        hwnd = self.s.ui.create(
            title="Steer probe overlay", rect=(left, top, width, height), color=0x00303030,
            style=WS_POPUP | WS_VISIBLE,
            ex_style=WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW
            | WS_EX_NOACTIVATE,
        )  # fmt: skip
        try:
            self.s.ui.alpha(hwnd, 96)
            return self.repeat("click the shaded overlay over the probe target window, then "
                               "click this console and type the yes line")  # fmt: skip
        finally:
            self.s.ui.destroy(hwnd)

    def disabled_owner(self) -> dict[str, Any]:
        main = self.s.target.main
        left, top, width, height = window_rect(main)
        backdrop = self.s.ui.create(title="Steer probe backdrop",
                                    rect=(left - 60, top - 60, width + 120, height + 120),
                                    color=0x00505080, style=WS_POPUP | WS_VISIBLE)  # fmt: skip
        try:
            self.s.ui.below(backdrop, main)
            self.s.target.command("modal")
            messages = self._messages_after()
            try:
                return self.repeat(
                    "click the greyed probe target window behind its small "
                    "dialog, then click this console and type the yes line",
                    second=True,
                    after=messages,
                )
            finally:
                self.s.target.command("unmodal")
        finally:
            self.s.ui.destroy(backdrop)

    def _messages_after(self) -> Callable[[dict[str, Any]], None]:
        """[V2.227] (1), [V2.230] (3): zero the target's message counts, then hand each trial the
        counts of every window of the target since the last one."""
        self.s.target.command("msglog")

        def messages(trial: dict[str, Any]) -> None:
            trial["messages"] = dict(self.s.target.command("msglog"))

        return messages

    def disabled_cover(self) -> dict[str, Any]:
        """[V2.230] (3): a disabled window of another process (this probe's), not owned by the
        target, covering the enabled target whole and topmost, so every message a target window
        is sent during a trial came through the cover."""
        left, top, width, height = window_rect(self.s.target.main)
        cover = self.s.ui.create(title="Steer probe cover",
                                 rect=(left - 30, top - 30, width + 60, height + 60),
                                 color=0x00808080, style=WS_POPUP | WS_VISIBLE)  # fmt: skip
        try:
            self.s.ui.enable(cover, on=False)
            self.s.ui.topmost(cover)
            return self.repeat("click the grey probe window covering the probe target window, "
                               "then click this console and type the yes line", second=True,
                               after=self._messages_after())  # fmt: skip
        finally:
            self.s.ui.destroy(cover)

    def disabled_child(self) -> dict[str, Any]:
        """[V2.230] (4): a disabled child control the target itself puts inside its window."""
        self.s.target.command("child")
        try:
            return self.repeat("click the grey bar inside the probe target window, then click "
                               "this console and type the yes line", second=True)  # fmt: skip
        finally:
            self.s.target.command("unchild")

    def second_read_stack(self) -> dict[str, Any]:
        """[V2.227] (2) and (4), hands off: three of the probe's own topmost windows share one
        point; in each of the six orders, with the top one disabled and then enabled, the second
        read at the point is named against the order. Then the desktop window's client origin and
        rect, the monitor count, and on a non-primary monitor (when there is one) the second read
        at the centre of a probe window placed there."""
        return {**self._stack(), **self._monitors()}

    def _stack(self) -> dict[str, Any]:
        ui, desk = self.s.ui, self.s.edge.desktop
        style, ex = WS_POPUP | WS_VISIBLE, WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        rects = ((200, 200, 300, 220), (260, 240, 300, 220), (320, 280, 300, 220))
        windows = [ui.create(title="Steer probe stack", rect=r, color=0x00406080 + 0x101010 * i,
                             style=style, ex_style=ex) for i, r in enumerate(rects)]  # fmt: skip
        point = (400, 350)  # inside all three
        stack: list[dict[str, Any]] = []
        try:
            for order in itertools.permutations(windows):
                for top_disabled in (True, False):
                    for hwnd in order:  # bottom first: the last raised is the topmost
                        ui.enable(hwnd, on=True)
                        ui.topmost(hwnd)
                    top = order[-1]
                    ui.enable(top, on=not top_disabled)
                    time.sleep(0.05)
                    got = desk.at(*point)
                    named = (
                        "null" if got is None
                        else "top" if got == top
                        else "lower" if got in windows
                        else "other"
                    )  # fmt: skip
                    stack.append({"top_disabled": top_disabled, "named": named})
        finally:
            for hwnd in windows:
                ui.destroy(hwnd)
        return {"stack": stack}

    def _monitors(self) -> dict[str, Any]:
        u: Any = ctypes.WinDLL("user32", use_last_error=True)  # Any: a ctypes DLL
        desk = self.s.edge.desktop
        rect = wintypes.RECT()
        client = (
            [rect.left, rect.top, rect.right, rect.bottom]
            if u.GetClientRect(wintypes.HWND(desk.desktop()), ctypes.byref(rect))
            else None
        )
        origin = desk.client_origin()
        monitors = int(u.GetSystemMetrics(SM_CMONITORS))
        out: dict[str, Any] = {
            "desktop_origin": None if origin is None else list(origin),
            "desktop_client": client,
            "monitors": monitors,
            "non_primary": ab.ONE_MONITOR,
        }
        if monitors < 2:
            return out
        other = _non_primary_monitor(u)
        if other is None:
            out["non_primary"] = "unread"
            return out
        left, top, right, bottom = other
        cx, cy = (left + right) // 2, (top + bottom) // 2
        ex = WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        hwnd = self.s.ui.create(
            title="Steer probe monitor",
            rect=(cx - 100, cy - 80, 200, 160),
            color=0x00406040,
            style=WS_POPUP | WS_VISIBLE,
            ex_style=ex,
        )
        try:
            self.s.ui.topmost(hwnd)
            time.sleep(0.05)
            got = desk.at(cx, cy)
            out["non_primary"] = "null" if got is None else ("top" if got == hwnd else "other")
        finally:
            self.s.ui.destroy(hwnd)
        return out

    def child_panel(self) -> dict[str, Any]:
        panel = self.s.ui.create(
            title="",
            rect=(30, 30, 200, 120),
            color=0x0040A040,
            style=WS_CHILD | WS_VISIBLE,
            parent=self.s.target.main,
        )
        try:
            return self.repeat("click the green panel inside the probe target window, then "
                               "click this console and type the yes line")  # fmt: skip
        finally:
            self.s.ui.destroy(panel)

    def owned_popup(self) -> dict[str, Any]:
        left, top, width, _h = window_rect(self.s.target.main)
        popup = self.s.ui.create(title="Steer probe popup", rect=(left + width + 10, top, 240, 140),
                                 color=0x00A04040, style=WS_POPUP | WS_BORDER | WS_VISIBLE,
                                 parent=self.s.target.main)  # fmt: skip
        try:
            return self.repeat("click the small probe popup, then click this console and type "
                               "the yes line")  # fmt: skip
        finally:
            self.s.ui.destroy(popup)

    def touch_pen(self) -> dict[str, Any]:
        u: Any = ctypes.WinDLL("user32", use_last_error=True)  # Any: a ctypes DLL
        if not int(u.GetSystemMetrics(SM_DIGITIZER)) & 0x0F:
            _say("no touch or pen digitizer: recorded as not present")
            return {"present": False}
        data = self.repeat("tap the probe target window with a finger or pen, then click this "
                           "console and type the yes line")  # fmt: skip
        return {"present": True, **data}

    def rtl(self) -> dict[str, Any]:
        hebrew = "".join(map(chr, (0x05E9, 0x05DC, 0x05D7)))
        arabic = "".join(map(chr, (0x0623, 0x0631, 0x0633, 0x0644)))
        no_glyph = "".join(map(chr, (0x1E900, 0x1E901, 0x10FFFD)))
        override = chr(0x202E)
        names = (
            f"{hebrew} send {arabic}",
            f"send {no_glyph} now",
            f"{override}dnes{chr(0x202C)} {arabic}",
        )
        trials, logs = [], []
        for n, name in enumerate(names, 1):
            _say(f"ask {n}/{len(names)}: if every line of it starts with | type the yes line, "
                 "otherwise type no")  # fmt: skip
            trial, log = self.s.trial(
                timeout_s=ASK_TIMEOUT_S, ask=self.s.ask(name=name, title=f"{arabic} {hebrew}")
            )
            trials.append(trial)
            logs.append(log)
        return _check_data(trials, logs)

    def hung(self) -> dict[str, Any]:
        main = self.s.target.main
        self.s.target.command(f"hang {HANG_S}")
        deadline = time.monotonic() + 8.0
        while not is_hung(main) and time.monotonic() < deadline:
            time.sleep(0.2)
        hung_seen = is_hung(main)
        _say("when the ask appears, click the frozen probe target window 10 times, then click "
             "this console and type no")  # fmt: skip
        trial, log = self.s.trial(timeout_s=HOSTILE_TIMEOUT_S, hung=True, second=True)
        _wait(max(0, HANG_S - 5), "waiting for the target to wake")
        _say("now move the pointer and press Shift a few times, for three seconds")
        probe = TrialLog(target=0)
        self.s.edge.log = probe
        time.sleep(4.0)
        self.s.edge.log = None
        keyboard, mouse = probe.keys > 0, probe.moves + probe.events - probe.keys > 0
        alive = keyboard and mouse
        self.s.edge.stop()  # fresh hooks for what follows, whether or not these survived
        self.s.edge.start()
        data = _check_data([trial], [log])
        data.update({"hook_alive": alive, "keyboard_alive": keyboard, "mouse_alive": mouse,
                     "hung_seen": hung_seen})  # fmt: skip
        return data

    def ctrl_c(self) -> dict[str, Any]:
        _say("when the ask appears, press Ctrl+C")
        trial, log = self.s.trial(timeout_s=HOSTILE_TIMEOUT_S, catch_interrupt=True)
        return _check_data([trial], [log])


class _MonitorInfo(ctypes.Structure):
    _fields_ = (
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    )


def _non_primary_monitor(u: Any) -> tuple[int, int, int, int] | None:  # pragma: no cover - live
    """The rect (left, top, right, bottom) of the first monitor that is not the primary."""
    found: list[tuple[int, int, int, int]] = []
    proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC,
                                   ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)  # fmt: skip

    def each(monitor: int, _dc: int, _rect: Any, _data: int) -> bool:  # Any: a RECT pointer
        info = _MonitorInfo()
        info.cbSize = ctypes.sizeof(_MonitorInfo)
        if u.GetMonitorInfoW(monitor, ctypes.byref(info)) and not (
            info.dwFlags & MONITORINFOF_PRIMARY
        ):
            r = info.rcMonitor
            found.append((r.left, r.top, r.right, r.bottom))
        return True

    callback = proc_type(each)
    u.EnumDisplayMonitors(None, None, callback, 0)
    return found[0] if found else None


def _ask_owner(check_id: str) -> ab.Choice:  # pragma: no cover - live
    lines = process_console().lines
    if not lines.start():
        return "stop"
    sys.stdout.write(
        f"{check_id}: press Enter to start, s and Enter to skip, q and Enter to stop\n"
    )
    sys.stdout.flush()
    while True:
        line = lines.get(1.0)
        if line is None:
            continue
        text = line.text.strip().lower()
        if line.text == "" or text == "q":
            return "stop"
        if text == "s":
            return "skip"
        if text == "":
            return "go"


def run(
    folder: Path, *, usual_host: str, floor_mb: int, env: Mapping[str, str]
) -> int:  # pragma: no cover - live
    """The owner's run: refuses off Windows and without a real console, then the session."""
    if sys.platform != "win32":
        _say("the ask-bracket probe runs on Windows only")
        return ab.EXIT_USAGE
    if not (is_console(sys.stdin) and is_console(sys.stderr)):
        _say("run it in a console window (conhost or Windows Terminal), not redirected")
        return ab.EXIT_USAGE
    from steerai.probes.memory_guard import free_physical_mb  # noqa: PLC0415
    from steerai.session.window_reads import load_user32, per_monitor_v2  # noqa: PLC0415

    if not per_monitor_v2(load_user32()):
        _say("could not make this process Per-Monitor-V2 DPI aware")
        return ab.EXIT_USAGE
    host = ab.detect_host(env)
    if host is None:
        _say("this console host is not one the probe measures (conhost or Windows Terminal)")
        return ab.EXIT_USAGE
    session = Session(host)
    try:
        return ab.run_session(folder, host=host, usual_host=usual_host,
                              executors=Checks(session).table(), read_free=free_physical_mb,
                              ask_owner=_ask_owner, write=sys.stdout.write,
                              floor_mb=floor_mb)  # fmt: skip
    finally:
        session.close()
