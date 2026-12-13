"""4c.5d D1 against the real Windows calls (read only: no input is sent, no window is raised).

- C1: the real key read returns virtual-key codes in range, and `keys_released` over it ends
  within its wait whatever the person holds (whether keys are up here is the person's, so only
  the shape and the bound are asserted).
- C8: the real foreground read through `LiveStep4Reads` is False for a window of ours that is
  not in front and True for the handle the system reports in front.
- C4 (measured, a P2 sample in test form): a QPC stamp converted by the helper's rule lands on
  `time.monotonic()` (the world's clock) within one 15.625 ms tick, over 50 samples.
The raise itself sends a tagged nudge to the window under the cursor (possibly the person's), so
it is not run here: the rung that works from each console host is P14's (owner present)."""

from __future__ import annotations

import time

import pytest

from steerai.loop2.live_world import LiveStep4Reads, windows_step4_reads
from steerai.probes.win_input import VK_FIRST, VK_LAST, keys_down
from steerai.session.helper_monitor import CLOCK_RESOLUTION_S, qpc_clock
from steerai.session.helper_reader import last_user_seconds
from steerai.session.hook_layout import KIND_TAKEOVER, pack_last_user
from steerai.session.window_reads import Win32WindowReads, load_user32
from tests.session.test_root_owner_windows import WS_POPUP, _user32, _window

pytestmark = pytest.mark.windows


def test_the_real_key_read_names_only_virtual_key_codes() -> None:
    held = keys_down()
    assert isinstance(held, frozenset)
    assert all(VK_FIRST <= vk <= VK_LAST for vk in held)


def test_keys_released_over_the_real_reads_ends_within_its_wait() -> None:
    reads = windows_step4_reads(time.monotonic, time.sleep)
    started = time.monotonic()
    released = reads.keys_released(0.2)
    assert isinstance(released, bool)
    assert time.monotonic() - started < 0.2 + 0.1


def test_the_real_foreground_read_compares_handles() -> None:
    front = Win32WindowReads(load_user32()).foreground()
    ours = _window(WS_POPUP)  # never shown: never in front
    try:
        reads = windows_step4_reads(time.monotonic, time.sleep)
        assert not reads.foreground(ours)
        assert not reads.same_foreground(ours)
        if front is not None:
            assert reads.same_foreground(front)
        assert not reads.raise_window(ours)  # never armed: nothing sent
    finally:
        _user32().DestroyWindow(ours)


def test_the_live_reads_type_is_the_ports() -> None:
    assert isinstance(windows_step4_reads(time.monotonic, time.sleep), LiveStep4Reads)


def test_a_qpc_stamp_lands_on_the_worlds_clock_within_one_tick() -> None:
    """C4, measured: the stamp and the world's instant are taken together; read back later by
    the helper's conversion it is within one tick of that instant (offset p100 over 50)."""
    qpc, freq = qpc_clock()
    offsets: list[float] = []
    for _ in range(50):
        at, stamp = time.monotonic(), qpc()
        time.sleep(0.02)
        got = last_user_seconds(word=pack_last_user(stamp, KIND_TAKEOVER), qpc_now=qpc(),
                                freq=freq, clock_now=time.monotonic(),
                                clock_resolution=CLOCK_RESOLUTION_S, started_at=0.0)  # fmt: skip
        offsets.append(got - CLOCK_RESOLUTION_S - at)
    assert max(abs(o) for o in offsets) <= CLOCK_RESOLUTION_S + 0.001, offsets
