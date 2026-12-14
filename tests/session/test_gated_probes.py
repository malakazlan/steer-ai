"""[V2.240] (1), (3), (5), (6), G1b wiring, on the helper's side.

- The probe ledger takes a per-probe hook subset (default both, unchanged).
- The gated act port's proof before the executor is pointer-only (`probe_now(hooks="mouse")`).
- From the opening of an ask until the gated act's dispatch has returned, the periodic probe
  (`maintain`) sends its POINTER half only; outside that window it is unchanged.
- A key-up that was SENT with no valid record by the deadline latches the monitor as lost.
- RELIED ON: the helper processes hook events in the order it receives them, so a published record
  of the key-up means every earlier event's counts were published first."""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from steerai.session.helper_core import HelperCore
from steerai.session.helper_monitor import HelperMonitor
from steerai.session.hook_classifier import HOOKS, LLKHF_INJECTED, LLKHF_UP
from steerai.session.hook_layout import HISTOGRAMS, STATUS_WORDS, Words, unpack_bracket_input
from steerai.session.probe_ledger import ProbeLedger
from tests.session.test_helper_monitor import (
    DEADLINE_S,
    FREQ,
    PID,
    FakeHelper,
    FakeSession,
    honest_ack,
)

TARGET_WIN = 0x0001_0A2C
CONSOLE_WIN = 0x0002_0B3E
OWNERS = {TARGET_WIN: 4321, CONSOLE_WIN: 999}


class Reads:
    def __init__(self, front: int | None = CONSOLE_WIN) -> None:
        self.front = front

    def foreground(self) -> int | None:
        return self.front

    def window_at(self, x: int, y: int) -> int | None:
        del x, y
        return CONSOLE_WIN

    def top_window_at(self, x: int, y: int) -> int | None:
        del x, y
        return CONSOLE_WIN

    def root_owner(self, window: int) -> int | None:
        return window

    def process_of(self, window: int) -> int | None:
        return OWNERS.get(window)


@dataclass
class Rig:
    helper: FakeHelper = field(default_factory=FakeHelper)
    t: list[float] = field(default_factory=lambda: [100.0])
    sent: list[tuple[str, int]] = field(default_factory=list)
    """Every probe half sent, in order: (`both`, `pointer` or `key`, its tag)."""

    def monitor(self, *, pointer: bool = True) -> HelperMonitor:
        def nap(seconds: float) -> None:
            self.t[0] += seconds
            honest_ack(self)  # type: ignore[arg-type]  # only `.helper` is read

        m = HelperMonitor(
            self.helper,
            session=FakeSession(),
            clock=lambda: self.t[0],
            qpc=lambda: int(self.t[0] * FREQ),
            freq=FREQ,
            deadline_s=DEADLINE_S,
            probe=lambda tag: self.sent.append(("both", tag)),
            terminate_self=lambda: None,
            start_thread=False,
            reads=Reads(),
            nap=nap,
            pointer_probe=(lambda tag: self.sent.append(("pointer", tag))) if pointer else None,
            key_probe=lambda tag: self.sent.append(("key", tag)),
        )
        self.beat()
        return m

    def beat(self) -> None:
        s = self.helper.status_w
        s.set("heartbeat_qpc", int(self.t[0] * FREQ))
        s.set("heartbeat_count", s.get("heartbeat_count") + 1)

    def answer(self, *hooks: str) -> None:
        s = self.helper.status_w
        tag = self.sent[-1][1]
        for hook in hooks:
            s.set(f"last_own_qpc_{hook}", int(self.t[0] * FREQ))
            s.set(f"proof_qpc_{hook}", int(self.t[0] * FREQ))
            s.set(f"proof_{hook}", tag)

    def quiet(self, seconds: float) -> None:
        self.t[0] += seconds
        self.beat()


# ---- the ledger's per-probe hook subset -------------------------------------------------------


class _Counts:
    def __init__(self, proofs: dict[str, int], at: float) -> None:
        self.proofs = proofs
        self.at = at

    def proof(self, hook: str) -> int:
        return self.proofs.get(hook, 0)

    def proof_at(self, hook: str) -> float:
        del hook
        return self.at

    def last_own(self, hook: str) -> float:
        del hook
        return self.at

    def last_steer(self) -> float:
        return self.at


@pytest.mark.parametrize(
    ("hooks", "needed"), [("both", HOOKS), ("mouse", ("mouse",)), ("keyboard", ("keyboard",))]
)
def test_the_ledger_judges_a_probe_over_the_hooks_it_was_sent_to(
    hooks: str, needed: tuple[str, ...]
) -> None:
    ledger = ProbeLedger(per_hook=True, deadline_s=1.0)
    tag = ledger.probe_sent(now=10.0, begin=lambda: 77, hooks=hooks)  # type: ignore[arg-type]
    assert ledger.probe_seen(counts=_Counts(dict.fromkeys(needed, tag), 10.1))
    assert ledger.lost_hooks(now=20.0, counts=_Counts(dict.fromkeys(needed, tag), 10.1)) == ()
    missing = _Counts({}, 10.1)
    assert ledger.lost_hooks(now=20.0, counts=missing) == needed


def test_the_ledgers_default_is_both_hooks() -> None:
    ledger = ProbeLedger(per_hook=True, deadline_s=1.0)
    tag = ledger.probe_sent(now=10.0, begin=lambda: 77)
    assert not ledger.probe_seen(counts=_Counts({"mouse": tag}, 10.1))


# ---- the pointer-only proof before a gated executor call ---------------------------------------


def test_the_pointer_only_probe_sends_the_pointer_half_and_needs_only_the_mouse_hook() -> None:
    rig = Rig()
    m = rig.monitor()
    m.probe_now(hooks="mouse")
    assert [kind for kind, _ in rig.sent] == ["pointer"]
    rig.answer("mouse")
    assert m.probe_seen()
    rig.quiet(2 * DEADLINE_S)
    assert m.lost_hooks() == ()


def test_a_pointer_only_probe_with_no_pointer_sender_fails_closed() -> None:
    rig = Rig()
    m = rig.monitor(pointer=False)
    m.probe_now(hooks="mouse")
    assert rig.sent == []
    assert not m.healthy()


def test_a_plain_probe_is_unchanged() -> None:
    rig = Rig()
    m = rig.monitor()
    m.probe_now()
    assert [kind for kind, _ in rig.sent] == ["both"]


# ---- G-5: the periodic probe during a gated act -----------------------------------------------


def _due(rig: Rig, m: HelperMonitor) -> list[str]:
    """Let the hooks go quiet past the probe period, run `maintain`, return what it sent."""
    before = len(rig.sent)
    rig.quiet(1.5)
    m.maintain()
    kinds = [kind for kind, _ in rig.sent[before:]]
    if kinds:
        rig.answer("mouse", "keyboard") if kinds == ["both"] else rig.answer("mouse")
    return kinds


def test_the_periodic_probe_sends_its_pointer_half_only_from_the_ask_to_the_dispatch() -> None:
    rig = Rig()
    m = rig.monitor()
    assert _due(rig, m) == ["both"], "outside a gated act: unchanged"
    m.mark_ask_open(TARGET_WIN)
    assert _due(rig, m) == ["pointer"], "the ask is open"
    m.mark_ask_closed()
    assert _due(rig, m) == ["pointer"], "after the yes, before the dispatch"
    m.end_gated_act()
    assert _due(rig, m) == ["both"], "the dispatch returned: unchanged again"


def test_a_failed_open_leaves_the_periodic_probe_unchanged() -> None:
    rig = Rig()
    m = rig.monitor()
    rig.helper.status_w.set("bracket_input", 0)
    with pytest.raises(Exception):  # noqa: B017, PT011 - the typed open refusal, pinned elsewhere
        m.mark_ask_open(0)
    assert _due(rig, m) == ["both"]


def test_end_gated_act_with_none_open_does_nothing() -> None:
    rig = Rig()
    m = rig.monitor()
    m.end_gated_act()
    assert _due(rig, m) == ["both"]


# ---- G-3 (i): a key-up sent with no valid record latches the monitor -------------------------


def test_a_sent_key_up_with_no_record_latches_the_monitor_as_lost() -> None:
    rig = Rig()
    m = rig.monitor()
    m.mark_ask_open(TARGET_WIN)
    m.mark_ask_closed()
    rig.beat()
    assert m.prove_keyboard_after_yes() == "unproven"
    assert [kind for kind, _ in rig.sent] == ["key"]
    assert not m.healthy()
    rig.beat()
    assert not m.healthy(), "latched: never healthy again"


@pytest.mark.parametrize("front", [TARGET_WIN, None])
def test_a_key_up_never_sent_latches_nothing(front: int | None) -> None:
    rig = Rig()
    m = rig.monitor()
    m.mark_ask_open(TARGET_WIN)
    m.mark_ask_closed()
    m._reads = Reads(front)  # the foreground at the proof
    assert m.prove_keyboard_after_yes() in {"target_in_front", "foreground_unread"}
    assert m.healthy()


# ---- relied on: the helper processes hook events in order -------------------------------------


class _Ordered(Words):
    """The helper's status words, every write recorded in order."""

    writes: list[str]

    def set(self, name: str, value: int) -> None:
        self.writes.append(name)
        super().set(name, value)


def test_the_helper_publishes_every_earlier_events_counts_before_the_key_ups_record() -> None:
    """[V2.240] (1): the input read after the proof relies on this. The core handles events one at
    a time in arrival order, and the proof word is written last for its event; so when Steer reads
    the key-up's record, the person's earlier key (input after the answer) is already in
    `last_user` and `bracket_input`."""
    helper = FakeHelper()
    status = _Ordered(memoryview(helper.status_buf), STATUS_WORDS, HISTOGRAMS)
    status.writes = []
    rig = Rig(helper=helper)
    m = rig.monitor()
    core = HelperCore(config=helper.config, status=status, freq=FREQ, started_qpc=1_000, pid=PID,
                      reads=Reads())  # fmt: skip
    rig_cores = [core]

    def beat_with_core() -> None:
        rig_cores[0].loop(qpc=int(rig.t[0] * FREQ), unbiased_100ns=0)

    m._ack_nap = lambda _s: beat_with_core()
    m.mark_ask_open(TARGET_WIN)
    m.mark_ask_closed()
    beat_with_core()
    m._key_probe = None
    status.writes.clear()
    at = int(rig.t[0] * FREQ)
    core.keyboard(flags=0, extra=0, vk=0x41, event_ms=at, entry_ms=at, entry_qpc=at + 1)
    tag = helper.config.get("probe_tag") or 0x55
    helper.config.set("probe_tag", tag)
    core.keyboard(flags=LLKHF_UP | LLKHF_INJECTED, extra=tag, vk=0x0E, event_ms=at, entry_ms=at,
                  entry_qpc=at + 2)  # fmt: skip
    proof = status.writes.index("proof_keyboard")
    assert status.writes.index("last_user") < proof
    assert status.writes.index("bracket_input") < proof
    assert unpack_bracket_input(helper.status_w.get("bracket_input"))[1] != 0
