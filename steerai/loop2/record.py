"""The v2 action key and write-ahead record ([V2.15] Q1, Q9; V2 §8.4).

The key stays v1's scheme: verb + target identity + params, so a duplicate does not depend on
the subgoal. The subgoal id is stored in the record, to bind the proof. A v2 task never resumes:
an unsettled record refuses the start and names the action.

The functions here are pure: the durable file that holds the records is `steerai.loop2.wal`
([V2.88] L9: a v2 ledger file of its own, beside v1's and never read by it).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Literal, get_args

from steerai.action.dispositions import ActionResult
from steerai.loop2.claims import Phase
from steerai.loop2.decision import ActionDoc
from steerai.loop2.history import UIA_CONTROL_TYPES
from steerai.orchestrator.contracts import GateDecision, Risk, Target
from steerai.orchestrator.ledger import Admission, action_key
from steerai.world.effects import EffectReport
from steerai.world.elements import Element
from steerai.world.model import Snapshot

NUMERIC_ROLE: Final = re.compile("0|-?[1-9][0-9]{0,9}")
"""The snapshot's role for a control type id with no name, `str(type_id)` (uia_snapshot
`_walk_cached`): a canonical decimal integer, ASCII digits only, in the signed 32-bit range of
`typedef int CONTROLTYPEID;` (UIAutomationCore.h, Windows SDK 10.0.19041.0)."""
CONTROL_TYPE_ID_RANGE: Final = range(-(2**31), 2**31)
UNLISTED: Final = "unlisted"
"""[V2.209] (1): the role a replayed record holds in place of one outside the closed set; it is
outside the set itself, so it is never written."""


def closed_role(role: str) -> bool:
    """[V2.191] (3), [V2.209]: a role is a control type's programmatic name
    (`history.UIA_CONTROL_TYPES`, what `Element.role` holds) or the numeric fallback."""
    if role in UIA_CONTROL_TYPES:
        return True
    return NUMERIC_ROLE.fullmatch(role) is not None and int(role) in CONTROL_TYPE_ID_RANGE


Kind = Literal["commit", "caution"]
"""A declared commit (send, submit, delete, pay) or a caution action (an Enter or click that falls
to commit, R2, under a commit-`none` subgoal); [V2.93] Q3 releases them differently."""
KINDS: Final = frozenset(get_args(Kind))
KeyState = Literal["done", "unsettled", "fresh"]

RELEASED: Final = frozenset({"not_delivered", "no_effect"})
"""The outcomes that release a key: nothing was sent, or a caution key's proven `none`."""
DONE: Final = frozenset({"delivered_verified", "done_already"})
"""v1's outcomes that close a key (`ledger._DONE_OUTCOMES`)."""
OUTCOMES: Final = (
    RELEASED
    | DONE
    | frozenset(
        {
            "delivery_uncertain",
            "delivered_unverified",
            "delivered",
            "weak_only",
            "unknown",
            "nothing_seen",
        }
    )
)
"""Every outcome a record may close with: the released and done ones, v1's two uncertain
deliveries (§3.4 step 11) and `close_token`'s unsettled ones."""
Finding = Literal["sent_once", "not_sent", "cannot_tell", "sent_more_than_once", "accepted_unknown"]
"""[V2.98] D: what the operator found about an unsettled record (the clear command)."""
FINDINGS: Final = frozenset(get_args(Finding))
_FINDING_OUTCOMES: Final[dict[str, str]] = {
    "sent_once": "operator_done",
    "sent_more_than_once": "operator_done",
    "accepted_unknown": "operator_accepted",
    "not_sent": "operator_released",
}
"""The outcome a record counts as in its key's state once a finding stands on it;
`cannot_tell` keeps the record's own. Never an outcome a record closes with, and never evidence
for a subgoal."""
KEY_DONE: Final = DONE | frozenset({"operator_done", "operator_accepted"})
KEY_RELEASED: Final = RELEASED | frozenset({"operator_released"})
DispatchEvent = Literal[
    "raised",
    "delivery_uncertain",
    "not_delivered",
    "delivered_unverified",
    "delivered_verified",
    "killed",
    "stopped",
    "not_delivered_stepped",
]
"""[V2.98] A: what the gate saw after `acting`, in order: each call's delivery (or that it
raised), `killed` (the kill flag seen after a call), `stopped` (the retry's check failed).
[V2.147]: `not_delivered_stepped` is a caution record's call that returned not delivered with an
executed step (a choose that sent Expand and Collapse): never the certain nothing-sent, so no
row of `CLOSINGS` holds it and `close_dispatch` closes it `unknown`."""
DISPATCH_EVENTS: Final = frozenset(get_args(DispatchEvent))


def _closings() -> dict[tuple[str, ...], str | None]:
    table: dict[tuple[str, ...], str | None] = {
        ("not_delivered", "not_delivered"): "not_delivered",
        ("not_delivered", "stopped"): "not_delivered",
        ("not_delivered", "killed"): "not_delivered",  # [V2.138] (6): certain nothing-sent
        ("not_delivered",): "not_delivered",  # [V2.141] (3): one call, not retried
    }
    for first in ((), ("not_delivered",)):
        table[(*first, "raised")] = "delivery_uncertain"
        table[(*first, "delivery_uncertain")] = "delivery_uncertain"
        table[(*first, "delivery_uncertain", "killed")] = "unknown"
        for delivered in ("delivered_unverified", "delivered_verified"):
            table[(*first, delivered)] = None
            table[(*first, delivered, "killed")] = "unknown"
    return table


CLOSINGS: Final = _closings()
"""[V2.92] W3, W4, [V2.98] A, B: every listed sequence and its close; None leaves the record
`acting` for the runner's single close with the effect's outcome."""
CAUTION_ONLY: Final = frozenset({"no_effect"})
"""[V2.93] Q3: after a real dispatch, only a caution key is released by what was observed."""
WEAK_ONLY: Final = frozenset({"focus", "own_state", "frame_changed"})
"""[V2.17] item 4: the weak signals that, alone, close a record `weak_only`."""
UNSETTLED: Final = "unsettled_action"
"""[V2.15] Q9: the start refusal's token."""
UNNAMED_TARGET: Final = "commit_target_unnamed"
"""[V2.93] Q2: the limit token for a target with no name; the runner counts it."""
KEY_PARAMS: Final = ("text", "key", "option")
"""[V2.17] item 6: the params a v2 key covers; never the subgoal or the commit."""


def executed_step(result: ActionResult) -> bool:
    """[V2.147], [V2.163]: the result holds an executed step (any whose outcome is not
    `skipped`: a pattern call, a key or a button event was attempted). The one predicate of the
    act port's before-send stop and the dispatch close's stepped event."""
    return any(step.outcome != "skipped" for step in result.steps)


def unnamed(name: str) -> bool:
    """[V2.116] GR-11, [V2.129] (9), the one unnamed predicate (the runner's limit and
    `key_for`): a name made only of whitespace, format characters (Cf, the soft hyphen among
    them), private-use (Co), combining marks (Mn, Me), unassigned code points (Cn) or the closed
    blank list (`BLANKS`) names nothing a person can see."""
    return all(
        ch.isspace() or ch in BLANKS or unicodedata.category(ch) in _INVISIBLE for ch in name
    )


_INVISIBLE: Final = frozenset({"Cf", "Co", "Mn", "Me", "Cn"})
BLANKS: Final = frozenset(chr(c) for c in (0x3164, 0x115F, 0x1160, 0xFFA0, 0x2800))
"""[V2.129] (9): letters and symbols that render blank: the Hangul fillers and the braille
blank."""


class UnnamedTargetError(ValueError):
    """[V2.93] Q2: a target with no name has no key (no position key). Its kind is a limit
    standing on the subgoal, never a world refusal: it does not clear on that page."""

    token: Final = UNNAMED_TARGET
    kind: Final = "limit"


@dataclass(frozen=True)
class V2Record:
    action_key: str
    subgoal: str
    decision_id: str
    verb: str
    role: str
    phase: Phase
    before: Snapshot
    kind: Kind
    digest: str | None
    """[V2.92] W16: the keyed digest of the content the action carries (the pending text a
    commit submits), never the text; None when it carries none."""


@dataclass(frozen=True)
class StartRefusal:
    """[V2.15] Q9: why a v2 task does not start, naming the unsettled action by closed facts."""

    token: Literal["unsettled_action"]
    verb: str
    role: str


def key_for(secret: bytes, action: ActionDoc, element: Element, *, text: str | None) -> str:
    """`ledger.action_key` over the action's verb, the element's identity (role, name,
    automation id) and the params it carries (`text`, `key`, `option`); never the subgoal or the
    commit ([V2.17] item 6). `element` is the resolved target; for a press, the element the
    press goes to (the last acted element). `text` is the resolved text, so a type by param keys
    on the span's text; with None, the action's own free text is used.

    Raises ValueError, never guesses: an unnamed target (`UnnamedTargetError`), a type
    with no text, or a resolved text other than the action's own free text."""
    if action.text is not None and text is not None and text != action.text:
        raise ValueError("the resolved text differs from the action's own text")
    resolved = text if text is not None else action.text
    if action.verb == "type" and resolved is None:
        raise ValueError("a type keys on its resolved text")
    if unnamed(element.name):
        raise UnnamedTargetError("an action key needs a named target")
    try:
        target = Target(role=element.role, name=element.name, automation_id=element.automation_id)
    except ValueError as exc:
        raise UnnamedTargetError("an action key needs a named target") from exc
    carried: dict[str, str | None] = {"text": resolved, "key": action.key, "option": action.option}
    params = {name: value for name in KEY_PARAMS if (value := carried[name]) is not None}
    return action_key(secret, action.verb, target, params)


def open_record(  # noqa: PLR0913 - the record's facts, keyword-only
    *,
    action_key: str,
    subgoal: str,
    verb: str,
    role: str,
    before: Snapshot,
    decision: GateDecision,
    kind: Kind,
    digest: str | None,
) -> V2Record:
    """Consume `decision` for `action_key` and return the record in phase `written`. Raises
    ValueError when the decision is for another key, already consumed, a block, or not a
    `confirm` (§3.4 step 8: bootstrap mode admits only a yes); a refused decision stays
    unconsumed."""
    if decision.outcome != "confirm":
        raise ValueError("the gate decision is not a confirm")
    if not decision.consume(action_key):
        raise ValueError("the gate decision is for another key or already consumed")
    return V2Record(
        action_key=action_key,
        subgoal=subgoal,
        decision_id=decision.decision_id,
        verb=verb,
        role=role,
        phase="written",
        before=before,
        kind=kind,
        digest=digest,
    )


def key_state(outcomes: Iterable[str | None]) -> KeyState:
    """[V2.93] Q3: a key's state over ALL its records, never the latest: `done` when any record
    is done, else `unsettled` when any is not released (an open record included), else `fresh`
    (every record released, or none). A released outcome never replaces an unsettled one."""
    seen = list(outcomes)
    if any(outcome in KEY_DONE for outcome in seen):
        return "done"
    if any(outcome not in KEY_RELEASED for outcome in seen):
        return "unsettled"
    return "fresh"


def caution_state(outcomes: Iterable[str | None]) -> KeyState:
    """[V2.159] (4), [V2.160] (8) CA-09: a caution key's state: `unsettled` when any of its
    records is neither done nor released (an open record included), else `fresh`; never
    `done`: a settled caution act is asked again each time, and no settled record masks an
    unsettled one."""
    settled = KEY_DONE | KEY_RELEASED
    return "unsettled" if any(o not in settled for o in outcomes) else "fresh"


def kind_admission(
    risk: Risk, kind: Kind, *, commits: Sequence[str | None], cautions: Sequence[str | None]
) -> Admission:
    """[V2.167], [V2.168] (4): the admission on a key that records of both kinds may share,
    split by kind (`commits`, `cautions`: each kind's outcomes on the key). A commit act reads
    the commit-kind records (`key_state`), and is asked again (`confirm`) while an unsettled
    caution record sits on the key. A caution act is `done` when any commit-kind record on the
    key is done (a control that sent is not acted on again by a caution act), is asked again
    (`confirm`, never `fresh`) while an UNSETTLED commit-kind record sits on the key ([V2.171]
    Q-H), else it reads the caution records (`caution_state`, never done)."""
    sent = key_state(commits)
    if kind == "caution":
        return admission(risk, sent if sent != "fresh" else caution_state(cautions))
    if sent != "done" and caution_state(cautions) == "unsettled":
        sent = "unsettled"
    return admission(risk, sent)


def record_unsettled(
    record: V2Record, outcome: str | None, commits_by_key: Mapping[str, Sequence[str | None]]
) -> bool:
    """[V2.15] Q9, [V2.93] Q4, [V2.160] (8), [V2.167] (a): a caution record is judged on its own;
    a commit record is not released and its key is unsettled over the commit-kind records of
    that key only."""
    if record.kind == "caution":
        return caution_state([outcome]) == "unsettled"
    commits = commits_by_key.get(record.action_key, ())
    return outcome not in KEY_RELEASED and key_state(commits) == "unsettled"


def commits_by_key(records: Sequence[tuple[V2Record, str | None]]) -> dict[str, list[str | None]]:
    """The commit-kind records' outcomes, by action key ([V2.167] (a))."""
    by_key: dict[str, list[str | None]] = {}
    for record, outcome in records:
        if record.kind == "commit":
            by_key.setdefault(record.action_key, []).append(outcome)
    return by_key


def start_refusal(records: Sequence[tuple[V2Record, str | None]]) -> StartRefusal | None:
    """[V2.15] Q9, [V2.93] Q4: the first record, in order, that is unsettled
    (`record_unsettled`), as a refusal; None when every record is settled."""
    by_key = commits_by_key(records)
    for record, outcome in records:
        if record_unsettled(record, outcome, by_key):
            return StartRefusal(token=UNSETTLED, verb=record.verb, role=record.role)
    return None


def finding_outcome(finding: str | None, outcome: str | None) -> str | None:
    """What a record counts as in its key's state ([V2.98] D): its own outcome, or the
    finding's once one other than `cannot_tell` stands on it."""
    if finding is None:
        return outcome
    return _FINDING_OUTCOMES.get(finding, outcome)


def close_dispatch(events: Sequence[str]) -> str | None:
    """[V2.98] A: the close the gate's adapter writes after `acting`, from what it saw. Total:
    a sequence not in `CLOSINGS` is `unknown`, never a released outcome. None: delivered, left
    `acting` for the runner. A void (no call made) is not here: the gate writes it itself."""
    return CLOSINGS.get(tuple(events), "unknown")


def close_token(report: EffectReport, *, kind: Kind, full_hold: bool) -> str:
    """The outcome a dispatched R2/R3 record closes with, from its effect ([V2.17] item 4,
    [V2.92] W15, [V2.93] Q3): `unknown` for `unknown` or any unread fact; `weak_only` for
    `focus`, `own_state` or `frame_changed` alone; `delivered` for anything else seen. Nothing
    seen: a declared commit is `delivery_uncertain` (nothing observed does not prove nothing
    was sent); a caution key is `no_effect` (released) only on a proven `none`, the after read
    taken once the whole submit hold ended (`full_hold`), else `nothing_seen` (unsettled)."""
    unknown_cause = any(token.startswith("unknown") for token in report.tokens)
    if "unknown" in report.classes or report.unread or unknown_cause:
        return "unknown"
    if report.classes == frozenset({"none"}) and not report.tokens:
        if kind == "commit":
            return "delivery_uncertain"
        return "no_effect" if full_hold else "nothing_seen"
    seen: set[str] = set(report.classes - {"none"}) | set(report.tokens)
    if not seen:
        return "unknown"  # no class and no token: nothing proves `none`
    if seen <= WEAK_ONLY:
        return "weak_only"
    return "delivered"


CAUTION_SETTLED: Final = "delivered_verified"
"""[V2.135] Q6, [V2.136] Q6: the one outcome a delivered caution record settles with."""


def close_caution(report: EffectReport, *, verified: bool) -> str:
    """[V2.136] Q6, the closed list for a delivered caution record (a state verb's or a caution
    Enter's ask): settled (`CAUTION_SETTLED`) only when its post-check `verified` (the state
    verb's wanted state read back, or the Enter table's outcome that results arrived); any other
    post-check stays unsettled with what was seen (`close_token` with no full hold, so nothing
    seen is `nothing_seen`, never the released `no_effect`: the act was delivered, so
    non-delivery is not certain). The release of a call that sent nothing is the dispatch
    close's (`close_dispatch`), never this one's."""
    if verified:
        return CAUTION_SETTLED
    return close_token(report, kind="caution", full_hold=False)


def admission(risk: Risk, state: KeyState) -> Admission:
    """Whether an action may go: R0/R1 are always `fresh` (one dispatch per key is an R2/R3 rule;
    repeats are governed by strikes, [V2.17] item 6). At R2/R3 the key's rolled-up state
    (`key_state`): `done` is `done`, `unsettled` is `confirm` (a fresh ask), `fresh` is `fresh`."""
    if risk in {"R0", "R1"} or state == "fresh":
        return "fresh"
    return "done" if state == "done" else "confirm"


def done_kind(*, same_digest: bool) -> tuple[str, Literal["model_fault", "limit"]]:
    """[V2.92] W16, [V2.93] Q6: a done key asked again. The same content digest is
    `done_already`, a model fault; another digest is a step limit with its own token and no
    strike. Never evidence that the subgoal is met."""
    if same_digest:
        return "done_already", "model_fault"
    return "done_other_content", "limit"


def on_kill(record: V2Record) -> str:
    """[V2.93] Q1, [V2.92] W4: the outcome an open record settles with when the person's kill
    is handled in-process. A `written` record never reached the dispatch call, so the kill takes
    the no-dispatch branch: `not_delivered`. An `acting` one may have dispatched: `unknown`.
    Only a process death leaves a record open (replay reads it as unsettled)."""
    return "not_delivered" if record.phase == "written" else "unknown"


def void_token(record: V2Record) -> str:
    """[V2.90] (3), [V2.92] W5, [V2.93] Q7: the gate's check before `acting`, or its second
    check after `acting` and right before the dispatch call, failed, so the dispatch is never
    called and the record closes `not_delivered` (released; the yes stays consumed). Written
    only in-process on that branch, never inferred. Raises ValueError for a closed record."""
    if record.phase not in {"written", "acting"}:
        raise ValueError("only an open record can be voided")
    return "not_delivered"
