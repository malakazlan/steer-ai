"""X15 ([V2.181] note, packet 4c.5 section 0): `wal.start` holds a lock over the whole ledger
root while it scans every ledger and creates its own, so two starts (two threads, two sessions,
two processes) never both pass the unsettled scan at once. A held root is waited for, bounded,
then refused `ledger_root_busy`; a holder that dies has its lock released by the OS."""

from __future__ import annotations

import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from steerai.loop2 import wal
from steerai.loop2.record import UNSETTLED, StartRefusal
from steerai.loop2.wal import ROOT_LOCK, V2Ledger, WalError, findings, ledger_path, start, unsettled
from tests.loop2.test_wal import FAKE, REPO, _open, _torn, _write

JOIN_S = 30.0


def _root_free(root: Path) -> bool:
    """True when the root lock can be taken at once (and it is given back)."""
    try:
        fd = wal._take_root_lock(root, 0.0)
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


def test_the_root_lock_is_given_back_once_the_start_returns(tmp_path: Path) -> None:
    ledger = _open(tmp_path)
    try:
        assert _root_free(tmp_path)  # the task lock stays held, the root lock does not
    finally:
        ledger.close()


def test_a_refused_start_gives_the_root_lock_back(tmp_path: Path) -> None:
    first = _open(tmp_path, "run-1")
    first.mark_acting(_write(first))
    first.close()
    assert isinstance(start(tmp_path, "run-2", codec=FAKE), StartRefusal)
    assert _root_free(tmp_path)


@pytest.mark.parametrize("damage", ["torn", "locked"])
def test_a_start_that_raises_gives_the_root_lock_back(tmp_path: Path, damage: str) -> None:
    if damage == "torn":
        _open(tmp_path, "run-1").close()
        _torn(ledger_path(tmp_path, "run-1"))
        token, holder = "ledger_unreadable", None
    else:
        token, holder = "ledger_locked", _open(tmp_path, "run-1")
    try:
        with pytest.raises(WalError, match=token):
            start(tmp_path, "run-1" if holder else "run-2", codec=FAKE)
        assert _root_free(tmp_path)
    finally:
        if holder is not None:
            holder.close()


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
    timer = threading.Timer(0.2, wal._release, args=(fd,))
    timer.start()
    try:
        ledger = start(tmp_path, "t-1", codec=FAKE, root_wait_s=10.0)
        assert isinstance(ledger, V2Ledger)
        ledger.close()
    finally:
        timer.join(JOIN_S)
        wal._release(fd)  # a no-op once the timer ran; the cleanup if it did not


def test_the_default_wait_is_bounded() -> None:
    assert 0 < wal.ROOT_WAIT_S <= 10.0
    assert 0 < wal.ROOT_POLL_S < wal.ROOT_WAIT_S


# ---- two real threads ---------------------------------------------------------------------------


def _threads(work: Callable[[int], None], count: int) -> None:
    threads = [threading.Thread(target=work, args=(i,)) for i in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(JOIN_S)
    assert not any(t.is_alive() for t in threads)


def test_two_threads_never_scan_at_the_same_time(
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

    def run(i: int) -> None:
        result = start(tmp_path, f"run-{i}", codec=FAKE, root_wait_s=JOIN_S)
        opened.append(result)
        if isinstance(result, V2Ledger):
            result.close()

    _threads(run, 4)
    assert most == 1
    assert len(opened) == 4
    assert all(isinstance(o, V2Ledger) for o in opened)


def test_a_record_left_unsettled_by_the_first_thread_refuses_the_second(tmp_path: Path) -> None:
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
        refusal = start(tmp_path, "run-2", codec=FAKE, root_wait_s=JOIN_S)
        assert refusal == StartRefusal(token=UNSETTLED, verb="click", role="Button")
        assert not ledger_path(tmp_path, "run-2").exists()
    finally:
        finish.set()
        thread.join(JOIN_S)
    assert not thread.is_alive()
    assert not failures


# ---- two processes ------------------------------------------------------------------------------

_ROOT_HOLDER = """
import sys
from pathlib import Path
from steerai.loop2 import wal
fd = wal._take_root_lock(Path(sys.argv[1]), 0.0)
sys.stdout.write("held\\n")
sys.stdout.flush()
sys.stdin.readline()
"""


def _holder(root: Path) -> subprocess.Popen[bytes]:
    holder = subprocess.Popen(  # noqa: S603 - this interpreter, a fixed script, no shell
        [sys.executable, "-c", _ROOT_HOLDER, str(root)],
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


def test_a_root_held_by_another_process_refuses_and_its_death_frees_it(tmp_path: Path) -> None:
    holder = _holder(tmp_path)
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
