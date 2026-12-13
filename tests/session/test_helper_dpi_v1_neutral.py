"""4c.5d D1: the helper's Per-Monitor-V2 change and its live window reads are neutral for v1.

The change lives in the helper process (`hook_helper`) and the new reads module only. Two proofs:
- v1 never reaches them: not by any import at any depth from its entry point (`steerai.run`), nor
  at run time in a fresh interpreter;
- a differential over the helper's core: the same v1-shaped event stream (no bracket ever opens,
  as nothing in v1 opens one) publishes byte-identical status words with no reads (the helper
  before D1) and with the live reads (after D1), so the reads change nothing outside a bracket.
A dynamic `importlib.import_module` inside a function is not caught by the walker; it is banned by
the project rules (no dynamic imports from data), and the run-time check covers the import."""

from __future__ import annotations

import subprocess
import sys

from steerai.session.helper_core import HelperCore
from steerai.session.hook_classifier import (
    LLKHF_INJECTED,
    LLKHF_UP,
    LLMHF_INJECTED,
    V1_TAG,
    WM_LBUTTONDOWN,
    WM_MOUSEMOVE,
    WM_MOUSEWHEEL,
)
from steerai.session.hook_layout import config_size, config_words, status_size, status_words
from steerai.session.window_reads import Win32WindowReads
from tests.session.test_hook_helper_run import FakePlatform
from tests.session.test_hook_split import ROOT, _imported_names, _path
from tests.session.test_window_reads import FakeUser32

CHANGED = ("steerai.session.hook_helper", "steerai.session.window_reads")
V1_ENTRY = "steerai.run"


def _v1_closure() -> set[str]:
    """Every name reached from `steerai.run`, never walking into `steerai.loop2`: its one
    `--loop v2` branch ([V2.11] decision 8: the only place outside the package that imports it)."""
    names: set[str] = set()
    seen: set[str] = set()
    todo = [V1_ENTRY]
    while todo:
        name = todo.pop()
        if name in seen or name.startswith("steerai.loop2"):
            continue
        seen.add(name)
        names.add(name)
        parts = name.split(".")
        todo += [".".join(parts[:i]) for i in range(1, len(parts))]
        imported = _imported_names(ROOT, name) if _path(ROOT, name).is_file() else set()
        names.update(n for n in imported if not n.startswith("steerai.loop2"))
        todo += [n for n in imported if n.split(".")[0] == "steerai" and _path(ROOT, n).is_file()]
    return names


def test_v1s_entry_point_reaches_no_changed_module_at_any_depth() -> None:
    reached = _v1_closure()
    assert "steerai.session.monitor" in reached  # the walker does see v1's own monitor
    assert not [m for m in reached if m.startswith(CHANGED)], sorted(reached)


def test_v1s_entry_point_loads_no_changed_module_at_run_time() -> None:
    code = (
        "import sys\nimport steerai.run\n"
        "print('\\n'.join(sorted(m for m in sys.modules if m.startswith('steerai'))))\n"
    )
    done = subprocess.run(  # noqa: S603 - our own interpreter and a fixed script, no shell
        [sys.executable, "-I", "-c", code], capture_output=True, text=True, check=True, timeout=60
    )
    loaded = done.stdout.split()
    assert V1_ENTRY in loaded
    assert not [m for m in loaded if m.startswith(CHANGED)], loaded


def _words(reads: Win32WindowReads | None) -> bytes:
    """The status words after one fixed v1-shaped stream: keys, clicks, wheels, moves, own and
    v1-tagged events, and loops, with no bracket open."""
    config_buf = bytearray(config_size())
    platform = FakePlatform(config_buf=config_buf)  # writes the config as the helper reads it
    config = config_words(memoryview(platform.config_buf))
    status_buf = bytearray(status_size())
    core = HelperCore(config=config, status=status_words(memoryview(status_buf)), freq=10_000_000,
                      started_qpc=1_000, pid=4242, reads=reads)  # fmt: skip
    for i in range(40):
        at = 2_000 + 10 * i
        core.keyboard(flags=LLKHF_UP if i % 2 else 0, extra=0, vk=0x41 + i % 3, event_ms=at,
                      entry_ms=at + i % 5, entry_qpc=at * 10_000)  # fmt: skip
        core.keyboard(flags=LLKHF_INJECTED, extra=V1_TAG if i % 4 == 0 else 0x1234_5678,
                      vk=0x0D, event_ms=at, entry_ms=at, entry_qpc=at * 10_000)  # fmt: skip
        for message in (WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_MOUSEWHEEL):
            core.mouse(message=message, flags=LLMHF_INJECTED if i % 3 == 0 else 0, extra=0,
                       pt=(i * 7, -i), event_ms=at, entry_ms=at + 1,
                       entry_qpc=at * 10_000)  # fmt: skip
        core.finished(entry_qpc=at * 10_000, exit_qpc=at * 10_000 + 7)
        core.loop(qpc=at * 10_000 + 9, unbiased_100ns=at * 10_000)
    return bytes(status_buf)


def test_the_live_reads_change_no_published_word_outside_a_bracket() -> None:
    before = _words(None)
    after = _words(Win32WindowReads(FakeUser32()))
    assert before == after
    assert any(before)  # the stream did publish something
