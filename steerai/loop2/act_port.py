"""The act port (adapter slice 6; packet 2.5, section 3, rev 3.8 "Slice 6 design", rev 3.9 the
edge-case fold-in and [V2.51]).

`ActPort.act(dispatch)` sends one action through v1's executors, over injected collaborators so it
runs and is tested off Windows: the world ports (the last observation handed out, a fresh look and
the live reads), a semantic executor (`action.executor.Executor`, built in slice 7 over
`act_guards.ToggleGuard`), a physical one (`action.physical.PhysicalExecutor`, built over
`act_guards.InputGuard` with `blocker = interrupted`) and the desk (`act_guards.GuardDesk`).

The order of every act:
1. the switch, read once more before anything is sent; after it, the port never raises:
   any error becomes `delivery_uncertain` ([V2.51] (2)), never `not_delivered`, so no retry
   follows a crash that may have come after keys went out;
2. nothing to send: a `wait` actuates nothing (the change-aware watch after it IS the wait);
   `scroll`, `open` and `switch` are refused (behind `validate`, [V2.41] (2));
3. the dispatch, checked again: R0/R1 only (AP-13), text only on a type and an option only on a
   choose (AP-26), focus only on a field ([V2.51] (1)), a key only from the closed map (AP-12),
   Backspace only on Steer's own text ([V2.51] (5));
4. before anything that sends (every verb but wait), v1's `_boundary`: the idle rule (the person
   idle `IDLE_S`, v1's constant, UNMEASURED with no probe yet; waited in kill-aware steps up to
   `MAX_WAIT_S` or the wall budget left), then, when it waited, a fresh look: the same window
   handle and title, or nothing is sent (AP-03, AP-30, v1 `_fallback_look`). Before physical
   input (type, press, focus, the fallback click) v1's tap refusal comes first;
5. resolve on the last observation by RuntimeId (exactly one element), and check it is the
   element the gate rated (`Dispatch.role` / `Dispatch.name`, RT-04); keys never go to a
   listed, unread or live secure field (AP-08, AP-09); a type and a press go only where the live
   focus is the target itself (a ComboBox: or its own Edit), and the guard is armed on exactly
   that set (AP-10, AP-11);
6. the executor for the verb (a focus goes only to a target editable by a live read, else
   `focus_needs_field` before any cursor move, [V2.125]; it is v1's click carrying `focus_hit`'s
   rule: the element under the point is the target, a ComboBox's own Edit or plain text inside
   it, else nothing is sent, `focus_would_activate`, [V2.122] SL-02, [V2.124]); v1's
   `Admission` re-checks the live element; a check or uncheck whose second Toggle never went
   (`ToggleGuard`, v1's `unchanged`, or a read that failed after the first) is one delivered
   Toggle, `second_toggle_refused`, and one the guard's re-read found in the wanted state is
   verified (`settled_on_reread`, [V2.52] (a));
7. a click whose semantic call was refused for `no_InvokePattern` with nothing tried falls back
   to v1's physical click, exactly as v1 does (AP-04..06, 5.9 [v2.50]). A tree item's
   expand or collapse by click (v1's `expand_by_click`, packet §3) is deferred (AP-25, #353):
   refused `expand_needs_click`, nothing sent;
8. the read-back of a read-back verb, attached only when something was sent; v1's delivery is
   kept as reported beside it ([V2.51] (2)).

Step 4, gated acts (packet v2-step4c4c2 O32, [V2.135] Q13, [V2.141] SA-01, SA-13, [V2.147]): a
port built with the task's `keys` sends an R2 or R3 dispatch only when, after the checks of 3 and
on the element of 5, it takes the key the gate's ledger adapter armed for exactly that action key
(`gate_key.GateKeys`); otherwise `gate_unbound`, before any input. Such an act never waits the
person out: input inside the idle window refuses at once with its class (step 4 has no wait and
so no fresh look). And until the first executor call, a stop (the switch, a lost monitor), a
covered window or any error is not delivered with a closed detail, never a raise or an
uncertain delivery: nothing activating was sent, so the gate releases the record. From the first
executor call on, everything is as above.
"""

from __future__ import annotations

import dataclasses
import time
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from typing import Final, Protocol, TypeVar

from steerai.action.dispositions import ActionResult, Delivery, Step
from steerai.action.execution import code_for
from steerai.action.executor import Action, Executor, aim_of, click_point, physical_click_target
from steerai.action.physical import PhysicalAction, PhysicalExecutor
from steerai.errors import ErrorCode, SteerError
from steerai.loop2.act_guards import (
    KEY_CHORDS,
    SECOND_REFUSED,
    SETTLED,
    InputGuard,
    ToggleGuard,
)
from steerai.loop2.actuate import key_targets
from steerai.loop2.focus_hit import editable_target, focus_hit
from steerai.loop2.gate_key import (
    COVERED_BEFORE_SEND,
    ERROR_BEFORE_SEND,
    GATE_UNBOUND,
    GATED_RISKS,
    INTERRUPTED_BEFORE_SEND,
    GateKeys,
)
from steerai.loop2.loop import ActResult, Dispatch, PortInterrupted, WindowCovered
from steerai.loop2.record import executed_step
from steerai.loop2.verify import list_closed
from steerai.loop2.world_ports import KILL_POLL_S, kill_sleep
from steerai.orchestrator.loop import IDLE_S, MAX_WAIT_S, WAIT_POLL_S
from steerai.verify.predicates import FIELD_ROLES
from steerai.world.effects import Observed, ValueFact
from steerai.world.elements import Element
from steerai.world.model import Snapshot, normalise_name

A_contra = TypeVar("A_contra", contravariant=True)
A = TypeVar("A")

SEMANTIC_VERBS: Final = frozenset(
    {"click", "check", "uncheck", "select", "expand", "collapse", "choose"}
)
"""Sent through the UIA patterns (`Executor`), section 3."""
PHYSICAL_VERBS: Final = frozenset({"type", "press", "focus"})
"""Sent as input (`PhysicalExecutor`, every event tagged with Steer's `dwExtraInfo`); `focus` is a
hit-tested click, as in v1."""
NOT_IN_STEP: Final = frozenset({"scroll", "open", "switch"})
"""Verbs `validate` refuses in step 3 ([V2.41] (2)); the port refuses them again."""
STEP_RISKS: Final = frozenset({"R0", "R1"})
"""Step 3 dispatches only these (the runner ends the task on a commit first, AP-13)."""
WANTED: Final[Mapping[str, str]] = {
    "check": "on",
    "uncheck": "off",
    "select": "selected",
    "expand": "expanded",
    "collapse": "collapsed",
}
"""The live state each state verb reads back ([V2.29] Q2)."""
NO_INVOKE: Final = "no_InvokePattern"
"""v1's refusal detail for a control with no InvokePattern: the only one that falls back."""
FOCUS_READ_S: Final = 0.5
"""How long the focus read-back polls for the focus to arrive after the click, in `KILL_POLL_S`
steps. UNMEASURED (no probe yet); the watch after the act reads the focus again."""
EXPAND_BY_CLICK: Final = "expand_by_click"
"""v1's refusal detail for a tree item whose expand or collapse needs a click
(`executor._tree_expand`); the port defers that click (AP-25, #353)."""


class Reads(Protocol):
    """What the act port reads from the world ports (slice 5's `WorldPorts`)."""

    last: Observed | None

    def observe(self) -> Observed: ...
    def read_value(self, element: Element) -> ValueFact | None: ...
    def read_state(self, element: Element, wanted: str) -> bool | None: ...
    def read_secure(self, element: Element) -> bool | None: ...
    def read_patterns(self, element: Element) -> frozenset[str] | None:
        """[V2.122] SL-02: the element's acting patterns, read live (`focus_hit.PATTERNS`);
        None when unread."""
        ...

    def read_editable(self, element: Element) -> bool | None:
        """[V2.125]: Value present and not read-only, read live; None when unread."""
        ...

    def read_has_text(self, element: Element) -> bool | None:
        """The Text pattern is present, read live (a ComboBox that takes typed text); None when
        unread."""
        ...

    def read_live_parent(self, element: Element) -> tuple[int, ...] | None:
        """[V2.125] FH-06/FH-08: the RuntimeId of the element's raw-view parent, read live;
        None when unread."""
        ...

    def fact_of(self, text: str) -> ValueFact: ...


class Desk(Protocol):
    """What the act port reads and arms before physical input (`act_guards.GuardDesk`)."""

    def tap_refusal(self) -> str | None: ...
    def last_input(self) -> float: ...
    def takeover_token(self) -> str: ...
    def prove_hooks(self) -> None:
        """[V2.57] LW-01: both hooks see a fresh probe, or `PortInterrupted("monitor_lost")`."""
        ...

    def prove_pointer(self) -> None:
        """[V2.222] (1), [V2.240] (6): the gated act's proof just before the executor: the mouse
        hook sees a fresh pointer probe, or `PortInterrupted("monitor_lost")`. No key-up: the
        keyboard hook was proven at the gate's after-yes step."""
        ...

    def focused(self) -> tuple[int, ...] | None: ...
    def root_at(self, x: int, y: int) -> int:
        """[V2.62]: the root window under a screen point; 0 when unread."""
        ...

    def armed(self, focus: frozenset[tuple[int, ...]]) -> AbstractContextManager[None]: ...
    def idle_checked(self) -> None:
        """#383 blocker 2: an idle check just passed (the guard's re-read is timed from it)."""
        ...

    def gated(self, after: Callable[[float], bool]) -> AbstractContextManager[None]:
        """C3, [V2.180] Q4: for one gated act every send judges input since the gate's last
        check (`after`, the armed key's rule), never the rolling idle window."""
        ...


class Executes(Protocol[A_contra]):
    def execute(self, action: A_contra, snapshot: Snapshot) -> ActionResult: ...


class _Refused(Exception):  # noqa: N818 - a control-flow signal: nothing was sent
    def __init__(self, code: ErrorCode, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


def _not_sent(verb: str, code: ErrorCode, detail: str) -> ActionResult:
    """Nothing was sent: v1's `not_delivered` with its code and a closed detail."""
    return ActionResult(verb, Delivery.NOT_DELIVERED, code=code, evidence={"detail": detail})


class ActPort:
    """`Ports.act` for one task."""

    def __init__(  # noqa: PLR0913 - every collaborator is injected so the port runs pure in tests
        self,
        *,
        world: Reads,
        semantic: Executes[Action],
        physical: Executes[PhysicalAction],
        desk: Desk,
        interrupted: Callable[[], str | None],
        clock: Callable[[], float],
        wall_left: Callable[[], float],
        pause: Callable[[float], None] = time.sleep,
        keys: GateKeys | None = None,
    ) -> None:
        """`keys`: the task's armed key at step 4 (the same object the gate's adapter arms
        through `Step4Ports.gate_key`); None at step 3, where an R2 or R3 act is refused."""
        _refuse_unguarded(semantic, physical)
        self._world = world
        self._semantic = semantic
        self._physical = physical
        self._desk = desk
        self._interrupted = interrupted
        self._clock = clock
        self._wall_left = wall_left
        self._pause = pause
        self._keys = keys
        self._sent: ActionResult | None = None
        """The last result an executor returned in this act: its steps survive a later error."""
        self._gated = False
        """This act is an R2 or R3 dispatch at step 4 (the port holds the task's keys)."""
        self._started = False
        """[V2.147], [V2.158] (2): an executor call in this act may have ACTIVATED (set at its
        start; cleared after a semantic refusal that tried nothing, the no-Invoke one)."""
        self._took = False
        """This act took the armed key."""

    def act(self, dispatch: Dispatch) -> ActResult:
        self._took = False
        result = self._act_once(dispatch)
        if self._took and self._keys is not None:
            self._keys.returned(result.action)  # the gate's one retry, by the gate's own rule
        return result

    def _act_once(self, dispatch: Dispatch) -> ActResult:
        verb = dispatch.action.verb
        self._sent = None
        self._started = False
        self._gated = self._keys is not None and dispatch.risk in GATED_RISKS
        try:
            token = self._interrupted()
            if token is not None:  # nothing is sent after the key ([V2.40] Q4)
                raise PortInterrupted(token)
            return self._act_in_mode(dispatch)
        except (PortInterrupted, WindowCovered) as stop:
            if self._gated and not self._started:  # SA-13: nothing activating was sent
                return ActResult(_before_send(verb, stop), None)
            raise  # ungated: raised only by the waits and the fresh look before anything is sent
        except _Refused as refused:
            if self._gated and self._started:  # [V2.158] (5) AG-07: something may have acted
                return ActResult(self._uncertain(verb, refused.code, refused.detail), None)
            return ActResult(_not_sent(verb, refused.code, refused.detail), None)
        except Exception as exc:  # noqa: BLE001 - [V2.51] (2): fail closed, never raise
            code, _extra = code_for(exc)  # AP-27: a raw COMError keeps its taxonomy code
            if self._gated and not self._started:  # SA-13, AG-12: nothing activating was sent
                return ActResult(error_before_send(verb, exc, code), None)
            evidence = {"detail": "port_error", "error": type(exc).__name__}
            if code is not None:
                evidence["code"] = code.value
            steps: list[Step] = [] if self._sent is None else list(self._sent.steps)  # v1 sent
            failed = ActionResult(
                verb,
                Delivery.DELIVERY_UNCERTAIN,
                steps=steps,
                code=ErrorCode.VERIFY_FAILED,
                evidence=evidence,
            )
            return ActResult(failed, None)

    def _act_in_mode(self, dispatch: Dispatch) -> ActResult:
        """C3, [V2.180] Q4: a gated act runs inside the guard's gate mode (every send judges
        input since the gate's last check, never the rolling idle window); any other act as
        before."""
        if self._gated and self._keys is not None:
            with self._desk.gated(self._keys.input_after_check):
                return self._act(dispatch)
        return self._act(dispatch)

    def _uncertain(self, verb: str, code: ErrorCode, detail: str) -> ActionResult:
        """A gated act refused after an executor call that may have activated: delivery
        uncertain, with what v1 sent ([V2.147], [V2.158] (5))."""
        steps: list[Step] = [] if self._sent is None else list(self._sent.steps)
        evidence = {"detail": detail}
        return ActionResult(
            verb, Delivery.DELIVERY_UNCERTAIN, steps=steps, code=code, evidence=evidence
        )

    def _act(self, dispatch: Dispatch) -> ActResult:
        verb = dispatch.action.verb
        if verb == "wait":
            if self._gated:  # AG-13: a wait carries no commit; at R2 or R3 it is a fault
                raise _Refused(ErrorCode.GATE_BLOCKED, "shape")
            # the watch after a wait IS the wait (slice 5, change-aware): nothing is actuated
            return ActResult(ActionResult(verb, Delivery.DELIVERED_VERIFIED), None)
        _check_dispatch(dispatch, gated=self._gated)
        physical = verb in PHYSICAL_VERBS
        if self._gated:  # [V2.154] (4): resolved once; the key is taken on that element
            element, snapshot = self._resolve(dispatch)
            self._take_key(dispatch, element)
            self._boundary(physical=physical)  # no wait, so no fresh look to resolve on
        else:
            self._boundary(physical=physical)
            element, snapshot = self._resolve(dispatch)
        self._proven_just_now()
        if verb in SEMANTIC_VERBS:
            result = self._semantic_send(dispatch, element, snapshot)
        else:
            result = self._physical_send(dispatch, element, snapshot)
        if result.delivery is Delivery.NOT_DELIVERED and not result.skipped:
            return ActResult(result, None)
        if verb == "choose" and result.skipped:
            # [V2.85]: "already satisfied" read from an open or unread list proves nothing; code
            # does not close it
            closed = self._list_closed(element)
            if closed is False:
                raise _Refused(ErrorCode.ELEMENT_NOT_ACTIONABLE, "control_expanded")
            if closed is None:
                raise _Refused(ErrorCode.ELEMENT_NOT_ACTIONABLE, "unreadable_value")
        if verb == "focus":
            focused = self._read_focus(element, snapshot)
            return ActResult(dataclasses.replace(result, verb="focus"), focused)
        return ActResult(result, self._read_back(dispatch, element))

    # ---- before anything is sent -------------------------------------------------------------

    def _take_key(self, dispatch: Dispatch, element: Element) -> None:
        """Packet c2d O32: a gated act goes only under the key armed for exactly its action
        key on the element it resolved to; else `gate_unbound`, before the boundary and any
        input. A target that does not resolve is refused as such first (nothing is taken)."""
        if self._keys is None or not self._keys.take(dispatch, element):
            raise _Refused(ErrorCode.GATE_BLOCKED, GATE_UNBOUND)
        self._took = True

    def _boundary(self, *, physical: bool) -> None:
        """v1's `_boundary` before anything that sends: for physical input the tap refusal
        first, then the idle rule, then a fresh look when it waited (AP-03, AP-30); a refusal
        raises `_Refused`, a kill `PortInterrupted`. [V2.141] SA-01, [V2.158] (1): a gated act
        never waits and never judges the idle window: input since the gate's last check refuses
        it at once with its class (a wait here would undo the gate's check and send after it)."""
        if physical:
            tap = self._desk.tap_refusal()
            if tap is not None:
                code = (
                    ErrorCode.SECURE_DESKTOP if tap == "secure_desktop" else ErrorCode.GATE_BLOCKED
                )
                raise _Refused(code, tap)
        if self._gated:
            self._input_since_check()
            return
        if not self._wait_for_idle():
            return
        before = self._world.last
        fresh = self._world.observe()
        if before is None or (fresh.snapshot.hwnd, fresh.snapshot.title) != (
            before.snapshot.hwnd,
            before.snapshot.title,
        ):
            raise _Refused(ErrorCode.FOCUS_LOST, "screen_changed_during_wait")

    def _proven_just_now(self) -> None:
        """[V2.57] LW-01, #364 H4: both hooks proven by a fresh probe as late as possible, after
        the idle wait and the resolve; then one last look at the switch and the person's input,
        so input during the probe's wait refuses the act. A gated act ([V2.222] (1), [V2.240]
        (6)) proves the pointer hook alone here: its tagged key-up is sent only at the gate's
        after-yes step, never with the target in front (P4: 28 of 40 reached a page)."""
        if self._gated:
            self._desk.prove_pointer()
            self._input_since_check()
        else:
            self._desk.prove_hooks()
            self._idle_now()

    def _input_since_check(self) -> None:
        """[V2.158] (1), AG-01, AG-19: a gated act never judges the rolling idle window: the
        switch, then any input after the gate's last clean input check (the key's instant)
        refuses at once with the input's class; nothing waits."""
        token = self._interrupted()
        if token is not None:
            raise PortInterrupted(token)
        if self._keys is None or self._keys.input_after_check(self._desk.last_input()):
            raise _Refused(ErrorCode.GATE_PENDING_USER, self._desk.takeover_token())
        self._desk.idle_checked()

    def _idle_now(self) -> None:
        """The switch, then the person idle `IDLE_S` now, with no wait: else refused with the
        input's class (the monitor's takeover token)."""
        token = self._interrupted()
        if token is not None:
            raise PortInterrupted(token)
        if self._clock() - self._desk.last_input() < IDLE_S:
            raise _Refused(ErrorCode.GATE_PENDING_USER, self._desk.takeover_token())
        self._desk.idle_checked()

    def _wait_for_idle(self) -> bool:
        """v1's `wait_for_idle` in kill-aware steps: True when it waited. A person busy past
        `MAX_WAIT_S` is a takeover; the wall budget left caps the wait too (`wall_budget`)."""
        started = self._clock()
        cap = min(MAX_WAIT_S, max(0.0, self._wall_left()))
        waited = False
        while True:
            token = self._interrupted()
            if token is not None:
                raise PortInterrupted(token)
            now = self._clock()
            if now - self._desk.last_input() >= IDLE_S:
                self._desk.idle_checked()
                return waited
            if now - started >= cap:
                detail = self._desk.takeover_token() if cap >= MAX_WAIT_S else "wall_budget"
                raise _Refused(ErrorCode.GATE_PENDING_USER, detail)
            kill_sleep(
                min(WAIT_POLL_S, cap - (now - started)),
                interrupted=self._interrupted,
                pause=self._pause,
            )
            waited = True

    def _resolve(self, dispatch: Dispatch) -> tuple[Element, Snapshot]:
        """The one element of the last observation with the dispatch's RuntimeId, still the one
        the gate rated (RT-04); an empty RuntimeId resolves nothing (AP-14)."""
        last = self._world.last
        if last is None or not dispatch.runtime_id:
            raise _Refused(ErrorCode.ELEMENT_NOT_FOUND, "target_gone")
        matches = [e for e in last.snapshot.elements if e.runtime_id == dispatch.runtime_id]
        if len(matches) != 1:
            raise _Refused(ErrorCode.ELEMENT_NOT_FOUND, "target_gone")
        element = matches[0]
        if (element.role, normalise_name(element.name)) != (
            dispatch.role,
            normalise_name(dispatch.name),
        ):
            raise _Refused(ErrorCode.ELEMENT_NOT_FOUND, "identity_changed")
        return element, last.snapshot

    # ---- semantic ------------------------------------------------------------------------------

    def _semantic_send(
        self, dispatch: Dispatch, element: Element, snapshot: Snapshot
    ) -> ActionResult:
        verb = dispatch.action.verb
        option = dispatch.action.option if verb == "choose" else None
        result = self._send(self._semantic, Action(verb, element.id, option=option), snapshot)
        if verb in {"check", "uncheck"}:
            result = _one_toggle(result)
        if verb in {"expand", "collapse"} and _nothing_tried(result, EXPAND_BY_CLICK):
            raise _Refused(ErrorCode.ELEMENT_NOT_ACTIONABLE, "expand_needs_click")  # AP-25
        if verb == "click" and _no_invoke(result) and physical_click_target(snapshot, element):
            return self._fallback(dispatch, result, element, snapshot)
        return result

    def _fallback(
        self, dispatch: Dispatch, refused: ActionResult, element: Element, snapshot: Snapshot
    ) -> ActionResult:
        """v1's fallback (orchestrator/loop.py `_dispatch`, 5.9 [v2.50]): the boundary, the
        fresh look when it waited, the target again, still a plain control with no acting
        descendant, then one physical click at v1's `click_point`."""
        self._boundary(physical=True)
        if not self._gated:  # a gated boundary never waits, so the target stands as resolved
            element, snapshot = self._resolve(dispatch)
        if not physical_click_target(snapshot, element):
            return refused  # an acting child appeared in the wait
        point = click_point(snapshot, element)
        if self._gated:  # [V2.158] (3) AG-03: the hooks proven right before the click
            self._proven_just_now()
        clicked = self._send(self._physical, PhysicalAction("click", point.id), snapshot)
        # the semantic refusal tried nothing (`_no_invoke`: no steps), so the click's steps are
        # the act's whole log; `aim` is v1's closed token for where it aimed
        evidence = {
            **clicked.evidence,
            "click_fallback": "physical",
            "semantic_detail": NO_INVOKE,
            "aim": aim_of(element, point),
        }
        return dataclasses.replace(clicked, evidence=evidence)

    def _send(self, executor: Executes[A], action: A, snapshot: Snapshot) -> ActionResult:
        """One executor call; from its start input may be sent ([V2.147]), so an error after
        it is never not delivered. [V2.154] (2): the hook probe sent before it by
        `_proven_just_now` (ungated: a tagged key-up of the unassigned key 0x0E and a probe
        pointer move; gated: the pointer move alone) is not activating input, so the mark is
        set here, not there. [V2.163]: a call that returned not delivered (or skipped) with no
        executed step activated nothing, so the mark is cleared after it."""
        self._started = True
        self._sent = executor.execute(action, snapshot)
        sent_nothing = self._sent.delivery is Delivery.NOT_DELIVERED or self._sent.skipped
        if sent_nothing and not executed_step(self._sent):
            self._started = False
        return self._sent

    # ---- physical ------------------------------------------------------------------------------

    def _physical_send(
        self, dispatch: Dispatch, element: Element, snapshot: Snapshot
    ) -> ActionResult:
        verb = dispatch.action.verb
        if verb == "focus":  # a hit-tested click, as in v1, never on an acting element
            if not editable_target(element, snapshot, self._world):  # [V2.125], no cursor moved
                raise _Refused(ErrorCode.GATE_BLOCKED, "focus_needs_field")
            check = focus_hit(element, snapshot, self._world)  # [V2.122] SL-02, [V2.125]
            click = PhysicalAction("click", element.id, hit_check=check)
            return self._send(self._physical, click, snapshot)
        _check_secure(element, snapshot, self._world.read_secure(element))
        allowed = key_targets(element, snapshot)
        if self._desk.focused() not in allowed:
            detail = "target_not_focused" if verb == "type" else "press_not_at_focus"
            raise _Refused(ErrorCode.FOCUS_LOST, detail)
        if verb == "type":
            sent = PhysicalAction("type", element.id, text=dispatch.text)
        else:
            self._hit_test(element, snapshot)
            chord = KEY_CHORDS[dispatch.action.key]  # type: ignore[index]  # checked first
            sent = PhysicalAction("press", element.id, chord=chord)
        with self._desk.armed(allowed):
            return self._send(self._physical, sent, snapshot)

    def _hit_test(self, element: Element, snapshot: Snapshot) -> None:
        """[V2.62]: a press goes to the focused target only while the bound window is the root
        window under the target's centre (v1 hit-tests a click and a type itself, `covered`; a
        chord has no point in v1). A target with no area has no point: refused the same."""
        left, top, right, bottom = element.box
        if right <= left or bottom <= top:
            raise _Refused(ErrorCode.ELEMENT_NOT_ACTIONABLE, "covered")
        if self._desk.root_at((left + right) // 2, (top + bottom) // 2) != snapshot.hwnd:
            raise _Refused(ErrorCode.ELEMENT_NOT_ACTIONABLE, "covered")

    # ---- after something was sent --------------------------------------------------------------

    def _read_back(self, dispatch: Dispatch, element: Element) -> bool | None:
        """[V2.11] item 2, [V2.24] item 3: True verified, False a mismatch, None unread; None for
        a verb with no read-back."""
        verb = dispatch.action.verb
        if verb in WANTED:
            return self._world.read_state(element, WANTED[verb])
        if verb == "type" and dispatch.text is not None:
            return _equal(self._world.read_value(element), self._world.fact_of(dispatch.text))
        if verb == "choose" and dispatch.action.option is not None:
            if self._list_closed(element) is not True:
                return None  # [V2.85]: a value read while its list is open or unread
            return _equal(
                self._world.read_value(element), self._world.fact_of(dispatch.action.option)
            )
        return None

    def _list_closed(self, element: Element) -> bool | None:
        """[V2.85]: `verify.list_closed` over the last observation and the live read; None
        (unread) when there is no observation."""
        last = self._world.last
        if last is None:
            return None
        return list_closed(last.snapshot, element, self._world.read_state)

    def _read_focus(self, element: Element, snapshot: Snapshot) -> bool | None:
        """[V2.51] (1): the live focus after a focus click, polled up to `FOCUS_READ_S`: True
        where keys for the target go (`key_targets`: the target, or a ComboBox's own Edit),
        False elsewhere, None unread. A kill ends the poll with what was read (the click went:
        it is never raised away)."""
        started = self._clock()
        allowed = key_targets(element, snapshot)
        while True:
            focus = self._desk.focused()
            if focus in allowed:
                return True
            if self._clock() - started >= FOCUS_READ_S or self._interrupted() is not None:
                return None if focus is None else False
            self._pause(KILL_POLL_S)


def _refuse_unguarded(semantic: object, physical: object) -> None:
    """[V2.57] LW-04: v1's executors reach the screen only guarded: a `PhysicalExecutor`'s
    input port is an `InputGuard`, an `Executor`'s UIA bindings are a `ToggleGuard`. There is
    no disarmed mode and no bypass flag; test doubles of the executors live only in the tests
    (the AST test keeps every real construction in `live_world`)."""
    if isinstance(semantic, Executor) and not isinstance(
        getattr(semantic, "_uia", None), ToggleGuard
    ):
        raise SteerError(ErrorCode.GATE_BLOCKED, "unguarded_semantic")
    unguarded = not isinstance(getattr(physical, "_inputs", None), InputGuard)
    if isinstance(physical, PhysicalExecutor) and unguarded:
        raise SteerError(ErrorCode.GATE_BLOCKED, "unguarded_physical")


def _check_dispatch(dispatch: Dispatch, *, gated: bool) -> None:
    """The dispatch, checked again before anything is sent (the runner checks it first); a
    gated act's risk is checked by its key (`ActPort._take_key`)."""
    action = dispatch.action
    verb = action.verb
    if verb in NOT_IN_STEP:
        raise _Refused(ErrorCode.GATE_BLOCKED, "not_in_step")
    if dispatch.risk not in STEP_RISKS and not gated:
        raise _Refused(ErrorCode.GATE_BLOCKED, "commit_not_in_step")
    if (dispatch.text is not None and verb != "type") or (
        action.option is not None and verb != "choose"
    ):
        raise _Refused(ErrorCode.GATE_BLOCKED, "shape")
    if verb == "type" and dispatch.text is None:  # the runner always resolves it (RT-36)
        raise _Refused(ErrorCode.INVALID_TEXT, "text_missing")
    if verb == "focus" and dispatch.role not in FIELD_ROLES:
        raise _Refused(ErrorCode.GATE_BLOCKED, "focus_needs_field")
    if verb == "press":
        if action.key not in KEY_CHORDS:
            raise _Refused(ErrorCode.GATE_BLOCKED, "key_not_allowed")
        if action.key == "Backspace" and not dispatch.own_text:
            raise _Refused(ErrorCode.GATE_BLOCKED, "not_own_text")


def _before_send(verb: str, stop: PortInterrupted | WindowCovered) -> ActionResult:
    """[V2.141] SA-13: a gated act stopped before any activating input: not delivered, with
    the stop's closed detail (the runner ends the task as the stop would have)."""
    if isinstance(stop, WindowCovered):
        return _not_sent(verb, ErrorCode.ELEMENT_NOT_ACTIONABLE, COVERED_BEFORE_SEND)
    return _not_sent(verb, ErrorCode.GATE_BLOCKED, INTERRUPTED_BEFORE_SEND)


def error_before_send(verb: str, exc: Exception, code: ErrorCode | None) -> ActionResult:
    """[V2.158] (7) AG-12: a gated act's error before any executor call: not delivered (the
    record is released), its class and taxonomy code kept for the count."""
    evidence = {"detail": ERROR_BEFORE_SEND, "error": type(exc).__name__}
    if code is not None:
        evidence["code"] = code.value
    return ActionResult(
        verb, Delivery.NOT_DELIVERED, code=ErrorCode.VERIFY_FAILED, evidence=evidence
    )


def _check_secure(element: Element, snapshot: Snapshot, live: bool | None) -> None:
    """AP-08, AP-09: keys never go to a field listed secure, whose flag was not read at listing,
    or that reads secure (or unread) live now."""
    if element.secure or live is True:
        raise _Refused(ErrorCode.GATE_BLOCKED, "secure_field")
    if element.id in snapshot.unread_secure or live is None:
        raise _Refused(ErrorCode.GATE_BLOCKED, "secure_unread")


def _one_toggle(result: ActionResult) -> ActionResult:
    """[V2.52] (a): a check or uncheck whose first Toggle went and returned (its one step
    succeeded) and whose second never went. Settled on the guard's re-read: verified. Refused
    by the guard, stopped by v1 as `unchanged`, or a read after the first Toggle that failed
    (v1's uncertain, phase read-back): delivered, unverified, `second_toggle_refused`. Anything
    else is v1's result as it is."""
    one = [s.outcome for s in result.steps] == ["succeeded"]
    detail = result.evidence.get("detail")
    unread = (
        result.delivery is Delivery.DELIVERY_UNCERTAIN
        and result.evidence.get("phase") == "readback"
        and detail is None
    )
    if not one:
        return result
    if detail == SETTLED:
        evidence = {"toggles": 1, "detail": SETTLED}
        return ActionResult(
            result.verb, Delivery.DELIVERED_VERIFIED, steps=result.steps, evidence=evidence
        )
    if detail in {SECOND_REFUSED, "unchanged"} or unread:
        return ActionResult(
            result.verb,
            Delivery.DELIVERED_UNVERIFIED,
            steps=result.steps,
            code=result.code or ErrorCode.VERIFY_FAILED,  # v1's own code, kept
            evidence={"toggles": 1, "detail": SECOND_REFUSED},
        )
    return result


def _nothing_tried(result: ActionResult, detail: str) -> bool:
    """v1 refused with nothing tried, for `detail`."""
    refused = result.delivery is Delivery.NOT_DELIVERED and not result.steps
    return refused and result.evidence.get("detail") == detail


def _no_invoke(result: ActionResult) -> bool:
    """v1's fallback condition (AP-04): refused with nothing tried, for no InvokePattern."""
    return _nothing_tried(result, NO_INVOKE)


def _equal(read: ValueFact | None, wanted: ValueFact) -> bool | None:
    return None if read is None else read == wanted
