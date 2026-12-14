"""Settled ledgers retired to `<root>/retired/` and read back by task id ([V2.222] (4) P12,
[V2.234] G1a). The reads go through the module's test seam (a temporary root and the fake codec),
never the real profile folder."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import threading
from collections.abc import Callable
from pathlib import Path

import pytest

from steerai.loop2 import wal
from steerai.loop2.record import UNSETTLED, Finding, Kind, StartRefusal
from steerai.loop2.wal import (
    V2Ledger,
    WalError,
    clear,
    findings,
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


def _ended(root: Path, build: Callable[[V2Ledger], object]) -> wal.EndResult:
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

    assert _ended(tmp_path, build) == "retired"
    _assert_retired(tmp_path)
    assert _root_free(tmp_path)
    assert _task_free(tmp_path, "t-1")


def test_a_caution_record_released_by_a_proven_none_is_settled(tmp_path: Path) -> None:
    assert _ended(tmp_path, lambda led: _closed(led, "no_effect", kind="caution")) == "retired"
    _assert_retired(tmp_path)


def test_a_ledger_with_no_record_is_retired(tmp_path: Path) -> None:
    """Every record of a ledger holding only its head is settled: there is none."""
    assert _ended(tmp_path, lambda _led: None) == "retired"
    _assert_retired(tmp_path)


@pytest.mark.parametrize("phase", ["written", "acting"])
def test_an_open_record_is_never_retired(tmp_path: Path, phase: str) -> None:
    def build(ledger: V2Ledger) -> None:
        record = _write(ledger)
        if phase == "acting":
            ledger.mark_acting(record)

    assert _ended(tmp_path, build) == "not_settled"
    _assert_live(tmp_path)
    assert isinstance(start(tmp_path, "t-2", codec=FAKE), StartRefusal)


@pytest.mark.parametrize(
    "outcome", ["unknown", "delivery_uncertain", "delivered_unverified", "delivered", "weak_only"]
)
def test_an_unsettled_outcome_is_never_retired(tmp_path: Path, outcome: str) -> None:
    assert _ended(tmp_path, lambda led: _closed(led, outcome)) == "not_settled"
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

    assert _ended(tmp_path, build) == "not_settled"
    _assert_live(tmp_path)


@pytest.mark.parametrize(
    ("finding", "settled"),
    [("not_sent", True), ("sent_once", True), ("accepted_unknown", True), ("cannot_tell", False)],
)
def test_an_operator_finding_settles_a_record_except_cannot_tell(
    tmp_path: Path, finding: Finding, settled: bool
) -> None:
    _leave(tmp_path, ["unknown"])
    clear(tmp_path, ledger_path(tmp_path, "t-1").stem, 0, finding, codec=FAKE, who="op")
    state = wal._replay(ledger_path(tmp_path, "t-1"), FAKE, task_id="t-1")
    assert state.settled() is settled
    assert state.has_finding()
    if not settled:
        assert isinstance(start(tmp_path, "t-1", codec=FAKE), StartRefusal)


@pytest.mark.parametrize("finding", ["not_sent", "sent_once", "accepted_unknown"])
def test_a_file_holding_a_finding_is_never_retired(tmp_path: Path, finding: Finding) -> None:
    """[V2.238] (1): settled, but a finding stands on it: it stays where findings are counted."""
    _leave(tmp_path, ["unknown"])
    clear(tmp_path, ledger_path(tmp_path, "t-1").stem, 0, finding, codec=FAKE, who="op")
    assert _ended(tmp_path, lambda _led: None) == "has_finding"
    _assert_live(tmp_path)


def test_a_breach_is_counted_once_after_the_end_and_after_a_later_start(tmp_path: Path) -> None:
    _leave(tmp_path, ["unknown"])
    stem = ledger_path(tmp_path, "t-1").stem
    clear(tmp_path, stem, 0, "sent_more_than_once", codec=FAKE, who="op")
    assert _ended(tmp_path, lambda _led: None) == "has_finding"
    assert [(r.ledger, r.breach) for r in findings(tmp_path, codec=FAKE)] == [(stem, True)]
    _open(tmp_path).close()
    assert [(r.ledger, r.breach) for r in findings(tmp_path, codec=FAKE)] == [(stem, True)]


def test_settled_is_judged_from_the_file_on_disk_not_from_memory(tmp_path: Path) -> None:
    """A tail torn on disk behind the ledger's back: the memory says settled, the file does
    not read clean, so it stays and the next start refuses it."""
    ledger = _open(tmp_path)
    _closed(ledger, "delivered_verified")
    with ledger_path(tmp_path, "t-1").open("ab") as handle:
        handle.write(b"QUJD")
    assert ledger.end() == "not_clean"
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
    assert ledger.end() == "not_settled"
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
    assert ledger.end() == "retired"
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
    assert ledger.end() == "retired"
    assert seen == [("judge", False, False), ("rename", False, False)]


def test_an_ended_ledger_never_writes_and_ends_once(tmp_path: Path) -> None:
    ledger = _open(tmp_path)
    assert ledger.end() == "retired"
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
    assert ledger.end() == "rename_failed"
    monkeypatch.undo()
    _assert_live(tmp_path)
    assert _root_free(tmp_path)
    assert _task_free(tmp_path, "t-1")
    assert isinstance(start(tmp_path, "t-2", codec=FAKE), V2Ledger)


@pytest.mark.windows
def test_a_file_held_open_without_delete_sharing_is_rename_failed(tmp_path: Path) -> None:
    """A reader (a scanner, the indexer) holding the file: Python's `open` asks for read and
    write sharing only, never delete, so the rename is refused (measured here)."""
    ledger = _open(tmp_path)
    _closed(ledger, "delivered_verified")
    with ledger_path(tmp_path, "t-1").open("rb"):
        assert ledger.end() == "rename_failed"
    _assert_live(tmp_path)
    assert _root_free(tmp_path)
    assert _task_free(tmp_path, "t-1")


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
    assert _ended(tmp_path, lambda led: _closed(led, "delivered_verified")) == "retired"
    read: list[Path] = []
    real = wal._replay

    def replay(path: Path, codec: wal.Codec, *, task_id: str | None) -> object:
        read.append(path)
        return real(path, codec, task_id=task_id)

    monkeypatch.setattr(wal, "_replay", replay)
    _open(tmp_path, "t-2").close()
    assert retired_path(tmp_path, "t-1") not in read


def test_an_unsettled_ledger_beside_a_retired_one_still_refuses(tmp_path: Path) -> None:
    assert _ended(tmp_path, lambda led: _closed(led, "delivered_verified")) == "retired"
    ledger = _open(tmp_path, "t-2")
    ledger.mark_acting(_write(ledger))
    assert ledger.end() == "not_settled"
    assert start(tmp_path, "t-3", codec=FAKE) == StartRefusal(
        token=UNSETTLED, verb="click", role="Button"
    )


# ---- [V2.236] (2): a start for a task whose file is retired -------------------------------------


def test_a_retired_task_starts_again_from_its_file_moved_back(tmp_path: Path) -> None:
    assert _ended(tmp_path, lambda led: _closed(led, "delivered_verified")) == "retired"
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
    assert _ended(tmp_path, lambda led: _closed(led, "delivered_verified")) == "retired"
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
    assert _ended(tmp_path, lambda led: _closed(led, "delivered_verified")) == "retired"
    damage(retired_path(tmp_path, "t-1"))
    with pytest.raises(WalError, match="ledger_unreadable"):
        start(tmp_path, "t-1", codec=FAKE)
    _assert_retired(tmp_path)
    assert _root_free(tmp_path)
    assert _task_free(tmp_path, "t-1")
    _open(tmp_path, "t-2").close()  # never moved back, so it blocks no other start


def test_another_tasks_file_under_the_retired_name_is_refused_and_stays(tmp_path: Path) -> None:
    assert _ended(tmp_path, lambda led: _closed(led, "delivered_verified")) == "retired"
    _open(tmp_path, "t-2").close()  # t-2's clean file, put under t-1's retired name
    retired_path(tmp_path, "t-1").write_bytes(ledger_path(tmp_path, "t-2").read_bytes())
    with pytest.raises(WalError, match="ledger_unreadable"):
        start(tmp_path, "t-1", codec=FAKE)
    _assert_retired(tmp_path)


def test_the_same_stem_live_and_retired_is_unreadable(tmp_path: Path) -> None:
    assert _ended(tmp_path, lambda led: _closed(led, "delivered_verified")) == "retired"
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
    assert ledger.end() == "rename_failed"
    assert retired_path(tmp_path, "t-1").read_bytes() == b"older"
    assert ledger_path(tmp_path, "t-1").is_file()
    assert _root_free(tmp_path)


def test_an_end_never_overwrites_a_retired_file_where_rename_would_replace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """POSIX `rename` replaces an existing target silently: the end checks first."""
    ledger = _open(tmp_path)
    _closed(ledger, "delivered_verified")
    retired_path(tmp_path, "t-1").parent.mkdir()
    retired_path(tmp_path, "t-1").write_bytes(b"older")
    monkeypatch.setattr(os, "rename", os.replace)
    assert ledger.end() == "rename_failed"
    monkeypatch.undo()
    assert retired_path(tmp_path, "t-1").read_bytes() == b"older"
    assert ledger_path(tmp_path, "t-1").is_file()


def test_the_operators_marker_still_refuses_a_task_with_a_retired_file(tmp_path: Path) -> None:
    assert _ended(tmp_path, lambda led: _closed(led, "delivered_verified")) == "retired"
    (tmp_path / f"{ledger_path(tmp_path, 't-1').stem}.v2retired").write_bytes(b"{}\n")
    with pytest.raises(WalError, match="ledger_retired"):
        start(tmp_path, "t-1", codec=FAKE)
    _assert_retired(tmp_path)


def test_a_crash_after_the_move_back_before_the_first_append_leaves_a_scanned_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _ended(tmp_path, lambda led: _closed(led, "delivered_verified")) == "retired"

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
    assert _ended(tmp_path, lambda led: _closed(led, "delivered_verified")) == "retired"
    first = _open(tmp_path)
    try:
        with pytest.raises(WalError, match="ledger_root_busy"):
            start(tmp_path, "t-1", codec=FAKE, root_wait_s=0.05)
    finally:
        first.close()
    _assert_live(tmp_path)


def test_a_retired_file_stays_put_while_another_process_holds_the_root(tmp_path: Path) -> None:
    assert _ended(tmp_path, lambda led: _closed(led, "delivered_verified")) == "retired"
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
    assert _ended(tmp_path, lambda _led: None) == "retired"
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
    assert _ended(tmp_path, lambda led: _closed(led, "delivered_verified")) == "retired"
    assert _top_bytes(tmp_path) == 0
    _open(tmp_path, "t-2", scan_budget_bytes=1).close()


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


def test_the_budget_constant_is_none_or_a_positive_integer() -> None:
    budget = wal.SCAN_BUDGET_BYTES
    assert budget is None or (type(budget) is int and budget > 0)


@pytest.mark.parametrize("budget", [0, -1, 1.5, True, "100"])
def test_a_start_refuses_a_budget_that_is_not_a_positive_integer(
    tmp_path: Path, budget: object
) -> None:
    with pytest.raises(ValueError, match="positive integer"):
        start(tmp_path, "t-1", codec=FAKE, scan_budget_bytes=budget)  # type: ignore[arg-type]  # the bad values under test
    assert not tmp_path.joinpath(wal.ROOT_LOCK).exists()


def test_the_retired_candidate_is_counted_before_the_move_back(tmp_path: Path) -> None:
    """RT-07: budget = top-level size + 1, and the task's retired file is larger than that."""
    ledger = _open(tmp_path)
    for _ in range(3):
        _closed(ledger, "delivered_verified")
    assert ledger.end() == "retired"
    _open(tmp_path, "t-2").close()  # a small top-level file: its head only
    top = _top_bytes(tmp_path)
    assert retired_path(tmp_path, "t-1").stat().st_size > top + 1
    with pytest.raises(WalError, match="ledger_scan_over_budget"):
        start(tmp_path, "t-1", codec=FAKE, scan_budget_bytes=top + 1)
    _assert_retired(tmp_path)


def test_the_over_budget_message_names_only_what_exists_today(tmp_path: Path) -> None:
    _leave(tmp_path, [])
    with pytest.raises(WalError) as refused:
        start(tmp_path, "t-2", codec=FAKE, scan_budget_bytes=1)
    assert "#621" in str(refused.value)
    assert "--retire" in str(refused.value)


# ---- RT-01: the end runs on the loop thread only ------------------------------------------------


def test_an_end_from_another_thread_is_refused_before_anything_is_touched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger = _open(tmp_path)
    _closed(ledger, "delivered_verified")
    fds = (ledger._fd, ledger._lock_fd, ledger._root_fd)
    touched: list[str] = []
    monkeypatch.setattr(os, "fsync", lambda _fd: touched.append("fsync"))
    caught: list[BaseException] = []

    def other() -> None:
        try:
            ledger.end()
        except BaseException as exc:  # noqa: BLE001 - handed to the test thread
            caught.append(exc)

    thread = threading.Thread(target=other)
    thread.start()
    thread.join(JOIN_S)
    monkeypatch.undo()
    assert not thread.is_alive()
    assert len(caught) == 1
    assert isinstance(caught[0], WalError)
    assert caught[0].token == "wrong_thread"  # noqa: S105 - a closed token
    assert touched == []
    assert (ledger._fd, ledger._lock_fd, ledger._root_fd) == fds
    _assert_live(tmp_path)
    assert not _root_free(tmp_path)
    with pytest.raises(WalError, match="ledger_root_busy"):
        start(tmp_path, "t-1", codec=FAKE, root_wait_s=0.0)
    assert not _task_free(tmp_path, "t-1")
    _closed(ledger, "delivered_verified")  # the loop thread still writes
    assert ledger.end() == "retired"


def test_an_interrupt_at_the_fsync_gives_every_handle_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """RT-13: the handles are taken inside the try, so an interrupt leaves no lock held."""
    ledger = _open(tmp_path)

    def fsync(_fd: int) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(os, "fsync", fsync)
    with pytest.raises(KeyboardInterrupt):
        ledger.end()
    monkeypatch.undo()
    assert _root_free(tmp_path)
    assert _task_free(tmp_path, "t-1")
    _assert_live(tmp_path)


# ---- RT-11: the move back is the last step ------------------------------------------------------


def test_a_start_refused_by_another_ledger_moves_nothing_back(tmp_path: Path) -> None:
    assert _ended(tmp_path, lambda led: _closed(led, "delivered_verified")) == "retired"
    other = _open(tmp_path, "t-2")
    other.mark_acting(_write(other))
    other.close()
    assert start(tmp_path, "t-1", codec=FAKE) == StartRefusal(
        token=UNSETTLED, verb="click", role="Button"
    )
    _assert_retired(tmp_path)


# ---- RT-09: the retired folder must be a plain folder in the root -------------------------------


def test_a_retired_folder_that_is_a_file_is_its_own_refusal(tmp_path: Path) -> None:
    _leave(tmp_path, ["delivered_verified"])
    (tmp_path / wal.RETIRED_DIR).write_bytes(b"not a folder")
    with pytest.raises(WalError, match="ledger_retired_unusable"):
        start(tmp_path, "t-1", codec=FAKE)
    assert _root_free(tmp_path)
    assert ledger_path(tmp_path, "t-1").is_file()


def test_an_end_with_a_retired_file_in_place_of_the_folder_is_rename_failed(
    tmp_path: Path,
) -> None:
    ledger = _open(tmp_path)
    _closed(ledger, "delivered_verified")
    (tmp_path / wal.RETIRED_DIR).write_bytes(b"not a folder")
    assert ledger.end() == "rename_failed"
    assert ledger_path(tmp_path, "t-1").is_file()
    assert _root_free(tmp_path)


def _junction(link: Path, target: Path) -> None:
    import _winapi  # noqa: PLC0415 - Windows only; CPython's own junction call, used by its tests

    _winapi.CreateJunction(str(target), str(link))


@pytest.mark.windows
def test_a_junction_back_to_the_root_is_never_read_as_both_places(tmp_path: Path) -> None:
    _leave(tmp_path, ["delivered_verified"])
    _junction(tmp_path / wal.RETIRED_DIR, tmp_path)
    with pytest.raises(WalError, match="ledger_retired_unusable"):
        start(tmp_path, "t-1", codec=FAKE)
    assert ledger_path(tmp_path, "t-1").is_file()
    assert _root_free(tmp_path)


@pytest.mark.windows
def test_a_junction_at_the_end_is_rename_failed_and_the_file_stays(tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    root = tmp_path / "root"
    ledger = _open(root)
    _closed(ledger, "delivered_verified")
    _junction(root / wal.RETIRED_DIR, elsewhere)
    assert ledger.end() == "rename_failed"
    assert ledger_path(root, "t-1").is_file()
    assert list(elsewhere.iterdir()) == []


@pytest.mark.windows
def test_a_dangling_junction_is_its_own_refusal(tmp_path: Path) -> None:
    gone = tmp_path / "gone"
    gone.mkdir()
    root = tmp_path / "root"
    _leave(root, ["delivered_verified"])
    _junction(root / wal.RETIRED_DIR, gone)
    gone.rmdir()
    with pytest.raises(WalError, match="ledger_retired_unusable"):
        start(root, "t-1", codec=FAKE)
    assert _root_free(root)


# ---- RT-12, the principal's mutant, the operator help -------------------------------------------


def test_a_retired_file_that_vanishes_during_the_audit_read_is_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _ended(tmp_path, lambda led: _closed(led, "delivered_verified")) == "retired"
    real = wal._replay

    def replay(path: Path, codec: wal.Codec, *, task_id: str | None) -> object:
        path.rename(ledger_path(tmp_path, "t-1"))  # a start moved it back meanwhile
        return real(path, codec, task_id=task_id)

    monkeypatch.setattr(wal, "_replay", replay)
    with pytest.raises(WalError, match="ledger_absent"):
        replay_retired(tmp_path, "t-1", codec=FAKE)


def _with_head_task(path: Path, task: str) -> None:
    lines = path.read_bytes().split(b"\n")
    head = json.loads(FAKE.unprotect(base64.b64decode(lines[0])))
    head["task"] = task
    payload = json.dumps(head, separators=(",", ":")).encode()
    lines[0] = base64.b64encode(FAKE.protect(payload))
    path.write_bytes(b"\n".join(lines))


def test_a_retired_head_sharing_only_the_stem_is_unreadable(tmp_path: Path) -> None:
    """The surviving mutant: the move back holds the head to the full digest, not the name."""
    assert _ended(tmp_path, lambda led: _closed(led, "delivered_verified")) == "retired"
    stem = ledger_path(tmp_path, "t-1").stem
    digest = hashlib.sha256(b"t-1").hexdigest()
    other = stem + ("0" if digest[16] != "0" else "1") + digest[17:]
    assert other != digest
    assert other[:16] == stem
    _with_head_task(retired_path(tmp_path, "t-1"), other)
    with pytest.raises(WalError, match="ledger_unreadable"):
        start(tmp_path, "t-1", codec=FAKE)
    _assert_retired(tmp_path)
    with pytest.raises(WalError, match="ledger_unreadable"):
        replay_retired(tmp_path, "t-1", codec=FAKE)


def test_the_operator_help_says_the_retired_folder_must_not_be_cleaned(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit):
        wal.main(["--help"], codec=FAKE)
    text = " ".join(capsys.readouterr().out.split())
    assert "retired/" in text
    assert "do not clean" in text
    assert "--task-id" in text
    assert "repeat a send" in text
    doc = " ".join((wal.__doc__ or "").split())
    assert "must not be cleaned" in doc


@pytest.mark.parametrize("own", ["top_level", "retired"])
def test_the_budget_is_judged_before_the_tasks_own_file_is_decrypted(
    tmp_path: Path, own: str
) -> None:
    """[V2.236] (3): by stat BEFORE any file is decrypted, the task's own (live or retired
    candidate) included; the task's file is the only ledger under the root."""
    ledger = _open(tmp_path)
    _closed(ledger, "delivered_verified")
    if own == "top_level":
        ledger.close()
        size = ledger_path(tmp_path, "t-1").stat().st_size
    else:
        assert ledger.end() == "retired"
        size = retired_path(tmp_path, "t-1").stat().st_size
    calls: list[bytes] = []

    def unprotect(blob: bytes) -> bytes:
        calls.append(blob)
        return FAKE.unprotect(blob)

    spy = wal.Codec(protect=FAKE.protect, unprotect=unprotect)
    with pytest.raises(WalError, match="ledger_scan_over_budget"):
        start(tmp_path, "t-1", codec=spy, scan_budget_bytes=size - 1)
    assert calls == []
    (_assert_live if own == "top_level" else _assert_retired)(tmp_path)


def _spied_end(ledger: V2Ledger, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    touched: list[str] = []
    monkeypatch.setattr(os, "fsync", lambda _fd: touched.append("fsync"))
    monkeypatch.setattr(os, "rename", lambda *_a: touched.append("rename"))
    monkeypatch.setattr(wal, "_replay", lambda *_a, **_k: touched.append("judge"))
    with pytest.raises(WalError, match="wal_unavailable"):
        ledger.end()
    monkeypatch.undo()
    return touched


def test_a_second_end_is_refused_and_moves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger = _open(tmp_path)
    assert ledger.end() == "retired"
    assert _spied_end(ledger, monkeypatch) == []
    _assert_retired(tmp_path)
    assert _root_free(tmp_path)


def test_an_end_after_close_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ledger = _open(tmp_path)
    _closed(ledger, "delivered_verified")
    ledger.close()
    assert _spied_end(ledger, monkeypatch) == []
    _assert_live(tmp_path)
    assert _root_free(tmp_path)


@pytest.mark.parametrize("how", ["end", "close"])
def test_a_failing_task_lock_release_still_releases_the_root_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    ledger = _open(tmp_path)
    _closed(ledger, "delivered_verified")
    task_fd = ledger._lock_fd
    real = wal._release

    def release(fd: int) -> None:
        if fd == task_fd:
            raise CrashError("the task lock's release")
        real(fd)

    monkeypatch.setattr(wal, "_release", release)
    with pytest.raises(CrashError, match="task lock"):
        ledger.end() if how == "end" else ledger.close()
    monkeypatch.undo()
    assert _root_free(tmp_path)
    assert task_fd is not None
    os.close(task_fd)  # the handle the failed release kept: the OS would close it at death
    assert _task_free(tmp_path, "t-1")


def test_when_both_releases_fail_the_first_error_is_raised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger = _open(tmp_path)
    held = [ledger._lock_fd, ledger._root_fd]
    seen: list[int] = []

    def release(fd: int) -> None:
        seen.append(fd)
        raise CrashError(f"release {len(seen)}")

    monkeypatch.setattr(wal, "_release", release)
    with pytest.raises(CrashError, match="release 1"):
        ledger.close()
    monkeypatch.undo()
    assert seen == held
    for fd in held:
        assert fd is not None
        os.close(fd)
