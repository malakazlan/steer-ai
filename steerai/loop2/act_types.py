"""Step 5 shared literals and the per-rung record (step-5 design 3.5, PR 5.T).

Types only: the ladder (5.1), the aim (5.2) and the affordance store (5.3) import these.
"""

from dataclasses import dataclass
from typing import Literal

from steerai.action.dispositions import Delivery
from steerai.orchestrator.contracts import Risk
from steerai.world.effects import EffectClass, Token, Unread

Intent = Literal["activate", "set_toggle", "select_item", "expand", "pick_option", "focus"]
Rung = Literal["INV", "ROW", "CLK", "ENT", "TOG", "SPC", "SEL", "EXP", "KEY", "CHO", "SFO", "SIV"]
AimToken = Literal["label", "scan", "inset", "centre"]
RungOutcome = Literal[
    "verified",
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
