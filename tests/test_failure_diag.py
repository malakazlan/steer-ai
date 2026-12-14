"""The #602 failure diagnostic: when it runs, what it prints, and that it never raises. The
Windows calls are faked here; one Windows-marked test reads the real machine."""

from __future__ import annotations

import subprocess
import sys
import threading
import time
from collections.abc import Callable

import pytest

from steerai.errors import ErrorCode, SteerError
from tests._failure_diag import (
    _VERSION,
    SECTION,
    STOP_CAPTURE,
    UIA_E_TIMEOUT,
    Proc,
    Sample,
    StopCapture,
    _signature_version,
    audit_hook,
    defender_present,
    describe,
    install_once,
    is_uia_timeout,
    machine_state,
    read_signature,
    section_for,
    signature_text,
    taskkill_pid,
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
        "defender processes: MsMpEng.exe",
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
        take=lambda: next(samples),
        free=lambda: 2**30,
        sleep=slept.append,
        own_pid=OWN,
        signature=lambda: "1.465.86.0",
    )
    assert slept == [1.0]
    assert text.startswith("cpu busy 94%")
    assert text.splitlines()[-1] == "defender signature: 1.465.86.0"


@pytest.mark.parametrize("broken", ["take", "free", "sleep"])
def test_machine_state_never_raises(broken: str) -> None:
    def boom(*_args: object) -> None:
        raise OSError("access denied")

    parts: dict[str, object] = {
        "take": lambda: BEFORE,
        "free": lambda: 0,
        "sleep": lambda _s: None,
        "signature": lambda: "1.2.3.4",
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


def test_a_sample_captured_as_the_browser_stopped_is_used_as_it_is() -> None:
    exc = _uia_timeout_chain()

    def state() -> str:
        raise AssertionError("never sampled twice")

    kept = section_for(
        failed=True, when="call", exc=exc, platform="win32", state=state, captured="at stop"
    )
    assert kept == "at stop"
    passed = section_for(
        failed=False, when="call", exc=exc, platform="win32", state=state, captured="at stop"
    )
    assert passed is None


# ---------------------------------------------------------------- the browser and Defender

STOPPED = 200
"""The PID the test stops: chrome.exe 200 and its child 201 (300 is another run's Chrome)."""


def test_describe_names_the_tree_the_test_stopped_and_defender() -> None:
    names = {**NAMES, 3: "AM_Delta.exe"}
    before = _sample(0, 0, 0, {1: 0, 2: 0, 3: 0, 4: None, OWN: 0, 200: 0, 201: 0, 300: 0}, names)
    after = _sample(
        2_500_000,
        30_000_000,
        10_000_000,
        {1: 9_000_000, 2: 3_000_000, 3: 0, 4: None, OWN: 500_000, 200: 20_000, 201: 0, 300: 7},
        names,
    )
    text = describe(before, after, 0, OWN, browser_pid=STOPPED, signature="1.465.86.0")
    assert text.splitlines()[-3:] == [
        "the tree the test stopped as it failed: chrome.exe x2; their cpu gained: 2 ms",
        "defender processes: AM_Delta.exe, MsMpEng.exe",
        "defender signature: 1.465.86.0",
    ]


def test_a_stopped_tree_that_is_already_gone_reads_none() -> None:
    text = describe(BEFORE, AFTER, 0, OWN, browser_pid=999)
    assert "the tree the test stopped as it failed: none; their cpu gained: unknown" in text


def test_defender_processes_come_from_the_fixed_list_only() -> None:
    procs = {
        1: Proc("msmpeng.EXE", 0, 0),
        2: Proc("AM_Delta_Patch_1.465.86.0.exe", 0, 0),
        3: Proc("MpDefenderCoreService.exe", 0, 0),
        4: Proc("MsMpEngine-lookalike.exe", 0, 0),
        5: Proc("svchost.exe", 0, 0),
    }
    assert defender_present(procs) == (
        "AM_Delta_Patch_1.465.86.0.exe, MpDefenderCoreService.exe, msmpeng.EXE"
    )
    assert defender_present({5: Proc("svchost.exe", 0, 0)}) == "none"


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        ("1.465.86.0", "1.465.86.0"),
        ("C:\\Users\\someone", "unexpected value"),
        ("1.2.3.4.5", "unexpected value"),
        (None, "unexpected value"),
    ],
)
def test_only_a_dotted_version_is_printed(value: object, shown: str) -> None:
    assert signature_text(value) == shown


def test_a_slow_signature_read_is_dropped_not_waited_on() -> None:
    release = threading.Event()

    def slow() -> str:
        release.wait(5.0)
        return "1.2.3.4"

    samples = iter((BEFORE, AFTER))
    try:
        text = machine_state(
            take=lambda: next(samples),
            free=lambda: 0,
            sleep=lambda _s: None,
            own_pid=OWN,
            signature=slow,
            signature_wait_s=0.0,
        )
    finally:
        release.set()
    assert text.splitlines()[-1] == "defender signature: no answer in 0.0 s"


def test_a_failed_signature_read_is_one_word() -> None:
    def broken() -> str:
        raise PermissionError("access denied for someone")

    samples = iter((BEFORE, AFTER))
    text = machine_state(
        take=lambda: next(samples),
        free=lambda: 0,
        sleep=lambda _s: None,
        own_pid=OWN,
        signature=broken,
    )
    assert text.splitlines()[-1] == "defender signature: unreadable (PermissionError)"


class _Com:
    """A fake COM object that records its release (CPython frees it when the last reference
    goes, as comtypes releases the interface in `__del__`)."""

    def __init__(self, name: str, log: list[str], **attrs: object) -> None:
        self._name, self._log = name, log
        self.__dict__.update(attrs)

    def __del__(self) -> None:
        self._log.append(f"release {self._name}")


class _Ole32:
    def __init__(self, log: list[str]) -> None:
        self._log = log

    def CoInitializeEx(self, _reserved: None, _flags: int) -> int:  # noqa: N802 - the COM name
        self._log.append("init")
        return 0

    def CoUninitialize(self) -> None:  # noqa: N802 - the COM name
        self._log.append("uninit")


class _Client:
    def __init__(self, log: list[str], *, fail: bool) -> None:
        self._log, self._fail = log, fail

    def CoGetObject(self, _name: str, *, dynamic: bool) -> _Com:  # noqa: N802 - the COM name
        assert dynamic, "late-bound dispatch: WMI objects have no typelib wrapper here"
        log, fail = self._log, self._fail

        def execute(_query: str) -> list[_Com]:
            if fail:
                raise OSError("wmi")
            value = _Com("value", log, Value="1.465.86.0")
            props = _Com("props", log, Item=lambda _n: value)
            return [_Com("row", log, Properties_=props)]

        return _Com("service", log, ExecQuery=execute)


@pytest.mark.parametrize("fail", [False, True])
def test_every_com_object_is_released_before_couninitialize(fail: bool) -> None:
    log: list[str] = []
    text = read_signature(_Client(log, fail=fail), _Ole32(log))
    assert text == ("unreadable (OSError)" if fail else "1.465.86.0")
    assert log[0] == "init"
    assert log[-1] == "uninit"
    assert "release service" in log
    if not fail:
        assert {"release row", "release props", "release value"} <= set(log)


@pytest.mark.parametrize(
    ("argv", "pid"),
    [
        (["taskkill", "/PID", "4242", "/T", "/F"], 4242),
        (("C:\\Windows\\System32\\TASKKILL.EXE", "/f", "/pid", "7"), 7),
        (["taskkill", "/PID", "x1"], None),
        (["taskkill", "/IM", "chrome.exe"], None),
        (["git", "/PID", "5"], None),
        ("taskkill /PID 5 /T /F", 5),  # the event's args on Windows: one command line
        (r'"C:\Windows\System32\taskkill.exe" /F /PID 9', 9),
        ("chrome.exe --user-data-dir=x /PID 5", None),
        ([], None),
        (None, None),
    ],
)
def test_taskkill_pid(argv: object, pid: int | None) -> None:
    assert taskkill_pid(argv) == pid


def _stop_while_failing(stop: Callable[[], None], exc: BaseException) -> None:
    """A live test's shape: the failure in flight while its `finally` stops the browser."""
    try:
        raise exc
    finally:
        stop()


def _popen_event(pid: int) -> tuple[object, ...]:
    """The audit event's arguments: executable, args, cwd, env."""
    return (None, f"taskkill /PID {pid} /T /F", None, None)


def test_the_hook_samples_once_as_a_failing_test_stops_its_browser() -> None:
    sampled: list[int] = []

    def state(*, browser_pid: int) -> str:
        sampled.append(browser_pid)
        return f"state of {browser_pid}"

    capture = StopCapture(state=state)

    def stop() -> None:
        capture("open", ("x",))
        capture("subprocess.Popen", (None, ["git", "status"], None, None))
        capture("subprocess.Popen", _popen_event(STOPPED))
        capture("subprocess.Popen", _popen_event(STOPPED + 1))

    with pytest.raises(SteerError):
        _stop_while_failing(stop, SteerError(ErrorCode.PERCEPTION_TIMEOUT, "no UIA element"))
    assert sampled == [STOPPED]
    assert capture.take() == f"state of {STOPPED}"
    assert capture.take() is None


def test_the_hook_never_samples_without_a_uia_timeout_in_flight() -> None:
    def state(**_kwargs: object) -> str:
        raise AssertionError("sampled")

    capture = StopCapture(state=state)
    capture("subprocess.Popen", _popen_event(STOPPED))  # a passing test's stop
    with pytest.raises(AssertionError, match="other"):
        _stop_while_failing(
            lambda: capture("subprocess.Popen", _popen_event(STOPPED)), AssertionError("other")
        )
    assert capture.take() is None


def test_the_hook_never_raises() -> None:
    def state(**_kwargs: object) -> str:
        raise RuntimeError("boom")

    capture = StopCapture(state=state)

    def stop() -> None:
        capture("subprocess.Popen", _popen_event(STOPPED))
        capture("subprocess.Popen", ())  # malformed: ignored

    with pytest.raises(SteerError):
        _stop_while_failing(stop, SteerError(ErrorCode.PERCEPTION_TIMEOUT, "x"))
    assert capture.take() == "diagnostic failed: RuntimeError"


def test_the_installed_hook_passes_only_popen_events_on() -> None:
    STOP_CAPTURE.take()
    audit_hook("open", ("x", "r", 0))
    audit_hook("exec", (None,))
    assert STOP_CAPTURE.take() is None


def test_the_hook_is_installed_once() -> None:
    added: list[object] = []
    installed: list[bool] = []
    assert install_once(added.append, installed) is True
    assert install_once(added.append, installed) is False
    assert added == [audit_hook]


@pytest.mark.windows
@pytest.mark.skipif(sys.platform != "win32", reason="starts and stops a real child process")
def test_the_installed_hook_finds_a_child_started_and_stopped_as_the_live_tests_do() -> None:
    """A harmless child started as `launch_chrome` starts Chrome (`subprocess.Popen`) and stopped
    as `stop_chrome` stops it (`taskkill /PID n /T /F`) from a `finally` with a UIA timeout in
    flight: the installed hook names its tree while it is alive."""
    STOP_CAPTURE.take()
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])

    def stop() -> None:
        subprocess.run(  # noqa: S603 - fixed argv
            ["taskkill", "/PID", str(child.pid), "/T", "/F"],  # noqa: S607 - system tool
            check=False,
            capture_output=True,
        )

    try:
        with pytest.raises(SteerError):
            _stop_while_failing(stop, SteerError(ErrorCode.PERCEPTION_TIMEOUT, "no UIA (test)"))
    finally:
        child.kill()
        child.wait(timeout=10)
    text = STOP_CAPTURE.take()
    assert text is not None
    line = next(x for x in text.splitlines() if x.startswith("the tree the test stopped"))
    assert line.startswith("the tree the test stopped as it failed: python.exe x"), line


@pytest.mark.windows
@pytest.mark.skipif(sys.platform != "win32", reason="reads Defender's status over WMI")
def test_the_signature_version_reads_without_elevation_well_inside_the_sample() -> None:
    if "comtypes.client" not in sys.modules:
        # loads comtypes as v1 does, never from the diagnostic's worker thread
        from steerai.probes.uia_snapshot import UiaClient  # noqa: PLC0415

        UiaClient()
    box: list[str] = []
    worker = threading.Thread(target=lambda: box.append(_signature_version()))
    started = time.monotonic()
    worker.start()
    worker.join(5.0)
    took = time.monotonic() - started
    assert box, "no answer in 5 s"
    assert took < 1.0, took
    assert _VERSION.fullmatch(box[0]), "not a dotted version"


@pytest.mark.windows
@pytest.mark.skipif(sys.platform != "win32", reason="reads the real machine")
def test_the_real_snapshot_returns_sane_numbers_within_two_seconds() -> None:
    started = time.monotonic()
    text = machine_state()
    took = time.monotonic() - started
    assert took < 2.0, took
    lines = text.splitlines()
    assert len(lines) == 7, text
    assert lines[5].startswith("defender processes: "), text
    assert lines[6].startswith("defender signature: "), text
    busy = lines[0].split()[2]
    assert busy.endswith("%"), text
    assert 0 <= int(busy[:-1]) <= 100, text
    assert int(lines[0].split("; ")[1].split()[0]) > 10, text
    assert float(lines[3].split()[3]) > 0, text
