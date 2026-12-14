"""Settled ledgers retired to `<root>/retired/` and read back by task id ([V2.222] (4) P12,
[V2.234] G1a). The reads go through the module's test seam (a temporary root and the fake codec),
never the real profile folder."""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

from steerai.loop2 import wal
from steerai.loop2.record import UNSETTLED, Finding, Kind, StartRefusal
from steerai.loop2.wal import (
    V2Ledger,
    WalError,
    clear,
    ledger_path,
    replay_retired,
    retired_path,
    start,
    unsettled,
)
from tests.loop2.test_wal import BREAKS, FAKE, _open, _write
from tests.loop2.test_wal_root_lock import JOIN_S, _holder, _reap, _root_free, _task_free
from tests.loop2.world_fakes import GO, SEND, act


def _settled_ledger(root: Path, task_id: str = "t-1") -> None:
    ledger = _open(root, task_id)
    ledger.close_record(ledger.mark_acting(_write(ledger)), "delivered_verified")
    ledger.close()


def _by_hand(root: Path, task_id: str = "t-1") -> Path:
    """The file moved to `retired/` without the product's retirement: the read under test."""
    target = retired_path(root, task_id)
    target.parent.mkdir(exist_ok=True)
    shutil.move(ledger_path(root, task_id), target)
    return target


def test_a_retired_file_lives_under_retired_with_the_ledgers_own_name(tmp_path: Path) -> None:
    path = retired_path(tmp_path, "t-1")
    assert path.parent == tmp_path / wal.RETIRED_DIR
    assert path.name == ledger_path(tmp_path, "t-1").name


def test_a_retired_file_is_replayed_by_its_task_id(tmp_path: Path) -> None:
    _settled_ledger(tmp_path)
    _by_hand(tmp_path)
    replay = replay_retired(tmp_path, "t-1", codec=FAKE)
    assert replay.ledger == ledger_path(tmp_path, "t-1").stem
    assert [(r.seq, r.verb, r.role, r.phase, r.outcome, r.finding) for r in replay.records] == [
        (0, "click", "Button", "verified", "delivered_verified", None)
    ]


def test_the_replay_writes_nothing_and_takes_no_lock(tmp_path: Path) -> None:
    _settled_ledger(tmp_path)
    path = _by_hand(tmp_path)
    before = sorted(p.name for p in tmp_path.rglob("*")), path.read_bytes()
    replay_retired(tmp_path, "t-1", codec=FAKE)
    assert (sorted(p.name for p in tmp_path.rglob("*")), path.read_bytes()) == before


def test_a_missing_retired_file_is_absent(tmp_path: Path) -> None:
    with pytest.raises(WalError, match="ledger_absent"):
        replay_retired(tmp_path, "t-1", codec=FAKE)
    _settled_ledger(tmp_path)  # a live file at the top level is not a retired one
    with pytest.raises(WalError, match="ledger_absent"):
        replay_retired(tmp_path, "t-1", codec=FAKE)


@pytest.mark.parametrize("damage", BREAKS, ids=lambda f: f.__name__.strip("_"))
def test_a_damaged_retired_file_fails_closed(
    tmp_path: Path, damage: Callable[[Path], None]
) -> None:
    _settled_ledger(tmp_path)
    damage(_by_hand(tmp_path))
    with pytest.raises(WalError, match="ledger_unreadable"):
        replay_retired(tmp_path, "t-1", codec=FAKE)


def test_another_tasks_file_under_the_name_fails_closed(tmp_path: Path) -> None:
    _settled_ledger(tmp_path, "t-1")
    _settled_ledger(tmp_path, "t-2")
    _by_hand(tmp_path, "t-1").write_bytes(ledger_path(tmp_path, "t-2").read_bytes())
    with pytest.raises(WalError, match="ledger_unreadable"):
        replay_retired(tmp_path, "t-1", codec=FAKE)


def test_a_retired_file_under_another_codec_fails_closed(tmp_path: Path) -> None:
    _settled_ledger(tmp_path)
    _by_hand(tmp_path)
    other = wal.Codec(protect=FAKE.protect, unprotect=lambda _b: b"{}")
    with pytest.raises(WalError, match="ledger_unreadable"):
        replay_retired(tmp_path, "t-1", codec=other)


# ---- [V2.236] (1): what is settled, judged from the file on disk --------------------------------


class CrashError(RuntimeError):
    """A crash injected into a step of retirement or of the move back."""


def _closed(ledger: V2Ledger, outcome: str, *, kind: Kind = "commit") -> None:
    ledger.close_record(ledger.mark_acting(_write(ledger, kind=kind)), outcome)


def _leave(root: Path, outcomes: list[str], *, kind: Kind = "commit") -> None:
    """A ledger of task t-1 whose records close with `outcomes` in order, closed (not ended)."""
    ledger = _open(root)
    for outcome in outcomes:
        _closed(ledger, outcome, kind=kind)
    ledger.close()


def _ended(root: Path, build: Callable[[V2Ledger], object]) -> bool:
    ledger = _open(root)
    build(ledger)
    return ledger.end()


def _assert_retired(root: Path, task_id: str = "t-1") -> None:
    assert not ledger_path(root, task_id).exists()
    assert retired_path(root, task_id).is_file()


def _assert_live(root: Path, task_id: str = "t-1") -> None:
    assert ledger_path(root, task_id).is_file()
    assert not retired_path(root, task_id).exists()


@pytest.mark.parametrize("outcome", ["delivered_verified", "done_already", "not_delivered"])
def test_a_ledger_whose_every_record_is_settled_is_retired_at_its_end(
    tmp_path: Path, outcome: str
) -> None:
    def build(ledger: V2Ledger) -> None:
        record = _write(ledger)
        if outcome == "not_delivered":
            ledger.void(record)
        else:
            ledger.close_record(ledger.mark_acting(record), outcome)

    assert _ended(tmp_path, build)
    _assert_retired(tmp_path)
    assert _root_free(tmp_path)
    assert _task_free(tmp_path, "t-1")


def test_a_caution_record_released_by_a_proven_none_is_settled(tmp_path: Path) -> None:
    assert _ended(tmp_path, lambda led: _closed(led, "no_effect", kind="caution"))
    _assert_retired(tmp_path)


def test_a_ledger_with_no_record_is_retired(tmp_path: Path) -> None:
    """Every record of a ledger holding only its head is settled: there is none."""
    assert _ended(tmp_path, lambda _led: None)
    _assert_retired(tmp_path)


@pytest.mark.parametrize("phase", ["written", "acting"])
def test_an_open_record_is_never_retired(tmp_path: Path, phase: str) -> None:
    def build(ledger: V2Ledger) -> None:
        record = _write(ledger)
        if phase == "acting":
            ledger.mark_acting(record)

    assert not _ended(tmp_path, build)
    _assert_live(tmp_path)
    assert isinstance(start(tmp_path, "t-2", codec=FAKE), StartRefusal)


@pytest.mark.parametrize(
    "outcome", ["unknown", "delivery_uncertain", "delivered_unverified", "delivered", "weak_only"]
)
def test_an_unsettled_outcome_is_never_retired(tmp_path: Path, outcome: str) -> None:
    assert not _ended(tmp_path, lambda led: _closed(led, outcome))
    _assert_live(tmp_path)
    assert isinstance(start(tmp_path, "t-2", codec=FAKE), StartRefusal)


@pytest.mark.parametrize("earlier", ["unknown", "delivery_uncertain"])
def test_a_later_done_record_never_hides_an_earlier_unsettled_one(
    tmp_path: Path, earlier: str
) -> None:
    """[V2.236] (1): the scan's done-wins roll-up passes this file; retirement does not."""

    def build(ledger: V2Ledger) -> None:
        _closed(ledger, earlier)
        _closed(ledger, "delivered_verified")  # the same key, asked again
        assert ledger.refusal() is None

    assert not _ended(tmp_path, build)
    _assert_live(tmp_path)


@pytest.mark.parametrize(
    ("finding", "retired"),
    [("not_sent", True), ("sent_once", True), ("accepted_unknown", True), ("cannot_tell", False)],
)
def test_an_operator_finding_settles_a_record_except_cannot_tell(
    tmp_path: Path, finding: Finding, retired: bool
) -> None:
    _leave(tmp_path, ["unknown"])
    clear(tmp_path, ledger_path(tmp_path, "t-1").stem, 0, finding, codec=FAKE, who="op")
    state = wal._replay(ledger_path(tmp_path, "t-1"), FAKE, task_id="t-1")
    assert state.settled() is retired
    if retired:  # the start goes, so the task can end and retire the file
        assert _ended(tmp_path, lambda _led: None)
        _assert_retired(tmp_path)
    else:
        assert isinstance(start(tmp_path, "t-1", codec=FAKE), StartRefusal)


def test_settled_is_judged_from_the_file_on_disk_not_from_memory(tmp_path: Path) -> None:
    """A tail torn on disk behind the ledger's back: the memory says settled, the file does
    not read clean, so it stays and the next start refuses it."""
    ledger = _open(tmp_path)
    _closed(ledger, "delivered_verified")
    with ledger_path(tmp_path, "t-1").open("ab") as handle:
        handle.write(b"QUJD")
    assert not ledger.end()
    _assert_live(tmp_path)
    assert _root_free(tmp_path)
    with pytest.raises(WalError, match="ledger_unreadable"):
        start(tmp_path, "t-2", codec=FAKE)


def test_an_unsettled_record_written_on_disk_behind_the_ledger_stays(tmp_path: Path) -> None:
    """The memory holds a settled record; the file on disk holds an open one."""
    _leave(tmp_path, [])
    path = ledger_path(tmp_path, "t-1")
    head = path.read_bytes()
    ledger = _open(tmp_path)
    ledger.mark_acting(_write(ledger))
    open_tail = path.read_bytes()[len(head) :]
    ledger.close()
    path.write_bytes(head)
    ledger = _open(tmp_path)
    _closed(ledger, "delivered_verified")
    path.write_bytes(head + open_tail)
    assert not ledger.end()
    _assert_live(tmp_path)


# ---- [V2.236] (4): the end's fixed order --------------------------------------------------------


def test_the_end_runs_fsync_close_judge_rename_then_releases_task_then_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger = _open(tmp_path)
    _closed(ledger, "delivered_verified")
    fd, lock_fd, root_fd = ledger._fd, ledger._lock_fd, ledger._root_fd
    steps: list[object] = []
    real_fsync, real_close, real_replay = os.fsync, os.close, wal._replay
    real_rename, real_release = os.rename, wal._release

    def fsync(at: int) -> None:
        steps.append(("fsync", at))
        real_fsync(at)

    def close(at: int) -> None:
        steps.append(("close", at))
        real_close(at)

    def replay(path: Path, codec: wal.Codec, *, task_id: str | None) -> object:
        steps.append(("judge", path))
        return real_replay(path, codec, task_id=task_id)

    def rename(src: Path, dst: Path) -> None:
        steps.append(("rename", src))
        real_rename(src, dst)

    def release(at: int) -> None:
        steps.append(("release", at))
        real_release(at)

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(os, "close", close)
    monkeypatch.setattr(wal, "_replay", replay)
    monkeypatch.setattr(os, "rename", rename)
    monkeypatch.setattr(wal, "_release", release)
    assert ledger.end()
    monkeypatch.undo()
    path = ledger_path(tmp_path, "t-1")
    assert steps == [
        ("fsync", fd),
        ("close", fd),
        ("judge", path),
        ("rename", path),
        ("release", lock_fd),
        ("close", lock_fd),
        ("release", root_fd),
        ("close", root_fd),
    ]


def test_the_end_judges_and_renames_with_both_locks_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger = _open(tmp_path)
    _closed(ledger, "delivered_verified")
    seen: list[tuple[str, bool, bool]] = []
    real_replay, real_rename = wal._replay, os.rename

    def replay(path: Path, codec: wal.Codec, *, task_id: str | None) -> object:
        seen.append(("judge", _root_free(tmp_path), _task_free(tmp_path, "t-1")))
        return real_replay(path, codec, task_id=task_id)

    def rename(src: Path, dst: Path) -> None:
        seen.append(("rename", _root_free(tmp_path), _task_free(tmp_path, "t-1")))
        real_rename(src, dst)

    monkeypatch.setattr(wal, "_replay", replay)
    monkeypatch.setattr(os, "rename", rename)
    assert ledger.end()
    assert seen == [("judge", False, False), ("rename", False, False)]


def test_an_ended_ledger_never_writes_and_ends_once(tmp_path: Path) -> None:
    ledger = _open(tmp_path)
    assert ledger.end()
    with pytest.raises(WalError, match="wal_unavailable"):
        _write(ledger)
    with pytest.raises(WalError, match="wal_unavailable"):
        ledger.end()
    ledger.close()  # never raises


def test_a_failed_fsync_at_the_end_retires_nothing_and_frees_both_locks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger = _open(tmp_path)
    _closed(ledger, "delivered_verified")

    def fsync(_fd: int) -> None:
        raise OSError("disk gone")

    monkeypatch.setattr(os, "fsync", fsync)
    with pytest.raises(WalError, match="wal_unavailable"):
        ledger.end()
    monkeypatch.undo()
    _assert_live(tmp_path)
    assert _root_free(tmp_path)
    assert _task_free(tmp_path, "t-1")


def test_a_failed_rename_leaves_the_file_scanned_and_frees_both_locks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger = _open(tmp_path)
    _closed(ledger, "delivered_verified")

    def rename(_src: Path, _dst: Path) -> None:
        raise PermissionError("held open elsewhere")

    monkeypatch.setattr(os, "rename", rename)
    with pytest.raises(WalError, match="wal_unavailable"):
        ledger.end()
    monkeypatch.undo()
    _assert_live(tmp_path)
    assert _root_free(tmp_path)
    assert isinstance(start(tmp_path, "t-2", codec=FAKE), V2Ledger)


# ---- crashes injected at each step of retirement ------------------------------------------------


def _next_start_reads_one_settled_record(root: Path) -> None:
    """Nothing lost, nothing counted twice: another task starts (no refusal), and the task's
    one record is read exactly once, live or retired."""
    other = start(root, "t-2", codec=FAKE)
    assert isinstance(other, V2Ledger)
    other.close()
    assert unsettled(root, codec=FAKE) == []
    live = ledger_path(root, "t-1")
    state = wal._replay(live if live.exists() else retired_path(root, "t-1"), FAKE, task_id="t-1")
    assert [e.outcome for e in state.entries] == ["delivered_verified"]


def test_a_crash_before_the_close_leaves_a_settled_top_level_file(tmp_path: Path) -> None:
    ledger = _open(tmp_path)
    _closed(ledger, "delivered_verified")
    ledger.close()  # the process dies before its end: the OS closes the handles
    _assert_live(tmp_path)
    _next_start_reads_one_settled_record(tmp_path)


@pytest.mark.parametrize("at", ["judge", "rename"])
def test_a_crash_between_the_close_and_the_rename_leaves_a_settled_top_level_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, at: str
) -> None:
    ledger = _open(tmp_path)
    _closed(ledger, "delivered_verified")

    def crash(*_a: object, **_k: object) -> None:
        raise CrashError(at)

    monkeypatch.setattr(wal, "_replay", crash) if at == "judge" else monkeypatch.setattr(
        os, "rename", crash
    )
    with pytest.raises(CrashError):
        ledger.end()
    monkeypatch.undo()
    _assert_live(tmp_path)
    _next_start_reads_one_settled_record(tmp_path)


def test_a_crash_after_the_rename_before_the_locks_go_leaves_it_retired(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger = _open(tmp_path)
    _closed(ledger, "delivered_verified")
    held = [ledger._lock_fd, ledger._root_fd]

    def crash(_fd: int) -> None:
        raise CrashError("before the release")

    monkeypatch.setattr(wal, "_release", crash)
    with pytest.raises(CrashError):
        ledger.end()
    monkeypatch.undo()
    assert not _root_free(tmp_path)  # still held: the process has not died yet
    for fd in held:  # it dies: the OS closes its handles, which releases their locks
        assert fd is not None
        os.close(fd)
    _assert_retired(tmp_path)
    _next_start_reads_one_settled_record(tmp_path)


# ---- the start scans the top level only -------------------------------------------------------


def test_a_start_never_reads_a_retired_file_of_another_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _ended(tmp_path, lambda led: _closed(led, "delivered_verified"))
    read: list[Path] = []
    real = wal._replay

    def replay(path: Path, codec: wal.Codec, *, task_id: str | None) -> object:
        read.append(path)
        return real(path, codec, task_id=task_id)

    monkeypatch.setattr(wal, "_replay", replay)
    _open(tmp_path, "t-2").close()
    assert retired_path(tmp_path, "t-1") not in read


def test_an_unsettled_ledger_beside_a_retired_one_still_refuses(tmp_path: Path) -> None:
    assert _ended(tmp_path, lambda led: _closed(led, "delivered_verified"))
    ledger = _open(tmp_path, "t-2")
    ledger.mark_acting(_write(ledger))
    assert not ledger.end()
    assert start(tmp_path, "t-3", codec=FAKE) == StartRefusal(
        token=UNSETTLED, verb="click", role="Button"
    )


# ---- [V2.236] (2): a start for a task whose file is retired -------------------------------------


def test_a_retired_task_starts_again_from_its_file_moved_back(tmp_path: Path) -> None:
    assert _ended(tmp_path, lambda led: _closed(led, "delivered_verified"))
    ledger = _open(tmp_path)
    _assert_live(tmp_path)
    key = ledger.key_for(act("click", target=SEND.id), SEND, text=None)
    assert ledger.admit(key, "R2", kind="commit") == "done"  # its records came back with it
    ledger.mark_acting(_write(ledger, GO))  # a new record lands in the top-level file
    ledger.close()
    assert start(tmp_path, "t-2", codec=FAKE) == StartRefusal(
        token=UNSETTLED, verb="click", role="Button"
    )


def test_the_retired_file_is_read_and_moved_only_under_both_locks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _ended(tmp_path, lambda led: _closed(led, "delivered_verified"))
    seen: list[tuple[str, bool, bool]] = []
    real_replay, real_rename = wal._replay, os.rename

    def replay(path: Path, codec: wal.Codec, *, task_id: str | None) -> object:
        seen.append(("read", _root_free(tmp_path), _task_free(tmp_path, "t-1")))
        return real_replay(path, codec, task_id=task_id)

    def rename(src: Path, dst: Path) -> None:
        seen.append(("move", _root_free(tmp_path), _task_free(tmp_path, "t-1")))
        real_rename(src, dst)

    monkeypatch.setattr(wal, "_replay", replay)
    monkeypatch.setattr(os, "rename", rename)
    _open(tmp_path).close()
    assert seen == [("read", False, False), ("move", False, False)]


@pytest.mark.parametrize("damage", BREAKS, ids=lambda f: f.__name__.strip("_"))
def test_a_damaged_retired_file_is_refused_and_stays_retired(
    tmp_path: Path, damage: Callable[[Path], None]
) -> None:
    assert _ended(tmp_path, lambda led: _closed(led, "delivered_verified"))
    damage(retired_path(tmp_path, "t-1"))
    with pytest.raises(WalError, match="ledger_unreadable"):
        start(tmp_path, "t-1", codec=FAKE)
    _assert_retired(tmp_path)
    assert _root_free(tmp_path)
    assert _task_free(tmp_path, "t-1")
    _open(tmp_path, "t-2").close()  # never moved back, so it blocks no other start


def test_another_tasks_file_under_the_retired_name_is_refused_and_stays(tmp_path: Path) -> None:
    assert _ended(tmp_path, lambda led: _closed(led, "delivered_verified"))
    _open(tmp_path, "t-2").close()  # t-2's clean file, put under t-1's retired name
    retired_path(tmp_path, "t-1").write_bytes(ledger_path(tmp_path, "t-2").read_bytes())
    with pytest.raises(WalError, match="ledger_unreadable"):
        start(tmp_path, "t-1", codec=FAKE)
    _assert_retired(tmp_path)


def test_the_same_stem_live_and_retired_is_unreadable(tmp_path: Path) -> None:
    assert _ended(tmp_path, lambda led: _closed(led, "delivered_verified"))
    shutil.copyfile(retired_path(tmp_path, "t-1"), ledger_path(tmp_path, "t-1"))
    with pytest.raises(WalError, match="ledger_unreadable"):
        start(tmp_path, "t-1", codec=FAKE)
    assert ledger_path(tmp_path, "t-1").is_file()
    assert retired_path(tmp_path, "t-1").is_file()


def test_an_end_onto_an_existing_retired_file_is_refused(tmp_path: Path) -> None:
    ledger = _open(tmp_path)
    _closed(ledger, "delivered_verified")
    retired_path(tmp_path, "t-1").parent.mkdir()
    retired_path(tmp_path, "t-1").write_bytes(b"older")
    with pytest.raises(WalError, match="ledger_unreadable"):
        ledger.end()
    assert retired_path(tmp_path, "t-1").read_bytes() == b"older"
    assert ledger_path(tmp_path, "t-1").is_file()
    assert _root_free(tmp_path)


def test_the_operators_marker_still_refuses_a_task_with_a_retired_file(tmp_path: Path) -> None:
    assert _ended(tmp_path, lambda led: _closed(led, "delivered_verified"))
    (tmp_path / f"{ledger_path(tmp_path, 't-1').stem}.v2retired").write_bytes(b"{}\n")
    with pytest.raises(WalError, match="ledger_retired"):
        start(tmp_path, "t-1", codec=FAKE)
    _assert_retired(tmp_path)


def test_a_crash_after_the_move_back_before_the_first_append_leaves_a_scanned_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _ended(tmp_path, lambda led: _closed(led, "delivered_verified"))

    def crash(_path: Path) -> int:
        raise CrashError("after the move back")

    monkeypatch.setattr(wal, "_open_append", crash)
    with pytest.raises(CrashError):
        start(tmp_path, "t-1", codec=FAKE)
    monkeypatch.undo()
    _assert_live(tmp_path)
    assert _root_free(tmp_path)
    _next_start_reads_one_settled_record(tmp_path)


def test_two_starts_racing_for_one_retired_file(tmp_path: Path) -> None:
    assert _ended(tmp_path, lambda led: _closed(led, "delivered_verified"))
    first = _open(tmp_path)
    try:
        with pytest.raises(WalError, match="ledger_root_busy"):
            start(tmp_path, "t-1", codec=FAKE, root_wait_s=0.05)
    finally:
        first.close()
    _assert_live(tmp_path)


def test_a_retired_file_stays_put_while_another_process_holds_the_root(tmp_path: Path) -> None:
    assert _ended(tmp_path, lambda led: _closed(led, "delivered_verified"))
    holder = _holder(tmp_path, "root")
    try:
        with pytest.raises(WalError, match="ledger_root_busy"):
            start(tmp_path, "t-1", codec=FAKE, root_wait_s=0.2)
        _assert_retired(tmp_path)
        holder.kill()
        holder.wait(timeout=JOIN_S)
        _open(tmp_path).close()
        _assert_live(tmp_path)
    finally:
        _reap(holder)


def test_another_process_holding_the_root_blocks_our_start_and_its_close_never_retires(
    tmp_path: Path,
) -> None:
    """Two processes for one root: while a child holds a ledger our start is busy; the child's
    close (not an end) leaves its file live; our own task then ends and retires its file."""
    holder = _holder(tmp_path, "ledger")
    try:
        with pytest.raises(WalError, match="ledger_root_busy"):
            start(tmp_path, "t-1", codec=FAKE, root_wait_s=0.2)
        assert holder.stdin is not None
        holder.stdin.write(b"\n")
        holder.stdin.flush()
        assert holder.wait(timeout=JOIN_S) == 0
    finally:
        _reap(holder)
    assert ledger_path(tmp_path, "held").is_file()  # the child closed, it did not end
    assert _ended(tmp_path, lambda _led: None)
    _assert_retired(tmp_path)


# ---- [V2.236] (3): the start-scan budget, in bytes ----------------------------------------------


def _top_bytes(root: Path) -> int:
    return sum(p.stat().st_size for p in root.glob("*.v2wal"))


def test_the_budget_is_none_before_the_session() -> None:
    assert wal.SCAN_BUDGET_BYTES is None


def test_a_scan_exactly_at_the_budget_starts(tmp_path: Path) -> None:
    _leave(tmp_path, ["delivered_verified"])
    budget = _top_bytes(tmp_path)
    _open(tmp_path, scan_budget_bytes=budget).close()


def test_one_byte_over_the_budget_refuses_and_decrypts_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _leave(tmp_path, ["delivered_verified"])
    budget = _top_bytes(tmp_path) - 1
    calls: list[bytes] = []

    def unprotect(blob: bytes) -> bytes:
        calls.append(blob)
        return FAKE.unprotect(blob)

    spy = wal.Codec(protect=FAKE.protect, unprotect=unprotect)
    with pytest.raises(WalError, match="ledger_scan_over_budget") as refused:
        start(tmp_path, "t-2", codec=spy, scan_budget_bytes=budget)
    assert refused.value.token == "ledger_scan_over_budget"  # noqa: S105 - a closed token
    assert "--retire" in str(refused.value)
    assert calls == []
    assert _root_free(tmp_path)
    assert _task_free(tmp_path, "t-2")
    assert not ledger_path(tmp_path, "t-2").exists()


def test_no_budget_never_refuses(tmp_path: Path) -> None:
    _leave(tmp_path, ["delivered_verified"])
    _open(tmp_path, "t-2", scan_budget_bytes=None).close()


def test_the_budget_counts_the_tasks_own_file(tmp_path: Path) -> None:
    _leave(tmp_path, ["delivered_verified"])
    with pytest.raises(WalError, match="ledger_scan_over_budget"):
        start(tmp_path, "t-1", codec=FAKE, scan_budget_bytes=_top_bytes(tmp_path) - 1)


def test_retired_files_are_not_counted(tmp_path: Path) -> None:
    assert _ended(tmp_path, lambda led: _closed(led, "delivered_verified"))
    assert _top_bytes(tmp_path) == 0
    _open(tmp_path, "t-2", scan_budget_bytes=0).close()


def test_a_stat_that_fails_is_wal_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _leave(tmp_path, [])

    real, other = Path.stat, ledger_path(tmp_path, "t-1")

    def stat(self: Path, **kw: bool) -> os.stat_result:
        if self == other:  # only the budget's sum reads another task's file by stat
            raise PermissionError("denied")
        return real(self, **kw)

    monkeypatch.setattr(Path, "stat", stat)
    with pytest.raises(WalError, match="wal_unavailable"):
        start(tmp_path, "t-2", codec=FAKE, scan_budget_bytes=10**9)
