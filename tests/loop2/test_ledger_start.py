"""Packet 4c.5 A2, A9, F2, G1 ([V2.103] Q3, [V2.135] Q13, [V2.180] Q6, [V2.181] (4),
[V2.184] (3)): the live start of step 4's write-ahead ledger. It runs in `LiveWorld` right after
the session is taken and before the window is brought to the front, on the loop thread, only
when the world is built with a `LedgerStart` (step 4 is not live: no product path builds one;
these tests reach it by building the world themselves, or by giving the command line a world
built that way). A refusal is a blocked start with closed facts only; the ledger and its lock
are released at `close()` on every path; the marker on the line is the root actually opened.

Every test here runs with LOCALAPPDATA under `tmp_path` and the fake codec, except the DPAPI
ones; none touches the real ledger root."""

from __future__ import annotations

import ast
import dataclasses
import functools
import json
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, get_args

import pytest

from steerai.errors import ErrorCode
from steerai.loop2 import cli, ledger_start, live_world, ready, wal
from steerai.loop2.decision import Verb
from steerai.loop2.ledger_start import (
    LedgerStart,
    LedgerStartError,
    default_root,
    marker_of,
    open_ledger,
)
from steerai.loop2.live_world import LIVE_STEPS, LiveConfig, LiveWorld
from steerai.loop2.record import StartRefusal
from steerai.loop2.wal import WalError, clear, ledger_path
from steerai.platform import dpapi
from steerai.run import EXIT_BLOCKED
from tests.loop2.test_cli_v2 import Run
from tests.loop2.test_live_world import Platform, _config
from tests.loop2.test_step4_final_line import _bare
from tests.loop2.test_wal import FAKE, _open, _write

REPO = Path(__file__).resolve().parents[2]
PRODUCT = REPO / "steerai"
REAL_START = wal.start
CANARY = "qzledgercanaryqz"
"""In every root a test passes: the path must never reach a line, a note or a trace."""


@pytest.fixture(autouse=True)
def appdata(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """LOCALAPPDATA under the test's own directory: the real ledger root is never touched."""
    base = tmp_path / f"{CANARY}-appdata"
    base.mkdir()
    monkeypatch.setenv("LOCALAPPDATA", str(base))
    return base


@pytest.fixture(autouse=True)
def fake_codec(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fake codec, inside the tests only: the product's `wal.start` takes no codec."""
    monkeypatch.setattr(wal, "start", functools.partial(REAL_START, codec=FAKE))


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return tmp_path / f"{CANARY}-root"


def _default(appdata: Path) -> Path:
    return appdata / "steer" / "v2ledger"


def _unknown(root: Path, task_id: str = "earlier") -> str:
    """An earlier run's send left `unknown` (a death mid-dispatch); its ledger's digest name."""
    ledger = _open(root, task_id)
    ledger.mark_acting(_write(ledger))
    ledger.settle_on_kill()
    ledger.close()
    return ledger.path.stem


def _free(root: Path, task_id: str) -> bool:
    """The task lock and the root lock are both free and nothing unsettled stands: a start of
    `task_id` passes (its ledger is closed again at once)."""
    try:
        opened = REAL_START(root, task_id, codec=FAKE, root_wait_s=0.0)
    except WalError:
        return False
    if isinstance(opened, StartRefusal):
        return False
    opened.close()
    return True


def _root_free(root: Path) -> bool:
    try:
        fd = wal._take_root_lock(root, 0.0)
    except WalError:
        return False
    wal._release(fd)
    return True


# ---- the root and the marker ([V2.103] Q3, [V2.180] Q6, [V2.184] (3)) ------------------------


def test_the_default_root_is_under_localappdata(appdata: Path) -> None:
    assert default_root() == _default(appdata)


@pytest.mark.parametrize("value", [None, "", "relative\\steer"])
def test_no_usable_localappdata_is_a_closed_refusal(
    monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    if value is None:
        monkeypatch.delenv("LOCALAPPDATA")
    else:
        monkeypatch.setenv("LOCALAPPDATA", value)
    assert default_root() is None
    with pytest.raises(LedgerStartError) as refused:
        open_ledger("t-1", LedgerStart())
    assert (refused.value.token, refused.value.message) == ("ledger_root_unset",) * 2
    assert refused.value.code is ErrorCode.GATE_BLOCKED


def test_a_root_that_cannot_be_created_is_a_closed_refusal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    blocker = tmp_path / f"{CANARY}-file"
    blocker.write_bytes(b"")
    monkeypatch.setenv("LOCALAPPDATA", str(blocker))  # a file: no directory can be made in it
    with pytest.raises(LedgerStartError) as refused:
        open_ledger("t-1", LedgerStart())
    assert refused.value.message == "wal_unavailable"
    assert CANARY not in str(refused.value)
    assert refused.value.__cause__ is None
    assert refused.value.__suppress_context__


@pytest.mark.parametrize("where", ["default", "default_given", "override"])
def test_the_marker_is_the_root_actually_opened(appdata: Path, root: Path, where: str) -> None:
    """[V2.184] (3): derived from the ledger's own path, never from whether a root was given:
    a root given that is the default root is `default`."""
    given = {"default": None, "default_given": _default(appdata), "override": root}[where]
    opened = open_ledger("t-1", LedgerStart(root=given))
    try:
        actual = opened.ledger.path.parent
        expected = "default" if actual == _default(appdata) else "override"
        assert opened.marker == expected == marker_of(actual)
        assert opened.marker == ("override" if where == "override" else "default")
    finally:
        opened.ledger.close()


def test_with_localappdata_unset_a_given_root_is_an_override(
    monkeypatch: pytest.MonkeyPatch, root: Path
) -> None:
    monkeypatch.delenv("LOCALAPPDATA")
    opened = open_ledger("t-1", LedgerStart(root=root))
    opened.ledger.close()
    assert opened.marker == "override"


# ---- what a refusal carries: closed facts only ---------------------------------------------------


def test_an_unsettled_record_refuses_with_its_verb_and_no_role_or_text(root: Path) -> None:
    _unknown(root)
    with pytest.raises(LedgerStartError) as refused:
        open_ledger("t-1", LedgerStart(root=root))
    error = refused.value
    assert (error.token, error.verb, error.marker) == ("unsettled_action", "click", "override")
    assert error.facts() == {
        "detail": "unsettled_action",
        "verb": "click",
        "ledger_root": "override",
    }
    assert "Button" not in json.dumps(error.facts())
    assert not ledger_path(root, "t-1").exists()


def test_a_refusal_whose_verb_is_not_closed_fails_closed(
    monkeypatch: pytest.MonkeyPatch, root: Path
) -> None:
    refusal = StartRefusal(token="unsettled_action", verb=CANARY, role="Button")  # noqa: S106 - a closed token
    monkeypatch.setattr(wal, "start", lambda _root, _task: refusal)
    with pytest.raises(LedgerStartError) as refused:
        open_ledger("t-1", LedgerStart(root=root))
    assert refused.value.facts() == {"detail": "ledger_unreadable", "ledger_root": "override"}


def test_a_ledger_error_keeps_its_token_and_never_its_detail(
    monkeypatch: pytest.MonkeyPatch, root: Path
) -> None:
    """wal.py `_replay` puts the OS error's text, which names the file, into its detail."""

    def unreadable(_root: Path, _task: str) -> object:
        raise WalError("ledger_unreadable", f"the v2 ledger fails closed: {root}")

    monkeypatch.setattr(wal, "start", unreadable)
    with pytest.raises(LedgerStartError) as refused:
        open_ledger("t-1", LedgerStart(root=root))
    error = refused.value
    assert error.message == "ledger_unreadable"
    assert CANARY not in str(error)
    assert error.__cause__ is None
    assert error.__suppress_context__


def test_every_start_token_is_closed() -> None:
    assert set(get_args(ledger_start.StartToken)) == {
        "unsettled_action",
        "ledger_root_unset",
        *get_args(wal.WalToken),
    }
    assert frozenset(get_args(Verb)) == ledger_start.VERBS


# ---- G1: the product path cannot reach a codec other than DPAPI --------------------------------


def _calls(path: Path) -> Iterator[ast.Call]:
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call):
            yield node


def _called(call: ast.Call) -> str | None:
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr
    return func.id if isinstance(func, ast.Name) else None


def test_no_product_code_passes_a_codec_to_the_ledger_start() -> None:
    starters: list[str] = []
    for path in sorted(PRODUCT.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        for call in _calls(path):
            func = call.func
            if isinstance(func, ast.Attribute) and func.attr == "start":
                target = func.value
                if isinstance(target, ast.Name) and target.id == "wal":
                    starters.append(path.relative_to(PRODUCT).as_posix())
                    assert not any(k.arg == "codec" for k in call.keywords), path
                    assert len(call.args) == 2, path
                    assert not call.keywords, path
        if path.name != "wal.py":
            assert "from steerai.loop2.wal import start" not in text, path
    assert starters == ["loop2/ledger_start.py"]


def test_the_live_start_has_no_codec_and_no_switch() -> None:
    assert [f.name for f in dataclasses.fields(LedgerStart)] == ["root"]
    assert list(open_ledger.__code__.co_varnames[: open_ledger.__code__.co_argcount]) == [
        "task_id",
        "seam",
    ]
    assert not any("ledger" in f.name for f in dataclasses.fields(LiveConfig))
    assert not any("step" in f.name for f in dataclasses.fields(LiveConfig))


def test_off_windows_the_product_codec_refuses_closed_never_downgrades(
    monkeypatch: pytest.MonkeyPatch, root: Path
) -> None:
    """dpapi.py: on any other platform the call raises OSError; the start refuses before any
    file exists, and leaves no lock behind."""
    monkeypatch.setattr(wal, "start", REAL_START)
    monkeypatch.setattr(dpapi, "sys", SimpleNamespace(platform="linux"))
    with pytest.raises(LedgerStartError) as refused:
        open_ledger("t-1", LedgerStart(root=root))
    assert refused.value.message == "wal_unavailable"
    assert list(root.glob("*.v2wal")) == []
    assert _free(root, "t-1")


@pytest.mark.windows
def test_the_live_start_seals_with_dpapi(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    monkeypatch.setattr(wal, "start", REAL_START)
    opened = open_ledger("t-1", LedgerStart(root=root))
    path = opened.ledger.path
    opened.ledger.close()
    head = path.read_bytes().split(b"\n")[0]
    with pytest.raises(WalError, match="ledger_unreadable"):
        wal.unsettled(root, "t-1", codec=FAKE)  # not the fake codec's blob
    assert wal.unsettled(root, "t-1") == []  # DPAPI reads it back
    assert b"head" not in head


# ---- the world: the call order and the release on every path (A2) ------------------------------


def _spy_start(monkeypatch: pytest.MonkeyPatch, platform: Platform) -> None:
    inner = wal.start

    def start(at: Path, task_id: str) -> object:
        platform.calls.append("wal.start")
        return inner(at, task_id)

    monkeypatch.setattr(wal, "start", start)
    acquire = platform.fake_input.acquire_foreground

    def front(hwnd: int) -> str:
        platform.calls.append("front")
        return acquire(hwnd)

    platform.fake_input.acquire_foreground = front  # type: ignore[method-assign]  # a spy


def _world(platform: Platform, root: Path, **changes: Any) -> LiveWorld:
    return LiveWorld(_config(**changes), platform, ledger=LedgerStart(root=root))


def test_the_start_runs_after_the_session_and_before_the_window_comes_to_the_front(
    monkeypatch: pytest.MonkeyPatch, root: Path
) -> None:
    platform = Platform()
    _spy_start(monkeypatch, platform)
    world = _world(platform, root)
    try:
        assert platform.calls.count("wal.start") == 1
        assert "front" not in platform.calls
        world.bring_to_front()
        order = [c for c in platform.calls if c in {"session", "wal.start", "front"}]
        assert order == ["session", "wal.start", "front"]
        assert world.ledger_root == "override"
        assert not _free(root, "t-1")  # held for the task
    finally:
        world.close()
    assert _free(root, "t-1")


def test_the_ledger_is_held_by_the_thread_that_built_the_world(root: Path) -> None:
    """[V2.92] W4: the loop thread starts the ledger, so only it writes."""
    world = _world(Platform(), root)
    try:
        ledger = world._ledger
        assert ledger is not None
        _write(ledger)  # this thread built the world: accepted
    finally:
        world.close()


def test_a_world_without_a_ledger_start_never_starts_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    platform = Platform()
    _spy_start(monkeypatch, platform)
    world = LiveWorld(_config(), platform)
    world.close()
    assert "wal.start" not in platform.calls
    assert world.ledger_root is None


def test_an_unsettled_record_refuses_the_world_and_releases_everything(
    monkeypatch: pytest.MonkeyPatch, root: Path
) -> None:
    _unknown(root)
    platform = Platform()
    _spy_start(monkeypatch, platform)
    with pytest.raises(LedgerStartError) as refused:
        _world(platform, root)
    assert refused.value.facts()["detail"] == "unsettled_action"
    assert "front" not in platform.calls
    assert platform.monitor.probes == 0  # refused before the start probe sends anything
    assert platform.monitor.closed == 1
    assert platform.calls[-1] == "release_session"
    assert platform.prompts == []
    assert _free(root, "t-1") is False  # still refused: the record stays unsettled
    assert _root_free(root)
    assert not ledger_path(root, "t-1").exists()


def test_a_failure_after_the_start_releases_the_ledger(root: Path) -> None:
    platform = Platform()
    platform.monitor.seen = False  # the start probe is never proven: the world refuses
    with pytest.raises(Exception, match="probe_unproven_at_start"):
        _world(platform, root)
    assert platform.monitor.closed == 1
    assert _free(root, "t-1")


def test_an_exception_in_the_task_still_releases_the_ledger(root: Path) -> None:
    platform = Platform()
    with pytest.raises(RuntimeError, match="task failed"), _world(platform, root):
        raise RuntimeError("task failed")
    assert _free(root, "t-1")


def test_a_close_that_fails_still_releases_the_ledger(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _world(Platform(), root)

    def flush() -> str | None:
        raise RuntimeError("the debug flush failed")

    monkeypatch.setattr(world._debug, "flush", flush)
    with pytest.raises(RuntimeError, match="debug flush"):
        world.close()
    assert _free(root, "t-1")


def test_a_second_start_after_an_unknown_refuses_and_after_a_clear_passes(root: Path) -> None:
    stem = _unknown(root)
    with pytest.raises(LedgerStartError, match="unsettled_action"):
        _world(Platform(), root)
    clear(root, stem, 0, "sent_once", codec=FAKE, who="operator")
    world = _world(Platform(), root)
    world.close()


def test_a_world_held_ledger_refuses_another_world_of_the_same_task(root: Path) -> None:
    first = _world(Platform(), root)
    try:
        with pytest.raises(LedgerStartError) as refused:
            _world(Platform(), root)
        assert refused.value.facts() == {"detail": "ledger_locked", "ledger_root": "override"}
    finally:
        first.close()


# ---- A9: the live world touches the ledger only through the start and the close ---------------

WRITES = {"write_ahead", "mark_acting", "void", "close_record", "settle_on_kill", "_append"}


def test_the_live_world_never_writes_the_ledger() -> None:
    source = Path(live_world.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    uses: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in WRITES:
            uses.append(node.attr)
        if isinstance(node, ast.Attribute) and node.attr == "_ledger":
            uses.append("_ledger")
        if isinstance(node, ast.ImportFrom) and node.module == "steerai.loop2.wal":
            uses += [f"import {alias.name}" for alias in node.names]
        if isinstance(node, ast.Name) and node.id == "wal":
            uses.append("wal")
    assert not WRITES & set(uses)
    assert [u for u in uses if u.startswith("import ")] == ["import V2Ledger"]  # a type only
    assert "wal" not in uses
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)]
    on_ledger = [
        _called(c)
        for c in calls
        if isinstance(c.func, ast.Attribute)
        and isinstance(c.func.value, ast.Name)
        and c.func.value.id in {"ledger", "held"}
    ]
    assert on_ledger == ["close"]
    assert [c for c in calls if _called(c) == "open_ledger"] != []


# ---- no product path reaches the start ---------------------------------------------------------


def test_no_product_code_builds_a_world_with_a_ledger_start() -> None:
    for path in sorted(PRODUCT.rglob("*.py")):
        for call in _calls(path):
            if _called(call) == "LiveWorld":
                assert not any(k.arg == "ledger" for k in call.keywords), path
            if _called(call) == "LedgerStart":
                pytest.fail(f"{path}: a product path builds a LedgerStart")


def test_the_live_start_reads_no_environment_but_localappdata() -> None:
    source = Path(ledger_start.__file__).read_text(encoding="utf-8")
    reads = [
        c.args[0].value
        for c in _calls(Path(ledger_start.__file__))
        if _called(c) in {"get", "getenv"} and c.args and isinstance(c.args[0], ast.Constant)
    ]
    assert reads == ["LOCALAPPDATA"]
    assert "environ[" not in source


def test_step_4_stays_off() -> None:
    assert frozenset({3}) == LIVE_STEPS
    assert ready(4) is False


# ---- the command line: the blocked line and the observed marker (A2, F2) -----------------------


def _ledger_run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, root: Path | None) -> Run:
    """The command line given a world built with the ledger start, as the go-live builder
    will build it; the step flag itself is untouched (step 4 still refuses)."""
    monkeypatch.setattr(cli, "LiveWorld", functools.partial(LiveWorld, ledger=LedgerStart(root)))
    return Run(tmp_path)


def test_an_unsettled_record_is_a_blocked_line_with_closed_facts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, root: Path
) -> None:
    _unknown(root)
    run = _ledger_run(monkeypatch, tmp_path, root)
    _spy_start(monkeypatch, run.platform)
    assert run("--task-id", "t-blocked") == EXIT_BLOCKED
    assert run.result() == {
        "task_id": "t-blocked",
        "status": "blocked",
        "code": ErrorCode.GATE_BLOCKED.value,
        "detail": "unsettled_action",
        "verb": "click",
        "ledger_root": "override",
    }
    assert "front" not in run.platform.calls
    assert run.platform.prompts == []
    assert run.platform.fake_input.clicks == []
    assert run.platform.fake_input.bursts == []
    seen = run.stdout.getvalue() + run.stderr.getvalue()
    assert CANARY not in seen
    assert "Traceback" not in seen
    assert _root_free(root)
    assert not ledger_path(root, "t-blocked").exists()


def test_a_ledger_error_is_a_blocked_line_with_its_own_token(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, root: Path
) -> None:
    holder = _open(root, "t-held")
    try:
        run = _ledger_run(monkeypatch, tmp_path, root)
        assert run("--task-id", "t-held") == EXIT_BLOCKED
        assert run.result() == {
            "task_id": "t-held",
            "status": "blocked",
            "code": ErrorCode.GATE_BLOCKED.value,
            "detail": "ledger_locked",
            "ledger_root": "override",
        }
        assert CANARY not in run.stdout.getvalue() + run.stderr.getvalue()
    finally:
        holder.close()


def test_an_unset_localappdata_is_a_blocked_line(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run = _ledger_run(monkeypatch, tmp_path, None)
    monkeypatch.delenv("LOCALAPPDATA")
    assert run("--task-id", "t-unset") == EXIT_BLOCKED
    assert run.result()["detail"] == "ledger_root_unset"
    assert "Traceback" not in run.stderr.getvalue()


def test_the_line_carries_the_marker_of_the_root_opened_not_the_one_declared(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, appdata: Path
) -> None:
    """The run was declared with an override root, but the world opened the default one."""
    monkeypatch.setattr(cli, "run_task", lambda _task, _ports: _bare(asks=1))
    run = _ledger_run(monkeypatch, tmp_path, _default(appdata))
    run.deps = dataclasses.replace(run.deps, ledger_root=tmp_path / f"{CANARY}-declared")
    run("--task-id", "t-marker")
    assert run.result()["ledger_root"] == "default"
    assert CANARY not in run.stdout.getvalue()
    assert _free(_default(appdata), "t-marker")


def test_the_run_releases_the_ledger_when_it_ends(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, root: Path
) -> None:
    monkeypatch.setattr(cli, "run_task", lambda _task, _ports: _bare(asks=1))
    run = _ledger_run(monkeypatch, tmp_path, root)
    run("--task-id", "t-ends")
    assert run.result()["ledger_root"] == "override"
    assert _free(root, "t-ends")


# ---- a step 3 run is untouched ([V2.180] invariant 11) -----------------------------------------


def test_a_step_3_run_never_starts_a_ledger(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, appdata: Path
) -> None:
    def never(*_args: object, **_kw: object) -> object:
        raise AssertionError("a step 3 run started the ledger")

    monkeypatch.setattr(wal, "start", never)
    run = Run(tmp_path)
    run("--task-id", "t-step3")
    result = run.result()
    assert "ledger" not in json.dumps(result)
    assert not (appdata / "steer").exists()


def test_the_blocked_line_shape_of_any_other_start_refusal_is_unchanged(
    tmp_path: Path,
) -> None:
    platform = Platform()
    platform.session = "held"
    run = Run(tmp_path, platform)
    assert run("--task-id", "t-held") == EXIT_BLOCKED
    assert run.result() == {
        "task_id": "t-held",
        "status": "blocked",
        "code": ErrorCode.GATE_BLOCKED.value,
        "detail": "steer_already_running",
    }


def test_the_environment_cannot_reach_the_start(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A step 3 run with ledger-like variables set starts nothing (the flags: no option holds
    `ledger`, `test_step4_final_line.test_the_v2_command_line_defines_no_ledger_option`)."""
    for name in ("STEER_LEDGER", "STEER_LEDGER_ROOT", "STEER_STEP", "STEER_V2_LEDGER"):
        monkeypatch.setenv(name, "1")
    calls: list[object] = []
    monkeypatch.setattr(wal, "start", lambda *a, **_k: calls.append(a))
    run = Run(tmp_path)
    run("--task-id", "t-env")
    assert calls == []
    assert "ledger_root" not in run.result()


# ---- a holder that dies: the OS gives the locks back (LockFileEx remarks) ----------------------

_LIVE_HOLDER = """
import functools, sys
from pathlib import Path
from steerai.loop2 import wal
from steerai.loop2.ledger_start import LedgerStart, open_ledger
from tests.loop2.test_wal import FAKE
wal.start = functools.partial(wal.start, codec=FAKE)
opened = open_ledger("t-1", LedgerStart(root=Path(sys.argv[1])))
sys.stdout.write("held\\n")
sys.stdout.flush()
sys.stdin.readline()
"""
RELEASE_WAIT_S = 10.0
"""How long the test waits for the OS to release a dead holder's lock ("depends upon available
system resources", LockFileEx remarks): a bound, never a retry of the assertion."""


def test_a_killed_holder_of_the_live_start_frees_the_task_for_the_next_start(root: Path) -> None:
    holder = subprocess.Popen(  # noqa: S603 - this interpreter, a fixed script, no shell
        [sys.executable, "-c", _LIVE_HOLDER, str(root)],
        cwd=REPO,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline().strip() == b"held"
        with pytest.raises(LedgerStartError, match="ledger_locked"):
            open_ledger("t-1", LedgerStart(root=root))
        holder.kill()
        holder.wait(timeout=60)
        deadline = time.monotonic() + RELEASE_WAIT_S
        while not _free(root, "t-1"):
            assert time.monotonic() < deadline, "the dead holder's lock was never released"
            time.sleep(0.05)
    finally:
        if holder.poll() is None:
            holder.kill()
        holder.wait(timeout=60)
        for stream in (holder.stdin, holder.stdout):
            if stream is not None:
                stream.close()
