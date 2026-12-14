"""Shared fakes for the step 4 gate tests (packet v2-step4c4c2 section B, 'Fake'): a real v2
ledger on a temporary root with the test codec, a spy over it, and a replay of what is on disk;
4c.4c2b: the scripted ask, goal check and world reads (`Gate`), and the R2 dispatch spy."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import pytest

from steerai.action.dispositions import ActionResult, Delivery
from steerai.errors import ErrorCode
from steerai.loop2.consent import GoalRow, InputClass
from steerai.loop2.decision import ActionDoc
from steerai.loop2.gate_key import GATE_UNBOUND, GATED_RISKS, GateKeys
from steerai.loop2.loop import (
    ActResult,
    Dispatch,
    GoalChecked,
    PatternRead,
    PortInterrupted,
    Ports,
    RawValueRead,
    Step4Ports,
    TokenUsage,
)
from steerai.loop2.record import Kind, V2Record
from steerai.loop2.wal import V2Ledger, _replay, ledger_path, start
from steerai.orchestrator.contracts import GateDecision, Risk
from steerai.orchestrator.gate import Ask
from steerai.orchestrator.ledger import Admission
from steerai.world.effects import Observed
from steerai.world.elements import Element
from steerai.world.model import Snapshot
from steerai.world.watch import Watched
from tests.loop2.test_wal import FAKE
from tests.loop2.world_fakes import World

TASK_ID = "t-1"


def open_ledger(root: Path, task_id: str = TASK_ID) -> V2Ledger:
    """`wal.start` on `root` with the test codec; the test fails on a start refusal."""
    opened = start(root, task_id, codec=FAKE)
    assert isinstance(opened, V2Ledger), opened
    return opened


def on_disk(root: Path, task_id: str = TASK_ID) -> list[tuple[str, str | None]]:
    """Each record's (phase, outcome) as a fresh replay of the file reads it."""
    state = _replay(ledger_path(root, task_id), FAKE, task_id=task_id)
    return [(e.record.phase, e.outcome) for e in state.entries]


@dataclass
class SpyLedger:
    """A real `V2Ledger` whose writes append `write`, `acting`, `void` and `close:<outcome>` to
    `events` once they returned."""

    inner: V2Ledger
    events: list[str] = field(default_factory=list)
    befores: list[Snapshot] = field(default_factory=list)
    """Each written record's before read."""

    def key_for(self, action: ActionDoc, element: Element, *, text: str | None) -> str:
        return self.inner.key_for(action, element, text=text)

    def admit(self, key: str, risk: Risk, *, kind: Kind) -> Admission:
        return self.inner.admit(key, risk, kind=kind)

    def done_kind(
        self, key: str, *, content: str | None
    ) -> tuple[str, Literal["model_fault", "limit"]]:
        return self.inner.done_kind(key, content=content)

    def write_ahead(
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
    ) -> V2Record:
        record = self.inner.write_ahead(
            action_key=action_key,
            subgoal=subgoal,
            verb=verb,
            role=role,
            before=before,
            decision=decision,
            kind=kind,
            content=content,
        )
        self.events.append("write")
        self.befores.append(before)
        return record

    def mark_acting(self, record: V2Record) -> V2Record:
        marked = self.inner.mark_acting(record)
        self.events.append("acting")
        return marked

    def void(self, record: V2Record) -> V2Record:
        voided = self.inner.void(record)
        self.events.append("void")
        return voided

    def close_record(self, record: V2Record, outcome: str) -> V2Record:
        closed = self.inner.close_record(record, outcome)
        self.events.append(f"close:{outcome}")
        return closed

    def record_for(self, decision_id: str) -> V2Record:
        return self.inner.record_for(decision_id)

    def settle_on_kill(self) -> int:
        settled = self.inner.settle_on_kill()
        self.events.append("settle")
        return settled


# ---- 4c.4c2b: the scripted step 4 ports and the R2 dispatch spy -------------------------------

Answer = str | Callable[[Ask], str]
"""`yes` and `no` answer the open ask by its decision id; any other string is typed as it is
(`unanswered`, `killed`); a callable answers from the ask itself."""


@dataclass
class Gate:
    """The step 4 ports a gate test scripts (packet 'Fake'): the ask (answers in order, each
    `Ask` recorded), the goal check (results or exceptions in order, then `serves`), the real
    ledger behind `SpyLedger` (its events go into the world's), and the keys, input and
    foreground reads in order (then the safe value). `ask_s` and `goal_s` move the world's
    clock during each ask and goal check; `during_ask` and `during_goal` change the world
    then."""

    world: World
    ledger: SpyLedger
    answers: list[Answer] = field(default_factory=lambda: ["yes"])
    goal: list[GoalChecked | BaseException] = field(default_factory=list)
    keys: list[bool] = field(default_factory=list)
    inputs: list[InputClass | BaseException | None] = field(default_factory=list)
    fronts: list[bool] = field(default_factory=list)
    same: list[bool] = field(default_factory=list)
    raised: list[bool] = field(default_factory=list)
    proofs: list[str] = field(default_factory=list)
    """[V2.240] (1): each after-yes keyboard proof in turn (then `alive`)."""
    gated_ended: int = 0
    """[V2.240] (5): how many times the runner said a gate pass was over."""
    ask_s: float = 0.0
    goal_s: float = 0.0
    during_ask: Callable[[World], None] | None = None
    during_goal: Callable[[World], None] | None = None
    during_keys: Callable[[World], None] | None = None
    editable: dict[tuple[int, ...], bool | None] = field(default_factory=dict)
    """Packet c2c O29: each element's live editability read, by RuntimeId (missing: unread)."""
    patterns: dict[tuple[int, ...], PatternRead | None] = field(default_factory=dict)
    """[V2.171] Q-B: each element's pattern read, by RuntimeId (missing: unread)."""
    raw_values: dict[tuple[int, ...], RawValueRead] = field(default_factory=dict)
    """[V2.172] (2): each field's raw value read, by RuntimeId (missing: unread); one scripted
    with no identity is read on the element asked for ([V2.196] (3))."""
    kill_on: str | None = None
    """Packet E5: the person's kill arrives at this point (`goal_check`, `keys`, `write`,
    `acting`, `act`, `watch`, `raw`, `pattern`): from then on `interrupted` reads `killed`; at
    `act`, `watch` and the verdict's two reads the port raises `PortInterrupted` (an act that
    may have landed)."""
    killed: bool = False
    raises: dict[str, BaseException] = field(default_factory=dict)
    """4c.4d3: the verdict's read (`raw`, `pattern`) that raises this instead of reading."""
    holds: list[bool] = field(default_factory=list)
    """[V2.176]: each watch's `full_hold`, in order."""
    reads: list[str] = field(default_factory=list)
    """4c.4d3: the verdict's port reads in order (`raw`, `pattern`)."""
    asks: list[Ask] = field(default_factory=list)
    rows: list[GoalRow] = field(default_factory=list)
    yeses: set[str] = field(default_factory=set)
    """The decision ids answered yes."""
    armed: GateKeys = field(init=False)
    """Packet c2d O32: the act port's key, armed and disarmed by the runner's real ledger
    adapter through `Step4Ports.gate_key`, keyed as the runner keys a request."""

    def __post_init__(self) -> None:
        ledger = self.ledger
        self.armed = GateKeys(lambda action, target: ledger.key_for(action, target, text=None))

    def _ask(self, ask: Ask) -> str:
        self.world.events.append("ask")
        self.asks.append(ask)
        self.world.now += self.ask_s
        if self.during_ask is not None:
            self.during_ask(self.world)
        answer = self.answers.pop(0) if self.answers else "no"
        typed = answer(ask) if callable(answer) else answer
        if typed in ("yes", "no"):
            typed = f"{typed}:{ask.decision_id}"
        if typed == f"yes:{ask.decision_id}":
            self.yeses.add(ask.decision_id)
        return typed

    def _goal(self, row: GoalRow) -> GoalChecked:
        self.world.events.append("goal_check")
        self.rows.append(row)
        self.world.now += self.goal_s
        if self.during_goal is not None:
            self.during_goal(self.world)
        self.killed = self.killed or self.kill_on == "goal_check"
        got = self.goal.pop(0) if self.goal else SERVES
        if isinstance(got, BaseException):
            raise got
        return got

    def _keys(self, wait_s: float) -> bool:  # noqa: ARG002 - the port's shape; scripted
        self.world.events.append("keys")
        if self.during_keys is not None:
            self.during_keys(self.world)
        self.killed = self.killed or self.kill_on == "keys"
        return self.keys.pop(0) if self.keys else True

    def _input(self) -> InputClass | None:
        got = self.inputs.pop(0) if self.inputs else None
        if isinstance(got, BaseException):
            self.killed = True
            raise got
        return got

    def _front(self, hwnd: int) -> bool:  # noqa: ARG002 - the port's shape; scripted
        return self.fronts.pop(0) if self.fronts else True

    def _same(self, hwnd: int) -> bool:  # noqa: ARG002 - the port's shape; scripted
        return self.same.pop(0) if self.same else True

    def _raise(self, hwnd: int) -> bool:  # noqa: ARG002 - the port's shape; scripted
        self.world.events.append("raise")
        return self.raised.pop(0) if self.raised else True

    def ports(self) -> Step4Ports:
        return Step4Ports(
            ask=self._ask,
            goal_check=self._goal,
            ledger=self.ledger,
            raise_window=self._raise,
            ask_wait_clock=lambda: self.world.now,
            keys_released=self._keys,
            input_since_answer=self._input,
            foreground=self._front,
            same_foreground=self._same,
            read_editable=lambda element: self.editable.get(element.runtime_id),
            gate_key=self.armed,
            read_pattern_facts=self._pattern,
            read_raw_value=self._raw,
            prove_keyboard=self._prove,  # type: ignore[arg-type]  # a scripted closed token
            gated_act_ended=self._ended,
        )

    def _prove(self) -> str:
        self.world.events.append("keyboard_proof")
        return self.proofs.pop(0) if self.proofs else "alive"

    def _ended(self) -> None:
        self.gated_ended += 1

    def _pattern(self, element: Element) -> PatternRead | None:
        self.world.events.append("pattern")
        self.reads.append("pattern")
        if "pattern" in self.raises:
            raise self.raises["pattern"]
        if self.kill_on == "pattern":
            self.killed = True
            raise PortInterrupted("killed")
        return self.patterns.get(element.runtime_id)

    def _raw(self, element: Element) -> RawValueRead:
        self.world.events.append("raw")
        self.reads.append("raw")
        if "raw" in self.raises:
            raise self.raises["raw"]
        self.killed = self.killed or self.kill_on == "after_raw"  # latched, nothing raised
        if self.kill_on == "raw":
            self.killed = True
            raise PortInterrupted("killed")
        read = self.raw_values.get(element.runtime_id, RawValueRead(None, None))
        if read.raw_empty is None or read.runtime_id is not None:
            return read  # unread, or read on the identity the test scripts
        # [V2.196] (3): read in the same call as the element's own identity, as the live port
        return dataclasses.replace(
            read, role=element.role, name=element.name, runtime_id=element.runtime_id
        )

    def full(self) -> Ports:
        """The world's ports with these step 4 ports, and the kill of `kill_on`."""
        base = self.world.ports()

        def interrupted() -> str | None:
            written = self.kill_on in ("write", "acting") and self.kill_on in self.world.events
            self.killed = self.killed or written
            return "killed" if self.killed else base.interrupted()

        def act(sent: Dispatch) -> ActResult:
            # c2d O32: the act port's second layer, as `ActPort._take_key`: an R2 or R3 act
            # goes only under the key the runner's adapter armed, on the element it resolves to
            gated = sent.risk in GATED_RISKS
            if gated and not self.armed.take(sent, _seen(self.world, sent.runtime_id)):
                unbound = ActionResult(
                    sent.action.verb,
                    Delivery.NOT_DELIVERED,
                    code=ErrorCode.GATE_BLOCKED,
                    evidence={"detail": GATE_UNBOUND},
                )
                return ActResult(unbound, None)
            result = base.act(sent)
            if self.kill_on == "act" and gated:
                self.killed = True
                raise PortInterrupted("killed")
            if gated:
                self.armed.returned(result.action)
            return result

        def watch(before: Observed, sent: Dispatch, *, full_hold: bool = False) -> Watched:
            self.holds.append(full_hold)
            if self.kill_on == "watch" and sent.risk in ("R2", "R3"):
                self.killed = True
                raise PortInterrupted("killed")
            return base.watch(before, sent, full_hold=full_hold)

        return dataclasses.replace(
            base, step4=self.ports(), interrupted=interrupted, act=act, watch=watch
        )


SERVES = GoalChecked("serves", TokenUsage(input_tokens=40, output_tokens=4), 1, 1.0)


def gate_for(world: World, root: Path | None = None, **kw: Any) -> Gate:  # Any: `Gate` fields
    """A gate over a real ledger on `root` (None: a fresh folder of the running test), its
    events in the world's; the spy sees it."""
    if root is None:
        if not ROOTS:
            raise AssertionError("gate_for with no root needs the r2_spy fixture")
        root = ROOTS[0] / f"gate-{len(GATES)}"
    gate = Gate(world, SpyLedger(open_ledger(root), world.events), **kw)
    GATES.append(gate)
    return gate


GATES: list[Gate] = []
"""The gates of the running test, for the R2 dispatch spy."""
ROOTS: list[Path] = []
"""The running test's temporary folder (set by `r2_spy`)."""


def gate_of(world: World) -> Gate:
    """The running test's gate over `world`."""
    (gate,) = [g for g in GATES if g.world is world]
    return gate


def _seen(world: World, rid: tuple[int, ...]) -> Element:
    for seen in reversed([world.screen, *world.read_log]):
        found = [e for e in seen.snapshot.elements if e.runtime_id == rid]
        if found:
            return found[0]
    raise AssertionError("the dispatched element was never observed")


def check_r2_dispatch(world: World, sent: Dispatch) -> None:
    """Packet E3: a Dispatch at R2 or R3 needs a ledger record with exactly its action key, in
    phase `acting`, whose decision id the fake ask answered yes, and that yes spent on one
    record only."""
    if sent.risk not in ("R2", "R3"):
        return
    gates = [g for g in GATES if g.world is world]
    assert gates, "an R2 or R3 dispatch with no gate"
    gate = gates[-1]
    key = gate.ledger.key_for(sent.action, _seen(world, sent.runtime_id), text=None)
    entries = gate.ledger.inner._state.entries
    acting = [e.record for e in entries if e.record.phase == "acting" and e.outcome is None]
    assert [r.action_key for r in acting] == [key], "no acting record for exactly this key"
    (record,) = acting
    assert record.decision_id in gate.yeses, "the record's decision was never answered yes"
    assert [e.record.decision_id for e in entries].count(record.decision_id) == 1
    asked = [a for a in gate.asks if a.decision_id == record.decision_id]
    assert [a.action_key for a in asked] == [key]


@pytest.fixture
def r2_spy(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """Packet E3, autouse in every step 4 gate test module: every `World.act` at R2 or R3 is
    checked against the ledger and the ask before it runs; the gates are closed after."""
    real = World._act

    def spied(world: World, sent: Dispatch) -> ActResult:
        check_r2_dispatch(world, sent)
        return real(world, sent)

    monkeypatch.setattr(World, "_act", spied)
    GATES.clear()
    ROOTS[:] = [tmp_path]
    yield
    for gate in GATES:
        gate.ledger.inner.close()
    GATES.clear()
    ROOTS.clear()
