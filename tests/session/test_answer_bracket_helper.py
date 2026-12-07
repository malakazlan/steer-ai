"""X13, [V2.181] (2): the answer bracket in helper mode. `HelperMonitor.mark_ask_open(target)`
writes Steer's own words (`ask_target`, then `ask_bracket`, a count that is odd while a bracket is
open); the helper's core reads them directly before each event, applies the SAME classifier rule,
reads the event's window at its edge only while a bracket is open, and publishes the class of
input since the open in `bracket_input`, tagged with the bracket it belongs to."""

from __future__ import annotations

import pytest

from steerai.errors import ErrorCode, SteerError
from steerai.session.helper_core import HelperCore
from steerai.session.helper_reader import last_user_seconds
from steerai.session.hook_classifier import (
    ASK_BRACKET_FAILED,
    LLKHF_INJECTED,
    LLKHF_UP,
    OTHER_STEER_INPUT,
    TAKEOVER,
    V1_TAG,
    WM_LBUTTONDOWN,
    WM_MOUSEMOVE,
)
from steerai.session.hook_layout import (
    BRACKET_NONE,
    BRACKET_OTHER_STEER,
    BRACKET_TAKEOVER,
    pack_bracket_input,
    unpack_bracket_input,
)
from tests.session.test_helper_monitor import FREQ, PID, Rig, _rig

TARGET = 0x0001_0A2C
CONSOLE = 0x0002_0B3E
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

    def root_at(self, x: int, y: int) -> int | None:
        self.calls.append(f"root_at:{x},{y}")
        return self.under


def _pair(reads: Reads | None = None) -> tuple[Rig, HelperCore]:
    """Steer's monitor and the helper's core over the same two sections of words."""
    rig = _rig()
    core = HelperCore(config=rig.helper.config, status=rig.helper.status_w, freq=FREQ,
                      started_qpc=1_000, pid=PID, reads=reads)  # fmt: skip
    return rig, core


def _key(
    core: HelperCore, vk: int, *, up: bool = False, at: int = 2_000, injected: bool = False,
    extra: int = 0,
) -> None:  # fmt: skip
    flags = (LLKHF_UP if up else 0) | (LLKHF_INJECTED if injected else 0)
    core.keyboard(flags=flags, extra=extra, vk=vk, event_ms=at, entry_ms=at, entry_qpc=at)


def _click(core: HelperCore, *, message: int = WM_LBUTTONDOWN, at: int = 2_000) -> None:
    core.mouse(message=message, flags=0, extra=0, pt=(40, 60), event_ms=at, entry_ms=at,
               entry_qpc=at)  # fmt: skip


# ---- Steer's side: the words -------------------------------------------------------------------


def test_the_open_writes_the_target_then_an_odd_bracket_count_and_the_close_an_even_one() -> None:
    rig = _rig()
    cfg = rig.helper.config
    assert (cfg.get("ask_target"), cfg.get("ask_bracket")) == (0, 0)
    rig.monitor.mark_ask_open(TARGET)
    assert (cfg.get("ask_target"), cfg.get("ask_bracket")) == (TARGET, 1)
    rig.monitor.mark_ask_closed()
    assert cfg.get("ask_bracket") == 2
    rig.monitor.mark_ask_open(CONSOLE)
    assert (cfg.get("ask_target"), cfg.get("ask_bracket")) == (CONSOLE, 3)


def test_a_second_open_is_refused_and_a_close_without_an_open_does_nothing() -> None:
    rig = _rig()
    rig.monitor.mark_ask_closed()
    assert rig.helper.config.get("ask_bracket") == 0
    rig.monitor.mark_ask_open(TARGET)
    with pytest.raises(SteerError, match=ASK_BRACKET_FAILED) as info:
        rig.monitor.mark_ask_open(CONSOLE)
    assert info.value.code is ErrorCode.GATE_BLOCKED
    assert (rig.helper.config.get("ask_target"), rig.helper.config.get("ask_bracket")) == (
        TARGET,
        1,
    )


@pytest.mark.parametrize("target", [0, -5, 1 << 64])
def test_a_target_that_is_not_a_window_handle_is_refused(target: int) -> None:
    rig = _rig()
    with pytest.raises(SteerError, match=ASK_BRACKET_FAILED):
        rig.monitor.mark_ask_open(target)
    assert rig.helper.config.get("ask_bracket") == 0
    rig.monitor.mark_ask_closed()  # [V2.190] (3): the close after a failed open is a no-op
    assert rig.helper.config.get("ask_bracket") == 0


def test_the_bracket_words_are_outside_the_config_crc() -> None:
    """They are Steer's own words, written while the helper runs, like `ask_depth`."""
    from steerai.session.helper_core import config_error  # noqa: PLC0415 - this test only

    rig = _rig()
    rig.monitor.mark_ask_open(TARGET)
    assert config_error(rig.helper.config) == 0


def test_the_bracket_input_word_packs_its_bracket_and_its_class() -> None:
    for gen in (1, 3, (1 << 61) + 1):
        for code in (BRACKET_NONE, BRACKET_TAKEOVER, BRACKET_OTHER_STEER):
            assert unpack_bracket_input(pack_bracket_input(gen, code)) == (gen, code)
    with pytest.raises(ValueError, match="class"):
        pack_bracket_input(1, 3)


# ---- the helper's side: the same rule ----------------------------------------------------------


def test_the_answer_keys_own_key_up_after_the_close_is_not_input() -> None:
    rig, core = _pair(Reads())
    rig.monitor.mark_ask_open(TARGET)
    _key(core, ENTER)
    rig.monitor.mark_ask_closed()
    _key(core, ENTER, up=True)
    assert rig.monitor.input_since_answer() is None
    _key(core, ENTER, up=True)
    assert rig.monitor.input_since_answer() == TAKEOVER


def test_a_key_while_the_target_is_in_front_is_a_takeover_even_if_the_answer_follows() -> None:
    reads = Reads(front=TARGET)
    rig, core = _pair(reads)
    rig.monitor.mark_ask_open(TARGET)
    _key(core, A_KEY)
    reads.front = CONSOLE
    _key(core, ENTER)
    rig.monitor.mark_ask_closed()
    _key(core, ENTER, up=True)
    assert rig.monitor.input_since_answer() == TAKEOVER


def test_a_click_on_the_target_reads_the_root_under_its_point_and_is_a_takeover() -> None:
    reads = Reads(under=TARGET)
    rig, core = _pair(reads)
    rig.monitor.mark_ask_open(TARGET)
    _click(core, message=WM_MOUSEMOVE)
    assert reads.calls == []
    assert rig.monitor.input_since_answer() is None
    _click(core)
    assert reads.calls == ["root_at:40,60"]
    assert rig.monitor.input_since_answer() == TAKEOVER


def test_an_injected_key_in_the_bracket_is_a_takeover_and_v1s_tag_another_steer() -> None:
    rig, core = _pair(Reads())
    rig.monitor.mark_ask_open(TARGET)
    _key(core, A_KEY, injected=True, extra=V1_TAG)
    assert rig.monitor.input_since_answer() == OTHER_STEER_INPUT
    _key(core, A_KEY, injected=True)
    assert rig.monitor.input_since_answer() == TAKEOVER


def test_without_reads_a_key_in_the_bracket_is_a_takeover() -> None:
    """The helper process builds its core with no reads until the ask-bracket probe: fail closed."""
    rig, core = _pair(None)
    rig.monitor.mark_ask_open(TARGET)
    _key(core, A_KEY)
    assert rig.monitor.input_since_answer() == TAKEOVER


def test_the_helper_reads_windows_only_while_a_bracket_is_open() -> None:
    reads = Reads()
    rig, core = _pair(reads)
    _key(core, A_KEY)
    _click(core)
    assert reads.calls == []
    rig.monitor.mark_ask_open(TARGET)
    _key(core, A_KEY)
    rig.monitor.mark_ask_closed()
    _key(core, A_KEY)
    _click(core)
    assert reads.calls == ["foreground"]


def test_a_new_bracket_with_no_event_yet_reads_none_not_the_last_brackets_class() -> None:
    rig, core = _pair(Reads(front=TARGET))
    rig.monitor.mark_ask_open(TARGET)
    _key(core, A_KEY)
    rig.monitor.mark_ask_closed()
    assert rig.monitor.input_since_answer() == TAKEOVER
    rig.monitor.mark_ask_open(TARGET)
    assert rig.monitor.input_since_answer() is None, "the word still names the last bracket"


def test_a_close_and_reopen_between_two_events_is_seen_as_both() -> None:
    """The helper reads the words lazily, before each event: a bracket opened and closed with no
    event in between still closes the old one (its held keys stay held) and opens the new one."""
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


def test_an_open_bracket_with_no_target_word_is_a_callback_fault() -> None:
    rig, core = _pair(Reads())
    rig.helper.config.set("ask_bracket", 1)
    with pytest.raises(ValueError, match="window handle"):
        _key(core, ENTER)


def test_without_a_bracket_the_new_status_word_stays_zero() -> None:
    rig, core = _pair(Reads())
    _key(core, A_KEY)
    _click(core)
    assert rig.helper.status_w.get("bracket_input") == 0
    assert rig.monitor.input_since_answer() is None


# ---- C4: the helper's stamps on the world's clock ------------------------------------------------


def test_the_helpers_qpc_stamp_lands_on_the_worlds_clock_by_its_age() -> None:
    """Packet invariant 10 for the helper, as a pure function: QPC and the world's clock have
    unrelated epochs; the stamp is placed at the world's now minus its age, one tick later. The
    live offset between the two clocks is the clock-domain probe's (P2)."""
    qpc_now, freq, clock_now = 7_000_000_000_000, 10_000_000, 52.5
    stamp = qpc_now - 3 * freq // 2  # 1.5 s before now on QPC
    word = stamp  # a takeover's word is its QPC time
    got = last_user_seconds(word=word, qpc_now=qpc_now, freq=freq, clock_now=clock_now,
                            clock_resolution=0.015625, started_at=0.0)  # fmt: skip
    assert got == pytest.approx(51.0 + 0.015625)


def test_the_helper_monitor_reads_the_clock_it_was_given() -> None:
    rig, core = _pair(Reads())
    rig.at(300.0)
    _key(core, A_KEY, at=int(299.0 * FREQ))
    assert rig.monitor.last_user_input() == pytest.approx(299.0 + 0.015625)


def test_a_whole_bracket_with_no_event_inside_is_still_seen_at_the_next_event() -> None:
    rig, core = _pair(Reads())
    rig.monitor.mark_ask_open(TARGET)
    rig.monitor.mark_ask_closed()
    _key(core, ENTER, up=True)
    assert rig.monitor.input_since_answer() == TAKEOVER


# ---- [V2.190] (3): a helper not reachable is a typed refusal; the close never raises for it ----


def test_a_lost_helper_refuses_the_open_typed_and_writes_nothing() -> None:
    rig = _rig()
    rig.helper.exited = True
    assert not rig.monitor.healthy()  # the loss is latched
    with pytest.raises(SteerError, match=ASK_BRACKET_FAILED):
        rig.monitor.mark_ask_open(TARGET)
    assert rig.helper.config.get("ask_bracket") == 0
    rig.monitor.mark_ask_closed()


def test_words_that_cannot_be_written_are_a_typed_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rig = _rig()

    def unmapped(self: object) -> object:
        raise RuntimeError("the helper is not started")

    monkeypatch.setattr(type(rig.helper), "config", property(unmapped))
    with pytest.raises(SteerError, match=ASK_BRACKET_FAILED) as info:
        rig.monitor.mark_ask_open(TARGET)
    assert isinstance(info.value.__cause__, RuntimeError)
    rig.monitor.mark_ask_closed()  # nothing was opened: no write, no raise


def test_a_close_whose_count_cannot_be_written_is_typed_and_not_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rig = _rig()
    rig.monitor.mark_ask_open(TARGET)

    def unmapped(self: object) -> object:
        raise RuntimeError("the helper is not started")

    monkeypatch.setattr(type(rig.helper), "config", property(unmapped))
    with pytest.raises(SteerError, match=ASK_BRACKET_FAILED):
        rig.monitor.mark_ask_closed()
    rig.monitor.mark_ask_closed()  # taken as closed on Steer's side: a second close is a no-op
