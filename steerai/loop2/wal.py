"""The v2 write-ahead file ([V2.88] L9, L11; [V2.15] Q1, Q9; V2 §8.4; design 5.11).

A file of its own, beside v1's ledger and never read by it (L9): `<root>/<task digest>.v2wal`,
under the directory the caller passes, with a lock file `<task digest>.v2lock` beside it. v1's
ledger keeps a directory per task (`<root>/<task digest>/`), so the two never share a path.

**Format.** Append-only lines. Each line is one event, JSON, encrypted by the codec (DPAPI by
default: the before snapshot holds names, which are user data), base64, then `\\n`. Events:
`head` (the task's digest and the key secret, once, first), `write` (a record: key, subgoal id,
decision id, verb, role, before snapshot), `acting` (written just before the dispatch is
called), `void` (the dispatch was never called: closed `not_delivered`), `outcome`. A typed
text never reaches the file; it is only inside the keyed HMAC.

**Durability (L11).** An event is on disk before the call that writes it returns: the whole line
is written (short writes completed), then `os.fsync`, which on Windows is the CRT's `_commit`,
"forces the operating system to write the file associated with fd to disk"
(docs.python.org/3.12/library/os.html#os.fsync; learn.microsoft.com/cpp/c-runtime-library/
reference/commit). `_O_APPEND` only "moves the file pointer to the end of the file before every
write operation" (learn.microsoft.com/cpp/c-runtime-library/reference/open-wopen): an append is
not atomic, so nothing relies on it being atomic. A crash mid-line leaves a torn tail, and a torn
tail, like any line that does not decode, fails closed: the start and the listing refuse
(`ledger_unreadable`), never skip it. A failed write breaks the ledger: it never writes again.

**One writer per task id.** The lock file is locked exclusively, non-blocking: on Windows
through `msvcrt.locking(fd, LK_NBLCK, 1)`, the CRT's `_locking`, which fails with EACCES on a
locking violation (learn.microsoft.com/cpp/c-runtime-library/reference/locking; CPython raises
that errno, PC/msvcrtmodule.c `PyErr_SetFromErrno`); elsewhere `flock(LOCK_EX | LOCK_NB)`,
EWOULDBLOCK when held (man7.org flock(2)). Only those errnos (`CONTENDED`) are read as a held
lock; any other error of the lock call is `wal_unavailable`. A second handle is refused even in
the same process (measured). That `_locking` is built on `LockFile`/`LockFileEx`, whose remarks
say the OS releases a dead process's locks in a time that "depends upon available system
resources", is unverified: that a killed holder's lock is released was measured instead
(tests/loop2/test_wal_root_lock.py). A start in that window is refused: that fails closed.

**One step 4 task per root ([V2.191] (4), X15).** The session mutex is per Windows session, so
`start` also locks `root.v2rootlock` the same way before the scan of every ledger and the create
of its own, and the ledger it returns holds that lock until `close`. A held root is tried again
every `ROOT_POLL_S` up to `root_wait_s` (`ROOT_WAIT_S`, provisional, unmeasured), then refused
`ledger_root_busy`; a root lock file that cannot be opened is `ledger_root_lock_unusable`. The
operator's clear and retire take the root lock too. Locking past the end of the file is allowed
(`msvcrt.locking`: the region "may continue beyond the end of the file", docs.python.org). A
root on a network share is refused (`ledger_root_remote`): whether such a file system enforces
the byte-range lock is unverified ([V2.192] LS-15). Every OS error on the start path is the
closed `wal_unavailable` with its context suppressed, and a start that returns no ledger gives
both locks back on any exit ([V2.191] (2), LS-11).

**No resume (Q9), over the user's ledger ([V2.93] Q4).** `start` reads its own file under the
lock and every other `.v2wal` file under the same root without it: a record whose key is
unsettled (`record.key_state` over all the key's records) in any of them refuses the start and
names its verb and role, and nothing is written. An unsettled commit is a fact about the user's
account, not about the task id the CLI made up for one run. The ledger serves step 4 only. An
open record is never read as `not delivered` at a start ([V2.90] (3)): only the gate's `void`,
written in-process on the branch where the dispatch was never called, closes a record that way.

**One rule set ([V2.92]; WAL-11).** Every live write runs `_apply`, the function replay runs on
each line, against a copy of the state, before the line is written: what the live path accepts
replay accepts, and what replay refuses the live path refuses (`record_refused`). One record in
flight per task; one record closed once. ONE difference ([V2.209]): a record's role must be a
control type's programmatic name or the snapshot's numeric fallback (`record.closed_role`).
`write_ahead` refuses any other role (`record_refused`, a fixed text, the yes unconsumed)
before the trial; replay keeps such a record valid and the file readable, holding the fixed
`record.UNLISTED` in place of the text, so the text is never held, listed or shown. Refusing on
replay would make a ledger holding an unsettled send unreadable, which the operator's retire
then moves aside with no finding.

**The dispatch ([V2.98] A, B).** The check sequence lives once, in the gate (#515); the ledger
keeps the writes and the closes as a pure function (`record.close_dispatch`). A void means the
dispatch call was never made; `not_delivered` by an outcome event means it was made and
provably sent nothing. Only the thread that started the ledger writes ([V2.92] W4).

**Retirement of settled ledgers ([V2.222] P12, [V2.236], [V2.238]).** `V2Ledger.end`, the task's
end, on the loop thread only: fsync, close the data handle, judge from a fresh replay of the file
on disk whether EVERY record's own effective outcome is done or released (never the scan's
done-wins roll-up; an open record or any `unknown`/`delivery_uncertain` one keeps the file) and
no operator finding stands on any record, and if so rename it to `<root>/retired/<same name>`,
then release the task lock and the root lock. It returns a closed `EndResult`. One rename, no
marker: a crash before it leaves a settled file at the top level (scanned, no refusal), after it
the file lies retired. `Path.rename` on Windows raises FileExistsError when the target exists,
and on POSIX replaces it silently (docs.python.org/3.12/library/pathlib.html#pathlib.Path.rename);
`end` checks first, so both behave alike. A rename that fails for any reason is `rename_failed`:
the file stays at the top level. `retired` must be a plain folder in the root, never a link
(`ledger_retired_unusable` at a start). The scan reads the top level only. A start for a task
whose file is retired takes both locks, replays it read-only where it lies, scans every other
ledger, and only then moves it back and appends at the top level; a file that does not read
clean with this task's digest is `ledger_unreadable` and stays. The same stem live and retired is
`ledger_unreadable`. `replay_retired` reads one for an audit. `SCAN_BUDGET_BYTES` bounds the
bytes a start scans (by `stat`, before any decrypt): greater than it, `ledger_scan_over_budget`,
nothing skipped. `end`, `replay_retired` and the budget are reachable only from tests until G2:
a recorded exception to the no-dead-code rule (#616).

**The retired folder is part of the ledger ([V2.238] (7), a recorded limit beside LS-03).** It
must not be cleaned. Deleting any ledger file, at the top level or in `retired/`, discards the
proof that an act was sent, and a later run that reuses the task id (the run's `--task-id`) can
then repeat the send.

**A damaged ledger ([V2.93] Q5).** It refuses every start under its root. The operator command
`--retire` moves it aside and records that in a marker; the retired task id is then refused.

**The operator clear ([V2.93] Q1, [V2.98] D).** `--clear` appends a closed finding about one
unsettled record as an `operator` event, under the lock (refused while the run's process holds
it), with the OS user name and the time. A finding sets the record's part of its key's state
and is never evidence for a subgoal.

**Recorded limits of the same user's own machine ([V2.192]).** LS-03: a ledger holding an
unsettled send that anything other than Steer deletes or moves is not noticed; the scan reads
what is present. #572: `_check_root` judges the root's spelling only, so a local path that is,
or passes through, a symbolic link or junction to a network share is not refused as remote;
making one needs the same user's own hand on the profile folder, the case LS-03 accepts.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import contextlib
import errno
import getpass
import hashlib
import hmac
import json
import os
import re
import stat
import sys
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from functools import partial
from pathlib import Path, PurePath
from typing import Any, Final, Literal, get_args

from steerai.errors import ErrorCode, SteerError
from steerai.loop2.claims import Phase
from steerai.loop2.decision import ActionDoc, Verb
from steerai.loop2.record import (
    CAUTION_ONLY,
    DONE,
    FINDINGS,
    KEY_DONE,
    KEY_RELEASED,
    KINDS,
    OUTCOMES,
    RELEASED,
    UNLISTED,
    Finding,
    KeyState,
    Kind,
    StartRefusal,
    V2Record,
    closed_role,
    commits_by_key,
    done_kind,
    finding_outcome,
    key_for,
    key_state,
    kind_admission,
    on_kill,
    open_record,
    record_unsettled,
    start_refusal,
    void_token,
)
from steerai.orchestrator.contracts import GateDecision, Risk
from steerai.orchestrator.ledger import DEFAULT_MAX_RECORD_BYTES, Admission
from steerai.platform import dpapi
from steerai.world.elements import Element
from steerai.world.model import Snapshot, snapshot_from_json, snapshot_to_json

if sys.platform == "win32":
    import msvcrt

    def _lock(fd: int) -> None:
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

    def _unlock(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)

    _BINARY: Final = os.O_BINARY
else:
    import fcntl

    def _lock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)

    _BINARY: Final = 0

FORMAT: Final = 1
_ENTROPY: Final = b"steer-ledger-v2"
_SHA256: Final = re.compile("[0-9a-f]{64}")
_STEM: Final = re.compile("[0-9a-f]{16}")
_PLAIN: Final = re.compile(r"[^\\/:*?\"<>|]+\.v2wal")
"""LS-07: a plain file name with the ledger extension: no directory, drive or wildcard."""
_VERBS: Final = frozenset(get_args(Verb))
_CONTENT: Final = b"steer-v2-content\x00"
ROOT_LOCK: Final = "root.v2rootlock"
"""X15: the lock file over the whole root; not a `.v2wal`, so no listing reads it."""
ROOT_WAIT_S: Final = 2.0
"""X15: how long a start waits for another start's scan; provisional, unmeasured."""
ROOT_POLL_S: Final = 0.01
RETIRED_DIR: Final = "retired"
"""[V2.222] P12, [V2.236]: settled ledgers move here, same name; the scan reads the top level."""
SCAN_BUDGET_BYTES: Final[int | None] = None
"""[V2.236] (3), [V2.238] (3): the most bytes of ledger files a start scans, summed by `stat`
before any file is decrypted (the top level, plus the task's own retired file it would move
back); when the sum is greater than it, the start refuses `ledger_scan_over_budget`. None or a
positive integer. None is no limit (today's behaviour), a pre-session value: the owner session
sets it from P12 (#616, `session_set.SESSION_SET`)."""
CONTENDED: Final = (
    frozenset({errno.EACCES})
    if sys.platform == "win32"
    else frozenset({errno.EWOULDBLOCK, errno.EAGAIN})
)
"""LS-09: the errnos of a lock held by another handle; any other is not waited on."""
DRIVE_REMOTE: Final = 4
"""`GetDriveTypeW`: "The drive is a remote (network) drive" (learn.microsoft.com, fileapi
GetDriveTypeW)."""
EXIT_UNREADABLE: Final = 3
"""`--list-unsettled`: a file could not be read (torn, malformed, another task's)."""
EXIT_REFUSED: Final = 4
"""`--retire`: refused (no such ledger, a readable one, or held by a runner)."""

WalToken = Literal[
    "wal_unavailable",
    "ledger_locked",
    "ledger_unreadable",
    "record_too_large",
    "record_unknown",
    "record_refused",
    "decision_refused",
    "ledger_retired",
    "ledger_readable",
    "ledger_absent",
    "wrong_thread",
    "ledger_root_busy",
    "ledger_root_lock_unusable",
    "ledger_root_remote",
    "ledger_scan_over_budget",
    "ledger_retired_unusable",
]

EndResult = Literal["retired", "not_settled", "not_clean", "has_finding", "rename_failed"]
"""[V2.238] (2): what the task's end did with its file; a value the trace counts, never a run
failure. Every one but `retired` leaves the file at the top level."""

_FIELDS: Final[dict[str, frozenset[str]]] = {
    "head": frozenset({"v", "e", "task", "secret"}),
    "write": frozenset(
        {"v", "e", "seq", "key", "subgoal", "decision", "verb", "role", "before", "kind", "digest"}
    ),
    "acting": frozenset({"v", "e", "seq"}),
    "void": frozenset({"v", "e", "seq"}),
    "outcome": frozenset({"v", "e", "seq", "outcome"}),
    "operator": frozenset({"v", "e", "seq", "finding", "who", "when"}),
}
"""Every event's exact fields: anything more or less is a malformed line."""


class WalError(SteerError):
    """The v2 ledger could not record or read: no R2/R3 action may run (5.11 [v0.8])."""

    def __init__(self, token: WalToken, detail: str) -> None:
        super().__init__(ErrorCode.GATE_BLOCKED, f"{token}: {detail}")
        self.token: WalToken = token


@dataclass(frozen=True)
class Codec:
    """How a line is sealed before it touches disk; DPAPI unless a test passes its own."""

    protect: Callable[[bytes], bytes]
    unprotect: Callable[[bytes], bytes]


DPAPI: Final = Codec(
    protect=partial(dpapi.protect, entropy=_ENTROPY),
    unprotect=partial(dpapi.unprotect, entropy=_ENTROPY),
)


@dataclass(frozen=True)
class UnsettledRow:
    """One unsettled record for the operator: closed facts and ids only, never a name or text.
    `ledger` is the file's digest name, the handle `--retire` takes."""

    ledger: str
    seq: int
    subgoal: str
    verb: str
    role: str
    phase: Phase
    outcome: str | None


@dataclass(frozen=True)
class FindingRow:
    """One operator finding standing on a record, for the counts ([V2.98] D): a breach of the
    hard bar (`sent_more_than_once`) and an accepted unknown are counted apart."""

    ledger: str
    seq: int
    finding: str
    when: str
    breach: bool
    accepted: bool


@dataclass
class _Entry:
    record: V2Record
    outcome: str | None = None
    issued: list[V2Record] = field(default_factory=list)
    """Every record object this ledger handed out for the entry: any of them names it."""
    finding: str | None = None
    finding_when: str | None = None

    @property
    def effective(self) -> str | None:
        return finding_outcome(self.finding, self.outcome)


def _task_digest(task_id: str) -> str:
    return hashlib.sha256(task_id.encode()).hexdigest()


def _stem(task_id: str) -> str:
    return _task_digest(task_id)[:16]


def ledger_path(root: Path, task_id: str) -> Path:
    """The task's v2 file under `root`; its name is a digest, never the task id."""
    return root / f"{_stem(task_id)}.v2wal"


def _lock_path(root: Path, stem: str) -> Path:
    return root / f"{stem}.v2lock"


def _damaged_marker_path(root: Path, stem: str) -> Path:
    """The operator's marker for a damaged ledger moved aside ([V2.93] Q5): the task is refused.
    Not the `retired/` folder of settled ledgers, whose task may start again (RT-14)."""
    return root / f"{stem}.v2retired"


def retired_path(root: Path, task_id: str) -> Path:
    """[V2.236]: where the task's settled ledger lies once retired: `retired/`, the same name."""
    return root / RETIRED_DIR / ledger_path(root, task_id).name


_REPARSE: Final = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)


def _retired_dir(root: Path) -> Path | None:
    """[V2.238] (5): `<root>/retired` when it is a real directory inside the root, None when
    absent; `ledger_retired_unusable` when it is anything else (a file, a symbolic link, a
    junction or any reparse point, a dangling link), so a link back to the root never reads as
    the task's file in both places. `os.lstat` does not follow a reparse point that names
    another path, junctions included (docs.python.org/3.12/library/os.html#os.lstat, changed in
    3.8), and `st_file_attributes` carries `FILE_ATTRIBUTE_REPARSE_POINT` on Windows
    (docs.python.org/3.12/library/stat.html). An OS error other than absence propagates."""
    folder = root / RETIRED_DIR
    try:
        found = os.lstat(folder)
    except FileNotFoundError:
        return None
    reparse = getattr(found, "st_file_attributes", 0) & _REPARSE
    real = stat.S_ISDIR(found.st_mode) and not stat.S_ISLNK(found.st_mode) and not reparse
    if not real or folder.resolve(strict=True).parent != root.resolve(strict=True):
        raise WalError("ledger_retired_unusable", "the retired folder is not a plain folder")
    return folder


# ---- the rules every event obeys, live and on replay -------------------------------------------


def _unfound(entry: _Entry) -> None:
    if entry.finding is not None:
        raise ValueError("an operator finding stands on the record: it takes no more writes")


def _acting(entry: _Entry) -> None:
    _unfound(entry)
    if entry.record.phase != "written" or entry.outcome is not None:
        raise ValueError("a record is marked acting only from written, with no outcome")
    entry.record = replace(entry.record, phase="acting")


def _void(entry: _Entry) -> None:
    _unfound(entry)
    if entry.outcome is not None:
        raise ValueError("a record is closed once: a closed record is never voided")
    entry.outcome = void_token(entry.record)


def _outcome(entry: _Entry, outcome: str) -> None:
    if outcome not in OUTCOMES:
        raise ValueError("the outcome is not in the closed set")
    _unfound(entry)
    if entry.outcome is not None:
        raise ValueError("a record is closed once")
    if entry.record.phase != "acting":
        raise ValueError("an outcome needs the record acting: the dispatch was not called")
    if outcome in CAUTION_ONLY and entry.record.kind == "commit":
        raise ValueError("a declared commit is never released by what was observed")
    entry.outcome = outcome
    entry.record = replace(entry.record, phase="verified")


def _operator(entry: _Entry, finding: str, when: str) -> None:
    if finding not in FINDINGS:
        raise ValueError("the finding is not in the closed set")
    if entry.finding not in {None, "cannot_tell"}:
        raise ValueError("a finding stands on the record; only cannot_tell takes another")
    if entry.outcome in RELEASED or entry.outcome in DONE:
        raise ValueError("a settled record takes no finding")
    entry.finding, entry.finding_when = finding, when


@dataclass
class _State:
    secret: bytes
    entries: list[_Entry] = field(default_factory=list)

    def copy(self) -> _State:
        """The trial a live write runs `_apply` on; `issued` is shared, appended on success."""
        return _State(
            self.secret,
            [
                _Entry(e.record, e.outcome, e.issued, e.finding, e.finding_when)
                for e in self.entries
            ],
        )

    def outcomes(self, key: str, kind: Kind) -> list[str | None]:
        """[V2.167]: the outcomes of the records of one kind on `key`."""
        return [
            e.effective
            for e in self.entries
            if e.record.action_key == key and e.record.kind == kind
        ]

    def key_state(self, key: str) -> KeyState:
        """The commit-kind records' state on `key` ([V2.167] (b): a send reads its own kind)."""
        return key_state(self.outcomes(key, "commit"))

    def unsettled(self, entry: _Entry) -> bool:
        records = [(e.record, e.effective) for e in self.entries]
        return record_unsettled(entry.record, entry.effective, commits_by_key(records))

    def refusal(self) -> StartRefusal | None:
        return start_refusal([(e.record, e.effective) for e in self.entries])

    def settled(self) -> bool:
        """[V2.236] (1), for retirement only: EVERY record's own effective outcome (its
        finding applied; `cannot_tell` keeps its own) is done or released. An open record is
        not settled, and the key's done-wins roll-up of the start scan never applies: a later
        done record does not hide an earlier `unknown` or `delivery_uncertain` one."""
        return all(e.effective in KEY_DONE | KEY_RELEASED for e in self.entries)

    def has_finding(self) -> bool:
        """[V2.238] (1): an operator finding stands on some record; such a file is never
        retired, so the findings stay where they are counted."""
        return any(e.finding is not None for e in self.entries)


def _seq(event: dict[str, Any], state: _State) -> _Entry:
    seq = event["seq"]
    if type(seq) is not int or not 0 <= seq < len(state.entries):
        raise ValueError("an event names no record")
    return state.entries[seq]


def _text(value: object, *, limit: int = 128) -> str:
    if not isinstance(value, str) or not value or len(value) > limit:
        raise ValueError("a field is not a short text")
    return value


def _written(event: dict[str, Any], state: _State, before: Snapshot | None) -> V2Record:
    if type(event["seq"]) is not int or event["seq"] != len(state.entries):
        raise ValueError("records are numbered in order")
    if any(e.outcome is None and e.finding is None for e in state.entries):
        raise ValueError("a record is in flight: one at a time per task")
    key, verb, kind = _text(event["key"]), _text(event["verb"]), event["kind"]
    if not _SHA256.fullmatch(key) or verb not in _VERBS or kind not in KINDS:
        raise ValueError("a record's key, verb or kind is malformed")
    role = _text(event["role"])
    if not closed_role(role):  # [V2.209] (1): never held; the live write refused it earlier
        role = UNLISTED
    digest = event["digest"]
    if digest is not None and not _SHA256.fullmatch(_text(digest)):
        raise ValueError("a record's content digest is malformed")
    return V2Record(
        action_key=key,
        subgoal=_text(event["subgoal"]),
        decision_id=_text(event["decision"]),
        verb=verb,
        role=role,
        phase="written",
        before=before if before is not None else snapshot_from_json(json.dumps(event["before"])),
        kind=kind,
        digest=digest,
    )


def _apply(event: dict[str, Any], state: _State, *, before: Snapshot | None = None) -> None:
    """One event against `state`, live and on replay alike; ValueError when the rules refuse
    it. `before` spares the live write a parse of the snapshot it already holds."""
    kind = event["e"]
    if kind == "write":
        state.entries.append(_Entry(record=_written(event, state, before)))
    elif kind == "acting":
        _acting(_seq(event, state))
    elif kind == "void":
        _void(_seq(event, state))
    elif kind == "outcome":
        _outcome(_seq(event, state), _text(event["outcome"]))
    elif kind == "operator":
        _text(event["who"])
        _operator(_seq(event, state), _text(event["finding"]), _text(event["when"]))
    else:
        raise ValueError("an event of an unknown kind")


def _decode(line: bytes, codec: Codec) -> dict[str, Any]:
    payload = json.loads(codec.unprotect(base64.b64decode(line, validate=True)))
    if not isinstance(payload, dict) or payload.get("v") != FORMAT:
        raise ValueError("a line is not an event of this format")
    if set(payload) != _FIELDS.get(str(payload.get("e")), frozenset()):
        raise ValueError("an event's fields are not its kind's")
    return payload


def _replay(path: Path, codec: Codec, *, task_id: str | None) -> _State:
    """The file's state, every line checked; anything torn or malformed raises
    `ledger_unreadable`, never skipped. With no task id (another task's file, read for the scan
    or the operator), the head must match the file's digest name."""
    try:
        data = path.read_bytes()
        if not data.endswith(b"\n"):
            raise ValueError("the file is empty or its last line is torn")
        lines = data[:-1].split(b"\n")
        head = _decode(lines[0], codec)
        task = _text(head["task"])
        owner = _task_digest(task_id) == task if task_id is not None else task[:16] == path.stem
        if head["e"] != "head" or not _SHA256.fullmatch(task) or not owner:
            raise ValueError("the file is not this task's")
        secret = bytes.fromhex(_text(head["secret"]))
        if len(secret) != 32:
            raise ValueError("the key secret is malformed")
        state = _State(secret=secret)
        for line in lines[1:]:
            _apply(_decode(line, codec), state)
    except (OSError, ValueError, KeyError, TypeError, binascii.Error) as exc:
        raise WalError("ledger_unreadable", f"the v2 ledger fails closed: {exc}") from exc
    return state


def _line(event: dict[str, Any], codec: Codec) -> bytes:
    payload = json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode()
    return base64.b64encode(codec.protect(payload)) + b"\n"


# ---- the ledger --------------------------------------------------------------------------------


class V2Ledger:
    """One task's v2 records, held under its lock; build it with `start`."""

    def __init__(  # noqa: PLR0913 - the open handles and the replayed state, from `start`
        self,
        path: Path,
        *,
        fd: int,
        lock_fd: int,
        state: _State,
        codec: Codec,
        max_record_bytes: int,
        root_fd: int | None = None,
        task_id: str | None = None,
    ) -> None:
        self.path = path
        self._task_id = task_id
        """`end` replays the file against this task's digest (None: its digest name)."""
        self._fd: int | None = fd
        self._lock_fd: int | None = lock_fd
        self._root_fd: int | None = root_fd
        """[V2.191] (4): the root lock, held from the start until `close`."""
        self._state = state
        self._codec = codec
        self._max_record_bytes = max_record_bytes
        self._broken = False
        self._thread = threading.get_ident()
        """[V2.92] W4: only the loop thread writes; it is the one that started the ledger."""

    # ---- keys and admission ----------------------------------------------------------------

    def key_for(self, action: ActionDoc, element: Element, *, text: str | None) -> str:
        """`record.key_for` under this task's secret; ValueError on an unkeyable action."""
        return key_for(self._state.secret, action, element, text=text)

    def admit(self, key: str, risk: Risk, *, kind: Kind) -> Admission:
        """`record.kind_admission` over this task's records on `key`, split by kind ([V2.167]);
        `kind` is the acting record's kind, required ([V2.168] (6) CB-08)."""
        commits = self._state.outcomes(key, "commit")
        cautions = self._state.outcomes(key, "caution")
        return kind_admission(risk, kind, commits=commits, cautions=cautions)

    def refusal(self) -> StartRefusal | None:
        """The unsettled record that would refuse the next start, if any."""
        return self._state.refusal()

    def done_kind(
        self, key: str, *, content: str | None
    ) -> tuple[str, Literal["model_fault", "limit"]]:
        """[V2.92] W16, [V2.93] Q6: a done key asked again, split by the content digest: the
        same as a done record's is `done_already` (model fault), another is a limit, no
        strike. ValueError when the key is not done. Packet 4c.4d O14: the same content is
        judged over the key's send (commit-kind) records only, a caution record sharing the key
        never counts; by each record's STORED outcome, not the effective one an operator
        finding gives (`record.finding_outcome`): a key done by a finding alone is never
        `done_already`."""
        if self._state.key_state(key) != "done":
            raise ValueError("the key is not done")
        digest = self._digest(content)
        same = any(
            e.record.digest == digest
            for e in self._state.entries
            if e.record.action_key == key and e.record.kind == "commit" and e.outcome in DONE
        )
        return done_kind(same_digest=same)

    def _digest(self, content: str | None) -> str | None:
        if content is None:
            return None
        return hmac.new(self._state.secret, _CONTENT + content.encode(), "sha256").hexdigest()

    # ---- write-ahead -------------------------------------------------------------------------

    def write_ahead(  # noqa: PLR0913 - the record's facts, keyword-only
        self,
        *,
        action_key: str,
        subgoal: str,
        verb: str,
        role: str,
        before: Snapshot,
        decision: GateDecision,
        kind: Kind,
        content: str | None,
    ) -> V2Record:
        """§3.4 step 10: consume `decision` and put the record on disk before returning.
        `content` is what the action carries (the pending text a commit submits): only its
        keyed digest is kept. A failure raises `WalError` and the caller dispatches nothing;
        a record refused by the rules leaves the decision unconsumed."""
        self._writable()
        if not closed_role(role):  # [V2.209] (1): before the trial; the text is never quoted
            raise WalError("record_refused", "a record's role is not a control type")
        event: dict[str, Any] = {
            "v": FORMAT,
            "e": "write",
            "seq": len(self._state.entries),
            "key": action_key,
            "subgoal": subgoal,
            "decision": decision.decision_id,
            "verb": verb,
            "role": role,
            "before": json.loads(snapshot_to_json(before)),
            "kind": kind,
            "digest": self._digest(content),
        }
        size = len(json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode())
        if size > self._max_record_bytes:
            raise WalError("record_too_large", "the before snapshot is over the record cap")
        trial = self._trial(event, before=before)
        try:
            record = open_record(
                action_key=action_key,
                subgoal=subgoal,
                verb=verb,
                role=role,
                before=before,
                decision=decision,
                kind=kind,
                digest=event["digest"],
            )
        except ValueError as exc:
            raise WalError("decision_refused", str(exc)) from exc
        self._append(event)
        trial.entries[-1] = _Entry(record=record, issued=[record])
        self._state = trial
        return record

    def mark_acting(self, record: V2Record) -> V2Record:
        """Written durably just before the dispatch is called: from here on, only an in-process
        check on the no-dispatch branch proves the dispatch did not run."""
        return self._step(record, {"e": "acting"})

    def void(self, record: V2Record) -> V2Record:
        """[V2.90] (3), [V2.92] W5, [V2.93] Q7: the dispatch was never called (a check before
        or after `acting` failed, or the kill was handled first): close the record
        `not_delivered`. Call it only on that branch, in-process. The decision stays
        consumed."""
        return self._step(record, {"e": "void"})

    def close_record(self, record: V2Record, outcome: str) -> V2Record:
        """§3.4 step 11: the one outcome of an acting record ([V2.92] W3: closed once)."""
        return self._step(record, {"e": "outcome", "outcome": outcome})

    def settle_on_kill(self) -> int:
        """[V2.93] Q1, [V2.92] W4: the kill handled on the loop thread (any other thread is
        refused, `wrong_thread`, before anything is written). A `written` record never reached
        the dispatch call: voided. An `acting` one may have: `unknown`. How many."""
        self._writable()
        open_records = [e.record for e in self._state.entries if e.outcome is None]
        for record in open_records:
            if on_kill(record) == "not_delivered":
                self.void(record)
            else:
                self.close_record(record, on_kill(record))
        return len(open_records)

    def _trial(self, event: dict[str, Any], *, before: Snapshot | None = None) -> _State:
        trial = self._state.copy()
        try:
            _apply(event, trial, before=before)
        except ValueError as exc:
            raise WalError("record_refused", str(exc)) from exc
        return trial

    def _step(self, record: V2Record, fields: dict[str, Any]) -> V2Record:
        self._writable()
        seq = self._find(record)
        event = {"v": FORMAT, **fields, "seq": seq}
        trial = self._trial(event)
        self._append(event)
        self._state = trial
        entry = trial.entries[seq]
        entry.issued.append(entry.record)
        return entry.record

    def record_for(self, decision_id: str) -> V2Record:
        """The current record written under `decision_id` (a yes is consumed by exactly one
        record), for a port keyed by decision; `record_unknown` when none was."""
        for entry in self._state.entries:
            if entry.record.decision_id == decision_id:
                return entry.record
        raise WalError("record_unknown", "no record was written under that decision")

    def _find(self, record: V2Record) -> int:
        for seq, entry in enumerate(self._state.entries):
            if entry.record is record or any(r is record for r in entry.issued):
                return seq
        raise WalError("record_unknown", "the record was not written by this ledger")

    # ---- the file ----------------------------------------------------------------------------

    def _same_thread(self) -> None:
        if threading.get_ident() != self._thread:
            raise WalError("wrong_thread", "only the loop thread writes the v2 ledger")

    def _writable(self) -> None:
        self._same_thread()
        if self._fd is None or self._broken:
            raise WalError("wal_unavailable", "the v2 ledger is closed or broken")

    def _append(self, event: dict[str, Any]) -> None:
        if self._fd is None:  # `_writable` ran first; kept for the type checker
            raise WalError("wal_unavailable", "the v2 ledger is closed")
        try:
            _write_all(self._fd, _line(event, self._codec))
        except OSError as exc:
            self._broken = True  # a tail may be torn: the next start reads it and refuses
            raise WalError("wal_unavailable", f"not durable: {type(exc).__name__}") from exc

    def close(self) -> None:
        """Release the file, the task lock and then the root lock. Open records stay open on
        disk, so the next start refuses. Never raises: closing a handle releases its lock
        anyway."""
        fd, self._fd = self._fd, None
        lock_fd, self._lock_fd = self._lock_fd, None
        root_fd, self._root_fd = self._root_fd, None
        if fd is not None:
            with contextlib.suppress(OSError):  # an already-closed handle: nothing to release
                os.close(fd)
        _release_both(lock_fd, root_fd)

    def end(self) -> EndResult:
        """[V2.236] (4), [V2.238] (2), the task's end, in this fixed order: the thread check
        (a wrong thread is `wrong_thread` before anything is fsynced, closed or moved, both
        locks still held), fsync, close the data handle, judge from a fresh replay of the file
        on disk, rename it into `retired/`, THEN release the task lock and the root lock.
        Returns `retired`; `not_clean` (the file does not replay), `not_settled` ([V2.236] (1)),
        `has_finding` ([V2.238] (1)) or `rename_failed` (the folder is unusable, the task's
        retired name is taken, or the rename failed: a reader holding the file): the file
        stays at the top level, where the next start reads it, and nothing retries. A crash
        before the rename leaves a settled file at the top level (scanned, no refusal); after
        it, the file lies retired and the OS releases a dead holder's locks. Raises only
        `wrong_thread`, and `wal_unavailable` when the ledger is already closed or the fsync or
        the close fails (the locks are released, the file stays put). Called by tests only
        until G2 (#616)."""
        self._same_thread()
        if self._fd is None or self._lock_fd is None or self._root_fd is None:
            raise WalError("wal_unavailable", "the v2 ledger is closed or holds no root lock")
        fd: int | None = None
        lock_fd: int | None = None
        root_fd: int | None = None
        try:  # RT-13: each handle is taken inside the try, so `finally` gives back what it holds
            fd, self._fd = self._fd, None
            lock_fd, self._lock_fd = self._lock_fd, None
            root_fd, self._root_fd = self._root_fd, None
            try:
                os.fsync(fd)
            finally:
                closing, fd = fd, None
                os.close(closing)
        except OSError as exc:
            raise WalError("wal_unavailable", f"not durable: {type(exc).__name__}") from None
        else:
            return self._judge_and_move()
        finally:
            if fd is not None:
                with contextlib.suppress(OSError):  # interrupted before the close: give it back
                    os.close(fd)
            _release_both(lock_fd, root_fd)

    def _judge_and_move(self) -> EndResult:
        try:
            state = _replay(self.path, self._codec, task_id=self._task_id)
        except WalError:  # the answer sought: not clean, so it stays and the next start refuses
            return "not_clean"
        if not state.settled():
            return "not_settled"
        if state.has_finding():
            return "has_finding"
        root = self.path.parent
        target = root / RETIRED_DIR / self.path.name
        try:
            if _retired_dir(root) is None:
                target.parent.mkdir()
            if target.exists():  # [V2.236] (2): never a second copy
                return "rename_failed"
            self.path.rename(target)
        except (OSError, WalError):  # an unusable folder or a held file: it stays, scanned
            return "rename_failed"
        return "retired"

    def __enter__(self) -> V2Ledger:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


def _release_both(lock_fd: int | None, root_fd: int | None) -> None:
    """The task lock, then the root lock, each released even when the other's release raises
    (an interrupt: `_release` suppresses OSError); the first error is the one re-raised."""
    first: BaseException | None = None
    for fd in (lock_fd, root_fd):
        if fd is None:
            continue
        try:
            _release(fd)
        except BaseException as exc:  # noqa: BLE001 - kept and re-raised once both ran
            first = first if first is not None else exc
    if first is not None:
        raise first


def _release(lock_fd: int) -> None:
    with contextlib.suppress(OSError):  # the close below releases the lock too (LockFileEx)
        _unlock(lock_fd)
    with contextlib.suppress(OSError):  # an already-closed handle: nothing to release
        os.close(lock_fd)


def _take_lock(root: Path, stem: str) -> int:
    try:
        lock_fd = os.open(_lock_path(root, stem), os.O_RDWR | os.O_CREAT | _BINARY)
    except OSError as exc:
        raise WalError("wal_unavailable", f"no lock file: {type(exc).__name__}") from None
    try:
        _lock(lock_fd)
    except OSError as exc:
        os.close(lock_fd)
        if exc.errno in CONTENDED:
            raise WalError("ledger_locked", "another runner holds this task") from None
        raise WalError("wal_unavailable", f"the task lock failed: {type(exc).__name__}") from None
    return lock_fd


def _take_root_lock(root: Path, wait_s: float) -> int:
    """X15: the root's own lock file, locked exclusively, tried without blocking every
    `ROOT_POLL_S` until `wait_s` has passed, then `ledger_root_busy`: never an unbounded wait.
    Only a contention errno is waited on (LS-09); a file that cannot be opened is
    `ledger_root_lock_unusable` (LS-08)."""
    try:
        fd = os.open(root / ROOT_LOCK, os.O_RDWR | os.O_CREAT | _BINARY)
    except OSError as exc:
        detail = f"no root lock file: {type(exc).__name__}"
        raise WalError("ledger_root_lock_unusable", detail) from None
    deadline = time.monotonic() + wait_s
    while True:
        try:
            _lock(fd)
        except OSError as exc:
            contended = exc.errno in CONTENDED
            if not contended or time.monotonic() >= deadline:
                os.close(fd)
                if not contended:
                    detail = f"the root lock failed: {type(exc).__name__}"
                    raise WalError("wal_unavailable", detail) from None
                raise WalError("ledger_root_busy", "another task holds the ledger root") from None
            time.sleep(ROOT_POLL_S)
        else:
            return fd


def _drive_remote(drive: str) -> bool:
    """A drive letter's volume is a network drive (`GetDriveTypeW`); never off Windows."""
    if sys.platform != "win32":
        return False
    import ctypes  # noqa: PLC0415 - Windows only

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetDriveTypeW.argtypes = (ctypes.c_wchar_p,)
    kernel32.GetDriveTypeW.restype = ctypes.c_uint
    return int(kernel32.GetDriveTypeW(drive + "\\")) == DRIVE_REMOTE


def _check_root(root: PurePath) -> None:
    """LS-15: an absolute local root only. A drive- or root-relative path is
    `wal_unavailable`; a UNC path or a mapped network drive is `ledger_root_remote`."""
    if not root.is_absolute():
        raise WalError("wal_unavailable", "the ledger root is not an absolute path")
    drive = root.drive
    if drive.startswith(("\\\\?\\", "\\\\.\\")):  # an extended-length or device path
        drive = drive[4:]
        if drive.upper().startswith("UNC"):
            raise WalError("ledger_root_remote", "the ledger root is on a network share")
    if drive.startswith(("\\\\", "//")):
        raise WalError("ledger_root_remote", "the ledger root is on a network share")
    if drive and _drive_remote(drive):
        raise WalError("ledger_root_remote", "the ledger root is on a network drive")


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise OSError("a write made no progress")
        view = view[written:]
    os.fsync(fd)


def _create(path: Path, task_id: str, codec: Codec) -> tuple[int, _State]:
    """The file with its head on disk; a crash before the head is a file `start` refuses."""
    state = _State(secret=os.urandom(32))
    try:
        head = _line(
            {"v": FORMAT, "e": "head", "task": _task_digest(task_id), "secret": state.secret.hex()},
            codec,
        )
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_EXCL | _BINARY)
    except OSError as exc:
        raise WalError("wal_unavailable", f"no ledger file: {type(exc).__name__}") from exc
    try:
        _write_all(fd, head)
    except OSError as exc:
        os.close(fd)
        raise WalError("wal_unavailable", f"not durable: {type(exc).__name__}") from exc
    return fd, state


def _others(root: Path, own: Path | None) -> list[Path]:
    return sorted(p for p in root.glob("*.v2wal") if p != own)


def start(  # noqa: PLR0913 - the root, the task and keyword-only seams
    root: Path,
    task_id: str,
    *,
    codec: Codec = DPAPI,
    max_record_bytes: int = DEFAULT_MAX_RECORD_BYTES,
    root_wait_s: float = ROOT_WAIT_S,
    scan_budget_bytes: int | None = SCAN_BUDGET_BYTES,
) -> V2Ledger | StartRefusal:
    """Take the root lock, then the task's lock, and read every v2 file under `root` (its own
    under the task lock): the ledger, or the refusal naming the first unsettled action in any
    of them (Q9, [V2.93] Q4: no resume; the locks are released and nothing is written). The
    ledger holds the root lock until it is closed ([V2.191] (4)): one step 4 task per root.
    Raises `WalError`: `ledger_root_remote`, `ledger_root_lock_unusable`, `ledger_root_busy`
    (the root held past `root_wait_s`), `ledger_locked`, `ledger_retired`,
    `ledger_scan_over_budget` (the summed size is greater than `scan_budget_bytes`),
    `ledger_retired_unusable` (`retired` is not a plain folder in the root),
    `ledger_unreadable` (torn or malformed, any file: fails closed; the task's file both live and
    retired; a retired file that does not read clean, left where it lies) or `wal_unavailable`
    (no absolute local directory, no codec, no durable write, any other OS error). A task whose
    file is retired starts from it, moved back to the top level as the last step before the
    append, after every other ledger was scanned ([V2.236] (2), [V2.238] (4)). `ValueError` when
    `scan_budget_bytes` is neither None nor a positive integer ([V2.238] (3))."""
    _check_budget_value(scan_budget_bytes)
    _check_root(root)
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise WalError("wal_unavailable", f"no ledger directory: {type(exc).__name__}") from None
    root_fd = _take_root_lock(root, root_wait_s)
    try:
        opened = _start_under_root(
            root,
            task_id,
            root_fd=root_fd,
            codec=codec,
            max_record_bytes=max_record_bytes,
            scan_budget_bytes=scan_budget_bytes,
        )
    except BaseException:  # LS-11: any exit with no ledger gives the root back
        _release(root_fd)
        raise
    if isinstance(opened, StartRefusal):
        _release(root_fd)
    return opened


def _start_under_root(  # noqa: PLR0913 - the start's parts, keyword-only
    root: Path,
    task_id: str,
    *,
    root_fd: int,
    codec: Codec,
    max_record_bytes: int,
    scan_budget_bytes: int | None,
) -> V2Ledger | StartRefusal:
    stem = _stem(task_id)
    lock_fd = _take_lock(root, stem)
    try:
        opened = _scan_and_open(
            root,
            task_id,
            lock_fd=lock_fd,
            root_fd=root_fd,
            codec=codec,
            max_record_bytes=max_record_bytes,
            scan_budget_bytes=scan_budget_bytes,
        )
    except OSError as exc:  # [V2.191] (2): closed, its text (which can name a path) dropped
        _release(lock_fd)
        raise WalError("wal_unavailable", f"no ledger file: {type(exc).__name__}") from None
    except BaseException:  # LS-11: any exit with no ledger gives the task lock back
        _release(lock_fd)
        raise
    if isinstance(opened, StartRefusal):
        _release(lock_fd)
    return opened


def _scan_and_open(  # noqa: PLR0913 - the start's parts, keyword-only
    root: Path,
    task_id: str,
    *,
    lock_fd: int,
    root_fd: int,
    codec: Codec,
    max_record_bytes: int,
    scan_budget_bytes: int | None,
) -> V2Ledger | StartRefusal:
    stem = _stem(task_id)
    if _damaged_marker_path(root, stem).exists():  # LS-05: under the task lock
        raise WalError("ledger_retired", "the operator retired this task's ledger")
    path = ledger_path(root, task_id)
    folder = _retired_dir(root)  # [V2.238] (5): before any name inside it is trusted
    retired = retired_path(root, task_id) if folder is not None else None
    if retired is not None and not retired.exists():
        retired = None
    if retired is not None and path.exists():  # [V2.236] (2): one file per task, never two
        raise WalError("ledger_unreadable", "the task's ledger lies both live and retired")
    _check_budget(root, scan_budget_bytes, candidate=retired)
    others = [_replay(p, codec, task_id=None).refusal() for p in _others(root, path)]
    if retired is not None:  # [V2.236] (2): read where it lies; moved back last, if at all
        state: _State | None = _replay(retired, codec, task_id=task_id)
    elif path.exists():
        state = _replay(path, codec, task_id=task_id)
    else:
        state = None
    refusals = ([state.refusal()] if state is not None else []) + others
    refusal = next((r for r in refusals if r is not None), None)
    if refusal is not None:
        return refusal  # [V2.238] (4): a refused start has moved and written nothing
    if retired is not None:
        retired.rename(path)
    if state is not None:
        fd = _open_append(path)
    else:
        fd, state = _create(path, task_id, codec)
    return V2Ledger(
        path,
        fd=fd,
        lock_fd=lock_fd,
        state=state,
        codec=codec,
        max_record_bytes=max_record_bytes,
        root_fd=root_fd,
        task_id=task_id,
    )


def _open_append(path: Path) -> int:
    return os.open(path, os.O_WRONLY | os.O_APPEND | _BINARY)


def _check_budget_value(budget: object) -> None:
    """[V2.238] (3): the budget is None or a positive integer (a bool is not one)."""
    if budget is not None and (type(budget) is not int or budget <= 0):
        raise ValueError("the start-scan budget is None or a positive integer")


def _check_budget(root: Path, budget: int | None, *, candidate: Path | None) -> None:
    """[V2.236] (3), [V2.238] (3): the summed size, by `stat`, of the top-level ledger files and
    of the task's retired file it would move back (`candidate`), before any file is decrypted;
    when it is greater than `budget` the start refuses, never skipping a record. Other files in
    `retired/` are not counted. An OS error propagates (the start maps it to
    `wal_unavailable`)."""
    if budget is None:
        return
    files = [*_others(root, None), *([candidate] if candidate is not None else [])]
    total = sum(p.stat().st_size for p in files)
    if total > budget:
        raise WalError(
            "ledger_scan_over_budget",
            "the ledgers under the root are over the start-scan budget; today "
            "`python -m steerai.loop2.wal` lists them (--list-unsettled, --list-findings), "
            "records a finding (--clear) and moves only a damaged ledger aside (--retire); a "
            "command that retires settled ledgers is issue #621",
        )


def unsettled(
    root: Path, task_id: str | None = None, *, codec: Codec = DPAPI
) -> list[UnsettledRow]:
    """For the operator, read-only: every record not released whose key is unsettled, in the
    task's file, or with no task id in every v2 file under `root`. No lock, no write, nothing
    created; a file that does not decode raises `ledger_unreadable`."""
    files: list[tuple[Path, str | None]]
    if task_id is not None:
        own = ledger_path(root, task_id)
        files = [(own, task_id)] if own.exists() else []
    else:
        files = [(p, None) for p in _others(root, None)] if root.is_dir() else []
    rows: list[UnsettledRow] = []
    for path, owner in files:
        state = _replay(path, codec, task_id=owner)
        rows += [
            UnsettledRow(
                ledger=path.stem,
                seq=seq,
                subgoal=e.record.subgoal,
                verb=e.record.verb,
                role=e.record.role,
                phase=e.record.phase,
                outcome=e.outcome,
            )
            for seq, e in enumerate(state.entries)
            if state.unsettled(e)
        ]
    return rows


@dataclass(frozen=True)
class RecordRow:
    """One record of a retired ledger for an audit: closed facts and ids, never a name or text."""

    seq: int
    subgoal: str
    verb: str
    role: str
    phase: Phase
    outcome: str | None
    finding: str | None


@dataclass(frozen=True)
class RetiredReplay:
    """A retired ledger read back by task id: its digest name and every record in order."""

    ledger: str
    records: tuple[RecordRow, ...]


def replay_retired(root: Path, task_id: str, *, codec: Codec = DPAPI) -> RetiredReplay:
    """[V2.222] P12, [V2.236], for an audit only: it gates no act. A point-in-time read of the
    task's retired ledger, taking no lock, writing and creating nothing, with every check a live
    file gets and the head held to this task's digest. `ledger_absent` when no file lies in
    `retired/` for the task id, or it vanished during the read (a start moved it back,
    [V2.238] (6)); a live file at the top level is not a retired one. `ledger_unreadable` when
    it is torn, malformed, another task's or sealed by another codec."""
    path = retired_path(root, task_id)
    if not path.is_file():
        raise WalError("ledger_absent", "no retired v2 ledger for that task")
    try:
        state = _replay(path, codec, task_id=task_id)
    except WalError as exc:
        if isinstance(exc.__cause__, FileNotFoundError):
            raise WalError("ledger_absent", "the retired v2 ledger is gone") from None
        raise
    rows = tuple(
        RecordRow(
            seq=seq,
            subgoal=e.record.subgoal,
            verb=e.record.verb,
            role=e.record.role,
            phase=e.record.phase,
            outcome=e.outcome,
            finding=e.finding,
        )
        for seq, e in enumerate(state.entries)
    )
    return RetiredReplay(ledger=path.stem, records=rows)


def _readable(path: Path, codec: Codec) -> bool:
    try:
        _replay(path, codec, task_id=None)
    except WalError:  # the answer sought: the file is damaged
        return False
    return True


def _ledger_file(root: Path, ledger: str) -> Path:
    """LS-07: the file an operator command names: a ledger's 16-hex digest name, or any plain
    `*.v2wal` file name directly in the root (a stray file refuses every start until it is
    retired); anything else is `ledger_absent`."""
    if _STEM.fullmatch(ledger):
        return root / f"{ledger}.v2wal"
    if _PLAIN.fullmatch(ledger) and not ledger.startswith("."):
        return root / ledger
    raise WalError("ledger_absent", "a ledger is named by its digest or its plain file name")


def retire(
    root: Path, ledger: str, *, codec: Codec = DPAPI, root_wait_s: float = ROOT_WAIT_S
) -> Path:
    """[V2.93] Q5, the operator command: move a damaged ledger (`ledger`, its digest name or
    plain file name) aside and record that in a marker beside it, written first, so its task
    id is refused from then on and the scan no longer reads it. A readable ledger is refused:
    an unknown is cleared only by a command that records what the operator found (Q1). Under
    the root lock (LS-10) and the file's own lock. Returns the new path."""
    path = _ledger_file(root, ledger)
    if not path.is_file():
        raise WalError("ledger_absent", "no v2 ledger of that name under the root")
    stem = path.stem
    root_fd = _take_root_lock(root, root_wait_s)
    try:
        lock_fd = _take_lock(root, stem)
        try:
            if _readable(path, codec):
                raise WalError("ledger_readable", "only a damaged ledger is retired")
            stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
            moved = root / f"{stem}.retired-{stamp}.v2old"
            marker = {"v": FORMAT, "ledger": stem, "moved_to": moved.name, "retired_at": stamp}
            try:
                fd = os.open(
                    _damaged_marker_path(root, stem),
                    os.O_WRONLY | os.O_CREAT | os.O_TRUNC | _BINARY,
                )
                try:
                    _write_all(fd, (json.dumps(marker) + "\n").encode())
                finally:
                    os.close(fd)
                path.replace(moved)
            except OSError as exc:
                raise WalError("wal_unavailable", f"not retired: {type(exc).__name__}") from exc
        finally:
            _release(lock_fd)
    finally:
        _release(root_fd)
    return moved


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _os_user() -> str:
    try:
        return getpass.getuser()
    except (OSError, KeyError, ImportError) as exc:  # no user name from the environment
        raise WalError("wal_unavailable", "no OS user name to record") from exc


def clear(  # noqa: PLR0913 - the finding's facts, keyword-only past the record
    root: Path,
    ledger: str,
    seq: int,
    finding: Finding,
    *,
    codec: Codec = DPAPI,
    who: str | None = None,
    root_wait_s: float = ROOT_WAIT_S,
) -> None:
    """[V2.93] Q1, [V2.98] D, the operator command: append `finding` about record `seq` of the
    ledger named `ledger` (its digest name), durably, under the root lock (LS-10: refused
    `ledger_root_busy` while a step 4 task holds the root) and its own lock, `record_refused`
    by the same rules replay runs. Records the OS user name (`who` overrides it) and the
    time, nothing else."""
    if not _STEM.fullmatch(ledger):
        raise WalError("ledger_absent", "a ledger is named by its 16-hex digest name")
    path = root / f"{ledger}.v2wal"
    if not path.exists():
        raise WalError("ledger_absent", "no v2 ledger of that name under the root")
    root_fd = _take_root_lock(root, root_wait_s)
    try:
        _clear_under_root(root, ledger, path, seq, finding, codec=codec, who=who)
    finally:
        _release(root_fd)


def _clear_under_root(  # noqa: PLR0913 - the finding's facts, keyword-only past the record
    root: Path,
    ledger: str,
    path: Path,
    seq: int,
    finding: Finding,
    *,
    codec: Codec,
    who: str | None,
) -> None:
    lock_fd = _take_lock(root, ledger)
    try:
        state = _replay(path, codec, task_id=None)
        event = {
            "v": FORMAT,
            "e": "operator",
            "seq": seq,
            "finding": finding,
            "who": who if who is not None else _os_user(),
            "when": _now(),
        }
        try:
            _apply(event, state)
        except (ValueError, KeyError, TypeError) as exc:
            raise WalError("record_refused", str(exc)) from exc
        try:
            fd = os.open(path, os.O_WRONLY | os.O_APPEND | _BINARY)
            try:
                _write_all(fd, _line(event, codec))
            finally:
                os.close(fd)
        except OSError as exc:
            raise WalError("wal_unavailable", f"not durable: {type(exc).__name__}") from exc
    finally:
        _release(lock_fd)


def findings(root: Path, *, codec: Codec = DPAPI) -> list[FindingRow]:
    """Every finding standing on a record under `root`, read-only, for the counts."""
    rows: list[FindingRow] = []
    for path in _others(root, None) if root.is_dir() else []:
        state = _replay(path, codec, task_id=None)
        rows += [
            FindingRow(
                ledger=path.stem,
                seq=seq,
                finding=e.finding,
                when=e.finding_when or "",
                breach=e.finding == "sent_more_than_once",
                accepted=e.finding == "accepted_unknown",
            )
            for seq, e in enumerate(state.entries)
            if e.finding is not None
        ]
    return rows


def _refused(exc: WalError, code: int) -> int:
    sys.stderr.write(json.dumps({"error": exc.token}) + "\n")
    return code


def _lines(rows: Sequence[object]) -> int:
    for row in rows:
        sys.stdout.write(json.dumps(row.__dict__) + "\n")
    return 0


def main(argv: Sequence[str], *, codec: Codec = DPAPI) -> int:
    """`python -m steerai.loop2.wal --ledger-dir DIR` and one command:
    `--list-unsettled [--task-id ID]` and `--list-findings`: one JSON line per row on stdout,
    exit 0, or `EXIT_UNREADABLE` with the token on stderr. `--retire LEDGER` (a damaged ledger
    moved aside) and `--clear LEDGER --seq N --finding F` (an operator finding): exit 0 with a
    JSON line, or `EXIT_REFUSED` with the token on stderr."""
    parser = argparse.ArgumentParser(
        prog="python -m steerai.loop2.wal",
        epilog=(
            "The ledger directory and its retired/ folder are one ledger: do not clean either. "
            "Deleting any ledger file, at the top level or in retired/, discards the proof that "
            "an act was sent, and reusing a task id with the run's --task-id after such a "
            "deletion can repeat a send."
        ),
    )
    command = parser.add_mutually_exclusive_group(required=True)
    command.add_argument("--list-unsettled", action="store_true")
    command.add_argument("--list-findings", action="store_true")
    command.add_argument("--retire", metavar="LEDGER")
    command.add_argument("--clear", metavar="LEDGER")
    parser.add_argument("--ledger-dir", type=Path, required=True)
    parser.add_argument("--task-id")
    parser.add_argument("--seq", type=int)
    parser.add_argument("--finding", choices=sorted(FINDINGS))
    args = parser.parse_args(list(argv))
    if args.clear is not None and (args.seq is None or args.finding is None):
        parser.error("--clear needs --seq and --finding")
    try:
        if args.retire is not None:
            moved = retire(args.ledger_dir, args.retire, codec=codec)
            out: dict[str, object] = {"moved_to": moved.name}
        elif args.clear is not None:
            clear(args.ledger_dir, args.clear, args.seq, args.finding, codec=codec)
            out = {"ledger": args.clear, "seq": args.seq, "finding": args.finding}
        else:
            out = {}
    except WalError as exc:
        return _refused(exc, EXIT_REFUSED)
    if out:
        sys.stdout.write(json.dumps(out) + "\n")
        return 0
    try:
        if args.list_findings:
            return _lines(findings(args.ledger_dir, codec=codec))
        return _lines(unsettled(args.ledger_dir, args.task_id, codec=codec))
    except WalError as exc:
        return _refused(exc, EXIT_UNREADABLE)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
