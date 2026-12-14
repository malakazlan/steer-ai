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
"""

from __future__ import annotations

import ctypes
import os
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from steerai.errors import ErrorCode, SteerError

UIA_E_TIMEOUT = -2146233083
"""0x80131505 as comtypes reports it (learn.microsoft.com, Error Codes (UIAutomationCoreApi.h))."""
SAMPLE_S = 1.0
TOP = 5
UNREADABLE_NAMES = 5
SECTION = "#602 machine state (UIA timeout)"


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


def describe(before: Sample, after: Sample, free_bytes: int, own_pid: int) -> str:
    """The section text: CPU busy share, top gainers, unreadable processes, free memory, and the
    processes this run started. Pure, so it is tested off Windows."""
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
    mine = _descendants(after.procs, own_pid)
    own = Counter(after.procs[pid].name for pid in mine)
    started = ", ".join(f"{name} x{count}" for name, count in sorted(own.items())) or "none"
    mine_gained: list[int] = []
    for pid in mine:
        now, was = after.procs[pid].cpu_100ns, before.procs.get(pid)
        if now is not None and was is not None and was.cpu_100ns is not None:
            mine_gained.append(now - was.cpu_100ns)
    # a browser near zero while the machine is idle is waiting on something, not starved
    own_cpu = f"{sum(mine_gained) / 1e4:.0f} ms" if mine_gained else "unknown"
    return "\n".join(
        (
            f"cpu busy {busy} over {SAMPLE_S:.0f} s; {len(after.procs)} processes",
            f"top cpu gained: {top or 'none readable'}",
            f"unreadable: {len(unreadable)} ({shown})",
            f"free physical memory: {free_bytes / 2**30:.2f} GB",
            f"alive and started by this run: {started}; their cpu gained: {own_cpu}",
        )
    )


def machine_state(
    *,
    take: Callable[[], Sample] | None = None,
    free: Callable[[], int] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    own_pid: int | None = None,
) -> str:
    """`describe` over a one-second sample; any failure becomes one line, never an exception."""
    try:
        take = _take_sample if take is None else take
        free = _free_bytes if free is None else free
        before = take()
        sleep(SAMPLE_S)
        after = take()
        return describe(before, after, free(), os.getpid() if own_pid is None else own_pid)
    except Exception as exc:  # noqa: BLE001 - a diagnostic never changes a test's outcome
        return f"diagnostic failed: {type(exc).__name__}"


def section_for(
    *,
    failed: bool,
    when: str,
    exc: BaseException | None,
    platform: str = sys.platform,
    state: Callable[[], str] = machine_state,
) -> str | None:
    """The section text for a failed setup or call on Windows whose chain holds a UIA timeout;
    None for every other report, so a passing test never pays the second."""
    try:
        if platform != "win32" or not failed or when not in ("setup", "call"):
            return None
        if not is_uia_timeout(exc):
            return None
        return state()
    except Exception as err:  # noqa: BLE001 - a diagnostic never changes a test's outcome
        return f"diagnostic failed: {type(err).__name__}"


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
