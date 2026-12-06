"""Shared fakes for the step 4 gate tests (packet v2-step4c4c2 section B, 'Fake'): a real v2
ledger on a temporary root with the test codec, a spy over it, and a replay of what is on disk.
4c.4c2b extends it with the scripted ask, goal check and world reads."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from steerai.loop2.decision import ActionDoc
from steerai.loop2.record import Kind, V2Record
from steerai.loop2.wal import V2Ledger, _replay, ledger_path, start
from steerai.orchestrator.contracts import GateDecision, Risk
from steerai.orchestrator.ledger import Admission
from steerai.world.elements import Element
from steerai.world.model import Snapshot
from tests.loop2.test_wal import FAKE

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

    def key_for(self, action: ActionDoc, element: Element, *, text: str | None) -> str:
        return self.inner.key_for(action, element, text=text)

    def admit(self, key: str, risk: Risk) -> Admission:
        return self.inner.admit(key, risk)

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
