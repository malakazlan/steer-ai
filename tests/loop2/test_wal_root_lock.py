"""X15 and [V2.191] (4), [V2.192]: `wal.start` takes a lock over the whole ledger root before it
scans every ledger and creates its own, and the ledger it returns holds that lock until it is
closed: one step 4 task per root (two threads, two sessions, two processes). A held root is
waited for, bounded, then refused `ledger_root_busy`; only a contention error is waited on; a
holder that dies has its lock released by the OS. Every OS error on the start path is the closed
`wal_unavailable`, and the task lock and the root lock are given back on any exit of a start
that returns no ledger. The operator's clear and retire take the root lock too."""

from __future__ import annotations

import errno
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace

import pytest

from steerai.loop2 import wal
from steerai.loop2.record import UNSETTLED, StartRefusal
from steerai.loop2.wal import (
    ROOT_LOCK,
    V2Ledger,
    WalError,
    clear,
    findings,
    ledger_path,
    retire,
    start,
    unsettled,
)
from tests.loop2.test_wal import FAKE, REPO, _open, _torn, _write

JOIN_S = 30.0
CANARY = "qzrootcanaryqz"


def _root_free(root: Path) -> bool:
    """True when the root lock can be taken at once (and it is given back)."""
    try:
        fd = wal._take_root_lock(root, 0.0)
    except WalError:
        return False
    wal._release(fd)
    return True


def _task_free(root: Path, task_id: str) -> bool:
    """True when the task's lock can be taken at once (and it is given back)."""
    try:
        fd = wal._take_lock(root, wal._stem(task_id))
    except WalError:
        return False
    wal._release(fd)
    return True


@pytest.fixture
def held(tmp_path: Path) -> Iterator[int]:
    """The root lock held by this test through its own handle, released at the end."""
    fd = wal._take_root_lock(tmp_path, 0.0)
    try:
        yield fd
    finally:
        wal._release(fd)


def _spy_scan(monkeypatch: pytest.MonkeyPatch, root: Path) -> list[bool]:
    """Each scan of the other ledgers, recorded with whether the root was free at that moment."""
    seen: list[bool] = []
    original = wal._others

    def others(at: Path, own: Path | None) -> list[Path]:
        seen.append(_root_free(root))
        return original(at, own)

    monkeypatch.setattr(wal, "_others", others)
    return seen


def _unsettled(root: Path, task_id: str = "run-1") -> V2Ledger:
    """A ledger left with an acting record (unsettled), closed again."""
    ledger = _open(root, task_id)
    ledger.mark_acting(_write(ledger))
    ledger.close()
    return ledger


# ---- the scan and the create run under the root lock --------------------------------------------


def test_the_scan_of_every_ledger_runs_under_the_root_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _open(tmp_path, "run-1").close()
    seen = _spy_scan(monkeypatch, tmp_path)
    _open(tmp_path, "run-2").close()
    assert seen == [False]
    assert _root_free(tmp_path)


def test_the_create_runs_under_the_root_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[bool] = []
    original = wal._create

    def create(path: Path, task_id: str, codec: wal.Codec) -> tuple[int, wal._State]:
        seen.append(_root_free(tmp_path))
        return original(path, task_id, codec)

    monkeypatch.setattr(wal, "_create", create)
    _open(tmp_path).close()
    assert seen == [False]


# ---- [V2.191] (4): held for the life of the ledger ----------------------------------------------


def test_the_root_lock_is_held_until_the_ledger_closes(tmp_path: Path) -> None:
    ledger = _open(tmp_path)
    try:
        assert not _root_free(tmp_path)
        with pytest.raises(WalError, match="ledger_root_busy"):
            start(tmp_path, "t-2", codec=FAKE, root_wait_s=0.2)
        assert not ledger_path(tmp_path, "t-2").exists()
    finally:
        ledger.close()
    assert _root_free(tmp_path)
    _open(tmp_path, "t-2").close()


def test_closing_twice_releases_once(tmp_path: Path) -> None:
    ledger = _open(tmp_path)
    ledger.close()
    ledger.close()
    assert _root_free(tmp_path)


def test_a_refused_start_gives_both_locks_back(tmp_path: Path) -> None:
    _unsettled(tmp_path)
    assert isinstance(start(tmp_path, "run-2", codec=FAKE), StartRefusal)
    assert _root_free(tmp_path)
    assert _task_free(tmp_path, "run-2")


@pytest.mark.parametrize("damage", ["torn", "locked"])
def test_a_start_that_raises_gives_the_root_lock_back(tmp_path: Path, damage: str) -> None:
    if damage == "torn":
        _open(tmp_path, "run-1").close()
        _torn(ledger_path(tmp_path, "run-1"))
        token = "ledger_unreadable"  # noqa: S105 - a closed token
        held_fd = None
    else:  # the task lock held without the root lock (an operator that died mid-command)
        token = "ledger_locked"  # noqa: S105 - a closed token
        held_fd = wal._take_lock(tmp_path, wal._stem("run-1"))
    try:
        with pytest.raises(WalError, match=token):
            start(tmp_path, "run-1" if held_fd is not None else "run-2", codec=FAKE)
        assert _root_free(tmp_path)
    finally:
        if held_fd is not None:
            wal._release(held_fd)


def test_the_root_lock_file_is_never_read_as_a_ledger(tmp_path: Path) -> None:
    _open(tmp_path).close()
    assert (tmp_path / ROOT_LOCK).exists()
    assert unsettled(tmp_path, codec=FAKE) == []
    assert findings(tmp_path, codec=FAKE) == []
    assert not ROOT_LOCK.endswith(".v2wal")


# ---- a held root: a bounded wait, then a closed refusal -----------------------------------------


@pytest.mark.usefixtures("held")
def test_a_held_root_refuses_the_start_after_a_bounded_wait(tmp_path: Path) -> None:
    began = time.monotonic()
    with pytest.raises(WalError, match="ledger_root_busy") as refused:
        start(tmp_path, "t-1", codec=FAKE, root_wait_s=0.2)
    took = time.monotonic() - began
    assert refused.value.token == "ledger_root_busy"  # noqa: S105 - a closed token
    assert 0.2 <= took < 5.0
    assert not ledger_path(tmp_path, "t-1").exists()


def test_the_start_goes_once_the_holder_lets_go(tmp_path: Path) -> None:
    fd = wal._take_root_lock(tmp_path, 0.0)
    released = threading.Event()

    def let_go() -> None:
        wal._release(fd)
        released.set()

    timer = threading.Timer(0.2, let_go)
    timer.start()
    try:
        ledger = start(tmp_path, "t-1", codec=FAKE, root_wait_s=10.0)
        assert isinstance(ledger, V2Ledger)
        ledger.close()
    finally:
        timer.cancel()
        timer.join(JOIN_S)
        if not released.is_set():  # LS-12: the handle is released exactly once
            wal._release(fd)


def test_the_default_wait_is_bounded() -> None:
    assert 0 < wal.ROOT_WAIT_S <= 10.0
    assert 0 < wal.ROOT_POLL_S < wal.ROOT_WAIT_S


def _next_fd() -> int:
    """The lowest free descriptor number: a descriptor leaked since would take it."""
    fd = os.open(os.devnull, os.O_RDONLY)
    os.close(fd)
    return fd


@pytest.mark.usefixtures("held")
def test_busy_refusals_leak_no_handle(tmp_path: Path) -> None:
    before = _next_fd()
    for _ in range(5):
        with pytest.raises(WalError, match="ledger_root_busy"):
            start(tmp_path, "t-1", codec=FAKE, root_wait_s=0.0)
    assert _next_fd() == before


def test_refused_and_failed_starts_leak_no_handle(tmp_path: Path) -> None:
    _unsettled(tmp_path)
    before = _next_fd()
    for _ in range(3):
        assert isinstance(start(tmp_path, "run-2", codec=FAKE), StartRefusal)
    _torn(ledger_path(tmp_path, "run-1"))
    for _ in range(3):
        with pytest.raises(WalError, match="ledger_unreadable"):
            start(tmp_path, "run-2", codec=FAKE)
    assert _next_fd() == before


# ---- LS-08, LS-09: only contention is waited on ------------------------------------------------


def test_a_second_handle_is_refused_with_a_contention_errno(held: int, tmp_path: Path) -> None:
    """CPython's `msvcrt.locking` raises from the CRT's errno (PC/msvcrtmodule.c,
    `PyErr_SetFromErrno`); `_locking` sets EACCES on a locking violation (CRT `_locking`
    docs); `flock` with LOCK_NB fails EWOULDBLOCK (flock(2)). Measured here."""
    del held
    fd = os.open(tmp_path / ROOT_LOCK, os.O_RDWR | wal._BINARY)
    try:
        with pytest.raises(OSError) as refused:  # noqa: PT011 - the errno is what is checked
            wal._lock(fd)
    finally:
        os.close(fd)
    assert refused.value.errno in wal.CONTENDED
    expected = {errno.EACCES} if sys.platform == "win32" else {errno.EWOULDBLOCK, errno.EAGAIN}
    assert expected == wal.CONTENDED


def test_another_lock_error_is_unavailable_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_fd: int) -> None:
        raise OSError(errno.EBADF, f"bad handle {CANARY}")

    monkeypatch.setattr(wal, "_lock", broken)
    began = time.monotonic()
    with pytest.raises(WalError) as refused:
        start(tmp_path, "t-1", codec=FAKE, root_wait_s=5.0)
    assert refused.value.token == "wal_unavailable"  # noqa: S105 - a closed token
    assert time.monotonic() - began < 1.0  # not waited on
    assert CANARY not in str(refused.value)
    monkeypatch.undo()
    assert _root_free(tmp_path)


def test_a_root_lock_file_that_cannot_be_opened_is_its_own_refusal(tmp_path: Path) -> None:
    (tmp_path / ROOT_LOCK).mkdir()  # a directory where the lock file goes
    with pytest.raises(WalError) as refused:
        start(tmp_path, "t-1", codec=FAKE, root_wait_s=5.0)
    assert refused.value.token == "ledger_root_lock_unusable"  # noqa: S105 - a closed token
    assert not ledger_path(tmp_path, "t-1").exists()


# ---- [V2.191] (2), LS-11: an OS error on the start path is closed, and the locks go back -----


def _raising(error: BaseException) -> Callable[..., object]:
    def fail(*_args: object, **_kw: object) -> object:
        raise error

    return fail


@pytest.mark.parametrize("where", ["_damaged_marker_path", "_others", "_replay", "_create"])
def test_an_os_error_anywhere_in_the_start_is_wal_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    _open(tmp_path, "run-1").close()  # so the scan has a file to read
    monkeypatch.setattr(wal, where, _raising(PermissionError(13, "denied", f"C:\\{CANARY}")))
    with pytest.raises(WalError) as refused:
        start(tmp_path, "run-2", codec=FAKE)
    error = refused.value
    assert error.token == "wal_unavailable"  # noqa: S105 - a closed token
    assert CANARY not in str(error)
    assert error.__suppress_context__
    assert error.__cause__ is None
    monkeypatch.undo()
    assert _root_free(tmp_path)
    assert _task_free(tmp_path, "run-2")


def test_any_exit_of_the_start_gives_both_locks_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """LS-11: even a KeyboardInterrupt mid-scan leaves no lock held."""
    _open(tmp_path, "run-1").close()
    monkeypatch.setattr(wal, "_replay", _raising(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        start(tmp_path, "run-2", codec=FAKE)
    monkeypatch.undo()
    assert _root_free(tmp_path)
    assert _task_free(tmp_path, "run-2")


def test_a_directory_that_cannot_be_made_is_wal_unavailable_without_its_path(
    tmp_path: Path,
) -> None:
    blocker = tmp_path / CANARY
    blocker.write_bytes(b"")
    with pytest.raises(WalError) as refused:
        start(blocker / "root", "t-1", codec=FAKE)
    assert refused.value.token == "wal_unavailable"  # noqa: S105 - a closed token
    assert CANARY not in str(refused.value)
    assert refused.value.__suppress_context__


# ---- LS-05: the retired check runs under the task lock -----------------------------------------


def test_the_retired_check_runs_after_the_task_lock_is_taken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[bool] = []
    original = wal._damaged_marker_path

    def retired(root: Path, stem: str) -> Path:
        seen.append(_task_free(tmp_path, "t-1"))
        return original(root, stem)

    monkeypatch.setattr(wal, "_damaged_marker_path", retired)
    _open(tmp_path).close()
    assert seen == [False]


# ---- LS-07: a stray `.v2wal` can be retired ------------------------------------------------------


def test_a_stray_ledger_file_refuses_every_start_until_the_operator_retires_it(
    tmp_path: Path,
) -> None:
    stray = tmp_path / "notes.v2wal"
    stray.write_bytes(b"not a ledger\n")
    with pytest.raises(WalError, match="ledger_unreadable"):
        start(tmp_path, "t-1", codec=FAKE)
    moved = retire(tmp_path, "notes.v2wal", codec=FAKE)
    assert not stray.exists()
    assert moved.parent == tmp_path
    assert not moved.name.endswith(".v2wal")
    _open(tmp_path).close()


@pytest.mark.parametrize(
    "name", ["../x.v2wal", "sub/x.v2wal", "sub\\x.v2wal", "x.txt", ".v2wal", "C:x.v2wal", ""]
)
def test_the_retire_takes_only_a_plain_name_in_the_root(tmp_path: Path, name: str) -> None:
    with pytest.raises(WalError, match="ledger_absent"):
        retire(tmp_path / "root", name, codec=FAKE)


# ---- LS-10: the operator's commands take the root lock ----------------------------------------


def test_the_operator_commands_wait_for_the_root_and_refuse_busy(tmp_path: Path) -> None:
    ledger = _open(tmp_path, "run-1")
    ledger.mark_acting(_write(ledger))
    stem = ledger.path.stem
    try:  # a running task holds the root: the operator's write waits, then is refused busy
        with pytest.raises(WalError, match="ledger_root_busy"):
            clear(tmp_path, stem, 0, "sent_once", codec=FAKE, who="op", root_wait_s=0.2)
        with pytest.raises(WalError, match="ledger_root_busy"):
            retire(tmp_path, stem, codec=FAKE, root_wait_s=0.2)
    finally:
        ledger.close()
    clear(tmp_path, stem, 0, "sent_once", codec=FAKE, who="op")
    assert _root_free(tmp_path)
    _open(tmp_path, "run-2").close()


@pytest.mark.parametrize("command", ["clear", "retire"])
def test_the_operator_commands_hold_the_root_while_they_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    ledger = _unsettled(tmp_path)
    if command == "retire":
        _torn(ledger.path)
    seen: list[bool] = []
    original = wal._write_all

    def write_all(fd: int, data: bytes) -> None:
        seen.append(_root_free(tmp_path))
        original(fd, data)

    monkeypatch.setattr(wal, "_write_all", write_all)
    if command == "clear":
        clear(tmp_path, ledger.path.stem, 0, "sent_once", codec=FAKE, who="op")
    else:
        retire(tmp_path, ledger.path.stem, codec=FAKE)
    assert seen
    assert not any(seen)


# ---- LS-15: a network root is refused; the local path forms ------------------------------------


@pytest.mark.parametrize("remote", ["\\\\server\\share\\steer", "\\\\?\\UNC\\server\\share\\steer"])
@pytest.mark.windows
def test_a_root_on_a_network_share_is_refused(remote: str) -> None:
    with pytest.raises(WalError) as refused:
        start(Path(remote), "t-1", codec=FAKE)
    assert refused.value.token == "ledger_root_remote"  # noqa: S105 - a closed token


@pytest.mark.windows
def test_a_mapped_network_drive_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows only: off Windows `tmp_path` has no drive letter, so no drive type is read."""
    monkeypatch.setattr(wal, "_drive_remote", lambda _drive: True)
    with pytest.raises(WalError, match="ledger_root_remote"):
        start(tmp_path, "t-1", codec=FAKE)
    assert not ledger_path(tmp_path, "t-1").exists()


@pytest.mark.parametrize(("remote", "token"), [(True, "ledger_root_remote"), (False, None)])
def test_a_drive_letter_root_asks_the_drive_reader(
    remote: bool, token: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pure, everywhere: a drive-letter root is refused exactly when its reader says remote."""
    asked: list[str] = []

    def reader(drive: str) -> bool:
        asked.append(drive)
        return remote

    monkeypatch.setattr(wal, "_drive_remote", reader)
    if token is None:
        wal._check_root(PureWindowsPath("Z:\\steer"))
    else:
        with pytest.raises(WalError) as refused:
            wal._check_root(PureWindowsPath("Z:\\steer"))
        assert refused.value.token == token
    assert asked == ["Z:"]


def test_off_windows_no_drive_reads_as_remote(monkeypatch: pytest.MonkeyPatch) -> None:
    """Off Windows the drive reader is defined: never remote, and no Windows call is made."""
    monkeypatch.setattr(wal, "sys", SimpleNamespace(platform="linux"))
    assert wal._drive_remote("Z:") is False


@pytest.mark.parametrize("relative", ["C:steer", "\\steer", "steer"])
@pytest.mark.windows
def test_a_drive_or_root_relative_root_is_refused(relative: str) -> None:
    with pytest.raises(WalError, match="wal_unavailable"):
        start(Path(relative), "t-1", codec=FAKE)


@pytest.mark.windows
def test_the_extended_and_the_short_forms_of_a_local_root_are_accepted(tmp_path: Path) -> None:
    import ctypes  # noqa: PLC0415 - Windows only

    root = tmp_path / "long name root"
    root.mkdir()
    buffer = ctypes.create_unicode_buffer(32768)
    size = ctypes.windll.kernel32.GetShortPathNameW(str(root), buffer, len(buffer))
    assert size > 0
    for form in (Path("\\\\?\\" + str(root)), Path(buffer.value)):
        ledger = start(form, "t-1", codec=FAKE)
        assert isinstance(ledger, V2Ledger)
        ledger.close()
    assert len(list(root.glob("*.v2wal"))) == 1  # every form is the one root


# ---- two real threads ---------------------------------------------------------------------------


def _threads(work: Callable[[int], None], count: int) -> None:
    threads = [threading.Thread(target=work, args=(i,)) for i in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(JOIN_S)
    assert not any(t.is_alive() for t in threads)


def test_two_threads_never_hold_a_ledger_of_one_root_at_the_same_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inside = 0
    most = 0
    count = threading.Lock()
    original = wal._others

    def others(at: Path, own: Path | None) -> list[Path]:
        nonlocal inside, most
        with count:
            inside += 1
            most = max(most, inside)
        time.sleep(0.05)  # a slow scan: a second start that did not wait would overlap it
        with count:
            inside -= 1
        return original(at, own)

    monkeypatch.setattr(wal, "_others", others)
    opened: list[object] = []
    holding = 0
    most_holding = 0

    def run(i: int) -> None:
        nonlocal holding, most_holding
        result = start(tmp_path, f"run-{i}", codec=FAKE, root_wait_s=JOIN_S)
        opened.append(result)
        if isinstance(result, V2Ledger):
            with count:
                holding += 1
                most_holding = max(most_holding, holding)
            time.sleep(0.02)
            with count:
                holding -= 1
            result.close()

    _threads(run, 4)
    assert (most, most_holding) == (1, 1)
    assert len(opened) == 4
    assert all(isinstance(o, V2Ledger) for o in opened)


def test_a_start_beside_another_tasks_open_ledger_never_passes(tmp_path: Path) -> None:
    """The tester's race: a start around another task's acting write. While that ledger is
    open every start is busy; once it closes, its record refuses."""
    written = threading.Event()
    finish = threading.Event()
    failures: list[BaseException] = []

    def first(_i: int) -> None:
        try:
            ledger = _open(tmp_path, "run-1")
            try:
                ledger.mark_acting(_write(ledger))  # on its own thread ([V2.92] W4)
                written.set()
                finish.wait(JOIN_S)
            finally:
                ledger.close()
        except BaseException as exc:  # noqa: BLE001 - handed to the test thread and re-raised
            failures.append(exc)
            written.set()

    thread = threading.Thread(target=first, args=(0,))
    thread.start()
    try:
        assert written.wait(JOIN_S)
        assert not failures
        for _ in range(3):
            with pytest.raises(WalError, match="ledger_root_busy"):
                start(tmp_path, "run-2", codec=FAKE, root_wait_s=0.05)
    finally:
        finish.set()
        thread.join(JOIN_S)
    assert not thread.is_alive()
    assert not failures
    refusal = start(tmp_path, "run-2", codec=FAKE, root_wait_s=JOIN_S)
    assert refusal == StartRefusal(token=UNSETTLED, verb="click", role="Button")
    assert not ledger_path(tmp_path, "run-2").exists()


# ---- two processes ------------------------------------------------------------------------------

_HOLDER = """
import sys
from pathlib import Path
from steerai.loop2 import wal
from tests.loop2.test_wal import FAKE
root = Path(sys.argv[1])
if sys.argv[2] == "root":
    fd = wal._take_root_lock(root, 0.0)
else:
    ledger = wal.start(root, "held", codec=FAKE)
sys.stdout.write("held\\n")
sys.stdout.flush()
sys.stdin.readline()
"""


def _holder(root: Path, what: str) -> subprocess.Popen[bytes]:
    holder = subprocess.Popen(  # noqa: S603 - this interpreter, a fixed script, no shell
        [sys.executable, "-c", _HOLDER, str(root), what],
        cwd=REPO,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    assert holder.stdout is not None
    assert holder.stdout.readline().strip() == b"held"
    return holder


def _reap(holder: subprocess.Popen[bytes]) -> None:
    if holder.poll() is None:
        holder.kill()
    holder.wait(timeout=JOIN_S)
    for stream in (holder.stdin, holder.stdout):
        if stream is not None:
            stream.close()


@pytest.mark.parametrize("what", ["root", "ledger"])
def test_a_root_held_by_another_process_refuses_and_its_death_frees_it(
    tmp_path: Path, what: str
) -> None:
    holder = _holder(tmp_path, what)
    try:
        with pytest.raises(WalError, match="ledger_root_busy"):
            start(tmp_path, "t-1", codec=FAKE, root_wait_s=0.2)
        holder.kill()  # the holder dies with the lock held: the OS releases it
        holder.wait(timeout=JOIN_S)
        ledger = start(tmp_path, "t-1", codec=FAKE, root_wait_s=10.0)
        assert isinstance(ledger, V2Ledger)
        ledger.close()
    finally:
        _reap(holder)


def test_a_ledger_held_by_another_process_frees_the_root_when_it_closes(tmp_path: Path) -> None:
    holder = _holder(tmp_path, "ledger")
    try:
        with pytest.raises(WalError, match="ledger_root_busy"):
            start(tmp_path, "t-1", codec=FAKE, root_wait_s=0.2)
        assert holder.stdin is not None
        holder.stdin.write(b"\n")
        holder.stdin.flush()
        assert holder.wait(timeout=JOIN_S) == 0  # it exits: its ledger closes
        ledger = start(tmp_path, "t-1", codec=FAKE, root_wait_s=10.0)
        assert isinstance(ledger, V2Ledger)
        ledger.close()
    finally:
        _reap(holder)
