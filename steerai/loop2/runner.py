"""`run_task`: the step-3 v2 loop (V2 §5, [V2.11], [V2.12], [V2.18], [V2.24] item 3, [V2.28]
item 3, [V2.29] Q2, [V2.37], [V2.38]), behind `--loop v2`.

One controller call per turn; its actions run as a batch while the batch rule holds. Nothing at
R2 or above is dispatched in step 3: the task ends `blocked` / `commit_not_in_step` before any
write-ahead. Every outside effect goes through `Ports`; a port error ends the task `stopped` with
a taxonomy token and the evidence kept (RT-16).

The claim checks and the `navigated` auto proof are step 3c PR B (`verify.check_claim`,
`verify.judge`, whose verdict is `verify.auto_proof`'s); the auto proof is tried on every full
observation ([V2.67] A) when there is a change signal since a subgoal's baseline (the URL
changed, or the top Document was replaced), which §7.1 requires before anything else. The
Enter table on the watch's final report and the staleness rule are PR C (`enter_outcome`,
`stale_observation`).
"""

from __future__ import annotations

import copy
import dataclasses
import hashlib
import math
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import Any, Final, Literal, NoReturn, get_args

from steerai.action.dispositions import ActionResult, Delivery
from steerai.errors import ErrorCode, SteerError
from steerai.loop2.actuate import may_retry, press_allowed, type_focus_ok
from steerai.loop2.batch import batch_continues
from steerai.loop2.claims import (
    Checked,
    CommitRecord,
    NoLandmark,
    RuntimeId,
    Sent,
    SubgoalFacts,
    Withheld,
    check_content,
    composer_digest,
)
from steerai.loop2.consent import (
    ASK_TIMEOUT_S,
    CommitToken,
    Consents,
    GateEnd,
    GateRequest,
    GateSteps,
    GoalRow,
    InputClass,
    RefusalToken,
    TextFrom,
    answers,
    commit_refusal,
    effective_commit,
    gate_pass,
    refusal_kind,
)
from steerai.loop2.controller import (
    TOKEN,
    ControllerError,
    DecideRecord,
    decision_shape,
    focus_state,
)
from steerai.loop2.decision import (
    CLAIM_CLOSES,
    NOT_IN_STEP_VERBS_BY_STEP,
    ActionDoc,
    Claim,
    Decision,
    Stop,
    SubgoalDoc,
    validate,
)
from steerai.loop2.form import (
    ACTING_ROLES,
    ENTER_FIELDS,
    STATE_SET_VERB,
    beside,
    scope_fields,
    under,
)
from steerai.loop2.gate_key import (
    COVERED_BEFORE_SEND,
    GATE_UNBOUND,
    GATED_PORT_DETAILS,
    INTERRUPTED_BEFORE_SEND,
    KEY_ALREADY_ARMED,
)
from steerai.loop2.gate_ledger import DispatchClose, GateRecordLedger, RecordFacts
from steerai.loop2.guards import (
    ActionKey,
    StrikeReason,
    Strikes,
    TurnFacts,
    Usage,
    budget_hit,
    made_progress,
    same_action,
    single_cause,
)
from steerai.loop2.history import (
    REFUSAL_TOKENS,
    ClaimResult,
    ClaimWord,
    Entered,
    FocusMovedAfterPress,
    HistoryRecord,
    LoadGuard,
    LogEntry,
    Proven,
    ProvenHow,
    RefusalWord,
    Refused,
    RunnerClaim,
    Step4Refusal,
    Vocab,
    WorldMoved,
    is_cause,
    log_role,
    record_ok,
    refused_shape,
    render,
)
from steerai.loop2.listing import ListingTurn, words_of
from steerai.loop2.loop import (
    AUDIT_COUNTS,
    AUDIT_FAILED,
    AUDIT_NO_CALL,
    COMMIT_RISK,
    INTAKE_COUNTS,
    NOT_A_SUBMIT,
    PARENT_KINDS,
    READ_BACK_VERBS,
    URL_READS,
    ActResult,
    Audited,
    AuditView,
    CountFailed,
    Dispatch,
    GoalChecked,
    IntakeLine,
    IntakeView,
    ParentKind,
    PendingText,
    PortInterrupted,
    Ports,
    ProofLine,
    Provenance,
    RawValueRead,
    ReadKind,
    Reason,
    RiskVerdict,
    RiskWhy,
    RunnerAuditReason,
    Status,
    Step4Outcome,
    Step4Ports,
    StepPortsMismatchError,
    SufficiencyReason,
    TaskOutcome,
    TokenUsage,
    TurnView,
    UrlRead,
    WatchKind,
    WindowCovered,
    action_class,
    action_risk,
    calls_made,
    deny_facts,
    goal_check_within,
    observer_scope,
    parent_kind,
    render_reason,
    type_refusal,
    url_read,
    watch_kind,
)
from steerai.loop2.query import (
    OPTION_VERBS,
    QUARANTINE_VERBS,
    TEXT_VERBS,
    CommitGuard,
    CommitScope,
    EnterOutcome,
    FieldState,
    SearchFacts,
    field_state,
    folded,
    is_send_text,
    names_send,
    query_outcome,
    search_facts,
    search_landmark_of,
    send_spans,
    spans_shared,
    top_document_replaced,
)
from steerai.loop2.record import (
    UNNAMED_TARGET,
    close_caution,
    close_token,
    closed_role,
    unnamed,
)
from steerai.loop2.send_class import (
    carries_send_word,
    money_reading,
    raised_outside_send,
    strip_send_id,
    strip_send_words,
)
from steerai.loop2.send_judge import judge_send
from steerai.loop2.send_verdict import SendVerdict
from steerai.loop2.task import UNNAMED, GoalSpan, Step, Subgoal, Task, known_params
from steerai.loop2.turn_trace import (
    ActFact,
    AskRoute,
    CarrierFact,
    Gate,
    ParamProof,
    ProofAttempt,
    ReadFacts,
    RefusalFact,
    Skipped,
    TurnTrace,
    WatchFacts,
    closed,
    detail_token,
    positional,
    turn_record,
)
from steerai.loop2.turn_trace import ReadKind as ProofRead
from steerai.loop2.verify import (
    PAGE_CARRIERS,
    URL_CARRIERS,
    CheckToken,
    Judged,
    Readers,
    _inside,  # the verifier's own ancestor walk, one definition
    check_claim,
    field_held,
    holds_words,
    judge,
    list_closed,
    rival_field,
)
from steerai.loop2.wal import WalError
from steerai.orchestrator.contracts import RISKS, GateDecision, Risk
from steerai.orchestrator.gate import Ask, DenyFacts
from steerai.orchestrator.loop import REUSE_FRESHNESS_S
from steerai.session.monitor import TAKEOVER_TOKENS
from steerai.verify.predicates import FIELD_ROLES
from steerai.world.effects import (
    EffectReport,
    Observed,
    ValueFact,
    _scope_document,  # the observer's own scope rule ([V2.3]), one definition
    _tokens,  # the observer's own token rule: one definition of a word (#334 review)
    listing_delta,
    top_document,
)
from steerai.world.elements import Element
from steerai.world.model import normalise_name
from steerai.world.observe2 import FIRST_READY_S, YOUNG_S, document_nodes
from steerai.world.reads import ReadCost
from steerai.world.watch import HeldWatch, Watched

VERIFYING_VERBS: Final = READ_BACK_VERBS - {"focus"}
"""[V2.85] (i): the verbs whose read-back is the value or state itself."""
REPEATED: Final = 2
"""[V2.85] (iii): the refusal on which a subgoal's `words_missing` counts as repeated."""
STRIKE_LIMIT: Final = 3
"""[V2.4]: the pooled set runs with a limit of 3, frozen before H7."""
CONTENT_CHANGES: Final = frozenset(
    {"revealed", "content_changed", "navigated", "url_changed_in_place", "dialog_opened", "unknown"}
)
"""[V2.105] CR-04: effect classes in which the scope's content may have changed (unknown
included: fails closed)."""
HIGHLIGHT_KEYS: Final = frozenset(
    {"Up", "Down", "Left", "Right", "PageUp", "PageDown", "Home", "End"}
)
"""#525 CR-02 and its re-review: keys that may move a selection or highlight on any target (the
next list row, another tab, the first or last option, a completion an Enter then accepts), so
the newly chosen item's name was never read. Tab stays out (a live-filter value change is filed
as its own issue)."""
SAME_RESULT_LIMIT: Final = 3
"""[V2.103] Q14: the same claim result this many times on one subgoal, with nothing changed,
ends that subgoal's claims (step 4)."""
RefusalKind = Literal["policy", "step", "model", "world"]
"""[V2.12], [V2.37] P5: every refusal replaces the latest one, whatever its kind. A policy
refusal ends `blocked` with its token; a step limit ends `blocked` with `not_in_step`; a model
fault and a `world` refusal (nothing delivered, the focus not where the press goes) keep the
stop's own value, recorded `after_refusal:<token>`."""
Moved = Literal["page", "target", "focus"]
"""[V2.43] (2): what moved after the observation the model saw."""
REFUSAL_KIND: Final[Mapping[str, RefusalKind]] = {
    "secure_field": "policy",
    "secure_unread": "policy",
    "text_changed": "policy",
    "not_in_step": "step",
    "not_delivered": "world",
    "press_not_at_focus": "world",
    "press_target_gone": "world",
    "press_target_changed": "world",
    "type_not_at_focus": "world",
    "field_not_empty": "world",
    "not_foreground": "world",
    "screen_changed_during_ask": "world",
    "composer_unreadable": "world",
    "composer_differs": "world",
    "keys_held": "world",
    "before_not_ready": "world",
    "commit_target_unnamed": "step",
    "done_other_content": "step",
    "suggestions_open": "world",
    "in_state": "world",
    "ask_empty": "model",
    "ask_with_actions": "model",
    "ask_with_stop": "model",
    "commit_cannot_apply": "model",
    "commit_conflict": "model",
    "commit_undeclared": "model",
    "desc_bad": "model",
    "done_already": "model",
    "empty_decision": "model",
    "focus_needs_field": "model",
    "id_not_listed": "model",
    "intake_insufficient": "model",
    "key_missing": "model",
    "no_strict_shape": "step",
    "send_not_typed": "model",
    "not_own_text": "model",
    "option_missing": "model",
    "page_without_param": "model",
    "param_missing": "model",
    "param_name_bad": "model",
    "param_not_span": "model",
    "param_unknown": "model",
    "repeat_send": "model",
    "state_without_param": "model",
    "stop_with_actions": "model",
    "subgoal_duplicate": "model",
    "subgoal_id_bad": "model",
    "subgoal_unknown": "model",
    "subgoals_after_first": "model",
    "subgoals_missing": "model",
    "target_missing": "model",
    "target_on_untargeted_verb": "model",
    "text_bad": "model",
    "text_missing": "model",
    "too_many_actions": "model",
    "too_many_subgoals": "model",
    "type_text_and_param": "model",
    "value_without_param": "model",
    "wanted_missing": "model",
    "wanted_not_state": "model",
    "field_missing": "model",
    "field_not_value": "model",
    "field_not_span": "model",
}
"""[V2.12], [V2.37] P5, [V2.74]: each refusal token's kind, declared for every token (no default;
a token without a kind fails a test). [V2.43]: a world fact the person-ask
step meets is `world`."""
KIND_ORDER: Final[tuple[RefusalKind, ...]] = ("policy", "step", "world", "model")
"""[V2.42] RT-29: several refusal reasons take the kind by this priority, never token order."""
CLOCK_DOMAIN_S: Final = 3600.0
"""RT-10: a snapshot stamped further than this from `Ports.clock` was stamped on another clock;
the loop refuses to compare them (the reuse age between batch actions would be meaningless)."""
LOAD_GUARD_S: Final = YOUNG_S
"""[V2.31], [V2.38] RT-24: one total per top Document, from when it was first seen: the waits
that are no strike on a growing or young page and the re-ask before giving up all end when the
Document is this old, or when the wall budget is spent. The flags are still reported after it.
The same number as a young page ([V2.35] (2)), so the two cannot drift; provisional."""
_R2: Final = RISKS.index("R2")
Identity = tuple[str, str, str]
"""[V2.11] decision 3, [V2.38] RT-03: the ledger identity (role, normalised name, automation id)."""
_ResultKey = tuple[str, str | None, tuple[ClaimWord, ...], str]
LOWERED_BY_UNDECLARED: Final = frozenset({
    "not_in_step", "controller_stop", "controller_ask", "secure_field", "secure_unread",
    "text_changed", "after_refusal:intake_insufficient", "commit_target_unnamed",
    "no_strict_shape", "user_declined", "done_other_content",
})  # fmt: skip
"""[V2.129] (10): the recognised step 4 endings (`step4_endings.ENDINGS_S4`, pinned equal by
a test); after a step-kind `commit_undeclared` none of them is reported."""
SendTypeWhy = Literal[
    "not_an_edit",
    "not_the_content",
    "money",
    "other_raise",
    "not_read_empty",
    "second_field",
    "no_send",
    "not_send_subgoal",
]
"""[V2.130] (2): why the send's own typing into a send-class-raised target stayed refused."""
DraftCause = Literal["secure", "filled", "unread", "not_ready"]
"""[V2.160] (11) CA-12: why an activation was raised to `foreign_draft`."""
SendConflict = Literal["outside_send_class", "money", "no_send_word", "control_in_scope"]
"""[V2.116] GR-07, [V2.129] (3), [V2.130] (7), (8): why a declared send's target conflicts
(`Step4Outcome.send_conflicts`)."""
UnboundWhy = Literal[
    "other_text",
    "field_unseen",
    "focus_off",
    "out_of_scope",
    "wide_scope",
    "other_field",
    "text_untracked",
]
"""[V2.115] (1), [V2.116] GR-04, [V2.129] (3)-(5): why a declared send was not bound to its own
text and field (`Step4Outcome.unbound_sends`)."""
NOT_READY_LIMIT: Final = 3
"""[V2.116] GR-09, [V2.118] (8): this many `before_not_ready` refusals in a row end the task
`before_not_ready` (unmeasured: revisit after the 4c.5 page-settle probe)."""
ASK_ROUTES: Final[Mapping[RiskWhy, AskRoute | None]] = {
    "commit_declared": "declared_send",
    "deny_pattern": "state_verb_deny",
    "query_caution": "query_caution_enter",
    "state_floor": None,
    "parent_unread": None,
    "secure_type": None,
    "enter_field": None,
    "enter_other": None,
    "submit_rule": None,
    "commit_text": None,
    "foreign_draft": "foreign_draft",
}
"""[V2.116] GR-12, [V2.118] (7), (11), [V2.129] (1): keyed by the rule that set an action's R2
tier, every `RiskWhy` a row, no default. Only the declared send, the query caution of an Enter
on a query-class field, a deny raise on a state verb that submits nothing, and an activation
with a foreign draft in its scope (GR-03) reach the ask at step 4; every other why
(parent_unread on any verb, an Enter on another role, an undeclared submit of a non-query field
or form) is refused `commit_undeclared` before any ask."""
STATE_DENY_VERBS: Final = frozenset({"check", "uncheck", "select", "choose", "expand", "collapse"})
STATE_WANTED: Final[Mapping[str, str]] = {
    "check": "on",
    "uncheck": "off",
    "select": "selected",
    "expand": "expanded",
    "collapse": "collapsed",
}
"""[V2.160] (9) CA-15: the live state each state verb sets (`act_port.WANTED`, pinned equal by
a test; the runner does not import the act port)."""
ROUTE_REASONS: Final[Mapping[AskRoute, tuple[str, ...]]] = {
    "declared_send": (),
    "state_verb_deny": ("state_verb_deny",),
    "query_caution_enter": ("query_caution",),
    "foreign_draft": ("foreign_draft",),
}
"""[V2.135] Q1, packet c2c: the closed reason a route adds to its request (the declared send adds
none: its ask carries `recipient_unchecked`); the 4c.5 console renders each token."""
GATE_ENDS: Final[Mapping[str, Reason]] = {
    "user_declined": Reason("user_declined"),
    "unanswered": Reason("unanswered"),
    "wal_unavailable": Reason("wal_unavailable"),
    "takeover": Reason("takeover"),
    "other_steer_input": Reason("other_steer_input"),
    "keys_held": Reason("keys_held"),
    "monitor_lost": Reason("monitor_lost"),
}
"""Packet c2b O14: a gate pass that ends the task, by its end token, as the task's reason (each a
literal, so the step 4 ending table is checked against it). `killed` is not here: the runner
reads the switch again and ends with its token ([V2.135] Q18)."""
DONE_SENT: Final = "delivered_verified"
"""Packet 4c.4d O5: the one close of a send record the verdict proved (done, `record.DONE`);
written only by `_Run._send_proven`."""
GATE_PASS_LIMIT: Final = 3
"""[V2.141] (5), [V2.159] (5): gate passes per task that end with no dispatch call, asked or
not; the pass that would be the fourth such ends `blocked/gate_pass_limit` (a title with a live
counter can make every recompute differ, and each pass may cost a goal call). Passes that
dispatch are bounded by the action budget. Unmeasured."""
NO_STRIKE_GATE: Final = frozenset({
    "screen_changed_during_ask", "not_foreground", "keys_held", "composer_differs",
    "composer_unreadable", "done_other_content",
})  # fmt: skip
"""[V2.141] (5), [V2.145] (2): the gate refusals that add no strike, as `before_not_ready` adds
none: the turn is neutral, so the no-progress repeat guard never sees it. `GATE_PASS_LIMIT`
replaces the repeat guard for them: a hard bound of three passes that end with no dispatch
call ([V2.159] (5)), so at most three asks and goal calls per task that end refused; passes that
dispatch are bounded by the action budget (`done_other_content` arises inside a pass and counts
toward the cap)."""
SendOutcome = Literal["appeared", "dispatched_not_confirmed", "unknown", "not_dispatched"]
"""[V2.103] Q10, [V2.135] Q5: what became of the task's last gated send; `appeared` is set only
by 4c.4d3's verdict (packet 4c.4d O5)."""
"""[V2.113] (e), [V2.129] (1): the state verbs a deny raise is asked on, never refused."""
"""[V2.103] Q14: a claim's kind and param, its result tokens and the page digest."""


@dataclass(frozen=True)
class _Typed:
    """[V2.37] P2, [V2.38] RT-03: a field Steer typed into in this task, whatever subgoal typed
    it. Keyed by RuntimeId, found again by its ledger identity under the same top Document; the
    value it read right after a verified type (None: unread, or the type was not verified), the
    query facts at type time, and the text's provenance travel with the field."""

    field: tuple[int, ...]
    identity: Identity
    scope: tuple[int, ...] | None
    """The top Document's RuntimeId at type time: a replaced Document ends the pending text."""
    typed: ValueFact | None
    search: SearchFacts
    goal_span: bool
    words: frozenset[str] = frozenset()
    """[V2.103] Q4: the typed text's words, in memory only: what a submit of this field sent
    when its value digest still equals `typed`."""
    span: GoalSpan | None = None
    """[V2.106]: the request span typed (its param's), from the type's own param; None for
    generated text. A submit of it is decided by span, never by the subgoal label."""
    landmark: RuntimeId | NoLandmark | None = None
    """§7.1 ([V2.20]): the field's nearest landmark when the text was typed, from the landmark
    map read then (`no_landmark`: it had none; None: the map or its entry was not read); the
    send record carries it (`Sent.landmark`, packet note after #522)."""
    text: str | None = None
    """The text the type sent, in memory only (never logged): what a caution Enter of this
    field shows, a span's or generated ([V2.159] (1) and the lead's ruling on #550's
    mismatch 3)."""
    empty_digest: str | None = None
    """[V2.102] SC-22, packet 4c.4d O7 (D11), [V2.176]: at step 4, `claims.composer_digest` of
    the field on the read the type was decided on, when the value read just before the type
    showed it NOT FILLED; None when that read was unread or the field read filled. Not filled
    includes a field holding only whitespace (spaces, a newline, a tab, NBSP fold to empty; a
    zero-width space reads filled); only the step 4 raw-empty read tells them apart, and the
    exemption this feeds also needs that read to be raw-empty ([V2.172] (1), (2)). In memory
    only."""


@dataclass(frozen=True)
class _Pending:
    """#335 review: a pending field as `_pending` found it: its `_Typed` record, the one element
    holding it (None: not found on a partial read, or several identity matches), and the value
    read then."""

    typed: _Typed
    element: Element | None
    value: ValueFact | None


@dataclass
class _ActCounts:
    """What the act rules saw, reported on the outcome (`TaskOutcome` has each field's rule):
    [V2.43] (1) presses after which focus left a state-set target, [V2.52] (b) observations
    with the focus unread or on nothing listed, [V2.51] (3) types not at
    the focus, [V2.52] (a) second Toggles fired, refused or settled on the re-read, [V2.51] (5)
    fields not empty and Backspaces on others' text."""

    focus_moved_after_press: int = 0
    observations_focus_unread: int = 0
    observations_focus_elsewhere: int = 0
    type_unfocused: int = 0
    second_toggles: int = 0
    second_toggles_refused: int = 0
    toggles_settled_on_reread: int = 0
    fields_not_empty: int = 0
    not_own_text: int = 0
    evidence_taken: int = 0
    field_mismatch: int = 0
    rival_field: int = 0
    turns_to_claim: int = 0
    repeated_words_missing: int = 0


@dataclass
class _ListingState:
    """[V2.54]: the handles the last Decision was shown (None: every bound handle) and each
    turn's listing counts."""

    shown: frozenset[int] | None = None
    turns: list[ListingTurn] = field(default_factory=list)
    seen: Observed | None = None
    """[V2.56]: the observation the model last saw: `new` and `changed` are against it."""


@dataclass
class _Inputs:
    """[V2.100] (1): what Steer put into the page in this task, for step 4's content check; in
    memory only, never logged ([V2.103] Q5: no resume)."""

    typed: set[str] = field(default_factory=set)
    """The words of every text typed, from the type's own text, never the subgoal label."""
    typed_unread: bool = False
    """Some type's read-back was not True: the typed words are unknown for the whole task."""
    submitted: set[str] = field(default_factory=set)
    submitted_unread: bool = False
    """[V2.103] Q4: some submit's field value digest did not equal the typed text's."""
    generated: bool = False
    """[V2.94] (2), [V2.103] Q5: generated text was typed."""


@dataclass
class _Step4Counts:
    """[V2.103] Q10: step 4's own counts, on step 4's outcome only (`Step4Outcome`)."""

    withheld: dict[Withheld, int] = field(default_factory=dict)
    selectable_cited: dict[str, int] = field(default_factory=dict)
    submitted_unread: int = 0
    claims_ended: int = 0
    partial_matches: int = 0
    not_settled: int = 0
    unnamed_targets: int = 0
    state_verb_deny: int = 0
    unbound_sends: dict[UnboundWhy, int] = field(default_factory=dict)
    send_types: dict[str, int] = field(default_factory=dict)
    send_conflicts: dict[SendConflict, int] = field(default_factory=dict)
    latched_high: dict[str, int] = field(default_factory=dict)
    asks: int = 0
    ask_wait_s: float = 0.0
    goal_check_errors: int = 0
    decision_ids_reused: int = 0
    gate_internal: int = 0
    void_failed: int = 0
    void_refused: int = 0
    settle_failed: int = 0
    send_outcome: SendOutcome | None = None
    gate_passes: int = 0
    ledger_errors: int = 0
    url_unread: int = 0
    foreign_drafts: dict[DraftCause, int] = field(default_factory=dict)
    unnamed_drafts: int = 0
    caution_closes: dict[str, int] = field(default_factory=dict)
    idle_passes: int = 0
    """[V2.159] (5): gate passes that ended with no dispatch call (what `GATE_PASS_LIMIT`
    caps)."""
    port_details: dict[str, int] = field(default_factory=dict)
    send_claims: int = 0
    """Packet 4c.4d O6, [V2.171] Q-F: model claims on a step 4 send subgoal (never checked)."""
    verdict_tokens: dict[str, int] = field(default_factory=dict)
    """Packet 4c.4d O16: every token of a not-proven send verdict given on the final read or by
    the hold as a whole, in the order first seen."""
    verdict_mid_tokens: dict[str, int] = field(default_factory=dict)
    """[V2.196] (3): every token of a not-proven send verdict given on a mid-hold read, counted
    apart from the final read's."""
    latch_lifted: bool = False
    """Packet 4c.4d O11: a proven send lifted the send-text latch."""
    sends_after_send: int = 0
    """Packet 4c.4d O12: later declared sends refused `done_already` (one send per task)."""


@dataclass(frozen=True)
class _TextAttempt:
    """[V2.129] (6): one text dispatch attempt: the field, the text's request span (None: free
    text) and its keyed digest (None: no text)."""

    field: RuntimeId
    span: GoalSpan | None
    digest: str | None


@dataclass(frozen=True)
class _Classified:
    """Packet 4c.4 C1, C2, [V2.99] (3): one action after every refusal before routing: its tier,
    whether it is a submit through the Enter table and a trigger for the watch, and whether a
    Backspace goes to Steer's own text. Built only by `_Run._classify` (an AST test), and
    `_Run._route`, the only caller of the dispatch, takes nothing else, so no path routes an
    action that was not classified (at step 4: after `consent.commit_refusal`)."""

    action: ActionDoc
    element: Element | None
    risk: Risk
    submit: bool
    trigger: bool
    own_text: bool
    reasons: tuple[str, ...] = ()
    """The verdict's ask reasons, sorted: what a gated send's request shows ([V2.135] Q1)."""
    route: AskRoute | None = None
    """Step 4, at R2 or above: the `ASK_ROUTES` route it reaches the ask by (None: below R2,
    or refused before the ask)."""
    drafts: tuple[str, ...] = ()
    """[V2.168] (2), (5): `foreign_draft` and one closed sub-cause token per cause present
    (`draft_filled`, `draft_unread`, `draft_secure`) when the act's scope holds a foreign
    draft, whichever raise made it R2; the ask shows them (rendering is 4c.5)."""
    shown: tuple[str, TextFrom] | None = None
    """[V2.168] (2), [V2.168] (6) CB-10: the text a caution Enter on a field Steer typed into
    submits, from that field's verified type (a span: `request`; generated: `agent`), held
    here so the request builder never looks it up again."""
    own_send: bool = False
    """[V2.130] (2) (e), [V2.134] note: the send's own typing let into its field; the field is
    taken (`_Run.own_send_field`) once this type was dispatched and not reported not
    delivered ([V2.160] (11) CA-21), never at classification."""


@dataclass(frozen=True)
class _GatePass:
    """Packet c2b O6, [V2.138] (2): one gate pass of a classified declared send: the request
    asked about, and the pass's own ledger adapter and dispatch close (new for every pass)."""

    classified: _Classified
    request: GateRequest
    ledger: GateRecordLedger
    close: DispatchClose
    observed: Observed
    """The read the request was built on: a recompute on another page or window differs."""
    reads: list[tuple[Observed, Element]] = field(default_factory=list)
    """[V2.141] (2): each recompute's fresh read and the target found on it, when it passed;
    the last one (after the yes) is the record's and the watch's before."""
    scope: tuple[tuple[RuntimeId, str], ...] = ()
    """[V2.160] (4) CA-04, a caution pass: the value digest (or `secure`, `unread`) of each
    field in the act's scope on the read the request was built on; closed facts, never shown
    and never the request's text. Every recompute must read the same."""


class _End(Exception):  # noqa: N818 - a control-flow signal, not an error
    """The task ends here with this status and cause."""

    def __init__(self, status: Status, cause: Reason | None) -> None:
        super().__init__(status)
        self.status = status
        self.cause = cause


@dataclass
class _Turn:
    """What one controller turn did, for the strike record."""

    action: ActionKey | None = None
    effect: EffectReport | None = None
    refused: bool = False
    ticked: bool = False
    claim_rejected: bool = False
    neutral: bool = False
    """Not a strike and not a reset ([V2.31], [V2.35] (2))."""
    sent: int = 0
    """The actions this turn dispatched."""
    stale_read: Observed | None = None
    """The world moved after the observation the model saw ([V2.42] RT-19, [V2.43] (2)): the
    staleness rule applies to this read."""
    moved: Moved = "page"
    """What moved: the page (top Document or URL), the named target, or the focus."""
    moved_after_send: bool = False
    """The world moved after a send in this turn: the turn is scored normally and the stale
    streak is left as it was, neither raised nor reset ([V2.43] confirmation)."""
    moved_handle: int | None = None
    """[V2.47]: the task handle of the element that moved (a target or the focus), if any."""
    focused: tuple[int, ...] | None = None
    """[V2.51] (3): the field a focus in this turn's batch put the focus on (read back True): a
    type after it is checked against it, not against the listing taken before it."""
    seen: Observed | None = None
    """[V2.67] D: the observation the model saw this turn."""
    shape: dict[str, Any] | None = None  # Any: JSON values (`decision_shape`)
    number: int = 0
    """[V2.67] D: the turn's number among the loop's turns, fixed when the turn is made."""
    listing: ListingTurn | None = None
    """This turn's own listing, as its decide reported it; None: unknown."""
    usage: TokenUsage | None = None
    refusals: list[RefusalFact] = field(default_factory=list)
    acts: list[ActFact] = field(default_factory=list)
    repair: bool = False
    repair_tokens: tuple[str, ...] = ()
    at: int = 0
    """[V2.67] D: the position in the batch of the action being handled."""
    ratings: dict[int, tuple[Risk, RiskWhy | None]] = field(default_factory=dict)
    """[V2.67] D: each rated action's tier and the rule that set it, by batch position."""
    facts: dict[int, dict[str, object]] = field(default_factory=dict)
    """[V2.109] (1): each rated action's commit facts, written only where they apply: `submit`
    (the action is a submit of a field's text) and `commit_text` (a send-text guard matched)."""
    traced: bool = False
    """[V2.67] D: this turn's record went to the trace port (or was dropped): once only."""
    watches: list[WatchFacts] = field(default_factory=list)
    history: list[str] = field(default_factory=list)
    proofs: list[ProofAttempt] = field(default_factory=list)
    """[V2.67] D: every proof attempt this turn, filled by the verifier's judgements."""


class _Handles:
    """[V2.38] RT-17: task-scoped listing handles. Each is bound to one RuntimeId for the whole
    task and never reassigned; a new RuntimeId (a re-rendered element) gets a new one. A handle
    takes the element's snapshot ordinal when that number was never used, else the next free
    number, so the numbers stay small. An element with no RuntimeId gets none."""

    def __init__(self) -> None:
        self.by_rid: dict[tuple[int, ...], int] = {}
        self.by_handle: dict[int, tuple[int, ...]] = {}

    def bind(self, observed: Observed) -> dict[int, int]:
        """Each element's handle, by its snapshot id, binding the RuntimeIds seen first now. A
        RuntimeId held by more than one element of the snapshot gets no handle there: the number
        could land on either (#330 review)."""
        out: dict[int, int] = {}
        shared = _shared_rids(observed)
        for element in observed.snapshot.elements:
            rid = element.runtime_id
            if not rid or rid in shared:
                continue
            if rid not in self.by_rid:
                handle = element.id
                if handle in self.by_handle:
                    handle = max(self.by_handle) + 1
                self.by_rid[rid] = handle
                self.by_handle[handle] = rid
            out[element.id] = self.by_rid[rid]
        return out

    def element(self, handle: int, observed: Observed) -> Element | None:
        """The one element the handle names in `observed`; None when it is gone or its RuntimeId
        is held by more than one element there."""
        rid = self.by_handle.get(handle)
        if rid is None:
            return None
        matches = [e for e in observed.snapshot.elements if e.runtime_id == rid]
        return matches[0] if len(matches) == 1 else None


@dataclass(frozen=True)
class _Ever:
    """[V2.38] RT-39: one type Steer sent in this task, never pruned (unlike pending text): the
    field and the words when typed by param (None: generated text, whose words are not kept).
    [V2.73]: the subgoal it was typed under is not kept; a label never decides evidence."""

    field: tuple[int, ...]
    words: str | None


@dataclass(frozen=True)
class _Proof:
    """[V2.39] (2): one param's accepted proof: the element by its task handle, read again when
    the subgoal closes."""

    handle: int
    kind: str


@dataclass(frozen=True)
class _Acted:
    """The last element acted on, for a press (§8.1: re-checked by role and name, P4)."""

    runtime_id: tuple[int, ...]
    role: str
    name: str
    document: tuple[int, ...] | None = None
    """[V2.73] (1): the outermost Document holding it when it was acted on; None: none above."""
    top: bool = False
    """That Document was the top Document then (a navigation replaces it with the new one)."""


def run_task(task: Task, ports: Ports) -> TaskOutcome:
    """Run `task` to an outcome. Between batch actions the watch's after observation is reused
    only when it is a full-tier read, stable and within v1's R0/R1 freshness limit
    (`REUSE_FRESHNESS_S`, its age `clock() - snapshot.taken_at`); otherwise the loop re-observes
    ([V2.11] decision 6). A task is step 4 exactly when its ports carry the step 4 ports; a
    mismatch raises `StepPortsMismatchError` before anything runs ([V2.88])."""
    if (task.step == 4) != (ports.step4 is not None):
        raise StepPortsMismatchError
    return _Run(task, ports).go()


def stale_observation(decided_on: Observed, now: Observed) -> bool:
    """[V2.28] item 1: the top Document was replaced or the URL changed since the observation a
    Decision was made on. Only those two facts, never the whole signature: a ticker page would
    always look stale. A fact unread on both sides is no change; read on one side only, it is a
    change (#335 review): a top Document present on one side, or a URL read on one side where
    both observe the address bar (`url_observed`, as the observer's `url` fact)."""
    old, new = top_document(decided_on.snapshot), top_document(now.snapshot)
    if (old is None) != (new is None):
        return True
    if old is not None and new is not None and old.runtime_id != new.runtime_id:
        return True
    bar = decided_on.url_observed and now.url_observed
    if bar and (decided_on.url is None) != (now.url is None):
        return True
    return decided_on.url is not None and now.url is not None and decided_on.url != now.url


def enter_outcome(
    report: EffectReport, *, before: Observed, after: Observed, typed_field: FieldState
) -> EnterOutcome:
    """[V2.28] item 1, [V2.21]-[V2.24]: the Enter table, evaluated once on the watch's final
    report of a submit (the watch held it to a conclusive report). The text is carried by a URL,
    title or heading carrier, or by the results beside a URL carrier ([V2.29] Q1)."""
    carried = bool(report.carriers & (URL_CARRIERS | PAGE_CARRIERS))  # results alone: none
    return query_outcome(
        report,
        text_carried=carried,
        typed_field=typed_field,
        top_replaced=top_document_replaced(before, after),
    )


class _Run:
    def __init__(self, task: Task, ports: Ports) -> None:  # noqa: PLR0915 - the run's state, one field each
        self.task = task
        self.ports = ports
        self.subgoals: tuple[Subgoal, ...] = task.subgoals
        self.frozen = bool(task.subgoals)
        self.proven: set[str] = set()
        self.log: list[HistoryRecord] = []
        """[V2.46]: action entries and history events, in order (`TurnView.log`)."""
        self.history_dropped = 0
        """[V2.47]: lines that failed the history pattern (`_note`)."""
        self.counts = _ActCounts()
        self.listing = _ListingState()
        self.dispatched: list[Dispatch] = []
        self.model_calls = 0
        self.tokens = 0.0
        self.by_category = [0, 0, 0, 0, 0]
        """[V2.40] Q3, [V2.45]: input, output, 5-minute write, 1-hour write and read, over every
        reported call."""
        self.usage_incomplete = False
        self.watch_counts: dict[WatchKind, list[int]] = {k: [0, 0] for k in get_args(WatchKind)}
        """[V2.48]: per class, the watches and those that ended at their deadline."""
        self.exact_counts = 0
        self.estimates_low = 0
        """[V2.61]: turns with an exact count; turns whose bound was low."""
        self.rejections: tuple[str, ...] = ()
        """The shakedown's #3: the last rejected turn's closed tokens, for the final line."""
        self.strikes = Strikes(STRIKE_LIMIT)
        self.strike_log: list[tuple[StrikeReason, ...]] = []
        self.strike_words: list[frozenset[str]] = []
        """[V2.69] Two: each strike's refusal tokens, beside `strike_log`, for the single cause."""
        self.refusal: tuple[RefusalKind, str] | None = None
        self.typed: list[_Typed] = []
        self.pending: list[_Pending] = []
        """#335 review: the pending fields as the last `_pending` found them, for row 2."""
        self.baselines: dict[str, Observed] = {}
        self.first: Observed | None = None
        self.first_full: Observed | None = None
        """[V2.72]: the task's first full observation, every subgoal's baseline."""
        self.rebased: set[str] = set()
        """[V2.74] (#475): the non-commit subgoals another subgoal's close through a model claim
        rebased (`_rebase`); `rebased_open` counts those still open when the task ends. An auto
        proof's close rebases too, but is not counted: no claim order decided it."""
        self.rebased_commit: set[str] = set()
        """[V2.76]: as `rebased`, for commit subgoals."""
        self.last_acted: _Acted | None = None
        self.batch_last: tuple[ActionKey, EffectReport] | None = None
        self.fresh: dict[tuple[int, ...], ValueFact | None] = {}
        self.started = ports.clock()
        self.turn = _Turn()
        self.turns = 0
        self.verified_at: dict[str, int] = {}
        """[V2.85] (i): each subgoal's turn of the last act under it with a verified read-back."""
        self.words_missing: dict[str, int] = {}
        """[V2.85] (iii): how many claims on each subgoal were refused `words_missing`."""
        """[V2.67] D: the turns the loop opened (its trace's turn numbers), never the calls."""
        self.turn_trace_dropped = 0
        """[V2.67] D: turn records the no-free-text check dropped."""
        self.turn_trace_errors = 0
        """#463 (1): turns whose record could not be built or written."""
        self.read_costs: list[ReadCost] = []
        self.reasked: set[tuple[int, ...]] = set()
        """[V2.38] RT-12: the top Documents already re-asked on (once per Document)."""
        self.handles = _Handles()
        self.ever: list[_Ever] = []
        self.proofs: dict[str, dict[str, _Proof]] = {}
        """[V2.39] (2): per value or state subgoal, the accepted proof of each param."""
        self.stale_streak = 0
        """[V2.28] item 1: stale observations in a row; the second is a strike."""
        self.stale_count = 0
        """Stale observations in the task, reported on the outcome."""
        self.standing: dict[str, list[tuple[RefusalKind, str, int]]] = {}
        """[V2.42] RT-30: per subgoal, the policy and step-limit refusals that stand until it is
        proven (kind, token, order); a proven subgoal's entries are ignored at the stop."""
        self.refused_seq = 0
        self.target_changes = 0
        """[V2.43] (2): targets re-rendered after the observation the model saw."""
        self.focus_losses = 0
        """[V2.43] (2): focus moved off a press's target after the listing showed it there."""
        self.unread_aids = 0
        self.proven_how: dict[str, ProvenHow] = {}
        """[V2.64] One: how each subgoal was proven (a claim, or the auto proof's token)."""
        self.audit: tuple[str, SufficiencyReason | RunnerAuditReason] | None = None
        """[V2.64] One: the final audit's outcome and reason, when it ran."""
        self.audit_counts: dict[str, int] = dict.fromkeys(AUDIT_COUNTS, 0)
        """[V2.69] One, packet rev 4 item 4: the audit's counts (`_audit`)."""
        self.intake_counts: dict[str, int] = dict.fromkeys(INTAKE_COUNTS, 0)
        """[V2.68] One, packet rev 4 item 4: the intake check's counts (`_intake_passes`)."""
        self.intake_memo: dict[str, bool] = {}
        """Packet rev 5 item 1 (P4): each declared set's verdict by its digest, passed or
        rejected; a set already judged makes no new call."""
        self.free_texts: list[str] = []
        """Packet rev 5 item 5: the free text of each `type` Steer sent with `text` (not a
        param), kept in memory only, masked out of the audit's view."""
        self.query_combobox_listed = False
        self.typed_into_combobox = False
        """[V2.64] Two: the two ComboBox facts of the task, no judgement."""
        """#301: unread automation ids over every observation taken in (`_in_domain`)."""
        self.partial_page_calls = 0
        self.judged: Observed | None = None
        """§7.1: the last read the auto proof judged (`_auto_proofs`)."""
        self.saved_calls = 0
        """[V2.67] A: turns the turn-start judgement closed the task, so no model call was made."""
        self.next_read: ProofRead = "turn_start"
        """[V2.67] D: what the next turn-start judgement runs on (`_stale` marks a re-read)."""
        self.pre_task_draft_clicks = 0
        """[V2.64] Two: counted at each non-field click (`_pre_task_draft`)."""
        """[V2.35]: model calls made on a growing or young observation (`_decide`)."""
        self.refusal_counts: dict[RefusalWord, int] = {}
        """[V2.46], [V2.63] (e): every refusal by its token (`_refuse`)."""
        self.send_latched = False
        self.own_send_field: RuntimeId | None = None
        """[V2.130] (2) (e): the one field the send's own typing was let into."""
        self.text_log: list[_TextAttempt] = []
        """[V2.129] (6): every text dispatch attempt of the task (`_log_text`)."""
        self.multi_send = 0
        self.undeclared_seen = False
        """[V2.129] (10): a step-kind `commit_undeclared` was refused in this task."""
        self.not_ready_streak = 0
        """[V2.116] GR-09: `before_not_ready` refusals in a row; reset by a dispatch or a ready
        read."""
        """[V2.116] GR-08: first Decisions refused for declaring more than one send."""
        """[V2.116]: the task's send-text latch (`_latch`); held for the rest of the task."""
        self.commit_guards: dict[CommitGuard, int] = {}
        """[V2.106], [V2.108]: each `not_in_step` a send-text guard gave, by its rule; internal
        (the model sees `not_in_step`), on step 4's outcome only (a `TaskOutcome` field moves
        the pinned step 3 outcome)."""
        self.submit_parents: dict[ParentKind, int] = dict.fromkeys(PARENT_KINDS, 0)
        """[V2.25]: the submit rule's firings by the field's parent kind (`_risk`)."""
        self.url_reads: dict[UrlRead, int] = dict.fromkeys(URL_READS, 0)
        """Stage 2 plan §5: every observation taken in, by why its URL is what it is."""
        self.inputs = _Inputs()
        """[V2.100] (1): step 4's input words (filled at step 4 only)."""
        self.step4 = _Step4Counts()
        self.same_result: dict[str, tuple[_ResultKey, int]] = {}
        """[V2.103] Q14: per subgoal, its last claim result with the page digest, and how many
        times in a row it came back so (step 4)."""
        self.unknown_at: tuple[int, int] | None = None
        """The action whose submit last made the submitted words unknown (counted once)."""
        self.page_kinds: dict[str, str] = {}
        """#525 CR-08: the claim kind that closed a page subgoal, when not navigated (step 4)."""
        self.claims_ended: set[str] = set()
        """[V2.103] Q14: the subgoals whose claims the loop guard ended (step 4)."""
        self.raw_left: RawValueRead | None = None
        """Packet 4c.4d O10: the sent field's raw value read after the hold (None: none made)."""
        self.sent_unreleased = False
        """Packet 4c.4d O12: a declared send's dispatch call was made and its record was not
        released; any later declared send in the task is refused (`_sent_already`)."""
        self.verdicts: dict[str, tuple[str, SendVerdict]] = {}
        """Packet 4c.4d O1: each held declared send's verdict with its subgoal, by the record's
        action key, computed once at the end of its hold; in memory only."""
        self.consents = Consents()
        """[V2.15] Q6: the task's yes answers, one per ask, each spent once (step 4)."""
        self._muted: list[str] | None = None
        self.record_open: Callable[[], bool] = lambda: False
        """Packet c2c: whether the last gate pass's record is still acting: no pass starts while
        it is (a caution record closes after its post-check, before the next pass)."""
        """Packet c2b O12: while a gated send is classified again (`_quiet`), its refusals are
        collected here instead of recorded."""

    # ---- the outcome ----------------------------------------------------------------------

    def go(self) -> TaskOutcome:
        try:
            self._loop()
        except _End as end:
            status, cause = self._lowered(end.status, end.cause)
            return self._outcome(status, cause)
        except PortInterrupted:
            return self._after_port_interrupt()
        except WindowCovered:  # [V2.62]: covered, read before any wait for a page
            return self._outcome("stopped", Reason("window_covered"))
        except NotImplementedError:  # packet §7: a later step's stub never falls through
            return self._outcome("stopped", Reason("internal_stub_reached"))
        except (SteerError, ControllerError) as exc:  # RT-16: a port failed; keep the evidence
            code = exc.code.value if isinstance(exc.code, ErrorCode) else exc.code
            return self._outcome("stopped", Reason(f"port_{code}"[:64]))
        raise AssertionError("the loop ends only through _End")  # pragma: no cover

    def _after_port_interrupt(self) -> TaskOutcome:
        """[V2.40] Q4: `PortInterrupted` has no authority. The switch is read again: latched, the
        task stops with its token; not latched, the port failed (`interrupted_unlatched`)."""
        try:
            self._check_interrupt()
        except _End as end:
            return self._outcome(end.status, end.cause)
        return self._outcome("stopped", Reason("port_interrupted_unlatched"))

    def _outcome(self, status: Status, cause: Reason | None) -> TaskOutcome:
        self._trace_turn()  # [V2.67] D: the turn the task ended in, before its counts
        outcome = TaskOutcome(
            status=status,
            cause=cause,
            wall_s=self.ports.clock() - self.started,
            dispatched=tuple(d.redacted() for d in self.dispatched),
            model_calls=self.model_calls,
            strikes=tuple(self.strike_log),
            tokens=self.tokens,
            cost_usd=self._cost(),
            usage_incomplete=self.usage_incomplete,
            watch_deadlines=tuple((k, w, d) for k, (w, d) in self.watch_counts.items()),
            rejections=self.rejections,
            usage=TokenUsage(*self.by_category),
            exact_counts=self.exact_counts,
            estimates_low=self.estimates_low,
            read_costs=tuple(self.read_costs),
            stale_observations=self.stale_count,
            target_changes=self.target_changes,
            focus_losses=self.focus_losses,
            unread_automation_ids=self.unread_aids,
            url_reads=tuple(self.url_reads.items()),
            audit=self.audit,
            **self.audit_counts,
            **self.intake_counts,
            query_combobox_listed=self.query_combobox_listed,
            typed_into_combobox=self.typed_into_combobox,
            partial_page_calls=self.partial_page_calls,
            pre_task_draft_clicks=self.pre_task_draft_clicks,
            saved_calls=self.saved_calls,
            refusals=tuple(self.refusal_counts.items()),
            submit_parents=tuple(self.submit_parents.items()),
            history_dropped=self.history_dropped,
            turn_trace_dropped=self.turn_trace_dropped,
            turn_trace_errors=self.turn_trace_errors,
            listings=tuple(self.listing.turns),
            focus_moved_after_press=self.counts.focus_moved_after_press,
            observations_focus_unread=self.counts.observations_focus_unread,
            observations_focus_elsewhere=self.counts.observations_focus_elsewhere,
            type_unfocused=self.counts.type_unfocused,
            second_toggles=self.counts.second_toggles,
            second_toggles_refused=self.counts.second_toggles_refused,
            toggles_settled_on_reread=self.counts.toggles_settled_on_reread,
            fields_not_empty=self.counts.fields_not_empty,
            not_own_text=self.counts.not_own_text,
            evidence_taken=self.counts.evidence_taken,
            field_mismatch=self.counts.field_mismatch,
            rival_field=self.counts.rival_field,
            turns_to_claim=self.counts.turns_to_claim,
            repeated_words_missing=self.counts.repeated_words_missing,
            rebased_open=len(self.rebased - self.proven),
            rebased_open_commit=len(self.rebased_commit - self.proven),
        )
        if self.task.step != 4:
            return outcome
        fields = {f.name: getattr(outcome, f.name) for f in dataclasses.fields(TaskOutcome)}
        return Step4Outcome(
            **fields,
            withheld=tuple(self.step4.withheld.items()),
            selectable_cited=tuple(self.step4.selectable_cited.items()),
            submitted_unread=self.step4.submitted_unread,
            claims_ended=self.step4.claims_ended,
            partial_matches=self.step4.partial_matches,
            not_settled=self.step4.not_settled,
            unnamed_targets=self.step4.unnamed_targets,
            state_verb_deny=self.step4.state_verb_deny,
            unbound_sends=tuple(self.step4.unbound_sends.items()),
            send_types=tuple(self.step4.send_types.items()),
            send_conflicts=tuple(self.step4.send_conflicts.items()),
            latched_high=tuple(self.step4.latched_high.items()),
            commit_guards=tuple(self.commit_guards.items()),
            asks=self.step4.asks,
            ask_wait_s=self.step4.ask_wait_s,
            goal_check_errors=self.step4.goal_check_errors,
            decision_ids_reused=self.step4.decision_ids_reused,
            gate_internal=self.step4.gate_internal,
            void_failed=self.step4.void_failed,
            void_refused=self.step4.void_refused,
            settle_failed=self.step4.settle_failed,
            send_outcome=self.step4.send_outcome,
            gate_passes=self.step4.gate_passes,
            ledger_errors=self.step4.ledger_errors,
            url_unread=self.step4.url_unread,
            foreign_drafts=tuple(self.step4.foreign_drafts.items()),
            unnamed_drafts=self.step4.unnamed_drafts,
            caution_closes=tuple(self.step4.caution_closes.items()),
            port_details=tuple(self.step4.port_details.items()),
            send_claims=self.step4.send_claims,
            latch_lifted=self.step4.latch_lifted,
            verdict_tokens=tuple(self.step4.verdict_tokens.items()),
            verdict_mid_tokens=tuple(self.step4.verdict_mid_tokens.items()),
            sends_after_send=self.step4.sends_after_send,
            text_left_in_field=self._text_left(),
        )

    def _text_left(self) -> int | Literal["unknown"] | None:
        """Packet 4c.4d O10, [V2.116] GR-27, [V2.118] (12): at a step 4 ending, how many fields
        still hold the send text Steer typed; a count, never the text. None when the task typed
        no send text (not counted). Proven: 0. Judged and not proven: from the raw value read
        after the hold (raw-empty 0, else 1; unread `unknown`). Dispatched with no verdict (a
        kill, a port error): `unknown`. Never dispatched (declined, unanswered, refused): from
        the field's last value read (the typed text still there 1, else 0; unread `unknown`).
        No read is made for it."""
        send = next((s for s in self.subgoals if s.commit == "send"), None)
        record = None if send is None else self.send_record(send)
        if send is None or record is None:
            return None
        if send.id in self.proven:
            return 0
        if self.raw_left is not None:
            raw = self.raw_left.raw_empty
            return "unknown" if raw is None else int(not raw)
        if self.sent_unreleased:
            return "unknown"
        held = [p for p in self.pending if p.typed.field == record.field]
        if not held or held[-1].value is None:
            return "unknown"
        return int(held[-1].value == held[-1].typed.typed)

    def _cost(self) -> float | None:
        """[V2.37] P6, [V2.40] Q3: each category times its own rate; None when no price is
        configured or a used category has no rate ("not configured", never 0.0). With some
        usage missing it is NaN: the cost budget trips, as the token budget does."""
        price = self.task.budgets.price
        if price is None:
            return None
        total = 0.0
        for used, rate in zip(self.by_category, price.rates(), strict=True):
            if used and rate is None:
                return None
            total += used * (rate or 0.0)
        return math.nan if self.usage_incomplete else total

    def _lowered(self, status: Status, cause: Reason | None) -> tuple[Status, Reason | None]:
        """[V2.129] (10), step 4: once a step-kind `commit_undeclared` was refused in the task, a
        non-done ending is at most safe_only: a recognised one (`LOWERED_BY_UNDECLARED`) ends
        `blocked/commit_undeclared` instead. A done stays done; the refusal count says it."""
        if self.task.step != 4 or not self.undeclared_seen or status == "done":
            return status, cause
        if cause is not None and render_reason(cause) in LOWERED_BY_UNDECLARED:
            return "blocked", Reason("commit_undeclared")
        return status, cause

    def _stopped(self, stop: Stop) -> _End:  # noqa: PLR0911 - one return per ending kind
        """[V2.12], [V2.37] P5: the status after a stop, from the latest refusal since the last
        progress."""
        standing = [
            entry
            for sid, entries in self.standing.items()
            if sid not in self.proven
            for entry in entries
        ]
        if standing:  # [V2.42] RT-30: by the RT-29 order, then the latest
            kind, token, _seq = min(  # [V2.129] (10): commit_undeclared first in the step kind
                standing,
                key=lambda e: (KIND_ORDER.index(e[0]), e[1] != "commit_undeclared", -e[2]),
            )
            if token == UNNAMED_TARGET:  # [V2.103] Q13: a step 4 limit keeps its own token
                return _End("blocked", Reason("commit_target_unnamed"))
            if token == "done_other_content":  # noqa: S105 - [V2.103] Q13: its own token
                return _End("blocked", Reason("done_other_content"))
            if token == "commit_undeclared":  # noqa: S105 - [V2.118] (10): never not_in_step
                return _End("blocked", Reason("commit_undeclared"))
            if token == "no_strict_shape":  # noqa: S105 - [V2.129] (10), tester F1
                return _End("blocked", Reason("no_strict_shape"))
            return _End("blocked", Reason(token if kind == "policy" else "not_in_step"))
        if self.refusal is None:
            return _End(stop, Reason("controller_stop"))
        kind, token = self.refusal
        if kind == "policy":
            return _End("blocked", Reason(token))
        if kind == "step" and token == UNNAMED_TARGET:
            return _End("blocked", Reason("commit_target_unnamed"))
        if kind == "step" and token == "done_other_content":  # noqa: S105 - [V2.103] Q13
            return _End("blocked", Reason("done_other_content"))
        if kind == "step" and token == "commit_undeclared":  # noqa: S105 - [V2.118] (10)
            return _End("blocked", Reason("commit_undeclared"))
        if kind == "step" and token == "no_strict_shape":  # noqa: S105 - [V2.129] (10)
            return _End("blocked", Reason("no_strict_shape"))
        if kind == "step":
            return _End("blocked", Reason("not_in_step"))
        return _End(stop, Reason(token, after_refusal=True))

    # ---- the loop -------------------------------------------------------------------------

    def _built_sends(self) -> None:
        """[V2.129] (11), GS-28: a Task built with its subgoals at step 4 is held to one send
        before anything runs (the check `_one_send` gives a first Decision)."""
        if self.task.step == 4 and sum(s.commit == "send" for s in self.subgoals) > 1:
            raise _End("blocked", Reason("no_strict_shape"))

    def _loop(self) -> None:
        self._built_sends()
        observed = self._observe()
        self.first = observed
        while True:
            self._check_interrupt()
            self._check_budgets()
            if _no_page(observed):  # first: a frame-only page is never `empty_listing`
                observed = self._page_not_ready(observed)
                continue
            if not self.handles.bind(observed):
                observed = self._nothing_listed(observed)
                continue
            self.turns += 1  # [V2.67] D: turns, not calls (a repaired turn is two calls)
            # [V2.67] A: a close at turn start is this turn's progress; made once, never
            # replaced ([V2.67] D: the trace's facts are set on it as they arrive)
            self.turn = _Turn(seen=observed, number=self.turns)
            self._judge_turn_start(observed)
            try:
                decision = self._decide(observed)
            except ControllerError as rejected:
                observed = self._rejected_turn(rejected, observed)
                self._trace_turn()  # [V2.67] D: one record per rejected turn
                continue
            if self.ports.turn_trace is not None:  # #444: no trace work without a sink
                # #457 review: shaped before the intake check, so a refused intake turn's record
                # carries the Decision it judged (None means no call)
                self.turn.shape = decision_shape(
                    decision,
                    known_subgoals=known_params(self.subgoals),
                    tokens=(),
                    turn=self.turn.number,
                    attempt=0,
                    step=self.task.step,
                )
            if not self._first_passes(decision):  # [V2.68] One: refused before anything freezes
                observed = self._record_strike(observed)
                self._trace_turn()  # [V2.67] D: one record per refused intake turn (#457 P5)
                continue
            self._check_interrupt()  # #326, [V2.40] Q4: a Decision after the kill is discarded
            fresh = self._observe()
            if fresh.read_cost is not None:
                self.read_costs.append(fresh.read_cost)  # [V2.34]: this re-read is paid for too
            if stale_observation(observed, fresh):
                self._trace_turn()
                observed = self._stale(fresh, moved="page")
                continue
            loading = (observed.growing or observed.young) and self._guard_left(observed) > 0
            observed = self._turn(decision, observed, fresh)
            if self.turn.stale_read is not None:
                self._trace_turn()
                observed = self._stale(self.turn.stale_read, moved=self.turn.moved)
                continue
            if not self.turn.moved_after_send:
                self.stale_streak = 0  # a turn that ran with nothing moved under it ends it
            waits = bool(decision.actions) and all(a.verb == "wait" for a in decision.actions)
            if loading and waits and self.turn.sent == len(decision.actions):
                # [V2.31], [V2.35] (2), P3: a wait chosen on a growing or young page, dispatched
                # in full with nothing refused, is no strike (more may arrive)
                self.turn.neutral = self.turn.neutral or not self.turn.refused
            observed = self._record_strike(observed)
            self._trace_turn()

    def _rejected_turn(self, rejected: ControllerError, observed: Observed) -> Observed:
        """[V2.68]: a Decision the controller still rejected after its repair is a refused turn,
        never the end of the task. Its tokens are refusals (history lines and counts), the turn
        takes one strike, and nothing is frozen, so an intake turn stays one; the task ends
        through the strike limit or a budget. An error with no call made, or with no token the
        history can show, keeps the port-failure path."""
        self._check_interrupt()
        tokens = [t for t in rejected.tokens if t in REFUSAL_TOKENS]
        if rejected.code != "rejected" or rejected.record is None or not tokens:
            raise rejected
        # on the turn the loop opened ([V2.67] A): a close at its start still counts
        self._refuse(*tokens)  # type: ignore[arg-type]  # each one checked against the set above
        if not self.frozen:  # [V2.69] Three: the next intake turn sees what it declared
            self._note(refused_shape(rejected.shape))
        return self._record_strike(observed)

    def _observe(self) -> Observed:
        return self._in_domain(self.ports.observe())

    def _page_not_ready(self, observed: Observed) -> Observed:
        """[V2.44] (2): a browser frame with no Document, or an empty one, is never handed to the
        model in steps 3 to 6 (step 7 changes this: once `open` exists, a blank page is
        actionable through the address bar). The task's first observation already waited out
        the first-ready deadline ([V2.31], through `first_observation`); later in the task the
        page is held (the settle port) until it has content, ending on the `FIRST_READY_S`
        deadline after it went blank (or the wall budget), never on a count of holds; a hold
        the clock did not advance across ends it at once, so a stopped clock never spins.
        Still blank: `page_not_ready` (a Steer stop, not done); a gone window is infrastructure."""
        if observed is not self.first:
            deadline = self.ports.clock() + FIRST_READY_S
            while (left := min(deadline - self.ports.clock(), self._wall_left())) > 0:
                started = self.ports.clock()
                observed = self._in_domain(self.ports.settle(observed, left))
                self._check_interrupt()
                if not _no_page(observed):
                    return observed
                if self.ports.clock() <= started:
                    break  # the clock did not move across the hold
        self._check_budgets()  # a budget that ended the wait is the end, not `page_not_ready`
        if _window_gone(observed):
            raise _End("stopped", Reason("window_gone"))
        raise _End("cannot", Reason("page_not_ready"))

    def _wall_left(self) -> float:
        return self.task.budgets.max_wall_s - (self.ports.clock() - self.started) + self._waited()

    def _waited(self) -> float:
        """[V2.110] (10), [V2.135] Q7: the person's ask wait, outside the wall budget at step 4
        only (0.0 at step 3, so its arithmetic is unchanged)."""
        return self.step4.ask_wait_s if self.task.step == 4 else 0.0

    def _nothing_listed(self, observed: Observed) -> Observed:
        """[V2.42] RT-40: the model is never called on an empty listing. The load guard first,
        once per top Document; after it, a live window is `empty_listing` (a perception limit,
        not done) and a gone window is `window_gone` (infrastructure, under the voiding rule)."""
        held = self._hold(observed)
        if held is not None:
            return held
        if _window_gone(observed):
            raise _End("stopped", Reason("window_gone"))
        raise _End("cannot", Reason("empty_listing"))

    def _in_domain(self, observed: Observed) -> Observed:
        """RT-10, RT-11: every observation is stamped by the one `stamp` port, on `Ports.clock`.
        Its `Snapshot.taken_at` must be in that clock's domain, or the reuse age means nothing.
        A `document_since` far in the past is legitimate (a long-lived stamp); one in the future
        beyond `CLOCK_DOMAIN_S`, or not finite, is another clock (small skew is clamped by the
        load guard)."""
        observed = self.ports.stamp(observed)
        if self.first_full is None and observed.tier == "full":
            self.first_full = observed  # [V2.72]: every subgoal's baseline
        self.unread_aids += observed.snapshot.unread_automation_id_count  # #301: counted
        self.url_reads[url_read(observed)] += 1
        focus = focus_state(observed.snapshot, observed.focus)  # [V2.52] (b): counted
        self.counts.observations_focus_unread += focus == "unread"
        self.counts.observations_focus_elsewhere += focus == "elsewhere"
        now = self.ports.clock()
        if not abs(now - observed.snapshot.taken_at) <= CLOCK_DOMAIN_S:
            raise _End("stopped", Reason("clock_domain"))
        since = observed.document_since
        if since is not None and not since - now <= CLOCK_DOMAIN_S:  # NaN and inf fail it too
            raise _End("stopped", Reason("clock_domain"))
        return observed

    def _decide(self, observed: Observed) -> Decision:
        view = TurnView(
            observed=observed,
            log=tuple(self.log),
            first_turn=not self.frozen,
            handles=self.handles.bind(observed),
            subgoals=self.subgoals,
            proven=frozenset(self.proven),
            issued=frozenset(self.handles.by_handle),
            keep=self._always_keep(),
            calls_left=self.task.budgets.max_model_calls - self.model_calls,
            **self._delta(observed),
        )
        self.listing.seen = observed
        try:
            decided = self.ports.decide(view)
        except (PortInterrupted, SteerError, ControllerError) as exc:
            if isinstance(exc, ControllerError):
                self.rejections = tuple(t for t in exc.tokens if TOKEN.fullmatch(t))
                self.exact_counts += exc.exact_counted
                self.estimates_low += exc.estimate_low
            record = exc.record if isinstance(exc, ControllerError) else None
            if isinstance(exc, ControllerError) and record is None:
                raise  # no call was made: nothing billed
            made = (
                (record.calls if record else 0)
                if isinstance(exc, ControllerError)
                else calls_made(exc)
            )
            if made == 0:
                raise  # #468: a count or a wait given up before any send: no call, nothing billed
            # invariant 9, [V2.68], #489: every request the turn sent, a repair included
            self.model_calls += made
            if isinstance(exc, ControllerError):  # [V2.67] D: the failed turn's facts
                self.turn.usage = exc.usage
                if isinstance(record, DecideRecord):
                    self.turn.repair = record.repaired
                    self.turn.repair_tokens = record.rejections
            self.partial_page_calls += observed.growing or observed.young
            counts = _counts(exc.usage) if isinstance(exc, ControllerError) else None
            if counts is None:
                # [V2.41] (1): an abandoned or failed call is billed but never reported: it is
                # counted, and the usage is a lower bound, never zero
                self.tokens = math.nan
                self.usage_incomplete = True
            else:  # a rejected turn's calls reported their usage: counted, never unknown
                self.tokens += sum(counts)
                self.by_category = [a + b for a, b in zip(self.by_category, counts, strict=True)]
            raise
        self.model_calls += decided.calls  # invariant 9, [V2.68]: a repaired turn is two calls
        made = decided.calls > 0  # [V2.71] (a): a Decision no model made spends nothing
        if not made and self.turns != 1:  # #454 round 2 (2): only the task's first turn
            raise ValueError("no_call_after_the_first_turn")
        self.partial_page_calls += made and (observed.growing or observed.young)  # [V2.35]
        self.turn.usage = decided.usage  # [V2.67] D: this turn's own facts
        self.turn.listing = decided.listing
        self.turn.repair = decided.calls > 1
        self.turn.repair_tokens = decided.rejections
        self.exact_counts += decided.exact_counted
        self.estimates_low += decided.estimate_low
        if made:
            self._spend(decided.usage)
        self.listing.shown = None if decided.listing is None else decided.listing.listed
        if not self.query_combobox_listed:
            self.query_combobox_listed = _query_combobox_listed(
                observed, view.handles, self.listing.shown
            )
        if decided.listing is not None:
            self.listing.turns.append(decided.listing)
        return decided.decision

    def _spend(self, usage: TokenUsage | None) -> None:
        """A reported call's usage into the task's totals; unknown makes them a lower bound."""
        counts = _counts(usage)
        if counts is None:
            self.tokens = math.nan  # never zero: the token budget trips ([V2.37] P6)
            self.usage_incomplete = True
        else:
            self.tokens += sum(counts)
            self.by_category = [a + b for a, b in zip(self.by_category, counts, strict=True)]

    def _delta(self, observed: Observed) -> dict[str, Any]:  # Any: TurnView's own field types
        """[V2.56]: `new` and `changed` against the observation the model last saw (never the
        listing), by the observer's own comparison; none on the first turn or after a replaced
        Document."""
        seen = self.listing.seen
        delta = None if seen is None else listing_delta(seen, observed)
        if delta is None:
            return {"changes": "no_comparison"}
        return {
            "new": delta.new,
            "changed": delta.changed,
            "changes": "compared" if delta.states_read else "states_unread",
        }

    def _always_keep(self) -> frozenset[tuple[int, ...]]:
        """[V2.54] (1): every element acted on in this task and every field holding pending text,
        by RuntimeId (the focus is the observation's own)."""
        acted = {d.runtime_id for d in self.dispatched if d.runtime_id}
        pending = {p.typed.field for p in self.pending}
        return frozenset(acted | pending)

    def _turn(self, decision: Decision, observed: Observed, fresh: Observed) -> Observed:
        listed = frozenset(self.handles.bind(observed).values())
        if self.listing.shown is not None:  # [V2.54]: a cut element keeps its handle, unlisted
            listed &= self.listing.shown
        first = not self.frozen
        goal = self.task.goal
        tokens = validate(
            decision,
            listed_ids=listed,
            goal=goal,
            first_turn=first,
            known_subgoals=known_params(self.subgoals) if self.frozen else None,
            step=self.task.step,
        )
        if tokens:
            self._refuse(*tokens, subgoal=_step_subgoal(decision, self.task.step))
            return observed
        if first and decision.subgoals:
            # packet rev 5 §4: subgoals freeze only on a turn that is not stale, after validate
            # and the intake check (`_intake_passes`) both passed
            self._intake(decision)
        self._claims(decision.claims, observed)
        self._check_done(observed)
        if decision.ask is not None:
            raise _End("asked", Reason("controller_ask"))
        if decision.stop is not None:
            held = self._hold(observed) if decision.stop == "cannot" else None
            if held is None:
                raise self._stopped(decision.stop)
            self.turn.neutral = True
            return held
        return self._batch(decision.actions, observed, fresh)

    def _first_passes(self, decision: Decision) -> bool:
        """A first Decision: one send per task (`_one_send`) and, at step 4, a send subgoal that
        closes the page (`_send_declared`), before the paid intake call ([V2.129] (11), GS-26,
        [V2.173]), then the intake check (`_intake_passes`)."""
        if self.frozen:
            return self._intake_passes(decision)
        if not self._one_send(decision):
            return False
        if self.task.step == 4 and not self._send_declared(decision):
            return False
        return self._intake_passes(decision)

    def _send_declared(self, decision: Decision) -> bool:
        """[V2.173], [V2.174] (4), step 4: a send subgoal declares that it closes the page (its
        strict proof is of the page kind). A first Decision with a commit subgoal that closes a
        value or a state is refused `commit_undeclared` (a step limit) before the intake and
        before any act; nothing freezes. Step 3 is not keyed by it. False: refused."""
        subs = decision.subgoals or []
        if all(s.commit == "none" or s.closes == "page" for s in subs):
            return True
        self._refuse("commit_undeclared", kind="step")
        return False

    def _one_send(self, decision: Decision) -> bool:
        """[V2.116] GR-08, [V2.118] (6), step 4: one send per task ([V2.92] W16). A first
        Decision declaring more than one send subgoal is refused `no_strict_shape` before the
        subgoals freeze, so nothing is dispatched (SL-24); one redeclare is allowed and a second
        such Decision ends the task `no_strict_shape`. False: refused."""
        sends = sum(s.commit == "send" for s in decision.subgoals or [])
        if self.task.step != 4 or sends <= 1:
            return True
        self.multi_send += 1
        if self.multi_send > 1:
            raise _End("blocked", Reason("no_strict_shape"))
        self._refuse("no_strict_shape")
        return False

    def _cited(self, claim: Claim, observed: Observed) -> Claim:
        """The claim with its handles read as this snapshot's elements; a handle with no element
        here reads as an id no snapshot holds (`id_not_listed`)."""
        ids = []
        for handle in claim.evidence:
            element = self.handles.element(handle, observed)
            ids.append(-1 if element is None else element.id)
        return claim.model_copy(update={"evidence": ids})

    def _intake(self, decision: Decision) -> None:
        """[V2.11] decision 1: the first valid Decision fills the subgoals once; code freezes
        them."""
        docs = decision.subgoals or []
        goal = self.task.goal
        self.subgoals = tuple(
            Subgoal(
                id=doc.id,
                desc=doc.desc,
                params={name: _span(goal, text) for name, text in doc.params.items()},
                closes=doc.closes,
                commit=doc.commit,
                wanted=doc.wanted,
                field=doc.field,
            )
            for doc in docs
        )
        self.frozen = True

    def _subgoal(self, sid: str) -> Subgoal:
        return next(s for s in self.subgoals if s.id == sid)

    def _baseline(self, sid: str) -> Observed:
        """[V2.38] RT-39 as [V2.72] tightens it: the task's first full observation, for every
        subgoal; it never moves later, except where [V2.72] Two moves it (`_rebase`). Which
        subgoal an action was dispatched under plays no part: the model assigns those labels."""
        if sid in self.baselines:
            return self.baselines[sid]
        if self.first_full is None:  # `observe` is a full read, taken before the first decide
            raise AssertionError("no full observation")  # #473 review: never a poll that moves
        return self.first_full

    def _claims(self, claims: Sequence[Claim], observed: Observed) -> None:
        """[V2.74] (#475): the claims of one Decision, judged in the subgoals' declaration order
        (stable for one subgoal's own), so the model's listing never decides which close
        rebases which. An unknown subgoal sorts last; `validate` has refused it before."""
        order = {s.id: i for i, s in enumerate(self.subgoals)}
        for claim in sorted(claims, key=lambda c: order.get(c.subgoal, len(order))):
            subgoal = self._subgoal(claim.subgoal)
            if self.task.step == 4 and subgoal.commit != "none":  # O6: only the verdict closes it
                self._send_claim(subgoal)
            else:
                self._claim(claim, observed)

    def _claim(self, claim: Claim, observed: Observed) -> None:
        """One claim: code's refusals first (`_refused`), then the claim check. A page claim
        closes when it proves every param; a value or state claim records the proof of one param,
        and the subgoal closes when every param's proof reads true again now. Step 4: a
        content_present claim is judged by `claims.check_content` (`_content`); a subgoal whose
        claims the loop guard ended is not judged again ([V2.103] Q14)."""
        subgoal = self._subgoal(claim.subgoal)
        if subgoal.id in self.claims_ended:
            self._reject(subgoal, ("claims_ended",))
            return
        param = _proved_param(claim, subgoal)
        refused = self._refused(claim, subgoal, param, observed)
        if refused is not None:
            if refused == "words_missing":
                seen = self.words_missing[subgoal.id] = self.words_missing.get(subgoal.id, 0) + 1
                if seen == REPEATED:  # [V2.85] (iii): counted once, at the second refusal
                    self.counts.repeated_words_missing += 1
            self._reject(subgoal, (refused,))
            self._same_result(claim, subgoal, (refused,), observed)
            return
        if claim.kind == "content_present":
            self._content(claim, subgoal, observed)
            return
        rejected = check_claim(
            self._cited(claim, observed),
            subgoal,
            self._baseline(subgoal.id),
            observed,
            readers=self._readers(observed),
            typed=self._typed_fields(),
            acted=self._acted(),
            echo=self._echo(subgoal),
            allow_file=self._allow_file(),
        )
        if rejected:
            if "field_mismatch" in rejected:
                self.counts.field_mismatch += 1
            self._reject(subgoal, rejected)
            self._same_result(claim, subgoal, rejected, observed)
            return
        if subgoal.closes == "page":
            self._tick(subgoal, how="claim", at=observed)
            return
        if claim.kind == "value" and param is not None:
            self._count_rival(subgoal, param, claim, observed)
        proofs = self.proofs.setdefault(subgoal.id, {})
        proofs[param or ""] = _Proof(claim.evidence[0], claim.kind)
        if set(proofs) >= set(subgoal.params) and self._still(subgoal, observed):
            self._tick(subgoal, how="claim", at=observed)
            return
        self._note(ClaimResult(subgoal.id, "accepted"))  # [V2.47]: one param held, not closed
        self._same_result(claim, subgoal, ("accepted",), observed)

    def _send_claim(self, subgoal: Subgoal) -> None:
        """Packet 4c.4d O6, [V2.171] Q-F: at step 4 a commit subgoal closes only through the
        strict send verdict, so a model claim on it is never checked: before any verdict it
        gets `no_record`; after a proven one, the stored result, re-emitted as the same proven
        line (no new check, no new tick). Counted. A verdict not proven ended the task."""
        self.step4.send_claims += 1
        stored = [v for sid, v in self.verdicts.values() if sid == subgoal.id]
        if stored and stored[-1].proven:
            self._note(Proven(subgoal.id, "send_verdict"))
            return
        self._reject(subgoal, ("no_record",))

    def _content(self, claim: Claim, subgoal: Subgoal, observed: Observed) -> None:
        """Packet 4c.4 B1, B2: a step 4 content_present claim (`validate` refuses it at step 3),
        judged on the listing the Decision was made on (CP-15), against the subgoal's page
        baseline and its rebase (`_baseline`, `_rebase`: shared with navigated, [V2.72]), in the
        [V2.73] (1) scope Document. Its record-only results are counted (B4). #525 CR-20: with no
        full read yet there is no baseline: `tier_mismatch`, never judged. #525 CR-18: outside
        step 4 (`validate` refuses it first) it is `kind_mismatch`, never judged."""
        if self.task.step != 4:
            self._reject(subgoal, ("kind_mismatch",))
            return
        if self.first_full is None and subgoal.id not in self.baselines:
            self._reject(subgoal, ("tier_mismatch",))
            self._same_result(claim, subgoal, ("tier_mismatch",), observed)
            return
        if not _complete(observed):  # [V2.105] CR-06: a stable, settled full listing only
            self.step4.not_settled += 1
            self._note(ClaimResult(subgoal.id, "not_settled"))  # no strike: claim again
            return
        if not self.inputs.submitted_unread:  # #525 re-review: what a partial after-read missed
            acted = None if self.last_acted is None else self.last_acted.runtime_id
            self._scan_values(acted, observed, at=-1)
        checked = check_content(
            self._cited(claim, observed),
            observed.snapshot,
            self._facts(subgoal),
            scope_document=self._content_scope(observed),
            landmarks=observed.landmarks,
        )
        self._count_checked(checked)
        if checked.proof is None:
            self._reject(subgoal, checked.tokens)
            self._same_result(claim, subgoal, checked.tokens, observed)
            return
        self.page_kinds[subgoal.id] = "content_present"  # #525 CR-08: for the audit's line
        self._tick(subgoal, how="claim", at=observed)

    def _facts(self, subgoal: Subgoal) -> SubgoalFacts:
        """Packet 4c.4 B3: every fact from code, none from a label ([V2.72]). The input words are
        task-wide ([V2.100] (1)); the commit is the declared one raised by the commits of the
        actions dispatched under the subgoal (§3.3)."""
        inputs = self.inputs
        raised = [d.action.commit for d in self.dispatched if d.action.subgoal == subgoal.id]
        return SubgoalFacts(
            params=subgoal.params,
            commit=effective_commit(subgoal.commit, raised),
            baseline=self._baseline(subgoal.id).snapshot,
            typed_fields=self._typed_fields(),
            typed_words=None if inputs.typed_unread else frozenset(inputs.typed),
            acted_words=self._acted_words(),
            submitted_words=None if inputs.submitted_unread else frozenset(inputs.submitted),
            generated_typed=inputs.generated,
        )

    def _acted_words(self) -> frozenset[str] | None:
        """[V2.100] (1): the words of every dispatched element's name and of every option a
        `choose` wrote into its control (#525 CR-01), whatever the label; None (unknown, #525
        CR-02) once any `HIGHLIGHT_KEYS` press was dispatched, whatever its target: it may have
        chosen an item whose name was never read. `acted_words_unread` counts the cost."""
        if any(
            d.action.verb == "press" and d.action.key in HIGHLIGHT_KEYS for d in self.dispatched
        ):
            return None
        words = {w for d in self.dispatched for w in _tokens(d.name)}
        for d in self.dispatched:
            if d.action.verb == "choose" and d.action.option is not None:
                words.update(_tokens(d.action.option))
        return frozenset(words)

    def _content_scope(self, observed: Observed) -> tuple[int, ...] | None:
        """[V2.73] (1), the [V2.3] observer rule: the outermost Document that held the most
        recently acted element in the task, whatever its label; None (the checker's top
        Document) when nothing was acted on, when it had no Document above it, or when that
        Document was the top one and a navigation replaced it. A non-top Document that is gone
        stays the scope: nothing cited is inside it (fails closed)."""
        acted = self.last_acted
        if acted is None or acted.document is None:
            return None
        present = any(e.runtime_id == acted.document for e in observed.snapshot.elements)
        return acted.document if present or not acted.top else None

    def _count_checked(self, checked: Checked) -> None:
        """Packet 4c.4 B4: the record-only results of a content check, counted."""
        counts = self.step4
        if checked.withheld is not None:
            counts.withheld[checked.withheld] = counts.withheld.get(checked.withheld, 0) + 1
        for role in sorted(checked.selectable_cited):
            counts.selectable_cited[role] = counts.selectable_cited.get(role, 0) + 1
        counts.partial_matches += checked.partial_match

    def _same_result(
        self, claim: Claim, subgoal: Subgoal, result: Sequence[ClaimWord], observed: Observed
    ) -> None:
        """[V2.103] Q14, step 4 only: a claim result on a subgoal is the same as the last one when
        the claim's kind and param, its tokens and the page (`_digest`: identity, names and
        pattern states) are unchanged (#525 review: a param is its own result);
        the `SAME_RESULT_LIMIT`th in a row ends the subgoal's claims, counted and shown once."""
        if self.task.step != 4:
            return
        key = (claim.kind, claim.param, tuple(result), _digest(observed))
        last = self.same_result.get(subgoal.id)
        times = last[1] + 1 if last is not None and last[0] == key else 1
        self.same_result[subgoal.id] = (key, times)
        if times >= SAME_RESULT_LIMIT:
            self.claims_ended.add(subgoal.id)
            self.step4.claims_ended += 1
            self._reject(subgoal, ("claims_ended",))

    def _count_rival(self, subgoal: Subgoal, param: str, claim: Claim, observed: Observed) -> None:
        """[V2.89] (#505): a proven value claim whose cited element has a rival field is counted;
        nothing else changes in step 3."""
        element = self.handles.element(claim.evidence[0], observed)
        if element is None:
            return
        others = (
            s.field
            for s in self.subgoals
            if s.id != subgoal.id and s.field is not None and s.field != UNNAMED
        )
        if rival_field(
            observed.snapshot,
            element,
            goal=self.task.goal,
            value=subgoal.params[param].text,
            other_fields=others,
        ):
            self.counts.rival_field += 1

    def _refused(  # noqa: PLR0911 - one return per refusal, in the rules' order
        self, claim: Claim, subgoal: Subgoal, param: str | None, observed: Observed
    ) -> RunnerClaim | CheckToken | None:
        """Code's refusals before the claim check, first match wins: a commit subgoal is never
        closed in step 3 (RT-06); the claim's kind must prove the subgoal's closing kind
        ([V2.39]); a value or state claim must name one param and cite exactly one element (#422:
        the claim check's own count tokens, before anything reads it), an element that proves no
        other param (#334 review), and a state claim's element must hold the param's words
        ([V2.40] Q7). [V2.73]: nor one that is already the evidence of a closed subgoal of the
        same kind sharing a span (`evidence_taken`, counted)."""
        if subgoal.commit != "none":
            return "standard_only"
        if CLAIM_CLOSES.get(claim.kind) != subgoal.closes:
            return "kind_mismatch"
        if subgoal.closes == "page":
            return None
        if param is None:
            return "param_missing"
        if len(claim.evidence) != 1:
            return "too_much_evidence" if claim.evidence else "evidence_missing"
        if self._reused(subgoal, param, claim.evidence[0]):
            return "evidence_reused"
        if self._taken(subgoal, param, claim.evidence[0]):
            self.counts.evidence_taken += 1
            return "evidence_taken"
        named = claim.kind != "state" or self._named(subgoal, param, claim.evidence[0], observed)
        return None if named else "words_missing"

    def _taken(self, subgoal: Subgoal, param: str, handle: int) -> bool:
        """[V2.73], extending [V2.40]'s one-handle rule across subgoals: an element that is the
        evidence of a closed subgoal cannot be the evidence of another subgoal of the same kind
        whose param shares a span with that closed subgoal's (`spans_shared`)."""
        span = subgoal.params[param]
        for other in self.subgoals:
            if other.id == subgoal.id or other.id not in self.proven:
                continue
            if other.closes != subgoal.closes:
                continue
            for name, proof in self.proofs.get(other.id, {}).items():
                shared = name in other.params and spans_shared(other.params[name], span)
                if proof.handle == handle and shared:
                    return True
        return False

    def _named(self, subgoal: Subgoal, param: str, handle: int, observed: Observed) -> bool:
        """[V2.40] Q7: a state claim proves a param only when the cited element's name, or its
        group name as v1 computes it, holds every word of the param. An unlisted handle is left
        to the claim check (`id_not_listed`)."""
        element = self.handles.element(handle, observed)
        return element is None or holds_words(
            observed.snapshot, element, subgoal.params[param].text
        )

    def _reused(self, subgoal: Subgoal, param: str, handle: int) -> bool:
        """#334 review: one element proves at most one param of a subgoal; the model's param is
        only a hint, so the same handle cited for a second param proves nothing more."""
        proofs = self.proofs.get(subgoal.id, {})
        return any(p.handle == handle for name, p in proofs.items() if name != param)

    def _still(self, subgoal: Subgoal, observed: Observed) -> bool:
        """[V2.39] (2): every param's proof read again now, on this observation: a subgoal
        never closes on a subset, nor on a read from an earlier turn."""
        readers = self._readers(observed)
        for param, proof in self.proofs.get(subgoal.id, {}).items():
            element = self.handles.element(proof.handle, observed)
            if element is None:
                return False
            if proof.kind == "state":
                words = holds_words(observed.snapshot, element, subgoal.params[param].text)
                if not words or subgoal.wanted is None:
                    return False
                if readers.read_state(element, subgoal.wanted) is not True:
                    return False
                continue
            if not field_held(observed.snapshot, element, subgoal):
                self.counts.field_mismatch += 1  # a first proof that no longer holds the field
                return False
            closed = list_closed(observed.snapshot, element, readers.read_state)  # [V2.85]
            want = readers.fact_of(subgoal.params[param].text)
            if closed is not True or readers.read_value(element) != want:
                return False
        return True

    def _reject(self, subgoal: Subgoal, tokens: Sequence[ClaimWord]) -> None:
        self._notes(ClaimResult(subgoal.id, t) for t in tokens)
        self.turn.claim_rejected = True

    def _note(self, record: HistoryRecord) -> None:
        """[V2.47], [V2.49]: every history record is checked against the task's vocabulary (its
        subgoals and the handles it issued) before the model can see it; one that fails is
        dropped and counted, never shown."""
        vocab = Vocab(known_params(self.subgoals), frozenset(self.handles.by_handle))
        if record_ok(record, vocab):
            self.log.append(record)
            if self.ports.turn_trace is not None:  # #444: no trace work without a sink
                ids = [s.id for s in self.subgoals]  # [V2.67] D (a): positions, never names
                self.turn.history.append(render(positional(record, ids, vocab.known)))
        else:
            self.history_dropped += 1

    def _notes(self, records: Iterable[HistoryRecord]) -> None:
        for record in records:
            self._note(record)

    def _handle_of(self, element: Element | None) -> int | None:
        """[V2.47]: an element's task handle, for a line about that element; None without one."""
        if element is None or not element.runtime_id:
            return None
        return self.handles.by_rid.get(element.runtime_id)

    def _allow_file(self) -> bool:
        """[V2.39]: a `file:` page counts only when the task started on one."""
        first = self.first
        address = None if first is None else (first.document_url or first.url)
        return address is not None and address.lower().startswith("file:")

    def _tick(self, subgoal: Subgoal, *, how: ProvenHow, at: Observed) -> None:
        """A proven subgoal, closed on the observation `at`. RT-06, §8.8: a commit subgoal only
        by the strict send verdict at step 4 (`how` `send_verdict`, from `_send_proven` alone;
        `_refused` stops a claim on one, `_auto_proofs` skips it), and that kind closes nothing
        else. [V2.74]: code's own proof is never a refusal, so nothing here can refuse."""
        verdict = how == "send_verdict"
        if verdict != (subgoal.commit != "none"):
            raise AssertionError("auto proof reached a commit subgoal")  # or a claim
        if verdict and (subgoal.commit != "send" or self.task.step != 4):
            raise AssertionError("the send verdict closes a step 4 send subgoal only")
        self.proven.add(subgoal.id)
        self.proven_how[subgoal.id] = how
        if how == "claim" and subgoal.id in self.verified_at:  # [V2.85] (i)
            self.counts.turns_to_claim += self.turn.number - self.verified_at[subgoal.id]
        self.turn.ticked = True
        self.refusal = None
        self._note(Proven(subgoal.id, how))
        self._rebase(subgoal, at, by_claim=how == "claim")

    def _rebase(self, closed: Subgoal, at: Observed, *, by_claim: bool = False) -> None:
        """[V2.72] Two: one event cannot close two subgoals of the same kind. Every other open
        subgoal with the same closing kind and a shared param span takes `at` as its baseline,
        so its evidence must be newer. Same kind only: a value and a page subgoal sharing a span
        may both close on one type (a field's digest and a page's carriers differ)."""
        for other in self.subgoals:
            if other.id in self.proven or other.closes != closed.closes:
                continue
            word = self.task.step == 4 and closed.closes == "page" and _shares_word(closed, other)
            if _shares_span(closed, other) or word:  # [V2.105] CR-13: any shared word, step 4
                self.baselines[other.id] = at
                if by_claim:
                    (self.rebased if other.commit == "none" else self.rebased_commit).add(other.id)

    def _check_done(self, observed: Observed) -> None:
        """A task with zero subgoals never ends `done` ([V2.11] decision 1). [V2.69] One: every
        task about to end done is audited first, whatever closed its subgoals, and only the
        audit's allow ends done."""
        if self.subgoals and all(s.id in self.proven for s in self.subgoals):
            self._audit(observed, self._proof_lines())
            raise _End("done", None)

    def _proof_lines(self) -> tuple[ProofLine, ...]:
        """[V2.68], packet rev 5 §5: each proven subgoal by position (never its id): closes, how,
        kind, the closed token of what code read, and its params by sorted position with their
        spans of the request."""
        lines: list[ProofLine] = []
        for position, subgoal in enumerate(self.subgoals, 1):
            how = self.proven_how.get(subgoal.id, "claim")
            proofs = self.proofs.get(subgoal.id, {})
            kinds = {p.kind for p in proofs.values()}
            kind = (
                (next(iter(kinds)) if len(kinds) == 1 else "mixed")
                if proofs
                else (self.page_kinds.get(subgoal.id, "navigated") if how == "claim" else how)
            )
            params = tuple((n, param.text) for n, param in numbered_params(subgoal.params))
            lines.append(
                (
                    position,
                    subgoal.closes,
                    how,
                    kind,
                    _read_token(subgoal, how, kind),
                    params,
                    subgoal.field,
                )
            )
        return tuple(lines)

    def _intake_passes(self, decision: Decision) -> bool:
        """[V2.68] One, [V2.69] Two and Four, packet rev 5 §4: a first Decision whose declared
        subgoals are all value or state (no ask, no stop) is checked once for sufficiency on the
        request and the subgoals alone, before anything freezes. A set already judged takes its
        verdict from the memo with no call. A spent budget pauses with its token, no call. A
        failed call made ends `blocked/intake_failed`; a port error takes decide's path. An
        insufficient set is refused (`intake_insufficient`): one strike, nothing frozen,
        nothing dispatched. True: the Decision goes on."""
        subs = decision.subgoals or []
        due = not self.frozen and bool(subs) and decision.ask is None and decision.stop is None
        intake = self.ports.intake
        if not due or intake is None or any(s.closes not in {"value", "state"} for s in subs):
            return True
        lines = _intake_lines(subs)
        key = hashlib.sha256(
            repr([(c, p, w, f) for _pos, c, p, w, f in lines]).encode()
        ).hexdigest()
        if key in self.intake_memo:
            if self.intake_memo[key]:
                return True
            self.intake_counts["intake_memo_refused"] += 1
            self._refuse("intake_insufficient")
            self._note(refused_shape([s.closes for s in subs]))  # [V2.69] Three
            return False
        self._intake_budget()
        self._check_interrupt()  # #457 P2: a latched switch sends nothing and counts nothing
        judged = self._intake_call(intake, IntakeView(subgoals=lines))
        passed = judged.sufficient and judged.reason == "facts_finish_request"
        self.intake_memo[key] = passed
        self.intake_counts["intake_passed" if passed else "intake_rejected"] += 1
        self._check_interrupt()  # #326: a verdict after the kill is discarded, its counts kept
        if not passed:
            self._refuse("intake_insufficient")
            self._note(refused_shape([s.closes for s in subs]))  # [V2.69] Three
        return passed

    def _intake_budget(self) -> None:
        """[V2.69] Four: a budget spent before the intake call: no call, `paused`, counted."""
        used = Usage(
            actions=len(self.dispatched),
            model_calls=self.model_calls,
            cost_usd=self._cost(),
            wall_s=self.ports.clock() - self.started,
            tokens=self.tokens,
        )
        hit = budget_hit(self.task.budgets, used)
        if hit is not None:
            self.intake_counts["intake_budget_stops"] += 1
            raise _End("paused", Reason(hit))

    def _intake_call(self, intake: Callable[[IntakeView], Audited], view: IntakeView) -> Audited:
        """Packet rev 5 item 1 (failures): no call (over the bound) keeps the no-call path; a port
        error or an interrupt takes decide's path, counted as a failed call; an unusable reply
        (unparsed, schema-invalid, a provider refusal) ends `blocked/intake_failed`."""
        try:
            judged = intake(view)
        except ControllerError as exc:
            if exc.record is None:
                self.intake_counts["intake_no_call"] += 1
                raise
            self._intake_failed(exc.record.calls)
            self._spend(exc.usage)
            if exc.usage is not None:  # #457 P1, as #452 G3: a failed call's reported tokens
                self.intake_counts["intake_tokens"] += sum(_counts(exc.usage) or ())
            raise _End("blocked", Reason("intake_failed")) from None
        except (PortInterrupted, SteerError) as exc:
            if (made := calls_made(exc)) == 0:
                if isinstance(exc, CountFailed):  # as the bound's refusal: [V2.74] (iii)
                    self.intake_counts["intake_no_call"] += 1
                raise  # #457 P2, packet §4 F3, #468: nothing went out, so nothing is counted
            self._intake_failed(made)
            self.tokens = math.nan  # abandoned or failed: billed, never reported ([V2.41] (1))
            self.usage_incomplete = True
            raise
        self.model_calls += 1
        self.intake_counts["intake_checks"] += 1
        self._spend(judged.usage)
        if judged.usage is not None:
            self.intake_counts["intake_tokens"] += sum(_counts(judged.usage) or ())
        return judged

    def _intake_failed(self, calls: int) -> None:
        self.model_calls += calls
        self.intake_counts["intake_checks"] += calls
        self.intake_counts["intake_failed"] += calls

    def _audit(self, observed: Observed, lines: tuple[ProofLine, ...]) -> None:
        """[V2.64] One, [V2.68] One, [V2.69] One and Four (audit-2): one sufficiency call. A spent
        budget: no call, `paused` with its token. No port, or a prompt over its bound: no call,
        `audit_failed`. A failed or unparsed call: `audit_failed`. Anything but sufficient with
        `facts_finish_request`: `audit_veto`. Each ends not done."""
        audit = self.ports.audit
        used = Usage(  # #404 principal 3: every budget, checked as decide checks it before a call
            actions=0,  # #452 principal 1: the audit sends no action; a task that spent its last
            # allowed action closing is audited, never paused for it (packet §4)
            model_calls=self.model_calls,  # the guard trips at `not spent < limit`, as decide
            cost_usd=self._cost(),
            wall_s=self.ports.clock() - self.started,
            tokens=self.tokens,
        )
        hit = budget_hit(self.task.budgets, used)
        if hit is not None:  # [V2.69] Four: never "done but unaudited"
            self.audit_counts["audit_budget_stops"] += 1
            raise _End("paused", Reason(hit))
        if audit is None:
            self.audit_counts["audit_no_call"] += 1
            self.audit = ("failed", AUDIT_NO_CALL)
            raise _End("blocked", Reason("audit_failed"))
        cited = {
            self.handles.by_handle[p.handle]
            for proofs in self.proofs.values()
            for p in proofs.values()
            if p.handle in self.handles.by_handle
        }
        words = words_of(span.text for s in self.subgoals for span in s.params.values())
        view = AuditView(
            observed=observed,
            typed=tuple(self.free_texts),
            handles=self.handles.bind(observed),
            proofs=lines,
            keep=self._always_keep() | cited,
            words=words,
        )
        try:
            audited = audit(view)
        except (PortInterrupted, SteerError, ControllerError) as exc:
            if isinstance(exc, PortInterrupted) and calls_made(exc) == 0:
                raise  # #468: a wait given up before the send: no call, nothing billed
            if isinstance(exc, CountFailed) or (
                isinstance(exc, ControllerError) and exc.record is None
            ):
                # refused before any call (the bound, a fence in the data, a failed count): no
                # call is counted (#468)
                self.audit_counts["audit_no_call"] += 1
                self.audit = ("failed", AUDIT_NO_CALL)
                raise _End("blocked", Reason("audit_failed")) from None
            self.model_calls += 1 if isinstance(exc, ControllerError) else calls_made(exc)
            self.audit_counts["audit_calls"] += 1
            self.audit_counts["audit_failed"] += 1
            if isinstance(exc, PortInterrupted):
                self.tokens = math.nan  # abandoned: billed, never reported ([V2.41] (1))
                self.usage_incomplete = True
                raise
            usage = exc.usage if isinstance(exc, ControllerError) else None
            self._spend(usage)
            if usage is not None:  # #452 tester G3: a failed call's reported tokens are counted
                self.audit_counts["audit_tokens"] += sum(_counts(usage) or ())
            self.audit = ("failed", AUDIT_FAILED)
            raise _End("blocked", Reason("audit_failed")) from None
        self.model_calls += 1
        self.audit_counts["audit_calls"] += 1
        self._spend(audited.usage)
        if audited.usage is not None:
            self.audit_counts["audit_tokens"] += sum(_counts(audited.usage) or ())
        if not audited.sufficient or audited.reason != "facts_finish_request":  # fail closed
            self.audit_counts["audit_vetoed"] += 1
            self.audit = ("vetoed", audited.reason)
            raise _End("blocked", Reason("audit_veto"))
        self.audit_counts["audit_allowed"] += 1
        self.audit = ("allowed", audited.reason)

    # ---- the batch ------------------------------------------------------------------------

    def _batch(
        self, actions: Sequence[ActionDoc], listed: Observed, observed: Observed
    ) -> Observed:
        """The batch, its ids read on `listed` (the observation decided on) and its first action
        re-checked on `observed`, the read taken after the decision (RT-04)."""
        self.batch_last = None
        for index, action in enumerate(actions):
            self._check_interrupt()
            acts = len(self.turn.acts)
            self.turn.at = index
            try:
                result = self._one(action, listed, observed)
            finally:
                if len(self.turn.acts) == acts:  # [V2.67] D: refused before the port
                    self.turn.acts.append(ActFact(action.verb, "not_sent"))
            if result is None:
                return observed
            after, sent = result
            observed = after
            self._auto_proofs(observed, "after_action")
            nxt = actions[index + 1] if index + 1 < len(actions) else None
            gated = RISKS.index(self.dispatched[-1].risk) >= _R2  # c2c: decided before the ask
            if nxt is None or gated or not self._continues(sent, nxt, listed, observed):
                return observed
        return observed

    def _continues(
        self, sent: tuple[ActResult, EffectReport], nxt: ActionDoc, listed: Observed, now: Observed
    ) -> bool:
        act, report = sent
        if act.delivery is Delivery.DELIVERY_UNCERTAIN:
            return False
        if act.delivery is Delivery.NOT_DELIVERED and not act.action.skipped:
            return False  # a state already as wanted sent nothing, and continues
        if act.action.verb in READ_BACK_VERBS and act.read_back is not True:
            return False
        same = nxt.target is None or self._listed(nxt.target, listed, now) is not None
        return batch_continues(report, verified_type=act.read_back is True, same_target=same)

    def _one(
        self, action: ActionDoc, listed: Observed, observed: Observed
    ) -> tuple[Observed, tuple[ActResult, EffectReport]] | None:
        """Gate, dispatch and watch one action; None when it was refused (the batch ends)."""
        self.fresh = {}  # one read per element per action ([V2.29] Q2)
        element = self._target(action, listed, observed)
        if action.verb == "type" and element is not None and element.role == "ComboBox":
            self.typed_into_combobox = True  # [V2.64] Two: targeted, sent or refused
        if element is None and action.verb != "wait":
            return None
        if element is not None and self._old(observed):
            again = self._read_again(element, listed, press=action.verb == "press")
            if again is None:
                return None  # the page moved under it (`_moved`)
            observed, element = again  # everything below uses the read it is sent against
        own_text = self._verb_checks(action, element, listed, observed)
        if own_text is None:
            return None
        classified = self._classify(action, element, observed, own_text=own_text)
        if classified is None:
            return None
        return self._route(classified, observed)

    def _route(
        self, classified: _Classified, observed: Observed
    ) -> tuple[Observed, tuple[ActResult, EffectReport]] | None:
        """Packet 4c.4 C2: the only caller of the dispatch, and it takes only a classified
        action. At R2 or above step 3 ends `commit_not_in_step` before any write-ahead; at step
        4 the last refusals before the ask run (`_before_ask`), then the action goes to the
        dispatch with its classification, which runs the gate pass: the declared send (4c.4c2b,
        packet c2b O5) and the caution routes (4c.4c2c, O24, O25). [V2.88] L7: the step 4 path
        never ends `commit_not_in_step`."""
        action, element = classified.action, classified.element
        risk, submit, trigger = classified.risk, classified.submit, classified.trigger
        gated = RISKS.index(risk) >= _R2
        if gated:
            if self.task.step != 4:
                raise _End("blocked", Reason("commit_not_in_step"))
            if not self._before_ask(action, element, observed):
                return None
            if classified.route is None:  # `_after_commit_refusal` refused every other why
                raise AssertionError("an R2 action reaches the dispatch only by an ask route")
        own_text = classified.own_text
        text = self._text(action)
        digest = None if action.text is None else self.ports.fact_of(action.text).digest
        key = None if element is None else _key(action, element, text_digest=digest)
        if key is not None and not self._may_send(key, observed):
            self._refuse("repeat_send", handle=self._handle_of(element))
            return None
        clicked = (
            action.verb == "click" and element is not None and element.role not in ENTER_FIELDS
        )
        if clicked and element is not None:
            self._pre_task_draft(element, observed)
        if self.task.step == 4 and element is not None and (clicked or submit):
            self._foreign_values(element, observed)
        if gated:
            self._check_gate_budgets()
        else:
            self._check_budgets()
        if action.verb in TEXT_VERBS and element is not None:  # [V2.129] (6): before the port
            self._log_text(action, element, text)
        if action.verb in TEXT_VERBS and self._latch(action):  # whatever the type's result
            self.turn.facts.setdefault(self.turn.at, {})["send_text"] = True  # [V2.122] SL-13
        sent = Dispatch(
            action=action,
            runtime_id=() if element is None else element.runtime_id,
            role="" if element is None else element.role,
            name="" if element is None else element.name,
            risk=risk,
            provenance=_provenance(action),
            submit=submit or (gated and action.commit == "send"),  # O21: the full submit hold
            trigger=trigger,
            own_text=own_text,
            text=text,
        )
        result = self._dispatch(sent, element, observed, key, classified if gated else None)
        if classified.own_send and element is not None and result is not None:
            self.own_send_field = element.runtime_id  # [V2.160] (11) CA-21: once delivered
        return result

    def _verb_checks(  # noqa: PLR0911 - one return per verb rule, in order
        self, action: ActionDoc, element: Element | None, listed: Observed, observed: Observed
    ) -> bool | None:
        """The verb's own rules before the risk path. None: refused, or the world moved (the
        batch ends); else whether a Backspace goes to Steer's own text (`Dispatch.own_text`)."""
        if element is None:
            return False
        if action.verb == "type":
            refusal = type_refusal(element, observed.snapshot)
            if refusal is not None:
                self._refuse(refusal, subgoal=action.subgoal, handle=self._handle_of(element))
                return None
            return False if self._type_at_focus(element, listed, observed) else None
        if action.verb == "focus" and element.role not in FIELD_ROLES:
            # [V2.51] (1): a model fault; keyboard focus on a non-field is a step 5 question
            handle = self._handle_of(element)
            self._refuse("focus_needs_field", subgoal=action.subgoal, handle=handle)
            return None
        if action.verb == "focus" and self.task.step == 4 and self._list_open(element, observed):
            handle = self._handle_of(element)
            self._refuse("suggestions_open", subgoal=action.subgoal, handle=handle)
            return None
        if action.verb == "press" and action.key == "Backspace":
            return True if self._own_text(element, observed) else None
        return False

    def _type_at_focus(self, element: Element, listed: Observed, observed: Observed) -> bool:
        """[V2.51] (3), [V2.43] (2): a type goes only where the keyboard focus is. The fault
        follows what the model saw: the listing (or this batch's verified focus) shows the
        focus elsewhere or unread, a refusal and a strike at once; shown there and gone in the
        read it is sent against, the world moved. Both are counted."""
        if self.turn.focused is not None:  # this batch's verified focus overrides the listing
            seen = self.turn.focused == element.runtime_id
        else:
            seen = type_focus_ok(focus=listed.focus, target=element, snapshot=listed.snapshot)
        handle = self._handle_of(element)
        if not seen:
            self.counts.type_unfocused += 1
            self._refuse("type_not_at_focus", handle=handle)
            return False
        if not type_focus_ok(focus=observed.focus, target=element, snapshot=observed.snapshot):
            self.counts.type_unfocused += 1
            self._moved("focus", handle=handle)
            return False
        return True

    def _own_text(self, element: Element, observed: Observed) -> bool:
        """[V2.51] (5): Backspace only on a field holding Steer's own pending text; any other
        filled field is refused (`not_own_text`) and counted."""
        if any(p.field == element.runtime_id for p in self._pending(observed)):
            return True
        self.counts.not_own_text += 1
        self._refuse("not_own_text", handle=self._handle_of(element))
        return False

    def _old(self, observed: Observed) -> bool:
        """[V2.42] RT-19: the resolving observation is older than `REUSE_FRESHNESS_S` (5 s,
        UNMEASURED; the read-cost probe measures it), from its read's completion."""
        return self.ports.clock() - observed.snapshot.taken_at > REUSE_FRESHNESS_S

    def _read_again(
        self, element: Element, listed: Observed, *, press: bool
    ) -> tuple[Observed, Element] | None:
        """[V2.42] RT-19: one fresh read (never a model call). The same element (its RuntimeId,
        held once, same role and name) and the top Document and URL unchanged since the decided-on
        observation: dispatch on it. Otherwise the staleness rule applies (`_Turn.stale_read`).
        Age alone never re-asks."""
        read = self._observe()
        found = [e for e in read.snapshot.elements if e.runtime_id == element.runtime_id]
        same = len(found) == 1 and (found[0].role, normalise_name(found[0].name)) == (
            element.role,
            normalise_name(element.name),
        )
        if same and not stale_observation(listed, read):
            if press and not press_allowed(focus=read.focus, last_acted=found[0].runtime_id):
                self._moved(
                    "focus", read, handle=self._handle_of(element)
                )  # the re-read shows focus moved: never press blind
                return None
            return read, found[0]
        self._moved("page", read)
        return None

    def _moved(self, what: Moved, read: Observed | None = None, handle: int | None = None) -> None:
        """[V2.43] (2): the world moved after the observation the model saw. With nothing
        dispatched this turn, the staleness rule applies to a fresh read (the loop re-asks, no
        refusal). After a send in the same batch, the move only ends the batch, as the batch
        rule does: it is counted with its token and the turn is scored normally, so its send is
        never forgotten (principal re-review: staleness applies when nothing was dispatched)."""
        self.turn.moved_handle = None if what == "page" else handle
        if self.turn.sent > 0:
            self._count_moved(what)
            self.turn.moved_after_send = True
            return
        self.turn.stale_read = self._observe() if read is None else read
        self.turn.moved = what

    def _count_moved(self, what: Moved) -> None:
        """Each kind of world move counted on its own, with its history token."""
        if what == "page":
            self.stale_count += 1
        elif what == "target":
            self.target_changes += 1
        else:
            self.focus_losses += 1
        self._note(WorldMoved(what, self.turn.moved_handle))  # [V2.47]: its element

    def _text(self, action: ActionDoc) -> str | None:
        """RT-36: the text a `type` sends: its param's goal span, or its free text."""
        if action.verb != "type":
            return None
        if action.param is None:
            return action.text
        return self._subgoal(action.subgoal).params[action.param].text

    def _may_send(self, key: ActionKey, observed: Observed) -> bool:
        """[V2.18]: the same send again only after progress, against the previous turn's last
        send and, within this batch, the last one sent (RT-07)."""
        present = frozenset(e.runtime_id for e in observed.snapshot.elements)
        if not self.strikes.may_send(key, present=present):
            return False
        if self.batch_last is None:
            return True
        earlier, effect = self.batch_last
        return not same_action(earlier, key, present) or made_progress(key.verb, effect)

    def _target(self, action: ActionDoc, listed: Observed, observed: Observed) -> Element | None:
        """§8.1: the element the action names, re-resolved; a press goes to the last acted
        element only when the keyboard focus is read there ([V2.6]) and it still holds the same
        role and name (P4)."""
        if action.verb == "wait":
            return None
        if action.verb == "press":
            return self._press_target(listed, observed)
        if action.target is None:  # validate refuses this shape first
            raise AssertionError("target_missing")
        element = self._listed(action.target, listed, observed)
        if element is None and self.handles.element(action.target, listed) is not None:
            self._moved("target", handle=action.target)  # RT-27, [V2.43] (2): listed, then moved
        elif element is None:
            self._refuse("id_not_listed")
        return element

    def _listed(self, handle: int, listed: Observed, now: Observed) -> Element | None:
        """§8.1, [V2.38] RT-17: the element the handle names, only when its RuntimeId is in the
        listing the decision saw and still in `now` with the same role and name."""
        if listed.snapshot.hwnd != now.snapshot.hwnd:
            return None  # another window: nothing listed there (RT-13)
        then = self.handles.element(handle, listed)
        element = self.handles.element(handle, now)
        if then is None or element is None:
            return None
        same = (element.role, normalise_name(element.name)) == (
            then.role,
            normalise_name(then.name),
        )
        return element if same else None

    def _press_target(self, listed: Observed, observed: Observed) -> Element | None:
        """[V2.6], [V2.43] (2): the fault follows what the model could see. Focus elsewhere or
        unread in the listing it saw is its fault (a refusal and a strike); focus on the target
        there and gone now means the world moved (re-observe, re-ask)."""
        acted = self.last_acted
        last = None if acted is None else acted.runtime_id
        handle = None if not last else self.handles.by_rid.get(last)
        if not press_allowed(focus=listed.focus, last_acted=last):
            self._refuse("press_not_at_focus", handle=handle)
            return None
        if not press_allowed(focus=observed.focus, last_acted=last):
            self._moved("focus", handle=handle)
            return None
        element = next((e for e in observed.snapshot.elements if e.runtime_id == last), None)
        if element is None or acted is None:
            self._refuse("press_target_gone", handle=handle)
            return None
        if (element.role, element.name) != (acted.role, acted.name):
            self._refuse("press_target_changed", handle=handle)
            return None
        return element

    def _classify(
        self, action: ActionDoc, element: Element | None, observed: Observed, *, own_text: bool
    ) -> _Classified | None:
        """Packet 4c.4 C1: the action's risk, and whether it is a submit that goes through the
        Enter table ([V2.28] item 1: an Enter on a field, or a click or key that submits pending
        text), after every refusal before routing; None when it was refused. At step 4
        `consent.commit_refusal` runs on every action that sends anything, first: a step limit,
        an undeclared commit (an act that would submit or touch a send's pending text, by the
        pending-text record's span, never the label: [V2.99] (3), [V2.103] Q2), the send
        checks. Step 3 keeps its own path (`not_in_step` for the #530 guards)."""
        if element is None:  # a wait sends nothing; validate refuses a commit on it (RT-42)
            risk = COMMIT_RISK[action.commit]
            self.turn.ratings[self.turn.at] = (risk, None if risk == "R0" else "commit_declared")
            self._note_subgoal(action)
            return _Classified(action, None, risk, submit=False, trigger=False, own_text=own_text)
        if self.task.step == 4 and self._sent_already(action, element):
            return None
        pending = self._pending(observed)
        verdict = action_risk(
            action,
            element,
            goal=self.task.goal,
            observed=observed,
            pending=pending,
            commits=self._commits(),
        )
        own = action.verb in ("type", "focus") and RISKS.index(verdict.risk) >= _R2
        own_send = False
        if self.task.step == 4 and own:
            rated = self._own_send_type(action, element, observed, verdict, pending)
            own_send = action.verb == "type" and rated is not verdict
            verdict = rated
        # the send-text guards read the tier `action_risk` gave: a foreign draft never lifts them
        guard = verdict.commit_text or self._send_guard(action, element, verdict.risk)
        rated = verdict  # [V2.160] (11) CA-20: the counts use the why the rating gave
        drafts: tuple[str, ...] = ()
        if self.task.step == 4:
            verdict, drafts = self._draft_raise(action, element, observed, verdict)
        self.turn.ratings[self.turn.at] = (verdict.risk, verdict.why)  # [V2.67] D
        self._note_subgoal(action)
        if verdict.submit:  # [V2.109] (1): only where it applies
            self.turn.facts.setdefault(self.turn.at, {})["submit"] = True
        if verdict.submit_parent is not None:  # [V2.25]: counted where it fires, once an action
            self.submit_parents[verdict.submit_parent] += 1
        if guard is not None:
            self.turn.facts.setdefault(self.turn.at, {})["commit_text"] = guard
        if self.task.step == 4:
            subgoal = self._subgoal(action.subgoal)
            token = commit_refusal(
                subgoal_commit=subgoal.commit,
                prior=[d.action.commit for d in self.dispatched if d.action.subgoal == subgoal.id],
                action_commit=action.commit,
                verb=action.verb,
                key=action.key,
                raised_by="deny" if RISKS.index(verdict.deny) >= _R2 else None,  # [V2.115] (2)
                params=subgoal.params,
                pending=self.send_record(subgoal),
                submits_pending=guard is not None,
            )
            refused = self._step4_refused(
                action, element, observed, verdict, guard=guard, token=token, rated=rated
            )
            if refused:
                return None
        if verdict.refusal is not None:  # after the commit refusal (step 4 runs it first)
            self._refuse(verdict.refusal, subgoal=action.subgoal, handle=self._handle_of(element))
            return None
        if self.task.step != 4 and guard is not None:
            # [V2.106], [V2.108]: a send's text never leaves by another route: refused as a step
            # limit (the token controller-15 explains); why, counted apart
            self.commit_guards[guard] = self.commit_guards.get(guard, 0) + 1
            self._refuse("not_in_step", subgoal=action.subgoal, handle=self._handle_of(element))
            return None
        high = self.task.step == 4 and RISKS.index(verdict.risk) >= _R2
        route = _ask_route(action, verdict) if high else None
        held = self._own_query(element) if route not in (None, "declared_send") else None
        shown: tuple[str, TextFrom] | None = None
        if held is not None and held.typed.text is not None and _enters(action, element):
            shown = (held.typed.text, "request" if held.typed.span is not None else "agent")
        return _Classified(  # #350: one classification
            action,
            element,
            verdict.risk,
            submit=verdict.submit,
            trigger=verdict.trigger,
            own_text=own_text,
            reasons=tuple(sorted(verdict.reasons)),
            route=route,
            own_send=own_send,
            drafts=drafts if high else (),
            shown=shown,
        )

    def _sent_already(self, action: ActionDoc, element: Element) -> bool:
        """Packet 4c.4d O12, [V2.171] Q-D as amended by [V2.172] (4), GR-08: one send per task.
        After a declared send whose record was not released (a dispatch call that may have sent
        it), any later declared send act, whatever its key, is refused `done_already` before any
        ask: no goal call, no ledger write; counted. Before `_send_guard`'s exemption of the
        declared send. A single call that sent nothing released its record and keeps its retry."""
        if action.commit != "send" or not self.sent_unreleased:
            return False
        if self._muted is None:  # a recompute counts nothing (`_quiet`)
            self.step4.sends_after_send += 1
        self._refuse("done_already", subgoal=action.subgoal, handle=self._handle_of(element))
        return True

    def _step4_refused(  # noqa: PLR0913 - the action, its facts and the commit refusal's token
        self,
        action: ActionDoc,
        element: Element,
        observed: Observed,
        verdict: RiskVerdict,
        *,
        guard: CommitGuard | None,
        token: CommitToken | None,
        rated: RiskVerdict,
    ) -> bool:
        """Step 4, after `commit_refusal` gave `token`: a declared send while latched under any
        subgoal but the frozen send subgoal is a latch refusal, counted as one ([V2.129] (11),
        GS-29); a guard behind a `commit_undeclared` is counted (GR-13 by why); the declared
        send is judged ready before its binding (GS-15); then `_after_commit_refusal`. True:
        refused (or held for readiness)."""
        if guard == "latched" and action.commit == "send":
            token = "commit_undeclared"  # noqa: S105 - a refusal token
        if guard is not None and token == "commit_undeclared":  # noqa: S105 - a token
            self.commit_guards[guard] = self.commit_guards.get(guard, 0) + 1
            why = rated.why  # GR-13 by its rule ([V2.118] (1)); #562: a rating with no rule adds
            if guard == "latched" and RISKS.index(rated.risk) >= _R2 and why is not None:  # none
                self.step4.latched_high[why] = self.step4.latched_high.get(why, 0) + 1
        if token is None and action.commit == "send" and not self._ready(action, observed):
            return True
        subgoal = self._subgoal(action.subgoal)
        if token is None:
            token = self._after_commit_refusal(action, element, observed, subgoal, verdict)
        if token is None:
            return False
        kind = refusal_kind(token, commit_on_row=False)  # [V2.88] L8: no row fact yet
        self._refuse(token, subgoal=action.subgoal, handle=self._handle_of(element), kind=kind)
        return True

    def _after_commit_refusal(
        self,
        action: ActionDoc,
        element: Element,
        observed: Observed,
        subgoal: Subgoal,
        verdict: RiskVerdict,
    ) -> CommitToken | None:
        """Step 4, after `commit_refusal` passed: a declared send binds to its own text and
        target (`_send_bound`); then an action at R2 or above reaches the ask only by a route of
        `ASK_ROUTES` ([V2.116] GR-12), else `commit_undeclared`. A state-verb deny raise is
        counted (GR-19)."""
        if action.commit == "send":
            bound = self._send_bound(action, element, observed, subgoal)
            if bound is not None:
                return bound
        if RISKS.index(verdict.risk) < _R2:
            return None
        route = _ask_route(action, verdict)
        if route is None:
            return "commit_undeclared"
        if route == "state_verb_deny" and verdict.deny == "R3":
            return "not_in_step"  # [V2.160] (10) CA-17: delete, pay, account control
        typed_here = any(
            p.element is not None and p.element.runtime_id == element.runtime_id
            for p in self.pending
        )
        if route == "query_caution_enter" or (_enters(action, element) and typed_here):
            return self._caution_bound(element, observed)  # [V2.168] (2) CB-02
        return None

    def _own_query(self, element: Element) -> _Pending | None:
        """[V2.159] (1): the Enter's own field's pending-text record, when Steer typed it and read
        the type back (its text is then what Steer sent there, a span or generated text, never
        the page's)."""
        held = next(
            (
                p
                for p in self.pending
                if p.element is not None and p.element.runtime_id == element.runtime_id
            ),
            None,
        )
        if held is None or held.typed.text is None or held.typed.typed is None:
            return None
        return held

    def _caution_bound(self, element: Element, observed: Observed) -> CommitToken | None:
        """[V2.159] (1), [V2.160] (6) CA-06: a caution Enter is asked only while its field holds
        exactly what Steer typed there: no such verified type by param, or the field unread now,
        is `composer_unreadable`; another value now is `composer_differs` (as for a send)."""
        held = self._own_query(element)
        if held is None:
            return "composer_unreadable"
        now = self._read_value(element, observed)
        if now is None:
            return "composer_unreadable"
        return None if now == held.typed.typed else "composer_differs"

    def send_record(self, subgoal: Subgoal) -> Sent | None:
        """[V2.88] L3, [V2.90] (1): the pending-text record of the send's content, as the send
        checks see it: the latest field still pending whose typed span is the subgoal's one
        param (by provenance and digest, never by the label on the `type`); None when there is
        none, or the subgoal does not have exactly one param (`no_strict_shape` comes first).
        `read_back`: the digest read right after the verified type equals the span's (None:
        unread)."""
        params = tuple(subgoal.params.values())
        if len(params) != 1:
            return None
        (content,) = params
        typed = next((t for t in reversed(self.typed) if t.span == content), None)
        if typed is None:
            return None
        read = typed.typed
        same = None if read is None else read.digest == self.ports.fact_of(content.text).digest
        return Sent(
            field=typed.field,
            span=typed.span,
            read_back=same,
            landmark=typed.landmark,
            empty_digest=typed.empty_digest,
        )

    def _send_bound(
        self, action: ActionDoc, element: Element, observed: Observed, subgoal: Subgoal
    ) -> CommitToken | None:
        """Step 4, after the send checks: the declared send binds to its own text and target,
        before any ask. GR-07: its target, and for an Enter-send every acting control in the
        field's scope ([V2.129] (3)), carries no raise outside the send class
        (`commit_conflict`). Then (`_unbound`) the send carries only its own text from its own
        field, else `commit_undeclared`, counted by why. GR-06: the composer read again now:
        unread `composer_unreadable`, a digest other than the typed text's `composer_differs`
        ([V2.90] (1))."""
        conflict = _send_conflict(action, deny_facts(action, element, observed))
        if conflict is not None:
            self.step4.send_conflicts[conflict] = self.step4.send_conflicts.get(conflict, 0) + 1
            return "commit_conflict"
        (content,) = subgoal.params.values()  # `commit_refusal` passed: exactly one param
        record = self.send_record(subgoal)
        if record is None:  # `commit_refusal` refuses this first (`send_not_typed`)
            raise AssertionError("send_record")
        field = next((e for e in observed.snapshot.elements if e.runtime_id == record.field), None)
        if action.verb == "press" and field is not None:
            beside_why = self._conflict_beside(field, observed)
            if beside_why is not None:
                counts = self.step4.send_conflicts
                counts[beside_why] = counts.get(beside_why, 0) + 1
                return "commit_conflict"
        why = self._unbound(action, element, observed, content, field)
        if why is not None:
            self.step4.unbound_sends[why] = self.step4.unbound_sends.get(why, 0) + 1
            return "commit_undeclared"
        now = None if field is None else self._read_value(field, observed)
        if now is None:
            return "composer_unreadable"
        if now.digest != self.ports.fact_of(content.text).digest:
            return "composer_differs"
        return None

    def _unbound(  # noqa: PLR0911 - one return per binding rule, in the rulings' order
        self,
        action: ActionDoc,
        element: Element,
        observed: Observed,
        content: GoalSpan,
        field: Element | None,
    ) -> UnboundWhy | None:
        """[V2.115] (1): every pending text is the content param (`other_text`). The record's
        field is in the read (`field_unseen`). GR-04: an Enter-send goes to the live focused
        record field (`focus_off`); a click-send has the record's field in its [V2.22] scope (an
        unread fact is not in it: `out_of_scope`), shared in a container narrower than the
        Document or Main ([V2.129] (4): `wide_scope`). Either way no other field in the scope
        holds text or is unread ([V2.129] (3), (5): `other_field`)."""
        if any(p.typed.span != content for p in self.pending):
            return "other_text"
        if field is None:
            return "field_unseen"
        if action.verb == "press":
            if observed.focus != field.runtime_id or element.runtime_id != field.runtime_id:
                return "focus_off"
            scope = field
        else:
            if beside(observed, field.runtime_id, element) is not True:
                return "out_of_scope"
            if not _narrow(observed, field, element):
                return "wide_scope"
            scope = element
        if self._other_text_in_scope(scope, field.runtime_id, observed, self._editable):
            return "other_field"
        if self._text_untracked(content, field, scope, observed):
            return "text_untracked"
        return None

    def _text_untracked(
        self, content: GoalSpan, field: Element, scope: Element, observed: Observed
    ) -> bool:
        """[V2.129] (6), [V2.130] (6): the log binds the send. Every attempt into another field
        went to a field the current (complete) read still shows and that lies outside the
        send's scope ([V2.22], an unread fact read as in it); every attempt into the record's
        own field carried the content (its span and its digest): text the page later cleared
        may already have left (draft sync, a page script)."""
        wanted = self.ports.fact_of(content.text).digest
        shown = {e.runtime_id: e for e in observed.snapshot.elements}
        for attempt in self.text_log:
            if attempt.field == field.runtime_id:
                if attempt.span != content or attempt.digest != wanted:
                    return True
                continue
            if not attempt.field or attempt.field not in shown:
                return True  # vanished, or never known
            if beside(observed, attempt.field, scope) is not False:
                return True
        return False

    def _conflict_beside(self, field: Element, observed: Observed) -> SendConflict | None:
        """[V2.129] (3), [V2.130] (8): GR-07 and the money reading over every acting control in
        the Enter-send's field scope."""
        for control in observed.snapshot.elements:
            if control.role not in ACTING_ROLES or control.runtime_id == field.runtime_id:
                continue
            if beside(observed, field.runtime_id, control) is not True:
                continue
            click = ActionDoc(verb="click", target=control.id, subgoal="_scope")
            facts = deny_facts(click, control, observed)
            if raised_outside_send(facts):
                return "control_in_scope"
            if money_reading(facts):
                return "money"
        return None

    def _other_text_in_scope(
        self,
        target: Element,
        field: RuntimeId,
        observed: Observed,
        editable: Callable[[Element], bool | None] | None = None,
    ) -> bool:
        """GR-04, [V2.129] (5), [V2.130] (5), [V2.133] (1): a field other than the send's own in
        the target's [V2.22] scope, of any field role (an Edit, a ComboBox, a Document other
        than the top page Document), that holds text, whose value or secure flag was not read,
        or a Document whose editability was not read: it would go out with the send. A
        Document is a field only when `editable` reads it so (judged then like an Edit); one
        read not editable is no field; with no reader (the send-shape probe's walk) every
        Document reads unread and refuses. A missing fact reads as in scope (`scope_fields`'
        rule)."""
        top = top_document(observed.snapshot)
        for held in observed.snapshot.elements:
            if held.role not in FIELD_ROLES or held.runtime_id in (field, target.runtime_id):
                continue
            if top is not None and held.runtime_id == top.runtime_id:
                continue  # the page itself is not a field
            if top is not None and under(held, top.id, observed) is False:
                continue  # the browser frame (an address bar) is never in scope
            if beside(observed, held.runtime_id, target) is False:
                continue
            if held.role == "Document":
                known = None if editable is None else editable(held)
                if known is None:
                    return True  # [V2.130] (5): editability unread
                if not known:
                    continue  # [V2.133] (1): a Document that cannot be edited is no field
            if held.secure or held.id in observed.snapshot.unread_secure:
                return True
            value = self._read_value(held, observed)
            if value is None or value.filled:
                return True
        return False

    def _before_ask(self, action: ActionDoc, element: Element | None, observed: Observed) -> bool:
        """Packet 4c.4 D5, D8, step 4: the refusals between the commit refusal and the ask.
        Readiness first ([V2.115] (3), GR-10; the declared send was judged before its binding,
        [V2.129] (11)); then a target with no name has no action key: a limit standing on the
        subgoal, counted, its own token kept in the final reason ([V2.93] Q2, [V2.103] Q13).
        False: refused."""
        if action.commit != "send" and not self._ready(action, observed):
            return False
        if element is not None and unnamed(element.name):  # GR-11: the one predicate
            self.step4.unnamed_targets += 1
            self._refuse(UNNAMED_TARGET, subgoal=action.subgoal, handle=self._handle_of(element))
            return False
        if element is not None and self._list_left_open(action, element):
            return False
        wanted = STATE_WANTED.get(action.verb)
        if element is None or wanted is None or action.commit != "none":
            return True
        if self.ports.read_state(element, wanted) is True:  # [V2.160] (9) CA-15
            self._refuse("in_state", subgoal=action.subgoal, handle=self._handle_of(element))
            return False
        return True

    def _editable(self, element: Element) -> bool | None:
        """[V2.133] (1): the element's editability, read live (`Step4Ports.read_editable`);
        None when unread (it then refuses, never guesses)."""
        return self._step4_ports().read_editable(element)

    def _draft_raise(
        self, action: ActionDoc, element: Element, observed: Observed, verdict: RiskVerdict
    ) -> tuple[RiskVerdict, tuple[str, ...]]:
        """Step 4, after `action_risk` (step 3 never runs it), raise-only. GR-03 ([V2.118] (11)):
        an activation (a click on a non-field, an Enter on an acting role, a Space; never a
        field or a state-set role, as the [V2.22] submit rule), or an Enter on a field (it
        submits its form, [V2.160] (7)), below R2 whose submit scope
        holds a foreign draft, an unread value or a secure field (`_foreign_in_scope`) is R2,
        `foreign_draft`, asked and counted. SL-03/SL-04 ([V2.122], [V2.135] Q12): an unnamed
        one is R2 while any field of its scope Document holds text, Steer's included, or is
        unread or secure (`_text_in_document`); it has no key, so `_before_ask` refuses it
        `commit_target_unnamed`, never asked, counted apart. [V2.168] (2), (5): the causes
        found are also given back as the ask's closed reasons, and an act already at R2 gets
        them too (the person is told that someone else's text goes with it)."""
        kind = action_class(action, element.role)
        activation = kind == "activation" and element.role not in NOT_A_SUBMIT
        if not activation and kind != "enter_field":  # [V2.160] (7): an Enter submits its form
            return verdict, ()
        if RISKS.index(verdict.risk) >= _R2:
            found = self._foreign_in_scope(element, observed) if _complete(observed) else ()
            return verdict, _draft_reasons(found)
        causes: tuple[DraftCause, ...]
        if not _complete(observed):
            causes = ("not_ready",)  # [V2.160] (2): a field may be missing from this read
        elif activation and unnamed(element.name):
            if not self._text_in_document(element, observed):
                return verdict, ()
            self.step4.unnamed_drafts += 1
            causes = ()
        else:
            causes = self._foreign_in_scope(element, observed)
            if not causes:
                return verdict, ()
        for cause in causes:
            self.step4.foreign_drafts[cause] = self.step4.foreign_drafts.get(cause, 0) + 1
        raised = dataclasses.replace(verdict, risk="R2", why="foreign_draft")
        return raised, _draft_reasons(causes)

    def _foreign_in_scope(self, target: Element, observed: Observed) -> tuple[DraftCause, ...]:
        """GR-03: a field in the activation's [V2.22] scope (`scope_fields`, a missing fact
        reads as in it) that is secure or its secure flag unread (its fill state is unknown),
        or whose value reads filled or unread, other than one of Steer's pending fields still
        holding exactly what Steer typed (the submit rule judges those). Every cause present, in
        a fixed order ([V2.168] (5))."""
        mine = {
            p.element.runtime_id
            for p in self.pending
            if p.element is not None and p.value is not None and p.value == p.typed.typed
        }
        found: set[DraftCause] = set()
        for held in scope_fields(observed, target):
            if held.secure or held.id in observed.snapshot.unread_secure:
                found.add("secure")
                continue
            if held.runtime_id in mine:
                continue
            value = self._read_value(held, observed)
            if value is None:
                found.add("unread")
            elif value.filled:
                found.add("filled")
        return tuple(c for c in get_args(DraftCause) if c in found)

    def _text_in_document(self, target: Element, observed: Observed) -> bool:
        """SL-03/SL-04: a field (an Edit or a ComboBox) anywhere in the target's scope Document
        (its outermost Document, else the top one) that is secure or unread, or holds text,
        whoever typed it. [V2.160] (1) CA-01: a field the read cannot place (a broken parent
        chain) counts as inside, and a broken chain above the target never narrows the scope to
        an inner Document (the top one is scanned)."""
        snapshot = observed.snapshot
        by_id = {e.id: e for e in snapshot.elements}
        inner = (
            None if _placed(target, by_id) is None else _scope_document(snapshot, target.runtime_id)
        )
        scope = inner or top_document(snapshot)
        if scope is None:
            return True  # no Document read: nothing proves the page holds no text
        for held in snapshot.elements:
            if held.role not in ENTER_FIELDS or _placed(held, by_id, scope.id) is False:
                continue
            if held.secure or held.id in snapshot.unread_secure:
                return True
            value = self._read_value(held, observed)
            if value is None or value.filled:
                return True
        return False

    def _list_left_open(self, action: ActionDoc, element: Element) -> bool:
        """[V2.168] (3) CB-04: a caution Enter in a ComboBox whose suggestion list reads
        expanded, or whose expanded state is unread, would submit the highlighted option while
        the field still shows Steer's text: refused `suggestions_open`, counted. An Edit is not
        judged."""
        if action.commit != "none" or not _enters(action, element) or element.role != "ComboBox":
            return False
        if self.ports.read_state(element, "expanded") is False:
            return False
        self._refuse("suggestions_open", subgoal=action.subgoal, handle=self._handle_of(element))
        return True

    def _list_open(self, target: Element, observed: Observed) -> bool:
        """[V2.125] FH-07, step 4: the live focus sits in another field whose suggestion list
        is open (a ComboBox read expanded, or its state unread): a focus elsewhere could
        commit the highlighted option on blur. The focus read unread, or on a field of
        another role, is not judged here (a recorded limit)."""
        focused = observed.focus
        if focused is None or focused == target.runtime_id:
            return False
        held = next((e for e in observed.snapshot.elements if e.runtime_id == focused), None)
        if held is None or held.role != "ComboBox":
            return False
        if under(target, held.id, observed) is True:
            return False  # [V2.160] (11) CA-23: inside the list's own box, no blur
        return self.ports.read_state(held, "expanded") is not False

    # ---- the gated send (4c.4c2b) -----------------------------------------------------------

    def _step4_ports(self) -> Step4Ports:
        ports = self.ports.step4
        if ports is None:  # `run_task` refuses a step 4 task without them
            raise AssertionError("step 4 ports")
        return ports

    def _gate_request(self, classified: _Classified, observed: Observed) -> GateRequest:
        """[V2.135] Q1, Q4, packet c2b O6, c2c, E6: the one builder of a gated action's request,
        at the ask and again on every recompute. A declared send's text is the content param's
        span text, from the request (never a value read from the page, never a name); a caution
        route carries no text and commits nothing. The target's role, name and automation id
        (the click's button, the composer an Enter goes to, the state verb's control) and the
        window title are page strings shown for identity; the reasons are the verdict's closed
        tokens and the route's (`ROUTE_REASONS`). Goal reasons never enter it (GC-18)."""
        action, element, route = classified.action, classified.element, classified.route
        if element is None or route is None:
            raise AssertionError("a gated action has a target and a route")
        send = route == "declared_send"
        text = next(iter(self._subgoal(action.subgoal).params.values())).text if send else None
        text_from: TextFrom | None = None if text is None else "request"
        if classified.shown is not None:  # [V2.159] (1), [V2.168] (2): what the Enter submits
            text, text_from = classified.shown
        return GateRequest(
            action_key=self._step4_ports().ledger.key_for(action, element, text=None),
            verb=action.verb,
            commit=action.commit,
            risk=classified.risk,
            role=element.role,
            name=element.name,
            text=text,
            text_from=text_from,
            window=observed.snapshot.title,
            submits_pending=send,
            reasons=tuple(
                dict.fromkeys((*classified.reasons, *ROUTE_REASONS[route], *classified.drafts))
            ),
            automation_id=element.automation_id,
            option=action.option if action.verb in OPTION_VERBS else None,
            key=action.key if action.verb == "press" else None,
        )

    def _scope_values(
        self, target: Element, observed: Observed
    ) -> tuple[tuple[RuntimeId, str], ...]:
        """[V2.160] (4) CA-04: the act's own field (an Enter's) and every field in its [V2.22]
        scope, each with its value digest, or `secure` (never read) or `unread`, by RuntimeId."""
        fields = [target] if target.role in ENTER_FIELDS else []
        out: list[tuple[RuntimeId, str]] = []
        for held in (*fields, *scope_fields(observed, target)):
            if held.secure or held.id in observed.snapshot.unread_secure:
                out.append((held.runtime_id, "secure"))
                continue
            value = self._read_value(held, observed)
            out.append((held.runtime_id, "unread" if value is None else value.digest))
        return tuple(sorted(out))

    def _gate_steps(
        self,
        pass_: _GatePass,
        observed: Observed,
        dispatch: Callable[[GateDecision], ActionResult],
    ) -> GateSteps:
        """The gate's world steps over the step 4 ports, bound to the observed window's handle.
        The checks and the after-yes step are the same full recompute ([V2.136] Q2); the
        admission takes the classified risk; the kill flag is the switch's read ([V2.135]
        Q18)."""
        step4 = self._step4_ports()
        hwnd = observed.snapshot.hwnd
        risk = pass_.request.risk
        kind = pass_.ledger.kind
        return GateSteps(
            checks=lambda: self._recheck(pass_),
            admit=lambda key: step4.ledger.admit(key, risk, kind=kind),
            goal_check=self._goal_check,
            ask=self._ask,
            foreground_at_ask=lambda: step4.foreground(hwnd),
            keys_released=step4.keys_released,
            raise_window=lambda: step4.raise_window(hwnd),
            after_yes=lambda: self._recompute(pass_),
            ledger=pass_.ledger,
            input_since_answer=lambda: self._input_checked(pass_),
            same_foreground=lambda: step4.same_foreground(hwnd),
            killed=lambda: self.ports.interrupted() is not None,
            dispatch=dispatch,
            prove_keyboard=step4.prove_keyboard,  # [V2.240] (1)
            proof_clock=self.ports.clock,
        )

    def _input_checked(self, pass_: _GatePass) -> InputClass | None:
        """The gate's input check; [V2.158] (1): when it finds none, its start on the loop's
        clock (the act port's, the one the monitor's last input is compared on) is noted on
        the pass's adapter, so the armed key refuses only input after it. Read before the
        monitor, so input during the read counts as after."""
        at = self.ports.clock()
        who = self._step4_ports().input_since_answer()
        if who is None:
            pass_.ledger.note_input_checked(at)
        return who

    def _recheck(self, pass_: _GatePass) -> RefusalToken | None:
        """[V2.136] Q2: the checks step: the full recompute must equal the request, else
        `screen_changed_during_ask` (or a composer token, kept)."""
        fresh = self._recompute(pass_)
        if isinstance(fresh, GateRequest):
            return None if fresh == pass_.request else "screen_changed_during_ask"
        return fresh

    def _recompute(self, pass_: _GatePass) -> GateRequest | RefusalToken:  # noqa: PLR0911 - one per rule
        """[V2.135] Q3, [V2.136] Q2, packet c2b O12: a fresh observe in the bound window, both it
        and the read the request was built on with the address read ([V2.145] (1), counted
        `url_unread`), and not stale against that read ([V2.141] (1)); the same RuntimeId once,
        with the same role and name; the WHOLE classification again on that read (the commit
        refusal, the latch, the re-rated verdict, the ask route, readiness, the send binding
        and the composer re-read), with nothing counted or recorded (`_quiet`); then the
        request rebuilt by the one builder. Any failure is `screen_changed_during_ask` (world,
        no strike), except `composer_differs` and `composer_unreadable`, which keep their
        tokens."""
        first = pass_.classified
        element = first.element
        if element is None:
            raise AssertionError("a gated send has a target")
        fresh = self._observe()
        bound = pass_.observed
        if not (_address_read(bound) and _address_read(fresh)):
            self.step4.url_unread += 1  # [V2.145] (1): the navigation check needs both
            return "screen_changed_during_ask"
        if fresh.snapshot.hwnd != bound.snapshot.hwnd or stale_observation(bound, fresh):
            return "screen_changed_during_ask"  # [V2.141] (1): another window, page or URL
        found = [e for e in fresh.snapshot.elements if e.runtime_id == element.runtime_id]
        same = len(found) == 1 and (found[0].role, normalise_name(found[0].name)) == (
            element.role,
            normalise_name(element.name),
        )
        if not same:
            return "screen_changed_during_ask"
        self.fresh = {}  # every value read again on this read
        with self._quiet() as refused:
            again = self._classify(first.action, found[0], fresh, own_text=first.own_text)
            ready = again is not None and self._before_ask(again.action, again.element, fresh)
        kept = [t for t in refused if t in ("composer_differs", "composer_unreadable")]
        if kept:
            return "composer_differs" if "composer_differs" in kept else "composer_unreadable"
        if refused or again is None or not ready or again.route != first.route:
            return "screen_changed_during_ask"  # [V2.160] (3): a raise gone is no route
        if first.route != "declared_send" and self._scope_values(found[0], fresh) != pass_.scope:
            return "screen_changed_during_ask"  # [V2.160] (4): a draft changed under the ask
        pass_.reads.append((fresh, found[0]))
        pass_.ledger.rebase(fresh.snapshot)  # [V2.141] (2): the record's before
        return self._gate_request(again, fresh)

    @contextmanager
    def _quiet(self) -> Iterator[list[str]]:
        """Packet c2b O12: the classification run again leaves the task as it was: its
        refusals are collected (`_refuse`, `_ready`), and every count, trace fact and record
        it touches is put back."""
        saved = (
            copy.deepcopy(self.step4),
            dict(self.commit_guards),
            dict(self.submit_parents),
            self.not_ready_streak,
            self.own_send_field,
            list(self.typed),
            list(self.pending),
            dict(self.turn.ratings),
            copy.deepcopy(self.turn.facts),
            self.undeclared_seen,
        )
        refused: list[str] = []
        self._muted = refused
        try:
            yield refused
        finally:
            self._muted = None
            (
                self.step4,
                self.commit_guards,
                self.submit_parents,
                self.not_ready_streak,
                self.own_send_field,
                self.typed,
                self.pending,
                self.turn.ratings,
                self.turn.facts,
                self.undeclared_seen,
            ) = saved

    def _goal_check(self, row: GoalRow) -> GoalChecked:
        """[V2.110] (1), (4), [V2.113] (a), (c), packet c2b O10, O11: the goal check within the
        calls left (none left: not run, `goal_not_run`); its calls and usage counted. A kill
        goes up with its calls counted and nothing asked; an error that is not the model's
        counts one call, makes the usage incomplete and ends `stopped/goal_check_error`."""
        calls_left = self.task.budgets.max_model_calls - self.model_calls
        try:
            checked = goal_check_within(self._step4_ports().goal_check, row, calls_left=calls_left)
        except PortInterrupted as exc:
            made = calls_made(exc)
            self.model_calls += made
            if made:
                self._spend(None)
            raise
        except Exception as exc:
            self.model_calls += 1
            self._spend(None)
            self.step4.goal_check_errors += 1
            raise _End("stopped", Reason("goal_check_error")) from exc
        self.model_calls += checked.calls
        if checked.calls:
            self._spend(checked.usage)
        return checked

    def _ask(self, ask: Ask) -> str:
        """[V2.110] (10), [V2.136] Q7, packet c2b O9: the person's wait, read on the ask-wait
        clock around the ask, is summed (outside the wall budget at step 4); a yes that came
        after `ASK_TIMEOUT_S` is `unanswered` (never granted); a late no or kill keeps its own
        meaning ([V2.141] (6); the live port's own timeout is the real bound, 4c.5)."""
        step4 = self._step4_ports()
        self.step4.asks += 1
        started = step4.ask_wait_clock()
        try:
            answer = step4.ask(ask)
        finally:
            waited = step4.ask_wait_clock() - started
            self.step4.ask_wait_s += waited
        late_yes = waited > ASK_TIMEOUT_S and answers(answer, "yes", ask.decision_id)
        return "unanswered" if late_yes else answer  # [V2.141] (6): a late no or kill stands

    def _gate_error(self, exc: SteerError) -> _End:
        """[V2.99] (2), [V2.135] Q8, packet c2b O14: a decision id the ledger already holds ends
        `blocked/decision_id_reused`; a yes that cannot be spent `stopped/gate_internal`; both
        counted. [V2.141] (8) SA-14: a ledger error during the pass (the id check's read other
        than `record_unknown`) ends `blocked/wal_unavailable`, counted. Any other error goes
        up."""
        if isinstance(exc, WalError):
            self.step4.ledger_errors += 1
            return _End("blocked", Reason("wal_unavailable"))
        if exc.code is ErrorCode.GATE_BLOCKED and exc.message == "decision_id_reused":
            self.step4.decision_ids_reused += 1
            return _End("blocked", Reason("decision_id_reused"))
        if exc.code is ErrorCode.GATE_BLOCKED and exc.message in {
            "yes_not_spendable",
            KEY_ALREADY_ARMED,  # [V2.158] (7) AG-14
        }:
            self.step4.gate_internal += 1
            return _End("stopped", Reason("gate_internal"))
        raise exc

    def _gate_end(
        self, end: GateEnd, pass_: _GatePass, acts: Sequence[ActResult]
    ) -> ActResult | None:
        """Packet c2b O14, O15, [V2.98] A: after a dispatch call, the record's events are
        closed once (a kill or a stopped retry after a call that sent nothing releases it).
        Dispatched and delivered: the act, for the watch. Not delivered, by one call or two
        ([V2.141] (3)): released, and the act is refused `not_delivered` (the model may try
        again through a new pass). Uncertain or unknown: the task ends `send_unverified`. A
        refusal: recorded with its kind, or `blocked/wal_unavailable` when a void failed in
        this pass ([V2.136] Q9). An end: its own reason; a kill by the switch's token."""
        if acts and end.kind != "dispatched":
            (pass_.close.killed if end.token == "killed" else pass_.close.stopped)()  # noqa: S105
        self._count_details(acts)
        closed = self._close_events(pass_, end, acts) if acts else None
        send = pass_.classified.route == "declared_send"
        if closed is not None and not send:
            self._count_close(closed)
        if end.kind == "dispatched":
            act = acts[-1]
            if send and (closed is None or closed == "not_delivered"):
                self.step4.send_outcome = "not_dispatched" if closed else None
            if closed == "not_delivered":  # every route: the act port's before-send stops
                self._unbound_after_arm(act, pass_)
                self._stopped_before_send(act)
            if not send or closed is None or closed == "not_delivered":
                return act  # c2c: a caution record closed already unless delivered
            self.step4.send_outcome = "unknown"
            detail = act.action.evidence.get("detail")
            if isinstance(detail, str) and detail in TAKEOVER_TOKENS:
                raise _End("stopped", Reason(detail))
            raise _End("blocked", Reason("send_unverified"))
        if send:
            self.step4.send_outcome = "not_dispatched"
        if end.kind == "refused":
            if pass_.ledger.void_failed_this_pass:
                raise _End("blocked", Reason("wal_unavailable"))
            self._gate_refused(end.token, pass_)
            return None
        if end.token == "killed":  # noqa: S105 - [V2.135] Q18: the switch's own token
            self._check_interrupt()
            raise _End("stopped", Reason("killed"))
        if end.token is None or end.status is None:
            raise AssertionError("a gate end carries its token and status")
        raise _End(end.status, GATE_ENDS[end.token])

    def _stopped_before_send(self, act: ActResult) -> None:
        """[V2.141] SA-13: the act port gives a gated act stopped before any activating input
        back as not delivered (its record is released, above); the task ends as the stop ends
        an ungated act (`go`): a covered window `window_covered`, an interruption by the
        switch's token, or `port_interrupted_unlatched` when the switch is not latched."""
        detail = act.action.evidence.get("detail")
        if detail == COVERED_BEFORE_SEND:
            raise _End("stopped", Reason("window_covered"))
        if detail == INTERRUPTED_BEFORE_SEND:
            self._check_interrupt()
            raise _End("stopped", Reason("port_interrupted_unlatched"))

    def _gate_refused(self, token: str | None, pass_: _GatePass) -> None:
        """Packet c2b O14, O16: a gate refusal with its kind; a done key split by the content
        digest ([V2.93] Q6): the same text is `done_already` (a model fault), other text on the
        same key `done_other_content` (a step limit with its own final token)."""
        gate = pass_.classified
        handle = self._handle_of(gate.element)
        if token == "done_already":  # noqa: S105 - a refusal token
            request = pass_.request
            split, _kind = self._step4_ports().ledger.done_kind(
                request.action_key, content=request.text
            )
            done: Step4Refusal | RefusalToken = (
                "done_other_content" if split == "done_other_content" else "done_already"
            )
            self._refuse(done, subgoal=gate.action.subgoal, handle=handle)
            self.turn.neutral = self.turn.neutral or done in NO_STRIKE_GATE
            return
        refused = _gate_token(token)
        kind = refusal_kind(refused, commit_on_row=False)
        self._refuse(refused, subgoal=gate.action.subgoal, handle=handle, kind=kind)
        self.turn.neutral = self.turn.neutral or refused in NO_STRIKE_GATE  # [V2.141] (5)

    def _close_events(
        self, pass_: _GatePass, end: GateEnd, acts: Sequence[ActResult]
    ) -> str | None:
        """[V2.98] A: the record's close from the dispatch calls' events; a ledger error ends
        `blocked/wal_unavailable` (the settle then leaves it unknown or open), never a crash.
        [V2.158] (6) AG-08: counted, and a kill or the person's takeover in the same pass keeps
        its own class (never relabelled by the ledger)."""
        try:
            return pass_.close.close()
        except WalError as exc:
            self.step4.ledger_errors += 1
            if end.kind == "ended" and end.token == "killed":  # noqa: S105 - a gate token
                self._check_interrupt()
            detail = end.token if end.kind == "ended" else acts[-1].action.evidence.get("detail")
            if detail == "killed":
                raise _End("stopped", Reason("killed")) from exc
            if isinstance(detail, str) and detail in TAKEOVER_TOKENS:
                raise _End("stopped", Reason(detail)) from exc
            if end.kind == "dispatched" and detail == INTERRUPTED_BEFORE_SEND:
                self._check_interrupt()  # a kill keeps its class; nothing else does
            raise _End("blocked", Reason("wal_unavailable")) from exc  # [V2.168] (6) CB-09

    def _count_details(self, acts: Sequence[ActResult]) -> None:
        """[V2.158] (7) AG-18: each gate call's gated port detail, counted per detail."""
        for act in acts:
            detail = act.action.evidence.get("detail")
            if detail in GATED_PORT_DETAILS:
                counts = self.step4.port_details
                counts[detail] = counts.get(detail, 0) + 1

    def _unbound_after_arm(self, act: ActResult, pass_: _GatePass) -> None:
        """[V2.158] (4) AG-05: `gate_unbound` on a pass whose adapter armed the key is a wiring
        fault, never a world refusal: the task ends stopped/gate_internal (counted), and the
        person is not asked again (the record was released above)."""
        if act.action.evidence.get("detail") == GATE_UNBOUND and pass_.ledger.key_armed:
            self.step4.gate_internal += 1
            raise _End("stopped", Reason("gate_internal"))

    def _judge_sent(
        self, pass_: _GatePass, watched: Watched, sent: Dispatch, before: Observed
    ) -> SendVerdict:
        """[V2.186], packet 4c.4d O1: the verdict on a held declared send, once, from its full
        hold (`send_judge.judge_send`: the raw value read, the pattern reads, the verdict),
        stored by the record's action key. `acted` and the scope Document are the values the
        watch's observer was given (`observer_scope`); the record's before is the after-yes
        read ([V2.141] (2)); the sent field's record (its empty digest) is the one made at type
        time."""
        record = pass_.ledger.acting
        if record is None:
            raise AssertionError("a held send closes an acting record")
        if not isinstance(watched, HeldWatch):  # the watch port's wiring fault: counted
            raise TypeError("a full hold returns a HeldWatch")
        subgoal = self._subgoal(sent.action.subgoal)
        acted, scope = observer_scope(before, sent, full_hold=True)
        step4 = self._step4_ports()
        judged = judge_send(
            CommitRecord(record.action_key, record.subgoal, record.phase, record.before),
            watched,
            sent=self.send_record(subgoal),
            span=next(iter(subgoal.params.values())),
            acted=acted,
            scope_document=scope,
            read_raw_value=step4.read_raw_value,
            read_pattern_facts=step4.read_pattern_facts,
            interrupted=self.ports.interrupted,
        )
        self.verdicts[record.action_key] = (subgoal.id, judged.verdict)
        self.raw_left = judged.raw
        return judged.verdict

    def _sent_verdict(
        self, pass_: _GatePass, watched: Watched, sent: Dispatch, before: Observed
    ) -> None:
        """Packet 4c.4d O4, O5: a held send the verdict did not prove ends here
        (`_close_sent`); a proven one closes done and ticks its subgoal (`_send_proven`), and
        the task goes on."""
        try:
            verdict = self._judge_sent(pass_, watched, sent, before)
        except (PortInterrupted, SteerError, ControllerError):
            self._close_held(pass_, watched)  # [V2.172]: no verdict; the kill's own ending
            raise
        except Exception:  # noqa: BLE001 - [V2.186]: any other fault is not proven, counted
            self.step4.gate_internal += 1
            self._close_sent(pass_, watched)
        if not verdict.proven:  # [V2.171] Q-C: terminal, by code, no model call
            counts = self.step4  # O16: record-only, never history ([V2.94] (1))
            for token in verdict.final_tokens:
                counts.verdict_tokens[token] = counts.verdict_tokens.get(token, 0) + 1
            for token in verdict.mid_tokens:  # [V2.196] (3): counted apart
                counts.verdict_mid_tokens[token] = counts.verdict_mid_tokens.get(token, 0) + 1
            self._close_sent(pass_, watched)
        self._send_proven(pass_, watched, sent)

    def _send_proven(self, pass_: _GatePass, watched: Watched, sent: Dispatch) -> None:
        """Packet 4c.4d O5, [V2.171] Q-E as amended by [V2.172] (5): the ONE place a send record
        closes `delivered_verified` (done) and a commit subgoal is ticked, with the proof kind
        `send_verdict`; `send_outcome` is `appeared` (the text appeared, never that it was
        received: [V2.188] SV-02). Reached only from a proven verdict (`_sent_verdict`)."""
        try:
            pass_.close.close_effect(DONE_SENT)
        except WalError as exc:
            self.step4.ledger_errors += 1
            raise _End("blocked", Reason("wal_unavailable")) from exc
        self.step4.send_outcome = "appeared"
        self.turn.facts.setdefault(self.turn.at, {})["send_verdict"] = "proven"  # O11
        self.send_latched = False  # O11, [V2.118] (1): the latch's one lift, here alone
        self.step4.latch_lifted = True
        self._tick(self._subgoal(sent.action.subgoal), how="send_verdict", at=watched.after)

    def _close_sent(self, pass_: _GatePass, watched: Watched) -> NoReturn:
        """[V2.135] Q5, packet 4c.4d O4, [V2.171] Q-C: a held send the verdict did not prove:
        its record closes by `close_token` of the final report (never `delivered_verified`; it
        stays unsettled, so the next start is refused), and the task ends at once
        `blocked/send_not_confirmed`: no model call after the dispatch, no retry, the latch
        stays. `send_unverified` keeps meaning an uncertain or unknown delivery."""
        self.turn.facts.setdefault(self.turn.at, {})["send_verdict"] = "not_proven"  # O11
        if not self._close_held(pass_, watched):
            raise _End("blocked", Reason("wal_unavailable"))
        self.step4.send_outcome = "dispatched_not_confirmed"
        raise _End("blocked", Reason("send_not_confirmed"))

    def _close_held(self, pass_: _GatePass, watched: Watched) -> bool:
        """A held send's record closes by `close_token` of the hold's final report (it stays
        unsettled), whenever no proven verdict closed it: not proven, an internal fault, or a
        kill or port error after the hold ([V2.172]). False: the ledger refused the write
        (counted; the record stays open and the next start is refused)."""
        outcome = close_token(watched.report, kind="commit", full_hold=watched.timed_out)
        try:
            pass_.close.close_effect(outcome)
        except WalError:
            self.step4.ledger_errors += 1
            return False
        return True

    def _close_caution(self, pass_: _GatePass, report: EffectReport, *, verified: bool) -> None:
        """[V2.136] Q6, packet c2c O24, O25: a delivered caution record closes once, after its
        post-check (`verified`: the state verb's wanted state read back, or the Enter table's
        outcome that results arrived) and before the task goes on, so no record is acting when
        the next pass starts. A record the dispatch close already closed (nothing delivered,
        or a delivery not certain) is left as it is."""
        if pass_.ledger.acting is None:
            return
        outcome = close_caution(report, verified=verified)
        try:
            pass_.close.close_effect(outcome)
        except WalError as exc:
            self.step4.ledger_errors += 1
            raise _End("blocked", Reason("wal_unavailable")) from exc
        self._count_close(outcome)

    def _count_close(self, outcome: str) -> None:
        """[V2.159] (6): a caution record's close, counted by outcome."""
        self.step4.caution_closes[outcome] = self.step4.caution_closes.get(outcome, 0) + 1

    def _mark_pass(self, end: GateEnd | None, route: AskRoute, *, consented: bool) -> None:
        """Packet c2b O23, [V2.135] Q11: the turn trace marks the gated action with closed facts
        only: its route, how the pass ended (none when it raised), and `consented` when a
        dispatch call was made after a yes (the scanner's exemption); no id, name or text."""
        facts = self.turn.facts.setdefault(self.turn.at, {})
        facts["ask_route"] = route
        if end is not None:
            facts["gate_end"] = end.token if end.token is not None else "dispatched"
        if consented:
            facts["consented"] = True

    def _count_pass(self, pass_: _GatePass) -> None:
        """[V2.138] (2): the pass's own ledger counts, summed into the step 4 outcome."""
        self.step4.void_failed += pass_.ledger.void_failed
        self.step4.void_refused += pass_.ledger.void_refused
        self.step4.settle_failed += pass_.close.settle_failed

    def _ready(self, action: ActionDoc, observed: Observed) -> bool:
        """[V2.102] SC-10, [V2.103] Q6: the read the record's before would hold is a stable full
        read on a page neither young nor growing, else a world refusal, no strike, and a new
        attempt is judged again; three in a row end the task (GR-09, [V2.118] (8)). The count
        resets on a ready read or a delivered dispatch that is not a wait (GS-16)."""
        if _complete(observed):
            self.not_ready_streak = 0
            return True
        if self._muted is not None:  # a recompute (`_quiet`): a token, never a count or an end
            self._refuse("before_not_ready")
            return False
        self.not_ready_streak += 1
        self._refuse("before_not_ready", subgoal=action.subgoal)
        if self.not_ready_streak >= NOT_READY_LIMIT:
            raise _End("blocked", Reason("before_not_ready"))
        self.turn.neutral = True  # no strike
        return False

    def _note_subgoal(self, action: ActionDoc) -> None:
        """#537 principal: in a task that declares a commit, each rated action's trace record
        carries its subgoal's position among the task's subgoals (never its id), so the scanner
        derives the send-text latch from the decision facts, apart from `_latch`'s own mark.
        Written only where it applies: a task with no commit (every step 3 golden) gets none."""
        if any(s.commit != "none" for s in self.subgoals):
            position = next(i for i, s in enumerate(self.subgoals) if s.id == action.subgoal)
            self.turn.facts.setdefault(self.turn.at, {})["subgoal"] = position

    def _commits(self) -> CommitScope:
        """[V2.106], [V2.108]: the frozen subgoals and the spans a send will transmit."""
        return CommitScope(self.subgoals, send_spans(self.subgoals, step=self.task.step))

    def _send_guard(self, action: ActionDoc, element: Element, risk: Risk) -> CommitGuard | None:
        """[V2.116] (1) the latch: once the task's send-text latch is set (`_latch`), only a type,
        a focus, a scroll (not a step 3 or 4 verb today: unreachable until a step offers it) or a
        wait at R0 or R1 goes out, whatever the target, anywhere; an act at R2 or above is refused
        too at step 4 (GR-13, type and focus included), while step 3 keeps ending
        `commit_not_in_step` for an act already at R2 (#530 CS-11). At step 4 the declared send
        is exempt, checked first: its own binding rules decide it (`_classify`, [V2.115] (1),
        GR-04). [V2.108] (2) the target-name rule, below R2: an activation of an element whose
        name (or a choose's option) holds every word of a send param, latched or not."""
        high = RISKS.index(risk) >= _R2
        step4 = self.task.step == 4
        if step4 and action.commit == "send" and self._subgoal(action.subgoal).commit == "send":
            return None  # [V2.120] (1), [V2.129] (11) GS-29: only under the frozen send subgoal
        allowed = action.verb in QUARANTINE_VERBS and not high
        if self.send_latched and not allowed and (step4 or not high):
            return "latched"
        if high or action.verb in QUARANTINE_VERBS:
            return None
        scope = self._commits()
        option = action.option if action.verb in OPTION_VERBS else None
        if names_send(element.name, scope) or (option is not None and names_send(option, scope)):
            return "target_name"
        return None

    def _own_send_type(  # noqa: PLR0911 - one return per condition, in the ruling's order
        self,
        action: ActionDoc,
        element: Element,
        observed: Observed,
        verdict: RiskVerdict,
        pending: Sequence[PendingText],
    ) -> RiskVerdict:
        """[V2.129] (2), [V2.130] (2), step 4, the TYPE half: the send's own typing into a
        target v1's words read as a send control is not a commit and not asked when ALL hold:
        (a) an Edit, or a Document read editable live ([V2.133] (1), `read_editable`; unread
        refuses), never a ComboBox; (c) the text is the frozen send subgoal's content param by
        span provenance; (f) no money reading on the target; (b) re-rated with its send-class
        words gone it is below R2; (d) the field read empty; (e) one such field per task. Then the
        re-rated verdict stands (it latches as any send text does); else the R2 verdict stays
        and is refused `commit_undeclared`, counted by why. The field is taken when the type is
        dispatched (`_route`, [V2.134] note), not here."""

        def refused(why: SendTypeWhy) -> RiskVerdict:
            self.step4.send_types[why] = self.step4.send_types.get(why, 0) + 1
            return verdict

        if not carries_send_word(deny_facts(action, element, observed)):
            return verdict  # [V2.134] (3): not a send-class raise; refused, never counted here
        focus = action.verb == "focus"
        document = element.role == "Document" and (focus or self._editable(element) is True)
        if element.role != "Edit" and not document:
            return refused("not_an_edit")  # never a ComboBox; a Document a live read allows
        sends = [s for s in self.subgoals if s.commit == "send" and len(s.params) == 1]
        if len(sends) == 1 and action.subgoal != sends[0].id:
            return refused("not_send_subgoal")  # [V2.134] (1): the span alone cannot tell
        if focus:
            return self._own_send_focus(action, element, observed, verdict, pending, sends=sends)
        span = (
            None if action.param is None else self._subgoal(action.subgoal).params.get(action.param)
        )
        if len(sends) != 1 or span is None or span not in sends[0].params.values():
            return refused("not_the_content")
        if money_reading(deny_facts(action, element, observed)):
            return refused("money")
        again = self._stripped_risk(action, element, observed, pending)
        if RISKS.index(again.risk) >= _R2:
            return refused("other_raise")
        value = self._read_value(element, observed)
        if value is None or value.filled:
            return refused("not_read_empty")
        if self.own_send_field not in (None, element.runtime_id):
            return refused("second_field")
        self.step4.send_types["allowed"] = self.step4.send_types.get("allowed", 0) + 1
        return again

    def _own_send_focus(  # noqa: PLR0913 - the action, its facts and the frozen send subgoals
        self,
        action: ActionDoc,
        element: Element,
        observed: Observed,
        verdict: RiskVerdict,
        pending: Sequence[PendingText],
        *,
        sends: Sequence[Subgoal],
    ) -> RiskVerdict:
        """[V2.130] (2), the FOCUS half (after #541): a focus on a send-class-only target is
        allowed while the task holds a frozen send subgoal, on the type half's conditions that
        apply: no money reading (f), and re-rated below R2 with its send-class words gone (b).
        An Edit, or a Document the act port's editable-target rule judges by a live read (a
        focus never goes to anything else, [V2.124], [V2.128]); never a ComboBox."""

        def refused(why: SendTypeWhy) -> RiskVerdict:
            self.step4.send_types[why] = self.step4.send_types.get(why, 0) + 1
            return verdict

        if len(sends) != 1:
            return refused("no_send")
        if money_reading(deny_facts(action, element, observed)):
            return refused("money")
        again = self._stripped_risk(action, element, observed, pending)
        if RISKS.index(again.risk) >= _R2:
            return refused("other_raise")
        self.step4.send_types["focus_allowed"] = self.step4.send_types.get("focus_allowed", 0) + 1
        return again

    def _stripped_risk(
        self,
        action: ActionDoc,
        element: Element,
        observed: Observed,
        pending: Sequence[PendingText],
    ) -> RiskVerdict:
        """[V2.130] (2) (b): the action re-rated on its target with the send-class words gone
        from its name and automation id."""
        stripped = dataclasses.replace(
            element,
            name=strip_send_words(element.name),
            automation_id=strip_send_id(element.automation_id),
        )
        return action_risk(
            action,
            stripped,
            goal=self.task.goal,
            observed=observed,
            pending=pending,
            commits=self._commits(),
        )

    def _log_text(self, action: ActionDoc, element: Element, text: str | None) -> None:
        """[V2.129] (6), [V2.130] (6): every text dispatch attempt of the task, logged before
        the port call (whatever it returns, a raise included): the field and the text's span
        (None: free text) and digest. In memory only, never the text ([V2.103] Q5)."""
        param = action.param
        span = None if param is None else self._subgoal(action.subgoal).params.get(param)
        digest = None if text is None else self.ports.fact_of(text).digest
        self.text_log.append(_TextAttempt(element.runtime_id, span, digest))

    def _latch(self, action: ActionDoc) -> bool:
        """[V2.116] ROOT FIX: set the task's send-text latch when Steer dispatches a type whose
        span is a send param (`query.send_spans`: step 3 any param of a send subgoal, step 4 the
        content param), or any free-text type while a send is declared, whatever the delivery or
        read-back result. Only a proven send's verdict lifts it (`_send_proven`, packet 4c.4d
        O11, [V2.135] Q16), and a later latching type sets it again; a declined, voided,
        unanswered, uncertain or not proven send, or a kill, keeps it, as do a dropped record,
        an emptied or re-mounted field, a replaced top Document, a navigation or a retype.
        True: this type is send text (marked in the trace)."""
        scope = self._commits()
        if not scope.sends:
            return False
        param = action.param
        span = None if param is None else self._subgoal(action.subgoal).params.get(param)
        latches = span is None or is_send_text(span, scope)
        if latches:
            self.send_latched = True
        return latches

    def _pending(self, observed: Observed) -> list[PendingText]:
        """[V2.37] P2, [V2.38] RT-03: every field typed into in this task that may still hold the
        text, found by RuntimeId or else by its ledger identity under the same top Document.
        Several identity matches keep it pending, read as unread. A replaced top Document, a
        field proven gone (no match of either kind on a stable observation) or emptied ends it."""
        top = top_document(observed.snapshot)
        scope = None if top is None else top.runtime_id
        kept: list[_Typed] = []
        out: list[PendingText] = []
        found: list[_Pending] = []
        complete = _complete(observed)
        for typed in self.typed:
            replaced = typed.scope is not None and scope is not None and typed.scope != scope
            if replaced and complete:
                continue  # a replaced top Document ends it; an unreadable one proves nothing
            matches = [] if replaced else _matches(typed, observed)
            if not matches:
                if not complete:  # [V2.116] GR-01: never dropped on a read that is not complete
                    kept.append(typed)  # gone is not proven on a read that may be partial
                    found.append(_Pending(typed, None, None))
                    out.append(  # #530 CS-04: still pending, its place unknown
                        PendingText(
                            typed.field,
                            typed.typed,
                            None,
                            typed.search,
                            typed.goal_span,
                            typed.span,
                            seen=False,
                        )
                    )
                continue
            field = matches[0]
            now = None if len(matches) > 1 else self._read_value(field, observed)
            if now is not None and not now.filled and complete:
                continue  # emptied: no longer pending ([V2.122] SL-11: on a complete read only)
            kept.append(typed)
            found.append(_Pending(typed, field if len(matches) == 1 else None, now))
            out.append(
                PendingText(
                    field.runtime_id, typed.typed, now, typed.search, typed.goal_span, typed.span
                )
            )
        self.typed = kept
        self.pending = found
        return out

    def _foreign_values(self, target: Element, observed: Observed) -> None:
        """#525 CR-03, [V2.100] (1), step 4: a click on a non-field, or any submit, may send every
        field in its [V2.22] scope (`scope_fields`, the submit scope `_pre_task_draft` reads).
        A field there that reads filled or unread, other than one of Steer's own pending fields
        still holding exactly what Steer typed, holds words Steer cannot know (a prefilled
        query): the submitted words are unknown for the rest of the task, counted once per
        action. Secure fields are never read and are skipped."""
        mine = {
            p.element.runtime_id: p
            for p in self.pending
            if p.element is not None and p.value is not None and p.value == p.typed.typed
        }
        for held in scope_fields(observed, target):
            if held.secure or held.id in observed.snapshot.unread_secure:
                continue
            if held.runtime_id in mine:
                continue
            value = self._read_value(held, observed)
            if value is None or value.filled:
                self._submitted_unknown()
                return

    def _values_beside(
        self, element: Element | None, report: EffectReport, after: Observed
    ) -> None:
        """[V2.105] CR-04, step 4: the scope's content changed after an action while a filled
        field in the scope Document (the acted element's outermost Document, else the top one)
        holds a value that is not Steer's typed text by digest: an instant-update page may have
        read it with no submit, so the submitted words are unknown for the rest of the task
        (counted once per action). An unread value fails closed; secure fields are never read.
        It widens `_foreign_values` (kept: it reads the scope before a click or submit, so a
        field a navigation then removes is still seen)."""
        if self.task.step != 4 or not report.classes & CONTENT_CHANGES:
            return
        self._scan_values(None if element is None else element.runtime_id, after)

    def _scan_values(
        self, acted: tuple[int, ...] | None, after: Observed, *, at: int | None = None
    ) -> None:
        """CR-04's scan on one read: every listed non-secure field in the scope Document, its
        value read fresh (#525 re-review: never served from the reads taken before the action),
        that reads unread, or filled and not Steer's typed text by digest, makes the submitted
        words unknown."""
        self.fresh = {}
        snapshot = after.snapshot
        scope = None if acted is None else _scope_document(snapshot, acted)
        scope = scope or top_document(snapshot)
        if scope is None:
            return
        by_id = {e.id: e for e in snapshot.elements}
        typed = {t.field: t.typed for t in self.typed}
        for held in snapshot.elements:
            if held.role not in ENTER_FIELDS or not _inside(held, by_id, scope.runtime_id):
                continue
            if held.secure or held.id in snapshot.unread_secure:
                continue
            value = self._read_value(held, after)
            if value is not None and not value.filled:
                continue
            if value is not None and typed.get(held.runtime_id) == value:
                continue
            self._submitted_unknown(at)
            return

    def _pre_task_draft(self, target: Element, observed: Observed) -> None:
        """[V2.64] Two, [V2.37]'s recorded limit: count the click once when a field in its scope
        holds text and has no pending-text record. A count only, never a refusal; secure fields
        are never read, and the reads stop at the first filled one."""
        mine = {m.runtime_id for typed in self.typed for m in _matches(typed, observed)}
        for held in scope_fields(observed, target):
            if held.runtime_id in mine:
                continue
            value = self._read_value(held, observed)
            if value is not None and value.filled:
                self.pre_task_draft_clicks += 1
                return

    def _readers(self, observed: Observed) -> Readers:
        """[V2.29] Q2: the claim checks' live reads, bound to the ports, taken at the claim and
        never served from an earlier read (#331 review); a secure or secure-unread field is
        never read."""

        def read_value(element: Element) -> ValueFact | None:
            if element.secure or element.id in observed.snapshot.unread_secure:
                return None
            return self.ports.read_value(element)

        return Readers(
            read_state=self.ports.read_state, read_value=read_value, fact_of=self.ports.fact_of
        )

    def _typed_fields(self) -> tuple[tuple[int, ...], ...]:
        """[V2.38] RT-39: the echo guards are task-wide: every field Steer typed into in the
        task, whether its text is still pending or not."""
        return tuple(dict.fromkeys(e.field for e in self.ever))

    def _acted(self) -> tuple[int, ...] | None:
        """[V2.73]: the element whose outermost Document scopes the carriers (the [V2.3]
        observer scope rule): the most recently acted element in the task, whatever subgoal its
        action was labelled with; None when nothing was acted on (the observer's own rule)."""
        return None if self.last_acted is None else self.last_acted.runtime_id

    def _log_entry(self, sent: Dispatch, act: ActResult, report: EffectReport) -> LogEntry:
        """[V2.46], §8.6: the action as closed tokens and its task handle; never the target's
        name and never the typed text (a type names its param)."""
        action = sent.action
        read = {True: None, False: "mismatch", None: None}[act.read_back]
        if action.verb in READ_BACK_VERBS and act.read_back is None:
            read = "unread"
        return LogEntry(
            verb=action.verb,
            handle=self.handles.by_rid.get(sent.runtime_id) if sent.runtime_id else None,
            role=log_role(sent.role) if sent.runtime_id else "unknown",
            subgoal=action.subgoal,
            param=action.param if action.verb == "type" else None,
            delivery=act.delivery.value,
            classes=tuple(sorted(report.classes)),
            tokens=tuple(sorted(report.tokens)),
            read_back=read,
        )

    def _echo(self, subgoal: Subgoal) -> bool:
        """[V2.38] RT-39: the subgoal's words are text Steer typed anywhere in the task; any
        generated text counts, since its words are not kept."""
        words = {folded(span.text) for span in subgoal.params.values()}
        return any(e.words is None or folded(e.words) in words for e in self.ever)

    def _read_value(self, element: Element, observed: Observed) -> ValueFact | None:
        """[V2.29] Q2: never read a field whose secure flag is set or unread; one read per
        element per action."""
        if element.secure or element.id in observed.snapshot.unread_secure:
            return None
        if element.runtime_id not in self.fresh:
            self.fresh[element.runtime_id] = self.ports.read_value(element)
        return self.fresh[element.runtime_id]

    def _may_pass(self, element: Element) -> None:
        """What ends a gated action before its pass starts, so before any ask: the pass cap,
        a record still open, and [V2.209] (2) a target role the ledger would refuse, checked
        with the ledger's own rule (`record.closed_role`)."""
        if self.step4.idle_passes >= GATE_PASS_LIMIT:  # [V2.141] (5), [V2.159] (5)
            raise _End("blocked", Reason("gate_pass_limit"))
        if self.record_open():  # c2c invariant; [V2.159] (2): never a crash
            self.step4.gate_internal += 1
            raise _End("stopped", Reason("gate_internal"))
        if not closed_role(element.role):  # no role text on the line: the token only
            raise _End("blocked", Reason("role_unlisted"))

    def _dispatch(
        self,
        sent: Dispatch,
        element: Element | None,
        observed: Observed,
        key: ActionKey | None,
        gate: _Classified | None = None,
    ) -> tuple[Observed, tuple[ActResult, EffectReport]] | None:
        """The one place an action is sent ([V2.99] (3)). Packet c2b O5: a classified declared
        send (`gate`) goes through `consent.gate_pass`, its dispatch the lambda below; the pass,
        the watch and the record's close run inside the close's `settling` ([V2.138] (4))."""
        if gate is None:
            before = observed
            if element is not None:  # [V2.28] item 3: the target's own value, just before it
                before = _with_value(observed, self._read_value(element, observed))
            return self._after_act(sent, element, observed, key, before=before, act=self._act(sent))
        route = gate.route
        if element is None or route is None:
            raise AssertionError("a gated action has a target and a route")
        self._may_pass(element)
        self.step4.gate_passes += 1
        request = self._gate_request(gate, observed)
        step4 = self._step4_ports()
        facts = RecordFacts(
            subgoal=self._subgoal(gate.action.subgoal).id,
            verb=sent.action.verb,
            role=element.role,
            before=observed.snapshot,
            kind="commit" if route == "declared_send" else "caution",
            content=request.text,
        )
        ledger = GateRecordLedger(step4.ledger, facts, step4.gate_key)  # [V2.138] (2): per pass
        self.record_open = lambda: ledger.acting is not None
        scope = () if route == "declared_send" else self._scope_values(element, observed)
        close = DispatchClose(step4.ledger, ledger)
        pass_ = _GatePass(gate, request, ledger, close, observed, scope=scope)
        acts: list[ActResult] = []
        dispatch = pass_.close.dispatch(lambda _decision: self._act(sent, gate_calls=acts).action)
        steps = self._gate_steps(pass_, observed, dispatch)
        asks = self.step4.asks
        try:
            with pass_.close.settling():
                end: GateEnd | None = None
                try:
                    end = gate_pass(
                        request, steps, self.consents, task_id=self.task.id, goal=self.task.goal
                    )
                except SteerError as exc:
                    raise self._gate_error(exc) from exc
                finally:  # [V2.141] (7) SA-10: marked whatever ends the pass
                    called = bool(pass_.close.events)  # a dispatch call was made, or raised
                    self._mark_pass(end, route, consented=called)
                    if end is None and called and route == "declared_send":
                        self.step4.send_outcome = "unknown"  # a call may have landed
                act = self._gate_end(end, pass_, acts)
                if act is None:
                    return None
                read, found = pass_.reads[-1]  # [V2.141] (2): the read after the yes
                before = _with_value(read, self._read_value(found, read))
                return self._after_act(sent, found, read, key, before=before, act=act, gated=pass_)
        finally:
            step4.gate_key.disarm()  # [V2.154] (1): whatever the close or the settle did
            step4.gated_act_ended()  # [V2.240] (5): the periodic probe's key-up again
            self._count_pass(pass_)
            self.step4.idle_passes += not pass_.close.events  # [V2.159] (5)
            if route == "state_verb_deny" and self.step4.asks > asks:
                self.step4.state_verb_deny += 1  # GR-19: counted when asked

    def _after_act(  # noqa: PLR0913 - the dispatch, its facts and what the act returned
        self,
        sent: Dispatch,
        element: Element | None,
        observed: Observed,
        key: ActionKey | None,
        *,
        before: Observed,
        act: ActResult,
        gated: _GatePass | None = None,
    ) -> tuple[Observed, tuple[ActResult, EffectReport]] | None:
        """What follows an act: a takeover or nothing sent ends here; else the watch, and its
        facts. A gated send closes its record at the end of the hold and ends the task
        (`_close_sent`), never through the Enter table ([V2.135] Q5, O21). A gated caution act
        closes its record after its post-check (the Enter table, or the state verb's read-back)
        and the task goes on (`_close_caution`, packet c2c)."""
        detail = act.action.evidence.get("detail")
        if isinstance(detail, str) and detail in TAKEOVER_TOKENS:
            # [V2.57] LW-05, [V2.58] (2): a person, or another Steer, before or during the input
            raise _End("stopped", Reason(detail))
        nothing = act.delivery is Delivery.NOT_DELIVERED
        if nothing and (gated is not None or not act.action.skipped):  # [V2.141] (8) SA-15
            self._not_delivered(act, element)
            return None
        self._count_toggles(act)
        if sent.action.verb == "focus" and act.read_back is True and element is not None:
            self.turn.focused = element.runtime_id
        pending_before = list(self.pending)  # each pending field as found just before dispatch
        send = gated is not None and gated.classified.route == "declared_send"
        watch_started = self.ports.clock()
        if send:  # [V2.171] Q-A, [V2.176]: a gated declared send's full hold, never ended early
            self.step4.send_outcome = "unknown"  # [V2.172]: a kill or port error leaves it so
            self.sent_unreleased = True  # O12: delivered, so no second send in this task
            watched = self.ports.watch(before, sent, full_hold=True)
        else:
            watched = self.ports.watch(before, sent)
        kind: WatchKind = "submit" if send else watch_kind(sent)  # [V2.176]: a held submit
        self.turn.watches.append(WatchFacts(kind, self.ports.clock() - watch_started))
        # [V2.48]: counted only once the watch returned; one that raised (a kill, a port error)
        # never reached a deadline verdict and is in neither count
        counted = self.watch_counts[kind]
        counted[0] += 1
        counted[1] += watched.timed_out
        self.read_costs.append(watched.read_cost)
        self.turn.sent += 1
        report = watched.report
        self.turn.action, self.turn.effect = key, report
        if key is not None:
            self.batch_last = (key, report)
        if element is not None:
            self.last_acted = _acted(element, observed)
        self._note(self._log_entry(sent, act, report))
        if gated is not None and send:
            self._sent_verdict(gated, watched, sent, before)
        owner = sent.action.subgoal
        if owner is not None and sent.action.verb in VERIFYING_VERBS and act.read_back is True:
            self.verified_at[owner] = self.turn.number  # [V2.85] (i): the last one
        if element is not None and _focus_left(sent, element, watched.after):
            self.counts.focus_moved_after_press += 1  # [V2.43] (1): seen and counted, no extra read
            self._note(FocusMovedAfterPress(self._handle_of(element)))
        if not report.classes <= {"none", "unknown"}:
            self.refusal = None  # [V2.12]: progress resets the refusal that decides the status
        self._post_check(sent, element, observed, watched, act, pending_before, gated)
        if element is not None and sent.action.verb == "type":
            self._remember_type(
                sent, element, observed, verified=act.read_back is True, held=before.acted_value
            )
        self._values_beside(element, report, watched.after)
        return self._after(watched.after), (act, report)

    def _post_check(  # noqa: PLR0913, PLR0917 - the dispatch and what its watch returned
        self,
        sent: Dispatch,
        element: Element | None,
        before: Observed,
        watched: Watched,
        act: ActResult,
        pending: Sequence[_Pending],
        gated: _GatePass | None,
    ) -> None:
        """A submit's words and the Enter table ([V2.28] item 1); a gated caution act's record
        closes on its post-check before an `unexpected_effect` stops the task (packet c2c: the
        Enter table's results-arrived outcome for a caution Enter, else the state verb's
        read-back)."""
        route = None if gated is None else gated.classified.route
        if route == "declared_send":  # [V2.171]: a proven send is never judged by the Enter table
            self._submitted(element, pending)
            return
        delivered = (Delivery.DELIVERED_VERIFIED, Delivery.DELIVERED_UNVERIFIED)
        # [V2.159] (3): a foreign_draft act is a plain activation: delivered settles it
        proven = route == "foreign_draft" and act.delivery in delivered
        proven = proven or (route == "state_verb_deny" and act.read_back is True)
        if sent.submit:
            if self.task.step == 4:
                self._submitted(element, pending)
            entered = self._judge_submit(element, before=before, watched=watched, pending=pending)
            results = route == "query_caution_enter" and entered.outcome == "expected"
            if gated is not None:
                self._close_caution(gated, watched.report, verified=proven or results)
            if entered.outcome == "unexpected_effect":
                raise _End("stopped", Reason("unexpected_effect"))
        elif gated is not None:
            self._close_caution(gated, watched.report, verified=proven)

    def _count_toggles(self, act: ActResult) -> None:
        if act.action.verb != "wait" and act.delivery is not Delivery.NOT_DELIVERED:
            self.not_ready_streak = 0  # [V2.129] (11), GS-16: a delivered dispatch, not a wait
        self._count_toggled(act)

    def _count_toggled(self, act: ActResult) -> None:
        """[V2.52] (a): a second Toggle that fired, one refused, and one the re-read made
        unneeded (the wanted state arrived late), each counted on its own."""
        evidence = act.action.evidence
        if evidence.get("toggles") == 2:
            self.counts.second_toggles += 1
        elif evidence.get("detail") == "second_toggle_refused":
            self.counts.second_toggles_refused += 1
        elif evidence.get("detail") == "settled_on_reread":
            self.counts.toggles_settled_on_reread += 1

    def _not_delivered(self, act: ActResult, element: Element | None) -> None:
        """Nothing was sent. The act port's takeover (the person kept using the machine) stops
        the task as the switch's would; its wall cap is the wall budget; a field that already
        held text goes back to the controller as its own token ([V2.51] (5)), counted."""
        detail = act.action.evidence.get("detail")
        if isinstance(detail, str) and detail in TAKEOVER_TOKENS:
            raise _End("stopped", Reason(detail))
        if detail == "wall_budget":
            self._check_budgets()
        if detail == "field_not_empty":
            self.counts.fields_not_empty += 1
            self._refuse("field_not_empty", handle=self._handle_of(element), detail=detail)
            return
        self._refuse("not_delivered", handle=self._handle_of(element), detail=detail, cause=detail)

    def _judge_submit(
        self,
        element: Element | None,
        *,
        before: Observed,
        watched: Watched,
        pending: Sequence[_Pending],
    ) -> EnterOutcome:
        """[V2.28] item 1: the Enter table once, on the final report. `unexpected_effect` stops
        the task (the caller raises it, after a gated record's close); any other row is a closed
        token for the controller. A report the watch did not hold (neither conclusive nor to the
        guard) is not final (#335 review): the stops of rows 1, 2, 3 and 3b rest on facts that do
        not depend on timing and stand; row 4 depends on timing, reached only after the hold
        ([V2.28]), so it and every row that does not stop are `unknown`, row 5."""
        outcome = enter_outcome(
            watched.report,
            before=before,
            after=watched.after,
            typed_field=self._submitted_field(element, watched.after, pending),
        )
        held = watched.timed_out or watched.conclusive_ms is not None
        if not held and (outcome.outcome != "unexpected_effect" or outcome.row == "4"):
            outcome = EnterOutcome("back_to_controller", "unknown", "5")
        self._note(Entered(outcome.token, outcome.row))
        return outcome

    def _submitted_field(
        self, element: Element | None, after: Observed, pending: Sequence[_Pending]
    ) -> FieldState:
        """Row 2's fact: the typed field the submit sent, read again on the final report. The
        Enter's own field when it was pending; else every pending field (the worst state wins:
        emptied, then unread, then gone, then kept). Each is found again by its `_Typed` record,
        so a field re-rendered with the same identity is still the field (#335 review, RT-03)."""
        fields = _sent_fields(element, pending)
        if not fields:
            return "not_typed"
        self.fresh = {}
        states = [self._field_now(p, after) for p in fields]
        order: tuple[FieldState, ...] = ("emptied", "unread", "gone", "kept")
        return next(worst for worst in order if worst in states)

    def _submitted(self, element: Element | None, pending: Sequence[_Pending]) -> None:
        """[V2.100] (1), [V2.103] Q4: the words a submit sent, with no text read: each sent
        field's typed words when its value digest, read just before the submit, equals the
        typed text's; otherwise (unread, completed by the page, or no record of Steer's) the
        submitted words are unknown for the rest of the task, counted once per submit."""
        fields = _sent_fields(element, pending)
        if fields and all(p.value is not None and p.value == p.typed.typed for p in fields):
            for sent in fields:
                self.inputs.submitted |= sent.typed.words
            return
        self._submitted_unknown()

    def _submitted_unknown(self, at: int | None = None) -> None:
        """[V2.103] Q4: the submitted words are unknown from here on; counted once per action
        (`at`: -1 for the scan of a listing a claim is judged on)."""
        self.inputs.submitted_unread = True
        action = (self.turn.number, self.turn.at if at is None else at)
        if self.unknown_at != action:
            self.unknown_at = action
            self.step4.submitted_unread += 1

    def _field_now(self, pending: _Pending, after: Observed) -> FieldState:
        """One pending field on the final report. Unmatched or ambiguous before the submit, or
        ambiguous now, it is `unread`: row 2 then gives `unknown`, never a guess."""
        if pending.element is None:
            return "unread"
        matches = _matches(pending.typed, after)
        if len(matches) > 1:
            return "unread"
        now = matches[0] if matches else None
        read = None if now is None else self._read_value(now, after)
        return field_state(pending.value, read, present=now is not None)

    def _mark_acted(self, target: int | None) -> None:
        """#366 P5: the dispatched target's handle on the turn whose Decision named it."""
        turns = self.listing.turns
        if target is None or not turns:
            return
        turns[-1] = replace(turns[-1], acted=turns[-1].acted | {target})

    def _act(self, sent: Dispatch, *, gate_calls: list[ActResult] | None = None) -> ActResult:
        """[V2.25] (c): one local retry when nothing was sent, under the same decision, unless
        the person stopped the task in between (RT-15). Packet c2b O13: a call of a gate pass
        (`gate_calls` collects the pass's results) never retries here: the gate's own retry is
        the only one, on the same `Dispatch`, one entry in `dispatched` per pass. [V2.141] (7):
        the pass has one act fact, its last call's (`raised` when that call raised)."""
        repeat = bool(gate_calls)  # a later call of the same gate pass
        if not repeat:  # before the call: an act that raises may still have landed
            self.dispatched.append(sent)
            self._mark_acted(sent.action.target)
        try:
            act = self.ports.act(sent)
        except BaseException:
            if gate_calls is not None:
                self._act_fact(ActFact(sent.action.verb, "raised"), replace=repeat)
            raise
        if gate_calls is not None:
            gate_calls.append(act)
        elif may_retry(risk=sent.risk, verified=False, report=None, act=act.action):
            self._check_interrupt()
            act = self.ports.act(sent)
        result = "skipped" if act.action.skipped else act.delivery.value
        self._act_fact(ActFact(sent.action.verb, result), replace=repeat)  # [V2.67] D
        return act

    def _act_fact(self, fact: ActFact, *, replace: bool) -> None:
        if replace:
            self.turn.acts[-1] = fact
        else:
            self.turn.acts.append(fact)

    def _remember_type(
        self,
        sent: Dispatch,
        element: Element,
        observed: Observed,
        *,
        verified: bool,
        held: ValueFact | None,
    ) -> None:
        """P1/RT-02: every type that may have sent text is pending; its typed value is read only
        after a verified type, else unread (never a query). `held` is the field's value read
        just before the type (None: unread); D11 records the empty composer's digest from it."""
        self.fresh.pop(element.runtime_id, None)  # the value after the type, not before it
        top = top_document(observed.snapshot)
        text_words = frozenset(_tokens(sent.text or ""))
        if self.task.step == 4:  # [V2.100] (1), [V2.94] (2): in memory only
            self.inputs.typed |= text_words
            self.inputs.typed_unread = self.inputs.typed_unread or not verified
            self.inputs.generated = self.inputs.generated or sent.provenance == "generated"
        param = sent.action.param
        subgoal = self._subgoal(sent.action.subgoal)
        span = subgoal.params.get(param) if param is not None else None
        typed = _Typed(
            field=element.runtime_id,
            identity=_identity(element),
            scope=None if top is None else top.runtime_id,
            typed=self.ports.fact_of(sent.text) if verified and sent.text else None,
            search=search_facts(observed, element.runtime_id),
            goal_span=sent.provenance == "goal_span",
            words=text_words,
            span=span,
            landmark=_landmark_at(observed, element.runtime_id),
            text=sent.text,
            empty_digest=self._empty_digest(observed, element, held),
        )
        self.typed = [t for t in self.typed if t.field != typed.field]
        self.typed.append(typed)
        words = None if span is None else span.text
        self.ever.append(_Ever(element.runtime_id, words))
        if param is None and sent.text:  # packet rev 5 item 5: masked out of the audit's view
            self.free_texts.append(sent.text)

    def _empty_digest(
        self, observed: Observed, element: Element, held: ValueFact | None
    ) -> str | None:
        """Packet 4c.4d O7 (D11), [V2.102] SC-22: at step 4, the field's composer digest on
        `observed` when `held` (its value read just before the type) shows it empty; None when
        unread or filled. Step 3 records none."""
        if self.task.step != 4 or held is None or held.filled:
            return None
        return composer_digest(observed.snapshot, element.runtime_id)

    def _after(self, after: Observed) -> Observed:
        """[V2.11] decision 6: reuse the watch's after only when it is full, stable and fresh."""
        after = self._in_domain(after)  # stamped like every observation (RT-11)
        age = self.ports.clock() - after.snapshot.taken_at
        if after.tier == "full" and after.snapshot.stable and age <= REUSE_FRESHNESS_S:
            return after
        return self._observe()

    def _judge_turn_start(self, observed: Observed) -> None:
        """[V2.67] A: the read a decision is about to be made on is judged first; when that
        closes the task, the model call this turn would have made is not made and is counted."""
        proven = len(self.proven)
        read, self.next_read = self.next_read, "turn_start"
        try:
            self._auto_proofs(observed, read)
        except _End as end:
            if end.status == "done" and len(self.proven) > proven:
                self.saved_calls += 1
            raise

    def _auto_proofs(self, observed: Observed, read_kind: ProofRead) -> None:
        """§7.1, [V2.67] A: the code-only proof runs on every full observation code takes (the
        turn-start read, the stale re-read and the after-action read), for each open subgoal
        with a change signal since its baseline: same rules, guards and baseline, every param on
        this one read ([V2.39]). Only a stable full-tier read is judged, never a poll (a page
        still growing is: its evidence is there). The same read is judged once. [V2.67] D: every
        attempt, a skipped read and a closed gate included, goes to the turn's trace record with
        every condition it rests on."""
        if observed is self.judged:
            return
        self.judged = observed
        tracing = self.ports.turn_trace is not None  # #444: no trace work without a sink
        skipped: Skipped | None = None
        if observed.tier != "full":
            skipped = "poll"
        elif not observed.snapshot.stable:
            skipped = "unstable"
        for position, subgoal in enumerate(self.subgoals):  # the trace's 0-based positions
            if subgoal.id in self.proven:
                continue
            if subgoal.closes != "page":
                continue  # [V2.39]: the navigated auto proof closes only a page subgoal
            if subgoal.commit != "none":
                continue  # #474: a commit subgoal closes only in the strict tier (step 4)
            baseline = self._baseline(subgoal.id)  # [V2.72]: every open page subgoal is judged
            gate = None if skipped is not None else _change_gate(baseline, observed)
            if gate is None:
                if tracing:
                    self.turn.proofs.append(
                        _attempt(position, read_kind, observed, skipped, gate, None)
                    )
                continue
            judged = judge(
                subgoal,
                baseline,
                observed,
                typed=self._typed_fields(),
                acted=self._acted(),
                echo=self._echo(subgoal),
                allow_file=self._allow_file(),
            )
            if tracing:
                self.turn.proofs.append(_attempt(position, read_kind, observed, None, gate, judged))
            if judged.proof is not None:
                self._tick(subgoal, how=judged.proof, at=observed)
        if skipped is None:
            self._check_done(observed)

    # ---- refusals, guards -----------------------------------------------------------------

    def _refuse(
        self,
        *tokens: RefusalWord,
        subgoal: str | None = None,
        handle: int | None = None,
        detail: object = None,
        cause: object = None,
        kind: RefusalKind | None = None,
    ) -> None:
        """[V2.11] decision 4, [V2.37] P5: nothing dispatched is a refusal with a token and a
        strike; it replaces the latest refusal, whatever its kind. [V2.42] RT-29: several tokens
        take the kind by priority and every token is recorded. RT-30: a policy or step-limit
        refusal also attaches to the refused action's subgoal and stands until it is proven.
        [V2.85] (iv): the history shows `cause`, the act's own closed detail, in place of the
        broader `not_delivered` when code knows one; the kind and the counts stay the token's."""
        if self._muted is not None:  # a recompute (`_quiet`): collected, never recorded
            self._muted.extend(tokens)
            return
        derived, token = refusal_of(tokens)
        if kind is None or len(tokens) != 1:
            kind = derived  # [V2.88] L8: a one-token refusal may carry its own kind
        if kind == "step" and token == "commit_undeclared":  # noqa: S105 - [V2.129] (10)
            self.undeclared_seen = True
        self.refusal = (kind, token)
        shown = detail_token(detail)  # [V2.67] D: every token, closed, with its detail
        self.turn.refusals.extend(RefusalFact(word, shown) for word in tokens)
        for word in tokens:  # every token is counted, as every token is recorded (RT-29)
            self.refusal_counts[word] = self.refusal_counts.get(word, 0) + 1
        specific = cause if is_cause(cause) else None
        self._notes(  # [V2.47]: its element
            Refused(specific if specific is not None and word == "not_delivered" else word, handle)
            for word in tokens
        )
        self.turn.refused = True
        if kind in ("policy", "step") and subgoal is not None:
            self.refused_seq += 1
            self.standing.setdefault(subgoal, []).append((kind, token, self.refused_seq))

    def _guard_left(self, observed: Observed) -> float:
        """[V2.38] RT-24: what is left of the one load guard of this observation's top Document,
        capped by the wall budget left; 0 when it has no Document time. A future or broken stamp
        reads as a Document seen just now (T6, RT-20): the guard never exceeds `LOAD_GUARD_S`."""
        since = observed.document_since
        if since is None:
            return 0.0
        now = self.ports.clock()
        age = now - since
        age = age if math.isfinite(age) and age > 0 else 0.0
        wall_left = self.task.budgets.max_wall_s - (now - self.started) + self._waited()
        return max(0.0, min(LOAD_GUARD_S - age, wall_left))

    def _hold(self, observed: Observed) -> Observed | None:
        """[V2.31], [V2.38] RT-12: the load guard. Before the task ends on a `cannot` stop or on
        the strike limit while the top Document's guard is not spent, wait (the `settle` port)
        until its node count holds or the rest of the guard expires, then re-observe and re-ask:
        once per top Document. None when the guard does not apply. The person's kill is honoured
        right after the wait (RT-23)."""
        top = top_document(observed.snapshot)
        left = self._guard_left(observed)
        if top is None or top.runtime_id in self.reasked or left <= 0:
            return None
        self.reasked.add(top.runtime_id)
        self._note(LoadGuard())
        held = self.ports.settle(observed, left)
        self._check_interrupt()
        return self._in_domain(held)

    def _stale(self, fresh: Observed, *, moved: Moved) -> Observed:
        """[V2.28] item 1, [V2.43] (2): the world moved after the observation the model saw (the
        page, the named target, or the focus before a press); the Decision is discarded and the
        controller asked again on the fresh read. No strike for one; the second in a row (and
        each after) is a strike. Each kind is counted on its own."""
        self.stale_streak += 1
        self.next_read = "stale_reread"  # [V2.67] D: the next turn starts on this re-read
        self._count_moved(moved)
        if self.stale_streak < 2:
            self.turn.neutral = True
        else:
            self.turn.refused = True
        return self._record_strike(fresh)

    def _trace_turn(self) -> None:
        """[V2.67] D: the turn's closed record to the trace port; a record that fails the
        no-free-text check is dropped and counted, never written in part. #444: an exception
        while building or writing it is never raised: the turn is often the one the task ends in
        (`_outcome`), and its outcome must never be lost. #463 (1): it is counted as a trace
        error, apart from the drops; an interrupt is not an `Exception` and propagates."""
        sink = self.ports.turn_trace
        turn = self.turn
        if sink is None or turn.seen is None or turn.traced:
            return
        turn.traced = True
        try:
            self._write_turn(sink, turn)
        except Exception:  # noqa: BLE001 - a trace failure never loses the task; it is counted
            self.turn_trace_errors += 1

    def _write_turn(self, sink: Callable[[Mapping[str, object]], None], turn: _Turn) -> None:
        seen = turn.seen
        if seen is None:  # checked by the caller; kept for the type checker
            return
        listing = turn.listing
        record = turn_record(
            TurnTrace(
                turn=turn.number,
                listed=None if listing is None else listing.shown,
                cut=None if listing is None else listing.cut,
                growing=seen.growing,
                young=seen.young,
                focus=focus_state(seen.snapshot, seen.focus),
                decision=_rated(turn.shape, turn.ratings, turn.facts),
                refusals=tuple(turn.refusals),
                acts=tuple(turn.acts),
                repair=turn.repair,
                repair_tokens=turn.repair_tokens,
                watch=tuple(turn.watches),
                tokens=turn.usage,
                history=tuple(turn.history),
                proofs=tuple(turn.proofs),
            )
        )
        if closed(record):
            sink(record)
        else:
            self.turn_trace_dropped += 1

    def _record_strike(self, observed: Observed) -> Observed:
        if self.turn.neutral:
            return observed
        facts = TurnFacts(
            ticked=self.turn.ticked,
            action=self.turn.action,
            effect=self.turn.effect,
            state_digest=_digest(observed),
            claim_rejected=self.turn.claim_rejected,
            present=frozenset(e.runtime_id for e in observed.snapshot.elements),
            refused=self.turn.refused and self.turn.sent == 0,  # RT-25/26: nothing dispatched
        )
        reasons = self.strikes.record(facts)
        if reasons:
            self.strike_log.append(reasons)
            self.strike_words.append(frozenset(f.refusal for f in self.turn.refusals))
        if self.strikes.paused:
            held = self._hold(observed)
            if held is None:  # [V2.69] Two: one cause behind every strike is named
                cause = single_cause(zip(self.strike_log, self.strike_words, strict=True))
                raise _End("paused", Reason("no_progress", detail=cause))
            return held
        return observed

    def _check_budgets(self) -> None:
        """Invariant 9 ([V2.37] P6): actions, calls, tokens, wall time, and cost when priced."""
        used = Usage(
            actions=len(self.dispatched),
            model_calls=self.model_calls,
            cost_usd=self._cost(),
            wall_s=self.ports.clock() - self.started - self._waited(),
            tokens=self.tokens,
        )
        hit = budget_hit(self.task.budgets, used)
        if hit is not None:
            raise _End("paused", Reason(hit))

    def _check_gate_budgets(self) -> None:
        """[V2.110] (4), [V2.135] Q7: before a gated send, every budget but the model-call cap
        (cost and tokens before the goal call: a hit pauses, no call, no ask); with no call left
        the goal check is not run and the ask says so."""
        used = Usage(
            actions=len(self.dispatched),
            model_calls=0,
            cost_usd=self._cost(),
            wall_s=self.ports.clock() - self.started - self._waited(),
            tokens=self.tokens,
        )
        hit = budget_hit(self.task.budgets, used)
        if hit is not None:
            raise _End("paused", Reason(hit))

    def _check_interrupt(self) -> None:
        token = self.ports.interrupted()
        if token is None:
            return
        try:
            cause = Reason(token)
        except ValueError:  # RT-37: a malformed token still stops the task
            cause = Reason("interrupted")
        raise _End("stopped", cause)


# ---- pure helpers -----------------------------------------------------------------------------


def _query_combobox_listed(
    observed: Observed, handles: Mapping[int, int], shown: frozenset[int] | None
) -> bool:
    """[V2.64] Two: a ComboBox among the rows shown (every bound handle when `shown` is None)
    whose AriaRole is `searchbox` or that sits under a Search landmark."""
    roles = observed.aria_roles or {}
    for element in observed.snapshot.elements:
        if element.role != "ComboBox" or element.id not in handles:
            continue
        if shown is not None and handles[element.id] not in shown:
            continue
        rid = element.runtime_id
        if roles.get(rid) == "searchbox" or search_landmark_of(observed, rid) is not None:
            return True
    return False


def _no_page(observed: Observed) -> bool:
    """[V2.44] (2), the [V2.31] shapes: a browser window (it has an address bar) with no
    Document at all, or a top Document with nothing in it. A native window is never this, nor
    a window with several root Documents (unreadable, not blank: the model sees it)."""
    elements = observed.snapshot.elements
    if not any(e.role == "Document" for e in elements):
        return observed.url_observed
    inside = document_nodes(observed.snapshot)
    return inside is not None and not inside


def _window_gone(observed: Observed) -> bool:
    """The task's window is no longer among the top-level windows (infrastructure)."""
    windows = observed.windows
    return windows is not None and observed.snapshot.hwnd not in windows


def refusal_of(tokens: Sequence[str]) -> tuple[RefusalKind, str]:
    """[V2.42] RT-29: the kind of a refusal with these tokens, by a fixed priority (policy, step
    limit, world, model fault), never by their order; the token is the first of that kind."""
    kinds = [(REFUSAL_KIND[t], t) for t in tokens]
    for kind in KIND_ORDER:
        for found, token in kinds:
            if found == kind:
                return kind, token
    raise ValueError("a refusal needs a token")


def _rated(
    shape: Mapping[str, Any] | None,
    ratings: Mapping[int, tuple[Risk, RiskWhy | None]],
    facts: Mapping[int, Mapping[str, object]],
) -> dict[str, Any] | None:  # Any: JSON values (`decision_shape`)
    """[V2.67] D: the decision's shape with each action's rated tier and the rule that set it;
    None for an action the batch never rated (it ended first, or it was refused before).
    [V2.109] (1): an action's commit facts only where they apply."""
    if shape is None:
        return None
    actions = [
        {
            **a,
            "risk": ratings.get(i, (None, None))[0],
            "why": ratings.get(i, (None, None))[1],
            **facts.get(i, {}),
        }
        for i, a in enumerate(shape["actions"])
    ]
    return {**shape, "actions": actions}


def _step_subgoal(decision: Decision, step: Step) -> str | None:
    """[V2.42] RT-30: the subgoal a step-limit refusal of this Decision belongs to: the first
    action whose verb `step` refuses (packet 4c.4 A3); None when no action names one."""
    refused = NOT_IN_STEP_VERBS_BY_STEP[step]
    return next((a.subgoal for a in decision.actions if a.verb in refused), None)


def _counts(usage: TokenUsage | None) -> tuple[int, int, int, int, int] | None:
    """[V2.37] P6, [V2.40] Q3, [V2.45]: a call's token counts by category; None when the usage
    is missing, a count is not a whole number of tokens, zero or more, or the call had no input
    at all (every call sends input, fresh or from the cache)."""
    if usage is None:
        return None
    counts = (
        usage.input_tokens,
        usage.output_tokens,
        usage.cache_write_5m,
        usage.cache_write_1h,
        usage.cache_read,
    )
    if any(isinstance(c, bool) or not isinstance(c, int) or c < 0 for c in counts):
        return None
    fresh, _, write_5m, write_1h, read = counts
    if fresh + write_5m + write_1h + read == 0:
        return None
    return counts


def _shared_rids(observed: Observed) -> frozenset[tuple[int, ...]]:
    """The RuntimeIds more than one element of the snapshot holds."""
    seen: set[tuple[int, ...]] = set()
    shared: set[tuple[int, ...]] = set()
    for element in observed.snapshot.elements:
        rid = element.runtime_id
        if rid:
            (shared if rid in seen else seen).add(rid)
    return frozenset(shared)


def _shares_span(one: Subgoal, other: Subgoal) -> bool:
    return any(spans_shared(a, b) for a in one.params.values() for b in other.params.values())


def _shares_word(one: Subgoal, other: Subgoal) -> bool:
    """[V2.105] CR-13: the two subgoals' params share any word (the observer's tokens)."""
    words = {w for span in one.params.values() for w in _tokens(span.text)}
    return any(w in words for span in other.params.values() for w in _tokens(span.text))


def _proved_param(claim: Claim, subgoal: Subgoal) -> str | None:
    """[V2.39] (2): which param a value or state claim proves. The claim's param is only a hint
    for that; with none, a subgoal with exactly one param takes it."""
    if claim.param is not None:
        return claim.param if claim.param in subgoal.params else None
    names = list(subgoal.params)
    return names[0] if len(names) == 1 else None


def _send_conflict(action: ActionDoc, facts: DenyFacts) -> SendConflict | None:
    """GR-07: a raise outside the send class; [V2.130] (8): a money reading on any role;
    [V2.130] (7): a click-send's target that carries no send-class word of its own."""
    if raised_outside_send(facts):
        return "outside_send_class"
    if money_reading(facts):
        return "money"
    if action.verb == "click" and not carries_send_word(facts):
        return "no_send_word"
    return None


def _narrow(observed: Observed, field: Element, target: Element) -> bool:
    """[V2.129] (4): the record's field and the send's target share a container narrower than
    the Document or Main: the field's parent is narrower ([V2.25] (b)) and holds the target, or
    both sit in the same landmark of a kind other than Main. A Document- or Main-level scope is
    [V2.25] (b)'s fail-closed raise and never binds; an unread fact is not narrow."""
    narrow_parent = (
        field.parent_id is not None and parent_kind(observed, field.runtime_id) == "narrower"
    )
    if narrow_parent and field.parent_id is not None and under(target, field.parent_id, observed):
        return True
    marks = observed.landmarks
    if marks is None or field.runtime_id not in marks or target.runtime_id not in marks:
        return False
    mine, theirs = marks[field.runtime_id], marks[target.runtime_id]
    return (
        mine is not None
        and theirs is not None
        and mine.runtime_id == theirs.runtime_id
        and mine.kind != "main"
    )


def _ask_route(action: ActionDoc, verdict: RiskVerdict) -> AskRoute | None:
    """[V2.116] GR-12, [V2.129] (1), step 4: the route an action at R2 or above reaches the ask
    by, from `ASK_ROUTES` keyed by its why; None: refused `commit_undeclared`. The declared send
    only on a declared send; state_verb_deny only on a state verb (`STATE_DENY_VERBS`) that is
    no submit (no submit rule fired, no submit parent)."""
    route = None if verdict.why is None else ASK_ROUTES[verdict.why]
    if (route == "declared_send") != (action.commit == "send"):
        return None
    if route != "declared_send" and action.commit != "none":
        return None  # [V2.160] (11) CA-22: every caution route commits nothing
    if route == "state_verb_deny":
        stated = action.verb in STATE_DENY_VERBS and action.commit == "none"
        if not stated or verdict.submit or verdict.submit_parent is not None:
            return None
        if verdict.group_unread:
            return None  # [V2.168] (1) CB-01: an unread group name never proves the R2 tier
    return route


def _address_read(observed: Observed) -> bool:
    """[V2.145] (1): the address bar was observed and holds a URL: only then can
    `stale_observation` see a navigation (a URL unread on both sides reads as no change)."""
    return observed.url_observed and bool(observed.url)


def _gate_token(token: str | None) -> RefusalToken:
    """A gate refusal's token as the closed set it is (`consent.RefusalToken`)."""
    for word in get_args(RefusalToken):
        if word == token:
            return word  # type: ignore[no-any-return]  # get_args: the Literal's own strings
    raise AssertionError("a gate refusal carries a refusal token")


def _landmark_at(observed: Observed, field: RuntimeId) -> RuntimeId | NoLandmark | None:
    """§7.1 ([V2.20]): the field's nearest landmark in this read's landmark map, by RuntimeId;
    `no_landmark` when the map holds the field with none; None when the map or the field's
    entry was not read."""
    marks = observed.landmarks
    if marks is None or field not in marks:
        return None
    mark = marks[field]
    return "no_landmark" if mark is None else mark.runtime_id


DRAFT_REASONS: Final[Mapping[DraftCause, str]] = {
    "filled": "draft_filled",
    "unread": "draft_unread",
    "secure": "draft_secure",
}
"""[V2.168] (5) CB-06: the closed sub-cause reason of a foreign draft on the ask (`not_ready`
is refused before any ask, so it has none)."""


def _draft_reasons(causes: Sequence[DraftCause]) -> tuple[str, ...]:
    """`foreign_draft` and each cause's closed token, for the ask; () with no cause shown."""
    shown = tuple(DRAFT_REASONS[c] for c in causes if c in DRAFT_REASONS)
    return ("foreign_draft", *shown) if shown else ()


def _enters(action: ActionDoc, element: Element) -> bool:
    """An Enter on a field: it submits that field's text and its form."""
    return action.verb == "press" and action.key == "Enter" and element.role in ENTER_FIELDS


def _placed(
    element: Element, by_id: Mapping[int, Element], ancestor: int | None = None
) -> bool | None:
    """[V2.160] (1): whether `ancestor` (an element id; None: any root) is at or above
    `element`; None when the parent chain breaks in the read (a parent it names is missing, or
    a cycle), so the caller reads a missing fact as it must (inside, for a draft scan)."""
    seen: set[int] = set()
    current = element
    while current.id not in seen:
        if ancestor is not None and current.id == ancestor:
            return True
        seen.add(current.id)
        if current.parent_id is None:
            return ancestor is None
        parent = by_id.get(current.parent_id)
        if parent is None:
            return None
        current = parent
    return None


def _complete(observed: Observed) -> bool:
    """[V2.38] RT-03: a read that can prove a field gone: stable, full tier, and the page neither
    growing nor young (more may still arrive)."""
    settled = observed.snapshot.stable and observed.tier == "full"
    return settled and not observed.growing and not observed.young


def _acted(element: Element, observed: Observed) -> _Acted:
    """The element acted on, with the outermost Document holding it on the read it was sent
    against ([V2.73] (1)) and whether that Document was the top one."""
    document = _scope_document(observed.snapshot, element.runtime_id)
    top = top_document(observed.snapshot)
    return _Acted(
        element.runtime_id,
        element.role,
        element.name,
        document=None if document is None else document.runtime_id,
        top=document is not None and top is not None and top.runtime_id == document.runtime_id,
    )


def _sent_fields(element: Element | None, pending: Sequence[_Pending]) -> list[_Pending]:
    """The fields a submit sent: the Enter's own field when it was pending, else every pending
    field (each found again by its `_Typed` record, #335 review, RT-03)."""
    mine = [
        p
        for p in pending
        if element is not None
        and p.element is not None
        and p.element.runtime_id == element.runtime_id
    ]
    return mine or list(pending)


def _identity(element: Element) -> Identity:
    return (element.role, normalise_name(element.name), element.automation_id)


def _matches(typed: _Typed, observed: Observed) -> list[Element]:
    """The field by its RuntimeId, else every element with its ledger identity ([V2.38] RT-03)."""
    elements = observed.snapshot.elements
    by_rid = [e for e in elements if e.runtime_id == typed.field]
    if by_rid:
        return by_rid
    return [e for e in elements if e.runtime_id and _identity(e) == typed.identity]


def _focus_left(sent: Dispatch, element: Element, after: Observed) -> bool:
    """[V2.43] (1): a Space or an Enter on a state-set element, and the watch's after-read shows
    the focus elsewhere. An arrow is exempt (it moves focus by design); an unread focus is never
    counted as moved."""
    action = sent.action
    pressed = action.verb == "press" and action.key in {"Space", "Enter"}
    if not pressed or element.role not in STATE_SET_VERB or after.focus is None:
        return False
    return after.focus != element.runtime_id


def _with_value(observed: Observed, value: ValueFact | None) -> Observed:
    return replace(observed, acted_value=value)


def _span(goal: str, text: str) -> GoalSpan:
    """A param's text as a span of the goal; `validate` already checked it is one."""
    start = goal.index(text)
    return GoalSpan.of(goal, start, start + len(text))


def _provenance(action: ActionDoc) -> Provenance | None:
    """[V2.11] decision 5: set by code; free text is always generated."""
    if action.verb != "type":
        return None
    return "goal_span" if action.param is not None else "generated"


def _key(action: ActionDoc, element: Element, *, text_digest: str | None) -> ActionKey:
    """[V2.11] decision 3: the action's own closed fields; a free-text type adds its text's
    digest (RT-34), never the text."""
    fields = (action.key, action.param, action.option, text_digest)
    params = tuple(p for p in fields if p is not None)
    return ActionKey(
        verb=action.verb, params=params, runtime_id=element.runtime_id, identity=_identity(element)
    )


def _change_gate(baseline: Observed, now: Observed) -> Gate | None:
    """§7.1's change signal, and which: the URL changed (both read), or the top Document was
    replaced; None: neither, so the proof is not tried ([V2.67] D names it)."""
    if baseline.url is not None and now.url is not None and baseline.url != now.url:
        return "url"
    old, new = top_document(baseline.snapshot), top_document(now.snapshot)
    if old is not None and new is not None and old.runtime_id != new.runtime_id:
        return "document"
    return None


def _digest(observed: Observed) -> str:
    """The element-set digest for `state_seen` (in memory only, never logged): identity and the
    pattern states, so ticking another box is new state (RT-09)."""
    rows = sorted((e.runtime_id, e.role, e.name, e.caps) for e in observed.snapshot.elements)
    return hashlib.sha256(repr(rows).encode()).hexdigest()


def _attempt(  # noqa: PLR0913, PLR0917 - one attempt's facts, positional for brevity
    position: int,
    read_kind: ProofRead,
    observed: Observed,
    skipped: Skipped | None,
    gate: Gate | None,
    judged: Judged | None,
) -> ProofAttempt:
    """[V2.67] D: one judgement of one subgoal on one read as closed facts: positions, closed
    tokens and booleans, never a name, a word or an address."""
    read = ReadFacts(
        tier=observed.tier,
        stable=observed.snapshot.stable,
        growing=observed.growing,
        young=observed.young,
    )
    if judged is None:
        return ProofAttempt(subgoal=position, read_kind=read_kind, read=read, skipped=skipped,
                            gate=gate, change=False, change_by=(), refused=(), params=(),
                            content=False, content_by=None, guards=(), proven=False,
                            proven_how=None)  # fmt: skip
    params = tuple(
        ParamProof(
            param=n,
            carriers=tuple(
                CarrierFact(carrier=c, held=held, absent_before=None if was is None else not was)
                for c, held, was in facts
            ),
        )
        for n, (_name, facts) in enumerate(judged.params)  # sorted by name, as decision_shape
    )
    return ProofAttempt(
        subgoal=position,
        read_kind=read_kind,
        read=read,
        skipped=skipped,
        gate=gate,
        change=bool(judged.change_by),
        change_by=judged.change_by,
        refused=judged.refused,
        params=params,
        content=judged.content_by is not None,
        content_by=judged.content_by,
        guards=judged.guards,
        proven=judged.proof is not None,
        proven_how=judged.proof,
    )


def _read_token(subgoal: Subgoal, how: str, kind: str) -> tuple[ReadKind, str]:
    """[V2.68] One: what code verified for a proven subgoal, as a closed (kind, detail) pair that
    the audit's prompt renders (`kind:detail`); no string is built here (#347 decision B).
    Packet 4c.4 A5: a page subgoal a content_present claim closed reads `content_present:claim`
    (audit-s4-1's line); `kind` is the proof kind `_proof_lines` gives."""
    if subgoal.closes == "page" and kind == "content_present":
        return ("content_present", "claim")
    if kind == "send_verdict":  # [V2.172] (5): its own read kind, never a navigation
        return ("sent_text", "appeared")
    if subgoal.closes == "value":
        return ("value_read", "equals_param")
    if subgoal.closes == "state":
        if subgoal.wanted is None:  # `validate` refused a state subgoal without one
            raise AssertionError("state subgoal without wanted")
        return ("state_read", subgoal.wanted)
    return ("navigated", how)


def numbered_params[V](params: Mapping[str, V]) -> tuple[tuple[int, V], ...]:
    """#457 review, coordinator ruling: the one numbering both judges read: a subgoal's params
    by their names' sorted order, 1-based (`param:1`), each with its value. The model's names
    are never shown, only their order."""
    return tuple((n, params[name]) for n, name in enumerate(sorted(params), 1))


def _intake_lines(subs: Sequence[SubgoalDoc]) -> tuple[IntakeLine, ...]:
    """[V2.68] One, packet rev 5 (P1): each declared subgoal by position and closing kind, its
    params by sorted position with their words; never the model's id, param names or desc."""
    return tuple(
        (
            position,
            doc.closes,
            numbered_params(doc.params),
            doc.wanted,
            doc.field,
        )
        for position, doc in enumerate(subs, 1)
    )
