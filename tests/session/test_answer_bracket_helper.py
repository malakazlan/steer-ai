"""X13, [V2.193]: the answer bracket in helper mode. `HelperMonitor.mark_ask_open(target)`
resolves the target window to its process and writes ONE word of Steer's own (`ask_bracket`: the
count, odd while open, and the process), so the helper can never pair a count with another
bracket's target. The helper's core reads it at each loop and before each event, applies the SAME
classifier rule, reads the event's processes at its edge only while a bracket is open, and
publishes the strictest class since the open in `bracket_input`, tagged with that bracket's
count. Steer refuses a count behind or ahead of its open and any monitor that cannot vouch."""

from __future__ import annotations

from typing import Any

import pytest

from steerai.errors import ErrorCode, SteerError
from steerai.session.helper_core import HelperCore, config_error
from steerai.session.helper_reader import bracket_fault, last_user_seconds
from steerai.session.hook_classifier import (
    ASK_BRACKET_FAILED,
    BRACKET_LAG_MS,
    LLKHF_INJECTED,
    LLKHF_UP,
    LLMHF_INJECTED,
    OTHER_STEER_INPUT,
    TAKEOVER,
    V1_TAG,
    WM_LBUTTONDOWN,
    WM_MOUSEMOVE,
    WM_MOUSEWHEEL,
)
from steerai.session.hook_layout import (
    BRACKET_NONE,
    BRACKET_OTHER_STEER,
    BRACKET_TAKEOVER,
    Words,
    pack_ask_bracket,
    pack_bracket_input,
    unpack_ask_bracket,
    unpack_bracket_input,
)
from tests.session.test_helper_monitor import FREQ, PID, Rig, _rig, honest_ack

TARGET = 0x0001_0A2C
SECOND = 0x0001_0E00
"""Another application's window: bracket 2's target in the tester's M08."""
CONSOLE = 0x0002_0B3E
TARGET_PROCESS = 4321
SECOND_PROCESS = 5555
CONSOLE_PROCESS = 999
HELPER_DIALOG = 0x0001_0F00
"""A dialog owned by the target's window, created by a helper process ([V2.194])."""
HELPER_PROCESS = 8888
OWNERS = {TARGET: TARGET_PROCESS, SECOND: SECOND_PROCESS, CONSOLE: CONSOLE_PROCESS,
          HELPER_DIALOG: HELPER_PROCESS}  # fmt: skip
"""The process that created each window."""
ROOTS = {HELPER_DIALOG: TARGET}
"""Each window's root owner; a window not listed is its own."""
RUN_TAG = 0x1234_5678
ENTER = 0x0D
A_KEY = 0x41


class Reads:
    def __init__(self, *, front: int | None = CONSOLE, under: int | None = CONSOLE) -> None:
        self.front = front
        self.under = under
        self.calls: list[str] = []

    def foreground(self) -> int | None:
        self.calls.append("foreground")
        return self.front

    def window_at(self, x: int, y: int) -> int | None:
        self.calls.append(f"window_at:{x},{y}")
        return self.under

    def top_window_at(self, x: int, y: int) -> int | None:
        self.calls.append(f"top_window_at:{x},{y}")
        return self.under

    def root_owner(self, window: int) -> int | None:
        self.calls.append(f"root_owner:{window:#x}")
        return ROOTS.get(window, window)

    def process_of(self, window: int) -> int | None:
        return OWNERS.get(window)


def _pair(reads: Reads | None = None, *, steer_reads: bool = True) -> tuple[Rig, HelperCore]:
    """Steer's monitor and the helper's core over the same two sections of words; while Steer
    waits for the open's acknowledgement the core runs its loop (its heartbeat)."""
    cores: list[HelperCore] = []
    rig = _rig(reads=Reads() if steer_reads else None, ack=lambda r: _beat(r, cores[0]))
    core = HelperCore(config=rig.helper.config, status=rig.helper.status_w, freq=FREQ,
                      started_qpc=1_000, pid=PID, reads=reads)  # fmt: skip
    cores.append(core)
    return rig, core


def _beat(rig: Rig, core: HelperCore) -> None:
    """One helper loop (its heartbeat): it acknowledges an open even with no input."""
    core.loop(qpc=int(rig.t[0] * FREQ), unbiased_100ns=0)


def _key(
    core: HelperCore, vk: int, *, up: bool = False, at: int = 2_000, injected: bool = False,
    extra: int = 0, lag: int = 0,
) -> None:  # fmt: skip
    flags = (LLKHF_UP if up else 0) | (LLKHF_INJECTED if injected else 0)
    core.keyboard(flags=flags, extra=extra, vk=vk, event_ms=at, entry_ms=at + lag, entry_qpc=at)


def _mouse(
    core: HelperCore, *, message: int = WM_LBUTTONDOWN, at: int = 2_000, injected: bool = False,
    extra: int = 0,
) -> None:  # fmt: skip
    flags = LLMHF_INJECTED if injected else 0
    core.mouse(message=message, flags=flags, extra=extra, pt=(40, 60), event_ms=at, entry_ms=at,
               entry_qpc=at)  # fmt: skip


def _refused(call: Any, *args: object) -> None:
    with pytest.raises(SteerError, match=ASK_BRACKET_FAILED) as info:
        call(*args)
    assert info.value.code is ErrorCode.GATE_BLOCKED


class _SpyWords(Words):
    """Steer's config view, every write recorded in order."""

    writes: list[tuple[str, int]]

    def set(self, name: str, value: int) -> None:
        self.writes.append((name, value))
        super().set(name, value)


def _spied(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, int]]:
    writes: list[tuple[str, int]] = []
    real = type(rig.helper).config

    def config(self: object) -> Words:
        words = real.fget(self)  # type: ignore[attr-defined]  # a property's getter
        spy = _SpyWords(memoryview(rig.helper.config_buf), words.names())
        spy.writes = writes
        return spy

    monkeypatch.setattr(type(rig.helper), "config", property(config))
    return writes


# ---- Steer's side: one word, the pair atomic -----------------------------------------------------


def test_the_open_writes_the_count_and_the_process_in_one_word(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#566 tester item 6, M12: the pair is one store, so no order of stores exists to get wrong."""
    rig = _rig(reads=Reads())
    writes = _spied(rig, monkeypatch)
    rig.monitor.mark_ask_open(TARGET)
    assert writes == [("ask_bracket", pack_ask_bracket(1, TARGET_PROCESS))]
    rig.monitor.mark_ask_closed()
    assert writes[1:] == [("ask_bracket", pack_ask_bracket(2, TARGET_PROCESS))]
    rig.monitor.mark_ask_open(SECOND)
    assert writes[2:] == [("ask_bracket", pack_ask_bracket(3, SECOND_PROCESS))]


def test_the_word_packs_and_unpacks() -> None:
    for count, process in ((1, 4), (2, 0xFFFF_FFFF), (0xFFFF_FFFF, 1)):
        assert unpack_ask_bracket(pack_ask_bracket(count, process)) == (count, process)
    with pytest.raises(ValueError, match="32 bits"):
        pack_ask_bracket(1 << 32, 1)
    with pytest.raises(ValueError, match="32-bit"):
        pack_ask_bracket(1, 1 << 32)
    for gen in (1, 3, (1 << 61) + 1):
        for code in (BRACKET_NONE, BRACKET_TAKEOVER, BRACKET_OTHER_STEER):
            assert unpack_bracket_input(pack_bracket_input(gen, code)) == (gen, code)
    with pytest.raises(ValueError, match="class"):
        pack_bracket_input(1, 3)


def test_a_second_open_is_refused_and_a_close_without_an_open_does_nothing() -> None:
    rig = _rig(reads=Reads())
    rig.monitor.mark_ask_closed()
    assert rig.helper.config.get("ask_bracket") == 0
    rig.monitor.mark_ask_open(TARGET)
    _refused(rig.monitor.mark_ask_open, CONSOLE)
    assert unpack_ask_bracket(rig.helper.config.get("ask_bracket")) == (1, TARGET_PROCESS)


@pytest.mark.parametrize("target", [0, -5, 1 << 64, True, 1.5, 0x0009_9999])
def test_a_target_that_is_no_window_or_has_no_process_is_refused_typed(target: Any) -> None:
    """[V2.193], item 9: a bool or a float is the typed error, never a bare TypeError."""
    rig = _rig(reads=Reads())
    _refused(rig.monitor.mark_ask_open, target)
    assert rig.helper.config.get("ask_bracket") == 0
    rig.monitor.mark_ask_closed()  # [V2.190] (3): the close after a failed open is a no-op
    assert rig.helper.config.get("ask_bracket") == 0


def test_with_no_reads_no_bracket_can_open() -> None:
    rig = _rig()
    _refused(rig.monitor.mark_ask_open, TARGET)


def test_the_bracket_word_is_outside_the_config_crc() -> None:
    rig = _rig(reads=Reads())
    rig.monitor.mark_ask_open(TARGET)
    assert config_error(rig.helper.config) == 0


# ---- the helper's side: the same rule --------------------------------------------------------


def test_the_answer_keys_own_key_up_after_the_close_is_not_input() -> None:
    rig, core = _pair(Reads())
    rig.monitor.mark_ask_open(TARGET)
    _key(core, ENTER)
    rig.monitor.mark_ask_closed()
    _key(core, ENTER, up=True)
    assert rig.monitor.input_since_answer() is None
    _key(core, ENTER, up=True)
    assert rig.monitor.input_since_answer() == TAKEOVER


def test_a_key_while_the_targets_application_is_in_front_is_a_takeover() -> None:
    reads = Reads(front=TARGET)
    rig, core = _pair(reads)
    rig.monitor.mark_ask_open(TARGET)
    _key(core, A_KEY)
    reads.front = CONSOLE
    _key(core, ENTER)
    rig.monitor.mark_ask_closed()
    _key(core, ENTER, up=True)
    assert rig.monitor.input_since_answer() == TAKEOVER


def test_a_click_on_the_target_reads_the_window_under_its_point_and_is_a_takeover() -> None:
    reads = Reads(under=TARGET)
    rig, core = _pair(reads)
    rig.monitor.mark_ask_open(TARGET)
    _mouse(core, message=WM_MOUSEMOVE)
    assert reads.calls == []
    _mouse(core)
    assert reads.calls == [
        "window_at:40,60", f"root_owner:{TARGET:#x}",
        "top_window_at:40,60", f"root_owner:{TARGET:#x}",
    ]  # fmt: skip
    assert rig.monitor.input_since_answer() == TAKEOVER


def test_the_helper_and_its_monitor_normalise_to_the_root_owner() -> None:
    """[V2.194]: an owned dialog a helper process created binds the target's process at the open,
    and a key while it is in front is a key to the target application."""
    steer_reads, edge = Reads(), Reads(front=HELPER_DIALOG)
    cores: list[HelperCore] = []
    rig = _rig(reads=steer_reads, ack=lambda r: _beat(r, cores[0]))
    core = HelperCore(config=rig.helper.config, status=rig.helper.status_w, freq=FREQ,
                      started_qpc=1_000, pid=PID, reads=edge)  # fmt: skip
    cores.append(core)
    rig.monitor.mark_ask_open(HELPER_DIALOG)
    assert unpack_ask_bracket(rig.helper.config.get("ask_bracket")) == (1, TARGET_PROCESS)
    _key(core, A_KEY)
    assert edge.calls == ["foreground", f"root_owner:{HELPER_DIALOG:#x}"]
    assert rig.monitor.input_since_answer() == TAKEOVER


def test_a_wheel_with_the_target_in_front_is_a_takeover() -> None:
    """[V2.193] AB-12."""
    rig, core = _pair(Reads(front=TARGET, under=CONSOLE))
    rig.monitor.mark_ask_open(TARGET)
    _mouse(core, message=WM_MOUSEWHEEL)
    assert rig.monitor.input_since_answer() == TAKEOVER


def test_injected_and_own_tagged_input_in_the_bracket_are_takeovers() -> None:
    """[V2.193] (2), (3): the tester's R29 (an injected click elsewhere) and R30 (the run's tag
    on something that is not the probe); v1's tag is another Steer; the strictest stays."""
    rig, core = _pair(Reads())
    rig.monitor.mark_ask_open(TARGET)
    _key(core, A_KEY, injected=True, extra=V1_TAG)
    assert rig.monitor.input_since_answer() == OTHER_STEER_INPUT
    _mouse(core, injected=True)
    assert rig.monitor.input_since_answer() == TAKEOVER
    _key(core, A_KEY, injected=True, extra=V1_TAG)
    assert rig.monitor.input_since_answer() == TAKEOVER, "never relabelled"
    rig2, core2 = _pair(Reads())
    rig2.monitor.mark_ask_open(TARGET)
    _key(core2, A_KEY, injected=True, extra=RUN_TAG)
    assert rig2.monitor.input_since_answer() == TAKEOVER


def test_without_reads_a_key_in_the_bracket_is_a_takeover() -> None:
    """The helper process builds its core with no reads until 4c.5d: fail closed."""
    rig, core = _pair(None)
    rig.monitor.mark_ask_open(TARGET)
    _key(core, A_KEY)
    assert rig.monitor.input_since_answer() == TAKEOVER


def test_a_late_callback_in_the_helper_is_unread() -> None:
    rig, core = _pair(Reads())
    rig.monitor.mark_ask_open(TARGET)
    _key(core, A_KEY, lag=BRACKET_LAG_MS)
    assert rig.monitor.input_since_answer() is None
    _key(core, A_KEY, lag=BRACKET_LAG_MS + 1)
    assert rig.monitor.input_since_answer() == TAKEOVER


def test_the_helper_reads_windows_only_while_a_bracket_is_open() -> None:
    reads = Reads()
    rig, core = _pair(reads)
    _key(core, A_KEY)
    _mouse(core)
    assert reads.calls == []
    rig.monitor.mark_ask_open(TARGET)
    _key(core, A_KEY)
    rig.monitor.mark_ask_closed()
    _key(core, A_KEY)
    _mouse(core)
    assert reads.calls == ["foreground", f"root_owner:{CONSOLE:#x}"]


def test_each_new_bracket_binds_its_own_target() -> None:
    """The tester's M08: bracket 2 on another application binds that application."""
    reads = Reads()
    rig, core = _pair(reads)
    rig.monitor.mark_ask_open(TARGET)
    _key(core, A_KEY)
    rig.monitor.mark_ask_closed()
    rig.monitor.mark_ask_open(SECOND)
    reads.front = TARGET  # the first bracket's target: another application now
    _key(core, A_KEY)
    assert rig.monitor.input_since_answer() is None
    reads.front = SECOND
    _key(core, A_KEY)
    assert rig.monitor.input_since_answer() == TAKEOVER


def test_the_helper_binds_the_process_of_the_same_word_as_the_count() -> None:
    """#566 tester item 6: with two stores a later bracket could bind the PREVIOUS target; one
    word cannot pair a count with another bracket's process."""
    reads = Reads(front=SECOND)
    rig, core = _pair(reads)
    rig.monitor.mark_ask_open(TARGET)
    _beat(rig, core)
    rig.monitor.mark_ask_closed()
    rig.monitor.mark_ask_open(SECOND)  # no event between: the helper sees count 3 at once
    _key(core, A_KEY)
    assert rig.monitor.input_since_answer() == TAKEOVER


def test_a_quiet_helper_acknowledges_the_open_at_its_loop() -> None:
    rig, core = _pair(Reads())
    rig.monitor.mark_ask_open(TARGET)
    _beat(rig, core)
    assert rig.monitor.input_since_answer() is None


def test_a_whole_bracket_with_no_event_inside_is_still_seen_at_the_next_event() -> None:
    rig, core = _pair(Reads())
    rig.monitor.mark_ask_open(TARGET)
    rig.monitor.mark_ask_closed()
    _key(core, ENTER, up=True)
    assert rig.monitor.input_since_answer() == TAKEOVER


def test_a_close_and_reopen_between_two_events_is_seen_as_both() -> None:
    rig, core = _pair(Reads())
    rig.monitor.mark_ask_open(TARGET)
    _key(core, ENTER)
    rig.monitor.mark_ask_closed()
    rig.monitor.mark_ask_open(TARGET)
    _key(core, ENTER, up=True)  # inside the new bracket: the answer
    rig.monitor.mark_ask_closed()
    _key(core, ENTER, up=True)
    assert rig.monitor.input_since_answer() == TAKEOVER


def test_a_bracket_count_that_goes_down_is_a_callback_fault() -> None:
    rig, core = _pair(Reads())
    rig.monitor.mark_ask_open(TARGET)
    _key(core, ENTER)
    rig.helper.config.set("ask_bracket", 0)
    with pytest.raises(ValueError, match="went down"):
        _key(core, ENTER)


def test_an_open_count_with_no_process_is_a_callback_fault() -> None:
    rig, core = _pair(Reads())
    rig.helper.config.set("ask_bracket", pack_ask_bracket(1, 0))
    with pytest.raises(ValueError, match="process id"):
        _key(core, ENTER)


def test_without_a_bracket_the_new_status_word_stays_zero() -> None:
    rig, core = _pair(Reads())
    _key(core, A_KEY)
    _mouse(core)
    _beat(rig, core)
    assert rig.helper.status_w.get("bracket_input") == 0


# ---- Steer refuses what it cannot vouch for ----------------------------------------------------


def test_a_count_behind_or_ahead_of_the_open_is_a_fault() -> None:
    assert bracket_fault(pack_bracket_input(1, BRACKET_NONE), opened=3) == "bracket_behind"
    assert bracket_fault(pack_bracket_input(5, BRACKET_NONE), opened=3) == "bracket_ahead"
    assert bracket_fault((3 << 2) | 3, opened=3) == "bracket_class"
    assert bracket_fault(pack_bracket_input(3, BRACKET_TAKEOVER), opened=3) is None


@pytest.mark.parametrize("published", [1, 5])
def test_a_status_count_off_the_open_is_refused_and_loses_the_monitor(published: int) -> None:
    """The tester's M09: before, both read as no input with `healthy()` True."""
    rig, core = _pair(Reads())
    rig.monitor.mark_ask_open(TARGET)
    _beat(rig, core)
    rig.monitor.mark_ask_closed()
    rig.monitor.mark_ask_open(TARGET)  # count 3
    rig.helper.status_w.set("bracket_input", pack_bracket_input(published, BRACKET_NONE))
    _refused(rig.monitor.input_since_answer)
    assert not rig.monitor.healthy()


def test_no_bracket_opened_cannot_vouch() -> None:
    """The tester's R45."""
    rig, _core = _pair(Reads())
    _refused(rig.monitor.input_since_answer)


def test_a_lost_helper_refuses_the_open_and_the_read() -> None:
    rig, core = _pair(Reads())
    rig.monitor.mark_ask_open(TARGET)
    _beat(rig, core)
    rig.helper.exited = True
    _refused(rig.monitor.input_since_answer)  # before, its stale words were read
    _refused(rig.monitor.mark_ask_open, TARGET)
    rig.monitor.mark_ask_closed()


def test_words_that_cannot_be_written_are_a_typed_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rig = _rig(reads=Reads())

    def unmapped(self: object) -> object:
        raise RuntimeError("the helper is not started")

    monkeypatch.setattr(type(rig.helper), "config", property(unmapped))
    with pytest.raises(SteerError, match=ASK_BRACKET_FAILED) as info:
        rig.monitor.mark_ask_open(TARGET)
    assert isinstance(info.value.__cause__, RuntimeError)
    rig.monitor.mark_ask_closed()  # nothing was opened: no write, no raise


def test_a_close_that_cannot_be_written_reads_a_takeover_from_then(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """[V2.193] (7) AB-25: the helper may still think the bracket open."""
    rig, core = _pair(Reads())
    rig.monitor.mark_ask_open(TARGET)
    _beat(rig, core)

    def unmapped(self: object) -> object:
        raise RuntimeError("the helper is not started")

    real = type(rig.helper).config
    monkeypatch.setattr(type(rig.helper), "config", property(unmapped))
    _refused(rig.monitor.mark_ask_closed)
    rig.monitor.mark_ask_closed()  # taken as closed on Steer's side: a second close is a no-op
    monkeypatch.setattr(type(rig.helper), "config", real)
    assert rig.monitor.input_since_answer() == TAKEOVER


# ---- C4: the helper's stamps on the world's clock ------------------------------------------------


def test_the_helpers_qpc_stamp_lands_on_the_worlds_clock_by_its_age() -> None:
    """Packet invariant 10 for the helper, as a pure function: QPC and the world's clock have
    unrelated epochs; the stamp is placed at the world's now minus its age, one tick later. The
    live offset between the two clocks is the clock-domain probe's (P2)."""
    qpc_now, freq, clock_now = 7_000_000_000_000, 10_000_000, 52.5
    stamp = qpc_now - 3 * freq // 2  # 1.5 s before now on QPC
    got = last_user_seconds(word=stamp, qpc_now=qpc_now, freq=freq, clock_now=clock_now,
                            clock_resolution=0.015625, started_at=0.0)  # fmt: skip
    assert got == pytest.approx(51.0 + 0.015625)


def test_the_helper_monitor_reads_the_clock_it_was_given() -> None:
    rig, core = _pair(Reads())
    rig.at(300.0)
    _key(core, A_KEY, at=int(299.0 * FREQ))
    assert rig.monitor.last_user_input() == pytest.approx(299.0 + 0.015625)


# ---- [V2.198] Q11: the helper's acknowledgement of the open, required ------------------------


HEARTBEAT_S = 0.1
"""The rig's helper heartbeat (`heartbeat_ms` 100 in its config)."""


def test_the_open_returns_only_once_the_helper_acknowledged_it() -> None:
    naps: list[float] = []

    def ack_on_the_third(rig: Rig) -> None:
        naps.append(rig.t[0])
        if len(naps) == 3:
            honest_ack(rig)

    rig = _rig(reads=Reads(), ack=ack_on_the_third)
    rig.monitor.mark_ask_open(TARGET)
    assert len(naps) == 3
    assert unpack_bracket_input(rig.helper.status_w.get("bracket_input")) == (1, BRACKET_NONE)
    assert rig.monitor.input_since_answer() is None


def test_an_open_never_acknowledged_within_two_heartbeats_does_not_open() -> None:
    """[V2.198] Q11: without the acknowledgement the bracket does not open: the open is refused
    typed after two heartbeats (never sooner, never much later), and Steer writes the close so a
    late helper never holds the bracket open."""
    rig = _rig(reads=Reads(), ack=lambda _r: None)
    started = rig.t[0]
    _refused(rig.monitor.mark_ask_open, TARGET)
    waited = rig.t[0] - started
    assert 2 * HEARTBEAT_S <= waited < 2 * HEARTBEAT_S + 0.05
    assert unpack_ask_bracket(rig.helper.config.get("ask_bracket")) == (2, TARGET_PROCESS)
    rig.monitor.mark_ask_closed()  # nothing open: no write
    assert unpack_ask_bracket(rig.helper.config.get("ask_bracket")) == (2, TARGET_PROCESS)


def test_after_a_refused_open_the_next_open_can_be_acknowledged() -> None:
    acks: list[bool] = [False]
    rig = _rig(reads=Reads(), ack=lambda r: honest_ack(r) if acks[0] else None)
    _refused(rig.monitor.mark_ask_open, TARGET)
    acks[0] = True
    rig.monitor.mark_ask_open(TARGET)
    assert unpack_ask_bracket(rig.helper.config.get("ask_bracket")) == (3, TARGET_PROCESS)
    assert rig.monitor.input_since_answer() is None


def test_an_acknowledgement_ahead_of_the_open_loses_the_monitor() -> None:
    def ahead(rig: Rig) -> None:
        rig.helper.status_w.set("bracket_input", pack_bracket_input(7, BRACKET_NONE))

    rig = _rig(reads=Reads(), ack=ahead)
    _refused(rig.monitor.mark_ask_open, TARGET)
    assert not rig.monitor.healthy()


def test_a_refused_open_whose_close_cannot_be_written_reads_a_takeover(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The rollback's own write fails: no further open, and the read is a takeover."""
    rig = _rig(reads=Reads(), ack=lambda _r: None)
    writes: list[int] = []
    real = type(rig.helper).config

    class Once(Words):
        def set(self, name: str, value: int) -> None:
            if name == "ask_bracket" and writes:
                raise RuntimeError("unmapped")
            writes.append(value)
            super().set(name, value)

    def config(self: object) -> Words:
        words = real.fget(self)  # type: ignore[attr-defined]  # a property's getter
        return Once(memoryview(rig.helper.config_buf), words.names())

    monkeypatch.setattr(type(rig.helper), "config", property(config))
    _refused(rig.monitor.mark_ask_open, TARGET)
    _refused(rig.monitor.mark_ask_open, TARGET)
    monkeypatch.setattr(type(rig.helper), "config", real)
    assert rig.monitor.input_since_answer() == TAKEOVER


def test_the_helpers_own_loop_acknowledges_within_one_heartbeat() -> None:
    """The real core: a quiet helper's loop is the acknowledgement."""
    rig, _core = _pair(Reads())
    started = rig.t[0]
    rig.monitor.mark_ask_open(TARGET)
    assert rig.t[0] - started <= HEARTBEAT_S


def test_a_helper_lost_while_steer_waits_ends_the_wait_at_once() -> None:
    naps: list[float] = []

    def lost(rig: Rig) -> None:
        naps.append(rig.t[0])
        rig.helper.exited = True
        rig.monitor.healthy()  # the watchdog's read latches the loss

    rig = _rig(reads=Reads(), ack=lost)
    _refused(rig.monitor.mark_ask_open, TARGET)
    assert len(naps) == 1


def test_words_unreadable_while_steer_waits_refuse_the_open_typed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rig = _rig(reads=Reads(), ack=lambda _r: None)

    def unmapped(self: object) -> object:
        raise RuntimeError("the helper is not started")

    monkeypatch.setattr(type(rig.helper), "status", property(unmapped))
    _refused(rig.monitor.mark_ask_open, TARGET)


def test_an_acknowledgement_one_poll_after_the_deadline_is_refused() -> None:
    """The tester's T11: on the rig's injected clock, an acknowledgement first published one poll
    after the two-heartbeat deadline does not open the bracket."""
    from steerai.session.helper_monitor import ACK_HEARTBEATS, ACK_POLL_S  # noqa: PLC0415

    def late(rig: Rig) -> None:
        if rig.t[0] - opened_at[0] > ACK_HEARTBEATS * HEARTBEAT_S + 1.5 * ACK_POLL_S:
            honest_ack(rig)

    rig = _rig(reads=Reads(), ack=late)
    opened_at = [rig.t[0]]
    _refused(rig.monitor.mark_ask_open, TARGET)


def test_an_acknowledgement_just_inside_the_deadline_opens() -> None:
    from steerai.session.helper_monitor import ACK_HEARTBEATS, ACK_POLL_S  # noqa: PLC0415

    def in_time(rig: Rig) -> None:
        if rig.t[0] - opened_at[0] >= ACK_HEARTBEATS * HEARTBEAT_S - ACK_POLL_S:
            honest_ack(rig)

    rig = _rig(reads=Reads(), ack=in_time)
    opened_at = [rig.t[0]]
    rig.monitor.mark_ask_open(TARGET)
