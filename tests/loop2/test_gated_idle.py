"""4c.5d D1, C3 ([V2.163], [V2.180] Q4, X3): on the gated path the guard judges "input since the
gate's last check" (the armed key's instant) before every send, never the rolling `IDLE_S`
window; the ungated path, which step 3 runs, is unchanged.

Through the real act port, the real `GuardDesk` and the real `InputGuard` over v1's fake input
side; the physical executor stands in for v1's, calling the guard's `press` 50 ms after the act
port's last check (later than the guard's one-tick re-read bound)."""

from __future__ import annotations

import hashlib
import inspect
from typing import Any

import pytest

from steerai.action.dispositions import ActionResult, Delivery
from steerai.action.execution import RefusalError
from steerai.errors import ErrorCode
from steerai.loop2 import act_guards, act_port
from steerai.loop2.act_guards import REREAD_AFTER_S, GuardDesk, InputGuard
from steerai.loop2.act_port import ActPort
from steerai.loop2.gate_key import GateKeys
from steerai.orchestrator.loop import IDLE_S
from tests.action.test_physical import FakeInput
from tests.loop2.test_act_port import World, _dispatch, ok
from tests.loop2.test_act_port_gate import _key_of, _record
from tests.loop2.world_fakes import FIELD

CHECK = 1_000.0
"""The gate's last clean input check (the armed key's instant)."""
LATE = 0.05
"""50 ms after the act port's last check: more than one tick, so the old guard re-read."""


class Clock:
    def __init__(self) -> None:
        self.now = CHECK

    def __call__(self) -> float:
        return self.now

    def pause(self, seconds: float) -> None:
        self.now += seconds


class Pressing:
    """v1's physical executor, reduced to what C3 is about: it presses Enter through the guard
    `LATE` after the port's last check; `person_at` stamps the person's input just before."""

    def __init__(self, guard: InputGuard, clock: Clock, last: dict[str, float]) -> None:
        self.guard = guard
        self.clock = clock
        self.last = last
        self.person_at: float | None = None
        self.calls = 0

    def execute(self, action: Any, snapshot: Any) -> ActionResult:  # Any: v1's types
        del action, snapshot
        self.calls += 1
        self.clock.now += LATE
        if self.person_at is not None:
            self.last["t"] = self.person_at
        try:
            self.guard.press("enter")
        except RefusalError as refused:  # as v1's executor records a refusal before the send
            return ActionResult("press", Delivery.NOT_DELIVERED, code=refused.code,
                                evidence={"detail": refused.detail})  # fmt: skip
        return ok("press")


class _Semantic:
    def execute(self, action: Any, snapshot: Any) -> ActionResult:  # Any: v1's types
        del action, snapshot
        raise AssertionError("no semantic act here")


def _rig(*, last_input: float, gated: bool) -> tuple[ActPort, Pressing, FakeInput, Clock]:
    clock = Clock()
    last = {"t": last_input}
    inner = FakeInput()
    inner.focused = FIELD.runtime_id
    guard = InputGuard(
        inner,
        interrupted=lambda: None,
        focused=lambda: (inner.focused_runtime_id(), False),
        clock=clock,
        last_input=lambda: last["t"],
        takeover_token=lambda: "takeover",
        pause=clock.pause,
        gap_clock=clock,
    )
    desk = GuardDesk(
        guard,
        last_input=lambda: last["t"],
        takeover_token=lambda: "takeover",
        prove=lambda: None,
        prove_pointer=lambda: None,  # [V2.240] (6): a gated act proves the pointer alone
    )
    physical = Pressing(guard, clock, last)
    keys: GateKeys | None = None
    if gated:
        keys = GateKeys(_key_of)
        sent = _enter()
        keys.arm(_record(_key_of(sent.action, FIELD)), checked_at=CHECK)
    port = ActPort(
        world=World(),
        semantic=_Semantic(),
        physical=physical,  # v1's executor, reduced to its press
        desk=desk,
        interrupted=lambda: None,
        clock=clock,
        wall_left=lambda: 600.0,
        pause=clock.pause,
        keys=keys,
    )
    return port, physical, inner, clock


def _enter(risk: str = "R2") -> Any:  # Any: a Dispatch
    return _dispatch("press", FIELD, risk=risk, key="Enter")


def test_a_gated_press_ignores_input_stamped_before_the_last_check() -> None:
    """R9, C3's red-first case: the answer's key-up stamped 1 s before the gate's check. The
    rolling window (2 s) would refuse the press; input since the check finds none."""
    assert LATE > REREAD_AFTER_S
    assert 1.0 + LATE < IDLE_S
    port, physical, inner, _clock = _rig(last_input=CHECK - 1.0, gated=True)
    result = port.act(_enter())
    assert physical.calls == 1
    assert result.action.delivery is Delivery.DELIVERED_VERIFIED
    assert inner.chords == ["enter"]


def test_real_input_after_the_last_check_refuses_the_gated_press() -> None:
    """R9: the person's input after the gate's check, even before the act started, refuses."""
    port, physical, inner, _clock = _rig(last_input=CHECK - 1.0, gated=True)
    physical.person_at = CHECK + 0.01
    result = port.act(_enter())
    assert inner.chords == []
    assert result.action.code is ErrorCode.GATE_PENDING_USER


def test_input_at_the_checks_own_instant_refuses_the_gated_press() -> None:
    """`>=` (the lead's ruling on #549): a stamp at the check's instant may be after it."""
    port, physical, inner, _clock = _rig(last_input=CHECK - 1.0, gated=True)
    physical.person_at = CHECK
    port.act(_enter())
    assert inner.chords == []


def test_an_unread_last_input_refuses_the_gated_press() -> None:
    port, physical, inner, _clock = _rig(last_input=CHECK - 1.0, gated=True)
    guard = physical.guard

    def unread() -> float:
        raise OSError("monitor gone")

    guard._last_input = unread  # the guard's injected read, failing late
    result = port.act(_enter())
    assert inner.chords == []
    assert result.action.code is ErrorCode.GATE_BLOCKED
    assert result.action.evidence == {"detail": "idle_unread"}


def test_the_gate_mode_ends_with_the_gated_act() -> None:
    """An ungated act after a gated one judges the rolling window again (the R1 press with the
    same 1 s-old input waits for idle instead of being judged by the disarmed key)."""
    port, physical, inner, _clock = _rig(last_input=CHECK - 1.0, gated=True)
    port.act(_enter())
    assert physical.guard._gate is None
    assert inner.chords == ["enter"]


def test_an_ungated_press_still_judges_the_rolling_idle_window() -> None:
    """Step 3's path (no keys): the same 1 s-old input refuses a press later than a tick after
    the port's idle check, as before D1."""
    port, physical, inner, _clock = _rig(last_input=CHECK - IDLE_S, gated=False)
    physical.person_at = CHECK + 0.01  # after the port's idle check, inside the window
    result = port.act(_enter("R1"))
    assert inner.chords == []
    assert result.action.code is ErrorCode.GATE_PENDING_USER


# ---- step 3's path unchanged, byte for byte -----------------------------------------------------

MAIN_07BB00D: dict[tuple[type, str], str] = {
    (act_guards.InputGuard, "_fresh_idle"): (
        "8c1ab39a908d7baf02694bd4f50ba8a1d9040cd923ff5170912f1932a07532c7"
    ),
    (act_guards.InputGuard, "idle_checked"): (
        "b325d2f63087bb5809db75419418711fe74f2442c68c9ddecf9ce70538d0ceea"
    ),
    (act_port.ActPort, "_idle_now"): (
        "fe679396e850c745091a9437f6b81a451369a835fab7a1e5cf7cfaeadf018ae7"
    ),
    (act_port.ActPort, "_wait_for_idle"): (
        "e9143087cc82669e1954a1837ef775140c25bb85cb7ee6188fbe2560c511ccec"
    ),
    (act_port.ActPort, "_boundary"): (
        "738add903165203f38d72a40f14b4afaeb0694b287da5f3e293e19fe4fa372cf"
    ),
    (act_port.ActPort, "_input_since_check"): (
        "0da55dc7d06278a9c97e2ed3a81c4af8e97977afea85a4cc1988237b6a5b266a"
    ),
}
"""SHA-256 of each function's source on main 07bb00d: the rolling-window rule and the act
port's ungated checks that step 3 runs."""
PINNED: list[tuple[type, str]] = sorted(MAIN_07BB00D, key=lambda key: key[1])


@pytest.mark.parametrize(("owner", "name"), PINNED)
def test_the_ungated_rules_step_3_runs_are_byte_for_byte_main(owner: type, name: str) -> None:
    source = inspect.getsource(getattr(owner, name)).encode()
    assert hashlib.sha256(source).hexdigest() == MAIN_07BB00D[(owner, name)]


def test_a_step_3_act_never_enters_the_gate_mode() -> None:
    """Without keys (step 3) the guard's gate mode is never set, so every send runs the
    unchanged `_fresh_idle`."""
    port, physical, _inner, _clock = _rig(last_input=CHECK - 100.0, gated=False)
    entered: list[object] = []
    real = physical.guard.gated

    def spy(after: Any) -> Any:  # Any: the guard's own context manager
        entered.append(after)
        return real(after)

    physical.guard.gated = spy  # type: ignore[method-assign]  # a spy on the mode
    port.act(_enter("R1"))
    port.act(_enter("R2"))  # R2 at step 3: no keys, refused before any send, never gated
    assert entered == []


# ---- every send path of the guard, and the ungated acts of step 4 ----------------------------

SENDS = {
    "move_cursor": lambda g: g.move_cursor(5, 5),
    "click_at": lambda g: g.click_at(5, 5),
    "acquire_foreground": lambda g: g.acquire_foreground(16),
    "type_text": lambda g: g.type_text("abc"),
    "press": lambda g: g.press("enter"),
}


def _guard(last: float) -> tuple[InputGuard, FakeInput, Clock]:
    clock = Clock()
    inner = FakeInput()
    inner.focused = FIELD.runtime_id
    guard = InputGuard(
        inner,
        interrupted=lambda: None,
        focused=lambda: (inner.focused_runtime_id(), False),
        clock=clock,
        last_input=lambda: last,
        takeover_token=lambda: "takeover",
        pause=clock.pause,
        gap_clock=clock,
    )
    return guard, inner, clock


@pytest.mark.parametrize("name", sorted(SENDS))
def test_every_send_inside_the_gate_mode_judges_input_since_the_check(name: str) -> None:
    guard, inner, clock = _guard(CHECK - 1.0)
    inner.foreground = 16
    guard.idle_checked()
    clock.now += LATE
    with guard.armed(frozenset({FIELD.runtime_id})), guard.gated(lambda last: last >= CHECK):
        SENDS[name](guard)  # the 1 s-old input is before the check: it goes
    with (
        guard.armed(frozenset({FIELD.runtime_id})),
        guard.gated(lambda _last: True),
        pytest.raises(RefusalError) as refused,
    ):
        SENDS[name](guard)
    assert refused.value.code is ErrorCode.GATE_PENDING_USER


@pytest.mark.parametrize("name", sorted(SENDS))
def test_every_send_outside_the_gate_mode_judges_the_rolling_window(name: str) -> None:
    guard, inner, clock = _guard(CHECK - 1.0)
    inner.foreground = 16
    guard.idle_checked()
    clock.now += LATE
    with guard.armed(frozenset({FIELD.runtime_id})), pytest.raises(RefusalError) as refused:
        SENDS[name](guard)
    assert refused.value.code is ErrorCode.GATE_PENDING_USER


def test_an_r1_act_at_step_4_never_enters_the_gate_mode() -> None:
    """With the task's keys held (step 4) an act below R2 is ungated, as before D1."""
    port, physical, _inner, _clock = _rig(last_input=CHECK - 100.0, gated=True)
    entered: list[object] = []
    real = physical.guard.gated

    def spy(after: Any) -> Any:  # Any: the guard's own context manager
        entered.append(after)
        return real(after)

    physical.guard.gated = spy  # type: ignore[method-assign]  # a spy on the mode
    port.act(_enter("R1"))
    assert entered == []
