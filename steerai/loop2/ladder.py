"""The actuation ladder's table and its pure decisions (step-5 design 3.2, 3.5; PR 5.1).

Pure: no UI Automation call, no input, no I/O and no clock read. Everything a decision needs
arrives as an argument: the live patterns and expand state (read by 5.8), the dispatch's own
verdict, the rung's rating computed by the caller's full step 5 classification (5.7), and the
records of the rungs already tried in this action. An empty `Plan.order` means no ladder: the
dispatch carries no rung and goes by today's path, so steps 3 and 4 stay byte-identical.

The seed orders are provisional until probe P1 (rung outcomes per gallery row, design section
5) confirms or reorders them; which rung works where is learned memory, never code (N5).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from steerai.action.dispositions import Delivery
from steerai.loop2.act_types import SENT_OUTCOMES, ExpandState, Intent, PatternName, Rung

if TYPE_CHECKING:
    from steerai.loop2.act_types import RungOutcome, RungRecord
    from steerai.loop2.loop import ActResult, RiskVerdict
    from steerai.orchestrator.contracts import Risk
    from steerai.world.effects import EffectClass, EffectReport

MAX_SENDS: Final = 3
"""Sends per action, the first included (3.2 Counting)."""
QUERY_SENDS: Final = 2
"""A query click's sends: the first and exactly one rung ([V2.22])."""
KEY_RUNGS: Final[frozenset[Rung]] = frozenset({"ENT", "SPC", "KEY"})
"""The key presses: sent only with the live focus on the target; after one, a read-back intent
also needs the late-effect comparison to be a proven none ([V2.206] A9)."""
READ_BACK_INTENTS: Final[frozenset[Intent]] = frozenset(
    {"set_toggle", "select_item", "expand", "focus"}
)
"""The intents whose sends are judged by their read-back (3.2 intent table)."""
STRONG: Final[frozenset[EffectClass]] = frozenset(
    {"revealed", "content_changed", "navigated", "url_changed_in_place"}
)
"""The classes that verify an activate ([V2.199] Q10, [V2.202]: `own_state` is weak)."""

_LOW_RISKS: Final[frozenset[Risk]] = frozenset({"R0", "R1"})
_CAUTIONS: Final = frozenset({"query_caution", "foreign_draft"})
_WINDOW_TOKENS: Final = frozenset({"frame_changed", "windows_changed"})
_FOLLOWABLE: Final[frozenset[RungOutcome]] = frozenset({"aim_refused", "read_false", "no_effect"})
_EXPAND_STATES_WITH_LADDER: Final[frozenset[ExpandState]] = frozenset({"collapsed", "expanded"})

SEED: Final[Mapping[Intent, tuple[Rung, ...]]] = {
    "activate": ("INV", "ROW", "CLK", "ENT"),
    "set_toggle": ("TOG", "CLK", "SPC"),
    "select_item": ("SEL", "CLK", "SPC"),
    "expand": ("EXP", "CLK", "KEY"),
    "focus": ("SFO", "CLK"),
}
"""The 3.2 intent table's seed orders. `pick_option` has none: choose has no ladder. Set
provisionally; probe P1 decides the final order."""

_INTENT_OF: Final[Mapping[str, Intent]] = {
    "click": "activate",
    "check": "set_toggle",
    "uncheck": "set_toggle",
    "select": "select_item",
    "expand": "expand",
    "collapse": "expand",
    "focus": "focus",
}

Cell = tuple[tuple[Rung, PatternName | None, PatternName | None], ...]
"""A table cell: each rung with the pattern it needs present and the one it needs absent."""


@dataclass(frozen=True, slots=True)
class Row:
    """One row of the 3.2 control-type table: matches when the role is listed, every `present`
    pattern is present and every `absent` pattern is absent."""

    name: str
    roles: frozenset[str]
    present: frozenset[PatternName]
    absent: frozenset[PatternName]
    cells: Mapping[Intent, Cell]


def _row(
    name: str,
    roles: frozenset[str],
    *,
    present: frozenset[PatternName] = frozenset(),
    absent: frozenset[PatternName] = frozenset(),
    **cells: Cell,
) -> Row:
    return Row(name, roles, present, absent, {_as_intent(k): v for k, v in cells.items()})


def _as_intent(key: str) -> Intent:
    for intent in SEED:
        if intent == key:
            return intent
    raise ValueError(f"not an intent with a seed: {key}")


ROWS: Final[tuple[Row, ...]] = (
    _row(
        "B1",
        frozenset({"Button"}),
        present=frozenset({"toggle"}),
        activate=(("INV", "invoke", None), ("CLK", None, None)),
        set_toggle=(("TOG", None, None), ("CLK", None, None), ("SPC", None, None)),
    ),
    _row(
        "B2",
        frozenset({"Button"}),
        present=frozenset({"expand_collapse"}),
        absent=frozenset({"toggle"}),
        activate=(("INV", "invoke", None), ("CLK", None, None), ("ENT", None, None)),
        expand=(("EXP", None, None), ("CLK", None, "invoke"), ("KEY", None, "invoke")),
    ),
    _row(
        "B3",
        frozenset({"Button"}),
        present=frozenset({"invoke"}),
        absent=frozenset({"toggle", "expand_collapse"}),
        activate=(("INV", None, None), ("CLK", None, None), ("ENT", None, None)),
    ),
    _row(
        "B4",
        frozenset({"Button"}),
        absent=frozenset({"toggle", "expand_collapse", "invoke"}),
        activate=(("CLK", None, None), ("ENT", None, None)),
    ),
    _row(
        "S1",
        frozenset({"SplitButton"}),
        present=frozenset({"invoke", "expand_collapse"}),
        activate=(("INV", None, None), ("CLK", None, None)),
        expand=(("EXP", None, None),),
    ),
    _row(
        "H1",
        frozenset({"Hyperlink"}),
        present=frozenset({"invoke"}),
        activate=(("INV", None, None), ("CLK", None, None), ("ENT", None, None)),
    ),
    _row(
        "M1",
        frozenset({"MenuItem"}),
        present=frozenset({"expand_collapse"}),
        activate=(("INV", "invoke", None), ("CLK", None, None), ("ENT", None, None)),
        expand=(("EXP", None, None), ("CLK", None, "invoke")),
    ),
    _row(
        "M2",
        frozenset({"MenuItem"}),
        absent=frozenset({"expand_collapse"}),
        activate=(("INV", "invoke", None), ("CLK", None, None), ("ENT", None, None)),
    ),
    _row(
        "C1",
        frozenset({"CheckBox"}),
        present=frozenset({"toggle"}),
        set_toggle=(("TOG", None, None), ("CLK", None, None), ("SPC", None, None)),
    ),
    _row(
        "R1",
        frozenset({"RadioButton", "TabItem"}),
        present=frozenset({"selection_item"}),
        select_item=(("SEL", None, None), ("CLK", None, None), ("SPC", None, None)),
    ),
    _row(
        "L1",
        frozenset({"ListItem"}),
        present=frozenset({"selection_item"}),
        activate=(("INV", "invoke", None), ("ROW", "invoke", None), ("CLK", None, None)),
        set_toggle=(("TOG", "toggle", None), ("CLK", "toggle", None)),
        select_item=(("SEL", None, None), ("CLK", None, None), ("SPC", None, None)),
        expand=(("EXP", "expand_collapse", None), ("CLK", "expand_collapse", None)),
    ),
    _row(
        "L2",
        frozenset({"ListItem"}),
        present=frozenset({"invoke"}),
        absent=frozenset({"selection_item"}),
        activate=(("INV", None, None), ("ROW", None, None), ("CLK", None, None)),
    ),
    _row(
        "T1",
        frozenset({"TreeItem"}),
        present=frozenset({"expand_collapse"}),
        activate=(("INV", "invoke", None), ("CLK", None, None)),
        select_item=(("SEL", "selection_item", None), ("CLK", "selection_item", None)),
        expand=(("EXP", None, None), ("CLK", None, "invoke"), ("KEY", None, "invoke")),
    ),
    _row(
        "D1",
        frozenset({"DataItem"}),
        present=frozenset({"selection_item"}),
        activate=(("INV", "invoke", None), ("CLK", None, None)),
        select_item=(("SEL", None, None), ("CLK", None, None)),
    ),
    _row(
        "F1",
        frozenset({"Edit", "ComboBox", "Document"}),
        focus=(("SFO", None, None), ("CLK", None, None)),
    ),
    _row(
        "P1",
        frozenset({"Text", "Image", "Group", "Custom", "Pane"}),
        absent=frozenset({"invoke", "toggle", "selection_item", "expand_collapse", "range_value"}),
        activate=(("CLK", None, None),),
    ),
)
"""The 3.2 control-type table, exactly; its rows are mutually exclusive (a test pins it).

L2 ([V2.223] (1), [V2.226]), measured by the step 5 probes on a web page: a plain list item
exposes Invoke and no SelectionItem, and an ARIA option drops its child link from the tree, so
without L2 no row matched the real row-with-a-link shape and ROW was unreachable. L2 needs
Invoke present and SelectionItem absent, L1 needs SelectionItem present; a list item with
neither matches no row and keeps today's path."""


def intent_of(verb: str) -> Intent | None:
    """The verb's intent; None for every verb with no ladder (choose, type, press, wait,
    scroll, open, switch and anything else, [V2.206] B5)."""
    return _INTENT_OF.get(verb)


@dataclass(frozen=True, slots=True)
class Plan:
    """The rungs one action may try, in order. An empty order is today's path."""

    intent: Intent | None
    order: tuple[Rung, ...]
    max_sends: int
    reordered: bool
    row: str | None


def _match(role: str, patterns: frozenset[PatternName]) -> Row | None:
    for row in ROWS:
        if role in row.roles and row.present <= patterns and not row.absent & patterns:
            return row
    return None


def _apply_memory(allowed: tuple[Rung, ...], memory: Sequence[Rung]) -> tuple[Rung, ...]:
    """Memory's rungs first (foreign ones dropped, repeats ignored), then the rest in seed order
    ([V2.206] B4): memory reorders, it never adds a rung."""
    named = [rung for rung in dict.fromkeys(memory) if rung in allowed]
    return (*named, *(rung for rung in allowed if rung not in named))


def plan(  # noqa: PLR0913 - the dispatch's facts, keyword-only (3.5)
    *,
    verb: str,
    role: str,
    patterns: frozenset[PatternName] | None,
    expand_state: ExpandState | None,
    ladder_on: bool,
    gated: bool,
    risk: Risk,
    submit: bool,
    query_click: bool,
    setfocus_ok: bool,
    memory_order: Sequence[Rung] | None,
) -> Plan:
    """3.2 "When there is no ladder" and the control-type table. `risk` and `submit` are the
    dispatch's own verdict; `query_click` says that verdict is a query."""
    intent = intent_of(verb)
    none = Plan(intent=intent, order=(), max_sends=1, reordered=False, row=None)
    no_ladder = not ladder_on or gated or risk not in _LOW_RISKS or (submit and not query_click)
    if no_ladder or intent is None or patterns is None:
        return none
    row = _match(role, patterns)
    if row is None:
        return none
    empty = Plan(intent=intent, order=(), max_sends=1, reordered=False, row=row.name)
    if intent == "expand" and expand_state not in _EXPAND_STATES_WITH_LADDER:
        return empty
    if intent == "focus" and not setfocus_ok:
        return empty
    kept = [
        rung
        for rung, needs, needs_absent in row.cells.get(intent, ())
        if (needs is None or needs in patterns) and (needs_absent not in patterns)
    ]
    if intent == "expand" and {"invoke", "expand_collapse"} <= patterns:
        kept = [rung for rung in kept if rung == "EXP"]  # [V2.207] (2)
    seed = SEED[intent]
    allowed = tuple(sorted(kept, key=seed.index))
    if not allowed:
        return empty
    order = allowed if memory_order is None else _apply_memory(allowed, memory_order)
    return Plan(
        intent=intent,
        order=order,
        max_sends=QUERY_SENDS if query_click else MAX_SENDS,
        reordered=order != allowed,
        row=row.name,
    )


def rung_may_send(rating: RiskVerdict, *, floor: Risk, query_rung: bool) -> bool:
    """3.2 "Each rung is rated on its own", rules 1-4: the rung's own rating from the caller's
    full step 5 classification, with the dispatch's declared rating as the floor."""
    if rating.risk not in _LOW_RISKS or floor not in _LOW_RISKS:
        return False
    if rating.refusal is not None or rating.commit_text is not None or rating.reasons:
        return False
    if rating.why in _CAUTIONS:
        return False
    return rating.submit is query_rung


def _proven_none(report: EffectReport) -> bool:
    return report.classes == {"none"} and not report.unread and report.tokens <= {"moved"}


def outcome(  # noqa: PLR0911, PLR0913 - the seven ordered rules of 3.2, keyword-only facts
    *,
    act: ActResult | None,
    report: EffectReport | None,
    intent: Intent,
    read_back: bool | None,
    interrupted_before_send: bool,
    aim_refused: bool,
    rating_refused: bool,
) -> RungOutcome:
    """3.2 "What each send's outcome is", rules 1-7 in order, first match wins."""
    if interrupted_before_send:
        return "stopped"
    if rating_refused:
        return "rating_refused"
    if aim_refused:
        return "aim_refused"
    if act is not None and act.action.skipped:
        return "already"
    if act is None or act.delivery is Delivery.NOT_DELIVERED:
        return "not_sent"
    if (
        act.delivery is Delivery.DELIVERY_UNCERTAIN
        or report is None
        or "unknown" in report.classes
        or report.unread
    ):
        return "uncertain"
    if intent in READ_BACK_INTENTS:
        if read_back is True:
            return "verified"
        if not _proven_none(report):
            return "effect"
        return "read_unread" if read_back is None else "read_false"
    if report.classes & STRONG and not report.tokens & _WINDOW_TOKENS:
        return "verified"
    return "no_effect" if _proven_none(report) else "effect"


def next_rung(  # noqa: PLR0911, PLR0913 - the six conditions of 3.2, each its own early end
    *,
    plan: Plan,
    tried: Sequence[RungRecord],
    state_unchanged: bool | None,
    late_none: bool | None,
    focus_on_target: bool | None,
    interrupted: bool,
) -> Rung | None:
    """3.2 "A rung follows only when", rules 1-6; None ends the ladder. SIV records are
    ignored. The caller then rates the rung (`rung_may_send`) and aims a click."""
    if not plan.order or interrupted:
        return None
    records = [record for record in tried if record.rung != "SIV"]
    if not records or records[-1].outcome not in _FOLLOWABLE:
        return None
    sent = [record for record in records if record.outcome in SENT_OUTCOMES]
    reads_back = plan.intent in READ_BACK_INTENTS
    if not sent:
        fresh_ok = state_unchanged is True if reads_back else late_none is True
        if not fresh_ok:
            return None
    elif reads_back:
        last = sent[-1]
        if last.outcome != "read_false" or state_unchanged is not True:
            return None
        if last.rung in KEY_RUNGS and late_none is not True:
            return None
    elif sent[-1].outcome != "no_effect" or late_none is not True:
        return None
    counted = [r for r in records if r.outcome in SENT_OUTCOMES or r.outcome == "aim_refused"]
    if len(counted) >= plan.max_sends:
        return None
    done = {record.rung for record in records}
    candidate = next((rung for rung in plan.order if rung not in done), None)
    if candidate in KEY_RUNGS and focus_on_target is not True:
        return None
    return candidate
