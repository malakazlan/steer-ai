"""The values the owner session sets ([V2.234] (4); step-4-finish.md section 12).

Data only: for each value, the dotted path of the constant, the probe that measures it and the
value it holds before the session. This module imports none of those modules; a test resolves
every path and checks the value still equals the recorded one, and a second test, expected to
fail until G2 (#616), fails while any entry still holds its pre-session value. G2 cannot merge
with an entry left at its pre-session value.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final


@dataclass(frozen=True)
class SessionValue:
    """One value the owner session sets: where it lives, what measures it, what it is now."""

    path: str
    """`package.module.NAME`: the module's dotted name, then the constant's name."""
    probe: str
    pre_session: float | int | None


SESSION_SET: Final[tuple[SessionValue, ...]] = (
    SessionValue("steerai.loop2.consent.KEYS_UP_WAIT_S", "P1", 0.5),
    SessionValue("steerai.loop2.consent.ASK_TIMEOUT_S", "P1", 120.0),
    SessionValue("steerai.session.hook_classifier.BRACKET_LAG_MS", "P1", 100),
    SessionValue("steerai.loop2.runner.NOT_READY_LIMIT", "P13", 3),
    SessionValue("steerai.loop2.wal.SCAN_BUDGET_BYTES", "P12", None),
)
