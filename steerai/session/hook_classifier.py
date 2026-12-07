"""What each low-level hook event means ([V2.60] hook helper, packet rev 2b §4): the pure half of
the takeover monitor that runs where the hooks run.

Moved out of `monitor.py` unchanged so the hook helper process can load it without loading any
input-sending code (S6; a test pins the import closure). It keeps O(1) counters, the last own
event per hook and one `last_user` instant: never a key code, a position beyond the dead-band
reference, or anything that grows with the input (K11, K15). The key code is compared with the
probe key and nothing else, except by the answer bracket below.

Rules (edge cases TK-01..49, probe `hook-latency-2026-11-04`):
- Only Steer's own `dwExtraInfo` tag exempts an event: the run's tag (v1: exactly; v2: on an
  injected event), or a probe's own 32-bit tag ([V2.81]; v2, injected, probe-shaped). Any other
  keyboard, button or wheel event is the person's, injected bit or not; an injected bare mouse
  move is counted but is never a takeover.
- Real mouse moves pass a dead band around the last cursor position any move set, so a nudged
  desk is not a takeover; wheel and button events always count.
- Input while an ask is open is the person's answer, not a takeover.
- Input carrying v1's constant tag in a run with its own tag is another Steer ([V2.58] (2)).

The answer bracket ([V2.181] (2), [V2.90] (3), [V2.187] AC-04): a v2-only mode (`answer_bracket`)
for the step 4 ask, bound to the target window's handle. While it is open a key while the target
is the foreground window, a click or wheel whose root window under the pointer is the target, an
injected key, or an event whose window the edge could not read is a takeover; a bare move and
any other input is the answer. After the close one key-up per key held down at the close belongs
to the bracket; anything else is input. Takeover input counts from the open. The window arrives
as data on the event (`window`), read at the edge only while a bracket is open
(`WindowReads`); the classifier reads nothing itself. To keep the pairing it holds the virtual
keys down in the answer, at most every key, emptied as each is released and at the next open:
the one place a key code is kept, never published.
"""

from __future__ import annotations

import secrets
from collections import deque
from collections.abc import Callable, Iterable
from typing import Final, Literal, Protocol

LLKHF_INJECTED: Final = 0x10
LLKHF_UP: Final = 0x80
"""KBDLLHOOKSTRUCT flags: the transition state, set for a key-up (Microsoft Learn)."""
LLMHF_INJECTED: Final = 0x01
WM_MOUSEMOVE: Final = 0x0200
WM_LBUTTONDOWN: Final = 0x0201
WM_MOUSEWHEEL: Final = 0x020A
DEAD_BAND_PX: Final = 4
"""Physical pixels; unmeasured across DPI settings (TK-42)."""
V1_TAG: Final = 0x5354_4545
"""v1's constant input tag (`win_input.STEER_EXTRA_INFO`, pinned equal by a test): kept here so
the helper need not import the input side to recognise it."""

TAKEOVER: Final = "takeover"
OTHER_STEER_INPUT: Final = "other_steer_input"
"""[V2.58] (2): the latest foreign input carried v1's constant tag in a run with its own tag:
another Steer, not a person at the keys."""
TAKEOVER_TOKENS: Final = frozenset({TAKEOVER, OTHER_STEER_INPUT})
"""The closed tokens of a stop for someone else's input: a person, or another Steer."""
ASK_BRACKET_FAILED: Final = "ask_bracket_failed"
"""[V2.190] (3): the closed message of the `GATE_BLOCKED` `SteerError` either monitor raises
when it cannot open or close an answer bracket (refused, a bad handle, a helper not reachable),
so the gate can end the pass stopped and clean, never on a bare exception."""
InputKind = Literal["takeover", "other_steer_input"]
"""`TAKEOVER_TOKENS` as a type: the class of input since the answer bracket opened."""
VK_LIMIT: Final = 256
"""Virtual-key codes are one byte (Microsoft Learn, Virtual-Key Codes); the bracket holds no
other code, so an out-of-range key-up after the close is input (fail closed)."""
MAX_HANDLE: Final = (1 << 64) - 1
"""A window handle fits one 8-byte word (the helper's `ask_target`)."""


class WindowReads(Protocol):
    """The edge's two reads for the answer bracket, made in the hook callback only while a bracket
    is open. None means unread, which the bracket treats as the target (fail closed). What a
    low-level hook callback may read and what it costs is to verify at the ask-bracket probe
    ([V2.181] (2), (5)); nothing here relies on it yet."""

    def foreground(self) -> int | None:
        """The foreground window's handle, for a key event."""
        ...

    def root_at(self, x: int, y: int) -> int | None:
        """The root window under a screen point, for a click or wheel event."""
        ...


def bracket_window(
    reads: WindowReads | None, *, message: int | None, pt: tuple[int, int] = (0, 0)
) -> int | None:
    """The `window` an event carries into an open bracket: for a key (`message` None) the
    foreground window, for a click or wheel the root window under `pt`; a bare move and a
    missing reader read nothing (None)."""
    if reads is None or message == WM_MOUSEMOVE:
        return None
    if message is None:
        return reads.foreground()
    return reads.root_at(*pt)


MAX_TAG: Final = 0xFFFF_FFFF
"""[V2.81]: every tag (the run's and each probe's) is a nonzero 32-bit value, and the high half of
`dwExtraInfo` never carries meaning: the mouse hook was measured to deliver only the low 32 bits
(probe #495)."""
RETIRED_KEPT: Final = 16
"""How many retired probe tags the classifier remembers (own and stale, never the person's)."""
RECENT_DRAWN: Final = 64
"""How many drawn probe tags `ProbeTags` refuses to draw again (more than `RETIRED_KEPT`, so a
retired tag is always among them)."""
MAX_REDRAWS: Final = 1000
"""`ProbeTags.draw` gives up after this many refused draws (a broken random source)."""
PEN_TOUCH_MASK: Final = 0xFFFF_FF00
PEN_TOUCH_SIGNATURE: Final = 0xFF51_5700
"""Windows marks pen and touch input in `dwExtraInfo` (MI_WP_SIGNATURE, Microsoft Learn,
Mouse Input Notifications): no tag of ours is in that range, so no pen event can be one."""


def _pen_or_touch(tag: int) -> bool:
    return tag & PEN_TOUCH_MASK == PEN_TOUCH_SIGNATURE


class ProbeTags:
    """[V2.81] #492: each probe's tag, a fresh random 32-bit value (not derived from anything),
    redrawn when it is zero, the run's tag, v1's tag, in the pen and touch range or a recent
    probe's. Kept in the monitor's memory, one scheme for both hooks. Not thread-safe by itself:
    the ledger calls `draw` under its lock."""

    def __init__(self, run_tag: int, *, rand32: Callable[[], int] | None = None) -> None:
        if not 0 < run_tag <= MAX_TAG:
            raise ValueError("a run tag is a nonzero 32-bit value")
        if _pen_or_touch(run_tag):
            raise ValueError("a run tag is never in the pen and touch signature range")
        self._run_tag = run_tag
        self._rand32 = rand32 if rand32 is not None else lambda: secrets.randbits(32)
        self._recent: deque[int] = deque(maxlen=RECENT_DRAWN)

    def draw(self) -> int:
        for _ in range(MAX_REDRAWS):
            tag = self._rand32()
            if (
                0 < tag <= MAX_TAG
                and tag not in (self._run_tag, V1_TAG)
                and not _pen_or_touch(tag)
                and tag not in self._recent
            ):
                self._recent.append(tag)
                return tag
        raise RuntimeError("no probe tag could be drawn")

    def retired(self) -> tuple[int, ...]:
        """The tags drawn before the latest one, newest first, at most `RETIRED_KEPT`: the ring
        the helper's classifier treats as own and stale."""
        older = list(self._recent)[:-1]
        return tuple(reversed(older))[:RETIRED_KEPT]


HOOKS: Final = ("keyboard", "mouse")
UNASSIGNED_VKS: Final = frozenset({0x0E, 0x0F, *range(0x97, 0xA0), 0xE8})
"""Microsoft Learn, Virtual-Key Codes (Winuser.h): 0x0E-0F, 0x97-9F and 0xE8 are Unassigned; the
keyboard probe is one of them."""


class Classifier:
    """The hook events' meaning: fed by the hook callbacks, read by the probe ledger and the
    loop. `extra_info` is the tag of this process's own input (v1's constant, or a v2 run's own,
    [V2.57]); `probe_vk` is the keyboard probe's key."""

    def __init__(  # noqa: PLR0913 - keyword-only knobs; v1 passes none of the v2 ones
        self,
        *,
        started_at: float,
        extra_info: int,
        probe_vk: int,
        dead_band_px: int = DEAD_BAND_PX,
        probe_tags: bool = False,
        answer_bracket: bool = False,
    ) -> None:
        self._answer_bracket = answer_bracket
        """The v2-only answer bracket (`open_bracket`); off, everything is v1's, unchanged."""
        self._target: int | None = None
        """The open answer bracket's bound target window; None: none open."""
        self._held = 0
        """The virtual keys down in the answer, one bit per key (a scalar, at most 256 bits):
        while open, then those held at the close, each cleared by its one key-up."""
        self._opened = False
        self._since: InputKind | None = None
        """The latest takeover-class input since the last open (None: none)."""
        self._extra_info = extra_info
        self._probe_tags = probe_tags
        """[V2.81] #492: v2 (the hook monitor with `per_hook`, the helper): the outstanding
        probe's tag proves a hook. v1 keeps its exact compare, unchanged."""
        self._probe_tag = 0
        """The outstanding probe's tag (0: none), set before the probe is injected."""
        self._retired: deque[int] = deque(maxlen=RETIRED_KEPT)
        """Recently retired probe tags: own and stale, never proof and never the person's."""
        self._probe_vk = probe_vk
        self._dead_band = dead_band_px
        self._proof_at = dict.fromkeys(HOOKS, 0.0)
        """When each hook's proof arrived (the callback's `now`): an echo after the probe's
        deadline is a lost hook ([V2.59], #364)."""
        self._proof = dict.fromkeys(HOOKS, 0)
        """[V2.81] #492: per hook, the tag of the last probe event it saw (0: none). Only the
        outstanding probe's own event sets it (the keyboard's is the probe key's injected
        key-up, the mouse's an injected move); no other own event is proof. A tag, never a key
        code."""
        self._last_by = dict.fromkeys(HOOKS, started_at)
        """Each hook's last own event (LW-01)."""
        self._last_steer = started_at
        self._last_user: float | None = None
        self._last_kind = TAKEOVER
        self._reference: tuple[int, int] | None = None
        self._counts: dict[str, int] = {}
        self._ask_depth = 0
        self._kill = False
        self._errors = 0
        self._loop_failed = False

    # ---- what the hook thread feeds -------------------------------------------------------------

    def on_keyboard(
        self, *, flags: int, extra: int, now: float, vk: int = 0, window: int | None = None
    ) -> None:
        """`window`: the foreground window, read at the edge only while an answer bracket is
        open (`bracket_window`); None is unread."""
        probe = vk == self._probe_vk and bool(flags & LLKHF_UP)
        proof = self._own(extra, probe_shaped=probe, injected=bool(flags & LLKHF_INJECTED))
        if proof is not None:
            self._steer(now, "keyboard", proof=proof)
            return
        if extra == V1_TAG:
            self._other_steer(now)
            return
        injected = bool(flags & LLKHF_INJECTED)
        if self._answer_bracket:
            self._bracket_key(now, vk=vk, up=bool(flags & LLKHF_UP), injected=injected,
                              window=window)  # fmt: skip
            return
        self._person(now, injected=injected)

    def on_mouse(  # noqa: PLR0913 - the event's fields, keyword-only
        self,
        *,
        message: int,
        flags: int,
        extra: int,
        pt: tuple[int, int],
        now: float,
        window: int | None = None,
    ) -> None:
        """`window`: for a click or wheel, the root window under `pt`, read at the edge only
        while an answer bracket is open (`bracket_window`); None is unread."""
        x, y = pt
        proof = self._own(
            extra, probe_shaped=message == WM_MOUSEMOVE, injected=bool(flags & LLMHF_INJECTED)
        )
        if proof is not None:
            self._steer(now, "mouse", proof=proof)
            if message == WM_MOUSEMOVE:
                self._reference = (x, y)
            return
        if extra == V1_TAG:
            self._other_steer(now)
            return
        injected = bool(flags & LLMHF_INJECTED)
        if message != WM_MOUSEMOVE:
            target = self._target
            self._person(
                now, injected=injected, aimed=target is not None and window in {None, target}
            )
            return
        moved = self._reference is None or (
            abs(x - self._reference[0]) > self._dead_band
            or abs(y - self._reference[1]) > self._dead_band
        )
        if injected:
            self._reference = (x, y)
            self._count("injected_other")
            return
        if moved:
            # the reference moves only with a counted move, so a slow drift still adds up
            self._reference = (x, y)
            self._person(now, injected=False)
        else:
            self._count("user")

    def on_hotkey(self) -> None:
        self._kill = True

    def on_callback_error(self) -> None:
        self._errors += 1
        self._count("callback_errors")

    def on_loop_error(self) -> None:
        self._loop_failed = True

    def set_probe_tag(self, tag: int) -> None:
        """[V2.81]: the next probe's tag, before it is injected; the one before it retires."""
        old = self._probe_tag
        if old and old != tag:
            self._retired.append(old)
        self._probe_tag = tag

    def sync_probe(self, tag: int, retired: Iterable[int]) -> None:
        """[V2.81], the helper: the parent's published tag and its retired ring (written first),
        so a tag the helper never saw as outstanding is still own and stale."""
        self._probe_tag = tag
        self._retired = deque((t for t in retired if t and t != tag), maxlen=RETIRED_KEPT)

    def mark_ask_open(self) -> None:
        self._ask_depth += 1

    def mark_ask_closed(self) -> None:
        self._ask_depth = max(0, self._ask_depth - 1)

    def sync_ask_depth(self, depth: int) -> None:
        """The hook helper: Steer's `ask_depth` word, read directly before each event (K7)."""
        self._ask_depth = max(0, depth)

    def open_bracket(self, target: int) -> None:
        """[V2.181] (2): the answer bracket for one ask, bound to the target window's handle. One
        at a time ([V2.187] (3)): a second open is refused (ValueError) and changes nothing. The
        keys held at an earlier close and the input since an earlier open are forgotten."""
        if not self._answer_bracket:
            raise ValueError("the answer bracket is the v2 mode's; v1 brackets by depth")
        if not 0 < target <= MAX_HANDLE:
            raise ValueError("an answer bracket is bound to a window handle")
        if self._target is not None:
            raise ValueError("an answer bracket is already open")
        self._held = 0
        self._since = None
        self._opened = True
        self._target = target  # last: the hook thread reads it once per event

    def close_bracket(self) -> None:
        """The ask is over. The keys still down stay held, one key-up each. A close with no
        bracket open does nothing, as v1's stray close."""
        self._target = None

    def bracket_open(self) -> bool:
        """Whether an answer bracket is open: the edge reads the event's window only then."""
        return self._target is not None

    # ---- what the ledger and the loop read ------------------------------------------------------

    def proof(self, hook: str) -> int:
        return self._proof[hook]

    def proof_at(self, hook: str) -> float:
        return self._proof_at[hook]

    def last_own(self, hook: str) -> float:
        return self._last_by[hook]

    def last_steer(self) -> float:
        return self._last_steer

    def last_user(self) -> float | None:
        """The last instant the person (or another Steer) acted; None until the first."""
        return self._last_user

    def last_kind(self) -> str:
        return self._last_kind

    def input_since_open(self) -> InputKind | None:
        """[V2.181] (2), [V2.90] (3): the latest takeover-class input since the answer bracket
        last opened (in the bracket by its rule, after the close all but one key-up per key held
        at the close); None when there was none, or no bracket was ever opened."""
        return self._since

    def counts(self) -> dict[str, int]:
        return dict(self._counts)

    def kill_requested(self) -> bool:
        return self._kill

    def errors(self) -> int:
        return self._errors

    def loop_failed(self) -> bool:
        return self._loop_failed

    # ---- internals -----------------------------------------------------------------------------

    def _own(self, extra: int, *, probe_shaped: bool, injected: bool) -> int | None:
        """[V2.81] #492: None when the event is not Steer's own; else the tag it proves its hook
        with (0: it proves nothing). Every own class is an injected event. Order: the outstanding
        probe's tag on a probe-shaped event is the probe, the only proof; the run's tag is an own
        action; a recently retired probe's tag on a probe-shaped event is own and stale.
        Anything else, a probe tag on another shape included, is foreign: a person's. v1
        compares the run's tag only, as it always did."""
        if not self._probe_tags:
            return 0 if extra == self._extra_info else None
        if not injected:
            return None  # every own class is injected input; anything else is a person's
        if extra == self._probe_tag and self._probe_tag:
            return extra if probe_shaped else None
        if extra == self._extra_info:
            return 0
        if extra in self._retired:
            return 0 if probe_shaped else None
        return None

    def _steer(self, now: float, hook: str, *, proof: int) -> None:
        self._last_steer = now
        self._last_by[hook] = now
        if proof:
            if self._proof[hook] != proof:  # a probe's second echo keeps the first one's time
                self._proof_at[hook] = now
            self._proof[hook] = proof
        self._count("steer")

    def _bracket_key(
        self, now: float, *, vk: int, up: bool, injected: bool, window: int | None
    ) -> None:
        """The v2 mode's key: inside an open bracket a key into another window is the answer and
        its key is tracked; after the close the first key-up of each held key is the answer's."""
        target = self._target
        if target is not None:
            aimed = injected or window in {None, target}
            if not aimed and 0 <= vk < VK_LIMIT:  # another code is never held: fail closed
                self._held = self._held & ~(1 << vk) if up else self._held | 1 << vk
            self._person(now, injected=injected, aimed=aimed)
            return
        if up and not injected and 0 <= vk < VK_LIMIT and self._held >> vk & 1:
            self._held &= ~(1 << vk)
            self._count("answer")
            return
        self._person(now, injected=injected)

    def _person(self, now: float, *, injected: bool, aimed: bool = False) -> None:
        """`aimed`: in an open answer bracket, the event went to the target (or is injected, or
        unread): a takeover, not the answer."""
        if self._target is not None:
            if not aimed:
                self._count("answer")
                return
        elif self._ask_depth > 0:
            self._count("answer")
            return
        self._count("injected_other" if injected else "user")
        self._last_user = now
        self._last_kind = TAKEOVER
        if self._opened:
            self._since = TAKEOVER

    def _other_steer(self, now: float) -> None:
        """[V2.58] (2): another Steer's input (v1's constant, in a run with its own tag). It
        stops this one as a person's would, counted apart."""
        self._count("other_steer")
        self._last_user = now
        self._last_kind = OTHER_STEER_INPUT
        if self._opened:
            self._since = OTHER_STEER_INPUT

    def _count(self, kind: str) -> None:
        self._counts[kind] = self._counts.get(kind, 0) + 1
