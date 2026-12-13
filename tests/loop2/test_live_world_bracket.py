"""B10, C4, X13 (packet 4c.5): the world's monitors carry the step 4 ask's answer bracket. The
v2 platform builds the in-process monitor in the bracket mode, on the world's own clock (the one
`Ports.clock` is), with the live window reads (4c.5d D1); both monitors satisfy the
world's `Monitor` protocol; and no world code opens a bracket yet."""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

import pytest

from steerai.loop2 import live_world
from steerai.loop2.live_world import Monitor, WindowsPlatform
from steerai.session import window_reads
from steerai.session.helper_monitor import HelperMonitor
from steerai.session.monitor import HookMonitor

BRACKET = ("mark_ask_open", "mark_ask_closed", "input_since_answer")


def test_the_v2_platform_builds_its_monitor_in_the_bracket_mode_on_the_worlds_clock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from steerai.session import monitor as monitor_module  # noqa: PLC0415 - this test only

    built: list[dict[str, object]] = []

    class Recorded:
        def __init__(self, **kwargs: object) -> None:
            built.append(kwargs)

        def start(self) -> None:
            pass

    def clock() -> float:
        return 0.0

    user32 = object()
    monkeypatch.setattr(monitor_module, "HookMonitor", Recorded)
    monkeypatch.setattr(window_reads, "load_user32", lambda: user32)
    WindowsPlatform().start_monitor("ctrl+alt+k", clock, 0x1234_5678, 1.05)
    assert built[0]["monotonic"] is clock, "C4: the stamps are on the clock the world passes"
    assert built[0]["answer_bracket"] is True
    reads = built[0]["window_reads"]
    assert isinstance(reads, window_reads.Win32WindowReads), "4c.5d D1: the live reads"
    assert reads._u32 is user32


@pytest.mark.parametrize("monitor", [HookMonitor, HelperMonitor])
@pytest.mark.parametrize("name", BRACKET)
def test_both_monitors_carry_every_bracket_member_of_the_protocol(monitor: type, name: str) -> None:
    assert name in vars(Monitor)
    assert callable(getattr(monitor, name))
    want = list(inspect.signature(getattr(Monitor, name)).parameters)
    got = list(inspect.signature(getattr(monitor, name)).parameters)
    assert got == want


def test_no_world_code_opens_a_bracket_yet() -> None:
    """Opening the bracket from the console and the live port is the wiring PR."""
    tree = ast.parse(Path(inspect.getfile(live_world)).read_text(encoding="utf-8"))
    called = {
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }
    assert not called & set(BRACKET)
