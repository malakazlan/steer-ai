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

The answer bracket ([V2.181] (2) as amended by [V2.193], [V2.90] (3), [V2.187] AC-04): a v2-only
mode (`answer_bracket`) for the step 4 ask. THE TARGET IS THE APPLICATION: the bracket is bound to
the process of the target window's root owner (resolved by the monitor at the open). Every window
read is normalised to its root owner before its process is taken ([V2.194]): the target at the open,
the foreground window and the window under the pointer; a failed ancestor read is unread. While it
is open these are a takeover: a key while the foreground window's process is the target's; a click
whose window under the pointer, or the first top-level window at the point with disabled windows
included ([V2.227], [V2.230]: the second read), is the target's process's; a wheel when the
foreground or the window under the pointer is; any injected event
that is not the outstanding probe (a key, click or wheel); an event carrying this run's own tag that
is not the probe (Steer sends nothing else while an ask is open); and any event whose reads are
unread (missing, zero or negative, a read that raised, a failed ancestor read, or a callback later
than `BRACKET_LAG_MS` after the event). A bare move is never a takeover, injected or not; it and any
other input is the answer. After the close one key-up per key held down at the close belongs to the
bracket; anything else is input. Takeover input counts from the open, and once seen it is never
relabelled (the strictest class stays). The reads arrive as data on the event (`Seen`, made by
`read_seen` at the edge only while a bracket is open); the classifier reads nothing itself. To keep
the pairing it holds the virtual keys down in the answer, at most every key, emptied as each is
released and at the next open: the one place a key code is kept, never published.
"""

from __future__ import annotations

import secrets
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Final, Literal, Protocol, TypeGuard

LLKHF_INJECTED: Final = 0x10
LLKHF_UP: Final = 0x80
"""KBDLLHOOKSTRUCT flags: the transition state, set for a key-up (Microsoft Learn)."""
LLMHF_INJECTED: Final = 0x01
WM_MOUSEMOVE: Final = 0x0200
WM_LBUTTONDOWN: Final = 0x0201
WM_MOUSEWHEEL: Final = 0x020A
WM_MOUSEHWHEEL: Final = 0x020E
WHEEL_MESSAGES: Final = frozenset({WM_MOUSEWHEEL, WM_MOUSEHWHEEL})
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
"""A window handle fits one 8-byte word."""
MAX_PROCESS: Final = 0xFFFF_FFFF
"""A process id is a DWORD (Microsoft Learn, GetWindowThreadProcessId): the helper packs it with
the bracket's count into one word."""
BRACKET_LAG_MS: Final = 100
"""[V2.193] (6): an event whose callback ran more than this after the event's own time is unread
inside a bracket (the foreground was read too late to be trusted). Provisional and unmeasured:
the ask-bracket probe measures the callback lag and sets it."""
_TICK_WRAP: Final = 0xFFFF_FFFF
_TICK_HALF: Final = 0x8000_0000


class WindowReads(Protocol):
    """The edge's reads for the answer bracket ([V2.193], [V2.194]). The monitor resolves the
    target window at the open; the hook callback reads the foreground window and the window under
    the pointer only while a bracket is open. Each window is first normalised to its root owner
    (`root_owner`), and only then is its process taken (`process_of`): a window's process is the
    process that created it, and a child or owned window can be created by another process than
    its top-level window. None (or a raise, caught by `read_seen`) is unread, which the bracket
    treats as the target (fail closed). What a low-level hook callback may read, and what it
    costs, is to verify at the ask-bracket probe; the real reads come with 4c.5d."""

    def foreground(self) -> int | None:
        """The foreground window's handle."""
        ...

    def window_at(self, x: int, y: int) -> int | None:
        """The window under a screen point."""
        ...

    def top_window_at(self, x: int, y: int) -> int | None:
        """[V2.227], [V2.230]: the first top-level window at a screen point with disabled
        windows included (the second read of a click inside an open bracket)."""
        ...

    def root_owner(self, window: int) -> int | None:
        """The root owner of `window`: the ancestor walk through parents and owners
        (`GetAncestor(GA_ROOTOWNER)`, which returns NULL on failure); None or 0 is a failed read."""
        ...

    def process_of(self, window: int) -> int | None:
        """The id of the process that created `window`; asked only of a root owner."""
        ...


@dataclass(frozen=True)
class Seen:
    """What the edge read for one event inside an open bracket: the processes of the foreground
    window and of the window under the pointer (None: unread or not read for this event), the
    callback's lag after the event's own time in ms (None: unread), and for a click the process of
    the first top-level window at the point with disabled windows included ([V2.227], [V2.230];
    None: unread or not read)."""

    foreground: int | None = None
    under: int | None = None
    lag_ms: int | None = None
    top: int | None = None


def tick_lag(event_ms: int, entry_ms: int) -> int:
    """Entry tick minus event tick on the 32-bit millisecond tick, wrap-safe; an event stamped
    after its callback's entry (a skewed tick) is 0, as the latency histograms count it."""
    late = (entry_ms - event_ms) & _TICK_WRAP
    return late if late < _TICK_HALF else 0


def valid_id(value: object) -> bool:
    """[V2.193]: a read is a positive integer; None, zero, negative or another type is unread."""
    return type(value) is int and value > 0


def _handle(value: object) -> TypeGuard[int]:
    """A window handle: a positive integer that fits one 8-byte word (never a bool)."""
    return type(value) is int and 0 < value <= MAX_HANDLE


def _process(reads: WindowReads, read: Callable[[], int | None]) -> int | None:
    """One window read, normalised to its root owner, and that root owner's process ([V2.194]);
    anything that raises or is not a positive id at any step is None."""
    try:
        window = read()
        if type(window) is not int or window <= 0:
            return None
        root = reads.root_owner(window)
        if not _handle(root):  # a failed ancestor read is unread
            return None
        process = reads.process_of(root)
    except Exception:  # noqa: BLE001 - [V2.193] AB-08: a raising read is unread, never a lost event
        return None
    return process if valid_id(process) else None


def resolve_process(reads: WindowReads | None, window: object) -> int | None:
    """[V2.193], [V2.194]: the process of the target window's root owner, read once at the open;
    None when it cannot be read (no reader, not a window handle, a failed ancestor read, a raise),
    and the open is then refused."""
    if reads is None or not _handle(window):
        return None
    process = _process(reads, lambda: window)
    return process if process is not None and process <= MAX_PROCESS else None


def read_seen(
    reads: WindowReads | None, *, message: int | None, pt: tuple[int, int], lag_ms: int | None
) -> Seen | None:
    """The `Seen` an event carries into an open bracket ([V2.193], [V2.194]): for a key (`message`
    None) the process of the foreground's root owner; for a click that of the root owner of the
    window under `pt` and, the second read ([V2.227], [V2.230]), that of the root owner of the
    first top-level window at `pt` with disabled windows included; for a wheel the foreground and
    the window under `pt` (whether a wheel takes the second read is not ruled); a bare move reads
    nothing. No reader: None (every key, click and wheel is then unread). Called only while a
    bracket is open, so outside one the second read is never made (v1 never opens one)."""
    if reads is None:
        return None
    if message == WM_MOUSEMOVE:
        return Seen(lag_ms=lag_ms)
    front = message is None or message in WHEEL_MESSAGES
    under = message is not None
    click = under and not front
    return Seen(
        foreground=_process(reads, reads.foreground) if front else None,
        under=_process(reads, lambda: reads.window_at(*pt)) if under else None,
        lag_ms=lag_ms,
        top=_process(reads, lambda: reads.top_window_at(*pt)) if click else None,
    )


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
        if answer_bracket and not probe_tags:
            raise ValueError("the answer bracket needs the v2 probe tags: its probe is not own")
        self._answer_bracket = answer_bracket
        """The v2-only answer bracket (`open_bracket`); off, everything is v1's, unchanged."""
        self._target: int | None = None
        """The open answer bracket's bound target process; None: none open."""
        self._held = 0
        """The virtual keys down in the answer, one bit per key (a scalar, at most 256 bits):
        while open, then those held at the close, each cleared by its one key-up."""
        self._opened = False
        self._since: InputKind | None = None
        """The strictest takeover-class input since the last open (None: none)."""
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
        self, *, flags: int, extra: int, now: float, vk: int = 0, seen: Seen | None = None
    ) -> None:
        """`seen`: what the edge read while an answer bracket is open (`read_seen`); None is
        unread."""
        target = self._target  # [V2.193] (4): read once; the value is passed down
        probe = vk == self._probe_vk and bool(flags & LLKHF_UP)
        proof = self._own(extra, probe_shaped=probe, injected=bool(flags & LLKHF_INJECTED))
        if target is not None:
            self._bracket_key(now, target, flags=flags, extra=extra, vk=vk, proof=proof,
                              seen=seen)  # fmt: skip
            return
        if proof is not None:
            self._steer(now, "keyboard", proof=proof)
            self._own_after_close(extra)
            return
        if extra == V1_TAG:
            self._other_steer(now)
            return
        injected = bool(flags & LLKHF_INJECTED)
        if self._answer_bracket and self._held_up(vk, up=bool(flags & LLKHF_UP), injected=injected):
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
        seen: Seen | None = None,
    ) -> None:
        """`seen`: what the edge read while an answer bracket is open (`read_seen`); None is
        unread."""
        target = self._target  # [V2.193] (4): read once; the value is passed down
        x, y = pt
        proof = self._own(
            extra, probe_shaped=message == WM_MOUSEMOVE, injected=bool(flags & LLMHF_INJECTED)
        )
        if target is not None:
            self._bracket_mouse(now, target, message=message, flags=flags, extra=extra, pt=pt,
                                proof=proof, seen=seen)  # fmt: skip
            return
        if proof is not None:
            self._steer(now, "mouse", proof=proof)
            if message == WM_MOUSEMOVE:
                self._reference = (x, y)
            else:
                self._own_after_close(extra)
            return
        if extra == V1_TAG:
            self._other_steer(now)
            return
        injected = bool(flags & LLMHF_INJECTED)
        if message != WM_MOUSEMOVE:
            self._person(now, injected=injected)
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
            self._person(now, injected=False, since=False)  # [V2.210] (2): a bare move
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
        """v1's depth bracket. [V2.193] (5): refused (ValueError) in the bracket mode, so a depth
        bracket can never swallow input after an answer bracket's close."""
        if self._answer_bracket:
            raise ValueError("the bracket mode opens a bracket with its target process only")
        self._ask_depth += 1

    def mark_ask_closed(self) -> None:
        self._ask_depth = max(0, self._ask_depth - 1)

    def sync_ask_depth(self, depth: int) -> None:
        """The hook helper: Steer's `ask_depth` word, read directly before each event (K7)."""
        self._ask_depth = max(0, depth)

    def open_bracket(self, process: int) -> None:
        """[V2.193]: the answer bracket for one ask, bound to the target application's process
        id (the monitor resolves the target window to it). One at a time ([V2.187] (3)): a second
        open is refused (ValueError) and changes nothing. The keys held at an earlier close and the
        input since an earlier open are forgotten."""
        if not self._answer_bracket:
            raise ValueError("the answer bracket is the v2 mode's; v1 brackets by depth")
        if not valid_id(process) or process > MAX_PROCESS:
            raise ValueError("an answer bracket is bound to a process id")
        if self._target is not None:
            raise ValueError("an answer bracket is already open")
        self._held = 0
        self._since = None
        self._opened = True
        self._target = process  # last: the hook thread reads it once per event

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
        """[V2.193], [V2.90] (3): the strictest takeover-class input since the answer bracket last
        opened (a person's takeover is never relabelled by later input); None when there was
        none, or no bracket was ever opened (`ever_opened` tells the two apart)."""
        return self._since

    def ever_opened(self) -> bool:
        return self._opened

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

    def _bracket_key(  # noqa: PLR0913 - the event's fields and the bound target
        self,
        now: float,
        target: int,
        *,
        flags: int,
        extra: int,
        vk: int,
        proof: int | None,
        seen: Seen | None,
    ) -> None:
        """A key inside an open bracket. Into another application it is the answer and its key is
        tracked for the close; anything else of the person's or another program's is a takeover."""
        injected = bool(flags & LLKHF_INJECTED)
        if self._bracket_foreign(now, extra=extra, proof=proof, injected=injected, hook="keyboard"):
            return
        if self._aimed(target, seen, front=True, under=False):
            self._takeover(now, injected=False)
            return
        if 0 <= vk < VK_LIMIT:  # another code is never held: fail closed
            up = bool(flags & LLKHF_UP)
            self._held = self._held & ~(1 << vk) if up else self._held | 1 << vk
        self._count("answer")

    def _bracket_mouse(  # noqa: PLR0913 - the event's fields and the bound target
        self,
        now: float,
        target: int,
        *,
        message: int,
        flags: int,
        extra: int,
        pt: tuple[int, int],
        proof: int | None,
        seen: Seen | None,
    ) -> None:
        """A mouse event inside an open bracket: a bare move is never a takeover; a click whose
        either read (the window under the pointer, the first top-level window at the point) is
        the target's application, or a wheel when the pointer's or the foreground's application
        is the target's, is a takeover; so is a foreign click or wheel."""
        if message == WM_MOUSEMOVE:
            # a bare move is never a takeover, injected or tagged or not: it activates nothing
            # (#566 ruling under [V2.193]); the probe's own move still proves the hook
            self._reference = pt
            if proof is not None and (proof or extra != self._extra_info):
                self._steer(now, "mouse", proof=proof)
            else:
                self._count("answer")
            return
        injected = bool(flags & LLMHF_INJECTED)
        if self._bracket_foreign(now, extra=extra, proof=proof, injected=injected, hook="mouse"):
            return
        wheel = message in WHEEL_MESSAGES
        if self._aimed(target, seen, front=wheel, under=True, top=not wheel):
            self._takeover(now, injected=False)
            return
        self._count("answer")

    def _bracket_foreign(
        self, now: float, *, extra: int, proof: int | None, injected: bool, hook: str
    ) -> bool:
        """Inside an open bracket: the outstanding probe (and a retired probe's echo) is Steer's
        own; this run's tag on anything else is a takeover ([V2.193] (3)); v1's tag is another
        Steer; any other injected event is a takeover ([V2.193] (2)). True when it classed the
        event."""
        if proof is not None and (proof or extra != self._extra_info):
            self._steer(now, hook, proof=proof)
            return True
        if proof is None and extra == V1_TAG:
            self._other_steer(now)
            return True
        if proof is not None or injected:
            self._takeover(now, injected=True)
            return True
        return False

    def _aimed(
        self, target: int, seen: Seen | None, *, front: bool, under: bool, top: bool = False
    ) -> bool:
        """Whether ANY read the event needs is the target's process, or unread ([V2.193]: None,
        not a positive id, or a callback later than `BRACKET_LAG_MS`); `top`: a click's second
        read ([V2.227], [V2.230]: either read naming the target, or failing, is a takeover)."""
        if seen is None or seen.lag_ms is None or seen.lag_ms > BRACKET_LAG_MS:
            return True
        reads = (
            ((seen.foreground,) if front else ())
            + ((seen.under,) if under else ())
            + ((seen.top,) if top else ())
        )
        return any(not valid_id(r) or r == target for r in reads)

    def _held_up(self, vk: int, *, up: bool, injected: bool) -> bool:
        """After the close: the first key-up of each key held at the close is the answer's."""
        if up and not injected and 0 <= vk < VK_LIMIT and self._held >> vk & 1:
            self._held &= ~(1 << vk)
            self._count("answer")
            return True
        return False

    def _takeover(self, now: float, *, injected: bool) -> None:
        self._count("injected_other" if injected else "user")
        self._last_user = now
        self._last_kind = TAKEOVER
        self._since = TAKEOVER

    def _person(self, now: float, *, injected: bool, since: bool = True) -> None:
        """`since`: the event counts as input since the answer ([V2.210] (2)); a bare move is
        the person's last input (the idle rule) but never counted there."""
        if self._ask_depth > 0:
            self._count("answer")
            return
        self._count("injected_other" if injected else "user")
        self._last_user = now
        self._last_kind = TAKEOVER
        if self._opened and since:
            self._since = TAKEOVER

    def _own_after_close(self, extra: int) -> None:
        """[V2.210] (2): after an answer bracket, an event carrying this run's tag that is not a
        bare move (the caller passes no move) is counted: Steer sends nothing else between the
        close and the raise. A probe's own event carries its own tag (never the run's), so it is
        not."""
        if self._opened and extra == self._extra_info:
            self._since = TAKEOVER

    def _other_steer(self, now: float) -> None:
        """[V2.58] (2): another Steer's input (v1's constant, in a run with its own tag). It
        stops this one as a person's would, counted apart. A person's takeover since the open is
        never relabelled by it ([V2.193])."""
        self._count("other_steer")
        self._last_user = now
        self._last_kind = OTHER_STEER_INPUT
        if self._opened and self._since is None:
            self._since = OTHER_STEER_INPUT

    def _count(self, kind: str) -> None:
        self._counts[kind] = self._counts.get(kind, 0) + 1
