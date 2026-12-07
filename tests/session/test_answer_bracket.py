"""[V2.181] (2), [V2.90] (3), [V2.187] AC-04: the answer bracket, the hook classifier's v2-only
mode for the step 4 ask. While a bracket is open a key while the bound target window is in front,
or a click or wheel on the target, is a takeover; a bare move and any other input is the answer;
an injected key is never the answer. After the close one key-up per key held at the close
belongs to the bracket; anything else is input. Takeover input counts from the open."""

from __future__ import annotations

import pytest

from steerai.session.hook_classifier import (
    LLKHF_INJECTED,
    LLKHF_UP,
    LLMHF_INJECTED,
    OTHER_STEER_INPUT,
    TAKEOVER,
    V1_TAG,
    WM_LBUTTONDOWN,
    WM_MOUSEMOVE,
    WM_MOUSEWHEEL,
    Classifier,
    bracket_window,
)

RUN_TAG = 0x1234_5678
PROBE = 0x0E
TARGET = 0x0001_0A2C
"""The bound target window's handle."""
CONSOLE = 0x0002_0B3E
"""Any other window: the console the person answers in."""
ENTER = 0x0D
SHIFT = 0x10
A_KEY = 0x41
WM_LBUTTONUP = 0x0202


def _v2() -> Classifier:
    return Classifier(
        started_at=10.0, extra_info=RUN_TAG, probe_vk=PROBE, probe_tags=True, answer_bracket=True
    )


def _key(
    c: Classifier, vk: int, *, up: bool = False, at: float = 20.0, window: int | None = CONSOLE,
    injected: bool = False, extra: int = 0,
) -> None:  # fmt: skip
    flags = (LLKHF_UP if up else 0) | (LLKHF_INJECTED if injected else 0)
    c.on_keyboard(flags=flags, extra=extra, now=at, vk=vk, window=window)


def _click(
    c: Classifier, *, message: int = WM_LBUTTONDOWN, at: float = 20.0,
    window: int | None = CONSOLE, injected: bool = False,
) -> None:  # fmt: skip
    flags = LLMHF_INJECTED if injected else 0
    c.on_mouse(message=message, flags=flags, extra=0, pt=(5, 5), now=at, window=window)


def _answer_enter(c: Classifier) -> None:
    """The person types the answer in the console and presses Enter: the bracket closes while
    Enter is still down."""
    _key(c, A_KEY)
    _key(c, A_KEY, up=True)
    _key(c, ENTER)
    c.close_bracket()


# ---- R2: the answer key's own key-up ---------------------------------------------------------


def test_the_answer_keys_own_key_up_after_the_close_is_not_input() -> None:
    c = _v2()
    c.open_bracket(TARGET)
    _answer_enter(c)
    _key(c, ENTER, up=True, at=30.0)
    assert c.input_since_open() is None
    assert c.last_user() is None, "the answer key-up never stamps the person's last input"
    assert c.counts()["answer"] == 4


def test_a_second_key_up_of_the_answer_key_is_input() -> None:
    c = _v2()
    c.open_bracket(TARGET)
    _answer_enter(c)
    _key(c, ENTER, up=True, at=30.0)
    _key(c, ENTER, up=True, at=31.0)
    assert c.input_since_open() == TAKEOVER
    assert c.last_user() == 31.0


def test_a_key_up_of_a_key_not_held_at_the_close_is_input() -> None:
    c = _v2()
    c.open_bracket(TARGET)
    _answer_enter(c)
    _key(c, A_KEY, up=True, at=30.0)
    assert c.input_since_open() == TAKEOVER


def test_a_key_released_inside_the_bracket_is_not_held_at_the_close() -> None:
    c = _v2()
    c.open_bracket(TARGET)
    _key(c, ENTER)
    _key(c, ENTER, up=True)
    c.close_bracket()
    _key(c, ENTER, up=True, at=30.0)
    assert c.input_since_open() == TAKEOVER


def test_an_auto_repeat_of_the_held_answer_key_after_the_close_is_input() -> None:
    c = _v2()
    c.open_bracket(TARGET)
    _answer_enter(c)
    _key(c, ENTER, at=30.0)
    assert c.input_since_open() == TAKEOVER


def test_every_key_held_at_the_close_gets_one_key_up() -> None:
    c = _v2()
    c.open_bracket(TARGET)
    _key(c, SHIFT)
    _key(c, ENTER)
    c.close_bracket()
    _key(c, ENTER, up=True, at=30.0)
    _key(c, SHIFT, up=True, at=31.0)
    assert c.input_since_open() is None
    _key(c, SHIFT, up=True, at=32.0)
    assert c.input_since_open() == TAKEOVER


@pytest.mark.parametrize("message", [WM_LBUTTONDOWN, WM_LBUTTONUP, WM_MOUSEWHEEL])
def test_a_click_or_wheel_anywhere_after_the_close_is_input(message: int) -> None:
    c = _v2()
    c.open_bracket(TARGET)
    _answer_enter(c)
    _click(c, message=message, at=30.0)
    assert c.input_since_open() == TAKEOVER


def test_an_injected_key_up_of_the_held_answer_key_is_input() -> None:
    """[V2.187] AC-04: injected input is never the person's answer, its release included."""
    c = _v2()
    c.open_bracket(TARGET)
    _answer_enter(c)
    _key(c, ENTER, up=True, at=30.0, injected=True)
    assert c.input_since_open() == TAKEOVER


# ---- R1: during the bracket -------------------------------------------------------------------


def test_a_key_while_the_target_is_in_front_is_a_takeover_even_if_the_answer_follows() -> None:
    c = _v2()
    c.open_bracket(TARGET)
    _key(c, A_KEY, at=15.0, window=TARGET)
    _answer_enter(c)
    _key(c, ENTER, up=True, at=30.0)
    assert c.input_since_open() == TAKEOVER, "counted from the open, not from the close"
    assert c.last_user() == 15.0


def test_a_key_up_while_the_target_is_in_front_is_a_takeover() -> None:
    c = _v2()
    c.open_bracket(TARGET)
    _key(c, ENTER, up=True, window=TARGET)
    assert c.input_since_open() == TAKEOVER


@pytest.mark.parametrize("message", [WM_LBUTTONDOWN, WM_LBUTTONUP, WM_MOUSEWHEEL])
def test_a_click_or_wheel_on_the_target_during_the_bracket_is_a_takeover(message: int) -> None:
    c = _v2()
    c.open_bracket(TARGET)
    _click(c, message=message, at=16.0, window=TARGET)
    assert c.input_since_open() == TAKEOVER
    assert c.last_user() == 16.0


def test_a_bare_move_is_never_a_takeover_during_the_bracket() -> None:
    c = _v2()
    c.open_bracket(TARGET)
    for i in range(5):
        c.on_mouse(message=WM_MOUSEMOVE, flags=0, extra=0, pt=(100 * i, 0), now=20.0 + i)
    assert c.input_since_open() is None
    assert c.last_user() is None
    assert c.counts()["answer"] == 5


def test_input_into_any_other_window_during_the_bracket_is_the_answer() -> None:
    c = _v2()
    c.open_bracket(TARGET)
    _key(c, A_KEY)
    _key(c, A_KEY, up=True)
    _click(c)
    _click(c, message=WM_LBUTTONUP)
    _click(c, message=WM_MOUSEWHEEL)
    assert c.input_since_open() is None
    assert c.last_user() is None
    assert c.counts() == {"answer": 5}


def test_an_injected_untagged_key_during_the_bracket_is_a_takeover() -> None:
    """[V2.187] AC-04: another program's keys are not the person's answer."""
    c = _v2()
    c.open_bracket(TARGET)
    _key(c, A_KEY, at=17.0, injected=True)
    assert c.input_since_open() == TAKEOVER
    assert c.last_user() == 17.0
    assert c.counts() == {"injected_other": 1}


def test_another_steers_key_during_the_bracket_is_other_steer_input() -> None:
    """[V2.58] (2): v1's constant tag in a run with its own tag, as the classifier tells today."""
    c = _v2()
    c.open_bracket(TARGET)
    _key(c, A_KEY, injected=True, extra=V1_TAG)
    assert c.input_since_open() == OTHER_STEER_INPUT


def test_this_runs_own_tagged_input_during_the_bracket_is_never_counted() -> None:
    """C6: the raise's own input carries the run tag and is Steer's, never the person's."""
    c = _v2()
    c.open_bracket(TARGET)
    _key(c, A_KEY, window=TARGET, injected=True, extra=RUN_TAG)
    c.on_mouse(message=WM_LBUTTONDOWN, flags=LLMHF_INJECTED, extra=RUN_TAG, pt=(1, 1), now=21.0,
               window=TARGET)  # fmt: skip
    c.close_bracket()
    _key(c, A_KEY, injected=True, extra=RUN_TAG, at=30.0)
    assert c.input_since_open() is None
    assert c.last_user() is None


@pytest.mark.parametrize("kind", ["key", "click"])
def test_an_unread_window_during_the_bracket_is_a_takeover(kind: str) -> None:
    """Fail closed: when the edge could not read where the input went it is not the answer."""
    c = _v2()
    c.open_bracket(TARGET)
    if kind == "key":
        _key(c, A_KEY, window=None)
    else:
        _click(c, window=None)
    assert c.input_since_open() == TAKEOVER


def test_the_latest_class_since_the_open_is_reported() -> None:
    """R3: the class as the classifier tells it today (`last_kind`): the latest input's."""
    c = _v2()
    c.open_bracket(TARGET)
    _key(c, A_KEY, window=TARGET)
    _key(c, A_KEY, injected=True, extra=V1_TAG)
    assert c.input_since_open() == OTHER_STEER_INPUT
    _key(c, A_KEY, window=TARGET)
    assert c.input_since_open() == TAKEOVER


# ---- the bracket's lifecycle -----------------------------------------------------------------


def test_input_before_the_open_is_not_counted_since_the_open() -> None:
    c = _v2()
    _key(c, A_KEY, at=12.0)
    assert c.last_user() == 12.0
    assert c.input_since_open() is None
    c.open_bracket(TARGET)
    assert c.input_since_open() is None


def test_a_new_bracket_starts_from_nothing() -> None:
    c = _v2()
    c.open_bracket(TARGET)
    _key(c, A_KEY, window=TARGET)
    _key(c, ENTER)
    c.close_bracket()
    assert c.input_since_open() == TAKEOVER
    c.open_bracket(TARGET)
    assert c.input_since_open() is None
    c.close_bracket()
    _key(c, ENTER, up=True, at=40.0)
    assert c.input_since_open() == TAKEOVER, "a key held at an earlier close is not held now"


def test_the_bracket_is_cleared_on_close() -> None:
    c = _v2()
    c.open_bracket(TARGET)
    c.close_bracket()
    assert not c.bracket_open()
    _key(c, A_KEY, at=30.0)
    assert c.input_since_open() == TAKEOVER
    assert c.last_user() == 30.0


def test_a_second_open_is_refused_and_leaves_the_bracket_as_it_was() -> None:
    """One ask per process ([V2.187] (3)): a second open is refused, never nested."""
    c = _v2()
    c.open_bracket(TARGET)
    with pytest.raises(ValueError, match="already open"):
        c.open_bracket(CONSOLE)
    _key(c, A_KEY, window=CONSOLE)
    assert c.input_since_open() is None, "still bound to the first target"
    _key(c, A_KEY, window=TARGET)
    assert c.input_since_open() == TAKEOVER


def test_a_close_without_an_open_does_nothing_as_v1s_stray_close() -> None:
    c = _v2()
    c.close_bracket()
    c.close_bracket()
    assert not c.bracket_open()
    _key(c, A_KEY, at=30.0)
    assert c.last_user() == 30.0
    assert c.input_since_open() is None, "no bracket was ever opened"


@pytest.mark.parametrize("target", [0, -1, 1 << 64])
def test_a_target_that_is_not_a_window_handle_is_refused(target: int) -> None:
    c = _v2()
    with pytest.raises(ValueError, match="window handle"):
        c.open_bracket(target)
    assert not c.bracket_open()


def test_v1_mode_refuses_a_bracket() -> None:
    c = Classifier(started_at=10.0, extra_info=RUN_TAG, probe_vk=PROBE)
    with pytest.raises(ValueError, match="v2"):
        c.open_bracket(TARGET)


def test_v1s_depth_bracket_still_exempts_everything_in_v2_mode_without_a_target() -> None:
    """The v2 mode adds a bracket; it leaves the depth-counted one as it is."""
    c = _v2()
    c.mark_ask_open()
    _key(c, A_KEY, window=TARGET)
    c.mark_ask_closed()
    assert c.last_user() is None
    assert c.input_since_open() is None


# ---- the edge's reads, as data on the event --------------------------------------------------


class _Reads:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def foreground(self) -> int | None:
        self.calls.append("foreground")
        return TARGET

    def root_at(self, x: int, y: int) -> int | None:
        self.calls.append(f"root_at:{x},{y}")
        return CONSOLE


def test_a_key_carries_the_foreground_window_and_a_click_the_root_under_its_point() -> None:
    reads = _Reads()
    assert bracket_window(reads, message=None) == TARGET
    assert bracket_window(reads, message=WM_LBUTTONDOWN, pt=(7, 9)) == CONSOLE
    assert bracket_window(reads, message=WM_MOUSEWHEEL, pt=(1, 2)) == CONSOLE
    assert reads.calls == ["foreground", "root_at:7,9", "root_at:1,2"]


def test_a_bare_move_and_a_missing_reader_read_nothing() -> None:
    reads = _Reads()
    assert bracket_window(reads, message=WM_MOUSEMOVE, pt=(7, 9)) is None
    assert reads.calls == []
    assert bracket_window(None, message=None) is None
    assert bracket_window(None, message=WM_LBUTTONDOWN) is None
