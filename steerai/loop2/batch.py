"""The batch rule (V2 §5; step 3 packet §3; [V2.2] condition 3; [V2.18]): whether the next action
of a batch may run. It reads the report's class set, tokens and unread facts, never `primary`."""

from __future__ import annotations

from typing import Final

from steerai.loop2.frame_noise import FrameChange
from steerai.orchestrator.contracts import Risk
from steerai.world.effects import EffectReport, Token

OWN_CLASSES = frozenset({"own_state", "own_value", "focus"})
"""Effects that stayed on the acted element."""
CONTINUING_TOKENS = frozenset({"moved", "scrolled"})
"""A box move, and [V2.18]'s `scrolled` (the viewport moved inside the scope), do not end the
batch by themselves; every other token does."""


def batch_continues(report: EffectReport, *, verified_type: bool, same_target: bool) -> bool:
    """True only when the last report's classes are within {`own_state`, `own_value`, `focus`}
    (or the report is `none` after a `type` whose read-back was True), its tokens within
    {`moved`, `scrolled`}, nothing is unread, and the next target re-resolved to the same
    RuntimeId, role and name."""
    if not same_target or report.unread or report.tokens - CONTINUING_TOKENS:
        return False
    if report.classes == frozenset({"none"}):
        return verified_type
    return report.classes <= OWN_CLASSES


QUIET_TOKENS: Final[frozenset[Token]] = frozenset({"frame_changed", "title_only", "dismissed"})
"""Step 6 only (design step 6 §3.2): tokens that may continue a batch when every other
condition of `batch_continues_s6` holds."""


def batch_continues_s6(  # noqa: PLR0913 - the design's keyword-only inputs, one per condition
    report: EffectReport,
    *,
    verified_type: bool,
    same_target: bool,
    frame: FrameChange,
    removals_owned: bool,
    next_risk: Risk,
) -> bool:
    """Step 6's rule (§3.2, [V2.219] (4), [V2.221]); steps 3 to 5 keep `batch_continues`. True
    only when: the next target re-resolved the same; nothing is unread; the classes are a
    non-empty subset of `OWN_CLASSES`, or are empty or {`none`} after a verified type; the next
    action is rated R0 or R1; every token is continuing or quiet; the frame is `none` or
    `names_only`; and a `dismissed` came only from owned removals. Any other case is False."""
    if not same_target or report.unread:
        return False
    own = bool(report.classes) and report.classes <= OWN_CLASSES
    quiet_classes = report.classes in (frozenset(), frozenset({"none"}))
    if not (own or (quiet_classes and verified_type)):
        return False
    if next_risk not in ("R0", "R1"):
        return False
    if report.tokens - CONTINUING_TOKENS - QUIET_TOKENS:
        return False
    if frame not in ("none", "names_only"):
        return False
    return "dismissed" not in report.tokens or removals_owned
