"""PA's child processes and ledger helpers. A child runs one closed command and prints one JSON
line of numbers, booleans and closed tokens:

    python -m steerai.loop2.agent_checks.child native        # a window with a native Edit
    python -m steerai.loop2.agent_checks.child raise <n> <out>   # P14, in a console it was given
    python -m steerai.loop2.agent_checks.child tty           # P15, under a pseudo-console
    python -m steerai.loop2.agent_checks.child elevated <root>   # LS-04, run elevated
    python -m steerai.loop2.agent_checks.child second <root>     # LS-S, a second starter

Every ledger root it is given is a temporary one the probe made (`probe.safe_root`); the
product's ledger root is never opened.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import secrets
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Sequence
from ctypes import wintypes
from pathlib import Path
from typing import Any, Final

from steerai.loop2.agent_checks.probe import safe_root
from steerai.loop2.record import StartRefusal
from steerai.loop2.wal import DPAPI, Codec, V2Ledger, WalError, start
from steerai.orchestrator.contracts import GateDecision
from steerai.world.elements import Element
from steerai.world.model import Snapshot

RAISE_MAX: Final = 1000
COMMANDS: Final = frozenset({"native", "tty", "raise", "elevated", "second"})


def parse_command(argv: Sequence[str]) -> tuple[str, str | None] | None:
    """The child's closed commands; anything else is None (the child then does nothing)."""
    if not argv or argv[0] not in COMMANDS:
        return None
    name, rest = argv[0], list(argv[1:])
    if name in {"native", "tty"}:
        return (name, None) if not rest else None
    if name == "raise":
        if len(rest) != 2 or not rest[0].isdigit() or not 0 < int(rest[0]) <= RAISE_MAX:
            return None
        return name, f"{int(rest[0])}|{rest[1]}"
    if len(rest) != 1:
        return None
    return name, rest[0]


# ---- ledgers in a temporary root ---------------------------------------------------------------


def plain_snapshot(elements: int = 20) -> Snapshot:
    """A neutral before-snapshot of `elements` buttons, for ledgers that only need a valid one."""
    items = [
        Element(i, 1, "Button", f"b{i}", (0, 0, 10, 10), runtime_id=(42, i))
        for i in range(elements)
    ]
    return Snapshot(
        id="pa",
        hwnd=1,
        process="pa.exe",
        title="pa",
        taken_at=0.0,
        elements=items,
        node_count=len(items),
        stable=True,
    )


def settled_record(ledger: V2Ledger, before: Snapshot, n: int) -> None:
    """One commit record written ahead, marked acting and closed done (a settled send)."""
    key = hashlib.sha256(f"pa-{n}-{secrets.token_hex(8)}".encode()).hexdigest()
    decision = GateDecision(decision_id=secrets.token_hex(6), action_key=key, outcome="confirm")
    record = ledger.write_ahead(
        action_key=key,
        subgoal="s1",
        verb="click",
        role="Button",
        before=before,
        decision=decision,
        kind="commit",
        content=None,
    )
    record = ledger.mark_acting(record)
    ledger.close_record(record, "delivered_verified")


def write_settled(
    root: Path, task_id: str, before: Snapshot, *, records: int = 1, codec: Codec = DPAPI
) -> Path:
    """A ledger of `records` settled sends under `root`; returns its file."""
    opened = start(root, task_id, codec=codec)
    if not isinstance(opened, V2Ledger):
        raise WalError("wal_unavailable", "the temporary root refused a settled ledger")
    try:
        for n in range(records):
            settled_record(opened, before, n)
        return opened.path
    finally:
        opened.close()


def start_outcome(
    root: Path, task_id: str, *, codec: Codec = DPAPI, root_wait_s: float | None = None
) -> tuple[str, str | None]:
    """A start on `root` as closed tokens: (`ledger` | `start_refusal` | `busy` |
    `closed_refusal` | `crash`, the refusal token or the error type's class)."""
    try:
        opened = (
            start(root, task_id, codec=codec)
            if root_wait_s is None
            else start(root, task_id, codec=codec, root_wait_s=root_wait_s)
        )
    except WalError as exc:
        token = str(exc.token)
        busy = token == "ledger_root_busy"  # noqa: S105 - a closed ledger token
        return ("busy" if busy else "closed_refusal"), token
    except Exception:  # noqa: BLE001 - the probe's question: anything else is a crash
        return "crash", None
    if isinstance(opened, StartRefusal):
        return "start_refusal", str(opened.token)
    opened.close()
    return "ledger", None


def _checked_root(text: str) -> Path:
    root = Path(text)
    if not root.is_absolute() or not safe_root(root, _local_app_data()):
        raise SystemExit(2)
    return root


def _local_app_data() -> Path | None:
    value = os.environ.get("LOCALAPPDATA")
    return Path(value) if value else None


# ---- the Windows children ----------------------------------------------------------------------

WS_OVERLAPPEDWINDOW: Final = 0x00CF0000
WS_VISIBLE: Final = 0x10000000
WS_CHILD: Final = 0x40000000
WS_BORDER: Final = 0x00800000
ES_AUTOHSCROLL: Final = 0x0080
PM_REMOVE: Final = 0x0001


def user32() -> Any:  # pragma: no cover - Windows only; Any: a ctypes DLL
    u = ctypes.WinDLL("user32", use_last_error=True)
    u.CreateWindowExW.argtypes = (
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        wintypes.HMENU,
        wintypes.HINSTANCE,
        wintypes.LPVOID,
    )
    u.CreateWindowExW.restype = wintypes.HWND
    u.DestroyWindow.argtypes = (wintypes.HWND,)
    u.SetForegroundWindow.argtypes = (wintypes.HWND,)
    u.GetForegroundWindow.restype = wintypes.HWND
    u.PeekMessageW.argtypes = (
        ctypes.POINTER(wintypes.MSG),
        wintypes.HWND,
        wintypes.UINT,
        wintypes.UINT,
        wintypes.UINT,
    )
    return u


def pump(u: Any, seconds: float) -> None:  # pragma: no cover - Windows only
    """Dispatch this thread's messages for `seconds`."""
    msg = wintypes.MSG()
    end = time.monotonic() + seconds
    while True:
        while u.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
            u.TranslateMessage(ctypes.byref(msg))
            u.DispatchMessageW(ctypes.byref(msg))
        if time.monotonic() >= end:
            return
        time.sleep(0.005)


def own_window(u: Any, *, edit: bool = False) -> tuple[int, int]:  # pragma: no cover - Windows
    """A visible top-level window of this process (and a native Edit in it)."""
    top = u.CreateWindowExW(
        0,
        "STATIC",
        "PA probe window",
        WS_OVERLAPPEDWINDOW | WS_VISIBLE,
        200,
        200,
        420,
        220,
        None,
        None,
        None,
        None,
    )
    if not top:
        raise OSError("CreateWindowEx failed")
    child = 0
    if edit:
        child = (
            u.CreateWindowExW(
                0,
                "EDIT",
                "",
                WS_CHILD | WS_VISIBLE | WS_BORDER | ES_AUTOHSCROLL,
                10,
                10,
                300,
                28,
                top,
                None,
                None,
                None,
            )
            or 0
        )
    return int(top), int(child)


def _stdin_closed() -> threading.Event:  # pragma: no cover - live
    done = threading.Event()

    def wait() -> None:
        sys.stdin.readline()
        done.set()

    threading.Thread(target=wait, daemon=True).start()
    return done


def _native() -> dict[str, Any]:  # pragma: no cover - Windows only
    u = user32()
    top, edit = own_window(u, edit=True)
    sys.stdout.write(json.dumps({"hwnd": top, "edit": edit, "pid": os.getpid()}) + "\n")
    sys.stdout.flush()
    done = _stdin_closed()
    while not done.is_set():
        pump(u, 0.05)
    u.DestroyWindow(top)
    return {"closed": True}


def _tty() -> dict[str, Any]:  # pragma: no cover - live, under the probe's pseudo-console
    from steerai.loop2.ask_console import is_console  # noqa: PLC0415

    facts: dict[str, Any] = {
        "stdin_console": is_console(sys.stdin),
        "stderr_console": is_console(sys.stderr),
    }
    sys.stdout.write(json.dumps(facts) + "\n")
    sys.stdout.flush()
    got: list[bool] = []

    def read() -> None:
        got.append(bool(sys.stdin.readline().strip()))

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    reader.join(20.0)
    facts["got_line"] = bool(got and got[0])  # never the line itself
    return facts


def _raise(trials: int) -> dict[str, Any]:  # pragma: no cover - Windows only, P14
    """P14 inside a console window the probe opened: the window in front at the start is that
    console; the target is this process's own window. Each trial puts the target in front, reads
    it in front (the ask's read), hands the foreground back to the console, waits for keys up and
    raises the target through `LiveStep4Reads.raise_window` over v1's rungs, every input tagged."""
    from steerai.action.actionability import process_integrity_level  # noqa: PLC0415
    from steerai.loop2.agent_checks.live import HookCounter  # noqa: PLC0415
    from steerai.loop2.live_world import LiveStep4Reads, scan_when_readable  # noqa: PLC0415
    from steerai.probes.win_input import (  # noqa: PLC0415
        acquire_foreground,
        ensure_per_monitor_v2,
        keys_down,
        use_extra_info,
    )
    from steerai.probes.windows import input_desktop_name  # noqa: PLC0415
    from steerai.session.window_reads import Win32WindowReads, load_user32  # noqa: PLC0415

    ensure_per_monitor_v2()
    tag = secrets.randbits(31) | 1
    use_extra_info(tag)
    u = user32()
    time.sleep(1.0)
    console = int(u.GetForegroundWindow() or 0)
    target, _ = own_window(u)
    pump(u, 0.5)
    reads = Win32WindowReads(load_user32())
    rungs: Counter[str] = Counter()

    def readable(hwnd: int) -> bool:
        pid = reads.process_of(hwnd)
        if pid is None:
            return False
        theirs, ours = process_integrity_level(pid), process_integrity_level(os.getpid())
        return theirs is not None and ours is not None and theirs <= ours

    def raise_to_front(hwnd: int) -> None:
        try:
            rungs[acquire_foreground(hwnd)] += 1
        except OSError:
            rungs["refused"] += 1
            raise

    live = LiveStep4Reads(
        keys_down=lambda: scan_when_readable(
            desktop=input_desktop_name,
            foreground=reads.foreground,
            readable=readable,
            scan=keys_down,
        ),
        foreground=reads.foreground,
        raise_to_front=raise_to_front,
        clock=time.monotonic,
        pause=lambda s: pump(u, s),
        windows=reads,
        bound_process=os.getpid,
        bracket_open=lambda: False,
    )
    hooks = HookCounter(tag)
    hooks.start()
    in_front = console_front = armed = 0
    try:
        for _ in range(trials):
            try:
                acquire_foreground(target)
            except OSError:
                continue
            pump(u, 0.05)
            armed += live.foreground(target)
            u.SetForegroundWindow(console)
            pump(u, 0.15)
            console_front += int(u.GetForegroundWindow() or 0) == console
            live.keys_released(0.5)
            in_front += live.raise_window(target)
            pump(u, 0.05)
    finally:
        hooks.stop()
        u.DestroyWindow(target)
    return {
        "trials": trials,
        "in_front": in_front,
        "armed": armed,
        "rungs": dict(rungs),
        "console_in_front": console_front,
        "untagged": hooks.untagged,
        "person": hooks.person,
    }


def _raise_to(arg: str) -> dict[str, Any]:  # pragma: no cover - Windows only, P14
    """`raise <n> <out>`: the result goes to `out` (a console host such as Windows Terminal
    hands no pipe back), a file under the probe's temporary folder."""
    count, _bar, out = arg.partition("|")
    result = _raise(int(count))
    _checked_root(out).write_text(json.dumps(result), encoding="utf-8")
    return result


def _elevated(root: Path) -> dict[str, Any]:  # pragma: no cover - live, LS-04
    write_settled(root, "pa-elevated", plain_snapshot())
    return {"written": True}


def _second(root: Path) -> dict[str, Any]:  # pragma: no cover - live, LS-S
    outcome, token = start_outcome(root, "pa-second")
    return {"outcome": outcome, "token": token}


def main(argv: Sequence[str] | None = None) -> int:  # pragma: no cover - live
    parsed = parse_command(list(sys.argv[1:] if argv is None else argv))
    if parsed is None:
        return 2
    name, arg = parsed
    run: dict[str, Callable[[], dict[str, Any]]] = {
        "native": _native,
        "tty": _tty,
        "raise": lambda: _raise_to(str(arg)),
        "elevated": lambda: _elevated(_checked_root(str(arg))),
        "second": lambda: _second(_checked_root(str(arg))),
    }
    out = run[name]()
    sys.stdout.write(json.dumps(out) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
