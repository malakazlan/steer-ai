"""[V2.225], [V2.222] (1) and (5), G1b: the keyboard hook-alive rule over the helper's words.

The keyboard hook counts as alive only if the helper records a tagged key-up stamped AFTER the
probe was sent, with the one-tick margin, within the deadline; a missing or late record is not
alive; an event recorded before the send never counts; a page is never part of the judgement.
The tagged key-up is sent only while the foreground is not the target. Both sides stamp with
QueryPerformanceCounter, so the margin is one counter tick (`QPC_TICK`). Plus the margin on the
other helper-against-port comparisons: the probe ledger's late echo and the stale heartbeat."""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from steerai.session import helper_monitor
from steerai.session.helper_monitor import (
    CLOCK_RESOLUTION_S,
    HOOK_ALIVE_DEADLINE_S,
    HelperMonitor,
    hook_record_counts,
)
from steerai.session.helper_reader import QPC_TICK, ReaderState, last_user_seconds, read_status
from steerai.session.hook_layout import pack_last_user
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
TARGET = 4321
CONSOLE = 999
OWNERS = {TARGET_WIN: TARGET, CONSOLE_WIN: CONSOLE}
SENT = 1_000_000_000
"""A send's QPC stamp in the pure rule's tests."""
DEADLINE = int(DEADLINE_S * FREQ)


class Reads:
    def __init__(self, front: int | None = CONSOLE_WIN) -> None:
        self.front = front

    def foreground(self) -> int | None:
        return self.front

    def window_at(self, x: int, y: int) -> int | None:
        del x, y
        return None

    def top_window_at(self, x: int, y: int) -> int | None:
        del x, y
        return None

    def root_owner(self, window: int) -> int | None:
        return window

    def process_of(self, window: int) -> int | None:
        return OWNERS.get(window)


@dataclass
class KeyRig:
    """A monitor whose bracket was opened on the target and closed (the yes came), with a key-up
    sender that plays the helper: it records the tag and stamps the proof `lag` counts after the
    send, or never (`lag` None)."""

    helper: FakeHelper = field(default_factory=FakeHelper)
    t: list[int] = field(default_factory=lambda: [100 * FREQ])
    sent: list[tuple[int, int]] = field(default_factory=list)
    """(tag, QPC at the send) of every key-up sent."""
    lag: int | None = 50_000
    stamp: int | None = None
    """A fixed proof stamp (overrides `lag`): a record placed exactly where a test wants it."""
    tag_override: int | None = None
    other_probes: list[int] = field(default_factory=list)

    def key_up(self, tag: int) -> None:
        now = self.t[0]
        self.sent.append((tag, now))
        if self.lag is None and self.stamp is None:
            return
        s = self.helper.status_w
        s.set("proof_keyboard", tag if self.tag_override is None else self.tag_override)
        s.set("proof_qpc_keyboard", self.stamp if self.stamp is not None else now + (self.lag or 0))

    def monitor(self, reads: Reads | None = None, *, key_probe: bool = True) -> HelperMonitor:
        def nap(seconds: float) -> None:
            self.t[0] += round(seconds * FREQ)
            honest_ack(_Shim(self.helper))  # type: ignore[arg-type]  # only `.helper` is read

        m = HelperMonitor(
            self.helper,
            session=FakeSession(),
            clock=lambda: self.t[0] / FREQ,
            qpc=lambda: self.t[0],
            freq=FREQ,
            deadline_s=DEADLINE_S,
            probe=self.other_probes.append,
            terminate_self=lambda: None,
            start_thread=False,
            reads=Reads() if reads is None else reads,
            nap=nap,
            key_probe=self.key_up if key_probe else None,
        )
        self.heartbeat()
        return m

    def heartbeat(self) -> None:
        s = self.helper.status_w
        s.set("heartbeat_qpc", self.t[0])
        s.set("heartbeat_count", s.get("heartbeat_count") + 1)


@dataclass
class _Shim:
    helper: FakeHelper


def _after_yes(rig: KeyRig, reads: Reads | None = None, **kw: bool) -> HelperMonitor:
    m = rig.monitor(reads, **kw)
    m.mark_ask_open(TARGET_WIN)
    m.mark_ask_closed()
    rig.heartbeat()
    return m


# ---- the pure rule ---------------------------------------------------------------------------


def test_the_tick_is_one_counter_tick() -> None:
    assert QPC_TICK == 1


@pytest.mark.parametrize(
    ("stamp", "counts"),
    [
        (SENT - 7, False),
        (SENT, False),
        (SENT + QPC_TICK, False),
        (SENT + QPC_TICK + 1, True),
        (SENT + DEADLINE - QPC_TICK, True),
        (SENT + DEADLINE - QPC_TICK + 1, False),
        (SENT + DEADLINE, False),
    ],
    ids=[
        "before_the_send",
        "at_the_send",
        "inside_the_margin_after",
        "one_tick_beyond_the_margin",
        "inside_the_deadline_by_the_margin",
        "inside_the_margin_before_the_deadline",
        "at_the_deadline",
    ],
)
def test_a_record_counts_only_after_the_send_and_before_the_deadline_by_a_tick(
    stamp: int, counts: bool
) -> None:
    """[V2.222] (5): inside the margin a record counts as before the send, or as late: the
    direction that fails closed for a proof."""
    assert hook_record_counts(sent_qpc=SENT, record_qpc=stamp, deadline_qpc=DEADLINE) is counts


# ---- the after-yes proof ---------------------------------------------------------------------


def test_a_prompt_record_after_the_send_proves_the_keyboard_hook() -> None:
    rig = KeyRig()
    m = _after_yes(rig)
    assert m.prove_keyboard_after_yes() == "alive"
    (tag, _at) = rig.sent[0]
    assert rig.helper.config.get("probe_tag") == tag, "the tag is published before the send"
    assert rig.other_probes == [], "the key-up alone: no pointer probe"


def test_the_key_up_is_sent_only_after_its_tag_is_published_and_its_send_stamped() -> None:
    rig = KeyRig()
    m = _after_yes(rig)
    published: list[int] = []
    real = rig.key_up

    def key_up(tag: int) -> None:
        published.append(rig.helper.config.get("probe_tag"))
        real(tag)

    m._key_probe = key_up  # the same seam the constructor fills
    assert m.prove_keyboard_after_yes() == "alive"
    assert published == [rig.sent[0][0]]


def test_the_target_in_front_sends_nothing() -> None:
    """[V2.222] (1): never sent with the target in front (a key-up reached a page 28 of 40)."""
    rig = KeyRig()
    m = _after_yes(rig, Reads(front=TARGET_WIN))
    before = rig.helper.config.get("probe_tag")
    assert m.prove_keyboard_after_yes() == "target_in_front"
    assert rig.sent == []
    assert rig.helper.config.get("probe_tag") == before


@pytest.mark.parametrize("front", [None, 0x0009_9999])
def test_an_unread_foreground_sends_nothing(front: int | None) -> None:
    rig = KeyRig()
    m = _after_yes(rig, Reads(front=front))
    assert m.prove_keyboard_after_yes() == "foreground_unread"
    assert rig.sent == []


def test_no_bracket_ever_bound_no_sender_or_a_closed_monitor_sends_nothing() -> None:
    rig = KeyRig()
    assert rig.monitor().prove_keyboard_after_yes() == "not_sent"
    rig = KeyRig()
    assert _after_yes(rig, key_probe=False).prove_keyboard_after_yes() == "not_sent"
    rig = KeyRig()
    m = _after_yes(rig)
    m.close()
    assert m.prove_keyboard_after_yes() == "not_sent"
    assert rig.sent == []


def test_a_failed_send_proves_nothing() -> None:
    rig = KeyRig()
    m = _after_yes(rig)

    def fails(tag: int) -> None:
        raise OSError(5, "UIPI")

    m._key_probe = fails
    assert m.prove_keyboard_after_yes() == "not_sent"


def test_a_missing_record_is_unproven_after_the_deadline_and_not_before() -> None:
    rig = KeyRig(lag=None)
    m = _after_yes(rig)
    assert m.prove_keyboard_after_yes() == "unproven"
    (_tag, at) = rig.sent[0]
    assert rig.t[0] - at > DEADLINE, "it waited the whole deadline out"
    assert rig.t[0] - at <= DEADLINE + round(helper_monitor.ACK_POLL_S * FREQ) + 1


@pytest.mark.parametrize(
    ("lag", "result"),
    [
        (QPC_TICK, "unproven"),
        (QPC_TICK + 1, "alive"),
        (DEADLINE - QPC_TICK, "alive"),
        (DEADLINE - QPC_TICK + 1, "unproven"),
    ],
)
def test_the_margin_at_exactly_one_tick_and_one_tick_beyond(lag: int, result: str) -> None:
    rig = KeyRig(lag=lag)
    assert _after_yes(rig).prove_keyboard_after_yes() == result


def test_a_record_stamped_before_the_send_never_counts() -> None:
    """A tagged key-up recorded before the send (a forger who read the published tag): the helper
    keeps the first echo's time, so the real echo cannot rescue it."""
    rig = KeyRig()
    m = _after_yes(rig)
    rig.stamp = rig.t[0] - 10
    assert m.prove_keyboard_after_yes() == "unproven"
    rig.heartbeat()
    assert not m.healthy(), "[V2.240] (3) (i): sent, no valid record: latched as lost"


def test_a_record_of_another_tag_is_no_proof() -> None:
    rig = KeyRig(tag_override=0x0BAD_0001)
    assert _after_yes(rig).prove_keyboard_after_yes() == "unproven"


def test_the_deadline_is_the_session_constant_once_set(monkeypatch: pytest.MonkeyPatch) -> None:
    assert HOOK_ALIVE_DEADLINE_S is None, "pre-session: the monitor's derived probe deadline"
    monkeypatch.setattr(helper_monitor, "HOOK_ALIVE_DEADLINE_S", 0.2)
    rig = KeyRig(lag=int(0.3 * FREQ))
    assert _after_yes(rig).prove_keyboard_after_yes() == "unproven"
    rig = KeyRig(lag=int(0.1 * FREQ))
    assert _after_yes(rig).prove_keyboard_after_yes() == "alive"


def test_a_keyboard_only_proof_never_reads_the_mouse_hook_as_lost() -> None:
    """The ledger judges a probe over the hooks it was sent to: the key-up alone never reaches the
    mouse hook, which is not lost for it."""
    rig = KeyRig()
    m = _after_yes(rig)
    assert m.prove_keyboard_after_yes() == "alive"
    rig.t[0] += 2 * DEADLINE
    rig.heartbeat()
    m.watch_once()
    assert m.probe_seen()
    assert m.lost_hooks() == ()
    assert m.healthy()


# ---- the margin on the other helper-against-port comparisons --------------------------------


class _Counts:
    def __init__(self, tag: int, at: float) -> None:
        self.tag = tag
        self.at = at

    def proof(self, hook: str) -> int:
        del hook
        return self.tag

    def proof_at(self, hook: str) -> float:
        del hook
        return self.at

    def last_own(self, hook: str) -> float:
        del hook
        return self.at

    def last_steer(self) -> float:
        return self.at


@pytest.mark.parametrize(("offset", "seen"), [(-2, True), (0, False), (1, False)])
def test_the_ledgers_late_echo_takes_the_margin(offset: int, seen: bool) -> None:
    """[V2.222] (5): a helper echo stamped at the deadline (on time without the margin) is late;
    one stamped two ticks before it is on time."""
    tick = QPC_TICK / FREQ
    ledger = ProbeLedger(per_hook=True, deadline_s=1.0, margin_s=tick)
    tag = ledger.probe_sent(now=10.0, begin=lambda: 77)
    assert ledger.probe_seen(counts=_Counts(tag, 11.0 + offset * tick)) is seen


def test_the_ledger_without_a_margin_is_unchanged() -> None:
    ledger = ProbeLedger(per_hook=True, deadline_s=1.0)
    tag = ledger.probe_sent(now=10.0, begin=lambda: 77)
    assert ledger.probe_seen(counts=_Counts(tag, 11.0))
    assert ledger.probe_sent(now=20.0, begin=lambda: 78, hooks="both") == 78


@pytest.mark.parametrize(("age", "stale"), [(-1, False), (0, True)])
def test_a_heartbeat_exactly_the_deadline_old_is_stale(age: int, stale: bool) -> None:
    """[V2.222] (5): without the margin a heartbeat exactly `deadline_s` old was not stale."""
    helper = FakeHelper()
    deadline = int(DEADLINE_S * FREQ)
    helper.status_w.set("heartbeat_qpc", 1)
    now = 1 + deadline + age * QPC_TICK
    read = read_status(helper.status, ReaderState(), qpc_now=lambda: now, freq=FREQ,
                       deadline_s=DEADLINE_S, nonce=(11, 22), pid=PID,
                       helper_exited=False)  # fmt: skip
    assert (read.fault == "stale") is stale


def test_the_persons_input_on_the_ports_clock_is_one_clock_tick_later() -> None:
    """[V2.222] (5) on the other clock: the helper's QPC stamp converted onto the port's
    `time.monotonic` (GetTickCount64, 15.625 ms here) carries one tick toward later, so input
    inside the margin counts as after the check (§5.3, already so on main; pinned)."""
    word = pack_last_user(5 * FREQ, 1)
    assert last_user_seconds(word=word, qpc_now=5 * FREQ, freq=FREQ, clock_now=50.0,
                             clock_resolution=CLOCK_RESOLUTION_S,
                             started_at=0.0) == 50.0 + CLOCK_RESOLUTION_S  # fmt: skip
    assert CLOCK_RESOLUTION_S == 0.015625
