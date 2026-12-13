"""The v2 write-ahead file ([V2.88] L9, L11; [V2.15] Q9; V2 §8.4): a ledger file of its own under
the directory the caller passes, durable before any dispatch, one writer per task id, no resume,
and a torn or malformed file fails closed. The codec is a reversible stand-in for DPAPI so these
tests run anywhere; the DPAPI round trip is `windows` marked."""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from steerai.loop2 import wal
from steerai.loop2.history import UIA_CONTROL_TYPES
from steerai.loop2.record import (
    UNSETTLED,
    Finding,
    Kind,
    StartRefusal,
    V2Record,
    close_dispatch,
    closed_role,
    key_for,
)
from steerai.loop2.wal import (
    Codec,
    V2Ledger,
    WalError,
    clear,
    findings,
    ledger_path,
    retire,
    start,
    unsettled,
)
from steerai.orchestrator.contracts import GateDecision
from steerai.probes.uia_snapshot import control_type_names, load_uia_module
from steerai.world.elements import Element
from tests.loop2.world_fakes import FIELD, GO, PAGE, SEND, act, snapshot

REPO = Path(__file__).resolve().parents[2]
MARK = b"FAKE"
TYPED = "red shoes"


def _xor(data: bytes) -> bytes:
    return bytes(b ^ 0x5A for b in data)


def _unprotect(blob: bytes) -> bytes:
    if not blob.startswith(MARK):
        raise OSError("not a blob of this codec")
    return _xor(blob[len(MARK) :])


FAKE = Codec(protect=lambda data: MARK + _xor(data), unprotect=_unprotect)
"""Reversible, never clear text, and failing like DPAPI on a blob it did not make."""


def _open(root: Path, task_id: str = "t-1", **kw: object) -> V2Ledger:
    opened = start(root, task_id, codec=FAKE, **kw)  # type: ignore[arg-type]  # test kwargs
    assert isinstance(opened, V2Ledger), opened
    return opened


@pytest.fixture
def ledger(tmp_path: Path) -> Iterator[V2Ledger]:
    opened = _open(tmp_path)
    yield opened
    opened.close()


_DECISIONS = iter(range(1, 10_000))


def _yes(key: str) -> GateDecision:
    return GateDecision(decision_id=f"d-{next(_DECISIONS):012d}", action_key=key, outcome="confirm")


def _write(
    ledger: V2Ledger,
    element: Element = SEND,
    *,
    text: str | None = None,
    kind: Kind = "commit",
    content: str | None = None,
) -> V2Record:
    action = act("type", target=element.id, text=text) if text else act("click", target=element.id)
    key = ledger.key_for(action, element, text=text)
    return ledger.write_ahead(
        action_key=key,
        subgoal="s1",
        verb=action.verb,
        role=element.role,
        before=snapshot(PAGE),
        decision=_yes(key),
        kind=kind,
        content=content,
    )


class CrashError(RuntimeError):
    """A crash injected into the gate's sequence."""


def _send_once(ledger: V2Ledger, dispatched: list[str], *, crash: str | None) -> None:
    """§3.4 steps 5, 10 and 11 as the runner will run them (4c.4): admission, write-ahead,
    `acting` before the dispatch, one dispatch, close. `crash` raises at the named point."""
    key = ledger.key_for(act("click", target=SEND.id), SEND, text=None)
    if ledger.admit(key, "R2", kind="commit") != "fresh":
        return
    record = ledger.write_ahead(
        action_key=key,
        subgoal="s1",
        verb="click",
        role="Button",
        before=snapshot(PAGE),
        decision=_yes(key),
        kind="commit",
        content=None,
    )
    if crash == "after_write":
        raise CrashError
    record = ledger.mark_acting(record)
    dispatched.append(key)
    if crash == "after_dispatch":
        raise CrashError
    ledger.close_record(record, "delivered_verified")


def _run(root: Path, dispatched: list[str], *, crash: str | None) -> StartRefusal | None:
    """One start of task `t-1`: a refusal, or the send run once; the runner's `finally`
    releases the lock whatever happened."""
    opened = start(root, "t-1", codec=FAKE)
    if isinstance(opened, StartRefusal):
        return opened
    try:
        _send_once(opened, dispatched, crash=crash)
    finally:
        opened.close()
    return None


# ---- [V2.88] L11: zero double dispatches with a crash injected after the ledger write ---------


def test_a_crash_after_the_write_ahead_refuses_the_next_start_and_dispatches_nothing(
    tmp_path: Path,
) -> None:
    dispatched: list[str] = []
    with pytest.raises(CrashError):
        _run(tmp_path, dispatched, crash="after_write")
    on_disk = ledger_path(tmp_path, "t-1").read_bytes()
    for _ in range(3):
        refusal = _run(tmp_path, dispatched, crash=None)
        assert refusal == StartRefusal(token=UNSETTLED, verb="click", role="Button")
    assert dispatched == []
    assert ledger_path(tmp_path, "t-1").read_bytes() == on_disk  # a start never writes


def test_an_open_written_record_is_never_read_as_not_delivered(tmp_path: Path) -> None:
    """[V2.90] (3): a death before the dispatch or the void leaves the record open; no start
    and no listing infers `not_delivered` from it."""
    ledger = _open(tmp_path)
    record = _write(ledger)
    ledger.close()
    assert isinstance(start(tmp_path, "t-1", codec=FAKE), StartRefusal)
    rows = unsettled(tmp_path, "t-1", codec=FAKE)
    assert [(r.phase, r.outcome) for r in rows] == [("written", None)]
    assert record.phase == "written"


def test_a_crash_after_the_dispatch_never_dispatches_twice(tmp_path: Path) -> None:
    dispatched: list[str] = []
    with pytest.raises(CrashError):
        _run(tmp_path, dispatched, crash="after_dispatch")
    for _ in range(3):
        assert _run(tmp_path, dispatched, crash=None) is not None
    assert len(dispatched) == 1


def test_a_settled_send_is_done_already_on_a_later_start(tmp_path: Path) -> None:
    """Keys are stable across starts of one task id (the secret lives in the file), so a
    verified send is `done` and never sent again."""
    dispatched: list[str] = []
    assert _run(tmp_path, dispatched, crash=None) is None
    assert _run(tmp_path, dispatched, crash=None) is None
    assert len(dispatched) == 1


_CHILD = """
import os, sys
from pathlib import Path
from steerai.loop2.wal import Codec, start
from tests.loop2.world_fakes import PAGE, SEND, act, snapshot
from steerai.orchestrator.contracts import GateDecision
MARK = b"FAKE"
xor = lambda data: bytes(b ^ 0x5A for b in data)
codec = Codec(protect=lambda d: MARK + xor(d), unprotect=lambda b: xor(b[len(MARK):]))
ledger = start(Path(sys.argv[1]), "t-1", codec=codec)
key = ledger.key_for(act("click", target=SEND.id), SEND, text=None)
record = ledger.write_ahead(action_key=key, subgoal="s1", verb="click", role="Button",
    before=snapshot(PAGE), decision=GateDecision("d-1", key, "confirm"), kind="commit",
    content=None)
if sys.argv[2] == "acting":
    ledger.mark_acting(record)
os._exit(3)
"""


@pytest.mark.parametrize("phase", ["written", "acting"])
def test_a_process_killed_after_the_write_ahead_leaves_the_record_on_disk(
    tmp_path: Path, phase: str
) -> None:
    """A hard exit (no `finally`, no flush by Python): what reached the file before the exit is
    what the next start reads. The lock's release after a process dies is timed by the OS
    (LockFileEx remarks), so this reads through the lock-free operator listing."""
    done = subprocess.run(  # noqa: S603 - this interpreter, a fixed script, no shell
        [sys.executable, "-c", _CHILD, str(tmp_path), phase],
        cwd=REPO,
        check=False,
        capture_output=True,
        timeout=60,
    )
    assert done.returncode == 3, done.stderr.decode(errors="replace")
    rows = unsettled(tmp_path, "t-1", codec=FAKE)
    assert [(r.verb, r.role, r.phase, r.outcome) for r in rows] == [
        ("click", "Button", phase, None)
    ]


# ---- the void: input after the write-ahead, before the dispatch (principal review of #509) ----


def test_a_voided_record_lets_the_next_start_go_and_the_key_is_fresh(tmp_path: Path) -> None:
    ledger = _open(tmp_path)
    record = _write(ledger)
    ledger.void(record)
    ledger.close()
    again = _open(tmp_path)
    assert again.admit(record.action_key, "R2", kind="commit") == "fresh"
    again.close()


def test_the_void_keeps_the_yes_consumed(ledger: V2Ledger) -> None:
    """[V2.90] (3): a new attempt needs a new ask."""
    key = ledger.key_for(act("click", target=SEND.id), SEND, text=None)
    yes = _yes(key)
    record = ledger.write_ahead(
        action_key=key,
        subgoal="s1",
        verb="click",
        role="Button",
        before=snapshot(PAGE),
        decision=yes,
        kind="commit",
        content=None,
    )
    ledger.void(record)
    assert yes.consumed
    with pytest.raises(WalError, match="decision_refused"):
        ledger.write_ahead(
            action_key=key,
            subgoal="s1",
            verb="click",
            role="Button",
            before=snapshot(PAGE),
            decision=yes,
            kind="commit",
            content=None,
        )


def test_a_closed_record_is_never_voided(ledger: V2Ledger) -> None:
    record = ledger.mark_acting(_write(ledger))
    ledger.close_record(record, "delivered")
    with pytest.raises(WalError, match="void"):
        ledger.void(record)


# ---- torn and malformed files fail closed ------------------------------------------------------


def _torn(path: Path) -> None:
    data = path.read_bytes()
    path.write_bytes(data[:-7])


def _garbage_line(path: Path) -> None:
    with path.open("ab") as handle:
        handle.write(base64.b64encode(MARK + _xor(b"{not json")) + b"\n")


def _unknown_codec(path: Path) -> None:
    with path.open("ab") as handle:
        handle.write(base64.b64encode(b"other blob") + b"\n")


def _half_line(path: Path) -> None:
    with path.open("ab") as handle:
        handle.write(b"QUJD")


def _no_final_newline(path: Path) -> None:
    path.write_bytes(path.read_bytes()[:-1])


def _empty(path: Path) -> None:
    path.write_bytes(b"")


def _crlf(path: Path) -> None:
    path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))


BREAKS: list[Callable[[Path], None]] = [
    _torn,
    _half_line,
    _no_final_newline,
    _garbage_line,
    _unknown_codec,
    _empty,
    _crlf,
]


@pytest.mark.parametrize("damage", BREAKS, ids=lambda f: f.__name__.strip("_"))
def test_a_damaged_file_refuses_the_start_and_the_listing(
    tmp_path: Path, damage: Callable[[Path], None]
) -> None:
    ledger = _open(tmp_path)
    ledger.close_record(ledger.mark_acting(_write(ledger)), "delivered_verified")
    ledger.close()
    damage(ledger_path(tmp_path, "t-1"))
    with pytest.raises(WalError, match="ledger_unreadable"):
        start(tmp_path, "t-1", codec=FAKE)
    with pytest.raises(WalError, match="ledger_unreadable"):
        unsettled(tmp_path, "t-1", codec=FAKE)


def _event(**fields: object) -> bytes:
    payload = json.dumps({"v": 1, **fields}).encode()
    return base64.b64encode(MARK + _xor(payload)) + b"\n"


ILLEGAL = {
    "outcome_before_acting": _event(e="outcome", seq=0, outcome="delivered_verified"),
    "unknown_record": _event(e="acting", seq=7),
    "outcome_off_the_closed_set": _event(e="outcome", seq=0, outcome="fine"),
    "unknown_event": _event(e="resume", seq=0),
    "second_head": _event(e="head", task="0" * 64, secret="00" * 32),
}


@pytest.mark.parametrize("line", list(ILLEGAL.values()), ids=list(ILLEGAL))
def test_an_event_the_rules_do_not_allow_is_unreadable(tmp_path: Path, line: bytes) -> None:
    ledger = _open(tmp_path)
    _write(ledger)
    ledger.close()
    with ledger_path(tmp_path, "t-1").open("ab") as handle:
        handle.write(line)
    with pytest.raises(WalError, match="ledger_unreadable"):
        start(tmp_path, "t-1", codec=FAKE)


def test_another_tasks_file_is_unreadable(tmp_path: Path) -> None:
    _open(tmp_path, "t-1").close()
    _open(tmp_path, "t-2").close()
    ledger_path(tmp_path, "t-1").write_bytes(ledger_path(tmp_path, "t-2").read_bytes())
    with pytest.raises(WalError, match="ledger_unreadable"):
        start(tmp_path, "t-1", codec=FAKE)


def test_a_write_that_fails_half_way_breaks_the_ledger_and_the_next_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger = _open(tmp_path)
    real = os.write

    def half(fd: int, data: bytes | memoryview) -> int:
        real(fd, bytes(data)[: len(data) // 2])
        raise OSError(28, "no space left")

    monkeypatch.setattr("steerai.loop2.wal.os.write", half)
    with pytest.raises(WalError, match="wal_unavailable"):
        _write(ledger)
    monkeypatch.setattr("steerai.loop2.wal.os.write", real)
    with pytest.raises(WalError, match="wal_unavailable"):
        _write(ledger)  # a broken ledger never writes again
    ledger.close()
    with pytest.raises(WalError, match="ledger_unreadable"):
        start(tmp_path, "t-1", codec=FAKE)


def test_a_failed_fsync_is_wal_unavailable(
    ledger: V2Ledger, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(fd: int) -> None:
        raise OSError(5, "i/o error")

    monkeypatch.setattr("steerai.loop2.wal.os.fsync", fail)
    with pytest.raises(WalError, match="wal_unavailable"):
        _write(ledger)


def test_a_short_write_is_completed(ledger: V2Ledger, monkeypatch: pytest.MonkeyPatch) -> None:
    real = os.write

    def short(fd: int, data: bytes | memoryview) -> int:
        return real(fd, bytes(data)[:5])

    monkeypatch.setattr("steerai.loop2.wal.os.write", short)
    record = _write(ledger)
    monkeypatch.setattr("steerai.loop2.wal.os.write", real)
    ledger.close()
    assert [r.seq for r in unsettled(ledger.path.parent, "t-1", codec=FAKE)] == [0]
    assert record.phase == "written"


def test_the_write_ahead_is_on_disk_when_it_returns(
    ledger: V2Ledger, monkeypatch: pytest.MonkeyPatch
) -> None:
    synced: list[int] = []
    real = os.fsync

    def count(fd: int) -> None:
        synced.append(fd)
        real(fd)

    monkeypatch.setattr("steerai.loop2.wal.os.fsync", count)
    _write(ledger)
    assert len(synced) == 1
    assert [r.verb for r in unsettled(ledger.path.parent, "t-1", codec=FAKE)] == ["click"]


def test_a_record_over_the_cap_is_refused_and_nothing_is_written(tmp_path: Path) -> None:
    ledger = _open(tmp_path, max_record_bytes=200)
    size = ledger.path.stat().st_size
    with pytest.raises(WalError, match="record_too_large"):
        _write(ledger)
    assert ledger.path.stat().st_size == size
    ledger.close()
    assert isinstance(start(tmp_path, "t-1", codec=FAKE), V2Ledger)


def test_no_codec_no_ledger(tmp_path: Path) -> None:
    def refuse(_: bytes) -> bytes:
        raise OSError("DPAPI requires Windows")

    with pytest.raises(WalError, match="wal_unavailable"):
        start(tmp_path, "t-1", codec=Codec(protect=refuse, unprotect=refuse))


# ---- one writer per task id --------------------------------------------------------------------


def test_a_second_writer_in_this_process_is_refused(ledger: V2Ledger) -> None:
    """[V2.191] (4): the open ledger holds the root, so a second start is refused at the root."""
    with pytest.raises(WalError, match="ledger_root_busy"):
        start(ledger.path.parent, "t-1", codec=FAKE, root_wait_s=0.0)


def test_the_lock_is_free_again_after_close(tmp_path: Path) -> None:
    _open(tmp_path).close()
    _open(tmp_path).close()


def test_another_task_id_waits_for_the_root(ledger: V2Ledger) -> None:
    """[V2.191] (4): one step 4 task per root; another task id starts once the first closes."""
    with pytest.raises(WalError, match="ledger_root_busy"):
        start(ledger.path.parent, "t-2", codec=FAKE, root_wait_s=0.0)
    ledger.close()
    _open(ledger.path.parent, "t-2").close()


_HOLDER = """
import sys
from pathlib import Path
from steerai.loop2.wal import Codec, start
xor = lambda data: bytes(b ^ 0x5A for b in data)
codec = Codec(protect=lambda d: b"FAKE" + xor(d), unprotect=lambda b: xor(b[4:]))
ledger = start(Path(sys.argv[1]), "t-1", codec=codec)
sys.stdout.write("held\\n")
sys.stdout.flush()
sys.stdin.readline()
ledger.close()
"""


def test_a_second_writer_in_another_process_is_refused(tmp_path: Path) -> None:
    holder = subprocess.Popen(  # noqa: S603 - this interpreter, a fixed script, no shell
        [sys.executable, "-c", _HOLDER, str(tmp_path)],
        cwd=REPO,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    try:
        assert holder.stdout is not None
        assert holder.stdin is not None
        assert holder.stdout.readline().strip() == b"held"  # text mode: CRLF on Windows
        with pytest.raises(WalError, match="ledger_root_busy"):  # [V2.191] (4): the root
            start(tmp_path, "t-1", codec=FAKE, root_wait_s=0.0)
        holder.stdin.write(b"\n")
        holder.stdin.flush()
        assert holder.wait(timeout=60) == 0
    finally:
        if holder.poll() is None:
            holder.kill()
            holder.wait(timeout=60)
    assert unsettled(tmp_path, "t-1", codec=FAKE) == []


# ---- keys, records and what reaches the disk ---------------------------------------------------


def test_the_ledger_key_is_v1s_action_key_on_fixed_inputs() -> None:
    """The fixed values pinned for v1 in `test_ledger_keys.py`, reached through the v2 key."""
    secret = bytes(range(32))
    send = act("click", target=SEND.id)
    assert key_for(secret, send, SEND, text=None) == (
        "1c953a3f129179724abe4937713c49fc675d7cb9e6e0cbfa435d2c908f9ae8f9"
    )
    message = Element(
        id=30, depth=1, role="Edit", name="Message", box=(0, 0, 9, 9), automation_id="msg"
    )
    typed = act("type", target=30, text="ok thanks")
    assert key_for(secret, typed, message, text="ok thanks") == (
        "9823c6b4f8e305ac6848f776e992326b3b8ae6846179504fb3cd66ec1858e260"
    )


def test_keys_differ_between_task_ids(tmp_path: Path) -> None:
    click = act("click", target=SEND.id)
    keys = []
    for task_id in ("t-1", "t-2"):  # one at a time: one step 4 task per root ([V2.191] (4))
        opened = _open(tmp_path, task_id)
        keys.append(opened.key_for(click, SEND, text=None))
        opened.close()
    assert keys[0] != keys[1]


def test_the_file_lives_under_the_given_root_and_names_no_task_id(tmp_path: Path) -> None:
    root = tmp_path / "run"
    ledger = _open(root, "task-secretive")
    _write(ledger)
    ledger.close()
    written = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*"))
    assert ledger.path.parent == root
    assert len(written) == 4  # the root, the ledger file, its lock file, the root's lock (X15)
    assert "run/root.v2rootlock" in written
    assert all("secretive" not in name for name in written)


def _decoded(path: Path) -> list[dict[str, object]]:
    lines = path.read_bytes().split(b"\n")[:-1]
    return [json.loads(_unprotect(base64.b64decode(line))) for line in lines]


def test_nothing_on_disk_is_clear_text(ledger: V2Ledger) -> None:
    _write(ledger, FIELD, text=TYPED)
    raw = ledger.path.read_bytes()
    for plain in (TYPED, "Search", "Button", "s1", "type"):
        assert plain.encode() not in raw


def test_a_record_keeps_the_key_not_the_typed_text(ledger: V2Ledger) -> None:
    """The typed text reaches the file only through the keyed HMAC; the before snapshot holds
    names (user data, encrypted as in v1), never a field's value ([V2.5])."""
    record = _write(ledger, FIELD, text=TYPED)
    events = _decoded(ledger.path)
    assert TYPED not in json.dumps(events)
    head, written = events
    assert set(head) == {"v", "e", "task", "secret"}
    assert TYPED not in str(head["task"])
    assert set(written) == {
        "v",
        "e",
        "seq",
        "key",
        "subgoal",
        "decision",
        "verb",
        "role",
        "before",
        "kind",
        "digest",
    }
    assert written["key"] == record.action_key


def test_the_operator_listing_names_closed_facts_only(ledger: V2Ledger) -> None:
    settled = ledger.mark_acting(_write(ledger))
    ledger.close_record(settled, "delivered_verified")
    record = ledger.mark_acting(_write(ledger, FIELD, text=TYPED))
    rows = unsettled(ledger.path.parent, "t-1", codec=FAKE)
    assert [(r.seq, r.subgoal, r.verb, r.role, r.phase, r.outcome) for r in rows] == [
        (1, "s1", "type", "Edit", "acting", None)
    ]
    assert record.phase == "acting"


def test_the_listing_of_a_task_that_never_ran_is_empty(tmp_path: Path) -> None:
    assert unsettled(tmp_path, "t-never", codec=FAKE) == []
    assert list(tmp_path.iterdir()) == []


def test_the_listing_reads_while_a_runner_holds_the_task(ledger: V2Ledger) -> None:
    _write(ledger)
    assert len(unsettled(ledger.path.parent, "t-1", codec=FAKE)) == 1


def test_the_list_unsettled_command_prints_json_lines(
    ledger: V2Ledger, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(ledger)
    argv = ["--list-unsettled", "--ledger-dir", str(ledger.path.parent), "--task-id", "t-1"]
    assert wal.main(argv, codec=FAKE) == 0
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert rows == [
        {
            "ledger": ledger.path.stem,
            "seq": 0,
            "subgoal": "s1",
            "verb": "click",
            "role": "Button",
            "phase": "written",
            "outcome": None,
        }
    ]


def test_the_list_unsettled_command_reports_an_unreadable_file(
    ledger: V2Ledger, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(ledger)
    _torn(ledger.path)
    argv = ["--list-unsettled", "--ledger-dir", str(ledger.path.parent), "--task-id", "t-1"]
    assert wal.main(argv, codec=FAKE) == wal.EXIT_UNREADABLE
    assert "ledger_unreadable" in capsys.readouterr().err


# ---- the record's phases and outcomes ----------------------------------------------------------


def test_a_close_needs_the_record_acting(ledger: V2Ledger) -> None:
    with pytest.raises(WalError, match="acting"):
        ledger.close_record(_write(ledger), "delivered_verified")


@pytest.mark.parametrize(
    "first",
    ["delivered_verified", "unknown", "delivery_uncertain", "not_delivered", "weak_only"],
)
@pytest.mark.parametrize("then", ["delivered_verified", "unknown", "no_effect", "not_delivered"])
def test_a_record_is_closed_once(ledger: V2Ledger, first: str, then: str) -> None:
    """[V2.92] W3: one record closed once; nothing after `not_delivered`; WAL-09: an
    `unknown` (what a kill writes) accepts nothing after."""
    record = ledger.mark_acting(_write(ledger, kind="caution"))
    ledger.close_record(record, first)
    with pytest.raises(WalError, match=r"record_refused.*closed once"):
        ledger.close_record(record, then)


def test_a_declared_commit_is_never_closed_no_effect(ledger: V2Ledger) -> None:
    """[V2.93] Q3: after a real dispatch, nothing observed releases only a caution key."""
    record = ledger.mark_acting(_write(ledger, kind="commit"))
    with pytest.raises(WalError, match=r"record_refused.*commit"):
        ledger.close_record(record, "no_effect")
    ledger.close_record(record, "delivery_uncertain")
    assert ledger.admit(record.action_key, "R2", kind="commit") == "confirm"


def test_a_caution_key_is_released_by_a_proven_none(ledger: V2Ledger) -> None:
    record = ledger.mark_acting(_write(ledger, kind="caution"))
    ledger.close_record(record, "no_effect")
    assert ledger.admit(record.action_key, "R2", kind="caution") == "fresh"


def test_an_outcome_off_the_closed_set_is_refused(ledger: V2Ledger) -> None:
    with pytest.raises(WalError, match="outcome"):
        ledger.close_record(ledger.mark_acting(_write(ledger)), "fine")


def test_a_record_this_ledger_did_not_return_is_refused(ledger: V2Ledger) -> None:
    record = _write(ledger)
    stranger = V2Record(**{**record.__dict__, "phase": "acting"})
    with pytest.raises(WalError, match="record_unknown"):
        ledger.close_record(stranger, "delivered_verified")


def test_an_open_record_asks_again_and_a_done_key_is_done(ledger: V2Ledger) -> None:
    record = ledger.mark_acting(_write(ledger))
    assert ledger.admit(record.action_key, "R2", kind="commit") == "confirm"
    assert ledger.admit(record.action_key, "R1", kind="commit") == "fresh"
    ledger.close_record(record, "delivered_verified")
    assert ledger.admit(record.action_key, "R3", kind="commit") == "done"


def test_a_second_record_under_one_key_after_an_unknown(ledger: V2Ledger) -> None:
    """[V2.17] item 4: an unknown keeps the key consumed; a fresh yes opens a second record;
    a done record makes the key done ([V2.93] Q3 roll-up)."""
    first = ledger.mark_acting(_write(ledger))
    ledger.close_record(first, "unknown")
    second = ledger.mark_acting(_write(ledger))
    assert second.action_key == first.action_key
    ledger.close_record(second, "delivered_verified")
    assert ledger.admit(first.action_key, "R2", kind="commit") == "done"
    assert ledger.refusal() is None


# ---- the key's state is over all its records (principal 2, 3; WAL-01) -------------------------


@pytest.mark.parametrize("earlier", ["unknown", "delivery_uncertain", "weak_only", "delivered"])
@pytest.mark.parametrize("later", ["no_effect", "not_delivered"])
def test_a_released_record_never_replaces_an_unsettled_one(
    tmp_path: Path, earlier: str, later: str
) -> None:
    ledger = _open(tmp_path)
    first = ledger.mark_acting(_write(ledger, kind="caution"))
    ledger.close_record(first, earlier)
    second = _write(ledger, kind="caution")
    if later == "not_delivered":
        ledger.void(second)
    else:
        ledger.close_record(ledger.mark_acting(second), later)
    assert ledger.admit(first.action_key, "R2", kind="caution") == "confirm"
    assert ledger.refusal() == StartRefusal(token=UNSETTLED, verb="click", role="Button")
    ledger.close()
    assert isinstance(start(tmp_path, "t-1", codec=FAKE), StartRefusal)
    assert [r.outcome for r in unsettled(tmp_path, "t-1", codec=FAKE)] == [earlier]


# ---- one record in flight (WAL-10) -------------------------------------------------------------


def test_a_second_write_ahead_while_a_record_is_open_is_refused(ledger: V2Ledger) -> None:
    _write(ledger)
    key = ledger.key_for(act("click", target=GO.id), GO, text=None)
    yes = _yes(key)
    with pytest.raises(WalError, match=r"record_refused.*in flight"):
        ledger.write_ahead(
            action_key=key,
            subgoal="s1",
            verb="click",
            role="Button",
            before=snapshot(PAGE),
            decision=yes,
            kind="commit",
            content=None,
        )
    assert not yes.consumed
    assert len(unsettled(ledger.path.parent, "t-1", codec=FAKE)) == 1


# ---- live validation is replay validation (principal 1; WAL-11) --------------------------------


def test_every_live_write_runs_the_replay_rules(
    ledger: V2Ledger, monkeypatch: pytest.MonkeyPatch
) -> None:
    applied: list[str] = []
    real = wal._apply

    def spy(event: dict[str, object], state: object, **kw: object) -> None:
        applied.append(str(event["e"]))
        real(event, state, **kw)  # type: ignore[arg-type]  # the spy forwards as called

    monkeypatch.setattr("steerai.loop2.wal._apply", spy)
    record = ledger.mark_acting(_write(ledger))
    ledger.close_record(record, "delivered")
    assert applied == ["write", "acting", "outcome"]


ILLEGAL_LIVE: dict[str, Callable[[V2Ledger], object]] = {
    "outcome_before_acting": lambda led: led.close_record(_write(led), "delivered"),
    "acting_twice": lambda led: led.mark_acting(led.mark_acting(_write(led))),
    "second_outcome": lambda led: led.close_record(
        led.close_record(led.mark_acting(_write(led)), "unknown"), "delivered_verified"
    ),
    "void_after_outcome": lambda led: led.void(
        led.close_record(led.mark_acting(_write(led)), "unknown")
    ),
    "commit_no_effect": lambda led: led.close_record(led.mark_acting(_write(led)), "no_effect"),
    "second_in_flight": lambda led: (_write(led), _write(led, GO)),
}


def _illegal_tail(name: str) -> list[bytes]:
    tails = {
        "outcome_before_acting": [_event(e="outcome", seq=0, outcome="delivered")],
        "acting_twice": [_event(e="acting", seq=0), _event(e="acting", seq=0)],
        "second_outcome": [
            _event(e="acting", seq=0),
            _event(e="outcome", seq=0, outcome="unknown"),
            _event(e="outcome", seq=0, outcome="delivered_verified"),
        ],
        "void_after_outcome": [
            _event(e="acting", seq=0),
            _event(e="outcome", seq=0, outcome="unknown"),
            _event(e="void", seq=0),
        ],
        "commit_no_effect": [
            _event(e="acting", seq=0),
            _event(e="outcome", seq=0, outcome="no_effect"),
        ],
        "second_in_flight": [],
    }
    return tails[name]


@pytest.mark.parametrize("name", list(ILLEGAL_LIVE))
def test_what_the_live_path_refuses_replay_refuses(tmp_path: Path, name: str) -> None:
    live = _open(tmp_path / "live")
    with pytest.raises(WalError, match="record_refused"):
        ILLEGAL_LIVE[name](live)
    live.close()
    root = tmp_path / "file"
    ledger = _open(root)
    _write(ledger)
    ledger.close()
    with ledger_path(root, "t-1").open("ab") as handle:
        if name == "second_in_flight":
            raw = _decoded(ledger_path(root, "t-1"))[1]
            handle.write(_event(**{**raw, "seq": 1}))
        for line in _illegal_tail(name):
            handle.write(line)
    with pytest.raises(WalError, match="ledger_unreadable"):
        start(root, "t-1", codec=FAKE)


# ---- the closes a dispatch makes, through the basic writes ([V2.98] A, B) -------------------


def test_a_retry_stopped_after_nothing_was_sent_closes_by_an_outcome_event(
    ledger: V2Ledger,
) -> None:
    """[V2.98] B: the call was made and provably sent nothing, then the retry's check failed:
    `not_delivered` by an outcome event, never a void (a void means no call was made)."""
    record = ledger.mark_acting(_write(ledger))
    ledger.close_record(record, close_dispatch(["not_delivered", "stopped"]) or "")
    assert _decoded(ledger.path)[-1] == {
        "v": 1,
        "e": "outcome",
        "seq": 0,
        "outcome": "not_delivered",
    }
    assert ledger.admit(record.action_key, "R2", kind="commit") == "fresh"


def test_a_void_and_a_not_delivered_stay_distinct_on_disk(tmp_path: Path) -> None:
    ledger = _open(tmp_path)
    ledger.void(ledger.mark_acting(_write(ledger)))
    ledger.close_record(ledger.mark_acting(_write(ledger)), "not_delivered")
    ledger.close()
    assert [e["e"] for e in _decoded(ledger_path(tmp_path, "t-1"))][1:] == [
        "write",
        "acting",
        "void",
        "write",
        "acting",
        "outcome",
    ]


def test_a_kill_seen_after_the_call_closes_unknown(ledger: V2Ledger) -> None:
    record = ledger.mark_acting(_write(ledger))
    ledger.close_record(record, close_dispatch(["delivered_unverified", "killed"]) or "")
    assert ledger.admit(record.action_key, "R2", kind="commit") == "confirm"


def test_a_delivered_dispatch_is_left_acting_for_one_close(ledger: V2Ledger) -> None:
    """W3: the first attempt is never closed before the retry; the runner closes once."""
    record = ledger.mark_acting(_write(ledger))
    assert close_dispatch(["not_delivered", "delivered_unverified"]) is None
    assert all(e["e"] != "outcome" for e in _decoded(ledger.path))
    ledger.close_record(record, "delivered")


# ---- the kill ([V2.92] W4; [V2.93] Q1) ---------------------------------------------------------


def test_the_kill_voids_a_written_record(tmp_path: Path) -> None:
    """Q1: handled in-process before the dispatch call: the no-dispatch branch, the void."""
    ledger = _open(tmp_path)
    record = _write(ledger, FIELD, text=TYPED)
    assert ledger.settle_on_kill() == 1
    ledger.close()
    assert unsettled(tmp_path, "t-1", codec=FAKE) == []
    again = _open(tmp_path)
    assert again.admit(record.action_key, "R2", kind="commit") == "fresh"
    again.close()


def test_the_kill_settles_a_record_in_flight_unknown(tmp_path: Path) -> None:
    ledger = _open(tmp_path)
    ledger.mark_acting(_write(ledger))
    assert ledger.settle_on_kill() == 1
    ledger.close()
    rows = unsettled(tmp_path, "t-1", codec=FAKE)
    assert [(r.phase, r.outcome) for r in rows] == [("verified", "unknown")]
    assert isinstance(start(tmp_path, "t-1", codec=FAKE), StartRefusal)


# ---- the unsettled scan is over the user's ledger, not a task id ([V2.93] Q4; WAL-02) ---------


def test_an_unsettled_record_of_another_task_id_refuses_the_start(tmp_path: Path) -> None:
    """The CLI makes a task id up per run: a re-run under a new id is still refused."""
    first = _open(tmp_path, "run-1")
    first.mark_acting(_write(first))
    first.close()
    refusal = start(tmp_path, "run-2", codec=FAKE)
    assert refusal == StartRefusal(token=UNSETTLED, verb="click", role="Button")
    assert not ledger_path(tmp_path, "run-2").exists()


def test_a_done_key_in_another_task_is_not_unsettled(tmp_path: Path) -> None:
    first = _open(tmp_path, "run-1")
    record = first.mark_acting(_write(first))
    first.close_record(record, "unknown")
    first.close_record(first.mark_acting(_write(first)), "delivered_verified")
    first.close()
    _open(tmp_path, "run-2").close()


def test_a_damaged_ledger_of_another_task_refuses_the_start(tmp_path: Path) -> None:
    _open(tmp_path, "run-1").close()
    _torn(ledger_path(tmp_path, "run-1"))
    with pytest.raises(WalError, match="ledger_unreadable"):
        start(tmp_path, "run-2", codec=FAKE)


def test_the_operator_listing_covers_every_ledger_under_the_root(tmp_path: Path) -> None:
    for task_id in ("run-1", "run-2"):  # each left unsettled under its own root, then gathered:
        root = tmp_path / task_id  # an unsettled record refuses any later start under a root
        opened = _open(root, task_id)
        opened.mark_acting(_write(opened))
        opened.close()
        opened.path.replace(tmp_path / opened.path.name)
    rows = unsettled(tmp_path, codec=FAKE)
    assert sorted(r.ledger for r in rows) == sorted(
        ledger_path(tmp_path, t).stem for t in ("run-1", "run-2")
    )


# ---- a damaged ledger is retired by the operator ([V2.93] Q5) ---------------------------------


def test_retiring_a_damaged_ledger_moves_it_aside_and_refuses_its_task_id(tmp_path: Path) -> None:
    _open(tmp_path, "run-1").close()
    path = ledger_path(tmp_path, "run-1")
    _torn(path)
    moved = retire(tmp_path, path.stem, codec=FAKE)
    assert not path.exists()
    assert moved.exists()
    assert moved.parent == tmp_path
    marker = json.loads((tmp_path / f"{path.stem}.v2retired").read_text())
    assert marker["moved_to"] == moved.name
    with pytest.raises(WalError, match="ledger_retired"):
        start(tmp_path, "run-1", codec=FAKE)
    _open(tmp_path, "run-2").close()  # the scan no longer reads the moved file


def test_a_readable_ledger_is_never_retired(tmp_path: Path) -> None:
    """Q1: an unknown is cleared only by a command that records what the operator found."""
    opened = _open(tmp_path, "run-1")
    opened.mark_acting(_write(opened))
    opened.close()
    stem = ledger_path(tmp_path, "run-1").stem
    with pytest.raises(WalError, match="ledger_readable"):
        retire(tmp_path, stem, codec=FAKE)
    assert ledger_path(tmp_path, "run-1").exists()


def test_a_held_ledger_is_never_retired(ledger: V2Ledger) -> None:
    with pytest.raises(WalError, match="ledger_root_busy"):  # LS-10: the root first
        retire(ledger.path.parent, ledger.path.stem, codec=FAKE, root_wait_s=0.0)


def test_the_retire_command(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _open(tmp_path, "run-1").close()
    path = ledger_path(tmp_path, "run-1")
    _torn(path)
    argv = ["--retire", path.stem, "--ledger-dir", str(tmp_path)]
    assert wal.main(argv, codec=FAKE) == 0
    assert json.loads(capsys.readouterr().out)["moved_to"].startswith(path.stem)


# ---- the content digest ([V2.92] W16; [V2.93] Q6) ----------------------------------------------


def test_a_record_keeps_a_keyed_digest_of_its_content_never_the_text(ledger: V2Ledger) -> None:
    record = _write(ledger, content="see you at five")
    assert record.digest is not None
    assert len(record.digest) == 64
    assert "five" not in json.dumps(_decoded(ledger.path))
    assert _decoded(ledger.path)[1]["digest"] == record.digest


def test_a_done_key_asked_again_is_split_by_its_digest(ledger: V2Ledger) -> None:
    record = ledger.mark_acting(_write(ledger, content="see you at five"))
    ledger.close_record(record, "delivered_verified")
    key = record.action_key
    assert ledger.done_kind(key, content="see you at five") == ("done_already", "model_fault")
    assert ledger.done_kind(key, content="see you at six") == ("done_other_content", "limit")


def test_a_key_that_is_not_done_has_no_done_kind(ledger: V2Ledger) -> None:
    record = _write(ledger)
    with pytest.raises(ValueError, match="done"):
        ledger.done_kind(record.action_key, content=None)


def test_a_closed_ledger_never_writes(tmp_path: Path) -> None:
    ledger = _open(tmp_path)
    ledger.close()
    with pytest.raises(WalError, match="wal_unavailable"):
        _write(ledger)


@pytest.mark.windows
def test_the_default_codec_is_dpapi(tmp_path: Path) -> None:
    opened = start(tmp_path, "t-1")
    assert isinstance(opened, V2Ledger)
    _write(opened, FIELD, text=TYPED)
    opened.close()
    assert b"Search" not in ledger_path(tmp_path, "t-1").read_bytes()
    assert [r.verb for r in unsettled(tmp_path, "t-1")] == ["type"]
    with pytest.raises(WalError, match="ledger_unreadable"):
        unsettled(tmp_path, "t-1", codec=FAKE)


# ---- the consent port's interface (4c.2, #515) -------------------------------------------------


def test_a_void_after_acting_closes_the_record_released(ledger: V2Ledger) -> None:
    """W5, Q7: the second check failed after the acting write; the dispatch was never called.
    The in-process no-dispatch outcome is `not_delivered` (W5's `not_dispatched`)."""
    record = ledger.void(ledger.mark_acting(_write(ledger)))
    assert _decoded(ledger.path)[-1] == {"v": 1, "e": "void", "seq": 0}
    assert ledger.admit(record.action_key, "R2", kind="commit") == "fresh"
    assert ledger.refusal() is None


def test_a_record_is_found_by_its_decision_id(ledger: V2Ledger) -> None:
    record = ledger.mark_acting(_write(ledger))
    found = ledger.record_for(record.decision_id)
    assert found is record
    assert ledger.close_record(found, "delivered").phase == "verified"


def test_an_unknown_decision_id_names_no_record(ledger: V2Ledger) -> None:
    with pytest.raises(WalError, match="record_unknown"):
        ledger.record_for("d-999999999999")


@pytest.mark.parametrize("closed", ["void", "outcome"])
def test_mark_acting_needs_a_written_record(ledger: V2Ledger, closed: str) -> None:
    record = ledger.mark_acting(_write(ledger))
    done = ledger.void(record) if closed == "void" else ledger.close_record(record, "delivered")
    for again in (record, done):
        with pytest.raises(WalError, match=r"record_refused.*written"):
            ledger.mark_acting(again)


@pytest.mark.parametrize("phase", ["written", "acting"])
def test_no_outcome_after_a_void(ledger: V2Ledger, phase: str) -> None:
    """W3: one record closed once; the void is its close."""
    record = _write(ledger)
    if phase == "acting":
        record = ledger.mark_acting(record)
    ledger.void(record)
    for outcome in ("delivered", "unknown", "not_delivered"):
        with pytest.raises(WalError, match=r"record_refused.*closed once"):
            ledger.close_record(record, outcome)


def test_a_bare_hex_decision_id_is_accepted_and_survives_replay(tmp_path: Path) -> None:
    ledger = _open(tmp_path)
    key = ledger.key_for(act("click", target=SEND.id), SEND, text=None)
    yes = GateDecision(decision_id="0123456789ab", action_key=key, outcome="confirm")
    record = ledger.write_ahead(
        action_key=key,
        subgoal="s1",
        verb="click",
        role="Button",
        before=snapshot(PAGE),
        decision=yes,
        kind="commit",
        content=None,
    )
    assert ledger.record_for("0123456789ab") is record
    ledger.close_record(ledger.mark_acting(record), "delivered_verified")
    ledger.close()
    again = _open(tmp_path)
    assert again.record_for("0123456789ab").decision_id == "0123456789ab"
    again.close()


# ---- the operator clear ([V2.93] Q1, [V2.98] D) ------------------------------------------------


def _dead_run(root: Path, task_id: str = "run-1", *, outcome: str | None = "unknown") -> str:
    """A run that ended with one unsettled record, its process gone (the lock is free)."""
    opened = _open(root, task_id)
    record = opened.mark_acting(_write(opened))
    if outcome is not None:
        opened.close_record(record, outcome)
    opened.close()
    return ledger_path(root, task_id).stem


@pytest.mark.parametrize(
    ("finding", "state", "starts"),
    [
        ("sent_once", "done", True),
        ("not_sent", "fresh", True),
        ("cannot_tell", "confirm", False),
        ("sent_more_than_once", "done", True),
        ("accepted_unknown", "done", True),
    ],
)
def test_each_finding_sets_the_keys_state_and_the_start(
    tmp_path: Path, finding: Finding, state: str, starts: bool
) -> None:
    stem = _dead_run(tmp_path)
    clear(tmp_path, stem, 0, finding, codec=FAKE, who="operator1")
    again = start(tmp_path, "run-2", codec=FAKE)
    assert isinstance(again, V2Ledger) is starts
    if isinstance(again, V2Ledger):
        again.close()
    own = start(tmp_path, "run-1", codec=FAKE) if starts else None
    if isinstance(own, V2Ledger):
        key = own.key_for(act("click", target=SEND.id), SEND, text=None)
        expected = {"done": "done", "fresh": "fresh"}[state]
        assert own.admit(key, "R2", kind="commit") == expected
        own.close()


def test_a_finding_clears_an_open_record_a_process_death_left(tmp_path: Path) -> None:
    stem = _dead_run(tmp_path, outcome=None)
    clear(tmp_path, stem, 0, "not_sent", codec=FAKE, who="operator1")
    _open(tmp_path, "run-2").close()


def test_a_finding_is_an_operator_event_with_who_and_when(tmp_path: Path) -> None:
    stem = _dead_run(tmp_path)
    clear(tmp_path, stem, 0, "sent_once", codec=FAKE, who="operator1")
    event = _decoded(tmp_path / f"{stem}.v2wal")[-1]
    assert (event["e"], event["seq"], event["finding"], event["who"]) == (
        "operator",
        0,
        "sent_once",
        "operator1",
    )
    assert str(event["when"]).endswith("Z")


def test_the_default_who_is_the_os_user_name(tmp_path: Path) -> None:
    stem = _dead_run(tmp_path)
    clear(tmp_path, stem, 0, "cannot_tell", codec=FAKE)
    assert _decoded(tmp_path / f"{stem}.v2wal")[-1]["who"]


def test_a_breach_and_an_accepted_unknown_are_counted_apart(tmp_path: Path) -> None:
    first = _dead_run(tmp_path, "run-1")
    clear(tmp_path, first, 0, "sent_more_than_once", codec=FAKE, who="op")
    second = _dead_run(tmp_path, "run-2")
    clear(tmp_path, second, 0, "accepted_unknown", codec=FAKE, who="op")
    rows = {r.ledger: r for r in findings(tmp_path, codec=FAKE)}
    assert (rows[first].breach, rows[first].accepted) == (True, False)
    assert (rows[second].breach, rows[second].accepted) == (False, True)


def test_cannot_tell_may_be_followed_by_a_finding_and_nothing_else_may(tmp_path: Path) -> None:
    stem = _dead_run(tmp_path)
    clear(tmp_path, stem, 0, "cannot_tell", codec=FAKE, who="op")
    clear(tmp_path, stem, 0, "sent_once", codec=FAKE, who="op")
    with pytest.raises(WalError, match="record_refused"):
        clear(tmp_path, stem, 0, "not_sent", codec=FAKE, who="op")


@pytest.mark.parametrize("outcome", ["delivered_verified", "no_effect"])
def test_a_settled_record_takes_no_finding(tmp_path: Path, outcome: str) -> None:
    opened = _open(tmp_path, "run-1")
    opened.close_record(opened.mark_acting(_write(opened, kind="caution")), outcome)
    opened.close()
    with pytest.raises(WalError, match="record_refused"):
        clear(tmp_path, ledger_path(tmp_path, "run-1").stem, 0, "not_sent", codec=FAKE)


def test_the_clear_refuses_while_the_owning_process_holds_the_ledger(ledger: V2Ledger) -> None:
    ledger.close_record(ledger.mark_acting(_write(ledger)), "unknown")
    size = ledger.path.stat().st_size
    with pytest.raises(WalError, match="ledger_root_busy"):  # LS-10: the root first
        clear(
            ledger.path.parent, ledger.path.stem, 0, "not_sent", codec=FAKE, who="op", root_wait_s=0
        )
    assert ledger.path.stat().st_size == size


def test_a_finding_off_the_closed_set_is_refused(tmp_path: Path) -> None:
    stem = _dead_run(tmp_path)
    with pytest.raises(WalError, match="record_refused"):
        clear(tmp_path, stem, 0, "probably_fine", codec=FAKE, who="op")  # type: ignore[arg-type]  # the closed set, tested


def test_a_cleared_record_takes_no_more_writes(tmp_path: Path) -> None:
    stem = _dead_run(tmp_path, outcome=None)
    clear(tmp_path, stem, 0, "cannot_tell", codec=FAKE, who="op")
    with ledger_path(tmp_path, "run-1").open("ab") as handle:
        handle.write(_event(e="outcome", seq=0, outcome="delivered"))
    with pytest.raises(WalError, match="ledger_unreadable"):
        unsettled(tmp_path, "run-1", codec=FAKE)


def test_a_finding_is_never_evidence_for_a_subgoal(tmp_path: Path) -> None:
    """A key done by a finding is not a done record: a re-ask is never `done_already`."""
    stem = _dead_run(tmp_path)
    clear(tmp_path, stem, 0, "sent_once", codec=FAKE, who="op")
    own = _open(tmp_path, "run-1")
    key = own.key_for(act("click", target=SEND.id), SEND, text=None)
    assert own.done_kind(key, content=None) == ("done_other_content", "limit")
    own.close()


def test_the_clear_command(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    stem = _dead_run(tmp_path)
    argv = ["--clear", stem, "--seq", "0", "--finding", "not_sent", "--ledger-dir", str(tmp_path)]
    assert wal.main(argv, codec=FAKE) == 0
    assert json.loads(capsys.readouterr().out) == {"ledger": stem, "seq": 0, "finding": "not_sent"}
    _open(tmp_path, "run-2").close()


# ---- only the loop thread writes ([V2.92] W4, [V2.98]) ----------------------------------------


@pytest.mark.parametrize("write", ["settle_on_kill", "write_ahead"])
def test_a_write_from_another_thread_is_refused(ledger: V2Ledger, write: str) -> None:
    if write == "settle_on_kill":
        _write(ledger)
    size = ledger.path.stat().st_size
    caught: list[BaseException] = []

    def other() -> None:
        try:
            ledger.settle_on_kill() if write == "settle_on_kill" else _write(ledger)
        except WalError as exc:
            caught.append(exc)

    worker = threading.Thread(target=other)
    worker.start()
    worker.join(timeout=30)
    assert [getattr(e, "token", None) for e in caught] == ["wrong_thread"]
    assert ledger.path.stat().st_size == size


# ---- the role is closed: a control type or its numeric id ([V2.191] (3), #565) ----------------

ROLE_CANARY = "qzrolecanaryqz"
ROLE_REFUSED = "a record's role is not a control type"
"""The whole reason either refusal gives: it never quotes the role."""
CLOSED_ROLES = [
    "Button",
    "Edit",
    "TreeItem",
    "Window",
    "0",
    "7",
    "50000",
    "-1",
    "2147483647",
    "-2147483648",
]
"""A control type's programmatic name, or the snapshot's fallback for an id with no name,
`str(type_id)` (uia_snapshot `_walk_cached`): a canonical decimal signed 32-bit integer
(`typedef int CONTROLTYPEID;`, UIAutomationCore.h)."""
OPEN_ROLES = [
    ROLE_CANARY,
    "unlisted",
    "2147483648",
    "-2147483649",
    "99999999999999999999",
    "button",
    "BUTTON",
    "Button ",
    " Button",
    "push button",
    "-0",
    "--5",
    "+5",
    "007",
    "1.0",
    "5e4",
    "50000\n",
    "\u0663",
    "\uff15",
    "5\u0663",
    "x" * 128,
]
"""Off the set: free text, another spelling, an ARIA or localized role, a number not in the
form `str` gives an int, a non-ASCII digit."""


def _write_role(ledger: V2Ledger, role: str, decision: GateDecision | None = None) -> V2Record:
    key = ledger.key_for(act("click", target=SEND.id), SEND, text=None)
    return ledger.write_ahead(
        action_key=key,
        subgoal="s1",
        verb="click",
        role=role,
        before=snapshot(PAGE),
        decision=decision if decision is not None else _yes(key),
        kind="commit",
        content=None,
    )


def test_every_control_type_of_the_closed_set_is_a_closed_role() -> None:
    """The 41 names `history.UIA_CONTROL_TYPES` pins (test_action_log), each one accepted."""
    assert len(UIA_CONTROL_TYPES) == 41
    assert [r for r in sorted(UIA_CONTROL_TYPES) if not closed_role(r)] == []


@pytest.mark.parametrize("role", CLOSED_ROLES)
def test_a_closed_role_is_written_and_replays(tmp_path: Path, role: str) -> None:
    ledger = _open(tmp_path)
    ledger.close_record(ledger.mark_acting(_write_role(ledger, role)), "unknown")
    ledger.close()
    assert [r.role for r in unsettled(tmp_path, "t-1", codec=FAKE)] == [role]


@pytest.mark.parametrize("role", OPEN_ROLES)
def test_a_role_off_the_closed_set_is_refused_where_it_is_written(
    ledger: V2Ledger, role: str
) -> None:
    key = ledger.key_for(act("click", target=SEND.id), SEND, text=None)
    yes = _yes(key)
    size = ledger.path.stat().st_size
    with pytest.raises(WalError, match=f": record_refused: {ROLE_REFUSED}$") as refused:
        _write_role(ledger, role, yes)
    assert ROLE_CANARY not in str(refused.value)
    assert refused.value.__cause__ is None  # nothing chained can carry the role
    assert refused.value.__context__ is None
    assert not yes.consumed
    assert ledger.path.stat().st_size == size
    assert _write_role(ledger, "Button").phase == "written"


def _with_role(root: Path, role: str) -> None:
    """A ledger on disk whose one open record carries `role`, as a writer before #565 could
    leave it: the record written with a closed role, then its line rewritten."""
    ledger = _open(root)
    _write(ledger)
    ledger.close()
    path = ledger_path(root, "t-1")
    head = path.read_bytes().split(b"\n")[0]
    raw = _decoded(path)[1]
    path.write_bytes(head + b"\n" + _event(**{**raw, "role": role}))


@pytest.mark.parametrize("role", OPEN_ROLES)
def test_a_replayed_role_off_the_closed_set_reads_unlisted(tmp_path: Path, role: str) -> None:
    """[V2.209] (1): the ledger stays readable, its open record still refuses the start, and
    the role is held, listed and refused as the fixed token, never the text on disk."""
    _with_role(tmp_path, role)
    assert start(tmp_path, "t-2", codec=FAKE) == StartRefusal(
        token=UNSETTLED, verb="click", role="unlisted"
    )
    rows = unsettled(tmp_path, codec=FAKE)
    assert [(r.verb, r.role, r.phase) for r in rows] == [("click", "unlisted", "written")]
    assert [r.role for r in unsettled(tmp_path, "t-1", codec=FAKE)] == ["unlisted"]


def test_a_foreign_role_is_never_held_shown_or_written_back(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """[V2.209] (1): the text a replay swapped is nowhere: rows, refusal, the listing command's
    output, the state of the ledger opened after the clear."""
    _with_role(tmp_path, ROLE_CANARY)
    stem = ledger_path(tmp_path, "t-1").stem
    refusal = start(tmp_path, "t-2", codec=FAKE)
    assert wal.main(["--ledger-dir", str(tmp_path), "--list-unsettled"], codec=FAKE) == 0
    clear(tmp_path, stem, 0, "not_sent", codec=FAKE, who="op")
    assert wal.main(["--ledger-dir", str(tmp_path), "--list-findings"], codec=FAKE) == 0
    reopened = _open(tmp_path)
    seen = repr((refusal, unsettled(tmp_path, codec=FAKE), reopened._state.entries))
    reopened.close()
    out = capsys.readouterr()
    assert ROLE_CANARY not in seen + out.out + out.err
    assert '"role": "unlisted"' in out.out
    assert ROLE_CANARY not in json.dumps(_decoded(ledger_path(tmp_path, "t-1"))[2:])


def test_an_open_record_with_a_foreign_role_is_cleared_by_a_finding(tmp_path: Path) -> None:
    _with_role(tmp_path, ROLE_CANARY)
    clear(tmp_path, ledger_path(tmp_path, "t-1").stem, 0, "not_sent", codec=FAKE, who="op")
    assert unsettled(tmp_path, codec=FAKE) == []
    _open(tmp_path, "t-2").close()


def test_a_ledger_with_a_foreign_role_is_never_retired(tmp_path: Path) -> None:
    """[V2.209] (1), EC-1: the readable ledger keeps its unsettled send; retire refuses."""
    _with_role(tmp_path, ROLE_CANARY)
    path = ledger_path(tmp_path, "t-1")
    with pytest.raises(WalError, match="ledger_readable"):
        retire(tmp_path, path.stem, codec=FAKE)
    assert path.exists()
    assert isinstance(start(tmp_path, "t-2", codec=FAKE), StartRefusal)


@pytest.mark.parametrize("role", CLOSED_ROLES)
def test_a_ledger_written_before_the_role_was_closed_replays_when_its_role_is_in_the_set(
    tmp_path: Path, role: str
) -> None:
    """The format is unchanged: a line rewritten with a closed role is the line an older
    writer left, and it replays (here an open record that refuses the start, naming it)."""
    _with_role(tmp_path, role)
    refusal = StartRefusal(token=UNSETTLED, verb="click", role=role)
    assert start(tmp_path, "t-2", codec=FAKE) == refusal


@pytest.mark.windows
def test_this_machines_control_type_names_are_in_the_closed_set() -> None:
    """[V2.209] (2): every name the snapshot gives a control type here is one `closed_role`
    accepts, so no live role is refused for its spelling (probe row CT on the target)."""
    names = set(control_type_names(load_uia_module()).values())
    assert names <= UIA_CONTROL_TYPES


def test_closed_role_never_parses_a_long_digit_run() -> None:
    """The gated path checks an element's role of any length: a digit run past ten digits is
    off the set before any int parse (Python refuses to parse 4300 digits or more)."""
    assert not closed_role("1" * 5000)
    assert not closed_role("9" * 10)
    assert closed_role("1" * 10)
