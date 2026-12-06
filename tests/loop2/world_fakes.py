"""Fakes for the step 3c invariant tests: a small page, effect reports, and a scripted world that
plays the `Ports` of the v2 loop. No site or app names; nothing here touches the OS."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date

import pytest

from steerai.action.dispositions import ActionResult, Delivery
from steerai.errors import ErrorCode
from steerai.loop2.decision import ActionDoc, Claim, Decision, SubgoalDoc
from steerai.loop2.listing import ListingTurn
from steerai.loop2.loop import (
    READ_BACK_VERBS,
    ActResult,
    Audited,
    AuditView,
    Decided,
    Dispatch,
    IntakeView,
    Ports,
    TokenUsage,
    TurnView,
)
from steerai.loop2.task import Budgets, Envelope, Task
from steerai.loop2.verify import Judged
from steerai.world.effects import (
    PRECEDENCE,
    Carrier,
    DialogScope,
    EffectClass,
    EffectReport,
    Observed,
    Token,
    Unread,
    ValueFact,
)
from steerai.world.elements import Element
from steerai.world.model import Snapshot
from steerai.world.reads import ReadCost
from steerai.world.watch import HeldWatch, HoldRead, Watched, conclusive


def pending(rule: str, *, step: int) -> pytest.MarkDecorator:
    """[V2.9] an invariant written before its code: it must fail on the stub's
    `NotImplementedError` and nothing else, and the mark comes off when `step` implements it.
    `rule` names the rule it guards (§n or [V2.n]); packet §7: stage 1 needs no step 3 mark."""
    return pytest.mark.xfail(
        strict=True, raises=NotImplementedError, reason=f"step {step} stub: {rule}"
    )


GOAL = "search the shop for red shoes"
URL = "https://shop.test/"


def element(
    eid: int,
    role: str,
    name: str,
    rid: tuple[int, ...],
    parent: int | None,
    *,
    secure: bool = False,
    automation_id: str = "",
) -> Element:
    return Element(
        id=eid,
        depth=0 if parent is None else 1,
        role=role,
        name=name,
        box=(0, 10 * eid, 100, 10 * eid + 8),
        runtime_id=rid,
        parent_id=parent,
        secure=secure,
        automation_id=automation_id,
    )


DOC = element(1, "Document", "Shop", (9, 1), None)
FIELD = element(2, "Edit", "Search", (9, 2), 1)
GO = element(3, "Button", "Go", (9, 3), 1)
SEND = element(4, "Button", "Send", (9, 4), 1)
PASSWORD = element(5, "Edit", "Password", (9, 5), 1, secure=True)
MENU = element(6, "Button", "Options", (9, 6), 1)
ITEM = element(7, "MenuItem", "Dark", (9, 7), 6)
TAB = element(8, "TabItem", "Shop", (9, 8), None)
"""Browser frame: outside the page's Document."""
BAR = element(9, "Edit", "Address and search bar", (9, 9), None)
"""Browser frame: the address bar, outside the page's Document."""
RESULT = element(10, "ListItem", "Red shoes", (9, 10), 1)

PAGE = [DOC, FIELD, GO, SEND, PASSWORD, MENU, TAB, BAR]
QUERY_PAGE = [DOC, FIELD, GO, MENU, TAB, BAR]
"""[V2.30] the search page without a password field or a Send button: FIELD sits directly under
the Document, so its form is the whole page, and on `PAGE` the password and Send make its Enter
a commit (R2). The query-class cases (an R1 Enter or search click) run on this page."""
EMPTY = ValueFact(filled=False, digest="empty")
TYPED_VALUE = ValueFact(filled=True, digest="typed")
MAX_SETTLES = 1_000
"""More settles than this in one task is a runaway wait: the fake fails the test."""
"""What `World.read_value` returns: a field is empty until a type into it reads back True."""
PRICE_URL = "https://platform.claude.com/docs/en/build-with-claude/prompt-caching"
PRICE_READ_ON = date(2026, 11, 15)
"""[V2.45]: where a test price says it was read, and when."""


def snapshot(elements: Sequence[Element], *, stable: bool = True) -> Snapshot:
    return Snapshot(
        id="s",
        hwnd=0x10,
        process="browser.exe",
        title="Shop",
        taken_at=0.0,
        elements=list(elements),
        node_count=len(elements),
        stable=stable,
    )


def observed(
    elements: Sequence[Element] = PAGE,
    *,
    focus: tuple[int, ...] | None = None,
    searchbox: bool = True,
) -> Observed:
    roles = {FIELD.runtime_id: "searchbox"} if searchbox else {}
    return Observed(
        snapshot=snapshot(elements),
        url=URL,
        document_url=URL,
        windows=(16,),
        focus=focus,
        aria_roles=roles,
    )


def report(
    *classes: EffectClass,
    tokens: Sequence[Token] = (),
    unread: Sequence[Unread] = (),
    primary: EffectClass | None = None,
    dialog_scope: DialogScope | None = None,
    carriers: Sequence[Carrier] = (),
) -> EffectReport:
    chosen = primary if primary is not None else next((c for c in PRECEDENCE if c in classes), None)
    return EffectReport(
        classes=frozenset(classes),
        tokens=frozenset(tokens),
        unread=frozenset(unread),
        primary=chosen,
        revealed_root=None,
        carriers=frozenset(carriers),
        stable_after=True,
        dialog_scope=dialog_scope,
    )


def task(budgets: Budgets | None = None) -> Task:
    """[V2.11] decision 1: built before the first call, with the goal and budgets and no
    subgoals; the first valid Decision fills them."""
    return Task(
        id="t",
        goal=GOAL,
        subgoals=(),
        envelope=Envelope(grants=(), mode="bootstrap"),
        budgets=budgets
        or Budgets(
            max_actions=20,
            max_model_calls=10,
            max_tokens=100_000,
            max_cost_usd=1.0,
            max_wall_s=60.0,
        ),
        history=[],
    )


SUBGOALS = [SubgoalDoc(id="s1", desc="search", params={"text": "red shoes"}, closes="page")]


def act(verb: str, **kw: object) -> ActionDoc:
    base: dict[str, object] = {"verb": verb, "subgoal": "s1"}
    base.update(kw)
    return ActionDoc.model_validate(base)


def decision(*actions: ActionDoc, first: bool = False, claims: Sequence[Claim] = ()) -> Decision:
    return Decision(
        subgoals=SUBGOALS if first else None, actions=list(actions), claims=list(claims)
    )


CODES = {
    Delivery.NOT_DELIVERED: ErrorCode.ELEMENT_NOT_ACTIONABLE,
    Delivery.DELIVERY_UNCERTAIN: ErrorCode.VERIFY_TIMEOUT,
    Delivery.DELIVERED_UNVERIFIED: ErrorCode.VERIFY_FAILED,
}
"""v1 requires a code on every delivery but a verified one (dispositions)."""


def act_result(verb: str, delivery: Delivery, *, read_back: bool | None = None) -> ActResult:
    """One act's result as v1's ActionResult plus the read-back; a read-back verb that was not
    verified and sent something reads back None unless told otherwise."""
    action = ActionResult(verb=verb, delivery=delivery, code=CODES.get(delivery))
    sent = delivery is not Delivery.NOT_DELIVERED
    if (
        verb in READ_BACK_VERBS
        and sent
        and read_back is None
        and delivery is Delivery.DELIVERED_VERIFIED
    ):
        read_back = True
    return ActResult(action, read_back=read_back if sent else None)


@dataclass
class World:
    """A scripted world: the controller's decisions in order (then `stop: cannot`), one effect
    report per dispatch in order (then `none`), and a record of everything the loop did."""

    decisions: list[Decision]
    effects: list[EffectReport] = field(default_factory=list)
    screen: Observed = field(default_factory=lambda: observed(focus=FIELD.runtime_id))
    """The window as observed; the keyboard focus starts in the search field ([V2.51] (3): a
    type goes only where the focus is)."""
    read_backs: list[bool | None] = field(default_factory=list)
    """The read-back of each read-back verb's act, in order (then True)."""
    results: list[ActResult] = field(default_factory=list)
    """A scripted result for each act, in order; empty: from `read_backs`, delivered."""
    interrupt_after: int | None = None
    """Report `interruption` once this many actions were dispatched."""
    interruption: str = "takeover"
    """What the interruption is: a takeover, or the person's kill (`killed`)."""
    after: Observed | None = None
    """What each watch returns as its after snapshot; None: the current screen."""
    later: Observed | None = None
    """The screen once `later_after_acts` actions were dispatched (results that arrive late)."""
    later_after_acts: int = 1
    timeline: list[tuple[int, Observed]] = field(default_factory=list)
    """Screens in order, each from the number of dispatched actions given (after `later`)."""
    watch_s: float = 0.0
    """How far the clock moves during each watch."""
    now: float = 0.0
    events: list[str] = field(default_factory=list)
    """The order of the loop's calls to the world: `decide`, `observe`, `act`, `watch`, `read`,
    `settle`, `stamp`."""
    views: list[TurnView] = field(default_factory=list)
    sent_at_call: list[int] = field(default_factory=list)
    """How many actions had been dispatched when each controller call was made."""
    dispatched: list[Dispatch] = field(default_factory=list)
    write_aheads: list[Dispatch] = field(default_factory=list)
    usage: TokenUsage | None = field(default_factory=lambda: TokenUsage(100, 10))
    listing: ListingTurn | None = None
    """#366 P5: the listing turn every Decision reports (None: every bound handle shown)."""
    """What each controller call reports it used ([V2.37] P6); None: not reported."""
    values: dict[tuple[int, ...], ValueFact | None] = field(default_factory=dict)
    """Each field's value fact as `read_value` returns it (a type that reads back True sets it)."""
    reads: list[tuple[int, ...]] = field(default_factory=list)
    """The RuntimeIds `read_value` was called on, in order."""
    states: dict[tuple[tuple[int, ...], str], bool | None] = field(default_factory=dict)
    """What `read_state` returns for (RuntimeId, wanted); missing: unread."""
    cleared: dict[tuple[int, ...], int] = field(default_factory=dict)
    """A field that reads empty once this many actions were dispatched (a page that clears it)."""
    observations: list[Observed] = field(default_factory=list)
    """Each `observe` takes the next of these as the screen, in order (then the screen holds)."""
    fact_text: bool = False
    """`fact_of` digests the text itself (`d:<text>`), as the session key would; default: the
    typed fact for any text."""
    later_values: dict[tuple[int, ...], ValueFact | None] = field(default_factory=dict)
    """Field values the page sets before the second decision."""
    later_states: dict[tuple[tuple[int, ...], str], bool | None] = field(default_factory=dict)
    """States the page sets before the second decision."""
    settle_guards: list[float] = field(default_factory=list)
    """The guard each `settle` (the [V2.31] load-guard wait) was given."""
    settled: Observed | None = None
    """What `settle` returns; None: the current screen."""
    settle_advance_s: float = 0.0
    """How far the clock moves during each settle (a hold that takes time)."""
    audit_reply: Audited | BaseException = field(
        default_factory=lambda: Audited(
            sufficient=True, reason="facts_finish_request", usage=TokenUsage(20, 2)
        )
    )
    """[V2.64] One, [V2.69] One: what the final audit answers (an allow by default, so a task
    that reaches done still ends done for one more call), or the failure it raises."""
    audits: list[AuditView] = field(default_factory=list)
    intake_reply: Audited | BaseException = field(
        default_factory=lambda: Audited(
            sufficient=True, reason="facts_finish_request", usage=TokenUsage(30, 3)
        )
    )
    """[V2.68] One: what the intake check answers (a pass by default), or the failure it raises."""
    intakes: list[IntakeView] = field(default_factory=list)
    intake_on: bool = True
    """False: no intake port (a test of something else that must not pay the intake call)."""
    interrupt_after_audit: bool = False
    """Report `interruption` once the audit has been asked."""
    interrupt_after_intake: bool = False
    """Report `interruption` once the intake check has been asked."""
    interrupt_after_settle: bool = False
    """Report `interruption` once a settle has run (the person's kill during the wait)."""
    decide_raises: Exception | None = None
    """When set, every controller call raises it (a port failure or `PortInterrupted`)."""
    decide_errors: list[Exception | None] = field(default_factory=list)
    """Per controller call, in order: raise this one (None: decide as usual)."""
    decide_calls: list[int] = field(default_factory=list)
    """Per answered controller call, in order: how many model calls the turn made (a repaired
    turn is two); then one."""
    watch_timeouts: list[bool] = field(default_factory=list)
    """Each watch's `timed_out` in turn, when set (else the submit rule's own)."""
    watch_raises: Exception | None = None
    """When set, every watch raises it (a kill or a port failure while it holds)."""
    interrupt_in_decide: int | None = None
    """Report `interruption` from this controller call on (1-based): the kill arrives while
    that call is waiting on the model, so its Decision comes back after the kill (#326)."""
    autocomplete: dict[tuple[int, ...], ValueFact] = field(default_factory=dict)
    """The value a field holds once the watch after a type has run (the page completed what Steer
    typed, RT-33)."""
    read_log: list[Observed] = field(default_factory=list)
    """Every observation `observe` returned, in order (the very objects)."""
    observe_lag_s: float = 0.0
    """When set, each observe is stamped at its completion and the clock then moves on by this
    much before the read is used (slow processing after a read, RT-19)."""
    read_cost: ReadCost = field(default_factory=ReadCost)
    """What each watch reports it read ([V2.34])."""
    read_s: float = 0.0
    """How long each read takes on the clock ([V2.34]); when set, the watch's after is stamped at
    its completion, `after_age_s` before the clock it returns at."""
    after_age_s: float = 0.0
    unheld: bool = False
    holds: list[HeldWatch] = field(default_factory=list)
    """Packet 4c.4d O1: what each full-hold watch returns, in order (`held`); then one full
    read of the watch's effect."""
    """A submit's watch reports no hold facts (neither `timed_out` nor `conclusive_ms`); by
    default a submit is held as the real watch holds it: conclusive, else to the guard."""

    def _decide(self, view: TurnView) -> Decided:
        self.events.append("decide")
        self.views.append(view)
        if len(self.views) == 2:
            self.values.update(self.later_values)
            self.states.update(self.later_states)
        self.sent_at_call.append(len(self.dispatched))
        if self.decide_raises is not None:
            raise self.decide_raises
        error = self.decide_errors.pop(0) if self.decide_errors else None
        if error is not None:
            raise error
        decision = self.decisions.pop(0) if self.decisions else Decision(stop="cannot")
        calls = self.decide_calls.pop(0) if self.decide_calls else 1
        return Decided(decision, self.usage, self.listing, calls=calls)

    def _arrive(self) -> None:
        if self.later is not None and len(self.dispatched) >= self.later_after_acts:
            self.screen = self.later
        for after_acts, seen in self.timeline:
            if len(self.dispatched) >= after_acts:
                self.screen = seen

    def _observe(self) -> Observed:
        self.events.append("observe")
        self._arrive()
        if self.observations:
            self.screen = self.observations.pop(0)
        seen = self.screen
        if self.observe_lag_s:
            stamped = dataclasses.replace(self.screen.snapshot, taken_at=self.now)
            self.now += self.observe_lag_s
            seen = dataclasses.replace(self.screen, snapshot=stamped)
        self.read_log.append(seen)
        return seen

    def _act(self, sent: Dispatch) -> ActResult:
        self.events.append("act")
        self.dispatched.append(sent)
        verb = sent.action.verb
        reads = verb in READ_BACK_VERBS
        read_back = (self.read_backs.pop(0) if self.read_backs else True) if reads else None
        if verb == "type" and read_back:
            self.values[sent.runtime_id] = TYPED_VALUE
        if verb == "focus" and read_back:  # a focus click that read back moved the focus there
            self.screen = dataclasses.replace(self.screen, focus=sent.runtime_id)
        if self.results:
            return self.results.pop(0)
        if reads and read_back is None:  # an unread read-back: sent, never verified
            return act_result(verb, Delivery.DELIVERED_UNVERIFIED)
        if read_back is None or read_back:
            return act_result(verb, Delivery.DELIVERED_VERIFIED, read_back=read_back)
        return act_result(verb, Delivery.DELIVERED_UNVERIFIED, read_back=read_back)

    def watch(self, before: Observed, sent: Dispatch, *, full_hold: bool = False) -> Watched:
        """The world's watch; `full_hold` returns the next scripted hold (packet 4c.4d O1)."""
        if full_hold and self.holds:
            self.events.append("watch")
            if self.watch_raises is not None:
                raise self.watch_raises
            self.now += self.watch_s
            self._arrive()
            return self.holds.pop(0)
        watched = self._watch(before, sent)
        if not full_hold:
            return watched
        one = HoldRead("full", watched.report, watched.after, round(self.watch_s * 1000))
        return held([one], read_cost=watched.read_cost)

    def _watch(self, before: Observed, sent: Dispatch) -> Watched:
        self.events.append("watch")
        if self.watch_raises is not None:
            raise self.watch_raises
        if sent.action.verb == "type" and sent.runtime_id in self.autocomplete:
            self.values[sent.runtime_id] = self.autocomplete[sent.runtime_id]
        self.now += self.watch_s
        self._arrive()
        effect = self.effects.pop(0) if self.effects else report("none")
        after = self.after if self.after is not None else self.screen
        if self.read_s:
            self.now += self.read_s
            stamped = dataclasses.replace(after.snapshot, taken_at=self.now - self.after_age_s)
            after = dataclasses.replace(after, snapshot=stamped)
        held = sent.submit and not self.unheld
        final = held and conclusive(effect, before, after)
        timed_out = self.watch_timeouts.pop(0) if self.watch_timeouts else held and not final
        return Watched(
            report=effect,
            after=after,
            first_change_ms=None,
            settled_ms=None,
            timed_out=timed_out,
            conclusive_ms=0 if final else None,
            read_cost=self.read_cost,
        )

    def _stamp(self, seen: Observed) -> Observed:
        """The fixtures carry their own Document time and young flag."""
        self.events.append("stamp")
        return seen

    def _settle(self, first: Observed, guard_s: float) -> Observed:  # noqa: ARG002 - the Ports shape
        self.events.append("settle")
        self.settle_guards.append(guard_s)
        if len(self.settle_guards) > MAX_SETTLES:  # a loop that never ends fails, never hangs
            raise AssertionError(f"settle called more than {MAX_SETTLES} times")
        self.now += self.settle_advance_s
        if self.settled is not None:
            self.screen = self.settled  # the settle is a read of the screen
        return self.screen

    def _read_state(self, element: Element, wanted: str) -> bool | None:
        self.events.append("read")
        return self.states.get((element.runtime_id, wanted))

    def _fact_of(self, text: str) -> ValueFact:
        if self.fact_text:
            return ValueFact(filled=bool(text.strip()), digest=f"d:{text}")
        return TYPED_VALUE if text else EMPTY

    def _read_value(self, element: Element) -> ValueFact | None:
        self.events.append("read")
        self.reads.append(element.runtime_id)
        after = self.cleared.get(element.runtime_id)
        if after is not None and len(self.dispatched) >= after:
            return EMPTY
        return self.values.get(element.runtime_id, EMPTY)

    def _write_ahead(self, sent: Dispatch) -> str:
        self.write_aheads.append(sent)
        return "w-000000000000"

    def _interrupted(self) -> str | None:
        if self.interrupt_after_settle:
            return self.interruption if "settle" in self.events else None
        if self.interrupt_after_audit:
            return self.interruption if "audit" in self.events else None
        if self.interrupt_after_intake:
            return self.interruption if "intake" in self.events else None
        if self.interrupt_in_decide is not None and len(self.views) >= self.interrupt_in_decide:
            return self.interruption
        if self.interrupt_after is not None and len(self.dispatched) >= self.interrupt_after:
            return self.interruption
        return None

    def _audit(self, view: AuditView) -> Audited:
        self.events.append("audit")
        self.audits.append(view)
        reply = self.audit_reply
        if isinstance(reply, BaseException):
            raise reply
        return reply

    def _intake(self, view: IntakeView) -> Audited:
        self.events.append("intake")
        self.intakes.append(view)
        reply = self.intake_reply
        if isinstance(reply, BaseException):
            raise reply
        return reply

    def ports(self) -> Ports:
        return Ports(
            audit=self._audit,
            intake=self._intake if self.intake_on else None,
            decide=self._decide,
            observe=self._observe,
            act=self._act,
            watch=self.watch,
            write_ahead=self._write_ahead,
            interrupted=self._interrupted,
            clock=lambda: self.now,
            read_value=self._read_value,
            read_state=self._read_state,
            fact_of=self._fact_of,
            settle=self._settle,
            stamp=self._stamp,
        )


def held(
    reads: Sequence[HoldRead],
    *,
    final_stable: bool = True,
    still_changing: bool = False,
    full_error: ErrorCode | None = None,
    read_cost: ReadCost | None = None,
) -> HeldWatch:
    """Packet 4c.4d O1: a full hold of these reads, timed out at the guard; its final full read
    is the last read, or with `full_error` there is none and the result is the last read's."""
    last = reads[-1]
    return HeldWatch(
        report=last.report,
        after=last.seen,
        first_change_ms=None,
        settled_ms=None,
        timed_out=True,
        read_cost=read_cost or ReadCost(),
        reads=tuple(reads),
        final=None if full_error is not None else len(reads) - 1,
        final_stable=final_stable,
        still_changing=still_changing,
        full_error=full_error,
    )


def judged_by(proof: Callable[..., object]) -> Callable[..., Judged]:
    """A test double for `runner.judge` from a proof function's double: the same arguments, its
    return value as the judgement's verdict ([V2.67] A: the runner reads the verdict off one
    `Judged`)."""

    def judge(*args: object, **kwargs: object) -> Judged:
        return Judged(proof(*args, **kwargs))  # type: ignore[arg-type]  # a double's token

    return judge
