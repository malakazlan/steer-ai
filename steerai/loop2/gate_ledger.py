"""The gate's ledger adapter and the one close after a dispatch (packet v2-step4c4c2 O2, O3;
[V2.97] (4), [V2.98] A, B, [V2.92] W3, W4, [V2.135] Q9, [V2.136] Q9). Step 4 only.

`GateRecordLedger` is `consent.GateLedger` over the v2 ledger (`loop.Step4Ledger`, a real
`wal.V2Ledger` live): it binds the record's facts for one gate pass and turns the ledger's
`WalError` into the gate's answers. `DispatchClose` collects what the gate saw after `acting`
and writes the record's one close (`record.close_dispatch`); an exception after `acting`
settles the record as a kill would (`settle_on_kill`: acting closes `unknown`).

The tests are `tests/loop2/test_gate_ledger.py`, on a real ledger.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Final

from steerai.action.dispositions import ActionResult, Delivery
from steerai.errors import ErrorCode, SteerError
from steerai.loop2.gate_key import KEY_ALREADY_ARMED
from steerai.loop2.loop import ArmKeyPort, Step4Ledger
from steerai.loop2.record import DispatchEvent, Kind, V2Record, close_dispatch, executed_step
from steerai.loop2.wal import WalError
from steerai.orchestrator.contracts import GateDecision
from steerai.world.model import Snapshot

DELIVERY_EVENTS: Final[dict[Delivery, DispatchEvent]] = {
    Delivery.NOT_DELIVERED: "not_delivered",
    Delivery.DELIVERY_UNCERTAIN: "delivery_uncertain",
    Delivery.DELIVERED_UNVERIFIED: "delivered_unverified",
    Delivery.DELIVERED_VERIFIED: "delivered_verified",
}
"""[V2.98] A: a dispatch call's delivery as the close's event."""


@dataclass(frozen=True)
class RecordFacts:
    """What the record binds beside the decision's key ([V2.97] (4), packet O2): the subgoal,
    the verb, the target's role, the snapshot the request was built on, the record's kind, and
    the content it carries (only its keyed digest reaches the file)."""

    subgoal: str
    verb: str
    role: str
    before: Snapshot
    kind: Kind
    content: str | None


class GateRecordLedger:
    """`consent.GateLedger` over the v2 ledger. One adapter serves one gate pass and its one
    record ([V2.138] (2)); the runner reads its counts after the pass and sums them. Packet c2d
    O32: it arms the act port's key (`keys`) once the record is `acting` and disarms it at the
    record's outcome or any void attempt, so an R2 or R3 act goes only under that record."""

    def __init__(self, ledger: Step4Ledger, facts: RecordFacts, keys: ArmKeyPort) -> None:
        self._ledger = ledger
        self._facts = facts
        self._keys = keys
        self._input_checked: float | None = None
        self._key_armed = False
        self._acting: V2Record | None = None
        self._written: V2Record | None = None
        self._dispatch_called = False
        self._void_failed = 0
        self._void_refused = 0

    @property
    def kind(self) -> Kind:
        """The record's kind: `commit` (a declared send) or `caution` ([V2.136] Q6)."""
        return self._facts.kind

    @property
    def void_failed(self) -> int:
        """[V2.135] Q9: how many voids the ledger refused (the record then stays open)."""
        return self._void_failed

    @property
    def void_refused(self) -> int:
        """[V2.138] (1): how many voids this adapter refused because a dispatch call was
        already made for the record (nothing written; the record stays acting)."""
        return self._void_refused

    @property
    def void_failed_this_pass(self) -> bool:
        """[V2.136] Q9, [V2.138] (1), (2): a void failed or was refused during this pass (the
        record stays open; a refusal end then ends the task). Read-only: reading never clears
        it."""
        return self._void_failed > 0 or self._void_refused > 0

    @property
    def acting(self) -> V2Record | None:
        """The record this adapter marked acting, until an outcome of it was written: a void,
        a dispatch close, or a settle ([V2.138] (3)). None also before the acting mark."""
        return self._acting

    @property
    def key_armed(self) -> bool:
        """[V2.158] (4) AG-05: this adapter armed the act port's key in its pass."""
        return self._key_armed

    def note_input_checked(self, at: float) -> None:
        """[V2.158] (1): the gate's input check that began at `at` (the act port's clock) found
        no input since the answer; the key armed next carries the latest such instant."""
        self._input_checked = at

    def note_dispatch_call(self) -> None:
        """[V2.138] (1): a dispatch call is being made for the record; from here on the
        record is never voided (`DispatchClose` calls it before each call)."""
        self._dispatch_called = True

    def note_outcome_written(self) -> None:
        """[V2.138] (3): an outcome of the record was written (a close or a settle): it is no
        longer acting, so nothing settles or closes it again, and nothing acts under it."""
        self._keys.disarm()
        self._acting = None
        self._written = None

    @property
    def written(self) -> V2Record | None:
        """[V2.141] (4): the record this adapter wrote, while it is in phase `written` (before
        the acting mark, and until a void or a settle wrote its outcome)."""
        return self._written

    def rebase(self, before: Snapshot) -> None:
        """[V2.141] (2): the record's before is the read the request was last recomputed on
        (after the yes), so nothing that arrived while the ask was open counts as the send's
        effect. ValueError once the record is written."""
        if self._written is not None or self._acting is not None:
            raise ValueError("the before read is bound before the write-ahead")
        self._facts = dataclasses.replace(self._facts, before=before)

    def known(self, decision_id: str) -> bool:
        """[V2.97] (5): `record_for` holds a record for `decision_id`; `record_unknown` is
        False. Any other ledger error goes up."""
        try:
            self._ledger.record_for(decision_id)
        except WalError as exc:
            if exc.token == "record_unknown":  # noqa: S105 - a ledger token, not a secret
                return False
            raise
        return True

    def write_ahead(self, decision: GateDecision) -> bool:
        """The record, phase `written`, consuming `decision`; False when the ledger refused or
        could not write it (nothing is dispatched)."""
        facts = self._facts
        try:
            self._written = self._ledger.write_ahead(
                action_key=decision.action_key,
                subgoal=facts.subgoal,
                verb=facts.verb,
                role=facts.role,
                before=facts.before,
                decision=decision,
                kind=facts.kind,
                content=facts.content,
            )
        except WalError:
            return False
        return True

    def mark_acting(self, decision: GateDecision) -> bool:
        """[V2.92] W5: the record for `decision` moves to `acting`; False when that could not
        be written ([V2.97] (4): nothing is dispatched, the record stays open). [V2.158] (7)
        AG-14: a key still armed refuses before anything is written (`SteerError`, the pass
        ends gate_internal; the written record is voided by the settle)."""
        if self._keys.armed:
            raise SteerError(ErrorCode.GATE_BLOCKED, KEY_ALREADY_ARMED)
        try:
            self._acting = self._ledger.mark_acting(self._ledger.record_for(decision.decision_id))
        except WalError:
            return False
        self._written = None
        # c2d O32: only now may the act port send it; [V2.158] (1) with the last clean check
        self._keys.arm(self._acting, checked_at=self._input_checked)
        self._key_armed = True
        return True

    def void(self, decision: GateDecision) -> None:
        """[V2.90] (3): closes the record `not_delivered`. [V2.135] Q9: a void the ledger
        refused is counted (`void_failed`) and returns, so the gate's end stands (every void in
        `consent._gate_pass` is followed by its return: nothing is dispatched after it); the
        record stays open, so the next start refuses. [V2.138] (1): after a dispatch call the
        act may have happened: nothing is written, counted `void_refused`. c2d O32: whatever
        the void writes, nothing acts under the record after it (the key is disarmed first)."""
        self._keys.disarm()
        if self._dispatch_called:
            self._void_refused += 1
            return
        try:
            self._ledger.void(self._ledger.record_for(decision.decision_id))
        except WalError:
            self._void_failed += 1
            return
        self._acting = None
        self._written = None


class DispatchClose:
    """[V2.98] A, [V2.92] W3, W4: what the gate saw after `acting` for one record, in order
    (each dispatch call's delivery, or that it raised, then `killed` or `stopped`), and the
    record's one close. A retry is a second call into the same events: one record, one close."""

    def __init__(self, ledger: Step4Ledger, gate: GateRecordLedger) -> None:
        self._ledger = ledger
        self._gate = gate
        self._closed = False
        self._settle_failed = 0
        self._effect_refused = False
        self.events: list[DispatchEvent] = []

    @property
    def settle_failed(self) -> int:
        """[V2.138] (4): settles the ledger refused on an exception (the record stays open)."""
        return self._settle_failed

    def dispatch(
        self, call: Callable[[GateDecision], ActionResult]
    ) -> Callable[[GateDecision], ActionResult]:
        """`call` with each delivery, or its raise, recorded; the raise goes up."""

        def recorded(decision: GateDecision) -> ActionResult:
            self._gate.note_dispatch_call()
            try:
                result = call(decision)
            except BaseException:
                self.events.append("raised")
                raise
            self.events.append(self._event(result))
            return result

        return recorded

    def _event(self, result: ActionResult) -> DispatchEvent:
        """[V2.147]: a caution call that returned not delivered after an executed step (a
        choose that sent Expand and Collapse) is `not_delivered_stepped`, which closes
        `unknown`; it is released only when its result carries no executed step."""
        event = DELIVERY_EVENTS[result.delivery]
        stepped = executed_step(result)
        if event == "not_delivered" and stepped and self._gate.kind == "caution":
            return "not_delivered_stepped"
        return event

    def killed(self) -> None:
        """The kill flag was seen after a call."""
        self.events.append("killed")

    def stopped(self) -> None:
        """The retry's check failed after a call."""
        self.events.append("stopped")

    def close(self) -> str | None:
        """Writes `close_dispatch(events)` on the acting record and returns it; None writes
        nothing (delivered: the record stays acting for the runner's single close). At most
        once ([V2.138] (3)). ValueError on a second close, when no dispatch call was made (that
        branch is the gate's void, never a close), or when the record is no longer acting."""
        if self._closed:
            raise ValueError("a dispatch close is written once")
        record = self._gate.acting
        if not self.events or record is None:
            raise ValueError("a close needs a dispatch call on an acting record")
        self._closed = True
        outcome = close_dispatch(self.events)
        if outcome is not None:
            self._ledger.close_record(record, outcome)
            self._gate.note_outcome_written()
        return outcome

    def close_effect(self, outcome: str) -> None:
        """[V2.135] Q5, packet c2b O22: the runner's single close of a delivered dispatch (the
        dispatch close returned None), with `record.close_token`'s outcome at the end of the
        hold. ValueError when the dispatch close did not leave the record acting for it."""
        record = self._gate.acting
        if not self._closed or record is None or close_dispatch(self.events) is not None:
            raise ValueError("an effect close follows a delivered dispatch's close")
        try:
            self._ledger.close_record(record, outcome)
        except WalError:
            self._effect_refused = True  # [V2.205] (DW-05): nothing more is written for it
            raise
        self._gate.note_outcome_written()

    @contextmanager
    def settling(self) -> Iterator[None]:
        """[V2.92] W4, [V2.93] Q1: any exception once the record is acting settles it as the
        kill does (`settle_on_kill`: acting closes `unknown`), then goes up. [V2.141] (4): so
        does one while it is only written (nothing can have been dispatched: it is voided),
        except after a failed void, which leaves it open ([V2.135] Q9). [V2.138] (4): a
        ledger error from the settle never replaces it: counted `settle_failed`, the record
        stays open (the next start refuses). [V2.205] (DW-05): after the ledger refused the
        effect close, no settle is written behind it: the record stays acting, so the final line
        (the refused close, counted by the runner) and the ledger agree on what was written."""
        finished = False
        try:
            yield
            finished = True
        finally:
            gate = self._gate
            written = gate.written is not None and not gate.void_failed_this_pass
            open_ = gate.acting is not None or written
            if not finished and open_ and not self._effect_refused:
                self._settle()

    def _settle(self) -> None:
        try:
            self._ledger.settle_on_kill()
        except WalError:
            self._settle_failed += 1
            return
        self._gate.note_outcome_written()
