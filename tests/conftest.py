"""Shared pytest configuration: platform and live-API gating, and the once-per-run Chrome warm-up
(issue #39)."""

import os
import sys
import tempfile
from collections.abc import Generator, Iterator
from pathlib import Path

import pytest

import steerai.session.monitor  # noqa: F401 - imported before any trap: it copies `_send`
from steerai.probes.chrome_a11y import CHROME_DEFAULT, ColdStart, measure_cold_start
from tests._failure_diag import SECTION, STOP_CAPTURE, install_once, section_for
from tests._leaks import leaked_threads

COLD_START = pytest.StashKey[ColdStart]()


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Skip Windows-only tests off Windows and live tests unless explicitly selected."""
    skip_windows = pytest.mark.skip(reason="requires a Windows desktop session")
    skip_live = pytest.mark.skip(
        reason="live API test; run with -m live and TYPESAFE_API_KEY or an Anthropic credential set"
    )
    skip_probe = pytest.mark.skip(reason="launches real applications; run with -m probe")
    selected = config.getoption("-m") or ""
    for item in items:
        if "windows" in item.keywords and sys.platform != "win32":
            item.add_marker(skip_windows)
        credential = any(
            os.environ.get(name)
            for name in ("TYPESAFE_API_KEY", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
        )
        live_ok = "live" in selected and credential
        if "live" in item.keywords and not live_ok:
            item.add_marker(skip_live)
        if "probe" in item.keywords and "probe" not in selected:
            item.add_marker(skip_probe)


_LIVE_MARKS = ("windows", "live", "probe")
_REAL_INPUT = (
    ("steerai.probes.win_input._send", "SendInput"),
    ("steerai.session.monitor._send", "SendInput (the monitor's self-probe)"),
    ("steerai.session.monitor._user32", "the real user32 behind the hooks and the kill hot key"),
)
"""The primitives that reach the person's real input (the monitor holds its own imports of
both); a test that is not marked live never calls them unfaked."""


@pytest.fixture(autouse=True)
def _real_input_trap(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """The runtime half of the marker guard (tests/test_live_markers.py, #359 review): a test
    with none of the live marks that reaches real input fails at once, before any event or hook
    leaves the process. A test that fakes these calls replaces the trap with its own fake."""
    if any(mark in request.node.keywords for mark in _LIVE_MARKS):
        return
    for target, what in _REAL_INPUT:

        def trap(*_args: object, _what: str = what, **_kwargs: object) -> None:
            pytest.fail(f"an unmarked test reached {_what}; mark it windows, live or probe")

        monkeypatch.setattr(target, trap)


@pytest.fixture(autouse=True)
def _v1_tag_after_each_test() -> Iterator[None]:
    """#361 B3: a run's random input tag is process-wide; a test that leaves it set fails here,
    at its source, never in a later v1 test that reads 0x53544545. The tag is put back so the
    leak is reported once."""
    from steerai.probes import win_input  # noqa: PLC0415 - read after the test

    yield
    leaked = win_input.extra_info()
    win_input.use_extra_info(win_input.STEER_EXTRA_INFO)
    assert leaked == win_input.STEER_EXTRA_INFO, f"the input tag leaked: {leaked:#x}"


def _needs_chrome(item: pytest.Item) -> bool:
    return (
        "warm_chrome" in getattr(item, "fixturenames", ())
        and item.get_closest_marker("skip") is None
    )


def pytest_collection_finish(session: pytest.Session) -> None:
    """Start Chrome once before any test that needs it and time its first window (issue #39,
    schema gate item 1): here, not in a fixture, because pytest-timeout counts fixture setup
    toward a test's 60 s and on Windows ends the whole session when it fires."""
    if sys.platform != "win32" or not CHROME_DEFAULT.is_file():
        return
    if not any(_needs_chrome(item) for item in session.items):
        return
    profile = Path(tempfile.mkdtemp(prefix="steer-cold-start-"))
    measured = measure_cold_start(CHROME_DEFAULT, profile)
    session.config.stash[COLD_START] = measured
    # written now too: a run ended by pytest-timeout never reaches the summary (hunter CC-05)
    sys.stderr.write(measured.summary() + "\n")


def pytest_terminal_summary(
    terminalreporter: pytest.TerminalReporter, config: pytest.Config
) -> None:
    """One line per run, so every CI job measures the cold start (passing runs included)."""
    measured = config.stash.get(COLD_START, None)
    if measured is not None:
        terminalreporter.write_line(measured.summary())


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item, call: pytest.CallInfo[None]
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    """#602: a test that fails on a UI Automation timeout carries the machine's state (CPU busy,
    top CPU gainers by image name, free memory, this run's live processes), sampled before its
    fixtures tear down, or as the test stopped its own browser (`STOP_CAPTURE`, taken and
    cleared at every report). Read-only and bounded; never on a passing test, never a new
    outcome."""
    report = yield
    text = section_for(
        failed=report.failed,
        when=report.when,
        exc=call.excinfo.value if call.excinfo is not None else None,
        captured=STOP_CAPTURE.take(),
    )
    if text is not None:
        report.sections.append((SECTION, text))
    return report


@pytest.fixture(scope="session")
def warm_chrome(pytestconfig: pytest.Config) -> None:
    """Chrome has shown a window once this run; when it never did, the test fails with why
    (a measured precondition, never a retry)."""
    measured = pytestconfig.stash.get(COLD_START, None)
    if measured is not None and measured.error is not None:
        pytest.fail(measured.summary())


@pytest.fixture(autouse=True)
def _no_hook_survives_a_windows_test(request: pytest.FixtureRequest) -> Iterator[None]:
    """[V2.80]: after every Windows test no hook, hot key or monitor thread remains (a leaked
    kill chord fails the next test's `RegisterHotKey` with error 1409, far from its cause).
    #602: the first Windows test also installs the stop-time audit hook, so the browser a live
    test stops in its own `finally` is sampled while alive; a run of no Windows test never
    installs it."""
    if "windows" in request.node.keywords and sys.platform == "win32":
        install_once(sys.addaudithook)
    yield
    if "windows" in request.node.keywords:
        left = leaked_threads()
        assert left == [], f"the test left a monitor running: {left}"
