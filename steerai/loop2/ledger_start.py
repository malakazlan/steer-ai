"""The live start of step 4's write-ahead ledger (packet 4c.5 A2, D1; [V2.103] Q3, [V2.135]
Q13, [V2.180] Q6, [V2.181] (4), [V2.184] (3)).

`open_ledger` runs `wal.start` under the root: `<profile local app data>/steer/v2ledger` unless
a test built the run with its own (`LedgerStart.root`; no flag, no variable and no config sets
it). [V2.195]: the profile's folder is the known-folder read WITH the default-path flag
(`steerai.platform.known_folder`), and the default root exists only when three reads name the
same physical folder: that read, the same call with no flag, and the LOCALAPPDATA variable when
it is set (unset is no disagreement; set but empty or relative is). Reads that disagree, a read
that comes back empty, or a comparison of them that cannot be made refuse `ledger_root_unset`:
the process's environment, or a redirection of the folder, differs from the profile's default,
and step 4 does not start there. An OSError raised by any of the three reads is
`wal_unavailable` ([V2.209] (4)). That the flagged read
ignores the environment is measured (the call with no flag follows USERPROFILE), not
documented: see `known_folder`. The reads sit behind `READS` so the tests fake them. The codec
is the ledger's default, DPAPI: nothing here can choose another (G1). The marker for the final
line compares the root the ledger actually opened, by the folder's identity, with the
default-path read, never with whether a root was given. Any OS error on the way, a path's
resolution included, is `wal_unavailable` with its context dropped ([V2.191] (2)).

A start that cannot go is a `LedgerStartError`, a blocked start whose message is its closed
token: `unsettled_action` with the refusal's verb (a closed set: replay checks it); the
ledger's own `WalError` token (its detail can quote an OS error naming the file, so only the
token is kept); `ledger_root_unset` when the reads of the default root disagree or come back
empty. The refusal's role is not written ([V2.191] (3)): a final line carries no role; the
ledger refuses a role outside the closed set where it is written and replays one as `unlisted`
([V2.209] (1)); the operator's listing shows the role.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal, cast, get_args

from steerai.errors import ErrorCode, SteerError
from steerai.loop2 import wal
from steerai.loop2.decision import Verb
from steerai.loop2.record import StartRefusal
from steerai.loop2.wal import V2Ledger, WalError, WalToken
from steerai.platform import known_folder

LEDGER_DIRS: Final = ("steer", "v2ledger")
"""[V2.103] Q3, [V2.195]: the default root, under the profile's local application data folder as
the known-folder call reads it with the default-path flag."""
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


@dataclass(frozen=True)
class FolderReads:
    """[V2.195]: the three reads of the profile's local application data folder."""

    default_path: Callable[[], Path | None]
    plain: Callable[[], Path | None]
    variable: Callable[[], str | None]


def product_reads() -> FolderReads:
    """The known-folder call with the default-path flag, the same call with no flag, and the
    LOCALAPPDATA variable."""
    return FolderReads(
        default_path=lambda: known_folder.local_app_data(known_folder.KF_FLAG_DEFAULT_PATH),
        plain=lambda: known_folder.local_app_data(known_folder.KF_FLAG_DEFAULT),
        variable=lambda: os.environ.get("LOCALAPPDATA"),
    )


READS: FolderReads = product_reads()
"""Replaced only by tests (monkeypatch), so they never read the real profile."""


def _profile_folder() -> Path | None:
    """The default-path read, when the plain read and a set LOCALAPPDATA name the same folder;
    else None (a failed read, a disagreement, or a comparison that cannot be made)."""
    default, plain = READS.default_path(), READS.plain()
    if default is None or plain is None or not default.is_absolute():
        return None
    variable = READS.variable()
    if variable is not None and (not variable or not Path(variable).is_absolute()):
        return None
    try:
        agree = _same(plain, default) and (variable is None or _same(Path(variable), default))
    except OSError:  # cannot tell: no default root
        return None
    return default if agree else None


def default_root() -> Path | None:
    """`<profile local app data>/steer/v2ledger` when the three reads agree ([V2.195]); None
    otherwise, and off Windows (never the working directory)."""
    base = _profile_folder()
    return None if base is None else base.joinpath(*LEDGER_DIRS)


def _same(left: Path, right: Path) -> bool:
    """The same folder: by identity (`samefile`: case, `..`, a short name or a junction are one
    folder), or by the resolved spelling while one of them does not exist yet."""
    try:
        return left.samefile(right)
    except FileNotFoundError:
        return os.path.normcase(left.resolve()) == os.path.normcase(right.resolve())


def marker_of(root: Path) -> LedgerRoot:
    """`default` when `root` is the default-path read's ledger folder, else `override`
    ([V2.184] (3), [V2.195])."""
    base = READS.default_path()
    default = None if base is None else base.joinpath(*LEDGER_DIRS)
    return "default" if default is not None and _same(root, default) else "override"


def open_ledger(task_id: str, seam: LedgerStart) -> OpenedLedger:
    """Start the task's ledger on the calling (loop) thread ([V2.92] W4): the ledger and the
    marker of the root it opened, or `LedgerStartError`."""
    try:  # the default root's reads included (#572)
        root = seam.root if seam.root is not None else default_root()
        if root is None:
            raise LedgerStartError("ledger_root_unset", marker="default")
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
