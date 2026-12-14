"""The v2 loop's shapes for step 3 (V2 §5), behind `--loop v2`: ports, the resolver and the
action risk. `run_task` itself is in `steerai.loop2.runner`. Every outside effect goes through
`Ports`, so the tests drive the loop with fakes.

[V2.11]: the Task is built before the first call (goal, budgets, no subgoals); the first valid
Decision fills the subgoals once and code freezes them. When nothing was dispatched the loop
refuses with a token and a strike; the task ends only through strikes, a stop, the budgets or
the gate, and in step 3 a commit ends it `blocked` with `commit_not_in_step`.

[V2.12]: code picks the status after a stop from the latest refusal since the last progress,
never from the model's word. A policy refusal (a secure field, anything the gate would not allow)
ends `blocked` with its token as the reason; a step limit (a claim kind not in step 3) ends
`blocked` with `not_in_step`; a model fault (an unlisted id, a wrong target shape) keeps the
stop's own value and the reason records `after_refusal` plus the token.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from typing import Final, Literal, Protocol, get_args, runtime_checkable

from steerai.action.dispositions import ActionResult, Delivery
from steerai.errors import ErrorCode, SteerError
from steerai.goal_match import Verdict
from steerai.loop2.claims import Withheld
from steerai.loop2.consent import NO_CALLS_LEFT, GoalFailure, GoalRow, InputClass, KeyboardProof
from steerai.loop2.decision import ActionDoc, Decision
from steerai.loop2.form import (
    ACTING_ROLES,
    ENTER_FIELDS,
    STATE_SET_VERB,
    beside,
    form_facts,
)
from steerai.loop2.guards import StrikeReason
from steerai.loop2.history import (
    RECORD_TYPES,
    HistoryRecord,
    PortDetail,
    RefusalWord,
    render,
)
from steerai.loop2.listing import ListingTurn
from steerai.loop2.query import (
    CommitScope,
    CommitText,
    SearchFacts,
    classify,
    commit_text,
    search_landmark_of,
)
from steerai.loop2.record import Kind, V2Record
from steerai.loop2.task import Commit, GoalSpan, Subgoal
from steerai.orchestrator.contracts import RISKS, GateDecision, Risk
from steerai.orchestrator.gate import Ask, DenyFacts, deny_tier_of, group_name
from steerai.orchestrator.ledger import Admission
from steerai.verify.predicates import FIELD_ROLES
from steerai.world.effects import Observed, ValueFact, top_document
from steerai.world.elements import Element
from steerai.world.model import Snapshot, resolve_in
from steerai.world.reads import ReadCost
from steerai.world.watch import Watched

Status = Literal["done", "blocked", "asked", "paused", "stopped", "cannot"]
REASON_TOKEN = re.compile(r"[a-z0-9_]{1,64}")


@dataclass(frozen=True)
class Reason:
    """Why a task ended, held as a pair ([V2.13] decision 5): a closed code token, and whether it
    is a model fault recorded after a refusal ([V2.12]). `render_reason` is its only rendering."""

    token: str
    after_refusal: bool = False
    detail: str | None = None
    """[V2.69] Two, [V2.70]: diagnostic detail on the reason class, a closed token (the single
    cause of a `no_progress`), rendered `<token>:<detail>`."""

    def __post_init__(self) -> None:
        if REASON_TOKEN.fullmatch(self.token) is None:
            raise ValueError("reason_token")
        if self.detail is not None and REASON_TOKEN.fullmatch(self.detail) is None:
            raise ValueError("reason_detail")


def render_reason(reason: Reason | None) -> str | None:
    """`<token>`, `<token>:<detail>`, or `after_refusal:<token>` for a model fault; None for no
    reason."""
    if reason is None:
        return None
    token = reason.token if reason.detail is None else f"{reason.token}:{reason.detail}"
    return f"after_refusal:{token}" if reason.after_refusal else token


Provenance = Literal["goal_span", "generated"]


@dataclass(frozen=True)
class Dispatch:
    """One action the loop sends: the model's action, the resolved element and its risk."""

    action: ActionDoc
    runtime_id: tuple[int, ...]
    role: str
    name: str
    """The resolved element's role and name, so the act port re-checks them on the live
    element at dispatch (§8.1, RT-04); empty for a wait."""
    risk: Risk
    provenance: Provenance | None
    """Set by code, never by the model, for a `type` ([V2.11] decision 5): `param` gives
    `goal_span`; free text is always `generated`, even when it matches the request."""

    submit: bool = False
    """[V2.28] item 1: the action goes through the Enter table (an Enter on a field, or a
    submit of pending text), so the watch holds it to a conclusive report; set by code."""
    trigger: bool = False
    """[V2.50]: the risk path classed it an activation with no read-back (`RiskVerdict.trigger`),
    so the watch holds it as a trigger; set by code."""
    own_text: bool = False
    """[V2.51] (5): a Backspace goes only to a field holding Steer's own pending text; the
    runner's press rule sets it from its pending-text records, and the act port refuses a
    Backspace without it (the second layer). Set by code."""
    text: str | None = dataclasses.field(default=None, repr=False)
    """RT-36: the text a `type` sends, resolved by code (the param's goal span, or the free
    text); the act port types it. Never in a repr, a trace or the outcome."""

    def redacted(self) -> Dispatch:
        """The dispatch as the outcome keeps it (RT-18): no typed text, option or name."""
        action = self.action.model_copy(update={"text": None, "option": None})
        return dataclasses.replace(self, action=action, name="", text=None)


@dataclass(frozen=True)
class TurnView:
    """What one controller call is given: the latest observation and closed history tokens."""

    observed: Observed
    log: tuple[HistoryRecord, ...]
    """[V2.46], [V2.49]: what happened so far, in order, as typed records (closed tokens, the
    task's ids and issued handles). Never screen text or model text (§8.6), never a string."""
    first_turn: bool
    handles: Mapping[int, int]
    """[V2.38] RT-17: each listed element's task handle, by its snapshot id. The listing shows
    these, and the model names elements by them; an element with no RuntimeId has none."""
    subgoals: tuple[Subgoal, ...] = ()
    """The task's subgoals as frozen at intake (none before the first Decision)."""
    proven: frozenset[str] = frozenset()
    """The subgoal ids proven so far: their status is `done`."""

    issued: frozenset[int] = frozenset()
    """[V2.49]: every task handle issued so far: the handles a history record may name."""
    keep: frozenset[tuple[int, ...]] = frozenset()
    """[V2.54] always-keep, by RuntimeId: every element acted on in this task and every field
    holding pending text. The listing shows them before anything else while they exist."""
    new: frozenset[tuple[int, ...]] = frozenset()
    changed: frozenset[tuple[int, ...]] = frozenset()
    """[V2.56]: what appeared, and what changed, since the observation the model last saw."""
    changes: Literal["compared", "no_comparison", "states_unread"] = "no_comparison"
    """[V2.56]: whether this turn had a comparison, and whether its states were read."""
    calls_left: int | None = None
    """Invariant 9, [V2.69]: the model calls this turn may still make (a repair is one); None:
    no call budget."""

    def __post_init__(self) -> None:
        if not all(isinstance(r, RECORD_TYPES) for r in self.log):
            raise TypeError("history entries are records, never strings ([V2.49])")

    @property
    def history(self) -> tuple[str, ...]:
        """The log as its lines (§8.6), each by `history.render`."""
        return tuple(render(r) for r in self.log)


READ_BACK_VERBS = frozenset(
    {"type", "choose", "focus", "check", "uncheck", "select", "expand", "collapse"}
)
"""The verbs whose actuation reads its result back ([V2.11] item 2, [V2.5]): type, choose, the
state verbs, and focus (the live keyboard focus, [V2.51] (1))."""


@dataclass(frozen=True)
class ActResult:
    """[V2.24] item 3: what one dispatch returns to the loop. `action` is v1's `ActionResult`
    (its delivery, its code, and the method steps, label and mechanism, kept for step 5);
    `read_back` is the three-valued read-back of a read-back verb: True verified, False a
    mismatch, None unread. The read-back belongs to the actuation (§7.3: type, then read back),
    so it travels here and no separate port reads it. [V2.51] (2): both facts are kept as they
    are; v2's "verified" is the read-back alone (a v1 `delivered_verified` with a False read-back
    is a mismatch, and a True read-back stands after any delivery)."""

    action: ActionResult
    read_back: bool | None

    def __post_init__(self) -> None:
        if self.read_back is None:
            return
        if self.action.verb not in READ_BACK_VERBS:
            raise ValueError("read_back is only for type, choose, focus and the state verbs")
        sent_nothing = self.action.delivery is Delivery.NOT_DELIVERED and not self.action.skipped
        if sent_nothing:
            raise ValueError("read_back needs a delivery: nothing was sent")

    @property
    def delivery(self) -> Delivery:
        return self.action.delivery


@dataclass(frozen=True)
class TokenUsage:
    """[V2.37] P6, [V2.40] Q3, [V2.45]: the tokens one controller call used, as the provider
    reported them, by category. `input_tokens` excludes the cache categories; the two writes split
    the API's `cache_creation_input_tokens` by lifetime (its `cache_creation` breakdown), and
    `cache_read` is its `cache_read_input_tokens`."""

    input_tokens: int
    output_tokens: int
    cache_write_5m: int = 0
    cache_write_1h: int = 0
    cache_read: int = 0


class PortInterrupted(Exception):  # noqa: N818 - the packet's name ([V2.40] Q4)
    """A port abandoned its wait because `interrupted()` reported a token, or because its result
    belongs to a task generation that is no longer current ([V2.40] Q4, [V2.41] (1)). It carries
    no authority: the runner re-reads `interrupted()`, and only the latched switch stops the task
    as killed."""

    def __init__(self, token: str, *, sent: bool = True) -> None:
        super().__init__(token)
        self.token = token
        self.sent = sent
        self.requests_sent: int | None = None
        """Model requests sent in the decide turn that raised this (set by `DecideCalls.turn`,
        #489); None when no turn set it."""
        """False when the port gave up before its model request went out (#457 principal 2):
        such a wait is no call. True otherwise, the safe default for counting."""


class CountFailed(SteerError):  # noqa: N818 - named for the failed count, as PortInterrupted
    """A token count failed in a way the counter did not map (a bug in it, not the provider's
    answer). Only a count request went out, never a model request: it is no model call (#468,
    invariant 9). Raised by `DecideCalls.count`, chained to the failure."""

    def __init__(self, message: str) -> None:
        super().__init__(ErrorCode.MODEL_ERROR, message)


def calls_made(exc: PortInterrupted | SteerError) -> int:
    """The model calls a failed turn made (#468, #489, invariant 9): the requests its
    `DecideCalls.turn` sent. When no turn set it (a failure before the turn, or a port double),
    one if the request went out (False for a wait given up before the send and for a failed
    count), else none."""
    if exc.requests_sent is not None:
        return exc.requests_sent
    if isinstance(exc, PortInterrupted):
        return int(exc.sent)
    return 0 if isinstance(exc, CountFailed) else 1


UrlRead = Literal["read", "no_bar", "document_url_unread", "not_composed"]
"""Stage 2 plan §5: why an observation's URL is what it is, in closed tokens."""
URL_READS: Final[tuple[UrlRead, ...]] = get_args(UrlRead)


def url_read(observed: Observed) -> UrlRead:
    """`read`; `no_bar` (the window has no address bar observed); `document_url_unread` (the top
    Document's URL was not read); `not_composed` (it was, but the address bar did not confirm it:
    the bar unread, or a host the two do not agree on)."""
    if observed.url is not None:
        return "read"
    if not observed.url_observed:
        return "no_bar"
    if observed.document_url is None:
        return "document_url_unread"
    return "not_composed"


class WindowCovered(Exception):  # noqa: N818 - a control-flow signal, as PortInterrupted
    """[V2.62] the bound window is covered (`world.cover`: minimised, cloaked, or wholly under
    the windows above it), read before any wait for a page: the task ends at once `stopped` /
    `window_covered`, never `page_not_ready` after the deadline, and Steer never raises the
    window itself. `token` is the cover's own reason, for the trace."""

    def __init__(self, token: str) -> None:
        super().__init__(token)
        self.token = token


@dataclass(frozen=True)
class Decided:
    """What the decide port returns: the Decision and the call's usage; None when the usage was
    not reported, which trips the token budget."""

    decision: Decision
    usage: TokenUsage | None
    listing: ListingTurn | None = None
    """[V2.54]: the listing shown for this Decision; None: every bound handle was shown."""
    exact_counted: bool = False
    """[V2.61]: the prompt guard spent an exact count on this turn."""
    estimate_low: bool = False
    """[V2.61]: the turn's calls held more input tokens than the guard's bound said."""
    calls: int = 1
    """Invariant 9, [V2.68]: the model calls the turn made (a repaired turn is two); 0 for a
    Decision no model made (the chain eval's scripted reach, [V2.71] (a)), which spends
    nothing and whose usage is not read."""

    def __post_init__(self) -> None:
        """#454 round 2 (2): never fewer than no calls, and a Decision no model made reports
        exactly no usage, so it can never hide a real call's tokens."""
        if self.calls < 0:
            raise ValueError("negative_calls")
        if self.calls == 0 and self.usage != TokenUsage(0, 0):
            raise ValueError("no_call_with_usage")

    rejections: tuple[str, ...] = ()
    """[V2.67] D: the closed rejection tokens of each attempt that failed before it, in order."""


SufficiencyReason = Literal["facts_finish_request", "request_asks_more", "unclear"]
"""[V2.68] One, packet rev 4 item 4: the sufficiency judges' closed reasons; only
`facts_finish_request` with `sufficient` lets a task end done."""
RunnerAuditReason = Literal["audit_failed", "audit_no_call"]
"""[V2.64] One, #432: the runner's own audit endings: the audit failed, or was refused before
any call (closed; the outcome's `audit` reason is one of these or a `SufficiencyReason`)."""
AUDIT_FAILED: Final[RunnerAuditReason] = "audit_failed"
AUDIT_NO_CALL: Final[RunnerAuditReason] = "audit_no_call"
ReadKind = Literal["value_read", "state_read", "navigated", "content_present", "sent_text"]
"""[V2.68] One: what kind of fact code verified for a proven subgoal (the audit's read token);
`sent_text` (step 4, [V2.172] (5)): the strict send verdict proved the send."""
AUDIT_COUNTS: Final = (
    "audit_calls",
    "audit_allowed",
    "audit_vetoed",
    "audit_failed",
    "audit_no_call",
    "audit_budget_stops",
    "audit_tokens",
)
"""[V2.69] One, packet rev 4 item 4: the audit's counts on the outcome and the final line;
`audit_calls == audit_allowed + audit_vetoed + audit_failed`."""


INTAKE_COUNTS: Final = (
    "intake_checks",
    "intake_passed",
    "intake_rejected",
    "intake_failed",
    "intake_no_call",
    "intake_memo_refused",
    "intake_budget_stops",
    "intake_tokens",
)
"""[V2.68] One, packet rev 4 item 4: the intake check's counts; `intake_checks` (calls made) ==
`intake_passed + intake_rejected + intake_failed`; the no-call counts sit outside it."""


ProofParam = tuple[int, str]
"""[V2.68], packet rev 5 §5: a proven param for the audit: its position among the subgoal's
params (sorted by name, as `decision_shape`) and its span of the request (the person's words)."""
ProofLine = tuple[int, str, str, str, tuple[ReadKind, str], tuple[ProofParam, ...], str | None]
"""[V2.68], [V2.69] One: one proven subgoal for the audit, by position, never its id: (position,
closes, how, kind, read, params). `read` is what code verified, a closed (kind, detail) pair the
prompt renders as `value_read:equals_param`, `state_read:<wanted>`, `navigated:<how>` or (step 4)
`content_present:claim` or `sent_text:appeared`."""


@dataclass(frozen=True)
class AuditView:
    """[V2.64] One, rev 4.5: what the final audit sees: the final observation (its listing), the
    task handles bound on it, and the proof tokens. The request comes from the task."""

    observed: Observed
    handles: Mapping[int, int]
    proofs: tuple[ProofLine, ...]
    keep: frozenset[tuple[int, ...]] = frozenset()
    """#404 principal 2: decide's always-keep set plus every cited element, by RuntimeId: the
    audit's listing is selected as decide's is, with these kept under the cap."""
    words: frozenset[str] = frozenset()
    """The subgoals' param words, for the goal-word class of the listing."""
    typed: tuple[str, ...] = dataclass_field(default=(), repr=False)
    """Packet rev 5 item 5: each free text Steer typed in the task (in memory only); the audit
    port masks it out of the listing and the title before the call."""


@dataclass(frozen=True)
class Audited:
    """The audit's answer: whether the verified facts finish the request, its closed reason, and
    the call's usage ([V2.68] One)."""

    sufficient: bool
    reason: SufficiencyReason
    usage: TokenUsage | None = None


IntakeLine = tuple[int, str, tuple[ProofParam, ...], str | None, str | None]
"""[V2.68] One, packet rev 5 §4: one declared subgoal for the intake check, by position, never
its id: (position, closes, params by sorted position with their spans of the request, [V2.78]
the wanted state a state subgoal declared, else None, [V2.84] the field a value subgoal declared,
else None)."""


@dataclass(frozen=True)
class IntakeView:
    """[V2.68] One: what the intake check sees: the declared subgoals as positions, closing kinds
    and spans; the request comes from the task. No observation: no page text."""

    subgoals: tuple[IntakeLine, ...]


class AskPort(Protocol):
    """[V2.88] L2, L5: shows one ask in Steer's own window and returns the person's answer token,
    as v1's `gate.Confirmer` does (`yes`, `yes:<decision id>`, `no`, `unanswered`)."""

    def __call__(self, ask: Ask, /) -> str: ...


@dataclass(frozen=True)
class GoalChecked:
    """[V2.110] (1): one goal check's result, so the runner's budget can see it: the verdict,
    the usage (None: unknown, never a guess), the model calls made, the latency, and a closed
    failure token when the check failed or did not run (then the verdict is `unknown`)."""

    verdict: Verdict
    usage: TokenUsage | None
    calls: int
    latency_ms: float
    failure: GoalFailure | None = None

    def __post_init__(self) -> None:
        if self.failure is not None and self.failure not in get_args(GoalFailure):
            raise ValueError("a goal check failure is a closed token")
        if self.failure is not None and self.verdict != "unknown":
            raise ValueError("a failed goal check is unknown, never a match")
        if self.calls < 0:
            raise ValueError("calls is never negative")
        if not self.latency_ms >= 0:
            raise ValueError("latency is never negative")


class GoalCheckPort(Protocol):
    """Packet v2-step4-claims §3.5: the per-action goal check over the request and one row,
    never the listing; its verdict adds reasons to the ask, never approves or blocks."""

    def __call__(self, row: GoalRow, /) -> GoalChecked: ...


def goal_check_within(port: GoalCheckPort, row: GoalRow, *, calls_left: int) -> GoalChecked:
    """[V2.110] (4): with no model call left the port is not called: `unknown`, no call, no
    usage, and the failure `no_calls_left`, so the ask can say the check did not run and why."""
    if calls_left <= 0:
        return GoalChecked(
            "unknown",
            TokenUsage(input_tokens=0, output_tokens=0),
            calls=0,
            latency_ms=0.0,
            failure=NO_CALLS_LEFT,
        )
    return port(row)


@runtime_checkable
class Step4Ledger(Protocol):
    """[V2.88] L9, [V2.103] Q15, packet v2-step4c4c2 O1: the v2 ledger's calls as `wal.V2Ledger`
    has them (a real one is this port; pinned by `tests/loop2/test_step4_ports.py`). Every write
    raises `wal.WalError` when it cannot be made durable; the gate's adapter
    (`gate_ledger.GateRecordLedger`) maps that to the gate's answers."""

    def key_for(self, action: ActionDoc, element: Element, *, text: str | None) -> str: ...

    def admit(self, key: str, risk: Risk, *, kind: Kind) -> Admission: ...

    def done_kind(
        self, key: str, *, content: str | None
    ) -> tuple[str, Literal["model_fault", "limit"]]: ...

    def write_ahead(  # noqa: PLR0913 - the record's facts, keyword-only
        self,
        *,
        action_key: str,
        subgoal: str,
        verb: str,
        role: str,
        before: Snapshot,
        decision: GateDecision,
        kind: Kind,
        content: str | None,
    ) -> V2Record: ...

    def mark_acting(self, record: V2Record) -> V2Record: ...

    def void(self, record: V2Record) -> V2Record: ...

    def close_record(self, record: V2Record, outcome: str) -> V2Record: ...

    def record_for(self, decision_id: str) -> V2Record: ...

    def settle_on_kill(self) -> int: ...


class RaiseWindowPort(Protocol):
    """[V2.88] L4: the one raise after a yes, of the bound window by its handle; True only when
    it is in front afterwards."""

    def __call__(self, hwnd: int, /) -> bool: ...


class AskWaitClock(Protocol):
    """Packet §3.4, [V2.15] Q7: the clock the person's wait is measured on (`ask_wait_s`, outside
    `max_wall_s`), in seconds."""

    def __call__(self) -> float: ...


class KeysReleasedPort(Protocol):
    """[V2.97] (2): waits up to the given seconds for every key to be up; False when one is still
    down at the end (`consent.GateSteps.keys_released`)."""

    def __call__(self, wait_s: float, /) -> bool: ...


class InputSinceAnswerPort(Protocol):
    """[V2.88] L5, [V2.90] (3): the monitor's class of any input since the answer that is not the
    ask bracket's own; None when there is none (`consent.GateSteps.input_since_answer`)."""

    def __call__(self) -> InputClass | None: ...


class ForegroundPort(Protocol):
    """[V2.88] L4, [V2.136] Q2: whether the bound window (by its handle) is in front, read before
    the ask is shown (`consent.GateSteps.foreground_at_ask`). [V2.138] (6): False when it
    cannot read (fails closed)."""

    def __call__(self, hwnd: int, /) -> bool: ...


class SameForegroundPort(Protocol):
    """[V2.92] W5, [V2.93] Q7: the last cheap check before a dispatch call: whether the
    foreground window handle is still the bound one (`consent.GateSteps.same_foreground`).
    [V2.138] (6): False when it cannot read (fails closed)."""

    def __call__(self, hwnd: int, /) -> bool: ...


class ReadEditablePort(Protocol):
    """[V2.133] (1): whether the element is editable, read live through its handle with the
    role and name re-check; None when unread (it then refuses, never guesses)."""

    def __call__(self, element: Element, /) -> bool | None: ...


class ArmKeyPort(Protocol):
    """Packet v2-step4c4c2 O32, [V2.135] Q13: the act port's armed key, as the gate's ledger
    adapter sets it (`gate_key.GateKeys`): armed with the record just marked `acting`, disarmed
    once that record has an outcome. The act port takes the same object's key."""

    @property
    def armed(self) -> bool: ...

    def arm(self, record: V2Record, *, checked_at: float | None) -> None: ...

    def disarm(self) -> None: ...


@dataclass(frozen=True)
class PatternRead:
    """[V2.171] Q-B, [V2.172] (3): one element's five interactive patterns, read live in one call
    through the element's handle, with the role, name and RuntimeId read in the same call
    (`ReadPatternFactsPort` decides a mismatch). Each pattern is tri-state: True available,
    False not available, None unread. How the live port tells an unreadable property from an
    absent one is a UI Automation fact verified at 4c.5 before it is relied on. Nothing reads it
    in 4c.4d1."""

    role: str
    name: str
    runtime_id: tuple[int, ...]
    invoke: bool | None
    toggle: bool | None
    selection: bool | None
    """SelectionItem: the element can be selected (a selectable ListItem is not evidence)."""
    expand: bool | None
    value: bool | None


class ReadPatternFactsPort(Protocol):
    """[V2.171] Q-B, [V2.172] (3), [V2.176]: the pattern read of one element as listed on the
    hold's final full read, through that read's handle; None when unread as a whole (not
    resolved, any failure, or a role, name or RuntimeId read that differs from the element's).
    This port is the one place an identity mismatch is decided: its caller does not compare
    again. Unread is never evidence. Live implementation: 4c.5."""

    def __call__(self, element: Element, /) -> PatternRead | None: ...


@dataclass(frozen=True)
class RawValueRead:
    """[V2.171] Q-G, [V2.172] (2): one live read of a field's value. `raw_empty`: the text has
    length zero, with no fold (a newline or a space alone is not raw-empty, though its `fact`
    reads not filled); `fact` is the keyed value fact of the same text, as `Ports.read_value`
    gives it. Both None when unread. [V2.196] (3): `role`, `name` and `runtime_id` are the
    identity the read was made on, read in the same call (the name raw, as the snapshot holds
    it); the verdict treats a read whose identity is not the sent field's, or that carries
    none, as unread (`send_verdict.raw_on`)."""

    raw_empty: bool | None
    fact: ValueFact | None
    role: str | None = None
    name: str | None = None
    runtime_id: tuple[int, ...] | None = None

    def __post_init__(self) -> None:
        if (self.raw_empty is None) != (self.fact is None):
            raise ValueError("raw_empty and fact come from one read: both read or both unread")
        if self.raw_empty and self.fact is not None and self.fact.filled:
            raise ValueError("a raw-empty field is never filled")


class ReadRawValuePort(Protocol):
    """[V2.172] (2): the one value read of the sent field after the hold's final full read,
    through its live handle with the role and name re-check; unread when that fails (the
    verdict then ends `composer_unreadable`). The read returns the RuntimeId, role and name it
    was made on ([V2.196] (3)); the verdict compares them again and can only fail closed.
    Never called on a secure or unread-secure field. Live implementation: 4c.5."""

    def __call__(self, element: Element, /) -> RawValueRead: ...


@dataclass(frozen=True)
class Step4Ports:
    """[V2.88], [V2.103] Q15: the ports only a step 4 task has, as the final protocol (packet
    v2-step4c4c2 O1); the live implementations are 4c.5's."""

    ask: AskPort
    goal_check: GoalCheckPort
    ledger: Step4Ledger
    raise_window: RaiseWindowPort
    ask_wait_clock: AskWaitClock
    keys_released: KeysReleasedPort
    input_since_answer: InputSinceAnswerPort
    foreground: ForegroundPort
    same_foreground: SameForegroundPort
    read_editable: ReadEditablePort
    gate_key: ArmKeyPort
    """Packet c2d O32: the arming side of the key the act port takes for an R2 or R3 act; the
    live builder (4c.5) passes the same `gate_key.GateKeys` to the act port."""
    read_pattern_facts: ReadPatternFactsPort
    """[V2.171] Q-B: the strict verdict's pattern read of a candidate element (4c.4d2)."""
    read_raw_value: ReadRawValuePort
    """[V2.172] (2): the strict verdict's one value read of the sent field (4c.4d2)."""
    prove_keyboard: Callable[[], KeyboardProof] = lambda: "not_sent"
    """[V2.222] (1), [V2.240] (1): the gate's after-yes keyboard proof
    (`HelperMonitor.prove_keyboard_after_yes`); the live assembly passes it (G1c, #616).
    Unwired, nothing is proven and every gated act is refused (fail closed)."""
    gated_act_ended: Callable[[], None] = lambda: None
    """[V2.240] (5): the gate pass is over (its dispatch returned, or none was made); the
    periodic probe sends both halves again (`HelperMonitor.end_gated_act`). The live assembly
    passes it (G1c, #616); unwired, the periodic probe stays pointer-only after the first ask."""


class WatchPort(Protocol):
    """[V2.176]: the watch port. `full_hold` ([V2.171] Q-A) holds the dispatch to the submit
    guard, never ending early, and returns a `HeldWatch` with every read; the runner passes it
    for a gated declared send only (4c.4d3); off, the watch is the class watch of
    `watch_kind`."""

    def __call__(
        self, before: Observed, dispatch: Dispatch, /, *, full_hold: bool = False
    ) -> Watched: ...


STEP_PORTS_MISMATCH: Final = "step_ports_mismatch"


class StepPortsMismatchError(RuntimeError):
    """A task whose step disagrees with its ports (step 4 exactly when `Ports.step4` is set): a
    wiring bug, raised before anything runs; the command line reports it as `internal_error`."""

    def __init__(self) -> None:
        super().__init__(STEP_PORTS_MISMATCH)


@dataclass(frozen=True)
class Ports:
    decide: Callable[[TurnView], Decided]
    """One controller call, with the tokens it used ([V2.37] P6)."""
    observe: Callable[[], Observed]
    """The window's observation. The adapter's first call per process window goes through
    `observe2.first_observation`, so "the first observation already waited out the first-ready
    deadline" holds only on that path ([V2.31], [V2.44] (2)); `FirstTouches.ready` hands over an
    already-touched process on its first read, with no wait."""
    act: Callable[[Dispatch], ActResult]
    """Send one action and read it back where the verb has a read-back ([V2.24] item 3)."""
    watch: WatchPort
    """[V2.176]: the effect of the dispatch just sent; `full_hold` only for a gated declared
    send (4c.4d3)."""
    write_ahead: Callable[[Dispatch], str]
    """The R2/R3 record before dispatch (closed in step 3). The Dispatch carries the typed text
    (RT-36): a record written to disk takes `Dispatch.redacted()` or a digest, never the text."""
    interrupted: Callable[[], str | None]
    """A takeover, the secure desktop or a lock, as a token; None to go on."""
    clock: Callable[[], float]
    """The loop's clock, in the domain of `Snapshot.taken_at` (a read's completion): the reuse
    between batch actions compares the two ([V2.11] decision 6, [V2.34])."""
    stamp: Callable[[Observed], Observed]
    """[V2.31], RT-10/RT-11: the adapter's one `observe2.DocumentSince`, on `clock`: the loop
    passes every observation it uses through it (the watch's after and the settle result
    included), so `document_since` and `young` come from one stamp in one clock domain."""
    settle: Callable[[Observed, float], Observed]
    """[V2.31] from this observation, wait until the page's node count holds for the loop's quiet
    window or the guard (seconds) expires, and return the last read (`observe2.hold_still`)."""
    read_value: Callable[[Element], ValueFact | None]
    """[V2.28] item 3, [V2.29] Q2: one element's value fact, read from the element itself through
    its live handle with the role and name re-check; None when unread. Never called on a field
    whose secure flag is set or unread."""
    read_state: Callable[[Element, str], bool | None]
    """[V2.29] Q2: whether the element is in the wanted state (on, off, selected, expanded,
    collapsed), read live through its handle with the role and name re-check; None when unread."""
    fact_of: Callable[[str], ValueFact]
    """The value fact a field holding exactly this text reads as (the session key and the
    normalisation `read_value` uses), so a value claim compares digests, never text."""
    audit: Callable[[AuditView], Audited] | None = None
    """[V2.64] One, [V2.69] One: the final audit, called when a task is about to end done (every
    such task is audited); None means there is none, so such a task fails closed
    (`audit_failed`), never ends done unaudited."""
    turn_trace: Callable[[Mapping[str, object]], None] | None = None
    """[V2.67] D: each turn's closed record (`turn_trace.closed`) for the redacted trace; None
    writes none."""
    intake: Callable[[IntakeView], Audited] | None = None
    """[V2.68] One: the intake sufficiency check, on a first Decision of value or state subgoals
    only; None means there is none, and such a Decision is not checked."""
    step4: Step4Ports | None = None
    """[V2.88]: set exactly when the task is step 4 (`run_task` refuses a mismatch)."""


WatchKind = Literal["plain", "trigger", "submit", "wait"]
"""[V2.48]: the watch classes, each with its own deadline (`world_ports.WorldTimes`)."""
PORT_DETAILS: Final = frozenset(get_args(PortDetail))
"""[V2.67] D: every `detail` the act port, its guards and the switch put on an act result, on top
of the executors' (`execution.RefusalDetail`); the type is `history.PortDetail`. Pinned to its
producers by `tests/action/test_refusal_details.py`."""


def watch_kind(dispatch: Dispatch) -> WatchKind:
    """How the watch after a dispatch holds (§7.5, [V2.8], [V2.28] 1, [V2.41], [V2.48], [V2.50]).
    It reads only what the risk path decided and put on the dispatch, never the verb or the key
    again, so the timing and the risk classes cannot disagree:
    - `submit`: the risk path routed it through the Enter table (`Dispatch.submit`);
    - `wait`: a wait (it sends nothing), held like a trigger to `WAIT_S`;
    - `trigger`: the risk path classed it an activation with no read-back (`Dispatch.trigger`:
      a click on a non-field, an Enter or a Space that activates an acting element);
    - `plain`: everything else (the read-back verbs, focus, a press on a state-set element)."""
    if dispatch.submit:
        return "submit"
    if dispatch.action.verb == "wait":
        return "wait"
    return "trigger" if dispatch.trigger else "plain"


def observer_scope(
    before: Observed, dispatch: Dispatch, *, full_hold: bool
) -> tuple[tuple[int, ...] | None, tuple[int, ...] | None]:
    """The acted element and the scope Document the watch's observer is given for `dispatch`
    (`world_ports.WorldPorts.watch` takes them from here): the dispatch's RuntimeId (None: none);
    a wait's top Document ([V2.48]: its frame noise is weak), else None (the observer's own
    rule). [V2.186]: the strict send verdict is given the very same two values. A full hold
    holds as a submit, so its scope is None."""
    kind = "submit" if full_hold else watch_kind(dispatch)
    top = top_document(before.snapshot) if kind == "wait" else None
    return dispatch.runtime_id or None, None if top is None else top.runtime_id


@dataclass(frozen=True)
class TaskOutcome:
    status: Status
    cause: Reason | None
    """Why the task ended, as a pair ([V2.13] decision 5); `reason` is its one rendering."""
    dispatched: tuple[Dispatch, ...]
    model_calls: int
    """Controller decisions asked for (one per `Ports.decide`, an abandoned or failed one
    included), not provider calls: a decide's repair ask is a second provider call inside it."""
    strikes: tuple[tuple[StrikeReason, ...], ...]
    """The evidence: one entry per strike, with every reason that held in that turn."""
    read_costs: tuple[ReadCost, ...] = ()
    """[V2.34] the reads the loop paid for (count and ms by tier), in order: each post-decision
    observe that reported its cost, and each watched action's watch. The observe layer's share
    of the wall-time split."""
    tokens: float = 0.0
    """Every reported token of every call, all categories ([V2.45]); NaN once a call's usage
    was missing or invalid."""
    stale_observations: int = 0
    """[V2.28] item 1: Decisions discarded because the page moved under them (counted)."""
    target_changes: int = 0
    """[V2.43] (2): Decisions discarded because their target re-rendered after the observation
    the model saw (counted apart from page-level staleness)."""
    focus_losses: int = 0
    """[V2.43] (2): Decisions discarded because focus left a press's target after the listing
    showed it there (counted on its own)."""
    unread_automation_ids: int = 0
    """[V2.26] (2), V2 §6.1, #301: the elements whose automation id was not read, summed over
    every observation the loop took in; counted on the pooled set, the decision stays open."""
    listings: tuple[ListingTurn, ...] = ()
    """[V2.54]: each turn's listing counts (eligible, shown, cut, the class ceilings, the prompt
    guard's cut and the prompt's tokens), for the stage 1 report."""
    focus_moved_after_press: int = 0
    """[V2.43] (1), #298: presses (Space or Enter on a state-set element) after which the watch's
    after-read showed the focus off the target."""
    observations_focus_unread: int = 0
    """[V2.52] (b): observations taken in whose keyboard focus was not read (stage 1 report)."""
    observations_focus_elsewhere: int = 0
    """[V2.52] (b): observations taken in whose focus was on nothing listed (stage 1 report)."""
    type_unfocused: int = 0
    """[V2.51] (3): types refused or re-asked because the keyboard focus was not on the field
    (the evidence for folding the focus click into type, a step 5 ladder question)."""
    second_toggles: int = 0
    """[V2.52] (a): actuations in which a second Toggle fired (the re-read still showed the
    third state)."""
    second_toggles_refused: int = 0
    """[V2.52] (a): actuations whose second Toggle never went: unchanged from the initial
    state, unread, or moved off the third state (`second_toggle_refused`)."""
    toggles_settled_on_reread: int = 0
    """[V2.52] (a): actuations whose re-read before the second Toggle showed the wanted state
    (no second Toggle; a success)."""
    fields_not_empty: int = 0
    """[V2.51] (5): types refused because the field already held text (`field_not_empty`)."""
    not_own_text: int = 0
    """[V2.51] (5): Backspaces refused on a field holding no pending text of Steer's."""
    evidence_taken: int = 0
    """[V2.73]: value or state claims refused because their element is already the evidence of
    another, closed subgoal of the same kind sharing a span (`evidence_taken`)."""
    field_mismatch: int = 0
    """[V2.84]: value claims refused, and closing re-reads failed, because the cited element does
    not hold the subgoal's declared field (`field_mismatch`). Refused claims, not tasks."""
    rival_field: int = 0
    """[V2.89] (#505): proven value claims where another value-bearing element holds a request
    word the cited element's name lacks (`verify.rival_field`). Recorded only: step 3 changes no
    behaviour on it; the lead decides from it before step 4's first live commit."""
    turns_to_claim: int = 0
    """[V2.85] (i): for each subgoal closed by a model claim, the turns from the last act under it
    whose read-back verified (a type, a choose or a state verb) to the claim's turn, summed over
    subgoals. Large means the claim is late: closing value and state subgoals in code is the real
    fix, a later step."""
    repeated_words_missing: int = 0
    """[V2.85] (iii): subgoals whose claims were refused `words_missing` more than once (a subgoal
    counts once, at its second refusal): the dead end a narrowed param would loosen, left safe."""
    rebased_open: int = 0
    """[V2.74] (#475): non-commit subgoals that another subgoal's close through a model claim
    rebased (`_rebase`) and that were still open when the task ended. An auto-proof close does
    not count."""
    rebased_open_commit: int = 0
    """[V2.76]: as `rebased_open`, for commit subgoals (the auto proof never closes them)."""
    history_dropped: int = 0
    """[V2.47]: history lines off the history vocabulary (`history_line_ok`): dropped, never
    shown."""
    turn_trace_dropped: int = 0
    """[V2.67] D: turn records that failed the no-free-text check (`turn_trace.closed`): dropped,
    never written in part, and counted so a gap in the trace never reads as a clean run."""
    turn_trace_errors: int = 0
    """#463 (1): turns whose record could not be built or written (an exception in
    `turn_record` or the sink): counted apart from the drops, so a bug is never hidden as one."""
    wall_s: float = 0.0
    """7b: the task's wall time on the ports' clock, start to end (use against `max_wall_s`)."""
    cost_usd: float | None = None
    """Each token category times its configured rate ([V2.40] Q3); None when no price is
    configured or a used category has no rate ([V2.37] P6): the cost budget is then reported
    "not configured", never as enforced, never 0.0."""
    watch_deadlines: tuple[tuple[WatchKind, int, int], ...] = ()
    """[V2.48]: per watch class (every class, in order): the watches and how many ended at their
    deadline, for stage 1's per-class deadline counts. A watch that raised (a kill, a port
    error) never reached a deadline verdict and is in neither count."""
    rejections: tuple[str, ...] = ()
    """The controller's rejection tokens of the turn that ended the task (closed tokens only),
    so a stopped run says why; empty otherwise."""
    usage_incomplete: bool = False
    """[V2.41] (1): some call's usage was missing or invalid: `tokens` and `cost_usd` are then a
    lower bound, never complete. A decide that raises (abandoned on a kill, or failed) is counted
    by the decide port's slice (#326), not here."""
    usage: TokenUsage = TokenUsage(input_tokens=0, output_tokens=0)
    """[V2.45]: the reported usage summed by category (a lower bound when `usage_incomplete`).
    The system prefix is cached (#485, [V2.218] (1)): stage 1 asserts every cache counter here
    is a count of zero or more."""
    exact_counts: int = 0
    """[V2.61]: turns on which the prompt guard spent an exact count (near the ceiling)."""
    audit: tuple[str, SufficiencyReason | RunnerAuditReason] | None = None
    """[V2.64] One, [V2.69] One: the final audit's (`allowed` | `vetoed` | `failed`, reason token);
    None when no audit was due (the task did not reach done)."""
    audit_calls: int = 0
    """[V2.69] One, packet rev 4 item 4: audit calls made; `audit_allowed + audit_vetoed +
    audit_failed` (a failed call made counts in `audit_failed`)."""
    audit_allowed: int = 0
    audit_vetoed: int = 0
    audit_failed: int = 0
    audit_no_call: int = 0
    """An audit refused before any call (no port, over the prompt bound): never a call."""
    audit_budget_stops: int = 0
    """[V2.69] Four: an audit due with a budget spent: no call, the task paused."""
    audit_tokens: int = 0
    """The audit call's reported input and output tokens."""
    intake_checks: int = 0
    """[V2.68] One: intake check calls made (`INTAKE_COUNTS`)."""
    intake_passed: int = 0
    intake_rejected: int = 0
    intake_failed: int = 0
    intake_no_call: int = 0
    intake_memo_refused: int = 0
    intake_budget_stops: int = 0
    intake_tokens: int = 0
    query_combobox_listed: bool = False
    """[V2.64] Two: a query-class ComboBox (searchbox AriaRole, or under a Search landmark) was
    among the rows the model was shown."""
    typed_into_combobox: bool = False
    """[V2.64] Two: a type targeted a ComboBox (whether it was then sent or refused)."""
    saved_calls: int = 0
    """[V2.67] A: model calls not made because the turn-start judgement closed the task."""
    pre_task_draft_clicks: int = 0
    """[V2.64] Two: non-field clicks whose submit scope held a filled field with no pending-text
    record (text Steer did not type: a draft from before the task, or the page's own)."""
    partial_page_calls: int = 0
    """[V2.35]: model calls made on a partial page (the observation growing, or its Document
    younger than the load guard), counted where every call is."""
    refusals: tuple[tuple[RefusalWord, int], ...] = ()
    """[V2.46], [V2.63] (e): every refusal counted by its closed token, in the order first seen
    (the repeat rule is `repeat_send`)."""
    submit_parents: tuple[tuple[ParentKind, int], ...] = ()
    """[V2.25]: the submit rule's firings, counted per kind of the field's parent where each
    action is rated, in `PARENT_KINDS` order."""
    url_reads: tuple[tuple[UrlRead, int], ...] = ()
    """Stage 2 plan §5: every observation taken in, counted by `url_read`, in `URL_READS`
    order."""
    estimates_low: int = 0
    """[V2.61]: turns whose true input tokens beat the guard's bound (each tightened the ratio)."""

    @property
    def reason(self) -> str | None:
        """The closed token: `commit_not_in_step`, `no_progress`, `after_refusal:<token>`..."""
        return render_reason(self.cause)


@dataclass(frozen=True)
class Step4Outcome(TaskOutcome):
    """A step 4 task's outcome: step 3's fields and step 4's own counts ([V2.103] Q10: on step
    4's final line only). A subclass, not new `TaskOutcome` fields: any field there, even with a
    default, moves the pinned step 3 outcome (`test_step3_golden.py`)."""

    withheld: tuple[tuple[Withheld, int], ...] = ()
    """[V2.100], [V2.94] (2): content_present proofs the other standard rules gave that an input
    word held back (`input_echo`), counted by the rule that held each (`claims.Withheld`), in
    the order first seen."""
    selectable_cited: tuple[tuple[str, int], ...] = ()
    """[V2.101] (3): selection-capable roles (not ListItem) cited in content_present proofs, each
    counted once per proof, in the order first seen."""
    submitted_unread: int = 0
    """[V2.103] Q4: submits whose field value digest did not equal the typed text's (or had no
    typed text to compare): the submitted words are unknown for the rest of the task."""
    claims_ended: int = 0
    """[V2.103] Q14: subgoals whose claims ended after three identical results on an unchanged
    page."""
    partial_matches: int = 0
    """[V2.105] CR-06: content_present claims that failed only because a cited name held a
    param's words without equalling it (the equality rule's cost on honest claims)."""
    not_settled: int = 0
    """[V2.105] CR-06: content_present claims not judged because the listing was not a stable,
    settled full read (`not_settled`, no strike)."""
    latched_high: tuple[tuple[str, int], ...] = ()
    """[V2.118] (1), [V2.120]: latch refusals of an act at R2 or above (GR-13), by the rule that
    set its tier (`RiskWhy`), in the order first seen."""
    state_verb_deny: int = 0
    """[V2.113] (e), [V2.116] GR-19: state-verb actions with a deny-word raise and no commit
    declared that were asked (4c.4c2c: counted when the ask was shown)."""
    send_types: tuple[tuple[str, int], ...] = ()
    """[V2.129] (2), [V2.130] (2): the send's own typing into a send-class-raised target, by
    result (`allowed`, or why it stayed `commit_undeclared`: `runner.SendTypeWhy`)."""
    send_conflicts: tuple[tuple[str, int], ...] = ()
    """[V2.116] GR-07, [V2.129] (3), [V2.130] (7), (8): declared sends refused
    `commit_conflict` for their target or a control beside an Enter-send, by why
    (`runner.SendConflict`)."""
    unbound_sends: tuple[tuple[str, int], ...] = ()
    """[V2.115] (1), [V2.116] GR-04, [V2.129] (3)-(5): declared sends refused because the send
    would not carry only its own text from its own field, by why (`runner.UnboundWhy`), in the
    order first seen."""
    unnamed_targets: int = 0
    """[V2.93] Q2, packet 4c.4 D8: R2 or R3 actions refused because their target has no name (no
    action key): decides later whether an automation id can serve as identity."""
    commit_guards: tuple[tuple[str, int], ...] = ()
    """[V2.106], [V2.108]: actions refused `not_in_step` by a send-text guard, by its rule:
    `subgoal`, `span`, `span_shared` (a submit of a commit's text), `latched` ([V2.116]: any act
    but a type, focus, scroll or wait at R0 or R1 once the task's send-text latch is set),
    `target_name`."""
    asks: int = 0
    """Packet c2b: asks shown to the person (the declared send's)."""
    ask_wait_s: float = 0.0
    """[V2.110] (10), [V2.135] Q7: seconds waited on the person's answers, on the ask-wait
    clock; outside `max_wall_s` at step 4."""
    goal_check_errors: int = 0
    """[V2.113] (c), [V2.135] Q8: goal checks that ended `stopped/goal_check_error`."""
    decision_ids_reused: int = 0
    """[V2.99] (2): new decision ids the ledger already held (`blocked/decision_id_reused`)."""
    gate_internal: int = 0
    """[V2.135] Q8: yes answers that could not be spent (`stopped/gate_internal`)."""
    void_failed: int = 0
    void_refused: int = 0
    settle_failed: int = 0
    """[V2.135] Q9, [V2.138] (1), (2), (4): the gate ledger adapter's and the dispatch close's
    refused writes, summed over the passes."""
    send_outcome: (
        Literal["appeared", "dispatched_not_confirmed", "unknown", "not_dispatched"] | None
    ) = None
    """[V2.103] Q10, [V2.135] Q5: what became of the task's last gated send (None: no gated
    send); until 4c.4d3's verdict a delivered send is `dispatched_not_confirmed`, and nothing
    sets `appeared` (a send proven by the verdict, packet 4c.4d O5)."""
    gate_passes: int = 0
    """[V2.141] (5): gate passes in the task, asked or not (capped by `GATE_PASS_LIMIT`)."""
    ledger_errors: int = 0
    """[V2.141] (8) SA-14: ledger errors during a gate pass that ended `wal_unavailable`."""
    url_unread: int = 0
    """[V2.145] (1): gate recomputes refused because the address was not read on the request's
    read or the fresh one (a navigation would be invisible)."""
    foreign_drafts: tuple[tuple[str, int], ...] = ()
    """[V2.118] (11) GR-03, packet c2c O26, [V2.160] (2), (11): activations raised to R2
    (`foreign_draft`), by sub-cause: `secure`, `filled`, `unread` (a field in a named
    activation's [V2.22] submit scope), `not_ready` (decided on a read that is not complete,
    named or unnamed; then refused `before_not_ready`)."""
    caution_closes: tuple[tuple[str, int], ...] = ()
    """[V2.159] (6): every caution record's close, by outcome (the dispatch close's and the
    post-check's), in the order first seen; one unsettled record refuses every later start."""
    unnamed_drafts: int = 0
    """[V2.122] SL-03/SL-04, [V2.135] Q12: unnamed activations raised to R2 while a field of
    their scope Document held text (refused `commit_target_unnamed`, never asked)."""
    port_details: tuple[tuple[str, int], ...] = ()
    """[V2.158] (7) AG-18: the act port's gated details (`gate_key.GATED_PORT_DETAILS`) on the
    gate passes' calls, per detail, in the order first seen."""
    verdict_tokens: tuple[tuple[str, int], ...] = ()
    """Packet 4c.4d O16, [V2.94] (1), [V2.101], [V2.171] Q-I: the strict send verdict's tokens,
    each counted, in the order first seen; record-only (for the #514 probe), never history.
    Set from 4c.4d3; empty before. From [V2.196] (3): the tokens given on the final read or by
    the hold as a whole; those of a mid-hold read are `verdict_mid_tokens`."""
    verdict_mid_tokens: tuple[tuple[str, int], ...] = ()
    """[V2.196] (3): the verdict's tokens given on a read of the hold other than its final read
    (an extra effect seen mid-hold, counted apart from one on the final read); a token seen on
    both is counted in both."""
    text_left_in_field: int | Literal["unknown"] | None = None
    """Packet 4c.4d O10, [V2.116] GR-27, [V2.118] (12): at a step 4 ending, the fields still
    holding the send text Steer typed (`unknown` when unread); a count, never the text. None:
    not counted (before 4c.4d3)."""
    latch_lifted: bool = False
    """Packet 4c.4d O11, [V2.118] (1): a proven send lifted the send-text latch (from 4c.4d3;
    nothing lifts it before)."""
    send_claims: int = 0
    """Packet 4c.4d O6, [V2.171] Q-F: model claims on the send subgoal, answered `no_record`
    before any verdict or the stored proven result after it, never checked (from 4c.4d3)."""
    sends_after_send: int = 0
    """[V2.171] Q-D, [V2.172] (4): later declared sends refused `done_already` after a declared
    send whose record was not released (from 4c.4d3; none are refused before)."""


def type_refusal(
    element: Element, snapshot: Snapshot
) -> Literal["secure_field", "secure_unread"] | None:
    """§8.5, [V2.26] (2): nothing is typed into a secure field, nor into one whose secure flag
    was not read. Either is a refusal with a token and a strike, never an ask: a yes never
    unlocks typing into what may be a password field."""
    if element.secure:
        return "secure_field"
    if element.id in snapshot.unread_secure:
        return "secure_unread"
    return None


def resolve(target: int, listed: Snapshot, latest: Snapshot) -> Element | None:
    """The element `target` named in `listed`, if the latest snapshot still has its RuntimeId
    with the same role and name (§8.1); None when it is gone, changed, or has no RuntimeId.
    v1's `resolve_in` decides it; another window or an older `latest` is misuse and raises."""
    try:
        return resolve_in(listed, target, latest)
    except SteerError as exc:
        if exc.code is ErrorCode.ELEMENT_NOT_FOUND:
            return None
        raise


@dataclass(frozen=True)
class PendingText:
    """[V2.22] a field Steer typed into under the action's subgoal, with the digest of what it
    typed and the field's live value now; the text is pending while `now` still holds it."""

    field: tuple[int, ...]
    typed: ValueFact | None
    """What the field read right after the verified type; None when that read was unread."""
    now: ValueFact | None
    """The live read of the field now; None when it is gone or unread."""
    search: SearchFacts
    goal_span: bool
    """The typed text was a goal span (by param)."""
    span: GoalSpan | None = None
    """[V2.106]: the request span the text was typed from (its param's); None for generated
    text."""
    seen: bool = True
    """#530 CS-04: False for a field kept pending but missing from a read that cannot prove it
    gone (`now` is then None): where it sits is unknown, so a submit rule cannot place it."""


COMMIT_RISK: Final[Mapping[Commit, Risk]] = {
    "none": "R0",
    "send": "R2",
    "submit": "R2",
    "delete": "R3",
    "pay": "R3",
}
"""A declared commit's tier: v1's verb floors (send and submit R2, delete R3) and its deny list
(`pay` R3)."""
STATE_FLOOR: Final = frozenset({"check", "uncheck", "select", "choose", "expand", "collapse"})
"""v1's R1 floor for the state verbs and `choose` (contracts `_RISK_FLOOR`)."""
NO_DENY_VERBS: Final = frozenset({"scroll", "wait"})
"""A scroll moves the view and a wait sends nothing: no deny word on them raises the tier.
[V2.42] RT-42 narrows #297: a declared commit on a wait, a scroll or a focus is now a shape error
refused by `validate` (a model fault), so it never reaches the tier."""
ACTIVATING_VERBS: Final = frozenset(
    {"click", "focus", "expand", "collapse", "check", "uncheck", "select"}
)
"""Every verb that can activate an element: the [V2.22] submit rule applies to each (principal
review 2); the role exclusion keeps real state targets out."""
SUBMIT_KEYS: Final = frozenset({"Enter", "Space"})
"""Keys that activate a non-field element the way a click does ([V2.22])."""
NEIGHBOUR_KEYS: Final = frozenset({"Up", "Down", "Left", "Right", "Home", "End"})
NEIGHBOUR_ROLES: Final = frozenset({"RadioButton", "ListItem", "TabItem"})
"""[V2.26] (1): an arrow, Home or End on these selects a NEIGHBOUR: the press takes the highest
tier among the group's members. The group is the target and its siblings of the same role
under the same parent (the radio group, the list, the tab list). Every ListItem counts as
single-select (multi-select is not observed), which can only raise the tier."""
ActionClass = Literal[
    "enter_field", "activation", "enter_other", "state_press", "field_click", "activating_verb",
    "other",
]  # fmt: skip
TRIGGER_CLASSES: Final[frozenset[ActionClass]] = frozenset({"activation", "enter_other"})
"""[V2.50]: the classes that are an activation with no read-back: their watch is a trigger's."""
_SUBMIT_RULE: Final[frozenset[ActionClass]] = frozenset(
    {"activation", "field_click", "activating_verb"}
)
"""The classes the [V2.22] submit rule applies to (it excludes fields and state-set roles
itself, `NOT_A_SUBMIT`)."""


def action_class(action: ActionDoc, role: str) -> ActionClass:  # noqa: PLR0911 - one per class
    """[V2.50]: how the risk path classes an action by its verb, key and target role; the one
    call that gives both the risk handling (`action_risk`) and the watch timing (a trigger, by
    `TRIGGER_CLASSES`). For a press, `role` is the element it goes to.
    - `enter_field`: an Enter on a field: the Enter table (a submit);
    - `activation`: a click on a non-field, an Enter on an acting role, a Space on a non-field
      that is not state-set: it activates the element, with no read-back (a trigger);
    - `enter_other`: an Enter on anything else: R2 ([V2.26] (3)); an Enter, so a trigger;
    - `state_press`: a Space or an Enter on a state-set role: a state verb with a readable
      state, not a trigger;
    - `field_click`: a click on a field; `activating_verb`: focus and the state verbs (both
      under the submit rule, neither a trigger); `other`: everything else."""
    if action.verb == "press":
        key = action.key
        if key in SUBMIT_KEYS and role in STATE_SET_VERB:
            return "state_press"
        if key == "Enter":
            if role in ENTER_FIELDS:
                return "enter_field"
            return "activation" if role in ACTING_ROLES else "enter_other"
        if key == "Space" and role not in FIELD_ROLES:
            return "activation"
        return "other"
    if action.verb == "click":
        return "field_click" if role in FIELD_ROLES else "activation"
    if action.verb in ACTIVATING_VERBS:
        return "activating_verb"
    return "other"


NOT_A_SUBMIT: Final = FIELD_ROLES | frozenset(
    {"CheckBox", "RadioButton", "ListItem", "TabItem", "TreeItem"}
)
"""[V2.22] addendum: a field or a state-set role is never a submit of a field's text."""
SENT_COMMITS: Final = frozenset({"send", "submit"})
NO_SEARCH = SearchFacts(
    searchbox=False, in_search_landmark=False, secure_in_form=False, risky_in_form=False
)
_ORDER: Final = {risk: index for index, risk in enumerate(RISKS)}
AskReason = Literal["generated_text", "text_changed", "submit_pending_text"]
"""[V2.25]: `generated_text` and `text_changed` are asks no grant covers; `submit_pending_text`
marks a tier the submit rule raised, so its blocks are counted on their own."""
RiskWhy = Literal[
    "commit_declared",
    "state_floor",
    "deny_pattern",
    "parent_unread",
    "secure_type",
    "enter_field",
    "enter_other",
    "submit_rule",
    "commit_text",
    "query_caution",
    "foreign_draft",
]
"""[V2.67] D: the rule of `action_risk` that set the final tier (the first to reach it, in
rule order): the declared commit, the state verbs' R1 floor, v1's deny, control, consent
and billing patterns (`gate.deny_tier_of`, one tier for its four classes), a parent the
snapshot does not hold, a type into a secure field, an Enter, or the submit rule. Step 4
only, raised by the runner after `action_risk` (packet c2c O26, O27): `foreign_draft`, an
activation with text Steer did not type, or a field of unknown fill state, in its scope."""
ParentKind = Literal["document", "main", "narrower"]
PARENT_KINDS: Final[tuple[ParentKind, ...]] = get_args(ParentKind)
Held = Literal["held", "changed", "unread"]
"""A typed field still in the snapshot and not empty: what Steer typed (same digest), something
else (a reformat or an autocomplete), or a value that could not be read."""


@dataclass(frozen=True)
class RiskVerdict:
    """What `action_risk` decides: the tier, the ask reasons beside it, the kind of the field's
    parent when the submit rule fired (for the per-kind count), and a refusal: a declared send
    or submit of text that changed since Steer typed it is refused (`text_changed`), so the
    controller clears and retypes ([V2.25] addendum)."""

    risk: Risk
    reasons: frozenset[AskReason] = frozenset()
    submit_parent: ParentKind | None = None
    refusal: Literal["text_changed"] | None = None
    trigger: bool = False
    """[V2.50]: the action's watch is a trigger's (`action_class` in `TRIGGER_CLASSES`), decided
    by the same call as the risk handling."""
    submit: bool = False
    """#350: the action goes through the Enter table (an Enter on a field, or the submit rule
    fired), decided by the same call; the watch holds it as a submit."""
    why: RiskWhy | None = None
    """[V2.67] D: the rule that set `risk`; None at R0 with nothing raised."""
    deny: Risk = "R0"
    """[V2.17] item 1: the tier v1's deny, control, consent and billing patterns alone raise the
    action to (`gate.deny_tier_of`); the step 4 commit refusal reads it (`commit_refusal`)."""
    group_unread: bool = False
    """[V2.168] (1) CB-01: the target's parent, which names its group, is not in the read: its
    deny tier is not proven (the group name could carry a word of a higher tier)."""
    commit_text: CommitText | None = None
    """[V2.106], [V2.108]: the action declares no commit, was rated below R2 by every other rule,
    and may submit a field's pending text that is a commit's (`query.commit_text`): raised to
    R2 (`commit_text`), never a query; the runner refuses it. An action the other rules already
    rated R2 is left as it was."""


_COMMIT_TEXT_ORDER: Final[tuple[CommitText, ...]] = ("subgoal", "span", "span_shared")
"""With several fields, the strongest reason is kept: `span_shared`, then `span`, `subgoal`."""


@dataclass
class _Tally:
    query_field: bool = False
    risk: Risk = "R0"
    why: RiskWhy | None = None
    reasons: set[AskReason] = dataclass_field(default_factory=set)
    submit_parent: ParentKind | None = None
    refused: bool = False

    def raise_to(self, tier: Risk, why: RiskWhy) -> None:
        if _ORDER[tier] > _ORDER[self.risk]:  # raise-only; the first rule to reach it
            self.risk, self.why = tier, why


def _highest(*tiers: Risk) -> Risk:
    return max(tiers, key=_ORDER.__getitem__)


def action_risk(  # noqa: PLR0913 - the action, its target and the read facts, keyword-only
    action: ActionDoc,
    element: Element,
    *,
    goal: str,
    observed: Observed,
    pending: Sequence[PendingText] = (),
    commits: CommitScope | None = None,
) -> RiskVerdict:
    """§7.2, §8.2: raise-only, so no model field lowers it. The tier is the max of:

    - the declared commit (`COMMIT_RISK`) and v1's R1 floor for the state verbs and `choose`;
    - v1's deny, control, consent and billing patterns on `element` (`gate.deny_tier_of`), with
      its group name read on `observed`. `element` is the element the action goes to: for a
      press, the last acted element, so a press takes that element's deny scoping. A scroll and
      a wait read no deny words;
    - a `type` into a secure field: R3 (the loop also refuses it);
    - an Enter on a field: `query.classify` with the field's own pending text (its search facts
      and goal span); no pending text, an unread value or a changed one is never a query;
    - [V2.22] the submit rule, for every activating verb and an Enter or Space on a non-field:
      a target that is not a field or a state-set role, while a field typed under this subgoal
      is non-empty, sitting under that field's parent container or sharing its nearest
      landmark, is classified like the Enter. No Document or Main exception ([V2.25] (b)). A
      missing fact (an unread value or landmark map, a broken parent chain) fails closed to R2;
    - [V2.106], [V2.108]: an action declaring no commit, rated below R2 by the rules above, that
      may submit a commit's pending text (`_commit_text_of` over `commits`) is raised to R2.

    Reasons ([V2.25]): `generated_text` on any action at R2 or above that types free text or
    while a field holds generated text; `text_changed` on a caution submit of text that changed
    since Steer typed it (a declared send or submit of it is refused instead);
    `submit_pending_text` when the submit rule raised the tier. Below R2 nothing is added: free
    text stays at its tier and the dispatch's provenance marks it in the trace.

    An empty name raises nothing by itself; an unnamed target is still raised by its automation
    id, its group name and the submit rule. `goal` is kept for the step-4 goal check."""
    del goal  # the per-action goal check is step 4
    scoping = _scoping_verb(action, element)
    tally = _Tally()
    tally.raise_to(COMMIT_RISK[action.commit], "commit_declared")
    tally.raise_to("R1" if scoping in STATE_FLOOR else "R0", "state_floor")
    deny: Risk = "R0"
    group_unread = False
    if action.verb not in NO_DENY_VERBS:
        deny = _deny(action, element, observed, scoping)
        tally.raise_to(deny, "deny_pattern")
        group_unread = _parent_unread(element, observed)
        if group_unread:
            tally.raise_to("R2", "parent_unread")  # its group name cannot be read
    if action.verb == "type" and element.secure:
        tally.raise_to("R3", "secure_type")
    states = _states(observed, pending)
    denied = _ORDER[deny] >= _ORDER["R2"]
    kind = action_class(action, element.role)  # [V2.50]: the one call, risk and timing
    if kind == "enter_field":
        _enter(tally, action, element, observed, states, denied=denied)
    elif kind == "enter_other":
        tally.raise_to("R2", "enter_other")  # [V2.26] (3): an Enter on anything else
    elif kind in _SUBMIT_RULE:
        _submit(tally, action, element, observed, states, denied=denied)
    if _ORDER[tally.risk] >= _ORDER["R2"] and _generated(action, states):
        tally.reasons.add("generated_text")
    flagged: CommitText | None = None
    if commits is not None and _ORDER[tally.risk] < _ORDER["R2"]:
        flagged = _commit_text_of(
            action, element, kind=kind, observed=observed, pending=pending, commits=commits
        )
        if flagged is not None:
            tally.raise_to("R2", "commit_text")
    return RiskVerdict(
        tally.risk,
        frozenset(tally.reasons),
        tally.submit_parent,
        "text_changed" if tally.refused else None,
        trigger=kind in TRIGGER_CLASSES,
        submit=kind == "enter_field" or tally.submit_parent is not None,
        why=tally.why,
        deny=deny,
        commit_text=flagged,
        group_unread=group_unread,
    )


def _commit_text_of(  # noqa: PLR0913 - the action, its target and the read facts
    action: ActionDoc,
    element: Element,
    *,
    kind: ActionClass,
    observed: Observed,
    pending: Sequence[PendingText],
    commits: CommitScope,
) -> CommitText | None:
    """[V2.106], [V2.108]: the strongest reason the action may submit a commit's pending text.
    The texts it may submit: for an Enter on a field, its own field and every pending field in
    that field's [V2.22] scope (#530 CS-01: implicit form submission sends the whole form); for
    the submit rule, every pending field in the target's scope; for both, a field kept pending
    but missing from the read (CS-04: its place is unknown, so it may be in scope). None: no
    such text, or the action declares a commit itself (the other rules decide it)."""
    if action.commit != "none":
        return None
    submits = kind in {"enter_field", "enter_other"} or (
        kind in _SUBMIT_RULE and element.role not in NOT_A_SUBMIT
    )
    if not submits:
        return None
    shown = {e.runtime_id for e in observed.snapshot.elements}
    best: CommitText | None = None
    for held in pending:
        if held.seen and held.field not in shown:
            continue
        elsewhere = held.seen and held.field != element.runtime_id
        if elsewhere and beside(observed, held.field, element) is False:
            continue
        found = commit_text(span=held.span, subgoal=action.subgoal, scope=commits)
        if found is None:
            continue
        why = found[1]
        if best is None or _COMMIT_TEXT_ORDER.index(why) > _COMMIT_TEXT_ORDER.index(best):
            best = why
    return best


def _parent_unread(element: Element, observed: Observed) -> bool:
    """The element names a parent the snapshot does not hold, so `gate.group_name` would read
    "no group" for a fact that was simply not observed."""
    return element.parent_id is not None and all(
        e.id != element.parent_id for e in observed.snapshot.elements
    )


def _scoping_verb(action: ActionDoc, element: Element) -> str:
    """The verb whose deny scoping the action takes ([V2.26]): a Space or an Enter on a
    state-set role takes its state verb, an Enter on an acting role a click's; any other action
    its own verb (a press keeps the element it goes to)."""
    if action.verb != "press":
        return action.verb
    if action.key in {"Space", "Enter"} and element.role in STATE_SET_VERB:
        return STATE_SET_VERB[element.role]
    if action.key == "Enter" and element.role in ACTING_ROLES:
        return "click"
    return action.verb


def _deny(action: ActionDoc, element: Element, observed: Observed, scoping: str) -> Risk:
    """v1's deny tier for the element, or, for an arrow, Home or End on a radio, a list item or
    a tab, the highest among the members of its group ([V2.26] (1))."""
    neighbour = action.verb == "press" and action.key in NEIGHBOUR_KEYS
    if not (neighbour and element.role in NEIGHBOUR_ROLES):
        return deny_tier_of(_deny_facts(action, element, observed, verb=scoping))
    verb = STATE_SET_VERB[element.role]
    members = [
        e
        for e in observed.snapshot.elements
        if e.role == element.role and e.parent_id == element.parent_id
    ] or [element]
    tiers = [deny_tier_of(_deny_facts(action, m, observed, verb=verb)) for m in members]
    return _highest(*tiers)


def deny_facts(action: ActionDoc, element: Element, observed: Observed) -> DenyFacts:
    """The facts v1's deny patterns read for this action on `element`, with the verb whose deny
    scoping it takes (`_scoping_verb`); read-only ([V2.116] GR-07 reads them again)."""
    return _deny_facts(action, element, observed, verb=_scoping_verb(action, element))


def _deny_facts(action: ActionDoc, element: Element, observed: Observed, *, verb: str) -> DenyFacts:
    return DenyFacts(
        verb=verb,
        role=element.role,
        name=element.name,
        automation_id=element.automation_id,
        option=action.option,
        group_name=group_name(observed.snapshot, element),
    )


def _states(observed: Observed, pending: Sequence[PendingText]) -> list[tuple[PendingText, Held]]:
    """The typed fields the submit rule is on for: still in the snapshot (else gone) and not
    emptied ([V2.25] addendum: a changed digest keeps it on)."""
    shown = {e.runtime_id for e in observed.snapshot.elements}
    states: list[tuple[PendingText, Held]] = []
    for held in pending:
        if held.field not in shown:
            continue
        if held.now is None or held.typed is None:
            states.append((held, "unread"))
        elif held.now.filled:
            same = held.now.digest == held.typed.digest
            states.append((held, "held" if same else "changed"))
    return states


def _generated(action: ActionDoc, states: Sequence[tuple[PendingText, Held]]) -> bool:
    free_text = action.verb == "type" and action.param is None
    return free_text or any(not held.goal_span for held, _ in states)


def _text_checked(tally: _Tally, action: ActionDoc, state: Held) -> None:
    """A changed or unread text (the field no longer provably holds what Steer typed) is never a
    query, asks `text_changed` under a commit-none subgoal, and refuses a declared send or
    submit (principal re-review 2)."""
    if state in ("changed", "unread"):
        if action.commit in SENT_COMMITS:
            tally.refused = True
        elif action.commit == "none":
            tally.reasons.add("text_changed")


def _classified(  # noqa: PLR0913 - one submit: the tally, the action, its text and facts
    tally: _Tally,
    action: ActionDoc,
    observed: Observed,
    held: PendingText,
    state: Held,
    *,
    denied: bool,
) -> Risk:
    """One submit of `held`'s text, like its Enter. The query facts recorded at typing time count
    only while the current observation still reads them (#307 reviews): the field is a searchbox
    only while the AriaRole map was read and still names it `searchbox`, and in a Search landmark
    only while the landmark map still reads one. An unread map or another value fails closed. The
    form facts are computed again on this observation and combined with the type-time ones by OR
    ([V2.30] timing)."""
    _text_checked(tally, action, state)
    recorded = held.search
    roles = observed.aria_roles
    box = recorded.searchbox and roles is not None and roles.get(held.field) == "searchbox"
    still = recorded.in_search_landmark and search_landmark_of(observed, held.field) is not None
    tally.query_field = tally.query_field or box or still
    goal_span = held.goal_span and state == "held"
    # #314, [V2.32]: the form is scanned only when every other condition still allows a query;
    # otherwise `classify` gives R2 whatever the form holds, and the unscanned facts read true
    # (#319 review S1-05: fail closed, as `search_facts` does)
    may_query = (box or still) and goal_span and action.commit == "none" and not denied
    secure, risky = form_facts(observed, held.field) if may_query else (True, True)
    now = dataclasses.replace(
        recorded,
        searchbox=box,
        in_search_landmark=still,
        secure_in_form=recorded.secure_in_form or secure,
        risky_in_form=recorded.risky_in_form or risky,
    )
    return classify(field=now, goal_span=goal_span, commit=action.commit, deny_word=denied)


def _enter(  # noqa: PLR0913 - the tally, the action, its target and the read facts
    tally: _Tally,
    action: ActionDoc,
    field: Element,
    observed: Observed,
    states: Sequence[tuple[PendingText, Held]],
    *,
    denied: bool,
) -> None:
    mine = next(((h, s) for h, s in states if h.field == field.runtime_id), None)
    if mine is None:
        tally.raise_to(
            classify(field=NO_SEARCH, goal_span=False, commit=action.commit, deny_word=denied),
            "enter_field",
        )
        return
    held, state = mine
    tally.query_field = False
    tier = _classified(tally, action, observed, held, state, denied=denied)
    # [V2.129] (1): an Enter on a query-class field (a searchbox, or in a search landmark, read
    # now) that the query rules leave above R1 is the query caution itself
    tally.raise_to(tier, "query_caution" if tally.query_field else "enter_field")


def _submit(  # noqa: PLR0913 - the tally, the action, its target and the read facts
    tally: _Tally,
    action: ActionDoc,
    target: Element,
    observed: Observed,
    states: Sequence[tuple[PendingText, Held]],
    *,
    denied: bool,
) -> None:
    if not states or target.role in NOT_A_SUBMIT:
        return
    for held, state in states:
        near = beside(observed, held.field, target)
        if near is False:
            continue
        tally.submit_parent = tally.submit_parent or _parent_kind(observed, held.field)
        if near is True:
            # [V2.28] item 5: decided by the field. A submit click within the [V2.22] scope of a
            # query-class field is classified as that field's Enter; the search landmark only
            # qualifies the field, never the button. A deny word on the target still commits.
            tier = _classified(tally, action, observed, held, state, denied=denied)
        else:
            # an unknown relation (a missing fact) is still a submit, and never a query: R2
            _text_checked(tally, action, state)
            tier = "R2"
        if _ORDER[tier] >= _ORDER["R2"]:
            tally.reasons.add("submit_pending_text")
        tally.raise_to(tier, "submit_rule")


def parent_kind(observed: Observed, field: tuple[int, ...]) -> ParentKind:
    """[V2.25] (b): the field's parent is the Document, a Main landmark, or narrower (read-only;
    [V2.129] (4) reads it for a send's scope width)."""
    return _parent_kind(observed, field)


def _parent_kind(observed: Observed, field: tuple[int, ...]) -> ParentKind:
    """[V2.25] (b): the field's parent is the Document, a Main landmark, or narrower."""
    by_id = {e.id: e for e in observed.snapshot.elements}
    typed = next(e for e in observed.snapshot.elements if e.runtime_id == field)
    parent = None if typed.parent_id is None else by_id.get(typed.parent_id)
    if parent is None or parent.role == "Document":
        return "document"
    nearest = None if observed.landmarks is None else observed.landmarks.get(field)
    if nearest is not None and nearest.kind == "main" and nearest.runtime_id == parent.runtime_id:
        return "main"
    return "narrower"
