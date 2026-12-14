"""The guards the act port puts around v1's executors (adapter slice 6, packet rev 3.9).

v1's executors are reused unchanged; these wrappers are what slice 7 injects into them:
- `InputGuard` wraps v1's `InputPort` (the physical executor's Win32 side). Every call that sends
  input (a cursor move, a click, each typed burst, each chord, a foreground acquire with its key
  nudge) reads the switch first and is refused once it reports (AP-01). Keyboard input goes only
  while the act port has armed it, only to the exact RuntimeIds armed (never "any descendant",
  AP-10), and only when the focused element's live IsPassword reads False (AP-08); both come from
  ONE read of the focused element per burst, so the focus cannot move between them. The
  double-click wait is the guard's own, kill-aware (AP-02).
- `ToggleGuard` wraps v1's UIA bindings so the TogglePattern v1 gets sends a second Toggle in one
  actuation only when the state re-read just before it still shows the third state v1 saw
  ([V2.52] (a), which corrects [V2.51] (4)).
- `GuardDesk` is what the act port reads before physical input: v1's tap refusal and the live
  keyboard focus, both fail closed.

A refusal is v1's `RefusalError`, so v1's own `classify` records it by phase: a refusal before
v1 marked its call sent (a move, a foreground acquire) is `not_delivered`; one after it (inside
`Call.send`: the click; every typing burst, the first included, since v1 marks the typing sent
before its loop) is `delivery_uncertain`, though nothing more went out. Slice 7 also passes the
switch as v1's own `blocker`, which `Call.send` reads before marking anything sent.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from typing import Any, Final

from steerai.action.execution import UIA_TOGGLE_PATTERN, RefusalError, UiaBindings
from steerai.action.keyboard import GateApproval
from steerai.action.physical import InputPort, tap_refusal
from steerai.errors import ErrorCode, SteerError
from steerai.loop2.decision import Key
from steerai.loop2.loop import PortInterrupted
from steerai.loop2.world_ports import kill_sleep
from steerai.orchestrator.loop import IDLE_S
from steerai.world.elements import Box

KEY_CHORDS: Final[Mapping[Key, str]] = {
    "Enter": "enter",
    "Escape": "escape",
    "Tab": "tab",
    "Up": "up",
    "Down": "down",
    "Left": "left",
    "Right": "right",
    "PageUp": "pageup",
    "PageDown": "pagedown",
    "Home": "home",
    "End": "end",
    "Space": "space",
    "Backspace": "backspace",
}
"""AP-12: each `Key` to one of v1's named keys, no modifier; a test locks it to the Literal."""
REREAD_AFTER_S: Final = 0.015625
"""[V2.60] HH-09: one tick of the world clock (`time.monotonic()`, GetTickCount64 at 15.625 ms,
meas 2026-11-15). A send that comes a tick or more after the last idle read that passed re-reads
it first; the gap itself is measured on the gap clock (QPC), never on the world clock."""
MAX_REREADS: Final = 3
"""Rev 2 §5.3: a re-read that itself comes too late (the thread lost the CPU) is re-read, at most
this many times; then the send is refused."""
TOGGLE_STATES: Final = frozenset({0, 1, 2})
"""UIA ToggleState (UIAutomationCore.h): Off 0, On 1, Indeterminate 2."""
TOGGLE_LIMIT: Final = 2
"""[V2.52] (a): a tri-state control reaches any state from any other in at most two Toggles."""
SECOND_REFUSED: Final = "second_toggle_refused"
SETTLED: Final = "settled_on_reread"
SECOND_UNCERTAIN: Final = "second_toggle_uncertain"
"""The second Toggle raised: it may have landed. v1 records it uncertain and it stays so."""


class InputGuard:
    """v1's `InputPort`, with the switch read before every input-sending call (AP-01)."""

    def __init__(  # noqa: PLR0913 - every collaborator is injected so the guard runs pure in tests
        self,
        inner: InputPort,
        *,
        interrupted: Callable[[], str | None],
        focused: Callable[[], tuple[tuple[int, ...], bool | None]],
        clock: Callable[[], float],
        last_input: Callable[[], float],
        takeover_token: Callable[[], str],
        pause: Callable[[float], None] = time.sleep,
        gap_clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        self._inner = inner
        self._gap_clock = gap_clock
        """#383 blocker 3: the re-read's gap, on QPC (`perf_counter` is QueryPerformanceCounter
        on CPython 3.12 Windows, meas `time.get_clock_info`), not the 15.625 ms world clock."""
        self._interrupted = interrupted
        self._focused = focused
        """ONE read of the focused element (slice 7): its RuntimeId and its live IsPassword
        (True a password, None unread)."""
        self._clock = clock
        self._pause = pause
        self._armed: frozenset[tuple[int, ...]] | None = None
        self._last_input = last_input
        """[V2.57] LW-05: the person's last input on the same clock (the monitor's), or None."""
        self._takeover_token = takeover_token
        """[V2.58] (2): who made it, `takeover` or `other_steer_input` (the monitor's)."""
        self._act_started = 0.0
        self._last_click: float | None = None
        self._idle_read_at: float | None = None
        """HH-09: on the gap clock, when the idle rule last passed: the act port's check
        (`idle_checked`) or the guard's own re-read. None: never, so the next send re-reads."""
        self._gate: Callable[[float], bool] | None = None
        """C3, [V2.180] Q4: inside a gated act (`gated`), whether the person's last input came at
        or after the gate's last check (`GateKeys.input_after_check`); None: ungated."""

    # ---- the act port's arming -----------------------------------------------------------------

    def armed(self, focus: frozenset[tuple[int, ...]]) -> AbstractContextManager[None]:
        """Keyboard input is allowed only inside this block, to these RuntimeIds."""
        return self._arm(focus)

    @contextmanager
    def _arm(self, focus: frozenset[tuple[int, ...]]) -> Iterator[None]:
        self._armed = focus
        self._act_started = self._clock()
        try:
            yield
        finally:
            self._armed = None

    def gated(self, after: Callable[[float], bool]) -> AbstractContextManager[None]:
        """C3, [V2.163], [V2.180] Q4: inside this block (one R2 or R3 act at step 4) every send
        judges input since the gate's last check (`after`), never the rolling `IDLE_S` window."""
        return self._gated(after)

    @contextmanager
    def _gated(self, after: Callable[[float], bool]) -> Iterator[None]:
        self._gate = after
        try:
            yield
        finally:
            self._gate = None

    # ---- the checks ------------------------------------------------------------------------------

    def _switch(self) -> None:
        token = self._interrupted()
        if token is not None:
            raise RefusalError(ErrorCode.GATE_BLOCKED, token)

    def idle_checked(self) -> None:
        """#383 blocker 2: the act port's idle check just passed; the re-read is timed from
        here."""
        self._idle_read_at = self._gap_clock()

    def _fresh_idle(self) -> None:
        """[V2.60] HH-09, before every send, armed or not (#383 blocker 1): a send a tick or
        more after the last idle read that passed (or with none, or with the gap clock gone
        backwards) re-reads the idle rule; the person's input within `IDLE_S` refuses it, and so
        does an idle rule that cannot be read (HM-15). A re-read that is itself late is re-read,
        `MAX_REREADS` times at most. The residual is the bytecodes between this read and the
        call (measured as M7)."""
        for _ in range(MAX_REREADS):
            stamp = self._idle_read_at
            if stamp is not None and 0 <= self._gap_clock() - stamp < REREAD_AFTER_S:
                return
            read_at = self._gap_clock()  # a read is only as fresh as its start
            try:
                last = self._last_input()
            except Exception as exc:  # HM-15: an unread idle rule refuses, never raises
                raise RefusalError(ErrorCode.GATE_BLOCKED, "idle_unread") from exc
            if self._clock() - last < IDLE_S:
                raise RefusalError(ErrorCode.GATE_PENDING_USER, self._takeover_token())
            self._idle_read_at = read_at
        raise RefusalError(ErrorCode.GATE_PENDING_USER, self._takeover_token())

    def _since_check(self) -> None:
        """Before every send: ungated (step 3, and R0/R1 at step 4) the unchanged rolling rule
        (`_fresh_idle`); gated, any input at or after the gate's last check refuses, and so does
        a last input that cannot be read (deterministic: no window, no re-read timing)."""
        after = self._gate
        if after is None:
            self._fresh_idle()
            return
        try:
            last = self._last_input()
        except Exception as exc:  # HM-15: an unread rule refuses, never raises
            raise RefusalError(ErrorCode.GATE_BLOCKED, "idle_unread") from exc
        if after(last):
            raise RefusalError(ErrorCode.GATE_PENDING_USER, self._takeover_token())

    def _keyboard(self) -> None:
        self._switch()
        self._since_check()
        if self._armed is None:
            raise RefusalError(ErrorCode.GATE_BLOCKED, "not_armed")
        if self._last_input() > self._act_started:
            # [V2.57] LW-05: the person took the keyboard or mouse during this act
            raise RefusalError(ErrorCode.GATE_PENDING_USER, self._takeover_token())
        focus, secure = self._focused()
        if focus not in self._armed:
            raise RefusalError(ErrorCode.FOCUS_LOST, "focus_moved")
        if secure is None:
            raise RefusalError(ErrorCode.GATE_BLOCKED, "secure_unread")
        if secure:
            raise RefusalError(ErrorCode.GATE_BLOCKED, "secure_field")

    # ---- the sending calls -----------------------------------------------------------------------

    def acquire_foreground(self, hwnd: int) -> str:
        """[V2.62]: Steer never raises the bound window mid-task. The task start brought it in
        front (`LiveWorld`); here a window still in front is `already`, and one that is not is
        refused as v1's own acquire refuses (an OSError: v1's `foreground_refused`), with
        nothing sent."""
        self._switch()
        self._since_check()
        if self._inner.foreground_hwnd() != hwnd:
            raise OSError("not_in_front")
        return "already"

    def move_cursor(self, x: int, y: int) -> None:
        self._switch()
        self._since_check()
        self._inner.move_cursor(x, y)

    def click_at(self, x: int, y: int) -> None:
        self._switch()
        self._since_check()
        self._inner.click_at(x, y)
        self._last_click = self._clock()

    def type_text(self, text: str) -> None:
        self._keyboard()
        self._inner.type_text(text)

    def press(self, chord: str, approval: GateApproval | None = None) -> None:
        self._keyboard()
        self._inner.press(chord, approval)

    def double_click_time_s(self) -> float:
        """AP-02: v1 sleeps out the double-click time before a click near the last one, with
        `time.sleep`. The guard waits it out first, from its own last click, in kill-aware steps
        (whatever the distance: never less safe than v1), and answers 0.0, so v1's own remainder
        is never positive and it never sleeps. v1 reads this only for that wait."""
        if self._last_click is not None:
            left = self._inner.double_click_time_s() - (self._clock() - self._last_click)
            try:
                kill_sleep(left, interrupted=self._interrupted, pause=self._pause)
            except PortInterrupted as stop:
                raise RefusalError(ErrorCode.GATE_BLOCKED, stop.token) from stop
        return 0.0

    # ---- the reads, passed through -------------------------------------------------------------

    def dpi_aware(self) -> bool:
        return self._inner.dpi_aware()

    def input_desktop_name(self) -> str:
        return self._inner.input_desktop_name()

    def accessibility_filters_active(self) -> bool:
        return self._inner.accessibility_filters_active()

    def own_pid(self) -> int:
        return self._inner.own_pid()

    def is_hung(self, hwnd: int) -> bool:
        return self._inner.is_hung(hwnd)

    def integrity_level(self, pid: int) -> int | None:
        return self._inner.integrity_level(pid)

    def caller_integrity_level(self) -> int:
        return self._inner.caller_integrity_level()

    def window_rect(self, hwnd: int) -> Box:
        return self._inner.window_rect(hwnd)

    def screen_rect(self) -> Box:
        return self._inner.screen_rect()

    def root_hwnd_at(self, x: int, y: int) -> int:
        return self._inner.root_hwnd_at(x, y)

    def runtime_id_at(self, x: int, y: int) -> tuple[int, ...]:
        return self._inner.runtime_id_at(x, y)

    def physical_modifiers_down(self) -> list[str]:
        return self._inner.physical_modifiers_down()

    def physical_buttons_down(self) -> list[str]:
        return self._inner.physical_buttons_down()

    def foreground_hwnd(self) -> int:
        return self._inner.foreground_hwnd()

    def foreground_process(self, hwnd: int) -> str:
        return self._inner.foreground_process(hwnd)

    def window_pid(self, hwnd: int) -> int:
        return self._inner.window_pid(hwnd)

    def in_menu_mode(self, hwnd: int) -> bool:
        return self._inner.in_menu_mode(hwnd)

    def focused_runtime_id(self) -> tuple[int, ...]:
        return self._inner.focused_runtime_id()

    def double_click_size_px(self) -> int:
        return self._inner.double_click_size_px()

    def cursor_pos(self) -> tuple[int, int]:
        return self._inner.cursor_pos()


class GuardDesk:
    """`act_port.Desk` over the guard: what the act port reads before physical input."""

    def __init__(
        self,
        guard: InputGuard,
        *,
        last_input: Callable[[], float],
        takeover_token: Callable[[], str],
        prove: Callable[[], None],
        prove_pointer: Callable[[], None] | None = None,
    ) -> None:
        self._guard = guard
        self._prove = prove
        self._prove_pointer = prove_pointer
        """[V2.240] (6): the gated act's pointer-only proof; None refuses every gated act
        (`monitor_lost`, fail closed)."""
        """[V2.57] LW-01: a fresh probe both hooks must see (raises `PortInterrupted`)."""
        self._last_input = last_input
        """The person's last input, on the act port's clock (slice 7: the session monitor)."""
        self._takeover_token = takeover_token

    def tap_refusal(self) -> str | None:
        """v1's `tap_refusal`; a check that cannot be read refuses (`tap_unreadable`)."""
        try:
            return tap_refusal(self._guard)
        except (OSError, SteerError):
            return "tap_unreadable"

    def last_input(self) -> float:
        return self._last_input()

    def prove_hooks(self) -> None:
        self._prove()

    def prove_pointer(self) -> None:
        if self._prove_pointer is None:
            raise PortInterrupted("monitor_lost")
        self._prove_pointer()

    def takeover_token(self) -> str:
        """[V2.58] (2): `takeover` or `other_steer_input`, as the monitor saw the last input."""
        return self._takeover_token()

    def focused(self) -> tuple[int, ...] | None:
        """The live keyboard focus's RuntimeId; None when unread or empty."""
        try:
            focus = self._guard.focused_runtime_id()
        except (OSError, SteerError):
            return None
        return focus or None  # an empty RuntimeId is unread, as `focus_state` reads it

    def root_at(self, x: int, y: int) -> int:
        """[V2.62]: the root window under a screen point (v1's `root_hwnd_at`); 0 when unread,
        which is never the bound window."""
        try:
            return self._guard.root_hwnd_at(x, y)
        except (OSError, SteerError):
            return 0

    def armed(self, focus: frozenset[tuple[int, ...]]) -> AbstractContextManager[None]:
        return self._guard.armed(focus)

    def idle_checked(self) -> None:
        """#383 blocker 2: the act port's idle check passed; the guard times its re-read from
        here."""
        self._guard.idle_checked()

    def gated(self, after: Callable[[float], bool]) -> AbstractContextManager[None]:
        """C3: the guard judges input since the gate's last check for this block."""
        return self._guard.gated(after)


class ToggleGuard(UiaBindings):
    """v1's UIA bindings with the TogglePattern wrapped ([V2.52] (a))."""

    __slots__ = ()

    def pattern(self, handle: Any, pattern_id: int, name: str) -> Any:  # Any: COM objects
        raw = super().pattern(handle, pattern_id, name)
        return _OneSubstitution(raw) if pattern_id == UIA_TOGGLE_PATTERN else raw


class _OneSubstitution:
    """One actuation's TogglePattern, [V2.52] (a): v1's rule plus a fresh read. v1 sends a second
    Toggle only when its poll after the first settled on a third state (neither the initial one
    nor the wanted one). Just before that second Toggle the state is read again:
    - still that third state: the second Toggle goes (two is the hard limit);
    - the other tri-state value (the wanted one, arrived late): no second Toggle, a success
      (`settled_on_reread`; a second would move it off);
    - the initial state again, any other value, or unread: no second Toggle
      (`second_toggle_refused`).
    v1 reads `CurrentToggleState` and calls `Toggle` only."""

    def __init__(self, raw: Any) -> None:  # Any: a COM pattern object
        self._raw = raw
        self._toggles = 0
        self._initial: int | None = None
        self._polled: int | None = None

    @property
    def CurrentToggleState(self) -> Any:  # noqa: N802 - COM naming; Any: the COM value
        value = self._raw.CurrentToggleState
        if self._toggles == 0 and self._initial is None:
            self._initial = int(value)
        elif self._toggles == 1:
            self._polled = int(value)
        return value

    def Toggle(self) -> None:  # noqa: N802 - COM naming
        if self._toggles >= TOGGLE_LIMIT:
            raise RefusalError(ErrorCode.VERIFY_FAILED, "toggle_limit")
        if self._toggles == 0:
            self._raw.Toggle()
            self._toggles = 1
            return
        self._second()
        try:
            self._raw.Toggle()
        except Exception as exc:  # it may have landed: never "refused", never retried
            raise RefusalError(ErrorCode.VERIFY_FAILED, SECOND_UNCERTAIN) from exc
        self._toggles = 2

    def _second(self) -> None:
        """Raise unless the fresh read still shows the third state v1's poll settled on."""
        try:
            now = int(self._raw.CurrentToggleState)
        except (OSError, SteerError, ValueError, TypeError) as exc:  # unread: never a second
            raise RefusalError(ErrorCode.VERIFY_FAILED, SECOND_REFUSED) from exc
        third, initial = self._polled, self._initial
        if third is not None and now == third and now != initial:
            return
        if third is not None and now in TOGGLE_STATES - {third, initial}:
            raise RefusalError(ErrorCode.VERIFY_FAILED, SETTLED)
        raise RefusalError(ErrorCode.VERIFY_FAILED, SECOND_REFUSED)
