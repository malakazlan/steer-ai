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
"""Step 6 only (design step 6 §9): tokens that may continue a batch when every other
condition of `batch_continues_s6` holds."""


PICK_VERBS: Final[frozenset[Verb]] = frozenset({"choose", "select", "check"})
"""[V2.231]: the acts after which a `dismissed` may continue a batch (a list closing after a
pick); after a `type`, or any other act, a `dismissed` ends it."""


def batch_row_s6(  # noqa: PLR0911, PLR0913 - one return per row of the design's table
    report: EffectReport,
    *,
    verified_type: bool,
    same_target: bool,
    frame: FrameChange,
    removals_owned: bool,
    next_risk: Risk,
    next_on_acted: bool,
    acted_verb: Verb,
) -> tuple[int, bool]:
    """Step 6's rule (step 6 design §9, [V2.224]; row 9 as amended by [V2.231]) with the row
    that decided it, 1 to 10. One table, first match wins: (1) the target no longer resolves
    the same, (2) anything unread: end; (3) no quiet token: exactly `batch_continues`; (4) the
    next action rated above R1, (5) the next action has a target other than the acted element,
    (6) the class rule fails, (7) a token neither continuing nor quiet, (8) a frame other than
    `none` or `names_only`, (9) `dismissed` unless the act was a pick in `PICK_VERBS` whose
    removals are owned: end; (10) otherwise continue. A verb outside the vocabulary is not a
    pick, so it ends at row 9."""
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
    if not (own or (quiet_classes and verified_type)):
        return 6, False
    if report.tokens - CONTINUING_TOKENS - QUIET_TOKENS:
        return 7, False
    if frame not in ("none", "names_only"):
        return 8, False
    if "dismissed" in report.tokens and (acted_verb not in PICK_VERBS or not removals_owned):
        return 9, False
    return 10, True


def batch_continues_s6(  # noqa: PLR0913 - the inputs of the design's table
    report: EffectReport,
    *,
    verified_type: bool,
    same_target: bool,
    frame: FrameChange,
    removals_owned: bool,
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
        removals_owned=removals_owned,
        next_risk=next_risk,
        next_on_acted=next_on_acted,
        acted_verb=acted_verb,
    )[1]
