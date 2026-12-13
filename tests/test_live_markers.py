"""The standing rule after #355's unmarked-test incident: a test that touches a real Windows API
(UIA, the hook monitor, SendInput, the v2 platform) carries the `windows`, `live` or `probe`
marker, so a local `-m "not windows and not live and not probe"` run never reaches the desktop.
A marker moved onto a helper by an edit is caught here, not on the person's machine."""

from __future__ import annotations

import ast
from pathlib import Path

TESTS = Path(__file__).resolve().parent
LIVE_CALLS = frozenset(
    {"UiaClient", "WindowsPlatform", "LiveInput", "LiveWindows", "HookMonitor", "window_cover"}
)
"""Constructors of the real Windows side."""
LIVE_MODULES = frozenset(
    {"win_input", "probe_key", "stage1", "ime_probe", "choose_probe", "unstick_probe", "mta_act"}
)
"""A call through one of these modules (`win_input.click_at(...)`) is live."""
MARKS = frozenset({"windows", "live", "probe"})
FAKED: frozenset[str] = frozenset(
    {
        # D2: `WindowsPlatform.goal_provider` with the SDK client faked; it makes no Windows call
        "loop2/test_live_world_step4_reads.py::"
        "test_the_live_goal_provider_uses_the_goal_timeout_and_one_retry",
        # #459: stage 1's own 3d run with every live edge faked (no Chrome, no child, no input)
        "loop2/test_chrome_lost.py::"
        "test_the_3d_run_voids_when_chrome_goes_away_before_the_log_is_read",
        # #469: the same for its gallery and large run
        "loop2/test_chrome_lost.py::"
        "test_the_page_run_voids_when_chrome_goes_away_before_the_log_is_read",
        # [V2.80]: the same 3d run, the loss record kept on a chrome_lost record
        "loop2/test_loss_watch_harness.py::test_a_chrome_lost_record_carries_the_loss_watch",
        # [V2.127] (2): stage 1's 3d and page runs, every live edge faked as #459's, the trace
        # scan read on each path after the child; and stage 1's main refused before any run
        "loop2/test_stage_scan_paths.py::test_a_stage_1_3d_run_whose_log_was_read_carries_its_scan",
        "loop2/test_stage_scan_paths.py::test_a_stage_1_3d_run_that_lost_chrome_carries_its_scan",
        "loop2/test_stage_scan_paths.py::"
        "test_a_stage_1_page_run_whose_log_read_failed_carries_its_scan",
        "loop2/test_stage_scan_paths.py::"
        "test_a_stage_1_run_that_never_reached_its_child_has_no_scan",
        "loop2/test_stage_scan_paths.py::"
        "test_every_stage_refuses_a_used_out_dir_before_anything_runs",
        # v1's keyboard tests: `send_inputs` / `build_keyboard_unicode` over a fake user32
        "action/test_keyboard.py::test_send_inputs_of_an_empty_batch_never_loads_user32",
        "action/test_keyboard.py::test_send_inputs_forwards_every_record_to_one_sendinput_call",
        "action/test_keyboard.py::test_build_keyboard_unicode_at_the_word_boundary",
        # the v2 platform built, never used: no COM, no hook, no input
        "loop2/test_live_world.py::test_the_windows_platform_is_a_platform",
        # the probe-key module's pure helpers: a JSON payload and a load thread, no input
        "test_probe_key.py::test_the_json_load_parses_a_payload_of_about_200_kb",
        "test_probe_key.py::test_each_load_runs_until_stopped",
        "test_probe_key.py::test_an_unknown_load_is_refused",
        "test_probe_key.py::test_the_fast_switch_loads_set_the_interval_only_inside_and_restore_it",
        "test_probe_key.py::test_echoes_over_the_deadline_are_counted",
        # [V2.59] the open-IME probe's pure helpers and its exit codes over a fake run: no input
        "test_ime_probe.py::test_a_layout_is_given_in_hex",
        "test_ime_probe.py::test_a_layout_that_is_not_a_hkl_is_refused",
        "test_ime_probe.py::"
        "test_a_verdict_passes_only_when_nothing_moved_and_the_hook_saw_every_key_up",
        "test_ime_probe.py::test_ime_layouts_are_the_chinese_japanese_and_korean_input_locales",
        "test_ime_probe.py::test_main_reports_any_other_abort_as_an_abort",
        "test_ime_probe.py::test_main_says_not_applicable_when_no_ime_is_installed",
        # #379 review 3: the bounded IME read over a fake SendMessageTimeoutW
        "test_ime_probe.py::test_an_ime_read_answered_is_its_open_status",
        "test_ime_probe.py::test_an_ime_read_that_times_out_is_unanswered_never_a_wait",
        "test_ime_probe.py::test_with_no_ime_window_there_is_nothing_to_read",
        # #379 review 1: main over a fake probe and a fake restore; the signal handler is
        # called directly, no signal is sent
        "test_ime_probe.py::test_a_termination_signal_raises_inside_the_probe_so_the_restore_runs",
        "test_ime_probe.py::test_main_restore_mode_exits_on_the_restore_alone",
        # [V2.63] Q3: the probe's pass record written into a tmp folder, no input
        "loop2/test_ime_unprobed.py::"
        "test_a_passing_probe_records_its_layout_and_key_and_keeps_earlier_ones",
        # LW-01: the v2 platform's monitor and timeout over a replaced HookMonitor and registry read
        "loop2/test_live_world.py::test_the_v2_platform_starts_a_per_hook_monitor",
        "loop2/test_live_world.py::test_the_hook_timeout_is_read_from_the_registry_and_capped",
        # [V2.181] (2): the bracket-mode monitor over a replaced HookMonitor; and a HookMonitor
        # constructed but never started (no hook installed, no input)
        "loop2/test_live_world_bracket.py::"
        "test_the_v2_platform_builds_its_monitor_in_the_bracket_mode_on_the_worlds_clock",
        # 4c.5d D1: v1's raise rungs and the key read over a fake user32 and a captured send (no
        # SendInput, no window raised, no key read)
        "loop2/test_step4_live_reads.py::test_every_injected_event_in_the_raise_path_is_tagged",
        "loop2/test_step4_live_reads.py::test_the_key_read_takes_the_high_bit_of_every_code",
        "session/test_answer_bracket_monitor.py::"
        "test_a_monitor_whose_hook_thread_is_not_running_refuses_a_bracket_typed",
        # [V2.193]: a HookMonitor refused at construction (no thread, no hook, no input)
        "session/test_answer_bracket_monitor.py::test_the_bracket_needs_the_per_hook_monitor",
        # LW-03: the v2 platform's identity over a monkeypatched v1 `window_identity`
        "loop2/test_live_world.py::"
        "test_the_windows_identity_is_v1s_facts_or_none_when_any_part_is_unread",
        "loop2/test_live_world.py::test_the_windows_identity_of_a_gone_window_is_none",
        "loop2/test_live_world.py::test_the_windows_identity_carries_root_and_visibility",
        # v1's foreground ladder and menu-mode reads over a monkeypatched user32
        "probes/test_acquire_foreground.py::test_already_foreground_touches_nothing",
        "probes/test_acquire_foreground.py::test_direct_call_when_windows_allows_it",
        "probes/test_acquire_foreground.py::test_a_nudge_then_the_call_never_a_key",
        "probes/test_acquire_foreground.py::"
        "test_attach_thread_input_is_the_last_rung_and_always_detaches",
        "probes/test_acquire_foreground.py::test_hung_foreground_skips_attach_thread_input",
        "probes/test_acquire_foreground.py::test_missing_foreground_skips_attach_thread_input",
        "probes/test_acquire_foreground.py::test_every_rung_refused_detaches_and_raises",
        "probes/test_acquire_foreground.py::test_menu_mode_reads_the_menu_flags",
        "probes/test_acquire_foreground.py::test_an_unreadable_thread_counts_as_in_a_menu",
        # v1's hook monitor over a fake user32 and a fake hook thread
        "session/test_followups.py::test_a_monitor_whose_close_timed_out_refuses_to_start_again",
        "session/test_hook_callback.py::"
        "test_a_failed_hook_install_is_a_refusal_that_unhooks_what_was_installed",
        "session/test_hook_callback.py::test_a_taken_hot_key_is_a_refusal_that_unhooks_both_hooks",
        "session/test_hook_callback.py::"
        "test_a_second_steer_fails_on_the_kill_key_before_any_hook_or_input",
        "session/test_hook_callback.py::"
        "test_an_exception_in_the_hook_thread_before_ready_is_a_start_refusal",
        "session/test_hook_callback.py::"
        "test_a_self_probe_that_cannot_be_sent_does_not_raise_and_fails_closed",
        # LW-01: the constructor refuses the probe key before any hook or thread exists
        "session/test_hook_callback.py::test_the_probe_key_is_an_unassigned_virtual_key",
        # LW-01: the v2 monitor over the fake user32 (`_patch`), on a moving fake clock
        "session/test_hook_callback.py::test_the_monitor_reports_whether_both_hooks_saw_the_probe",
        "session/test_hook_callback.py::test_a_tick_that_raises_still_passes_the_event_on",
        "session/test_hook_callback.py::"
        "test_a_stalled_probe_that_counts_late_cannot_prove_a_probe_sent_after_it",
    }
)
"""Tests that call these names over fakes (a monkeypatched user32, a fake hook thread), read and
pinned here one by one: a new live-looking test is marked, or added here with its reason."""


def _marks(decorators: list[ast.expr]) -> set[str]:
    """`pytest.mark.<name>` (called or not) among the decorators."""
    found: set[str] = set()
    for node in decorators:
        target = node.func if isinstance(node, ast.Call) else node
        if (
            isinstance(target, ast.Attribute)
            and isinstance(target.value, ast.Attribute)
            and target.value.attr == "mark"
        ):
            found.add(target.attr)
    return found


def _module_marks(tree: ast.Module) -> set[str]:
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "pytestmark" for t in node.targets
        ):
            value = node.value
            values = list(value.elts) if isinstance(value, ast.List | ast.Tuple) else [value]
            return _marks(values)
    return set()


def _live_calls(function: ast.AST) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(function):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id in LIVE_CALLS:
            found.add(func.id)
        elif isinstance(func, ast.Attribute):
            if func.attr in LIVE_CALLS:
                found.add(func.attr)
            elif isinstance(func.value, ast.Name) and func.value.id in LIVE_MODULES:
                found.add(f"{func.value.id}.{func.attr}")
    return found


def _unmarked(path: Path, root: Path = TESTS) -> list[str]:
    """`<path>::<test> calls [...]` for each unmarked test of `path` calling a live API."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    if _module_marks(tree) & MARKS:
        return []
    out: list[str] = []

    def visit(body: list[ast.stmt], inherited: set[str]) -> None:
        for node in body:
            if isinstance(node, ast.ClassDef):
                visit(node.body, inherited | _marks(node.decorator_list))
            elif isinstance(node, ast.FunctionDef) and node.name.startswith("test"):
                marked = inherited | _marks(node.decorator_list)
                calls = _live_calls(node)
                if calls and not marked & MARKS:
                    name = path.relative_to(root).as_posix()
                    out.append(f"{name}::{node.name} calls {sorted(calls)}")

    visit(tree.body, set())
    return out


def _offenders() -> set[str]:
    return {
        line.partition(" calls ")[0]
        for path in sorted(TESTS.rglob("test_*.py"))
        for line in _unmarked(path)
    }


def test_every_test_that_touches_real_windows_apis_is_marked() -> None:
    assert sorted(_offenders() - FAKED) == []


def test_every_pinned_faked_test_still_exists_and_still_needs_the_pin() -> None:
    assert sorted(FAKED - _offenders()) == []


def test_the_guard_catches_a_marker_moved_onto_a_helper(tmp_path: Path) -> None:
    """The #355 incident's shape: the decorator on the helper, the live test bare."""
    lines = [
        "import pytest",
        "@pytest.mark.windows",
        "def _helper():",
        "    return 1",
        "def test_live():",
        "    WindowsPlatform().uia()",
    ]
    sample = tmp_path / "test_sample.py"
    sample.write_text(chr(10).join(lines) + chr(10), encoding="utf-8")
    assert _unmarked(sample, tmp_path) == ["test_sample.py::test_live calls ['WindowsPlatform']"]


def test_the_guard_sees_a_constructor_reached_through_its_module(tmp_path: Path) -> None:
    lines = ["def test_live():", "    uia_snapshot.UiaClient().focused_facts()"]
    sample = tmp_path / "test_sample.py"
    sample.write_text(chr(10).join(lines) + chr(10), encoding="utf-8")
    assert _unmarked(sample, tmp_path) == ["test_sample.py::test_live calls ['UiaClient']"]


def test_the_runtime_trap_is_armed_in_an_unmarked_test() -> None:
    """The runtime half (tests/conftest.py): here, unmarked, every real-input primitive is the
    trap, so a live call the syntactic guard missed fails before any event leaves the process."""
    from steerai.probes import win_input  # noqa: PLC0415 - this test only
    from steerai.session import monitor  # noqa: PLC0415 - this test only

    primitives = [vars(win_input)["_send"], vars(monitor)["_send"], vars(monitor)["_user32"]]
    assert [p.__name__ for p in primitives] == ["trap"] * 3
