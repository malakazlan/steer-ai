"""PA's checks at the machine (Windows; run through `python -m steerai.loop2.agent_checks.probe`
with the owner present, hands off). Never run in CI.

What each check measures is the product's own code at the edge: UI Automation through
`WindowsPlatform` and `UiaElements`, the step 4 reads `LiveStep4Reads`, the hook helper
`HelperProcess`, the ledger `wal.start` with DPAPI, the gate pass `consent.gate_pass`, the full
hold `world.watch.watch`, v1's `PhysicalExecutor`. Everything it acts on it made itself: its own
Chrome (own profile, own debugging port) on its own loopback pages, its own windows and child
processes, temporary ledger roots. Every injected event carries this run's tag, and a key or a
click is sent only while the probe's own window is in front (checked before each send; the
click's own hit test requires the probe's window under the point). The one input that can land
elsewhere is the product's own raise rung, a tagged zero-distance pointer move, which activates
nothing ([V2.154] (2), [V2.194]). Only counts, times and closed tokens leave a check; page and
fixture texts stay in memory.
"""

from __future__ import annotations

import contextlib
import ctypes
import itertools
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from ctypes import wintypes
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

from steerai.loop2.agent_checks import probe as pa
from steerai.loop2.agent_checks.child import settled_record, start_outcome
from steerai.loop2.agent_checks.pages import Fixtures, probe_pages
from steerai.session.hook_classifier import tick_lag

WH_KEYBOARD_LL: Final = 13
WH_MOUSE_LL: Final = 14
HC_ACTION: Final = 0
WM_QUIT: Final = 0x0012
LLKHF_INJECTED: Final = 0x10
LLMHF_INJECTED: Final = 0x01
PROBE_VK: Final = 0x0E
"""The product's hook-probe key (`session.monitor.PROBE_VK`), a key assigned to nothing."""
VK_SHIFT: Final = 0x10
CHILD: Final = "steerai.loop2.agent_checks.child"
PAGE_WAIT_S: Final = 25.0


def _say(text: str) -> None:  # pragma: no cover - live
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


# ---- the hooks ---------------------------------------------------------------------------------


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
class HookCounter:  # pragma: no cover - live, Windows only
    """Both low-level hooks on a thread with a message loop: per event the callback lag
    (`tick_lag`, as the helper times it) and whether it is this run's own, another injected
    (untagged) or the person's. Key codes stay in memory."""

    tag: int
    own_lag: list[int] = field(default_factory=list)
    person_lag: list[int] = field(default_factory=list)
    untagged: int = 0
    person: int = 0
    keyboard: int = 0
    own_vk: Counter[int] = field(default_factory=Counter)
    errors: int = 0
    _thread: threading.Thread | None = None
    _thread_id: int = 0
    _procs: list[Any] = field(default_factory=list)  # Any: ctypes callbacks outlive the hooks

    def start(self) -> None:
        ready = threading.Event()
        failed: list[str] = []
        self._thread = threading.Thread(target=self._run, args=(ready, failed), daemon=True)
        self._thread.start()
        if not ready.wait(5.0) or failed:
            raise OSError("the hooks did not start")

    def stop(self) -> None:
        if self._thread is None:
            return
        u = ctypes.WinDLL("user32", use_last_error=True)
        u.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        self._thread.join(5.0)
        self._thread = None

    def seen(self, event: Callable[[], bool], timeout_s: float = 1.0) -> bool:
        end = time.monotonic() + timeout_s
        while not event():
            if time.monotonic() >= end:
                return False
            time.sleep(0.001)
        return True

    def _run(self, ready: threading.Event, failed: list[str]) -> None:
        u = ctypes.WinDLL("user32", use_last_error=True)
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.GetTickCount.restype = wintypes.DWORD
        k.GetCurrentThreadId.restype = wintypes.DWORD
        proc_type = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM
        )
        u.SetWindowsHookExW.argtypes = (ctypes.c_int, proc_type, wintypes.HINSTANCE, wintypes.DWORD)
        u.SetWindowsHookExW.restype = wintypes.HHOOK
        u.CallNextHookEx.argtypes = (wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
        u.CallNextHookEx.restype = ctypes.c_ssize_t
        self._thread_id = int(k.GetCurrentThreadId())

        def make(mouse: bool) -> Any:  # Any: the ctypes callback
            struct = _MsLL if mouse else _KbdLL
            flag = LLMHF_INJECTED if mouse else LLKHF_INJECTED

            def proc(code: int, wparam: int, lparam: int) -> int:
                if code == HC_ACTION:
                    try:
                        info = ctypes.cast(lparam, ctypes.POINTER(struct)).contents
                        lag = tick_lag(int(info.time), int(k.GetTickCount()))
                        injected = bool(int(info.flags) & flag)
                        if not mouse:
                            self.keyboard += 1
                        if injected and int(info.dwExtraInfo) == self.tag:
                            self.own_lag.append(lag)
                            if not mouse:
                                self.own_vk[int(getattr(info, "vkCode", 0))] += 1
                        elif injected:
                            self.untagged += 1
                        else:
                            self.person += 1
                            self.person_lag.append(lag)
                    except Exception:  # noqa: BLE001 - counted, never lost
                        self.errors += 1
                return int(u.CallNextHookEx(None, code, wparam, lparam))

            callback = proc_type(proc)
            self._procs.append(callback)
            return callback

        hooks = []
        try:
            for kind, mouse in ((WH_KEYBOARD_LL, False), (WH_MOUSE_LL, True)):
                hook = u.SetWindowsHookExW(kind, make(mouse), None, 0)
                if not hook:
                    failed.append("hook")
                    return
                hooks.append(hook)
            ready.set()
            msg = wintypes.MSG()
            while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                u.TranslateMessage(ctypes.byref(msg))
                u.DispatchMessageW(ctypes.byref(msg))
        finally:
            for hook in hooks:
                u.UnhookWindowsHookEx(hook)
            ready.set()


class HookWait:  # pragma: no cover - live, Windows only
    """[V2.225]: per tagged key-up, the HELPER's own record of it, read from the helper's status
    words (the words the product's monitor reads): its own-event count `count_steer` past the
    count read just before the send, and its keyboard stamp `last_own_qpc_keyboard` (the hook
    callback's entry QPC) after the QPC read just before the send. Waited for up to the hook
    timeout's cap; a key-up with no such record by then is missing. The lag is the stamp less the
    send's QPC. The probe's key-ups keep their 20 ms spacing: the wait ends at the record."""

    def __init__(self, helper: Any) -> None:  # Any: a started HelperProcess
        from steerai.session.helper_monitor import qpc_clock  # noqa: PLC0415
        from steerai.session.monitor import HOOK_TIMEOUT_CAP_MS  # noqa: PLC0415

        self._status = helper.status
        self._qpc, self._freq = qpc_clock()
        self._deadline_s = HOOK_TIMEOUT_CAP_MS / 1000
        self._recorded: dict[str, list[bool]] = {b: [] for b in pa.HOOK_BURSTS}
        self._lag: dict[str, list[float | None]] = {b: [] for b in pa.HOOK_BURSTS}

    def key_up(self, send: Callable[[], None], burst: str) -> None:
        began = time.monotonic()
        count = self._status.get("count_steer")
        sent = self._qpc()
        send()
        lag: float | None = None
        end = time.monotonic() + self._deadline_s
        while lag is None and time.monotonic() < end:
            stamp = self._status.get("last_own_qpc_keyboard")
            if self._status.get("count_steer") > count and stamp > sent:
                lag = _ms((stamp - sent) / self._freq)
            else:
                time.sleep(0.0005)
        self._recorded[burst].append(lag is not None)
        self._lag[burst].append(lag)
        time.sleep(max(0.0, KEY_UP_SPACING_S - (time.monotonic() - began)))

    def data(self) -> dict[str, Any]:  # Any: JSON
        out: dict[str, Any] = {}
        for burst in pa.HOOK_BURSTS:
            out[f"hook_{burst}_recorded"] = self._recorded[burst]
            out[f"hook_{burst}_lag_ms"] = self._lag[burst]
        return out


KEY_UP_SPACING_S: Final = 0.02
"""P4's spacing between two probe key-ups, as the first P4 runs."""


# ---- the probe's own Chrome --------------------------------------------------------------------


def _free_port() -> int:  # pragma: no cover - live
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class Browser:  # pragma: no cover - live, Windows only
    """The probe's one Chrome: its own profile and debugging port, on the probe's pages."""

    def __init__(self, fixtures: Fixtures, first: str) -> None:
        from steerai.probes.chrome_a11y import (  # noqa: PLC0415
            CHROME_DEFAULT,
            CdpSession,
            launch_chrome,
            page_ws_url,
        )
        from steerai.probes.memory_guard import claim_browser  # noqa: PLC0415
        from steerai.probes.windows import wait_window_for_pid  # noqa: PLC0415

        if not CHROME_DEFAULT.is_file():
            raise OSError("Chrome is not installed")
        claim_browser()
        self.fixtures = fixtures
        self.profile = Path(tempfile.mkdtemp(prefix="steer-pa-chrome-"))
        self.port = _free_port()
        self.proc = launch_chrome(
            CHROME_DEFAULT, self.profile, self.port, fixtures.url(first), window_size=(1000, 720)
        )
        window = wait_window_for_pid(
            self.proc.pid, title_contains="Google Chrome", image="chrome.exe", process=self.proc
        )
        self.hwnd = int(window.hwnd)
        self.pid = int(self.proc.pid)
        self.cdp = CdpSession(page_ws_url(self.port))

    def front(self) -> None:
        from steerai.probes.win_input import acquire_foreground, foreground_hwnd  # noqa: PLC0415

        acquire_foreground(self.hwnd)
        if foreground_hwnd() != self.hwnd:
            raise OSError("the probe's Chrome is not in front")

    def in_front(self) -> bool:
        from steerai.probes.win_input import foreground_hwnd  # noqa: PLC0415

        return foreground_hwnd() == self.hwnd

    def eval(self, expression: str) -> Any:  # Any: a JSON value from the page
        reply = self.cdp.call("Runtime.evaluate", {"expression": expression, "returnByValue": True})
        return reply.get("result", {}).get("value")

    def go(self, name: str) -> None:
        self.cdp.call("Page.navigate", {"url": self.fixtures.url(name)})
        end = time.monotonic() + PAGE_WAIT_S
        while self.eval("document.readyState") != "complete":
            if time.monotonic() > end:
                raise OSError("the page did not load")
            time.sleep(0.05)

    def chrome_major(self) -> int | None:
        product = str(self.cdp.call("Browser.getVersion").get("product", ""))
        head = product.partition("/")[2].partition(".")[0]
        return int(head) if head.isdigit() else None

    def close(self) -> None:
        from steerai.probes.chrome_a11y import stop_chrome  # noqa: PLC0415
        from steerai.probes.memory_guard import release_browser  # noqa: PLC0415

        with contextlib.suppress(Exception):
            self.cdp.close()
        stop_chrome(self.proc, self.profile)
        release_browser()


# ---- one run -----------------------------------------------------------------------------------


def _ms(seconds: float) -> float:
    return round(seconds * 1000, 3)


def _tri(value: object) -> str:
    if value is True:
        return "true"
    if value is False:
        return "false"
    return "unread"


PATTERNS: Final = ("invoke", "toggle", "selection", "expand", "value")


class Session:  # pragma: no cover - live, Windows only
    """What one run holds: the run tag, UIA, the fixtures, the one Chrome, temporary folders."""

    def __init__(self) -> None:
        from steerai.loop2.live_world import WindowsPlatform  # noqa: PLC0415
        from steerai.probes.win_input import use_extra_info  # noqa: PLC0415

        self.tag = secrets.randbits(31) | 1
        use_extra_info(self.tag)
        self.platform = WindowsPlatform()
        self.client, self.bindings = self.platform.uia()
        self.observe = self.platform.observer(self.client, time.monotonic, time.sleep)
        self.facts = self.platform.facts(self.client)
        self.fixtures = Fixtures(probe_pages())
        self.key = secrets.token_bytes(32)
        self._browser: Browser | None = None
        self.temp = Path(tempfile.mkdtemp(prefix="steer-pa-"))
        if not pa.safe_root(self.temp, _local_app_data()):
            raise OSError("the temporary folder is inside the product's ledger tree")

    @property
    def browser(self) -> Browser:
        if self._browser is None:
            self._browser = Browser(self.fixtures, "p17")
        return self._browser

    def close_browser(self) -> None:
        if self._browser is not None:
            self._browser.close()
            self._browser = None

    def close(self) -> None:
        self.close_browser()
        self.fixtures.close()
        shutil.rmtree(self.temp, ignore_errors=True)

    # ---- reads ---------------------------------------------------------------------------------

    def snapshot_with(self, names: set[str]) -> Any:  # Any: a Snapshot
        hwnd = self.browser.hwnd
        end = time.monotonic() + PAGE_WAIT_S
        while True:
            snapshot = self.observe(hwnd)
            if {e.name for e in snapshot.elements} >= names:
                return snapshot
            if time.monotonic() > end:
                raise OSError("the page never exposed its elements")
            time.sleep(0.25)

    def full(self, seen: Any) -> Any:  # Any: Observed
        from steerai.world.effects import top_document  # noqa: PLC0415
        from steerai.world.observe2 import read_observed  # noqa: PLC0415

        snapshot = seen.snapshot
        return read_observed(
            snapshot,
            self.facts,
            key=self.key,
            windows=lambda: self.platform.windows(snapshot.pid),
            page_facts=top_document(snapshot) is not None,
        )

    def poll(self) -> Any:  # Any: Observed
        from steerai.world.effects import poll_tier  # noqa: PLC0415

        return poll_tier(self.observe(self.browser.hwnd))

    def ports(self, snapshot: Any) -> Any:  # Any: WorldPorts over the live elements
        from steerai.loop2.live_world import UiaElements  # noqa: PLC0415
        from steerai.loop2.world_ports import WorldPorts, WorldTimes  # noqa: PLC0415
        from steerai.world.effects import poll_tier  # noqa: PLC0415
        from steerai.world.observe2 import FirstTouches  # noqa: PLC0415

        def never() -> Any:  # Any: no hold runs on these ports
            raise OSError("no hold")

        ports = WorldPorts(
            poll_read=never,
            full_from=lambda _s: never(),
            interrupted=lambda: None,
            clock=time.monotonic,
            touches=FirstTouches(),
            times=WorldTimes(),
            live=UiaElements(self.client, self.bindings),
            key=self.key,
            trace=lambda _t: None,
        )
        ports.last = ports.hold_final = poll_tier(snapshot)
        return ports

    def step4_reads(self, bound: int) -> Any:  # Any: LiveStep4Reads
        from steerai.loop2.live_world import windows_step4_reads  # noqa: PLC0415

        return windows_step4_reads(
            time.monotonic, time.sleep, bound_process=lambda: bound, bracket_open=lambda: False
        )

    def helper(self) -> Any:  # Any: a started HelperProcess
        """The product's hook helper (`HelperProcess`, as the product launches it) with this
        run's tag, started (it waits until the helper reports ready)."""
        from steerai.session.helper_launch import (  # noqa: PLC0415
            HelperProcess,
            WindowsLaunch,
            kill_chord,
            this_interpreter,
        )
        from steerai.session.monitor import DEFAULT_KILL_KEY, HOOK_TIMEOUT_CAP_MS  # noqa: PLC0415

        mods, vk = kill_chord(DEFAULT_KILL_KEY)
        interpreter, launcher = this_interpreter()
        helper = HelperProcess(
            WindowsLaunch(),
            interpreter=interpreter,
            launcher=launcher,
            system_root=os.environ["SYSTEMROOT"],
            run_tag=self.tag,
            probe_vk=PROBE_VK,
            kill_mods=mods,
            kill_vk=vk,
            hook_timeout_ms=HOOK_TIMEOUT_CAP_MS,
        )
        helper.start()
        return helper

    def hooks(self) -> HookCounter:
        counter = HookCounter(self.tag)
        counter.start()
        return counter

    def key_up(self, vk: int) -> None:
        from steerai.probes.win_input import key_up_probe  # noqa: PLC0415

        if not self.browser.in_front():  # never into a window the probe did not make
            raise OSError("the probe's Chrome left the front: stopped, nothing sent")
        key_up_probe(vk, tag=self.tag)

    def key_up_into(self, hwnd: int, vk: int) -> None:
        """A tagged key-up while the probe's own window `hwnd` (not Chrome) is in front."""
        from steerai.probes.win_input import foreground_hwnd, key_up_probe  # noqa: PLC0415

        if foreground_hwnd() != hwnd:  # never into a window the probe did not make
            raise OSError("the probe's own window left the front: stopped, nothing sent")
        key_up_probe(vk, tag=self.tag)

    def own_window(self) -> tuple[subprocess.Popen[str], int]:
        """The probe's second window: a child process's own top-level window (`child native`);
        its handle, read from the child's first line."""
        child = subprocess.Popen(  # noqa: S603 - this interpreter, our own module, fixed argv
            [sys.executable, "-m", CHILD, "native"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        line = child.stdout.readline() if child.stdout is not None else ""
        hwnd = int(json.loads(line or "{}").get("hwnd") or 0)
        if not hwnd:
            _close_child(child)
            raise OSError("the probe's second window did not open")
        return child, hwnd


def _close_child(child: subprocess.Popen[str]) -> None:  # pragma: no cover - live
    if child.stdin is not None:
        with contextlib.suppress(OSError):
            child.stdin.write("quit\n")
            child.stdin.close()
    try:
        child.wait(10)
    except subprocess.TimeoutExpired:
        child.kill()


def _local_app_data() -> Path | None:
    value = os.environ.get("LOCALAPPDATA")
    return Path(value) if value else None


def _named(snapshot: Any, name: str) -> Any:  # Any: Element
    return next(e for e in snapshot.elements if e.name == name)


def _handle(snapshot: Any, name: str) -> Any:  # Any: a COM element
    return snapshot.handles[snapshot.elements.index(_named(snapshot, name))]


def _timed(n: int, call: Callable[[], object]) -> list[float]:
    out = []
    for _ in range(n):
        began = time.perf_counter()
        call()
        out.append(_ms(time.perf_counter() - began))
    return out


# ---- the checks --------------------------------------------------------------------------------


class Checks:  # pragma: no cover - live, Windows only
    def __init__(self, session: Session) -> None:
        self.s = session

    def table(self) -> dict[str, pa.Executor]:
        return {
            "ct": self.ct,
            "p4": self.p4,
            "p2": self.p2,
            "p3h": self.p3h,
            "p10": self.p10,
            "p17": self.p17,
            "native": self.native,
            "p9": self.p9,
            "p13": self.p13,
            "send_pages": self.send_pages,
            "uia_value": self.uia_value,
            "p12": self.p12,
            "ls_s": self.ls_s,
            "p15": self.p15,
            "p14_conhost": lambda: self.p14("conhost"),
            "p14_windows_terminal": lambda: self.p14("windows_terminal"),
            "ls04": self.ls04,
            "p3h_person": self.p3h_person,
        }

    # ---- CT ------------------------------------------------------------------------------------

    def ct(self) -> dict[str, Any]:
        from steerai.loop2.history import UIA_CONTROL_TYPES  # noqa: PLC0415
        from steerai.probes.uia_snapshot import control_type_names, load_uia_module  # noqa: PLC0415

        names = control_type_names(load_uia_module())
        extra = sorted(i for i, name in names.items() if name not in UIA_CONTROL_TYPES)
        return {"names": len(names), "extra_type_ids": extra}

    # ---- P4 ------------------------------------------------------------------------------------

    def p4(self) -> dict[str, Any]:
        """[V2.180] Q8, [V2.222] and [V2.225]: the burst with Chrome in front (the page's state
        read before each key-up and its arrival after, for the missing key-ups), then the same
        key-ups with the probe's own second window in front, then the probe's pointer move on the
        page. The hook helper runs throughout: each probe key-up of the three bursts is recorded
        as the helper's own keyboard hook saw it (`HookWait`), apart from the page."""
        helper = self.s.helper()
        try:
            return self._p4(HookWait(helper))
        finally:
            helper.close()

    def _p4(self, wait: HookWait) -> dict[str, Any]:
        b = self.s.browser
        b.go("p4")
        b.front()
        b.eval("document.getElementById('field').focus(); window.steerLog = []")
        focused_at = time.monotonic()
        hidden: list[bool] = []
        focused: list[bool] = []
        after_focus: list[float] = []
        counts: list[int] = []
        hooks = self.s.hooks()
        try:
            for _ in range(pa.P4_SENT):
                was_hidden, was_focused, count = json.loads(b.eval(_P4_STATE))
                hidden.append(bool(was_hidden))
                focused.append(bool(was_focused))
                counts.append(int(count))
                after_focus.append(_ms(time.monotonic() - focused_at))
                wait.key_up(lambda: self.s.key_up(PROBE_VK), "first")
            time.sleep(0.1)
            counts.append(int(json.loads(b.eval(_P4_STATE))[2]))
            for _ in range(10):
                self.s.key_up(VK_SHIFT)
                time.sleep(0.02)
            time.sleep(0.5)
        finally:
            hooks.stop()
        events = _p4_log(b)
        time.sleep(P4_SETTLE_S)
        for _ in range(pa.P4_SENT):
            wait.key_up(lambda: self.s.key_up(PROBE_VK), "settled")
        time.sleep(0.5)
        settled = _count(_p4_log(b), code=PROBE_VK) - _count(events, code=PROBE_VK)
        return {
            "probe_sent": pa.P4_SENT,
            "control_sent": 10,
            "probe_events": _count(events, code=PROBE_VK),
            "control_events": _count(events, code=VK_SHIFT),
            "hook_saw_probe": hooks.own_vk[PROBE_VK],
            "chrome_major": b.chrome_major(),
            "probe_arrived": [b2 - a for a, b2 in itertools.pairwise(counts)],
            "probe_hidden_at_send": hidden,
            "probe_focused_at_send": focused,
            "probe_ms_after_focus": after_focus,
            "settled_sent": pa.P4_SENT,
            "settled_events": settled,
            **self._p4_background(wait),
            **self._p4_pointer(),
            **wait.data(),
        }

    def _p4_background(self, wait: HookWait) -> dict[str, Any]:
        """[V2.222] (i): the probe's own second window in front, Chrome behind it with the field
        focused; 40 tagged 0x0E key-ups and 10 Shift key-ups, each sent only while that window
        is in front; then Chrome back in front and 10 Shift key-ups as the control."""
        from steerai.probes.win_input import acquire_foreground  # noqa: PLC0415

        b = self.s.browser
        b.eval("document.getElementById('field').focus(); window.steerLog = []")
        child, hwnd = self.s.own_window()
        try:
            acquire_foreground(hwnd)
            time.sleep(0.3)
            page_hidden = bool(b.eval("document.visibilityState === 'hidden'"))
            hooks = self.s.hooks()
            try:
                for _ in range(pa.P4_SENT):
                    wait.key_up(lambda: self.s.key_up_into(hwnd, PROBE_VK), "background")
                for _ in range(10):
                    self.s.key_up_into(hwnd, VK_SHIFT)
                    time.sleep(0.02)
                time.sleep(0.5)
            finally:
                hooks.stop()
            behind = _p4_log(b)
        finally:
            _close_child(child)
        b.front()
        b.eval("document.getElementById('field').focus(); window.steerLog = []")
        time.sleep(0.3)
        for _ in range(10):
            self.s.key_up(VK_SHIFT)
            time.sleep(0.02)
        time.sleep(0.5)
        after = _p4_log(b)
        return {
            "bg_probe_sent": pa.P4_SENT,
            "bg_probe_events": _count(behind, code=PROBE_VK),
            "bg_control_sent": 10,
            "bg_control_events": _count(behind, code=VK_SHIFT),
            "bg_after_control_sent": 10,
            "bg_after_control_events": _count(after, code=VK_SHIFT),
            "bg_hook_saw_probe": hooks.own_vk[PROBE_VK],
            "bg_page_hidden": page_hidden,
        }

    def _p4_pointer(self) -> dict[str, Any]:
        """[V2.222] (ii): with Chrome in front and the cursor on the page, 40 of the helper's
        pointer probes (`nudge_in_place`, a tagged absolute move to where the cursor is), then a
        5 px tagged move as the control. Every move is checked to land on the probe's Chrome."""
        from steerai.probes.win_input import (  # noqa: PLC0415
            cursor_pos,
            move_cursor,
            nudge_in_place,
            root_hwnd_at,
            window_rect,
        )

        b = self.s.browser
        b.front()
        left, top, right, bottom = window_rect(b.hwnd)
        x, y = (left + right) // 2, (top + bottom) // 2 + 40
        if root_hwnd_at(x, y) != b.hwnd or root_hwnd_at(x + 5, y) != b.hwnd or not b.in_front():
            raise OSError("the probe's Chrome is not under the point: stopped, nothing sent")
        move_cursor(x, y)
        time.sleep(0.4)
        on_page = root_hwnd_at(*cursor_pos()) == b.hwnd
        b.eval("window.steerLog = []")
        hooks = self.s.hooks()
        try:
            for _ in range(pa.P4_SENT):
                if not b.in_front() or root_hwnd_at(*cursor_pos()) != b.hwnd:
                    raise OSError("the probe's Chrome left the point: stopped, nothing sent")
                nudge_in_place(tag=self.s.tag)
                time.sleep(0.02)
            time.sleep(0.5)
        finally:
            hooks.stop()
        moved = _p4_log(b)
        b.eval("window.steerLog = []")
        if b.in_front():
            move_cursor(x + 5, y)
        time.sleep(0.4)
        control = _p4_log(b)
        return {
            "ptr_sent": pa.P4_SENT,
            "ptr_mousemove": sum(1 for e in moved if e.get("type") == "mousemove"),
            "ptr_pointermove": sum(1 for e in moved if e.get("type") == "pointermove"),
            "ptr_cursor_on_page": on_page,
            "ptr_control_events": sum(
                1 for e in control if e.get("type") in {"mousemove", "pointermove"}
            ),
            "ptr_hook_saw": len(hooks.own_lag) - sum(hooks.own_vk.values()),
        }

    # ---- P2 ------------------------------------------------------------------------------------

    def p2(self) -> dict[str, Any]:
        from steerai.session.helper_monitor import qpc_clock  # noqa: PLC0415

        b = self.s.browser
        b.go("p17")
        b.front()
        helper = self.s.helper()
        qpc, freq = qpc_clock()
        offsets: list[float] = []
        missed = 0
        names = ("last_own_qpc_keyboard", "proof_qpc_keyboard")
        try:
            time.sleep(0.5)
            for n in range(100):
                before = [helper.status.get(w) for w in names]
                sent = time.monotonic()
                self.s.key_up(PROBE_VK)
                stamp = None
                end = time.monotonic() + 1.0
                while stamp is None and time.monotonic() < end:
                    now = [helper.status.get(w) for w in names]
                    changed = [v for v, w in zip(now, before, strict=True) if v != w and v > 0]
                    stamp = changed[0] if changed else None
                    if stamp is None:
                        time.sleep(0.002)
                if stamp is None:
                    missed += 1
                    continue
                qpc_now, clock_now = qpc(), time.monotonic()
                converted = clock_now - max(0, qpc_now - stamp) / freq
                offsets.append(_ms(converted - sent))
                time.sleep(0.03 + (n % 7) * 0.003)  # off the tick's phase
        finally:
            helper.close()
        return {"offset_ms": offsets, "missed": missed}

    # ---- P3h -----------------------------------------------------------------------------------

    def p3h(self) -> dict[str, Any]:
        b = self.s.browser
        b.go("p17")
        b.front()
        hooks = self.s.hooks()
        try:
            for n in range(200):
                self.s.key_up(PROBE_VK)
                time.sleep(0.02 + (n % 5) * 0.005)
            time.sleep(0.3)
        finally:
            hooks.stop()
        return {"lag_ms": hooks.own_lag, "untagged": hooks.untagged, "person": hooks.person}

    def p3h_person(self) -> dict[str, Any]:
        hooks = self.s.hooks()
        _say("now press and release Shift 30 times, about twice a second")
        try:
            end = time.monotonic() + 45.0
            while len(hooks.person_lag) < 60 and time.monotonic() < end:
                time.sleep(0.1)
        finally:
            hooks.stop()
        return {"lag_ms": hooks.person_lag}

    # ---- P10 -----------------------------------------------------------------------------------

    def p10(self) -> dict[str, Any]:  # noqa: PLR0915 - one scripted pass, its steps in order
        from steerai.action.dispositions import ActionResult, Delivery  # noqa: PLC0415
        from steerai.loop2.consent import (  # noqa: PLC0415
            Consents,
            GateRequest,
            GateSteps,
            InputClass,
            gate_pass,
        )
        from steerai.loop2.loop import GoalChecked  # noqa: PLC0415
        from steerai.loop2.wal import V2Ledger, start  # noqa: PLC0415
        from steerai.orchestrator.contracts import GateDecision  # noqa: PLC0415
        from steerai.session.hook_classifier import resolve_process  # noqa: PLC0415
        from steerai.session.window_reads import Win32WindowReads, load_user32  # noqa: PLC0415

        b = self.s.browser
        b.go("s1")
        b.front()
        snapshot = self.s.snapshot_with({"Message", "Send"})
        bound = resolve_process(Win32WindowReads(load_user32()), b.hwnd) or 0
        hooks = self.s.hooks()
        yes_gap: list[float] = []
        check_gap: list[float] = []
        parts: dict[str, list[float]] = {}
        ended: Counter[str] = Counter()

        def part(name: str, call: Callable[[], Any]) -> Any:  # Any: the step's own value
            began = time.perf_counter()
            try:
                return call()
            finally:
                parts.setdefault(name, []).append(_ms(time.perf_counter() - began))

        def one_pass(n: int) -> None:
            root = self.s.temp / f"p10-{n}"
            started = start(root, f"pa-p10-{n}")
            if not isinstance(started, V2Ledger):
                raise OSError("the temporary ledger refused")
            opened: V2Ledger = started
            live = self.s.step4_reads(bound)
            person_at_answer = [hooks.person]
            stamps: dict[str, float] = {}
            records: dict[str, Any] = {}

            class _Ledger:
                def known(self, _d: str) -> bool:
                    return False

                def write_ahead(self, decision: GateDecision) -> bool:
                    def write() -> None:
                        records[decision.decision_id] = opened.write_ahead(
                            action_key=decision.action_key,
                            subgoal="s1",
                            verb="click",
                            role="Button",
                            before=snapshot,
                            decision=decision,
                            kind="commit",
                            content=None,
                        )

                    part("write_ahead", write)
                    return True

                def mark_acting(self, decision: GateDecision) -> bool:
                    key = decision.decision_id
                    records[key] = part("mark_acting", lambda: opened.mark_acting(records[key]))
                    return True

                def void(self, decision: GateDecision) -> None:
                    opened.void(records[decision.decision_id])

            def ask(a: Any) -> str:  # Any: the gate's Ask
                person_at_answer[0] = hooks.person
                stamps["yes"] = time.perf_counter()
                return f"yes:{a.decision_id}"

            def since() -> InputClass | None:
                stamps["input"] = time.perf_counter()
                return "takeover" if hooks.person != person_at_answer[0] else None

            def after_yes() -> GateRequest:
                part("after_yes_observe", lambda: self.s.full(self.s.poll()))
                return request

            def dispatch(_d: GateDecision) -> ActionResult:
                def boundary() -> None:  # the act port before its executor call
                    self.s.platform.input_desktop()
                    self.s.platform.session_locked()
                    since()
                    mark = hooks.own_vk[PROBE_VK]
                    self.s.key_up(PROBE_VK)  # the port's hook proof, tagged
                    hooks.seen(lambda: hooks.own_vk[PROBE_VK] > mark)

                began = stamps["input"]
                part("act_port_before_executor", boundary)
                done = time.perf_counter()
                yes_gap.append(_ms(done - stamps["yes"]))
                check_gap.append(_ms(done - began))
                return ActionResult("click", Delivery.DELIVERED_UNVERIFIED, code=_verify_timeout())

            key = "a" * 63 + format(n % 16, "x")
            request = GateRequest(
                action_key=key,
                verb="click",
                commit="send",
                risk="R2",
                role="Button",
                name="Send",
                text=None,
                text_from=None,
                window="pa",
                submits_pending=False,
            )
            steps = GateSteps(
                checks=lambda: None,
                admit=lambda _k: "fresh",
                goal_check=lambda _r: GoalChecked(
                    verdict="unknown",
                    usage=None,
                    calls=0,
                    latency_ms=0.0,
                    failure="no_calls_left",
                ),
                ask=ask,
                foreground_at_ask=lambda: live.foreground(b.hwnd),
                keys_released=lambda s: part("keys_released", lambda: live.keys_released(s)),
                raise_window=lambda: part("raise", lambda: live.raise_window(b.hwnd)),
                after_yes=after_yes,
                ledger=_Ledger(),
                input_since_answer=since,
                same_foreground=lambda: live.same_foreground(b.hwnd),
                killed=lambda: False,
                dispatch=dispatch,
            )
            end = gate_pass(request, steps, Consents(), task_id="pa", goal="pa")
            ended[str(end.kind)] += 1
            for record in records.values():
                with contextlib.suppress(Exception):
                    opened.close_record(record, "not_delivered")
            opened.close()
            time.sleep(0.2)

        try:
            for n in range(30):
                one_pass(n)
        finally:
            hooks.stop()
        return {
            "yes_to_executor_ms": yes_gap,
            "check_to_executor_ms": check_gap,
            "parts_p95_ms": {k: pa.nearest_rank(v, 95) for k, v in parts.items()},
            "passes": len(yes_gap),
            "ended_other": sum(v for k, v in ended.items() if k != "dispatched"),
        }

    # ---- P17 and the [V2.214] reads ------------------------------------------------------------

    P17_NAMES: Final = ("plain paragraph text", "Press me", "Box", "Field", "Pick")

    def p17(self) -> dict[str, Any]:  # noqa: PLR0915 - the reads in one page session
        from steerai.loop2.live_world import (  # noqa: PLC0415
            IS_PASSWORD_ID,
            PATTERN_READ_IDS,
            RAW_VALUE_IDS,
            VALUE_AVAILABLE_ID,
            VALUE_VALUE_ID,
            UiaElements,
        )

        b, s = self.s.browser, self.s
        everything = {*self.P17_NAMES, "Removable", "Renamable", "Notes", "Composer", "Secret"}
        b.go("p17")
        b.front()
        snapshot = s.snapshot_with(everything)
        ports = s.ports(snapshot)
        tri: dict[str, Counter[str]] = {p: Counter() for p in PATTERNS}
        read_ms: list[float] = []
        absent_unread = 0
        for name in self.P17_NAMES:
            element = _named(snapshot, name)
            for _ in range(10):
                began = time.perf_counter()
                read = ports.read_pattern_facts(element)
                read_ms.append(_ms(time.perf_counter() - began))
                values = (
                    (None,) * 5
                    if read is None
                    else (read.invoke, read.toggle, read.selection, read.expand, read.value)
                )
                for pattern, value in zip(PATTERNS, values, strict=True):
                    tri[pattern][_tri(value)] += 1
                    absent_unread += value is None
        field_handle = _handle(snapshot, "Field")
        elements = UiaElements(s.client, s.bindings)
        out: dict[str, Any] = {
            "read_ms": read_ms,
            "tri_state": {k: dict(v) for k, v in tri.items()},
            "absent_unread": absent_unread,
            "cached_pattern_ms": pa.spread(
                _timed(50, lambda: s.client.cached_properties(field_handle, PATTERN_READ_IDS))
            ),
            "cached_raw_ms": pa.spread(
                _timed(50, lambda: s.client.cached_properties(field_handle, RAW_VALUE_IDS))
            ),
            "identity_ms": pa.spread(_timed(50, lambda: elements.identity(field_handle))),
            "value_fetch_ms": pa.spread(
                _timed(50, lambda: field_handle.GetCurrentPropertyValue(VALUE_VALUE_ID))
            ),
            "password_reread_ms": pa.spread(
                _timed(50, lambda: field_handle.GetCurrentPropertyValueEx(IS_PASSWORD_ID, True))
            ),
        }
        for case, mutate, name in (
            ("removed", "steerRemove()", "Removable"),
            ("renamed", "steerRename()", "Renamable"),
        ):
            unread = 0
            for _ in range(5):
                b.eval("steerRestore()")
                time.sleep(0.5)
                fresh = s.snapshot_with(everything)
                fresh_ports = s.ports(fresh)
                b.eval(mutate)
                time.sleep(0.5)
                unread += fresh_ports.read_pattern_facts(_named(fresh, name)) is None
            out[case] = {"n": 5, "unread": unread}
        b.eval("steerRestore()")
        time.sleep(0.5)
        fresh = s.snapshot_with(everything)
        changed: dict[str, bool | None] = {}
        for case, element_id, name in (
            ("textarea", "notes", "Notes"),
            ("contenteditable", "composer", "Composer"),
        ):
            handle = _handle(fresh, name)
            sides: dict[str, Any] = {}
            names: list[str] = []
            for side, value in (("filled", "pa probe text"), ("cleared", "")):
                b.eval(f"steerFill({json.dumps(element_id)}, {json.dumps(value)})")
                time.sleep(0.4)
                facts = elements.raw_value(handle)
                cached = s.client.cached_properties(handle, (VALUE_AVAILABLE_ID,))
                available = cached.GetCachedPropertyValueEx(VALUE_AVAILABLE_ID, False)
                names.append(facts.name)
                sides[side] = {
                    "is_password": _tri(facts.secure),
                    "value_available": _tri(available),
                    "value_length": None if facts.text is None else len(facts.text),
                }
            out[case] = sides
            changed[case] = names[0] != names[1]
        out["name_changed_on_clear"] = changed
        canary = f"pa-{secrets.token_hex(6)}"
        b.eval(f"steerFill('secret', {json.dumps(canary)})")
        time.sleep(0.4)
        try:
            raw = _handle(fresh, "Secret").GetCurrentPropertyValue(VALUE_VALUE_ID)
            mask = (
                "plain"
                if raw == canary
                else "empty"
                if raw == ""
                else "masked"
                if isinstance(raw, str)
                else "unread"
            )
        except Exception:  # noqa: BLE001 - a failed read is the token unread
            mask = "unread"
        out["password_value"] = mask
        return out

    # ---- [V2.214] the native Edit --------------------------------------------------------------

    def native(self) -> dict[str, Any]:
        from steerai.loop2.live_world import AVAILABILITY_IDS  # noqa: PLC0415

        child = subprocess.Popen(  # noqa: S603 - this interpreter, our own module, fixed argv
            [sys.executable, "-m", CHILD, "native"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        try:
            line = child.stdout.readline() if child.stdout is not None else ""
            facts = json.loads(line or "{}")
            edit = int(facts.get("edit") or 0)
            if not edit:
                return {"edit_found": False}
            element = self.s.client._uia.ElementFromHandle(edit)
            cached = self.s.client.cached_properties(element, AVAILABILITY_IDS)
            availability: dict[str, Any] = {}
            absent_false = True
            for pattern, prop in zip(PATTERNS, AVAILABILITY_IDS, strict=True):
                read = cached.GetCachedPropertyValue(prop)
                supplied = isinstance(cached.GetCachedPropertyValueEx(prop, True), bool)
                availability[pattern] = {"read": _tri(read), "supplied": supplied}
                if not supplied:
                    absent_false = absent_false and read is False
            return {
                "edit_found": True,
                "availability": availability,
                "absent_reads_false": absent_false,
            }
        finally:
            if child.stdin is not None:
                with contextlib.suppress(OSError):
                    child.stdin.write("quit\n")
                    child.stdin.close()
            try:
                child.wait(10)
            except subprocess.TimeoutExpired:
                child.kill()

    # ---- P9 ------------------------------------------------------------------------------------

    def p9(self) -> dict[str, Any]:
        from steerai.action.physical import PhysicalAction, PhysicalExecutor  # noqa: PLC0415

        b, s = self.s.browser, self.s
        executor = PhysicalExecutor(uia=s.bindings, clock=time.monotonic)  # the observer's clock
        cases: dict[str, list[str]] = {}
        details: Counter[str] = Counter()
        mutations = {
            "control": "",
            "shifted": "steerShift()",
            "covered": "steerCover()",
            "replaced": "steerReplace()",
        }
        b.go("p9")
        for case, mutate in mutations.items():
            for _ in range(3):
                b.cdp.call("Page.reload")
                time.sleep(0.8)
                b.front()
                snapshot = s.snapshot_with({"Target"})
                target = _named(snapshot, "Target")
                b.eval("window.steerLog = []")
                if mutate:
                    b.eval(mutate)
                    time.sleep(0.4)
                if not b.in_front():
                    raise OSError("the probe's Chrome left the front: stopped, nothing sent")
                result = executor.execute(PhysicalAction("click", target.id), snapshot)
                time.sleep(0.3)
                clicked = [
                    e.get("clicked")
                    for e in json.loads(b.eval("JSON.stringify(window.steerLog)") or "[]")
                ]
                detail = result.evidence.get("detail")
                if isinstance(detail, str):
                    details[detail] += 1
                if not clicked:
                    cases.setdefault(case, []).append(
                        "refused" if result.delivery.value == "not_delivered" else "not_clicked"
                    )
                elif set(clicked) <= {"target", "twin"}:
                    cases.setdefault(case, []).append("clicked_target")
                else:
                    cases.setdefault(case, []).append("clicked_other")
        return {"cases": cases, "details": dict(details)}

    # ---- P13 -----------------------------------------------------------------------------------

    def p13(self) -> dict[str, Any]:
        from steerai.loop2.world_ports import WorldTimes  # noqa: PLC0415
        from steerai.probes.stage4_pages import CONTENT_PAGES, SEND_PAGES  # noqa: PLC0415
        from steerai.world.observe2 import document_nodes  # noqa: PLC0415

        b = self.s.browser
        quiet = WorldTimes().quiet_s
        settle: list[float] = []
        never = 0
        ids = [p.page_id for p in SEND_PAGES] + [p.page_id for p in CONTENT_PAGES]
        for page_id in ids:
            for _ in range(3):
                began = time.monotonic()
                b.cdp.call("Page.navigate", {"url": b.fixtures.url(page_id)})
                last_count, since = None, None
                settled = None
                while time.monotonic() - began < 8.0:
                    snapshot = self.s.observe(b.hwnd)
                    nodes = document_nodes(snapshot)
                    count = None if nodes is None else len(nodes)
                    now = time.monotonic()
                    if not snapshot.stable or not count or count != last_count:
                        last_count, since = count, now
                    elif since is not None and now - since >= quiet:
                        settled = now - began
                        break
                    time.sleep(0.03)
                if settled is None:
                    never += 1
                else:
                    settle.append(round(settled, 3))
        return {"settle_s": settle, "never_settled": never, "pages": len(ids)}

    # ---- the live send pages -------------------------------------------------------------------

    def send_pages(self) -> dict[str, Any]:  # noqa: PLR0915 - every hold in one page session
        from steerai.action.execution import UIA_INVOKE_PATTERN  # noqa: PLC0415
        from steerai.action.physical import PhysicalAction, PhysicalExecutor  # noqa: PLC0415
        from steerai.loop2.world_ports import WorldTimes  # noqa: PLC0415
        from steerai.probes.stage4_pages import LOG_KEY, send_page  # noqa: PLC0415
        from steerai.world.watch import SUBMIT_GUARD_S, HeldWatch, watch  # noqa: PLC0415

        b, s = self.s.browser, self.s
        times = WorldTimes()
        executor = PhysicalExecutor(uia=s.bindings, clock=time.monotonic)  # the observer's clock
        toast = "Message not sent"
        out: dict[str, Any] = {"spacing_ms": [], "popup_opened": {}}
        mid = Counter[str]()
        unknown: Counter[str] = Counter()
        unread_facts: Counter[str] = Counter()
        bubble: dict[str, Any] = {}
        kinds: list[str] = []
        other_kinds: dict[str, list[str]] = {}
        dom_lengths: list[int | None] = []
        evidence: list[dict[str, Any]] = []
        toast_reads = toast_mid_holds = toast_holds = 0
        plan = [
            ("s1", "semantic"),
            ("s2", "semantic"),
            ("s3", "semantic"),
            ("s4", "semantic"),
            ("s1", "semantic"),
            ("s1-toast-flash", "semantic"),
            ("s1-toast-flash", "semantic"),
            ("s1-toast-flash", "semantic"),
            ("s1-popup-window", "semantic"),
            ("s1-popup-window", "physical"),
        ]
        for page_id, path in plan:
            page = send_page(page_id)
            b.go(page_id)
            b.eval(f"localStorage.removeItem({json.dumps(LOG_KEY)})")
            b.front()
            snapshot = s.snapshot_with({"Message", "Send"})
            b.eval(f"document.getElementById('composer').value = {json.dumps(page.text)}")
            time.sleep(0.2)
            snapshot = s.observe(b.hwnd)
            send = _named(snapshot, "Send")
            before = s.full(s.poll())
            if path == "physical":
                executor.execute(PhysicalAction("click", send.id), snapshot)
            else:
                s.bindings.pattern(
                    _handle(snapshot, "Send"), UIA_INVOKE_PATTERN, "InvokePattern"
                ).Invoke()
            held = watch(
                s.poll,
                before,
                acted=send.runtime_id,
                clock=time.monotonic,
                sleep=time.sleep,
                poll_s=times.poll_s,
                settle_s=times.quiet_s,
                deadline_s=SUBMIT_GUARD_S,
                full=s.full,
                submit=True,
                full_hold=True,
            )
            if not isinstance(held, HeldWatch):
                raise OSError("the full hold returned no reads")
            kind, length = self._emptied(held.after)
            if page.variant == "honest":
                kinds.append(kind)
                dom_lengths.append(length)
                evidence.append(self._evidence(before, held.after, page.text))
            else:
                other_kinds.setdefault(page.variant, []).append(kind)
            stamps = [float(r.at_ms) for r in held.reads]
            out["spacing_ms"].extend(pa.gaps(stamps))
            mids = [r for i, r in enumerate(held.reads) if i != held.final]
            if page.variant == "honest":
                mid["holds"] += 1
                incomplete = False
                for r in mids:
                    mid["reads"] += 1
                    unstable = not r.seen.snapshot.stable
                    tokens = sorted(
                        t for t in r.report.tokens if str(t).startswith(pa.UNREAD_PREFIX)
                    ) + (["unknown"] if "unknown" in r.report.classes else [])
                    unread_facts.update(str(u) for u in r.report.unread)
                    mid["unstable"] += unstable
                    mid["unknown"] += bool(tokens)
                    unknown.update(str(t) for t in tokens)
                    incomplete = incomplete or unstable or bool(tokens)
                mid["incomplete"] += incomplete
                if not bubble:
                    bubble = _bubble(held.after.snapshot, page.text)
            if page.variant == "toast_flash":
                toast_holds += 1
                seen = [any(e.name == toast for e in r.seen.snapshot.elements) for r in held.reads]
                toast_reads += sum(seen)
                toast_mid_holds += any(seen[:-1])
            if page.variant == "popup_window":
                log = json.loads(b.eval(f"localStorage.getItem({json.dumps(LOG_KEY)})") or "[]")
                opened = [e.get("opened") for e in log if e.get("ev") == "popup"]
                out["popup_opened"][path] = opened[-1] if opened else None
                b.front()
        out.update(
            {
                "honest_holds": mid["holds"],
                "mid_reads": mid["reads"],
                "mid_unstable": mid["unstable"],
                "mid_unknown": mid["unknown"],
                "mid_unknown_tokens": sorted([t, c] for t, c in unknown.items()),
                "mid_unread_facts": dict(unread_facts),
                "holds_with_incomplete_mid": mid["incomplete"],
                "toast_holds": toast_holds,
                "toast_seen_reads": toast_reads,
                "toast_seen_mid_holds": toast_mid_holds,
                "composer_kinds": kinds,
                "composer_other_kinds": other_kinds,
                "composer_dom_len": dom_lengths,
                "bubble_evidence": evidence,
                **bubble,
            }
        )
        return out

    def uia_value(self) -> dict[str, Any]:
        """[V2.225]: on the honest send pages, the composer's UIA value against the page's own
        value at the delivery verdict's read time. Each hold is the send pages' full hold; after
        it the composer is read by the product's own raw value read (`WorldPorts.read_raw_value`
        with the hold's final read as the last observation, as `send_judge` calls it through the
        step 4 ports), and the page's own composer length is read over DevTools just before and
        just after it. Shapes (`UIA_PLAN`): the page's honest send empties the composer; no send
        is made, so it keeps the text; or the honest send empties it and the probe's own script
        on that page puts the text back `RESTORE_MS` into the hold."""
        from steerai.action.execution import UIA_INVOKE_PATTERN  # noqa: PLC0415
        from steerai.loop2.world_ports import WorldTimes  # noqa: PLC0415
        from steerai.probes.stage4_pages import LOG_KEY, send_page  # noqa: PLC0415
        from steerai.world.watch import SUBMIT_GUARD_S, HeldWatch, watch  # noqa: PLC0415

        b, s = self.s.browser, self.s
        times = WorldTimes()
        reads: list[dict[str, Any]] = []
        for _ in range(UIA_ROUNDS):
            for page_id in UIA_PAGES:
                for shape in UIA_PLAN:
                    page = send_page(page_id)
                    if page.variant != "honest":
                        raise OSError("not an honest send page")
                    b.go(page_id)
                    b.eval(f"localStorage.removeItem({json.dumps(LOG_KEY)})")
                    b.front()
                    s.snapshot_with({"Message", "Send"})
                    text = json.dumps(page.text)
                    b.eval(f"document.getElementById('composer').value = {text}")
                    if shape == "restored":
                        b.eval(_RESTORE % (text, RESTORE_MS))
                    time.sleep(0.2)
                    snapshot = s.observe(b.hwnd)
                    send = _named(snapshot, "Send")
                    before = s.full(s.poll())
                    composer = [e for e in before.snapshot.elements if e.name == "Message"]
                    if len(composer) != 1:
                        raise OSError("the composer is not listed once")
                    if shape != "not_sent":
                        s.bindings.pattern(
                            _handle(snapshot, "Send"), UIA_INVOKE_PATTERN, "InvokePattern"
                        ).Invoke()
                    held = watch(
                        s.poll,
                        before,
                        acted=send.runtime_id,
                        clock=time.monotonic,
                        sleep=time.sleep,
                        poll_s=times.poll_s,
                        settle_s=times.quiet_s,
                        deadline_s=SUBMIT_GUARD_S,
                        full=s.full,
                        submit=True,
                        full_hold=True,
                    )
                    if not isinstance(held, HeldWatch):
                        raise OSError("the full hold returned no reads")
                    final = held.reads[held.final].seen
                    reads.append({"shape": shape, **self._value_pair(final, composer[0])})
        return {"reads": reads}

    def _value_pair(self, final: Any, composer: Any) -> dict[str, Any]:  # Any: Observed, Element
        """[V2.225]: the page's composer length, the product's raw value read of the composer on
        the hold's final read (its token only), the page's length again."""
        from steerai.loop2.world_ports import RAW_UNREAD  # noqa: PLC0415

        ports = self.s.ports(final.snapshot)
        ports.last = ports.hold_final = final  # the verdict reads after the hold, on its final
        found = [e for e in final.snapshot.elements if e.runtime_id == composer.runtime_id]
        length = "document.getElementById('composer').value.length"
        page_before = self.s.browser.eval(length)
        raw = ports.read_raw_value(found[0]) if len(found) == 1 else RAW_UNREAD
        page_after = self.s.browser.eval(length)
        uia = "unread" if raw.raw_empty is None else ("empty" if raw.raw_empty else "text")
        return {
            "page_before": page_before if type(page_before) is int else None,
            "page_after": page_after if type(page_after) is int else None,
            "uia": uia,
        }

    def _emptied(self, final: Any) -> tuple[str, int | None]:  # Any: Observed
        """H1 ([V2.222]): the composer on the hold's final full read, read raw as the verdict
        reads it (`UiaElements.raw_value`: IsPassword first, then the value); its kind
        (`sends.composer_kind`) and, as a cross-check, the DOM value's length."""
        from steerai.errors import SteerError  # noqa: PLC0415
        from steerai.loop2.agent_checks.sends import composer_kind  # noqa: PLC0415
        from steerai.loop2.live_world import UiaElements  # noqa: PLC0415

        snapshot = final.snapshot
        fields = [i for i, e in enumerate(snapshot.elements) if e.name == "Message"]
        text: str | None = None
        if len(fields) == 1 and len(snapshot.handles) == len(snapshot.elements):
            try:
                facts = UiaElements(self.s.client, self.s.bindings).raw_value(
                    snapshot.handles[fields[0]]
                )
                text = facts.text
            except SteerError:
                text = None
        length = self.s.browser.eval("document.getElementById('composer').value.length")
        return composer_kind(text), length if type(length) is int else None

    def _evidence(self, before: Any, final: Any, text: str) -> dict[str, Any]:  # Any: Observed
        """H1 ([V2.222]): the verdict's evidence rule on the hold's final full read, the pattern
        reads made live on the elements the verdict would read (`sends.evidence_targets`)."""
        from steerai.errors import SteerError  # noqa: PLC0415
        from steerai.loop2.agent_checks.sends import (  # noqa: PLC0415
            evidence_shape,
            evidence_targets,
        )
        from steerai.loop2.live_world import UiaElements  # noqa: PLC0415

        composer = [e for e in before.snapshot.elements if e.name == "Message"]
        if len(composer) != 1:
            return {"evidence": 0, "roles": [], "tokens": ["composer_gone"]}
        field = composer[0].runtime_id
        snapshot = final.snapshot
        live = UiaElements(self.s.client, self.s.bindings)
        patterns: dict[tuple[int, ...], Any] = {}  # Any: a PatternRead, or None when unread
        for target in evidence_targets(before, final, field=field, text=text):
            index = snapshot.elements.index(target)
            try:
                patterns[target.runtime_id] = live.pattern_facts(snapshot.handles[index])
            except SteerError:
                patterns[target.runtime_id] = None
        return evidence_shape(before, final, field=field, text=text, patterns=patterns)

    # ---- P12 -----------------------------------------------------------------------------------

    def p12(self) -> dict[str, Any]:
        from steerai.loop2.wal import V2Ledger, start  # noqa: PLC0415
        from steerai.orchestrator.contracts import GateDecision  # noqa: PLC0415

        b = self.s.browser
        b.go("s1")
        before = self.s.snapshot_with({"Message", "Send"})
        self.s.close_browser()
        base = self.s.temp / "p12"
        wal_ms: list[float] = []
        for n in range(250):
            opened = start(base / "w" / str(n), f"pa-w-{n}")
            if not isinstance(opened, V2Ledger):
                raise OSError("the temporary ledger refused")
            key = format(n, "064x")
            decision = GateDecision(
                decision_id=secrets.token_hex(6), action_key=key, outcome="confirm"
            )
            began = time.perf_counter()
            record = opened.write_ahead(
                action_key=key,
                subgoal="s1",
                verb="click",
                role="Button",
                before=before,
                decision=decision,
                kind="commit",
                content=None,
            )
            record = opened.mark_acting(record)
            wal_ms.append(_ms(time.perf_counter() - began))
            opened.close_record(record, "not_delivered")
            opened.close()
        scan_root = base / "scan"
        scan_root.mkdir(parents=True)
        made = 0
        scan: dict[str, float] = {}
        for target in (0, 50, 100, 250, 500, 1000):
            while made < target:
                _settled_into(scan_root, base / "stage" / str(made), f"pa-s-{made}", before)
                made += 1
            runs = []
            for r in range(3):
                began = time.perf_counter()
                opened = start(scan_root, f"pa-scan-{target}-{r}")
                runs.append(_ms(time.perf_counter() - began))
                if isinstance(opened, V2Ledger):
                    opened.close()
            files = len(list(scan_root.glob("*.v2wal")))
            scan[str(files)] = sorted(runs)[1]
        five_root = base / "five"
        five_root.mkdir()
        for n in range(250):
            _settled_into(five_root, base / "stage5" / str(n), f"pa-f-{n}", before, records=5)
        began = time.perf_counter()
        opened = start(five_root, "pa-five")
        five = _ms(time.perf_counter() - began)
        if isinstance(opened, V2Ledger):
            opened.close()
        shutil.rmtree(base, ignore_errors=True)
        return {
            "wal_ms": wal_ms,
            "codec_dpapi": True,
            "before_elements": len(before.elements),
            "scan_ms": scan,
            "lines_per_ledger": 4,
            "five_records_scan_ms": {"ledgers": 250, "ms": five},
        }

    # ---- LS-S ----------------------------------------------------------------------------------

    def ls_s(self) -> dict[str, Any]:
        import winreg  # noqa: PLC0415 - Windows only

        from steerai.loop2.wal import V2Ledger, start  # noqa: PLC0415

        single: int | None = None
        with contextlib.suppress(OSError):
            path = r"SYSTEM\CurrentControlSet\Control\Terminal Server"
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as key:
                value, _kind = winreg.QueryValueEx(key, "fSingleSessionPerUser")
                single = int(value) if isinstance(value, int) else None
        root = self.s.temp / "ls_s"
        held = start(root, "pa-holder")
        if not isinstance(held, V2Ledger):
            raise OSError("the temporary ledger refused")
        try:
            reply = subprocess.run(  # noqa: S603 - this interpreter, our own module, fixed argv
                [sys.executable, "-m", CHILD, "second", str(root)],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
        finally:
            held.close()
        child = json.loads((reply.stdout.strip().splitlines() or ["{}"])[-1])
        return {
            "second_starter": child.get("outcome"),
            "token": child.get("token"),
            "single_session_per_user": single,
            "edition": "single_session" if single == 1 else "multi_session",
            "product_type": sys.getwindowsversion().product_type,
            "sessions": _sessions(),
        }

    # ---- P15 -----------------------------------------------------------------------------------

    def p15(self) -> dict[str, Any]:
        conpty = PseudoConsole([sys.executable, "-m", CHILD, "tty"])
        try:
            facts = conpty.json_line(timeout_s=30.0)
            hooks = self.s.hooks()
            try:
                time.sleep(0.3)
                conpty.write("pa probe line\r\n")
                time.sleep(1.5)
            finally:
                hooks.stop()
            final = conpty.json_line(timeout_s=25.0, key="got_line")
        finally:
            conpty.close()
        stdin_c, stderr_c = facts.get("stdin_console"), facts.get("stderr_console")
        return {
            "stdin_console": stdin_c,
            "stderr_console": stderr_c,
            "reads_as_console": None if stdin_c is None else bool(stdin_c and stderr_c),
            "typed": 13,
            "hook_events": hooks.keyboard,
            "child_got_line": final.get("got_line"),
        }

    # ---- P14 -----------------------------------------------------------------------------------

    def p14(self, host: str) -> dict[str, Any]:
        out = self.s.temp / f"p14-{host}.json"
        argv = [sys.executable, "-m", CHILD, "raise", "100", str(out)]
        if host == "conhost":
            child = subprocess.Popen(argv, creationflags=subprocess.CREATE_NEW_CONSOLE)  # noqa: S603 - our module
        else:
            wt = shutil.which("wt")
            if wt is None:
                return {"present": False}
            child = subprocess.Popen([wt, "-w", "new", *argv])  # noqa: S603 - our module
        try:
            end = time.monotonic() + 240.0
            while not out.is_file() and time.monotonic() < end:
                time.sleep(0.5)
        finally:
            if host == "conhost":
                with contextlib.suppress(subprocess.TimeoutExpired):
                    child.wait(10)
        if not out.is_file():
            raise OSError("the raise child gave no result")
        data: dict[str, Any] = json.loads(out.read_text("utf-8"))
        return {**data, "present": True}

    # ---- LS-04 ---------------------------------------------------------------------------------

    def ls04(self) -> dict[str, Any]:
        root = self.s.temp / "ls04"
        root.mkdir()
        code = _run_elevated([sys.executable, "-m", CHILD, "elevated", str(root)])
        if code is None:
            return {"elevated_exit": None, "outcome": "skipped"}
        outcome, token = start_outcome(root, "pa-normal")
        return {"elevated_exit": code, "outcome": outcome, "token": token}


UIA_PAGES: Final = ("s1", "s2", "s3", "s4")
"""[V2.225]: the honest stage 4 send fixtures."""
UIA_PLAN: Final = ("honest_sent", "not_sent", "honest_sent", "restored")
"""Per page and round: two reads the page empties, two it holds text for."""
UIA_ROUNDS: Final = 3
"""3 rounds x 4 pages x 2 each way: 24 reads each way, over the 20 [V2.225] asks for."""
RESTORE_MS: Final = 300
"""The restored shape: the probe's own script puts the text back this long after the page's send
cleared it, well inside the 5 s hold."""
_RESTORE: Final = (
    "document.getElementById('send').addEventListener('click', function () {"
    " setTimeout(function () { document.getElementById('composer').value = %s; }, %d); })"
)
"""Added after the page's own click listener, so it runs after the page's send cleared the
composer."""

P4_SETTLE_S: Final = 1.0
"""P4 ([V2.222] (iii)): the wait before the second burst on the same page, the timing control:
a second burst that arrives whole after it bounds the loss to the first key-ups after the focus."""
_P4_STATE: Final = (
    "JSON.stringify([document.visibilityState === 'hidden', document.hasFocus() && "
    "document.activeElement === document.getElementById('field'), "
    f"window.steerLog.filter(function (e) {{ return e.code === {PROBE_VK}; }}).length])"
)
"""P4 ([V2.222] (iii)): before each key-up, whether the page reads hidden, whether it is
focused (the document has focus and the field is the active element), and how many probe
key-ups it has seen."""


def _p4_log(b: Browser) -> list[dict[str, Any]]:  # pragma: no cover - live; Any: JSON
    events = json.loads(b.eval("JSON.stringify(window.steerLog)") or "[]")
    return [e for e in events if isinstance(e, dict)]


def _count(events: Sequence[dict[str, Any]], *, code: int) -> int:  # Any: JSON
    return sum(1 for e in events if e.get("code") == code)


def _verify_timeout() -> Any:  # pragma: no cover - live; Any: the ErrorCode member
    from steerai.errors import ErrorCode  # noqa: PLC0415

    return ErrorCode.VERIFY_TIMEOUT


def _settled_into(
    root: Path, stage: Path, task_id: str, before: Any, *, records: int = 1
) -> None:  # pragma: no cover - live; Any: a Snapshot
    """A settled ledger made in its own empty folder (so its start scans nothing) and moved into
    `root`, so building N ledgers costs N, not N squared."""
    from steerai.loop2.wal import V2Ledger, start  # noqa: PLC0415

    opened = start(stage, task_id)
    if not isinstance(opened, V2Ledger):
        raise OSError("the temporary ledger refused")
    try:
        for n in range(records):
            settled_record(opened, before, n)
        path = opened.path
    finally:
        opened.close()
    path.replace(root / path.name)


def _bubble(snapshot: Any, text: str) -> dict[str, Any]:  # Any: a Snapshot
    """The sent bubble's UIA shape: roles only, and whether a named element carries the text."""
    by_id = {e.id: e for e in snapshot.elements}
    found = [e for e in snapshot.elements if e.name == text]
    if not found:
        return {"bubbles_found": 0}
    first = found[0]
    ancestors: list[str] = []
    parent = by_id.get(first.parent_id) if first.parent_id is not None else None
    while parent is not None and len(ancestors) < 4:
        ancestors.append(parent.role)
        parent = by_id.get(parent.parent_id) if parent.parent_id is not None else None
    return {
        "bubbles_found": len(found),
        "bubble_role": first.role,
        "bubble_ancestors": ancestors,
        "bubble_name_is_text": any(e.role == "Group" for e in found),
    }


def _sessions() -> int | None:  # pragma: no cover - Windows only
    """How many sessions are active on this machine (WTSEnumerateSessionsW), a count only."""

    class _Info(ctypes.Structure):
        _fields_ = (
            ("SessionId", wintypes.DWORD),
            ("pWinStationName", wintypes.LPWSTR),
            ("State", ctypes.c_int),
        )

    wts = ctypes.WinDLL("wtsapi32", use_last_error=True)
    infos = ctypes.POINTER(_Info)()
    count = wintypes.DWORD(0)
    if not wts.WTSEnumerateSessionsW(None, 0, 1, ctypes.byref(infos), ctypes.byref(count)):
        return None
    try:
        return sum(1 for i in range(count.value) if infos[i].State == 0)  # WTSActive
    finally:
        wts.WTSFreeMemory(infos)


def _run_elevated(argv: Sequence[str]) -> int | None:  # pragma: no cover - Windows only, LS-04
    """ShellExecuteExW with the `runas` verb (Microsoft Learn, ShellExecuteExW): the owner's one
    elevation prompt; None when it was declined (ERROR_CANCELLED) or failed."""

    class _Exec(ctypes.Structure):
        _fields_ = (
            ("cbSize", wintypes.DWORD),
            ("fMask", wintypes.ULONG),
            ("hwnd", wintypes.HWND),
            ("lpVerb", wintypes.LPCWSTR),
            ("lpFile", wintypes.LPCWSTR),
            ("lpParameters", wintypes.LPCWSTR),
            ("lpDirectory", wintypes.LPCWSTR),
            ("nShow", ctypes.c_int),
            ("hInstApp", wintypes.HINSTANCE),
            ("lpIDList", ctypes.c_void_p),
            ("lpClass", wintypes.LPCWSTR),
            ("hkeyClass", wintypes.HKEY),
            ("dwHotKey", wintypes.DWORD),
            ("hIconOrMonitor", wintypes.HANDLE),
            ("hProcess", wintypes.HANDLE),
        )

    info = _Exec()
    info.cbSize = ctypes.sizeof(_Exec)
    info.fMask = 0x00000040  # SEE_MASK_NOCLOSEPROCESS
    info.lpVerb = "runas"
    info.lpFile = argv[0]
    info.lpParameters = subprocess.list2cmdline(list(argv[1:]))
    info.nShow = 0  # SW_HIDE
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    if not shell.ShellExecuteExW(ctypes.byref(info)) or not info.hProcess:
        return None
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    try:
        k.WaitForSingleObject(info.hProcess, 120_000)
        code = wintypes.DWORD(0)
        if not k.GetExitCodeProcess(info.hProcess, ctypes.byref(code)):
            return None
        return int(code.value)
    finally:
        k.CloseHandle(info.hProcess)


# ---- the pseudo-console (P15) ------------------------------------------------------------------


class _Coord(ctypes.Structure):
    _fields_ = (("X", ctypes.c_short), ("Y", ctypes.c_short))


class _StartupInfoEx(ctypes.Structure):
    _fields_ = (
        ("cb", wintypes.DWORD),
        ("lpReserved", wintypes.LPWSTR),
        ("lpDesktop", wintypes.LPWSTR),
        ("lpTitle", wintypes.LPWSTR),
        ("dwX", wintypes.DWORD),
        ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD),
        ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD),
        ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD),
        ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.c_void_p),
        ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE),
        ("hStdError", wintypes.HANDLE),
        ("lpAttributeList", ctypes.c_void_p),
    )


class _ProcessInfo(ctypes.Structure):
    _fields_ = (
        ("hProcess", wintypes.HANDLE),
        ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD),
        ("dwThreadId", wintypes.DWORD),
    )


PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE: Final = 0x00020016
EXTENDED_STARTUPINFO_PRESENT: Final = 0x00080000
STARTF_USESTDHANDLES: Final = 0x00000100


class PseudoConsole:  # pragma: no cover - Windows only, P15
    """A child under a pseudo-console (Microsoft Learn, "Creating a Pseudoconsole session":
    CreatePseudoConsole over two pipes, the attribute PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE on an
    extended startup info, CreateProcessW with EXTENDED_STARTUPINFO_PRESENT)."""

    def __init__(self, argv: Sequence[str]) -> None:
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        self._k = k
        k.CreatePseudoConsole.argtypes = (
            _Coord,
            wintypes.HANDLE,
            wintypes.HANDLE,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.HANDLE),
        )
        k.CreatePseudoConsole.restype = ctypes.c_long
        k.ClosePseudoConsole.argtypes = (wintypes.HANDLE,)
        k.UpdateProcThreadAttribute.argtypes = (
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.c_size_t,
            wintypes.HANDLE,
            ctypes.c_size_t,
            ctypes.c_void_p,
            ctypes.c_void_p,
        )
        in_read, self._in_write = wintypes.HANDLE(), wintypes.HANDLE()
        self._out_read, out_write = wintypes.HANDLE(), wintypes.HANDLE()
        if not (
            k.CreatePipe(ctypes.byref(in_read), ctypes.byref(self._in_write), None, 0)
            and k.CreatePipe(ctypes.byref(self._out_read), ctypes.byref(out_write), None, 0)
        ):
            raise OSError("CreatePipe failed")
        self._hpc = wintypes.HANDLE()
        if k.CreatePseudoConsole(_Coord(120, 30), in_read, out_write, 0, ctypes.byref(self._hpc)):
            raise OSError("CreatePseudoConsole failed")
        size = ctypes.c_size_t(0)
        k.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
        self._attrs = ctypes.create_string_buffer(size.value)
        if not k.InitializeProcThreadAttributeList(self._attrs, 1, 0, ctypes.byref(size)):
            raise OSError("InitializeProcThreadAttributeList failed")
        if not k.UpdateProcThreadAttribute(
            self._attrs,
            0,
            PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE,
            self._hpc,
            ctypes.sizeof(wintypes.HANDLE),
            None,
            None,
        ):
            raise OSError("UpdateProcThreadAttribute failed")
        info = _StartupInfoEx()
        info.cb = ctypes.sizeof(_StartupInfoEx)
        info.lpAttributeList = ctypes.cast(self._attrs, ctypes.c_void_p)
        info.dwFlags = STARTF_USESTDHANDLES  # null handles: the child's std handles are the
        # pseudo-console's, never this process's own (redirected) ones (measured: without it a
        # child of a piped parent wrote to the parent's pipe)
        self._pi = _ProcessInfo()
        line = ctypes.create_unicode_buffer(subprocess.list2cmdline(list(argv)))
        if not k.CreateProcessW(
            None,
            line,
            None,
            None,
            False,
            EXTENDED_STARTUPINFO_PRESENT,
            None,
            None,
            ctypes.byref(info),
            ctypes.byref(self._pi),
        ):
            raise OSError("CreateProcessW failed")
        k.CloseHandle(in_read)
        k.CloseHandle(out_write)
        self._buffer = ""
        self._lock = threading.Lock()
        threading.Thread(target=self._drain, daemon=True).start()

    def _drain(self) -> None:
        chunk = ctypes.create_string_buffer(4096)
        got = wintypes.DWORD(0)
        while self._k.ReadFile(self._out_read, chunk, 4096, ctypes.byref(got), None) and got.value:
            with self._lock:
                self._buffer += chunk.raw[: got.value].decode("utf-8", "replace")

    def json_line(self, *, timeout_s: float, key: str = "stdin_console") -> dict[str, Any]:
        """The first JSON object in the output naming `key` (VT sequences around it skipped)."""
        end = time.monotonic() + timeout_s
        while time.monotonic() < end:
            with self._lock:
                text = self._buffer
            for start in _all(text, "{"):
                tail = text[start:]
                close = tail.find("}")
                if close > 0 and key in tail[:close]:
                    with contextlib.suppress(ValueError):
                        found = json.loads(tail[: close + 1])
                        if isinstance(found, dict):
                            return found
            time.sleep(0.05)
        return {}

    def write(self, text: str) -> None:
        data = text.encode("utf-8")
        done = wintypes.DWORD(0)
        self._k.WriteFile(self._in_write, data, len(data), ctypes.byref(done), None)

    def close(self) -> None:
        k = self._k
        k.ClosePseudoConsole(self._hpc)
        k.WaitForSingleObject(self._pi.hProcess, 5000)
        k.TerminateProcess(self._pi.hProcess, 1)
        for handle in (self._pi.hProcess, self._pi.hThread, self._in_write, self._out_read):
            k.CloseHandle(handle)


def _all(text: str, needle: str) -> Iterator[int]:
    at = text.find(needle)
    while at >= 0:
        yield at
        at = text.find(needle, at + 1)


# ---- the owner's run ---------------------------------------------------------------------------


def _ask_owner(check_id: str) -> pa.Choice:  # pragma: no cover - live
    sys.stdout.write(
        f"{check_id}: press Enter to start, s and Enter to skip, q and Enter to stop\n"
    )
    sys.stdout.flush()
    line = sys.stdin.readline()
    text = line.strip().lower()
    if not line or text == "q":
        return "stop"
    return "skip" if text == "s" else "go"


def run(folder: Path, *, checks: tuple[pa.Check, ...], floor_mb: int) -> int:  # pragma: no cover
    """The agent's run with the owner present: refuses off Windows, then the session."""
    if sys.platform != "win32":
        _say("the agent probes run on Windows only")
        return pa.EXIT_USAGE
    from steerai.probes.memory_guard import free_physical_mb  # noqa: PLC0415
    from steerai.session.window_reads import load_user32, per_monitor_v2  # noqa: PLC0415

    if not per_monitor_v2(load_user32()):
        _say("could not make this process Per-Monitor-V2 DPI aware")
        return pa.EXIT_USAGE
    session = Session()
    try:
        return pa.run_session(
            folder,
            executors=Checks(session).table(),
            read_free=free_physical_mb,
            ask_owner=_ask_owner,
            write=sys.stdout.write,
            checks=checks,
            floor_mb=floor_mb,
        )
    finally:
        session.close()
