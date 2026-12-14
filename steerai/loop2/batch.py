"""The batch rule (V2 §5; step 3 packet §3; [V2.2] condition 3; [V2.18]): whether the next action
of a batch may run. It reads the report's class set, tokens and unread facts, never `primary`."""

from __future__ import annotations

from typing import Final

from steerai.loop2.decision import Verb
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
"""Step 6 only (design step 6 §9): tokens that take a report past row 3 of `batch_row_s6`.
`frame_changed` and `title_only` may continue a batch when every other row holds; `dismissed`
is quiet only so that it reaches row 9, which always ends the batch ([V2.233])."""


def batch_row_s6(  # noqa: PLR0911, PLR0913 - one return per row of the design's table
    report: EffectReport,
    *,
    verified_type: bool,
    same_target: bool,
    frame: FrameChange,
    next_risk: Risk,
    next_on_acted: bool,
    acted_verb: Verb,
) -> tuple[int, bool]:
    """Step 6's rule (step 6 design §9, [V2.224]; rows 6 and 9 as ruled by [V2.233]) with the
    row that DECIDED it, 1 to 10 (logs name it `decided_by`); it is not a row that ended the
    batch: `(3, True)` means the existing rule continued. One table, first match wins: (1) the
    target no longer resolves the same, (2) anything unread: end; (3) no quiet token: exactly
    `batch_continues`; (4) the next action rated above R1, (5) the next action has a target
    other than the acted element, (6) the class rule fails (an empty or `{none}` class set
    counts only after a verified `type`), (7) a token neither continuing nor quiet, (8) a frame
    other than `none` or `names_only`, (9) `dismissed`, after any act: end; (10) otherwise
    continue. `acted_verb` is read by row 6 only; any verb but `type` fails it closed."""
    if not same_target:
        return 1, False
    if report.unread:
        return 2, False
    if not report.tokens & QUIET_TOKENS:
        return 3, batch_continues(report, verified_type=verified_type, same_target=same_target)
    if next_risk not in ("R0", "R1"):
        return 4, False
    if not next_on_acted:
        return 5, False
    own = bool(report.classes) and report.classes <= OWN_CLASSES
    quiet_classes = report.classes in (frozenset(), frozenset({"none"}))
    if not (own or (quiet_classes and verified_type and acted_verb == "type")):
        return 6, False
    if report.tokens - CONTINUING_TOKENS - QUIET_TOKENS:
        return 7, False
    if frame not in ("none", "names_only"):
        return 8, False
    if "dismissed" in report.tokens:
        return 9, False
    return 10, True


def batch_continues_s6(  # noqa: PLR0913 - the inputs of the design's table
    report: EffectReport,
    *,
    verified_type: bool,
    same_target: bool,
    frame: FrameChange,
    next_risk: Risk,
    next_on_acted: bool,
    acted_verb: Verb,
) -> bool:
    """Step 6's rule; steps 3 to 5 keep `batch_continues`. Defined by `batch_row_s6`, so the
    boolean and the deciding row can never disagree."""
    return batch_row_s6(
        report,
        verified_type=verified_type,
        same_target=same_target,
        frame=frame,
        next_risk=next_risk,
        next_on_acted=next_on_acted,
        acted_verb=acted_verb,
    )[1]
