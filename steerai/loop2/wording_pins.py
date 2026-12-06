"""[V2.119] (3), principal #540 (4): the wording hashes of the controller's, the intake's and the
audit's prompts, system AND user blocks.

A version label proves nothing: these hashes are of the texts themselves, on fixed input: the
rules, the schemas the prompts show, the repair legend, the system and user blocks each builder
renders, and the whole request a packet builder sends (`make_decide` on a first and a later turn,
`chain_eval.audit_pins` for the audit; the intake's blocks on fixed declared lines). The fixed
inputs are the step 3 pins' (tests/loop2/test_step3_pins.py, identical at the freeze 6135c82).
From intake-7 the intake's entry also hashes its code rule (`intake_rule_table`, [V2.174] (3)),
read only when the code has one, so an older freeze hashes as its own code did.
The module imports only what that freeze already had, so the same function is run against a
freeze's own code: run as a script with the freeze's root on `PYTHONPATH`, it prints the hashes
of the code it imported and where that code lives (`chain_rerun.freeze_wording` checks both).
"""

from __future__ import annotations

import hashlib
import json
import sys
from typing import Any, Final, get_args

from steerai.loop2 import controller

GOAL: Final = "type Ada Lovelace as the full name and keep Kenya selected"
TASK_FENCE: Final = "pinfence01"
SCREEN_FENCE: Final = "pinscreen01"
PAGE: Final = {
    "title": "Profile",
    "controls": [
        {"kind": "field", "name": "Full name"},
        {"kind": "select", "name": "Country", "options": ["Kenya", "Ghana", "Peru"]},
        {"kind": "button", "name": "Save"},
    ],
}
INTAKE_LINES: Final = (
    (1, "value", ((1, "Ada Lovelace"),), None, "full name"),
    (2, "value", ((1, "Ada Lovelace"),), None, "unnamed"),
    (3, "state", ((1, "Kenya"),), "selected", None),
)
"""Fixed declared lines: a value with a named field, a value with `unnamed`, a state."""
PROOFS: Final = (
    (1, "value", "claim", "value", ("value_read", "equals_param"), ((1, "Ada Lovelace"),),
     "unnamed"),
    (2, "state", "claim", "state", ("state_read", "selected"), ((1, "Kenya"),), None),
)  # fmt: skip
"""Fixed proof lines for the audit's blocks (`chain_eval.audit_pins`'s own)."""


def _sha(doc: object) -> str:
    return hashlib.sha256(json.dumps(doc, sort_keys=True).encode("utf-8")).hexdigest()


def _log() -> tuple[Any, ...]:  # Any: history.LogEntry, imported late
    from steerai.loop2.history import LogEntry  # noqa: PLC0415

    return (
        LogEntry(verb="click", handle=1, role="edit", subgoal="s1", param=None,
                 delivery="delivered_verified", classes=("focus",), tokens=(), read_back=None),
        LogEntry(verb="type", handle=1, role="edit", subgoal="s1", param="text",
                 delivery="delivered_verified", classes=("own_value",), tokens=(),
                 read_back=None),
    )  # fmt: skip


def _decide_turns() -> dict[str, object]:
    """`build_prompt`'s blocks on the pins' first and later turns, and `make_decide`'s packets."""
    from steerai.loop2.controller import ListingRow  # noqa: PLC0415
    from steerai.loop2.history import Vocab  # noqa: PLC0415

    rows = [
        ListingRow(0, '- document "Profile"'),
        ListingRow(1, '1 edit "Full name" value="Ada Lovelace" focused', handle=1),
        ListingRow(1, '2 combobox "Country" collapsed value="Kenya"', handle=2),
    ]
    first = controller.build_prompt(
        GOAL, [], [], [], "Profile", rows, task_fence=TASK_FENCE, screen_fence=SCREEN_FENCE
    )
    later = controller.build_prompt(
        GOAL,
        [
            's1 closes=value commit=none: the name holds it; text="Ada Lovelace"',
            's2 closes=state commit=none: Kenya stays selected; what="Kenya"',
        ],
        list(_log()),
        [("s1", "done"), ("s2", "open")],
        "Profile",
        rows,
        task_fence=TASK_FENCE,
        screen_fence=SCREEN_FENCE,
        unstable=True,
        growing=True,
        young=True,
        vocab=Vocab({"s1": frozenset({"text"}), "s2": frozenset({"what"})}, frozenset({1, 2})),
        focus="elsewhere",
        listing_note="listing: 3 of 9 rows",
        changes_note="changes: states unread",
    )
    return {"first": list(first), "later": list(later), "packets": _decide_packets()}


def _decide_packets() -> list[str]:
    """The whole request `make_decide` sends on the pins' page, a first and a later turn, each
    as `chain_eval.masked_sha256` (fence tokens masked)."""
    from steerai.loop2.chain_eval import masked_sha256  # noqa: PLC0415 - it imports this module
    from steerai.loop2.chain_pages import Page, PageWorld  # noqa: PLC0415
    from steerai.loop2.decide_port import DecideCalls, Reply, TaskGenerations  # noqa: PLC0415
    from steerai.loop2.loop import TurnView  # noqa: PLC0415
    from steerai.loop2.prompt_inputs import make_decide  # noqa: PLC0415
    from steerai.loop2.task import GoalSpan, Subgoal  # noqa: PLC0415

    seen = PageWorld(Page.from_spec(PAGE)).observe()
    handles = {e.id: e.id for e in seen.snapshot.elements}
    subgoals = (
        Subgoal(id="s1", desc="the name holds it", params={"text": GoalSpan.of(GOAL, 5, 17)},
                closes="value", field="full name"),
        Subgoal(id="s2", desc="Kenya stays selected", params={"what": GoalSpan.of(GOAL, 44, 49)},
                closes="state", wanted="selected"),
    )  # fmt: skip
    views = (
        TurnView(observed=seen, log=(), first_turn=True, handles=handles),
        TurnView(observed=seen, log=_log(), first_turn=False, handles=handles,
                 subgoals=subgoals, proven=frozenset({"s1"}), issued=frozenset({1}),
                 changes="states_unread"),
    )  # fmt: skip
    sent: list[str] = []

    def provider(system: list[str], blocks: list[str]) -> Reply:
        sent.append(masked_sha256([*system, *blocks]))
        return Reply('{"stop": "blocked"}', "end_turn", None)

    for view in views:
        calls = DecideCalls(
            provider,
            interrupted=lambda: None,
            generations=TaskGenerations(),
            late_error=lambda _token: None,
        )
        make_decide(calls, goal=GOAL, task_fence=TASK_FENCE)(view)
    return sent


RULE_LINES: Final = (
    (1, "value", ((1, "Ada Lovelace"),), None, "full name"),
    (1, "value", ((1, "Ada Lovelace"),), None, "unnamed"),
    *((1, "state", ((1, "Kenya"),), w, None) for w in ("on", "off", "selected", "expanded",
                                                        "collapsed")),
)  # fmt: skip
"""[V2.174] (3), IA-10: each declared line type the code rule distinguishes: a value on a named
field, a value on no field, a state line for each wanted state."""
MULTI_THINGS: Final = (
    ("subgoal_zero", (("field_holds", True, 1), ("field_holds", True, 0))),
    ("two_on_one", (("field_holds", True, 1), ("state_selected", False, 1))),
    ("unclear_thing", (("field_holds", False, 1), ("unclear", False, 0))),
    ("page_thing", (("field_holds", False, 1), ("page_shows", False, 0))),
    ("two_closed", (("field_holds", True, 1), ("state_selected", False, 2))),
    ("second_fails", (("field_holds", True, 1), ("state_on", False, 2))),
    ("first_fails", (("state_on", False, 1), ("state_selected", False, 2))),
    ("unclear_then_page", (("unclear", False, 0), ("page_shows", False, 0))),
    ("page_then_unclear", (("page_shows", False, 0), ("unclear", False, 0))),
    ("last_of_three_fails",
     (("field_holds", True, 1), ("state_selected", False, 2), ("state_on", False, 3))),
    ("zero_later", (("field_holds", True, 1), ("state_off", False, 0))),
    ("zero_middle",
     (("field_holds", True, 1), ("state_off", False, 0), ("state_selected", False, 2))),
    ("three_closed",
     (("field_holds", True, 1), ("state_selected", False, 2), ("state_off", False, 3))),
)  # fmt: skip
"""The multi-thing cases, on three lines: a value on a named field, a selected state, an off
state. Principal re-review of #553: with them, a change to any one branch of the rule (which
things the per-thing check reads, the order of the unclear and page_shows checks) moves the
digest; each such mutant is a test."""


def intake_rule_table() -> list[dict[str, Any]] | None:  # Any: JSON rows
    """[V2.174] (3), IA-10: the intake's code rule as a fixed truth table: `intake_ruling` over
    every kind x named_field x declared line type (subgoal 1, and 0 for each kind), plus the
    multi-thing cases. None when the code has no code rule (a freeze before intake-7)."""
    ruling = getattr(controller, "intake_ruling", None)
    if ruling is None:
        return None
    doc_type = controller.IntakeClassDoc
    kinds = get_args(controller.OutcomeKind)

    def row(
        case: str, things: tuple[tuple[str, bool, int], ...], lines: tuple[Any, ...]
    ) -> dict[str, Any]:  # Any: JSON
        doc = doc_type.model_validate(
            {"outcomes": [{"kind": k, "named_field": n, "subgoal": g} for k, n, g in things]}
        )
        allowed, reason = ruling(doc, lines)
        return {"case": case, "things": [list(t) for t in things],
                "lines": [list(map(_plain, ln)) for ln in lines], "allowed": allowed,
                "reason": reason}  # fmt: skip

    rows = [
        row("cell", ((kind, named, subgoal),), (line,))
        for kind in kinds
        for named in (False, True)
        for line in RULE_LINES
        for subgoal in (1, 0)
    ]
    three = (RULE_LINES[0], (2, *RULE_LINES[4][1:]), (3, *RULE_LINES[3][1:]))
    rows.extend(row(case, things, three) for case, things in MULTI_THINGS)
    return rows


def _plain(value: object) -> object:
    """A line's member as JSON keeps it: tuples as lists."""
    return [_plain(v) for v in value] if isinstance(value, tuple) else value


def wording_sha256() -> dict[str, str]:
    """The SHA-256 of each judge's and the controller's wording, by role."""
    from steerai.loop2.chain_eval import audit_pins  # noqa: PLC0415 - it imports this module

    decide, _ = controller.build_prompt(
        GOAL, [], [], [], "t", [], task_fence=TASK_FENCE, screen_fence=SCREEN_FENCE
    )
    intake, _ = controller.build_intake_prompt(GOAL, [], task_fence=TASK_FENCE)
    audit, _ = controller.build_audit_prompt(
        GOAL, [], "t", [], task_fence=TASK_FENCE, screen_fence=SCREEN_FENCE
    )
    lines = controller.build_intake_prompt(GOAL, INTAKE_LINES, task_fence=TASK_FENCE)
    rows = [controller.ListingRow(0, '- document "Profile"')]
    proofs = controller.build_audit_prompt(
        GOAL, PROOFS, "Profile", rows, task_fence=TASK_FENCE, screen_fence=SCREEN_FENCE
    )
    return {
        "controller": _sha(
            {
                "version": controller.PROMPT_VERSION,
                "rules": controller.SYSTEM_RULES,
                "schema_first": controller._prompt_schema(first_turn=True),
                "schema_later": controller._prompt_schema(first_turn=False),
                "legend": list(controller.REPAIR_LEGEND.items()),
                "system": decide,
                "turns": _decide_turns(),
            }
        ),
        "intake": _sha(
            {
                "version": controller.INTAKE_PROMPT_VERSION,
                "rules": controller.INTAKE_RULES,
                "system": intake,
                "lines": [list(lines[0]), list(lines[1])],
                **({} if (rule := intake_rule_table()) is None else {"rule": _sha(rule)}),
            }
        ),
        "audit": _sha(
            {
                "version": controller.AUDIT_PROMPT_VERSION,
                "rules": controller.AUDIT_RULES,
                "system": audit,
                "blocks": [list(proofs[0]), list(proofs[1])],
                "packet": audit_pins(),
            }
        ),
    }


def main() -> int:
    """Print the hashes and the file of the controller module they were computed from."""
    row = {"wording_sha256": wording_sha256(), "module": controller.__file__}
    sys.stdout.write(json.dumps(row, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":  # pragma: no cover - run by chain_rerun against a freeze
    sys.exit(main())
