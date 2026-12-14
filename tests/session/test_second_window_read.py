"""[V2.227] as corrected by [V2.230], G1b: the answer bracket's second window read. During an OPEN
bracket a click is a takeover when EITHER read names the target process: `WindowFromPoint`, or the
first top-level window at the point with disabled windows included (`ChildWindowFromPointEx` over
the desktop window, `CWP_SKIPINVISIBLE | CWP_SKIPTRANSPARENT`), each normalised to its root owner
and then its process; a failed or unread read of either is a takeover; the strictest class stays.
Outside a bracket the second read is never made. [V2.240] (4): for a wheel as for a click, the
window under the pointer means either of the two reads (and a wheel also reads the foreground)."""

from __future__ import annotations

import pytest

from steerai.session.helper_core import HelperCore
from steerai.session.hook_classifier import (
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
)
from tests.session.test_helper_monitor import FREQ, PID, _rig

RUN_TAG = 0x1234_5678
PROBE_TAG = 0x3333_0001
TARGET = 4321
COVER = 6000
"""Another application: the owner of a disabled window lying over the target."""
CONSOLE = 999
WM_LBUTTONUP = 0x0202
WM_RBUTTONDOWN = 0x0204
WM_XBUTTONDOWN = 0x020B

TARGET_WIN = 0x0001_0A2C
TARGET_DISABLED_CHILD = 0x0001_0A40
"""A disabled child control of the target's window: its root owner is the target's window."""
COVER_WIN = 0x0003_0100
CONSOLE_WIN = 0x0002_0B3E
OWNERS = {TARGET_WIN: TARGET, COVER_WIN: COVER, CONSOLE_WIN: CONSOLE}
ROOTS = {TARGET_DISABLED_CHILD: TARGET_WIN}


class Reads:
    """A fake edge with both point reads; `raises` names a read that raises, `fails` one that
    returns None."""

    def __init__(
        self,
        *,
        front: int | None = CONSOLE_WIN,
        under: int | None = CONSOLE_WIN,
        top: int | None = CONSOLE_WIN,
    ) -> None:
        self.front = front
        self.under = under
        self.top = top
        self.raises: str | None = None
        self.calls: list[str] = []

    def foreground(self) -> int | None:
        self.calls.append("foreground")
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
        return self.top

    def root_owner(self, window: int) -> int | None:
        self.calls.append(f"root_owner:{window:#x}")
        return ROOTS.get(window, window)

    def process_of(self, window: int) -> int | None:
        return OWNERS.get(window)


def _v2() -> Classifier:
    c = Classifier(
        started_at=10.0, extra_info=RUN_TAG, probe_vk=0x0E, probe_tags=True, answer_bracket=True
    )
    c.set_probe_tag(PROBE_TAG)
    c.open_bracket(TARGET)
    return c


def _click(c: Classifier, reads: Reads, *, message: int = WM_LBUTTONDOWN) -> None:
    seen = read_seen(reads, message=message, pt=(40, 60), lag_ms=0)
    c.on_mouse(message=message, flags=0, extra=0, pt=(40, 60), now=20.0, seen=seen)


# ---- what the edge reads ---------------------------------------------------------------------


def test_a_click_reads_both_point_reads_normalised_to_the_root_owners_process() -> None:
    reads = Reads(under=CONSOLE_WIN, top=TARGET_DISABLED_CHILD)
    seen = read_seen(reads, message=WM_LBUTTONDOWN, pt=(40, 60), lag_ms=2)
    assert seen == Seen(foreground=None, under=CONSOLE, lag_ms=2, top=TARGET)
    assert "window_at:40,60" in reads.calls
    assert "top_window_at:40,60" in reads.calls
    assert f"root_owner:{TARGET_DISABLED_CHILD:#x}" in reads.calls


@pytest.mark.parametrize("message", [WM_LBUTTONUP, WM_RBUTTONDOWN, WM_XBUTTONDOWN])
def test_every_button_message_is_a_click_and_takes_the_second_read(message: int) -> None:
    seen = read_seen(Reads(), message=message, pt=(1, 2), lag_ms=0)
    assert seen is not None
    assert seen.top == CONSOLE


@pytest.mark.parametrize("message", [WM_MOUSEWHEEL, WM_MOUSEHWHEEL])
def test_a_wheel_takes_the_second_read_and_the_foreground(message: int) -> None:
    """[V2.240] (4): a wheel reads both under-pointer reads, exactly as a click, and the
    foreground as before ([V2.193])."""
    reads = Reads(front=CONSOLE_WIN, under=CONSOLE_WIN, top=TARGET_WIN)
    seen = read_seen(reads, message=message, pt=(4, 5), lag_ms=0)
    assert seen == Seen(foreground=CONSOLE, under=CONSOLE, lag_ms=0, top=TARGET)
    assert "top_window_at:4,5" in reads.calls


def test_a_key_and_a_bare_move_never_take_the_second_read() -> None:
    """A key reads the foreground only; a bare move reads nothing."""
    for message in (None, WM_MOUSEMOVE):
        reads = Reads()
        seen = read_seen(reads, message=message, pt=(1, 2), lag_ms=0)
        assert seen is not None
        assert seen.top is None
        assert not any(call.startswith("top_window_at") for call in reads.calls)


# ---- the rule: either read naming the target, or failing, is a takeover -----------------------


@pytest.mark.parametrize(
    ("under", "top"),
    [
        (TARGET_WIN, CONSOLE_WIN),
        (CONSOLE_WIN, TARGET_WIN),
        (TARGET_WIN, TARGET_WIN),
    ],
    ids=["window_from_point_alone", "second_read_alone", "both"],
)
def test_a_click_is_a_takeover_when_either_read_names_the_target(under: int, top: int) -> None:
    c = _v2()
    _click(c, Reads(under=under, top=top))
    assert c.input_since_open() == TAKEOVER


def test_a_click_both_reads_place_elsewhere_is_the_answer() -> None:
    c = _v2()
    _click(c, Reads())
    assert c.input_since_open() is None
    assert c.counts() == {"answer": 1}


@pytest.mark.parametrize("failing", ["under", "top"])
@pytest.mark.parametrize("how", ["null", "raises", "unknown_process"])
def test_a_failed_read_of_either_is_a_takeover(failing: str, how: str) -> None:
    """[V2.227], [V2.230] (2): any read that fails is a takeover; a NULL from
    `ChildWindowFromPointEx` (outside the parent, or on failure: Microsoft Learn) is one."""
    reads = Reads()
    if how == "null":
        setattr(reads, failing, None)
    elif how == "raises":
        reads.raises = "window_at" if failing == "under" else "top_window_at"
    else:
        setattr(reads, failing, 0x0009_9999)  # a window whose process cannot be read
    c = _v2()
    _click(c, reads)
    assert c.input_since_open() == TAKEOVER


def test_a_seen_made_without_the_second_read_is_a_takeover_for_a_click() -> None:
    """A `Seen` that carries no second read (an edge that never made it) is unread."""
    c = _v2()
    seen = Seen(foreground=None, under=CONSOLE, lag_ms=0)
    c.on_mouse(message=WM_LBUTTONDOWN, flags=0, extra=0, pt=(1, 1), now=20.0, seen=seen)
    assert c.input_since_open() == TAKEOVER


@pytest.mark.parametrize(
    ("front", "under", "top", "takeover"),
    [
        (CONSOLE, CONSOLE, CONSOLE, False),
        (CONSOLE, CONSOLE, TARGET, True),
        (CONSOLE, TARGET, CONSOLE, True),
        (TARGET, CONSOLE, CONSOLE, True),
        (CONSOLE, CONSOLE, None, True),
        (CONSOLE, None, CONSOLE, True),
        (COVER, COVER, COVER, False),
    ],
    ids=["elsewhere", "second_read", "window_from_point", "foreground", "second_unread",
         "first_unread", "reverse_shape"],
)  # fmt: skip
@pytest.mark.parametrize("message", [WM_MOUSEWHEEL, WM_MOUSEHWHEEL])
def test_a_wheel_is_judged_by_either_under_pointer_read_or_the_foreground(
    message: int, front: int, under: int | None, top: int | None, takeover: bool
) -> None:
    """[V2.240] (4), with [V2.193]'s foreground read kept."""
    c = _v2()
    seen = Seen(foreground=front, under=under, lag_ms=0, top=top)
    c.on_mouse(message=message, flags=0, extra=0, pt=(1, 1), now=20.0, seen=seen)
    assert (c.input_since_open() == TAKEOVER) is takeover


def test_the_reverse_shape_is_not_a_takeover() -> None:
    """[V2.230] (3): another process's disabled window over the target: both reads name the
    cover, and the click is the answer."""
    c = _v2()
    _click(c, Reads(under=COVER_WIN, top=COVER_WIN))
    assert c.input_since_open() is None


@pytest.mark.parametrize("under", [TARGET_WIN, TARGET_DISABLED_CHILD])
def test_a_disabled_child_of_the_target_is_a_takeover_through_its_parent(under: int) -> None:
    """[V2.230] (4): `WindowFromPoint` names the target's window (documented: it skips the
    disabled child) or the disabled child itself (as measured for disabled windows); either way
    its root owner is the target's window, and the second read names that top-level window."""
    c = _v2()
    _click(c, Reads(under=under, top=TARGET_WIN))
    assert c.input_since_open() == TAKEOVER


def test_the_strictest_class_stays_after_a_takeover_by_the_second_read() -> None:
    c = _v2()
    c.on_mouse(message=WM_LBUTTONDOWN, flags=LLMHF_INJECTED, extra=V1_TAG, pt=(1, 1), now=19.0,
               seen=Seen(None, CONSOLE, 0, CONSOLE))  # fmt: skip
    assert c.input_since_open() == OTHER_STEER_INPUT
    _click(c, Reads(under=CONSOLE_WIN, top=TARGET_WIN))
    assert c.input_since_open() == TAKEOVER
    _click(c, Reads())
    _click(c, Reads(under=COVER_WIN, top=COVER_WIN))
    assert c.input_since_open() == TAKEOVER, "never relabelled by later input"


# ---- outside a bracket the second read is never made -----------------------------------------


def test_the_helper_makes_no_read_at_all_outside_a_bracket() -> None:
    reads = Reads(under=TARGET_WIN, top=TARGET_WIN)
    rig = _rig()
    core = HelperCore(config=rig.helper.config, status=rig.helper.status_w, freq=FREQ,
                      started_qpc=1_000, pid=PID, reads=reads)  # fmt: skip
    for message in (WM_LBUTTONDOWN, WM_LBUTTONUP, WM_MOUSEWHEEL, WM_MOUSEMOVE):
        core.mouse(message=message, flags=0, extra=0, pt=(40, 60), event_ms=2_000,
                   entry_ms=2_000, entry_qpc=2_000)  # fmt: skip
    assert reads.calls == []
