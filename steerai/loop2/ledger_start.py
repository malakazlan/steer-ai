"""The live start of step 4's write-ahead ledger (packet 4c.5 A2, D1; [V2.103] Q3, [V2.135]
Q13, [V2.180] Q6, [V2.181] (4), [V2.184] (3)).

`open_ledger` runs `wal.start` under the root: `%LOCALAPPDATA%\\steer\\v2ledger` unless a test
built the run with its own (`LedgerStart.root`; no flag and no config sets it). The default is
read from the LOCALAPPDATA variable, so that variable moves it: the hole [V2.191] (1) rules
closed with the known-folder call, which is not built here because the call was measured to
follow the USERPROFILE variable (see the PR). The codec is the ledger's default, DPAPI:
nothing here can choose another (G1). The marker for the final line is read from the root the
ledger actually opened, compared by the folder's identity, never from whether a root was given.
Any OS error on the way, a path's resolution included, is `wal_unavailable` with its context
dropped ([V2.191] (2)).

A start that cannot go is a `LedgerStartError`, a blocked start whose message is its closed
token: `unsettled_action` with the refusal's verb (a closed set: replay checks it); the
ledger's own `WalError` token (its detail can quote an OS error naming the file, so only the
token is kept); `ledger_root_unset` when LOCALAPPDATA is unset or not an absolute path. The
refusal's role is not written: the ledger accepts any short text there (wal.py `_written`), so
it is not closed at its source.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal, cast, get_args

from steerai.errors import ErrorCode, SteerError
from steerai.loop2 import wal
from steerai.loop2.decision import Verb
from steerai.loop2.record import StartRefusal
from steerai.loop2.wal import V2Ledger, WalError, WalToken

LEDGER_DIRS: Final = ("steer", "v2ledger")
"""[V2.103] Q3: the default root, under LOCALAPPDATA."""
LedgerRoot = Literal["default", "override"]
"""[V2.180] Q6, [V2.181] (4): the ledger root on step 4's final line, never its path."""
StartToken = Literal["unsettled_action", "ledger_root_unset", WalToken]
"""Why a step 4 start is blocked: closed."""
VERBS: Final = frozenset(get_args(Verb))


class LedgerStartError(SteerError):
    """A step 4 start the ledger blocks: a start refusal (`GATE_BLOCKED`) whose message is the
    closed token, with the verb of an unsettled action and the root's marker."""

    def __init__(self, token: StartToken, *, marker: LedgerRoot, verb: Verb | None = None) -> None:
        super().__init__(ErrorCode.GATE_BLOCKED, token)
        self.token: StartToken = token
        self.marker: LedgerRoot = marker
        self.verb: Verb | None = verb

    def facts(self) -> dict[str, str]:
        """The blocked line's closed facts: the token, the verb if any, the marker."""
        facts: dict[str, str] = {"detail": self.token, "ledger_root": self.marker}
        if self.verb is not None:
            facts["verb"] = self.verb
        return facts


@dataclass(frozen=True)
class LedgerStart:
    """Step 4's ledger start for a `LiveWorld`. `root` is set only where tests build the world
    ([V2.181] (4)); None is the default root."""

    root: Path | None = None


@dataclass(frozen=True)
class OpenedLedger:
    ledger: V2Ledger
    marker: LedgerRoot


def default_root() -> Path | None:
    """`%LOCALAPPDATA%\\steer\\v2ledger`; None when LOCALAPPDATA is unset or not absolute (never
    the working directory)."""
    base = os.environ.get("LOCALAPPDATA")
    if not base or not Path(base).is_absolute():
        return None
    return Path(base).joinpath(*LEDGER_DIRS)


def _same(left: Path, right: Path) -> bool:
    """The same folder: by identity (`samefile`: case, `..`, a short name or a junction are one
    folder), or by the resolved spelling while one of them does not exist yet."""
    try:
        return left.samefile(right)
    except FileNotFoundError:
        return os.path.normcase(left.resolve()) == os.path.normcase(right.resolve())


def marker_of(root: Path) -> LedgerRoot:
    """`default` when `root` is the default root, else `override` ([V2.184] (3))."""
    default = default_root()
    return "default" if default is not None and _same(root, default) else "override"


def open_ledger(task_id: str, seam: LedgerStart) -> OpenedLedger:
    """Start the task's ledger on the calling (loop) thread ([V2.92] W4): the ledger and the
    marker of the root it opened, or `LedgerStartError`."""
    root = seam.root if seam.root is not None else default_root()
    if root is None:
        raise LedgerStartError("ledger_root_unset", marker="default")
    try:
        return _open(root, task_id)
    except OSError:  # [V2.191] (2): the error's text can name a path; only the token goes on
        given: LedgerRoot = "default" if seam.root is None else "override"
        raise LedgerStartError("wal_unavailable", marker=given) from None


def _open(root: Path, task_id: str) -> OpenedLedger:
    marker = marker_of(root)
    try:
        opened = wal.start(root, task_id)
    except WalError as exc:
        # the detail can quote an OS error that names the file: only the token goes on
        raise LedgerStartError(exc.token, marker=marker) from None
    if isinstance(opened, StartRefusal):
        if opened.verb not in VERBS:
            raise LedgerStartError("ledger_unreadable", marker=marker)
        verb = cast(Verb, opened.verb)  # checked against VERBS above
        raise LedgerStartError("unsettled_action", marker=marker, verb=verb)
    try:
        return OpenedLedger(opened, marker_of(opened.path.parent))
    except BaseException:  # no marker, no ledger: its locks go back
        opened.close()
        raise
