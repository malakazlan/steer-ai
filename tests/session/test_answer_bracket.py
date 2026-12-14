"""[V2.193] (amending [V2.181] (2)), [V2.90] (3), [V2.187] AC-04: the answer bracket, the hook
classifier's v2-only mode for the step 4 ask. THE TARGET IS THE APPLICATION: the bracket is bound
to the target window's process. While it is open a key while the foreground's process is the
target's, a click on the target's process, a wheel when either is, any injected event that is not
the outstanding probe, this run's own tag on anything but the probe, and anything unread is a
takeover; a bare move and any other input is the answer. After the close one key-up per key held
at the close belongs to the bracket; anything else is input. Takeover input counts from the open
and the strictest class stays."""

from __future__ import annotations

import pytest

from steerai.session.hook_classifier import (
    BRACKET_LAG_MS,
    LLKHF_INJECTED,
    LLKHF_UP,
    LLMHF_INJECTED,
    OTHER_STEER_INPUT,
    TAKEOVER,
    V1_TAG,
    WM_LBUTTONDOWN,
    WM_MOUSEHWHEEL,
    WM_MOUSEMOVE,
    WM_MOUSEWHEEL,
    Classifier,
    Seen,
    read_seen,
    resolve_process,
    tick_lag,
)

RUN_TAG = 0x1234_5678
PROBE = 0x0E
PROBE_TAG = 0x3333_0001
TARGET = 4321
"""The target application's process id."""
CONSOLE = 999
"""Any other process: the console the person answers in."""
ENTER = 0x0D
SHIFT = 0x10
A_KEY = 0x41
WM_LBUTTONUP = 0x0202
AT_CONSOLE = Seen(foreground=CONSOLE, under=CONSOLE, lag_ms=0, top=CONSOLE)


def _v2() -> Classifier:
    c = Classifier(
        started_at=10.0, extra_info=RUN_TAG, probe_vk=PROBE, probe_tags=True, answer_bracket=True
    )
    c.set_probe_tag(PROBE_TAG)
    return c


def _key(
    c: Classifier, vk: int, *, up: bool = False, at: float = 20.0,
    seen: Seen | None = AT_CONSOLE, injected: bool = False, extra: int = 0,
) -> None:  # fmt: skip
    flags = (LLKHF_UP if up else 0) | (LLKHF_INJECTED if injected else 0)
    c.on_keyboard(flags=flags, extra=extra, now=at, vk=vk, seen=seen)


def _mouse(
    c: Classifier, *, message: int = WM_LBUTTONDOWN, at: float = 20.0,
    seen: Seen | None = AT_CONSOLE, injected: bool = False, extra: int = 0,
    pt: tuple[int, int] = (5, 5),
) -> None:  # fmt: skip
    flags = LLMHF_INJECTED if injected else 0
    c.on_mouse(message=message, flags=flags, extra=extra, pt=pt, now=at, seen=seen)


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
    _mouse(c, message=message, at=30.0)
    assert c.input_since_open() == TAKEOVER


def test_an_injected_key_up_of_the_held_answer_key_is_input() -> None:
    c = _v2()
    c.open_bracket(TARGET)
    _answer_enter(c)
    _key(c, ENTER, up=True, at=30.0, injected=True)
    assert c.input_since_open() == TAKEOVER


def test_steers_own_tagged_move_after_the_close_is_never_counted() -> None:
    """C6, [V2.210] (2): the raise's nudge carries the run tag and is a bare move: never counted,
    and Steer's own, never the person's."""
    c = _v2()
    c.open_bracket(TARGET)
    _answer_enter(c)
    c.on_mouse(message=WM_MOUSEMOVE, flags=LLMHF_INJECTED, extra=RUN_TAG, pt=(3, 3), now=31.0)
    assert c.input_since_open() is None
    assert c.last_user() is None


@pytest.mark.parametrize("hook", ["key", "click"])
def test_this_runs_tagged_key_or_click_after_the_close_is_counted(hook: str) -> None:
    """[V2.210] (2): Steer sends nothing but its nudge between the close and the raise, so this
    run's tag on anything but a bare move is counted (it stays Steer's own for the idle rule)."""
    c = _v2()
    c.open_bracket(TARGET)
    _answer_enter(c)
    if hook == "key":
        _key(c, A_KEY, injected=True, extra=RUN_TAG, at=30.0, seen=None)
    else:
        _mouse(c, injected=True, extra=RUN_TAG, at=31.0, seen=None)
    assert c.input_since_open() == TAKEOVER
    assert c.last_user() is None


# ---- [V2.193]: during the bracket, the target is the application ---------------------------


def test_a_key_while_the_targets_process_is_in_front_is_a_takeover_even_if_the_answer_follows() -> (
    None
):
    c = _v2()
    c.open_bracket(TARGET)
    _key(c, A_KEY, at=15.0, seen=Seen(foreground=TARGET, lag_ms=0))
    _answer_enter(c)
    _key(c, ENTER, up=True, at=30.0)
    assert c.input_since_open() == TAKEOVER, "counted from the open, not from the close"
    assert c.last_user() == 15.0


def test_a_key_up_while_the_targets_process_is_in_front_is_a_takeover() -> None:
    c = _v2()
    c.open_bracket(TARGET)
    _key(c, ENTER, up=True, seen=Seen(foreground=TARGET, lag_ms=0))
    assert c.input_since_open() == TAKEOVER


@pytest.mark.parametrize("message", [WM_LBUTTONDOWN, WM_LBUTTONUP])
def test_a_click_on_the_targets_process_is_a_takeover(message: int) -> None:
    c = _v2()
    c.open_bracket(TARGET)
    _mouse(c, message=message, at=16.0, seen=Seen(foreground=CONSOLE, under=TARGET, lag_ms=0))
    assert c.input_since_open() == TAKEOVER
    assert c.last_user() == 16.0


def test_a_click_elsewhere_with_the_target_in_front_is_the_answer() -> None:
    """A click goes where the pointer is: only the windows at its point decide (the window
    under it and the first top-level window there, [V2.227]), never the foreground."""
    c = _v2()
    c.open_bracket(TARGET)
    _mouse(c, seen=Seen(foreground=TARGET, under=CONSOLE, lag_ms=0, top=CONSOLE))
    assert c.input_since_open() is None


@pytest.mark.parametrize("message", [WM_MOUSEWHEEL, WM_MOUSEHWHEEL])
@pytest.mark.parametrize(
    ("front", "under"), [(CONSOLE, TARGET), (TARGET, CONSOLE), (TARGET, TARGET)]
)
def test_a_wheel_is_a_takeover_when_either_the_pointer_or_the_foreground_is_the_target(
    message: int, front: int, under: int
) -> None:
    """[V2.193] AB-12: a wheel can go to the focused window, not the one under the pointer."""
    c = _v2()
    c.open_bracket(TARGET)
    _mouse(c, message=message, seen=Seen(foreground=front, under=under, lag_ms=0))
    assert c.input_since_open() == TAKEOVER


def test_a_wheel_with_neither_the_target_is_the_answer() -> None:
    c = _v2()
    c.open_bracket(TARGET)
    _mouse(c, message=WM_MOUSEWHEEL)
    assert c.input_since_open() is None


def test_a_bare_move_is_never_a_takeover_during_the_bracket() -> None:
    c = _v2()
    c.open_bracket(TARGET)
    for i in range(5):
        _mouse(c, message=WM_MOUSEMOVE, pt=(100 * i, 0), at=20.0 + i, seen=None)
    assert c.input_since_open() is None
    assert c.last_user() is None
    assert c.counts()["answer"] == 5


def test_input_into_any_other_application_during_the_bracket_is_the_answer() -> None:
    c = _v2()
    c.open_bracket(TARGET)
    _key(c, A_KEY)
    _key(c, A_KEY, up=True)
    _mouse(c)
    _mouse(c, message=WM_LBUTTONUP)
    _mouse(c, message=WM_MOUSEWHEEL)
    assert c.input_since_open() is None
    assert c.last_user() is None
    assert c.counts() == {"answer": 5}


# ---- [V2.193] (2), (3): injected and own-tagged input inside the bracket -------------------


def test_an_injected_untagged_key_during_the_bracket_is_a_takeover() -> None:
    """[V2.187] AC-04: another program's keys are not the person's answer."""
    c = _v2()
    c.open_bracket(TARGET)
    _key(c, A_KEY, at=17.0, injected=True)
    assert c.input_since_open() == TAKEOVER
    assert c.last_user() == 17.0
    assert c.counts() == {"injected_other": 1}


def test_an_injected_key_up_into_another_window_is_a_takeover() -> None:
    """The tester's surviving M06."""
    c = _v2()
    c.open_bracket(TARGET)
    _key(c, ENTER, up=True, injected=True)
    assert c.input_since_open() == TAKEOVER


@pytest.mark.parametrize("message", [WM_LBUTTONDOWN, WM_LBUTTONUP, WM_MOUSEWHEEL])
def test_an_injected_click_or_wheel_elsewhere_is_a_takeover(message: int) -> None:
    """[V2.193] (2), the tester's R29: any injected key, click or wheel that is not the probe."""
    c = _v2()
    c.open_bracket(TARGET)
    _mouse(c, message=message, injected=True)
    assert c.input_since_open() == TAKEOVER


@pytest.mark.parametrize("kind", ["key", "click"])
def test_this_runs_own_tag_on_a_key_or_click_that_is_not_the_probe_is_a_takeover(
    kind: str,
) -> None:
    """[V2.193] (3), the tester's R30: Steer sends only its hook probe while an ask is open."""
    c = _v2()
    c.open_bracket(TARGET)
    if kind == "key":
        _key(c, A_KEY, injected=True, extra=RUN_TAG)
    else:
        _mouse(c, injected=True, extra=RUN_TAG)
    assert c.input_since_open() == TAKEOVER


@pytest.mark.parametrize(
    "extra", [0, RUN_TAG, V1_TAG, 0x7777_0001], ids=["untagged", "run-tag", "v1-tag", "foreign-tag"]
)
def test_a_bare_move_is_never_a_takeover_injected_or_not(extra: int) -> None:
    """[V2.193] coordinator ruling on #566: a move alone activates nothing (a mouse jiggler or a
    remote tool would otherwise end every ask); what follows it is judged on its own."""
    c = _v2()
    c.open_bracket(TARGET)
    for i in range(3):
        _mouse(c, message=WM_MOUSEMOVE, injected=True, extra=extra, pt=(50 * i, 0), seen=None)
    assert c.input_since_open() is None
    assert c.last_user() is None
    _mouse(c, injected=True, extra=extra)  # an injected click after the moves
    want = OTHER_STEER_INPUT if extra == V1_TAG else TAKEOVER
    assert c.input_since_open() == want


def test_the_outstanding_probe_inside_the_bracket_is_steers_own() -> None:
    c = _v2()
    c.open_bracket(TARGET)
    _key(c, PROBE, up=True, injected=True, extra=PROBE_TAG, seen=None)
    _mouse(c, message=WM_MOUSEMOVE, injected=True, extra=PROBE_TAG, seen=None)
    c.set_probe_tag(PROBE_TAG + 1)  # the next probe: the last one's late echo is own and stale
    _mouse(c, message=WM_MOUSEMOVE, injected=True, extra=PROBE_TAG, seen=None)
    assert c.input_since_open() is None
    assert c.counts() == {"steer": 3}


def test_another_steers_key_during_the_bracket_is_other_steer_input() -> None:
    c = _v2()
    c.open_bracket(TARGET)
    _key(c, A_KEY, injected=True, extra=V1_TAG)
    assert c.input_since_open() == OTHER_STEER_INPUT


def test_the_strictest_class_stays() -> None:
    """[V2.193] (1), the tester's R34: a takeover is never relabelled by later input."""
    c = _v2()
    c.open_bracket(TARGET)
    _key(c, A_KEY, seen=Seen(foreground=TARGET, lag_ms=0))
    _key(c, A_KEY, injected=True, extra=V1_TAG)
    assert c.input_since_open() == TAKEOVER
    c.close_bracket()
    _key(c, A_KEY, injected=True, extra=V1_TAG, at=40.0)
    assert c.input_since_open() == TAKEOVER


def test_another_steer_first_then_a_person_is_a_takeover() -> None:
    c = _v2()
    c.open_bracket(TARGET)
    _key(c, A_KEY, injected=True, extra=V1_TAG)
    _key(c, A_KEY, seen=Seen(foreground=TARGET, lag_ms=0))
    assert c.input_since_open() == TAKEOVER


# ---- [V2.193]: unread is a takeover -------------------------------------------------------------


@pytest.mark.parametrize(
    "seen",
    [
        None,
        Seen(foreground=None, under=None, lag_ms=0),
        Seen(foreground=0, under=0, lag_ms=0),
        Seen(foreground=-7, under=-7, lag_ms=0),
        Seen(foreground=CONSOLE, under=CONSOLE, lag_ms=None),
        Seen(foreground=CONSOLE, under=CONSOLE, lag_ms=BRACKET_LAG_MS + 1),
    ],
    ids=["no-reads", "none", "zero", "negative", "lag-unread", "late"],
)
@pytest.mark.parametrize("kind", ["key", "click", "wheel"])
def test_an_unread_event_during_the_bracket_is_a_takeover(kind: str, seen: Seen | None) -> None:
    """[V2.193] AB-07, (6): missing, zero, negative, or a callback too late to trust."""
    c = _v2()
    c.open_bracket(TARGET)
    if kind == "key":
        _key(c, A_KEY, seen=seen)
    else:
        _mouse(c, message=WM_LBUTTONDOWN if kind == "click" else WM_MOUSEWHEEL, seen=seen)
    assert c.input_since_open() == TAKEOVER


def test_a_wheel_with_one_side_unread_is_a_takeover() -> None:
    c = _v2()
    c.open_bracket(TARGET)
    _mouse(c, message=WM_MOUSEWHEEL, seen=Seen(foreground=None, under=CONSOLE, lag_ms=0))
    assert c.input_since_open() == TAKEOVER


def test_a_callback_exactly_at_the_lag_bound_is_still_read() -> None:
    c = _v2()
    c.open_bracket(TARGET)
    _key(c, A_KEY, seen=Seen(foreground=CONSOLE, lag_ms=BRACKET_LAG_MS))
    assert c.input_since_open() is None


# ---- the bracket's lifecycle -----------------------------------------------------------------


def test_input_before_the_open_is_not_counted_since_the_open() -> None:
    c = _v2()
    _key(c, A_KEY, at=12.0)
    assert c.last_user() == 12.0
    assert c.input_since_open() is None
    assert not c.ever_opened()
    c.open_bracket(TARGET)
    assert c.input_since_open() is None
    assert c.ever_opened()


def test_a_new_bracket_starts_from_nothing() -> None:
    c = _v2()
    c.open_bracket(TARGET)
    _key(c, A_KEY, seen=Seen(foreground=TARGET, lag_ms=0))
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
    _key(c, A_KEY)
    assert c.input_since_open() is None, "still bound to the first target"
    _key(c, A_KEY, seen=Seen(foreground=TARGET, lag_ms=0))
    assert c.input_since_open() == TAKEOVER


def test_a_close_without_an_open_does_nothing_as_v1s_stray_close() -> None:
    c = _v2()
    c.close_bracket()
    c.close_bracket()
    assert not c.bracket_open()
    _key(c, A_KEY, at=30.0)
    assert c.last_user() == 30.0
    assert c.input_since_open() is None, "no bracket was ever opened"


@pytest.mark.parametrize("process", [0, -1, 1 << 32, True, 1.5, "4321"])
def test_a_process_that_is_not_a_process_id_is_refused(process: object) -> None:
    c = _v2()
    with pytest.raises(ValueError, match="process id"):
        c.open_bracket(process)  # type: ignore[arg-type]  # the refusal under test
    assert not c.bracket_open()


def test_v1_mode_refuses_a_bracket() -> None:
    c = Classifier(started_at=10.0, extra_info=RUN_TAG, probe_vk=PROBE)
    with pytest.raises(ValueError, match="v2"):
        c.open_bracket(TARGET)


def test_the_bracket_mode_refuses_v1s_depth_bracket() -> None:
    """[V2.193] (5) AB-10: a depth bracket must never swallow input after a close."""
    c = _v2()
    with pytest.raises(ValueError, match="target"):
        c.mark_ask_open()
    _key(c, A_KEY, at=30.0)
    assert c.last_user() == 30.0


def test_the_bracket_mode_needs_the_v2_probe_tags() -> None:
    with pytest.raises(ValueError, match="probe tags"):
        Classifier(started_at=1.0, extra_info=RUN_TAG, probe_vk=PROBE, answer_bracket=True)


# ---- the edge's reads, as data on the event (`read_seen`, `resolve_process`) ---------------


_WALK = object()
"""`Reads.ancestor` unset: the root-owner read walks `ROOTS`."""


TARGET_WIN = 0x0001_0A2C
TARGET_CHILD = 0x0001_0B00
TARGET_SECOND = 0x0001_0C00
TARGET_POPUP = 0x0001_0D00
CONSOLE_WIN = 0x0002_0B3E
HOSTED = 0x0001_0E00
"""Content hosted in a child window of the target, created by another process."""
HELPER_DIALOG = 0x0001_0F00
"""A dialog owned by the target's window, created by a helper process."""
HOSTED_PROCESS = 7777
HELPER_PROCESS = 8888
OWNERS = {TARGET_WIN: TARGET, TARGET_CHILD: TARGET, TARGET_SECOND: TARGET,
          TARGET_POPUP: TARGET, CONSOLE_WIN: CONSOLE, HOSTED: HOSTED_PROCESS,
          HELPER_DIALOG: HELPER_PROCESS}  # fmt: skip
"""The process that CREATED each window (Microsoft Learn, GetWindowThreadProcessId)."""
ROOTS = {TARGET_CHILD: TARGET_WIN, TARGET_POPUP: TARGET_WIN, HOSTED: TARGET_WIN,
         HELPER_DIALOG: TARGET_WIN}  # fmt: skip
"""Each window's root owner (`GetAncestor(GA_ROOTOWNER)`); a window not listed is its own."""


class Reads:
    """A fake edge: a foreground window, a window under every point, the root-owner walk and a
    process map. `ancestor` replaces every root-owner read's result (a failed walk)."""

    def __init__(self, *, front: int | None = CONSOLE_WIN, under: int | None = CONSOLE_WIN) -> None:
        self.front = front
        self.under = under
        self.raises: str | None = None
        self.ancestor: object = _WALK
        self.calls: list[str] = []

    def foreground(self) -> int | None:
        self.calls.append("foreground")
        if self.raises == "foreground":
            raise OSError(5, "access denied")
        return self.front

    def window_at(self, x: int, y: int) -> int | None:
        self.calls.append(f"window_at:{x},{y}")
        if self.raises == "window_at":
            raise OSError(5, "access denied")
        return self.under

    def top_window_at(self, x: int, y: int) -> int | None:
        self.calls.append(f"top_window_at:{x},{y}")
        if self.raises == "top_window_at":
            raise OSError(5, "access denied")
        return self.under

    def root_owner(self, window: int) -> int | None:
        self.calls.append(f"root_owner:{window:#x}")
        if self.raises == "root_owner":
            raise OSError(1400, "invalid window handle")
        if self.ancestor is not _WALK:
            return self.ancestor  # type: ignore[return-value]  # a failed walk: any value at all
        return ROOTS.get(window, window)

    def process_of(self, window: int) -> int | None:
        self.calls.append(f"process_of:{window:#x}")
        if self.raises == "process_of":
            raise OSError(1400, "invalid window handle")
        return OWNERS.get(window)


def test_a_key_reads_the_foregrounds_process_a_click_the_pointers_a_wheel_both() -> None:
    reads = Reads(front=TARGET_WIN, under=CONSOLE_WIN)
    assert read_seen(reads, message=None, pt=(0, 0), lag_ms=3) == Seen(TARGET, None, 3)
    click = read_seen(reads, message=WM_LBUTTONDOWN, pt=(7, 9), lag_ms=0)
    assert click == Seen(None, CONSOLE, 0, CONSOLE)
    assert read_seen(reads, message=WM_MOUSEWHEEL, pt=(1, 2), lag_ms=0) == Seen(
        TARGET, CONSOLE, 0, CONSOLE
    )
    assert "window_at:7,9" in reads.calls


def test_a_bare_move_and_a_missing_reader_read_nothing() -> None:
    reads = Reads()
    assert read_seen(reads, message=WM_MOUSEMOVE, pt=(7, 9), lag_ms=0) == Seen(lag_ms=0)
    assert reads.calls == []
    assert read_seen(None, message=None, pt=(0, 0), lag_ms=0) is None


@pytest.mark.parametrize("where", ["foreground", "window_at", "root_owner", "process_of"])
def test_a_read_that_raises_is_unread_never_a_lost_event(where: str) -> None:
    """[V2.193] AB-08: caught at the edge, and unread is a takeover."""
    reads = Reads(front=CONSOLE_WIN, under=CONSOLE_WIN)
    reads.raises = where
    seen = read_seen(reads, message=WM_MOUSEWHEEL, pt=(1, 1), lag_ms=0)
    assert seen is not None
    assert None in (seen.foreground, seen.under)
    c = _v2()
    c.open_bracket(TARGET)
    _mouse(c, message=WM_MOUSEWHEEL, seen=seen)
    assert c.input_since_open() == TAKEOVER


@pytest.mark.parametrize("window", [0, -3, None])
def test_window_zero_is_unread_and_its_process_is_never_asked(window: int | None) -> None:
    """[V2.193] AB-07: no foreground window (a switch in progress) is unread."""
    reads = Reads(front=window)
    assert read_seen(reads, message=None, pt=(0, 0), lag_ms=0) == Seen(None, None, 0)
    assert not any(call.startswith("process_of") for call in reads.calls)


@pytest.mark.parametrize("window", [TARGET_CHILD, TARGET_SECOND, TARGET_POPUP])
def test_any_window_of_the_target_application_is_the_target(window: int) -> None:
    """[V2.193] AB-01 (a child handle bound), AB-02 (a second window of the same application),
    AB-04 (the target's own popup): all one process, all takeovers."""
    reads = Reads(front=window, under=window)
    c = _v2()
    process = resolve_process(reads, TARGET_CHILD)  # bound by a child handle
    assert process == TARGET
    c.open_bracket(process)
    _key(c, A_KEY, seen=read_seen(reads, message=None, pt=(0, 0), lag_ms=0))
    assert c.input_since_open() == TAKEOVER
    c.close_bracket()
    c.open_bracket(TARGET)
    _mouse(c, seen=read_seen(reads, message=WM_LBUTTONDOWN, pt=(3, 3), lag_ms=0))
    assert c.input_since_open() == TAKEOVER


@pytest.mark.parametrize("window", [0, -1, True, 1.5, None, 1 << 64, 0x0009_9999])
def test_a_target_whose_process_cannot_be_read_resolves_to_none(window: object) -> None:
    assert resolve_process(Reads(), window) is None
    assert resolve_process(None, TARGET_WIN) is None


def test_a_resolve_that_raises_is_none() -> None:
    reads = Reads()
    reads.raises = "process_of"
    assert resolve_process(reads, TARGET_WIN) is None


def test_the_lag_is_wrap_safe_on_the_32_bit_tick() -> None:
    assert tick_lag(1_000, 1_250) == 250
    assert tick_lag(0xFFFF_FFF0, 0x10) == 0x20
    assert tick_lag(1_250, 1_000) == 0, "an event stamped after entry: a skewed tick"


class _AnyWindow(Reads):
    """An edge that names a process for any window at all."""

    def process_of(self, window: int) -> int | None:
        self.calls.append(f"process_of:{window!r}")
        return TARGET


@pytest.mark.parametrize("window", [True, False, 1.0])
def test_a_bool_or_a_float_is_never_a_window_handle_even_when_a_process_would_answer(
    window: object,
) -> None:
    """#566 item 9: `True` is the integer 1 to Python; it is still not a handle."""
    reads = _AnyWindow()
    assert resolve_process(reads, window) is None
    assert reads.calls == []
    assert resolve_process(reads, 1) == TARGET


# ---- [V2.194]: every read is normalised to its root owner before its process is taken -------


@pytest.mark.parametrize("window", [HOSTED, HELPER_DIALOG])
def test_a_window_another_process_created_reads_as_its_root_owners_process(window: int) -> None:
    """[V2.194]: a child window hosting another process's content, or a dialog a helper process
    created for the target, belongs to the target by its root owner; its own creating process
    would miss it."""
    reads = Reads(front=window, under=window)
    assert read_seen(reads, message=None, pt=(0, 0), lag_ms=0) == Seen(TARGET, None, 0)
    click = read_seen(reads, message=WM_LBUTTONDOWN, pt=(3, 3), lag_ms=0)
    assert click == Seen(None, TARGET, 0, TARGET)
    assert read_seen(reads, message=WM_MOUSEWHEEL, pt=(3, 3), lag_ms=0) == Seen(
        TARGET, TARGET, 0, TARGET
    )
    assert f"process_of:{window:#x}" not in reads.calls, "the process of the root owner only"
    c = _v2()
    c.open_bracket(TARGET)
    _mouse(c, seen=read_seen(reads, message=WM_LBUTTONDOWN, pt=(3, 3), lag_ms=0))
    assert c.input_since_open() == TAKEOVER


def test_a_bound_child_another_process_created_resolves_to_the_hosts_process() -> None:
    """[V2.194]: the target at the open is normalised too, so a bound child from another process
    binds the host application, whose top-level window is the foreground for every key."""
    reads = Reads()
    assert resolve_process(reads, HOSTED) == TARGET
    assert reads.calls == [f"root_owner:{HOSTED:#x}", f"process_of:{TARGET_WIN:#x}"]


@pytest.mark.parametrize("failed", [None, 0, -1, True, 1.5, "0x10a2c"])
def test_a_failed_root_owner_read_is_unread_and_no_process_is_asked(failed: object) -> None:
    """[V2.194]: a failed ancestor read is unread (`GetAncestor` returns NULL on failure, Microsoft
    Learn); unread never vouches for the person, and the open is refused."""
    reads = Reads(front=CONSOLE_WIN, under=CONSOLE_WIN)
    reads.ancestor = failed
    assert read_seen(reads, message=WM_MOUSEWHEEL, pt=(1, 1), lag_ms=0) == Seen(None, None, 0)
    assert resolve_process(reads, CONSOLE_WIN) is None
    assert not any(call.startswith("process_of") for call in reads.calls)
    c = _v2()
    c.open_bracket(TARGET)
    _key(c, A_KEY, seen=read_seen(reads, message=None, pt=(0, 0), lag_ms=0))
    assert c.input_since_open() == TAKEOVER


def test_a_root_owner_beyond_a_handle_is_unread_even_when_a_process_would_answer() -> None:
    reads = _AnyWindow()
    reads.ancestor = 1 << 64
    assert resolve_process(reads, TARGET_WIN) is None
    assert read_seen(reads, message=None, pt=(0, 0), lag_ms=0) == Seen(None, None, 0)
    assert not any(call.startswith("process_of") for call in reads.calls)
    reads.ancestor = (1 << 64) - 1
    assert resolve_process(reads, TARGET_WIN) == TARGET, "the widest handle is still a handle"


@pytest.mark.parametrize("window", [0, -1, 1 << 64])
def test_a_target_that_is_no_handle_is_refused_before_any_read(window: int) -> None:
    """[V2.194]: the open walks no ancestors for a value that cannot be a window handle."""
    reads = _AnyWindow()
    assert resolve_process(reads, window) is None
    assert reads.calls == []
