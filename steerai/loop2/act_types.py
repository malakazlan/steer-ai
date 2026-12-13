"""Step 5 shared literals and the per-rung record (step-5 design 3.5, PR 5.T; PR 5.1 added
`PatternName`, `ExpandState`, `SENT_OUTCOMES` and the outcome `already`, [V2.206] A4, A8).

Types only: the ladder (5.1), the aim (5.2) and the affordance store (5.3) import these.
"""

from dataclasses import dataclass
from typing import Final, Literal

from steerai.action.dispositions import Delivery
from steerai.orchestrator.contracts import Risk
from steerai.world.effects import EffectClass, Token, Unread

Intent = Literal["activate", "set_toggle", "select_item", "expand", "pick_option", "focus"]
Rung = Literal["INV", "ROW", "CLK", "ENT", "TOG", "SPC", "SEL", "EXP", "KEY", "CHO", "SFO", "SIV"]
AimToken = Literal["label", "scan", "inset", "centre"]
RungOutcome = Literal[
    "verified",
    "already",
    "read_false",
    "read_unread",
    "no_effect",
    "effect",
    "uncertain",
    "not_sent",
    "aim_refused",
    "rating_refused",
    "stopped",
]
PatternName = Literal[
    "invoke", "toggle", "selection_item", "expand_collapse", "range_value", "value"
]
"""The acting patterns of the live read, exactly `focus_hit.PATTERNS` (a test pins it)."""
ExpandState = Literal["collapsed", "expanded", "partial", "leaf"]
"""ExpandCollapseState as the ladder reads it: PartiallyExpanded is `partial`, LeafNode `leaf`."""
SENT_OUTCOMES: Final[frozenset[RungOutcome]] = frozenset(
    {"verified", "read_false", "read_unread", "no_effect", "effect", "uncertain"}
)
"""The outcomes of a record that reached the screen; every other outcome sent nothing."""


@dataclass(frozen=True, slots=True)
class RungRecord:
    """One rung tried inside one action."""

    rung: Rung
    risk: Risk
    """The rung's own rating (design 3.2)."""
    delivery: Delivery | None
    """None: nothing sent."""
    read_back: bool | None
    classes: frozenset[EffectClass]
    tokens: frozenset[Token]
    unread: frozenset[Unread]
    aim: AimToken | None
    outcome: RungOutcome
