"""[V2.235], [V2.239]: what the freeze 3 launcher and checker share: the frozen commit, the file
names in a run folder, and the git reader. It imports no product code."""

from __future__ import annotations

import hashlib
import shutil
import subprocess
from pathlib import Path
from typing import Final

FROZEN_COMMIT: Final = "31d26b585bcbf208c6d27ffb8e981e927539fc6e"
"""Freeze 3 ([V2.185]): `git rev-parse HEAD` of D:/steerai-freeze3, read 2026-12-14."""
SIDECAR_NAME: Final = "freeze3_sidecar.json"
REPORT_NAME: Final = "report.jsonl"
GIT_TIMEOUT_S: Final = 30.0
"""The bound on one git call (unmeasured: generous, never hit offline)."""


class Refused(Exception):  # noqa: N818 - a refusal, not a fault
    """A closed refusal code; the caller prints it and starts nothing."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def git_state(tree: Path) -> tuple[str, bool]:
    """The commit and whether `git status --porcelain` is empty; `frozen_unreadable` otherwise."""
    exe = shutil.which("git")
    if exe is None:
        raise Refused("frozen_unreadable")
    try:
        head = subprocess.run(  # noqa: S603 - git's own path, a fixed argv
            [exe, "-C", str(tree), "rev-parse", "HEAD"],
            capture_output=True, text=True, check=True, timeout=GIT_TIMEOUT_S,
        ).stdout.strip()  # fmt: skip
        status = subprocess.run(  # noqa: S603 - git's own path, a fixed argv
            [exe, "-C", str(tree), "status", "--porcelain"],
            capture_output=True, text=True, check=True, timeout=GIT_TIMEOUT_S,
        ).stdout  # fmt: skip
    except (OSError, subprocess.SubprocessError) as exc:
        raise Refused("frozen_unreadable") from exc
    if len(head) != len(FROZEN_COMMIT) or not all(c in "0123456789abcdef" for c in head):
        raise Refused("frozen_unreadable")
    return head, not status.strip()


def sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()
