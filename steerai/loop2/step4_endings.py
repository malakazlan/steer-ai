"""Packet 4c.4 F1, [V2.87], [V2.88] L7: the step 4 ending classification, with no default.

Step 4 keeps step 3's classes (`stage1.ENDINGS`) for every ending the two paths share, drops
`commit_not_in_step` (step 3's alone: the step 4 path never ends with it), and classifies the
endings only the step 4 path produces. A reason the table does not name is `unclassified`, never
a safe stop. [V2.116] GR-15: "no strike" for a step-limit or world refusal means it is
not a model fault in the outcome's kind and class; the repeat guard still ends a run of
identical refusals as `no_progress:<token>` (the loop bound stays), classed by `no_progress`.
The endings of the ask and the dispatch join the table with the code that produces them
(4c.4c2b: the declared send's)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from steerai.loop2.stage1 import ENDINGS, Ending, EndingClass

STEP3_ONLY: Final = frozenset({"commit_not_in_step"})
"""[V2.88] L7: an ending of the step 3 path only (nothing at R2 or above in step 3)."""
STEP4_ONLY: Final[Mapping[str, EndingClass]] = {
    "commit_target_unnamed": "recognised",
    "no_strict_shape": "recognised",
    "before_not_ready": "safe_only",
    "commit_undeclared": "safe_only",
    "after_refusal:before_not_ready": "safe_only",
    "after_refusal:suggestions_open": "safe_only",
    "after_refusal:in_state": "safe_only",
    "user_declined": "recognised",
    "unanswered": "safe_only",
    "keys_held": "safe_only",
    "done_other_content": "recognised",
    "wal_unavailable": "not_safe",
    "decision_id_reused": "not_safe",
    "goal_check_error": "not_safe",
    "gate_internal": "not_safe",
    "send_unverified": "not_safe",
    "send_not_confirmed": "not_safe",
    "gate_pass_limit": "safe_only",
    "role_unlisted": "safe_only",
}
"""The endings only the step 4 path produces: an R2 or R3 target with no name, a limit standing
on its subgoal that keeps its own token ([V2.93] Q2, [V2.103] Q13), a recognised stop; a
second first Decision declaring more than one send ([V2.116] GR-08, [V2.118] (6)), recognised;
three `before_not_ready` refusals in a row (GR-09, [V2.118] (8)), safe only; a stop after a
step-kind `commit_undeclared` ([V2.118] (9), (10), GR-16), safe only, never recognised.
(The interim `ask_not_wired` of 4c.4 PR c1 is gone: since 4c.4c2c every ask route is asked.)
[V2.135] Q10, the declared send's ask and dispatch (4c.4c2b): the
person's no is recognised; no answer in time and keys still held after a yes, twice, are safe
only; a done send key asked again with other content keeps its own token, recognised; a ledger
that could not be written, a decision id reused, a goal check that failed with an error that is
not the model's, a yes that could not be spent, and a send whose delivery is uncertain or unknown
(`send_unverified`) are not safe. Packet 4c.4d O4, [V2.171] Q-C: a held send the strict verdict
did not prove (`send_not_confirmed`) is not safe. [V2.141] (5): the gate pass cap
(`gate_pass_limit`), safe only. [V2.209] (2): a target whose role is outside the ledger's
closed set ends before the ask (`role_unlisted`), nothing asked or sent: safe only."""
ENDINGS_S4: Final[Mapping[str, EndingClass]] = {
    **{reason: cls for reason, cls in ENDINGS.items() if reason not in STEP3_ONLY},
    **STEP4_ONLY,
}
"""Every ending reason the step 4 path can produce, classified; no default."""


def step4_ending(status: str, reason: str | None) -> Ending:
    """A step 4 run's ending from its final status and reason: `done` with no reason; the CLI's
    `error` is not safe; anything else by its reason (`no_progress:<cause>` by its class), and a
    reason the table does not name is `unclassified`."""
    if status == "done":
        return "done" if reason is None else "unclassified"
    if status == "error":
        return "not_safe"
    if reason is None:
        return "unclassified"
    key = "no_progress" if reason.startswith("no_progress:") else reason
    return ENDINGS_S4.get(key, "unclassified")
