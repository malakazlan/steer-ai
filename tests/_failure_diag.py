"""The machine's state, added to a live test that fails on a UI Automation timeout (#602).

Two UIA_E_TIMEOUT failures in one Windows CI run, with passing Chrome tests between them, cannot
tell a loaded runner from one stalled Chrome. When a test fails with UIA_E_TIMEOUT
(0x80131505) or `perception_timeout` anywhere in its exception chain, this samples one second:
the CPU busy share (`GetSystemTimes`), the five processes that gained the most CPU time in it,
by image name only (toolhelp snapshot + `GetProcessTimes`), free physical memory
(`GlobalMemoryStatusEx`), and how many processes this pytest started are alive (descendants of
this process, by image name) with the CPU time they gained in that second: a browser near zero
while the machine is idle is waiting on something, not starved. No titles, command lines, paths
or user names. It never raises, reads only, and runs only on a failed test.

Why the seventh occurrence printed "started by this run: none": the live tests start Chrome with
`launch_chrome` (a plain `subprocess.Popen`, a child of pytest) and stop it in their own
`finally` (`stop_chrome`: `taskkill /PID n /T /F`), so the browser is gone before pytest builds
the report. So the sample is also taken as the test stops its browser: a Python audit hook (the
`subprocess.Popen` event carries executable, args, cwd, env;
docs.python.org/3/library/audit_events.html) sees the `taskkill /PID n` argv while a UIA timeout
is in flight (`sys.exc_info()` holds it during a `finally`), samples once, and names the tree
under that PID. The argv is read for the PID only and never printed.

#602 lead (one sample: MsMpEng.exe and a definition installer busy): the section also names any
Defender process in the snapshot (a fixed list, below) and the antivirus signature version, read
from WMI `MSFT_MpComputerStatus` (readable without elevation) inside the one-second window, on its
own MTA thread, and only when comtypes is already loaded (importing it here could change the COM
apartment of a later test).
"""

from __future__ import annotations

import ctypes
import os
import re
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from itertools import pairwise
from pathlib import PureWindowsPath
from typing import Any

from steerai.errors import ErrorCode, SteerError

UIA_E_TIMEOUT = -2146233083
"""0x80131505 as comtypes reports it (learn.microsoft.com, Error Codes (UIAutomationCoreApi.h))."""
SAMPLE_S = 1.0
TOP = 5
UNREADABLE_NAMES = 5
SECTION = "#602 machine state (UIA timeout)"
SIGNATURE_WAIT_S = 0.5
"""How long past the one-second sample the signature read may take before it is dropped."""
DEFENDER_IMAGES = frozenset(
    {
        # the process table of Microsoft Learn, Microsoft Defender Antivirus in Windows Overview
        "msmpeng.exe",
        "mpdefendercoreservice.exe",
        "nissrv.exe",
        "mpcmdrun.exe",
        # Microsoft Learn, Run Microsoft Defender Antivirus in a sandbox (the content process)
        "msmpengcp.exe",
        # Microsoft's Security intelligence updates page (the manual definition packages)
        "mpam-fe.exe",
        "mpam-fex64.exe",
        "mpas-fe.exe",
    }
)
DEFENDER_PREFIXES = ("am_delta",)
"""Not named in Microsoft's documentation: #602's CI sample showed `AM_Delta.exe`, which
third-party file listings describe as a definition delta package (`AM_Delta_Patch_*.exe`)."""
_TASKKILL = ("taskkill", "taskkill.exe")
_VERSION = re.compile(r"\d{1,6}(\.\d{1,6}){1,3}")
_DEFENDER_WMI = "winmgmts:root\\Microsoft\\Windows\\Defender"
_SIGNATURE_QUERY = "SELECT AntivirusSignatureVersion FROM MSFT_MpComputerStatus"
"""learn.microsoft.com/previous-versions/windows/desktop/defender/msft-mpcomputerstatus"""
_COINIT_MULTITHREADED = 0x0


@dataclass(frozen=True, slots=True)
class Proc:
    name: str
    parent: int
    cpu_100ns: int | None
    """Kernel plus user time; None when the process could not be opened."""


@dataclass(frozen=True, slots=True)
class Sample:
    idle: int
    kernel: int
    user: int
    procs: Mapping[int, Proc]


def _chain(exc: BaseException | None) -> Iterator[BaseException]:
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        yield exc
        exc = exc.__cause__ if exc.__cause__ is not None else exc.__context__


def is_uia_timeout(exc: BaseException | None) -> bool:
    """UIA_E_TIMEOUT or `perception_timeout` anywhere in the chain of `exc`."""
    for link in _chain(exc):
        if isinstance(link, SteerError) and link.code is ErrorCode.PERCEPTION_TIMEOUT:
            return True
        if link.args and link.args[0] == UIA_E_TIMEOUT:  # a COMError's hresult
            return True
        if str(UIA_E_TIMEOUT) in str(link):
            return True
    return False


def _descendants(procs: Mapping[int, Proc], root: int) -> list[int]:
    children: dict[int, list[int]] = {}
    for pid, proc in procs.items():
        if pid != proc.parent:
            children.setdefault(proc.parent, []).append(pid)
    found: list[int] = []
    todo = list(children.get(root, []))
    while todo and len(found) < len(procs):
        pid = todo.pop()
        found.append(pid)
        todo.extend(children.get(pid, []))
    return found


def describe(
    before: Sample,
    after: Sample,
    free_bytes: int,
    own_pid: int,
    *,
    browser_pid: int | None = None,
    signature: str | None = None,
) -> str:
    """The section text: CPU busy share, top gainers, unreadable processes, free memory, the
    processes this run started, the tree the test was stopping (when known), the Defender
    processes present and the signature version. Pure, so it is tested off Windows."""
    total = (after.kernel - before.kernel) + (after.user - before.user)
    idle = after.idle - before.idle
    busy = f"{100.0 * (total - idle) / total:.0f}%" if total > 0 else "unknown"
    gained: list[tuple[int, str]] = []
    unreadable: list[str] = []
    for pid, proc in after.procs.items():
        was = before.procs.get(pid)
        if proc.cpu_100ns is None or was is None or was.cpu_100ns is None:
            if proc.cpu_100ns is None:
                unreadable.append(proc.name)
            continue
        gained.append((proc.cpu_100ns - was.cpu_100ns, proc.name))
    gained.sort(key=lambda item: (-item[0], item[1]))
    top = ", ".join(f"{name} {delta / 1e4:.0f} ms" for delta, name in gained[:TOP])
    names = sorted(set(unreadable))
    shown = ", ".join(names[:UNREADABLE_NAMES]) + (", ..." if len(names) > UNREADABLE_NAMES else "")
    started = _tree(before, after, _descendants(after.procs, own_pid))
    lines = [
        f"cpu busy {busy} over {SAMPLE_S:.0f} s; {len(after.procs)} processes",
        f"top cpu gained: {top or 'none readable'}",
        f"unreadable: {len(unreadable)} ({shown})",
        f"free physical memory: {free_bytes / 2**30:.2f} GB",
        f"alive and started by this run: {started}",
    ]
    if browser_pid is not None:
        tree = [browser_pid, *_descendants(after.procs, browser_pid)]
        alive = [pid for pid in tree if pid in after.procs]
        lines.append(f"the tree the test stopped as it failed: {_tree(before, after, alive)}")
    lines.append(f"defender processes: {defender_present(after.procs)}")
    if signature is not None:
        lines.append(f"defender signature: {signature}")
    return "\n".join(lines)


def _tree(before: Sample, after: Sample, pids: list[int]) -> str:
    """Image names with counts, and the CPU time they gained in the sample."""
    names = Counter(after.procs[pid].name for pid in pids)
    shown = ", ".join(f"{name} x{count}" for name, count in sorted(names.items())) or "none"
    gained: list[int] = []
    for pid in pids:
        now, was = after.procs[pid].cpu_100ns, before.procs.get(pid)
        if now is not None and was is not None and was.cpu_100ns is not None:
            gained.append(now - was.cpu_100ns)
    # a browser near zero while the machine is idle is waiting on something, not starved
    cpu = f"{sum(gained) / 1e4:.0f} ms" if gained else "unknown"
    return f"{shown}; their cpu gained: {cpu}"


def defender_present(procs: Mapping[int, Proc]) -> str:
    """The Defender image names in the snapshot, from the fixed list only; else `none`."""
    found = {
        proc.name
        for proc in procs.values()
        if proc.name.lower() in DEFENDER_IMAGES or proc.name.lower().startswith(DEFENDER_PREFIXES)
    }
    return ", ".join(sorted(found)) or "none"


def signature_text(value: object) -> str:
    """A signature version as WMI gave it, printed only when it is a dotted version."""
    if isinstance(value, str) and _VERSION.fullmatch(value):
        return value
    return "unexpected value"


def machine_state(
    *,
    take: Callable[[], Sample] | None = None,
    free: Callable[[], int] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    own_pid: int | None = None,
    browser_pid: int | None = None,
    signature: Callable[[], str] | None = None,
    signature_wait_s: float = SIGNATURE_WAIT_S,
) -> str:
    """`describe` over a one-second sample, the signature read running inside that second on its
    own thread and dropped after `signature_wait_s` more; any failure becomes one line, never
    an exception."""
    try:
        take = _take_sample if take is None else take
        free = _free_bytes if free is None else free
        read = _signature_version if signature is None else signature
        box: list[str] = []

        def run() -> None:
            try:
                box.append(read())
            except Exception as exc:  # noqa: BLE001 - a diagnostic never changes an outcome
                box.append(f"unreadable ({type(exc).__name__})")

        worker = threading.Thread(target=run, name="steer-diag-signature", daemon=True)
        before = take()
        worker.start()
        sleep(SAMPLE_S)
        after = take()
        worker.join(signature_wait_s)
        sig = box[0] if box else f"no answer in {signature_wait_s:.1f} s"
        own = os.getpid() if own_pid is None else own_pid
        return describe(before, after, free(), own, browser_pid=browser_pid, signature=sig)
    except Exception as exc:  # noqa: BLE001 - a diagnostic never changes a test's outcome
        return f"diagnostic failed: {type(exc).__name__}"


def section_for(
    *,
    failed: bool,
    when: str,
    exc: BaseException | None,
    platform: str = sys.platform,
    state: Callable[[], str] = machine_state,
    captured: str | None = None,
) -> str | None:
    """The section text for a failed setup or call on Windows whose chain holds a UIA timeout;
    None for every other report, so a passing test never pays the second. A sample `captured`
    as the test stopped its browser is used as it is (the browser was alive then)."""
    try:
        if platform != "win32" or not failed or when not in ("setup", "call"):
            return None
        if not is_uia_timeout(exc):
            return None
        return captured if captured is not None else state()
    except Exception as err:  # noqa: BLE001 - a diagnostic never changes a test's outcome
        return f"diagnostic failed: {type(err).__name__}"


# ---------------------------------------------------------------- the stop-time sample


def taskkill_pid(argv: object) -> int | None:
    """The PID of a `taskkill ... /PID n` command: the audit event's `args`, which on Windows is
    the command line string `subprocess` built (`list2cmdline`), or a list or tuple of strings;
    None for anything else. Read for the PID only, never printed."""
    if isinstance(argv, str):
        argv = [token.strip('"') for token in argv.split()]
    if not isinstance(argv, (list, tuple)) or not argv or not isinstance(argv[0], str):
        return None
    if PureWindowsPath(argv[0]).name.lower() not in _TASKKILL:
        return None
    for flag, value in pairwise(argv):
        if isinstance(flag, str) and flag.upper() == "/PID" and isinstance(value, str):
            return int(value) if value.isdigit() else None
    return None


class StopCapture:
    """The audit hook's state: at most one sample per test, taken while a UIA timeout is in
    flight and the test stops its browser with `taskkill /PID n`; `take` hands it to the report
    and clears it."""

    def __init__(
        self,
        *,
        state: Callable[..., str] = machine_state,
        exc_info: Callable[[], tuple[object, BaseException | None, object]] = sys.exc_info,
    ) -> None:
        self._state = state
        self._exc_info = exc_info
        self._text: str | None = None
        self._busy = False

    def __call__(self, event: str, args: tuple[object, ...]) -> None:
        """A `sys.addaudithook` hook: cheap for every other event, and it never raises."""
        if event != "subprocess.Popen" or self._busy or self._text is not None:
            return
        self._busy = True
        try:
            pid = taskkill_pid(args[1] if len(args) > 1 else None)
            if pid is not None and is_uia_timeout(self._exc_info()[1]):
                self._text = self._state(browser_pid=pid)
        except Exception as exc:  # noqa: BLE001 - an audit hook that raises would stop the kill
            self._text = f"diagnostic failed: {type(exc).__name__}"
        finally:
            self._busy = False

    def take(self) -> str | None:
        text, self._text = self._text, None
        return text


STOP_CAPTURE = StopCapture()
"""The one capture conftest feeds on Windows."""
_POPEN = "subprocess.Popen"


def audit_hook(event: str, args: tuple[object, ...]) -> None:
    """The installed hook: one string compare and a return for every event but
    `subprocess.Popen` (about 4.6 million audited events in one offline suite run)."""
    if event == _POPEN:
        STOP_CAPTURE(event, args)


_installed: list[bool] = []


def install_once(
    add: Callable[[Callable[[str, tuple[object, ...]], None]], None],
    installed: list[bool] = _installed,
) -> bool:
    """Install `audit_hook` the first time a Windows test runs (an audit hook cannot be removed,
    so a run with no Windows test, such as the offline suite, never pays for it). True when this
    call installed it."""
    if installed:
        return False
    add(audit_hook)
    installed.append(True)
    return True


# ---------------------------------------------------------------- Windows calls


class _FileTime(ctypes.Structure):
    _fields_ = (("low", ctypes.c_uint32), ("high", ctypes.c_uint32))

    def value(self) -> int:
        return (int(self.high) << 32) | int(self.low)


class _ProcessEntry(ctypes.Structure):
    _fields_ = (
        ("dwSize", ctypes.c_uint32),
        ("cntUsage", ctypes.c_uint32),
        ("th32ProcessID", ctypes.c_uint32),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", ctypes.c_uint32),
        ("cntThreads", ctypes.c_uint32),
        ("th32ParentProcessID", ctypes.c_uint32),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", ctypes.c_uint32),
        ("szExeFile", ctypes.c_wchar * 260),
    )


class _MemoryStatus(ctypes.Structure):
    _fields_ = (
        ("dwLength", ctypes.c_uint32),
        ("dwMemoryLoad", ctypes.c_uint32),
        ("ullTotalPhys", ctypes.c_uint64),
        ("ullAvailPhys", ctypes.c_uint64),
        ("ullTotalPageFile", ctypes.c_uint64),
        ("ullAvailPageFile", ctypes.c_uint64),
        ("ullTotalVirtual", ctypes.c_uint64),
        ("ullAvailVirtual", ctypes.c_uint64),
        ("ullAvailExtendedVirtual", ctypes.c_uint64),
    )


_TH32CS_SNAPPROCESS = 0x00000002
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_INVALID_HANDLE = ctypes.c_void_p(-1).value


def _kernel32() -> Any:  # Any: a ctypes WinDLL, Windows only
    k = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined,unused-ignore]  # WinDLL exists only on Windows
    k.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    k.CreateToolhelp32Snapshot.argtypes = (ctypes.c_uint32, ctypes.c_uint32)
    k.Process32FirstW.argtypes = (ctypes.c_void_p, ctypes.POINTER(_ProcessEntry))
    k.Process32NextW.argtypes = (ctypes.c_void_p, ctypes.POINTER(_ProcessEntry))
    k.OpenProcess.restype = ctypes.c_void_p
    k.OpenProcess.argtypes = (ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32)
    k.GetProcessTimes.argtypes = (ctypes.c_void_p, *(ctypes.POINTER(_FileTime),) * 4)
    k.CloseHandle.argtypes = (ctypes.c_void_p,)
    k.GetSystemTimes.argtypes = (ctypes.POINTER(_FileTime),) * 3
    k.GlobalMemoryStatusEx.argtypes = (ctypes.POINTER(_MemoryStatus),)
    return k


def _cpu_of(k: Any, pid: int) -> int | None:  # Any: the kernel32 WinDLL
    handle = k.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        times = [_FileTime() for _ in range(4)]
        if not k.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
            return None
        return times[2].value() + times[3].value()  # kernel + user
    finally:
        k.CloseHandle(handle)


def _take_sample() -> Sample:
    if sys.platform != "win32":
        raise OSError("Windows only")
    k = _kernel32()
    idle, kernel, user = _FileTime(), _FileTime(), _FileTime()
    if not k.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
        raise OSError(ctypes.get_last_error(), "GetSystemTimes")  # type: ignore[attr-defined,unused-ignore]  # Windows only
    snap = k.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if snap is None or snap == _INVALID_HANDLE:
        raise OSError("CreateToolhelp32Snapshot")
    procs: dict[int, Proc] = {}
    try:
        entry = _ProcessEntry()
        entry.dwSize = ctypes.sizeof(_ProcessEntry)
        ok = k.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            pid = int(entry.th32ProcessID)
            procs[pid] = Proc(
                name=str(entry.szExeFile),
                parent=int(entry.th32ParentProcessID),
                cpu_100ns=_cpu_of(k, pid) if pid else None,
            )
            ok = k.Process32NextW(snap, ctypes.byref(entry))
    finally:
        k.CloseHandle(snap)
    return Sample(idle.value(), kernel.value(), user.value(), procs)


def _free_bytes() -> int:
    status = _MemoryStatus()
    status.dwLength = ctypes.sizeof(_MemoryStatus)
    if not _kernel32().GlobalMemoryStatusEx(ctypes.byref(status)):
        raise OSError("GlobalMemoryStatusEx")
    return int(status.ullAvailPhys)


def _signature_version() -> str:
    """Defender's antivirus signature version from WMI, on the calling (worker) thread in the
    MTA; only when comtypes is already loaded, so this never decides a later test's apartment."""
    if sys.platform != "win32":
        return "not read (Windows only)"
    if "comtypes.client" not in sys.modules:
        return "not read (comtypes not loaded)"
    ole32 = ctypes.OleDLL("ole32")  # type: ignore[attr-defined,unused-ignore]  # Windows only
    return read_signature(sys.modules["comtypes.client"], ole32)


def read_signature(client: Any, ole32: Any) -> str:  # Any: comtypes.client and ole32 (or fakes)
    """Enter the MTA, read the version, leave it. Every COM reference lives only in `_query`'s
    frame, and an error's traceback (which holds that frame) is dropped by the `except` clause,
    so all are released before `CoUninitialize`: it "closes the COM library on the current
    thread, unloads all DLLs loaded by the thread ... and forces all RPC connections on the
    thread to close" (Microsoft Learn, CoUninitialize function, combaseapi.h), so an object
    released after it would call into an unloaded proxy."""
    ole32.CoInitializeEx(None, _COINIT_MULTITHREADED)  # OleDLL raises on a failed HRESULT
    try:
        try:
            text = _query(client)
        except Exception as exc:  # noqa: BLE001 - a diagnostic never changes an outcome
            text = f"unreadable ({type(exc).__name__})"
        return text
    finally:
        ole32.CoUninitialize()


def _query(client: Any) -> str:  # Any: comtypes.client (or a fake)
    """The WMI read; returns a plain str, so its COM objects die with this frame."""
    service = client.CoGetObject(_DEFENDER_WMI, dynamic=True)
    for row in service.ExecQuery(_SIGNATURE_QUERY):
        return signature_text(row.Properties_.Item("AntivirusSignatureVersion").Value)
    return "no status row"
