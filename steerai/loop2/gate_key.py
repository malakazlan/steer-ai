"""The act port's second layer for gated acts (packet v2-step4c4c2 O32, A6; [V2.135] Q13,
[V2.136]). Step 4 only.

`GateKeys` is one task's armed key. The gate's ledger adapter (`gate_ledger.GateRecordLedger`)
arms it with the record it marked `acting` and disarms it once that record has an outcome; the
act port (`act_port.ActPort`) takes it on an R2 or R3 act before any input and refuses the act
(`GATE_UNBOUND`) when the take fails: no key armed, the record not `acting`, a key bound to
another action key (or a target that has none), or a key already taken.

The retry rule: one key allows one take, and exactly one more only after the act that took it
returned a result the gate itself retries (`consent.retry_allowed`: not delivered, a retry
code, no step tried, so provably nothing was sent). A take whose act was delivered, uncertain,
refused for another code or raised (it never reports back) allows nothing more. The gate makes
at most two calls under one yes; this key allows at most two takes, so the port never acts
more often than the gate meant, whatever calls it.

Every take spends the key, also one refused for another action key: a call the gate did not
bind is a fault, and the right act after it is refused too (fail closed)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Final

from steerai.action.dispositions import ActionResult
from steerai.loop2.consent import retry_allowed
from steerai.loop2.decision import ActionDoc
from steerai.loop2.history import HiddenDetail
from steerai.loop2.loop import Dispatch
from steerai.loop2.record import V2Record
from steerai.world.elements import Element

GATED_RISKS: Final = frozenset({"R2", "R3"})
"""The risks the act port sends at step 4 only under an armed key."""
GATE_UNBOUND: Final[HiddenDetail] = "gate_unbound"
"""The act port's refusal of a gated act whose key did not take (nothing is sent)."""
INTERRUPTED_BEFORE_SEND: Final[HiddenDetail] = "interrupted_before_send"
"""[V2.141] SA-13: a gated act the switch or the monitor stopped before any activating input
([V2.147]): not delivered, so its record is released; the runner ends the task as the
interruption would have."""
COVERED_BEFORE_SEND: Final[HiddenDetail] = "covered_before_send"
"""[V2.141] SA-13: a gated act whose window read covered before any activating input: not
delivered; the runner ends the task `stopped/window_covered`."""
ERROR_BEFORE_SEND: Final[HiddenDetail] = "error_before_send"
"""[V2.158] (7) AG-12: a gated act that hit a programming error before any activating input:
not delivered (released), with the error's class and code in its evidence, counted apart from
an uncertain `port_error`."""
GATED_PORT_DETAILS: Final[frozenset[HiddenDetail]] = frozenset(
    {GATE_UNBOUND, INTERRUPTED_BEFORE_SEND, COVERED_BEFORE_SEND, ERROR_BEFORE_SEND}
)
"""[V2.158] (7) AG-18: the gated act's own details, counted per detail on the step 4 outcome."""
KEY_ALREADY_ARMED: Final = "key_already_armed"
"""[V2.158] (7) AG-14: the adapter's refusal to arm over a key still armed (a wiring fault)."""
MAX_TAKES: Final = 2
"""The first take and the gate's one retry."""


class GateKeys:
    """One task's armed key: the adapter's side (`arm`, `disarm`, `loop.ArmKeyPort`) and the
    act port's (`take`, `returned`)."""

    def __init__(self, key_of: Callable[[ActionDoc, Element], str]) -> None:
        self._key_of = key_of
        """The ledger's action key for an action on its resolved target (`Step4Ledger.key_for`
        with no resolved text, as the runner's request is keyed); ValueError when unkeyable."""
        self._record: V2Record | None = None
        self._checked_at: float | None = None
        """[V2.158] (1): the instant of the gate's last input check that found none, on the act
        port's clock; None when the adapter saw no check (then any input refuses)."""
        self._takes = 0
        self._retry = False

    @property
    def armed(self) -> bool:
        """A key is armed (it may be taken already): from `arm` until `disarm`."""
        return self._record is not None

    def arm(self, record: V2Record, *, checked_at: float | None) -> None:
        """Binds a fresh key to `record`, which the adapter has just marked `acting`, with the
        instant of the gate's last clean input check (`checked_at`). ValueError for a record in
        another phase."""
        if record.phase != "acting":
            raise ValueError("only an acting record arms the act port's key")
        if self._record is not None:  # [V2.158] (7) AG-14: never silently replaced
            raise ValueError("a key is already armed")
        self._record = record
        self._checked_at = checked_at
        self._takes = 0
        self._retry = False

    def disarm(self) -> None:
        """The record has an outcome (a void, a close, a settle): nothing acts under it."""
        self._record = None
        self._checked_at = None
        self._retry = False

    def input_after_check(self, last_input: float) -> bool:
        """[V2.158] (1), AG-01, AG-19: the person's last input (the monitor's, on the act
        port's clock) came at or after the gate's last clean input check; True also with no key or
        no check to compare with (fail closed). Input before the check, the answer key among
        it, never counts here: the gate judged it ([V2.90] (3))."""
        if self._record is None or self._checked_at is None:
            return True
        # `>=`, the lead's ruling on #549: the clock and the monitor's stamps tick, so input
        # stamped at the check's own instant may have come after it (fail closed)
        return last_input >= self._checked_at

    def take(self, dispatch: Dispatch, target: Element) -> bool:
        """True when this act may go: a key armed for exactly the dispatch's action key on
        `target` (the element the port resolved), not yet taken, or taken once with the gate's
        retry allowed. Every take while armed spends it."""
        record = self._record
        if record is None or record.phase != "acting":
            return False
        if not (self._takes == 0 or self._retry):
            return False
        self._takes += 1
        self._retry = False
        try:
            key = self._key_of(dispatch.action, target)
        except ValueError:
            return False
        return key == record.action_key

    def returned(self, result: ActionResult) -> None:
        """The act that took the key returned `result` (the port calls it only then): a first
        take that provably sent nothing, by the gate's own rule, allows the one retry."""
        if self._record is not None and self._takes == 1 and retry_allowed(result):
            self._retry = True
        if self._takes >= MAX_TAKES:
            self._retry = False
