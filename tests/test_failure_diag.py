"""The #602 failure diagnostic: when it runs, what it prints, and that it never raises. The
Windows calls are faked here; one Windows-marked test reads the real machine."""

from __future__ import annotations

import sys
import time

import pytest

from steerai.errors import ErrorCode, SteerError
from tests._failure_diag import (
    SECTION,
    UIA_E_TIMEOUT,
    Proc,
    Sample,
    describe,
    is_uia_timeout,
    machine_state,
    section_for,
)

OWN = 100


class FakeComError(Exception):
    """comtypes' COMError: (hresult, text, details)."""


def _uia_timeout_chain() -> BaseException:
    try:
        try:
            raise FakeComError(UIA_E_TIMEOUT, None, (None, None, None, 0, None))
        except FakeComError as com:
            raise OSError(f"no UIA element for hwnd 0x1: {com}") from com
    except OSError as exc:
        return exc


def _sample(
    idle: int, kernel: int, user: int, cpu: dict[int, int | None], names: dict[int, str]
) -> Sample:
    parents = {1: 0, 2: 0, 3: 0, 4: 0, OWN: 0, 200: OWN, 201: 200, 300: 0}
    return Sample(
        idle,
        kernel,
        user,
        {pid: Proc(names[pid], parents[pid], value) for pid, value in cpu.items()},
    )


NAMES = {
    1: "MsMpEng.exe",
    2: "SearchIndexer.exe",
    3: "svchost.exe",
    4: "System",
    OWN: "python.exe",
    200: "chrome.exe",
    201: "chrome.exe",
    300: "chrome.exe",
}
BEFORE = _sample(
    0,
    0,
    0,
    {1: 0, 2: 0, 3: 0, 4: None, OWN: 0, 200: 0, 201: 0, 300: 0},
    NAMES,
)
AFTER = _sample(
    2_500_000,  # idle 0.25 s of 4 cores x 1 s (kernel time includes idle)
    30_000_000,
    10_000_000,
    {1: 9_000_000, 2: 3_000_000, 3: 1_000_000, 4: None, OWN: 500_000, 200: 20_000, 201: 0, 300: 7},
    NAMES,
)


def test_a_uia_timeout_anywhere_in_the_chain_is_recognised() -> None:
    assert is_uia_timeout(_uia_timeout_chain())
    assert is_uia_timeout(SteerError(ErrorCode.PERCEPTION_TIMEOUT, "no UIA element"))
    wrapped = AssertionError("look failed")
    wrapped.__context__ = SteerError(ErrorCode.PERCEPTION_TIMEOUT, "x")
    assert is_uia_timeout(wrapped)


def test_other_failures_are_not_uia_timeouts() -> None:
    assert not is_uia_timeout(AssertionError("composer never exposed; 37 nodes"))
    assert not is_uia_timeout(SteerError(ErrorCode.ELEMENT_NOT_FOUND, "no_match"))
    assert not is_uia_timeout(FakeComError(-2147467259, None, None))  # E_FAIL
    assert not is_uia_timeout(None)


def test_a_cyclic_chain_ends() -> None:
    first, second = OSError("a"), OSError("b")
    first.__context__, second.__context__ = second, first
    assert not is_uia_timeout(first)


def test_describe_names_the_busy_share_the_top_gainers_and_this_runs_processes() -> None:
    text = describe(BEFORE, AFTER, 3 * 2**30, OWN)
    assert text.splitlines() == [
        "cpu busy 94% over 1 s; 8 processes",
        "top cpu gained: MsMpEng.exe 900 ms, SearchIndexer.exe 300 ms, svchost.exe 100 ms, "
        "python.exe 50 ms, chrome.exe 2 ms",
        "unreadable: 1 (System)",
        "free physical memory: 3.00 GB",
        "alive and started by this run: chrome.exe x2; their cpu gained: 2 ms",
    ]


def test_describe_never_prints_more_than_names() -> None:
    text = describe(BEFORE, AFTER, 0, OWN)
    assert "\\" not in text
    assert "/" not in text


def test_describe_with_no_cpu_time_and_nothing_started() -> None:
    empty = Sample(5, 5, 5, {})
    text = describe(empty, empty, 0, OWN)
    assert "cpu busy unknown" in text
    assert "top cpu gained: none readable" in text
    assert "alive and started by this run: none; their cpu gained: unknown" in text


def test_machine_state_samples_one_second_between_two_reads() -> None:
    samples = iter((BEFORE, AFTER))
    slept: list[float] = []
    text = machine_state(
        take=lambda: next(samples), free=lambda: 2**30, sleep=slept.append, own_pid=OWN
    )
    assert slept == [1.0]
    assert text.startswith("cpu busy 94%")


@pytest.mark.parametrize("broken", ["take", "free", "sleep"])
def test_machine_state_never_raises(broken: str) -> None:
    def boom(*_args: object) -> None:
        raise OSError("access denied")

    parts: dict[str, object] = {
        "take": lambda: BEFORE,
        "free": lambda: 0,
        "sleep": lambda _s: None,
    }
    parts[broken] = boom
    text = machine_state(own_pid=OWN, **parts)  # type: ignore[arg-type]  # fakes by name
    assert text == "diagnostic failed: OSError"


def test_section_only_for_a_failed_setup_or_call_on_windows_with_a_uia_timeout() -> None:
    exc = _uia_timeout_chain()

    def state() -> str:
        return "state"

    assert section_for(failed=True, when="call", exc=exc, platform="win32", state=state) == "state"
    assert section_for(failed=True, when="setup", exc=exc, platform="win32", state=state) == "state"
    assert section_for(failed=False, when="call", exc=exc, platform="win32", state=state) is None
    assert section_for(failed=True, when="teardown", exc=exc, platform="win32", state=state) is None
    assert section_for(failed=True, when="call", exc=exc, platform="linux", state=state) is None
    other = AssertionError("x")
    assert section_for(failed=True, when="call", exc=other, platform="win32", state=state) is None


def test_section_never_raises() -> None:
    def state() -> str:
        raise RuntimeError("boom")

    exc = _uia_timeout_chain()
    text = section_for(failed=True, when="call", exc=exc, platform="win32", state=state)
    assert text == "diagnostic failed: RuntimeError"
    assert SECTION.startswith("#602")


@pytest.mark.windows
@pytest.mark.skipif(sys.platform != "win32", reason="reads the real machine")
def test_the_real_snapshot_returns_sane_numbers_within_two_seconds() -> None:
    started = time.monotonic()
    text = machine_state()
    took = time.monotonic() - started
    assert took < 2.0, took
    lines = text.splitlines()
    assert len(lines) == 5, text
    busy = lines[0].split()[2]
    assert busy.endswith("%"), text
    assert 0 <= int(busy[:-1]) <= 100, text
    assert int(lines[0].split("; ")[1].split()[0]) > 10, text
    assert float(lines[3].split()[3]) > 0, text
