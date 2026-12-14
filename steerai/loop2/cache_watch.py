"""Step 6 §3.1 ([V2.219] (1)): one record per model call, and the cache outcome of each.

A `CallRecord` holds the call's role, model id, effort, start on the process's monotonic clock,
latency, usage and cache outcome: numbers and closed tokens only, never a prompt or a reply.
`CacheClock` classifies each returned call by its usage and the previous call on the same key
(role, model, effort, prefix digest). The digest is the SHA-256 of the call's system blocks,
UTF-8, joined by NUL: the fixed rules and schema each role sends, never the user blocks. It is
held in memory only, never logged or written.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Literal, get_args

from steerai.loop2.loop import TokenUsage

Role = Literal["controller", "intake", "audit", "goal_check"]
TTL_S: Final = 300.0
"""The 5 minute cache lifetime, from the start of the last call that wrote or read the entry
(prompt-caching docs, read 2026-12-14; [V2.218] (2))."""
EXPECTED_DIGESTS: Final[Mapping[Role, int]] = {
    "controller": 2,  # first-turn and later-turn schema, one step per run
    "intake": 1,
    "audit": 1,
    "goal_check": 1,
}
LOST_BAR_ROLES: Final[frozenset[Role]] = frozenset({"controller", "intake", "audit", "goal_check"})
"""Roles whose measured cached prefix is above the 512-token minimum: controller 4426, intake
about 1198, audit about 554, goal check 769 (step-6.md §2.2). A role is listed here only on such
a measurement; any other role's `lost` is reported, not a bar."""
CacheOutcome = Literal["read", "first_write", "rewrite", "lost", "unknown"]
"""`rewrite` (two calls on one key overlapping in time) cannot occur today: every call blocks
until its reply and an abandoned call leaves no record. It is kept for a concurrent caller,
reported and never a bar."""


@dataclass(frozen=True)
class CallRecord:
    """One model call that returned (a reply or a refusal). No text: a call's prompt and reply
    never enter it."""

    role: Role
    model: str
    effort: str
    started_s: float
    """The monotonic clock, this process only; never persisted as wall time."""
    latency_ms: float
    """Request out to reply in, on the loop thread."""
    usage: TokenUsage | None
    """None when the API's usage was incomplete."""
    outcome: CacheOutcome


def _digest(system: Sequence[str]) -> str:
    return hashlib.sha256("\x00".join(system).encode("utf-8")).hexdigest()


class CacheClock:
    """One per process. Per key (role, model, effort, digest): the start of the last call and the
    end of its reply. The digest is the SHA-256 of the system blocks joined by NUL; it is held
    in memory only and never logged or written."""

    def __init__(self) -> None:
        self._last: dict[tuple[Role, str, str, str], tuple[float, float]] = {}
        self._digests: dict[Role, set[str]] = {}

    def outcome(  # noqa: PLR0913, PLR0917 - the design's signature (step-6.md §3.1)
        self,
        role: Role,
        model: str,
        effort: str,
        system: Sequence[str],
        started_s: float,
        ended_s: float,
        usage: TokenUsage | None,
    ) -> CacheOutcome:
        """The call's outcome by step-6.md §3.1's table; then the key's times are this call's."""
        digest = _digest(system)
        key = (role, model, effort, digest)
        prior = self._last.get(key)
        self._last[key] = (started_s, ended_s)
        self._digests.setdefault(role, set()).add(digest)
        if usage is None:
            return "unknown"
        if usage.cache_read > 0:
            return "read"
        if usage.cache_write_5m + usage.cache_write_1h == 0:
            return "lost"
        if prior is None or started_s - prior[0] >= TTL_S:
            return "first_write"
        return "lost" if prior[1] <= started_s else "rewrite"

    def digests(self, role: Role) -> int:
        """The distinct prefix digests seen for this role."""
        return len(self._digests.get(role, ()))

    def excess(self) -> tuple[Role, ...]:
        """The roles with more distinct digests than `EXPECTED_DIGESTS`, in `Role`'s order."""
        return tuple(r for r in get_args(Role) if self.digests(r) > EXPECTED_DIGESTS[r])
