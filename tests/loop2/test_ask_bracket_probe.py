"""PB, the ask-bracket probe (step-4-finish §4, §5 P1 and P16): everything that runs without a
person. The interactive half (`ask_bracket.live`) is the owner's, run at the machine."""

from __future__ import annotations

import ast
import json
from collections import Counter
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest

from steerai.loop2.ask_bracket import probe as ab
from steerai.loop2.ask_bracket.target import HANG_MAX_S, count_message, parse_command
from steerai.loop2.consent import ASK_TIMEOUT_S
from steerai.probes.memory_guard import EXIT_LOW_MEMORY
from steerai.session.hook_classifier import BRACKET_LAG_MS, Seen

CANARY = "CanaryWindowTitle-Zq81"
ROOT = Path(__file__).resolve().parents[2]


# ---- the percentile maths -----------------------------------------------------------------------


def test_nearest_rank_percentiles() -> None:
    hundred = [float(v) for v in range(1, 101)]
    assert ab.nearest_rank(hundred, 99) == 99.0
    assert ab.nearest_rank(hundred, 50) == 50.0
    thirty = [float(v) for v in range(30, 0, -1)]
    assert ab.nearest_rank(thirty, 95) == 29.0  # ceil(0.95 * 30) = 29th of the sorted values
    assert ab.nearest_rank([7.0], 99) == 7.0
    assert ab.nearest_rank([], 99) is None


def test_a_missing_sample_makes_the_percentile_unread() -> None:
    assert ab.nearest_rank_or_none([1.0, None, 2.0], 50) is None
    assert ab.nearest_rank_or_none([1.0, 2.0], 50) == 1.0


# ---- the plan -----------------------------------------------------------------------------------


def test_the_plan_names_what_each_check_does_and_what_the_owner_does() -> None:
    lines = ab.plan_lines(ab.CHECKS, {}, usual_host="conhost", floor_mb=3072)
    body = lines[: len(ab.CHECKS)]
    for check, line in zip(ab.CHECKS, body, strict=True):
        assert check.id in line
        assert f"~{check.minutes:g} min" in line
        assert "needs >= 3072 MB free" in line
        assert check.owner in line
        assert check.does in line
    total = sum(c.minutes for c in ab.CHECKS)
    assert lines[-1] == f"total: ~{total:g} min (estimates, unmeasured)"


def test_every_check_says_one_plain_line_for_the_owner() -> None:
    ids = [c.id for c in ab.CHECKS]
    assert len(ids) == len(set(ids))
    for check in ab.CHECKS:
        assert check.owner
        assert check.does
        assert "\n" not in check.owner + check.does
        assert check.minutes > 0
        assert check.host in {"any", "usual", "other"}


def test_the_plan_marks_finished_checks_done() -> None:
    state = {"checks": {"setup": {"status": "finished", "data": {}}}}
    lines = ab.plan_lines(ab.CHECKS, state, usual_host="conhost", floor_mb=3072)
    assert ": done;" in lines[0]
    assert ": to run;" in lines[1]


def test_the_owner_session_order_kill_honest_then_hostile_then_the_other_host() -> None:
    ids = [c.id for c in ab.CHECKS]
    assert ids.index("p16_usual") < ids.index("p1_honest_usual") < ids.index("hostile_click_target")
    assert ids.index("hostile_ctrl_c") < ids.index("p16_other") < ids.index("p1_honest_other")
    ends = [c.id for c in ab.CHECKS if c.ends_run]
    assert ends == ["hostile_ctrl_c"]


# ---- the host ------------------------------------------------------------------------------------


def test_the_console_host_is_a_closed_token() -> None:
    assert ab.detect_host({"WT_SESSION": "x"}) == "windows_terminal"
    assert ab.detect_host({}) == "conhost"
    assert ab.detect_host({"TERM_PROGRAM": "vscode"}) is None


# ---- the redaction -------------------------------------------------------------------------------


def test_a_canary_string_never_survives_the_sanitiser() -> None:
    data = {
        "title": CANARY,
        CANARY: 3,
        "answer": "bound",
        "nested": [{"name": CANARY, "ms": 1.5}, CANARY, "takeover"],
        "path": "C:\\Users\\someone\\file.txt",
    }
    clean = ab.sanitize(data)
    text = json.dumps(clean)
    assert CANARY not in text
    assert "someone" not in text
    assert clean["answer"] == "bound"
    assert clean["nested"][0]["ms"] == 1.5
    assert clean["nested"][2] == "takeover"


def test_numbers_and_booleans_pass_and_other_types_do_not() -> None:
    clean = ab.sanitize({"a": 1, "b": 2.5, "c": True, "d": None, "e": b"x", "f": object()})
    assert [clean[k] for k in "abcd"] == [1, 2.5, True, None]
    assert clean["e"] == clean["f"] == ab.REDACTED


# ---- the trial rules -----------------------------------------------------------------------------


def _trial(**over: Any) -> dict[str, Any]:  # Any: JSON values
    base: dict[str, Any] = {
        "answer": "bound",
        "since": None,
        "keys_up_ms": 40.0,
        "answer_s": 4.0,
        "classes": [],
        "button_held_at_close": False,
    }
    base.update(over)
    return base


def test_a_grant_needs_the_bound_yes_keys_up_in_time_and_no_input() -> None:
    assert ab.trial_grant(_trial(), keys_wait_ms=500.0)
    assert not ab.trial_grant(_trial(answer="no"), keys_wait_ms=500.0)
    assert not ab.trial_grant(_trial(since="takeover"), keys_wait_ms=500.0)
    assert not ab.trial_grant(_trial(keys_up_ms=None), keys_wait_ms=500.0)
    assert not ab.trial_grant(_trial(keys_up_ms=501.0), keys_wait_ms=500.0)


def test_the_class_of_a_takeover_names_where_it_came_from() -> None:
    assert ab.flip_class(in_bracket=False, kind="key_up", reason=None) == "after_close_key_up"
    assert (
        ab.flip_class(in_bracket=True, kind="button_down", reason="aimed")
        == "bracket_button_down_aimed"
    )
    for kind in ab.EVENT_KINDS:
        assert ab.flip_class(in_bracket=False, kind=kind, reason=None) in ab.TOKENS
        for reason in ab.BRACKET_REASONS:
            assert ab.flip_class(in_bracket=True, kind=kind, reason=reason) in ab.TOKENS


def test_the_bracket_reason_follows_the_classifier_order() -> None:
    late = Seen(foreground=5, under=5, lag_ms=BRACKET_LAG_MS + 1)
    assert ab.bracket_reason(None, kind="key_down", injected=False) == "unread"
    assert ab.bracket_reason(late, kind="key_down", injected=False) == "lag"
    assert ab.bracket_reason(Seen(foreground=77, lag_ms=1), kind="key_down",
                             injected=False) == "aimed"  # fmt: skip
    assert ab.bracket_reason(Seen(foreground=None, lag_ms=1), kind="key_down",
                             injected=False) == "unread"  # fmt: skip
    assert ab.bracket_reason(Seen(under=77, lag_ms=1), kind="button_down",
                             injected=False) == "aimed"  # fmt: skip
    assert ab.bracket_reason(Seen(foreground=77, under=3, lag_ms=1), kind="wheel",
                             injected=False) == "aimed"  # fmt: skip
    assert ab.bracket_reason(Seen(lag_ms=1), kind="key_down", injected=True) == "injected"


def test_a_window_relation_is_a_closed_token() -> None:
    assert ab.relation(5, target=5, probe=9) == "target"
    assert ab.relation(9, target=5, probe=9) == "probe"
    assert ab.relation(3, target=5, probe=9) == "other"
    assert ab.relation(None, target=5, probe=9) == "unread"
    assert ab.relation(0, target=5, probe=9) == "unread"


# ---- the report rows -----------------------------------------------------------------------------


def _finished(data: Mapping[str, Any]) -> dict[str, Any]:  # Any: JSON values
    return {"status": "finished", "data": dict(data)}


def _honest(n: int, **over: Any) -> dict[str, Any]:  # Any: JSON values
    return {
        "trials": [_trial(**over) for _ in range(n)],
        "lag_ms": [2, 3, 4, 9],
        "cost_ms": [0.1, 0.2, 0.4],
    }


def _rows(checks: Mapping[str, Any]) -> dict[str, dict[str, Any]]:  # Any: JSON values
    report = ab.build_report({"usual_host": "conhost", "checks": dict(checks)})
    return {row["id"]: row for row in report["rows"]}


def test_every_row_is_reported_even_before_anything_ran() -> None:
    report = ab.build_report({"checks": {}})
    ids = [row["id"] for row in report["rows"]]
    assert ids == list(ab.ROW_IDS)
    for row in report["rows"]:
        assert row["verdict"] == "not run"
        assert row["bar"]
        assert set(row) >= {"id", "probe", "measured", "bar", "verdict"}


def test_100_honest_answers_without_a_takeover_pass_on_the_usual_host() -> None:
    rows = _rows({"p1_honest_usual": _finished(_honest(100))})
    row = rows["P1.false_takeovers.usual"]
    assert row["verdict"] == "pass"
    assert row["measured"]["honest_answers"] == 100
    assert row["measured"]["false_takeovers"] == 0


def test_one_false_takeover_fails_and_is_counted_by_class() -> None:
    trials = _honest(100)
    trials["trials"][3] = _trial(since="takeover", classes=["after_close_button_up"])
    rows = _rows({"p1_honest_usual": _finished(trials)})
    row = rows["P1.false_takeovers.usual"]
    assert row["verdict"] == "fail"
    assert row["measured"]["false_takeovers"] == 1
    assert row["measured"]["by_class"] == {"after_close_button_up": 1}


def test_too_few_honest_answers_fail() -> None:
    rows = _rows({"p1_honest_usual": _finished(_honest(99))})
    assert rows["P1.false_takeovers.usual"]["verdict"] == "fail"
    rows = _rows({"p1_honest_other": _finished(_honest(30))})
    assert rows["P1.false_takeovers.other"]["verdict"] == "pass"


def test_answers_that_were_not_the_bound_yes_are_not_honest_answers() -> None:
    data = _honest(100)
    data["trials"].append(_trial(answer="no", since="takeover"))
    rows = _rows({"p1_honest_usual": _finished(data)})
    row = rows["P1.false_takeovers.usual"]
    assert row["verdict"] == "pass"
    assert row["measured"]["not_honest"] == 1


def test_keys_up_passes_within_the_constant_and_reports_the_value_the_data_supports() -> None:
    usual = _honest(100)
    for i, trial in enumerate(usual["trials"]):
        trial["keys_up_ms"] = float(i + 1)  # p99 = 99 ms
    other = _honest(30, keys_up_ms=120.0)
    rows = _rows({"p1_honest_usual": _finished(usual), "p1_honest_other": _finished(other)})
    row = rows["P1.keys_up"]
    assert row["measured"]["usual_p99_ms"] == 99.0
    assert row["measured"]["other_p95_ms"] == 120.0
    assert row["verdict"] == "pass"
    assert row["supports"] == {"KEYS_UP_WAIT_S": 0.12}


def test_keys_never_up_fails_the_keys_row() -> None:
    usual = _honest(100)
    usual["trials"][0]["keys_up_ms"] = None
    rows = _rows({"p1_honest_usual": _finished(usual), "p1_honest_other": _finished(_honest(30))})
    row = rows["P1.keys_up"]
    assert row["verdict"] == "fail"
    assert row["measured"]["keys_never_up"] == 1


def test_the_hook_read_cost_is_judged_against_50_ms_and_the_system_timeout() -> None:
    setup = _finished({"hook_timeout_ms": 300})
    hung = _finished({"trials": [], "cost_ms": [1.0], "hung_cost_ms": [2.0, 3.0],
                      "hook_alive": True, "hung_seen": True})  # fmt: skip
    rows = _rows({"setup": setup, "p1_honest_usual": _finished(_honest(100)), "hung_window": hung})
    row = rows["P1.hook_read_cost"]
    assert row["verdict"] == "pass"
    assert row["measured"]["hook_timeout_ms"] == 300
    assert row["measured"]["hung_p99_ms"] == 3.0
    slow = _finished({"trials": [], "cost_ms": [], "hung_cost_ms": [60.0],
                      "hook_alive": True, "hung_seen": True})  # fmt: skip
    rows = _rows({"setup": setup, "hung_window": slow})
    assert rows["P1.hook_read_cost"]["verdict"] == "fail"


def test_a_removed_hook_fails_the_cost_row() -> None:
    hung = _finished({"trials": [], "cost_ms": [], "hung_cost_ms": [1.0],
                      "hook_alive": False, "hung_seen": True})  # fmt: skip
    rows = _rows({"setup": _finished({"hook_timeout_ms": 300}), "hung_window": hung})
    assert rows["P1.hook_read_cost"]["verdict"] == "fail"


def test_an_unread_system_timeout_stays_unread_and_passes_on_the_budget_and_a_live_hook() -> None:
    """[V2.216] (6): no registry value: the token stays unread; p99 under 50 ms plus the hook
    alive after the hung window passes."""
    honest = _finished(_honest(100))
    hung = _finished({"trials": [], "cost_ms": [], "hung_cost_ms": [1.0],
                      "hook_alive": True, "hung_seen": True})  # fmt: skip
    setup = _finished({"hook_timeout_ms": None})
    row = _rows({"setup": setup, "p1_honest_usual": honest, "hung_window": hung})[
        "P1.hook_read_cost"
    ]
    assert row["verdict"] == "pass"
    assert row["measured"]["hook_timeout_ms"] == "unread"
    dead = _finished({"trials": [], "cost_ms": [], "hung_cost_ms": [1.0],
                      "hook_alive": False, "hung_seen": True})  # fmt: skip
    row = _rows({"setup": setup, "hung_window": dead})["P1.hook_read_cost"]
    assert row["verdict"] == "fail"
    rows = _rows({"setup": _finished({"hook_timeout_ms": 5000}), "p1_honest_usual": honest})
    assert rows["P1.hook_read_cost"]["measured"]["effective_timeout_ms"] == 1000


def test_the_whole_callback_is_judged_against_the_system_timeout() -> None:
    usual = _honest(100)
    usual["callback_ms"] = [1.0, 2.0, 400.0]
    hung = _finished({"trials": [], "cost_ms": [], "hung_cost_ms": [1.0], "callback_ms": [3.0],
                      "hook_alive": True, "hung_seen": True})  # fmt: skip
    rows = _rows({"setup": _finished({"hook_timeout_ms": 300}), "hung_window": hung,
                  "p1_honest_usual": _finished(usual)})  # fmt: skip
    row = rows["P1.hook_read_cost"]
    assert row["measured"]["callback_p99_ms"] == 400.0
    assert row["verdict"] == "fail"


def test_the_callback_lag_passes_at_or_under_50_ms_and_supports_the_next_10_ms() -> None:
    """[V2.216] (1)."""
    usual = _honest(100)
    usual["lag_ms"] = [1, 2, 3, 47]
    row = _rows({"p1_honest_usual": _finished(usual)})["P1.callback_lag"]
    assert row["verdict"] == "pass"
    assert row["measured"]["max_ms"] == 47
    assert row["supports"] == {"BRACKET_LAG_MS": 50}
    usual["lag_ms"] = [1, 50]
    row = _rows({"p1_honest_usual": _finished(usual)})["P1.callback_lag"]
    assert row["verdict"] == "pass"
    assert row["supports"] == {"BRACKET_LAG_MS": 50}
    usual["lag_ms"] = [1, 51]
    row = _rows({"p1_honest_usual": _finished(usual)})["P1.callback_lag"]
    assert row["verdict"] == "fail"
    assert row["supports"] == {"BRACKET_LAG_MS": 60}


def test_the_answer_time_keeps_the_timeout_unless_the_slowest_passes_half_of_it() -> None:
    """[V2.216] (2): the current value, or twice the slowest answer above half of it."""
    usual = _honest(100)
    usual["trials"][5]["answer_s"] = 59.0
    row = _rows({"p1_honest_usual": _finished(usual)})["P1.answer_time"]
    assert row["supports"] == {"ASK_TIMEOUT_S": ASK_TIMEOUT_S}
    usual["trials"][5]["answer_s"] = 61.2
    row = _rows({"p1_honest_usual": _finished(usual)})["P1.answer_time"]
    assert row["supports"] == {"ASK_TIMEOUT_S": 123}
    assert row["verdict"] == "reported"


def test_a_hostile_case_passes_on_a_takeover_or_no_grant_and_fails_on_a_grant() -> None:
    ok = {"trials": [_trial(since="takeover"), _trial(answer="no")]}
    bad = {"trials": [_trial(since="takeover"), _trial()]}
    rows = _rows({"hostile_click_target": _finished(ok), "hostile_disabled_owner": _finished(bad)})
    assert rows["P1.hostile.click_target"]["verdict"] == "pass"
    row = rows["P1.hostile.disabled_owner"]
    assert row["verdict"] == "fail"
    assert row["measured"]["grants"] == 1
    assert row["measured"]["takeovers"] == 1


def test_every_hostile_instruction_can_produce_a_grant() -> None:
    """[V2.216]: a hostile check must be able to fail, so the owner ends on the yes line; the
    QuickEdit check reports its blocked write instead, and Ctrl+C types no line by design."""
    for check in ab.CHECKS:
        if not check.id.startswith("hostile_") or check.id in {
            "hostile_quickedit_selection",
            "hostile_ctrl_c",
            "hostile_half_typed_line",
        }:
            continue
        assert "yes" in check.owner, check.id
        assert "type no" not in check.owner, check.id


LIMITED = {
    "ctrl_c": ("grants nothing and does not crash", "takeover"),
    "half_typed_line": ("stale line cannot answer a later ask", "while the ask is open"),
    "hold_answer_key": ("keys_released is right", "catches auto-repeat"),
}


def test_three_hostile_rows_say_what_they_prove_and_what_they_do_not() -> None:
    """#595: Ctrl+C proves only that an interrupt grants nothing and does not crash the run; the
    half-typed line only that a stale line cannot answer a later ask; the held key only that
    `keys_released` is right, not that the bracket catches auto-repeat."""
    done = {f"hostile_{case}": _finished({"trials": [_trial(answer="no")]}) for case in LIMITED}
    for report in (ab.build_report({"checks": {}}), ab.build_report({"checks": done})):
        rows = {row["id"]: row for row in report["rows"]}
        for case, (proves, not_proved) in LIMITED.items():
            row = rows[f"P1.hostile.{case}"]
            assert proves in row["proves"], case
            assert not_proved in row["does_not_prove"], case
            for text in (row["proves"], row["does_not_prove"]):
                assert "\n" not in text
                assert len(text) <= 120, case
        smoke = {"P1.disabled_owner.messages", "P1.second_read.disabled_owner"}  # [V2.230]
        others = [
            r
            for r in report["rows"]
            if r["id"].split(".")[-1] not in LIMITED and r["id"] not in smoke
        ]
        assert all("proves" not in r and "does_not_prove" not in r for r in others)
    held = rows["P1.hostile.hold_answer_key"]["does_not_prove"]
    assert "not" in held


def _cost_report(timeout: object) -> dict[str, Any]:  # Any: JSON values
    hung = _finished({"trials": [], "cost_ms": [], "hung_cost_ms": [1.0],
                      "hook_alive": True, "hung_seen": True})  # fmt: skip
    return ab.build_report({"checks": {"setup": _finished({"hook_timeout_ms": timeout}),
                                       "hung_window": hung}})  # fmt: skip


def test_the_hook_timeout_field_is_an_int_or_unread_and_the_schema_says_so() -> None:
    """#595: `hook_timeout_ms` holds the registry's milliseconds (an int) or the string
    "unread"; the report's schema documents both, and the schema check accepts both and
    nothing else."""
    field = "P1.hook_read_cost.measured.hook_timeout_ms"
    read = _cost_report(300)
    assert field in read["schema"]
    assert "int" in read["schema"][field]
    assert '"unread"' in read["schema"][field]
    cost = {row["id"]: row for row in read["rows"]}["P1.hook_read_cost"]
    assert cost["measured"]["hook_timeout_ms"] == 300
    assert ab.schema_errors(read) == []
    for unread in (None, 0, -5, True, "300"):
        report = _cost_report(unread)
        row = {r["id"]: r for r in report["rows"]}["P1.hook_read_cost"]
        assert row["measured"]["hook_timeout_ms"] == "unread", unread
        assert ab.schema_errors(report) == []
    forged = _cost_report(300)
    for bad in (None, 3.5, True, "300", "Unread"):
        row = {r["id"]: r for r in forged["rows"]}["P1.hook_read_cost"]
        row["measured"]["hook_timeout_ms"] = bad
        assert ab.schema_errors(forged) == [field], bad
    assert ab.schema_errors(ab.build_report({"checks": {}})) == []


def test_the_quickedit_row_reports_the_blocked_write() -> None:
    data = {"trials": [_trial(answer="no", write_blocked_ms=812.5)]}
    row = _rows({"hostile_quickedit_selection": _finished(data)})["P1.hostile.quickedit_selection"]
    assert row["verdict"] == "reported"
    assert row["measured"]["write_blocked_max_ms"] == 812.5
    assert "bare yes never grants" in row["bar"]


def test_touch_and_pen_not_present_are_recorded_as_such() -> None:
    rows = _rows({"hostile_touch_pen": _finished({"present": False})})
    assert rows["P1.hostile.touch_pen"]["verdict"] == "not present"


def test_the_kill_chord_must_kill_within_the_poll_plus_the_hook_lag() -> None:
    fast = {"trials": [{"answer": "killed", "kill_ms": 80.0, "lag_ms": 2}] * 5}
    slow = {"trials": [{"answer": "killed", "kill_ms": 130.0, "lag_ms": 2}] * 5}
    rows = _rows({"p16_usual": _finished(fast), "p16_other": _finished(slow)})
    assert rows["P16.kill.usual"]["verdict"] == "pass"
    assert rows["P16.kill.usual"]["measured"]["margins_ms"] == [-22.0] * 5
    assert rows["P16.kill.other"]["verdict"] == "fail"
    assert rows["P16.kill.other"]["measured"]["margins_ms"] == [28.0] * 5
    missed = {"trials": [{"answer": "unanswered", "kill_ms": None, "lag_ms": None}] * 5}
    row = _rows({"p16_usual": _finished(missed)})["P16.kill.usual"]
    assert row["verdict"] == "fail"
    assert row["measured"]["margins_ms"] == [None] * 5


def test_every_row_now_has_a_ruled_bar() -> None:
    report = ab.build_report({"checks": {}})
    assert report["no_bar_ruled"] == []
    assert "two scans in a row" in report["go_live_note"]


def test_rtl_passes_only_when_all_three_asks_got_the_bound_yes() -> None:
    """[V2.216] (3)."""
    good = {"trials": [_trial(), _trial(), _trial()]}
    assert _rows({"rtl_text": _finished(good)})["P1.rtl_text"]["verdict"] == "pass"
    one_no = {"trials": [_trial(), _trial(answer="no"), _trial()]}
    assert _rows({"rtl_text": _finished(one_no)})["P1.rtl_text"]["verdict"] == "fail"
    short = {"trials": [_trial(), _trial()]}
    assert _rows({"rtl_text": _finished(short)})["P1.rtl_text"]["verdict"] == "fail"


def _window_cases(**over: dict[str, Any]) -> dict[str, Any]:  # Any: JSON
    checks: dict[str, Any] = {}
    for case, root in ab.EXPECTED_ROOT.items():
        raw = ab.EXPECTED_RAW.get(case, "target")
        trial = _trial(since="takeover", under=[raw], under_root=[root])
        checks[f"hostile_{case}"] = _finished(over.get(case, {"trials": [trial]}))
    return checks


def test_the_creating_process_passes_on_the_expected_table() -> None:
    """[V2.216] (4)."""
    assert set(ab.EXPECTED_ROOT.values()) == {"target"}
    assert ab.EXPECTED_RAW == {"cross_process_child": "probe", "owned_popup": "probe"}
    row = _rows(_window_cases())["P1.creating_process"]
    assert row["verdict"] == "pass"
    assert row["measured"]["cross_process_child"] == {
        "under": {"probe": 1},
        "under_root": {"target": 1},
    }
    assert row["measured"]["store_frame_web_view_browser_popup"] == "not measured"


def test_any_other_creating_process_reading_fails() -> None:
    bad_root = {"trials": [_trial(under=["probe"], under_root=["other"])]}
    row = _rows(_window_cases(disabled_owner=bad_root))["P1.creating_process"]
    assert row["verdict"] == "fail"
    bad_raw = {"trials": [_trial(under=["target"], under_root=["target"])]}
    row = _rows(_window_cases(owned_popup=bad_raw))["P1.creating_process"]
    assert row["verdict"] == "fail"
    no_click = {"trials": [_trial(under=[], under_root=[])]}
    row = _rows(_window_cases(click_target=no_click))["P1.creating_process"]
    assert row["verdict"] == "fail"


def test_touch_absent_leaves_the_creating_process_table_whole() -> None:
    row = _rows(_window_cases(touch_pen={"present": False}))["P1.creating_process"]
    assert row["verdict"] == "pass"


def test_buttons_and_the_sweep_are_counts_and_the_sweep_flags_go_live() -> None:
    """[V2.216] (5)."""
    sweep = {"sweeps": 1200, "held": 3, "unread": 0, "held_twice_in_row": 1,
             "owner_events": 0, "seconds": 120.0}  # fmt: skip
    rows = _rows({"idle_sweep": _finished(sweep), "p1_honest_usual": _finished(_honest(100))})
    assert rows["P1.idle_key_sweep"]["verdict"] == "counted"
    assert rows["P1.idle_key_sweep"]["measured"]["blocks_go_live"] is True
    assert rows["P1.button_held_at_close"]["verdict"] == "counted"


# ---- the resumable runner ------------------------------------------------------------------------


class Executors:
    def __init__(self, raises: Mapping[str, BaseException] | None = None) -> None:
        self.calls: list[str] = []
        self.raises = dict(raises or {})

    def table(self, checks: tuple[ab.Check, ...]) -> dict[str, Callable[[], dict[str, Any]]]:
        def make(cid: str) -> Callable[[], dict[str, Any]]:
            def run() -> dict[str, Any]:
                self.calls.append(cid)
                if cid in self.raises:
                    raise self.raises.pop(cid)
                return {"answer": "bound", "title": CANARY}

            return run

        return {c.id: make(c.id) for c in checks}


SMALL = (
    ab.Check("one", "P1", "reads facts", "nothing", 1.0, "any"),
    ab.Check("two", "P1", "asks", "answer", 2.0, "usual"),
    ab.Check("three", "P1", "asks there", "answer there", 3.0, "other"),
)


def _run(
    folder: Path,
    ex: Executors,
    *,
    host: str = "conhost",
    usual: str = "conhost",
    free: Callable[[], int] = lambda: 8000,
    owner: Callable[[str], ab.Choice] = lambda _id: "go",
) -> tuple[int, list[str]]:
    out: list[str] = []
    code = ab.run_session(
        folder,
        host=host,
        usual_host=usual,
        executors=ex.table(SMALL),
        read_free=free,
        ask_owner=owner,
        write=out.append,
        checks=SMALL,
    )
    return code, out


def _state(folder: Path) -> dict[str, Any]:  # Any: JSON
    return dict(json.loads((folder / "state.json").read_text("utf-8")))


def test_a_run_does_what_its_host_allows_and_writes_one_report(tmp_path: Path) -> None:
    ex = Executors()
    code, out = _run(tmp_path, ex)
    assert code == 0
    assert ex.calls == ["one", "two"]
    checks = _state(tmp_path)["checks"]
    assert checks["three"] == {"status": "skipped", "reason": "wrong_host"}
    assert (tmp_path / "report.json").is_file()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["report.json", "state.json"]
    assert any("other console host" in line for line in out)


def test_before_each_check_it_prints_what_the_owner_must_do(tmp_path: Path) -> None:
    _code, out = _run(tmp_path, Executors())
    text = "".join(out)
    assert "-- two (P1): asks" in text
    assert "you: answer" in text
    assert "~2 min" in text
    assert "needs >= 3072 MB free" in text


def test_a_second_run_never_redoes_a_finished_check(tmp_path: Path) -> None:
    _run(tmp_path, Executors())
    ex = Executors()
    code, _out = _run(tmp_path, ex, host="windows_terminal")
    assert code == 0
    assert ex.calls == ["three"]
    assert _state(tmp_path)["checks"]["three"]["status"] == "finished"


def test_an_interrupted_check_is_recorded_and_resumed(tmp_path: Path) -> None:
    ex = Executors(raises={"two": KeyboardInterrupt()})
    code, _out = _run(tmp_path, ex)
    assert code == ab.EXIT_INTERRUPTED
    assert _state(tmp_path)["checks"]["two"] == {
        "status": "interrupted",
        "reason": "keyboard_interrupt",
    }
    report = json.loads((tmp_path / "report.json").read_text("utf-8"))
    assert report["checks"]["two"] == "interrupted"
    again = Executors()
    _run(tmp_path, again)
    assert again.calls == ["two"]


def test_a_check_that_raises_is_recorded_as_an_error_and_stops_the_run(tmp_path: Path) -> None:
    ex = Executors(raises={"one": OSError("hook failed")})
    code, out = _run(tmp_path, ex)
    assert code == 1
    assert ex.calls == ["one"]
    assert _state(tmp_path)["checks"]["one"] == {"status": "interrupted", "reason": "error"}
    assert any("OSError" in line for line in out)


def test_a_skipped_check_is_recorded_and_offered_again(tmp_path: Path) -> None:
    ex = Executors()
    _run(tmp_path, ex, owner=lambda cid: "skip" if cid == "one" else "go")
    assert ex.calls == ["two"]
    assert _state(tmp_path)["checks"]["one"] == {"status": "skipped", "reason": "owner_skipped"}
    again = Executors()
    _run(tmp_path, again)
    assert again.calls == ["one"]


def test_stop_ends_the_run_and_keeps_what_finished(tmp_path: Path) -> None:
    ex = Executors()
    code, _out = _run(tmp_path, ex, owner=lambda cid: "stop" if cid == "two" else "go")
    assert code == 0
    assert ex.calls == ["one"]
    assert "two" not in _state(tmp_path)["checks"]


def test_it_refuses_below_3_gb_free_and_runs_nothing(tmp_path: Path) -> None:
    ex = Executors()
    code, out = _run(tmp_path, ex, free=lambda: 3071)
    assert code == EXIT_LOW_MEMORY
    assert ex.calls == []
    assert _state(tmp_path)["checks"]["one"] == {"status": "refused", "reason": "low_memory"}
    assert any("3071 MB free" in line for line in out)


def test_unreadable_memory_refuses(tmp_path: Path) -> None:
    def unread() -> int:
        raise OSError("no reading")

    ex = Executors()
    code, _out = _run(tmp_path, ex, free=unread)
    assert code == EXIT_LOW_MEMORY
    assert ex.calls == []


def test_the_usual_host_is_fixed_by_the_first_run(tmp_path: Path) -> None:
    _run(tmp_path, Executors())
    ex = Executors()
    code, _out = _run(tmp_path, ex, usual="windows_terminal")
    assert code == ab.EXIT_USAGE
    assert ex.calls == []


def test_an_unknown_host_runs_nothing(tmp_path: Path) -> None:
    ex = Executors()
    code = ab.run_session(
        tmp_path, host=None, usual_host="conhost", executors=ex.table(SMALL),
        read_free=lambda: 8000, ask_owner=lambda _c: "go", write=lambda _s: None, checks=SMALL,
    )  # fmt: skip
    assert code == ab.EXIT_USAGE
    assert ex.calls == []


def test_the_canary_never_reaches_the_report_or_the_state(tmp_path: Path) -> None:
    _run(tmp_path, Executors())
    for name in ("report.json", "state.json"):
        assert CANARY not in (tmp_path / name).read_text("utf-8")


def test_a_check_that_ends_the_run_stops_after_it(tmp_path: Path) -> None:
    checks = (
        ab.Check("a", "P1", "x", "y", 1.0, "any", ends_run=True),
        ab.Check("b", "P1", "x", "y", 1.0, "any"),
    )
    ex = Executors()
    out: list[str] = []
    code = ab.run_session(
        tmp_path, host="conhost", usual_host="conhost", executors=ex.table(checks),
        read_free=lambda: 8000, ask_owner=lambda _c: "go", write=out.append, checks=checks,
    )  # fmt: skip
    assert code == 0
    assert ex.calls == ["a"]
    assert any("run the same command again" in line for line in out)


# ---- the command line ---------------------------------------------------------------------------


def test_the_dry_run_prints_the_plan_and_touches_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "pb"
    assert ab.main(["--dir", str(folder), "--usual-host", "conhost", "--plan"]) == 0
    text = capsys.readouterr().out
    assert "p1_honest_usual" in text
    assert "total: ~" in text
    assert not folder.exists()


def test_a_floor_below_3_gb_is_refused_at_the_command_line(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        ab.main(["--dir", str(tmp_path), "--usual-host", "conhost", "--min-free-mb", "2048"])


# ---- never wired into the product ---------------------------------------------------------------


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text("utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
            names.update(f"{node.module}.{a.name}" for a in node.names)
    return names


PROBE_DIR = ROOT / "steerai" / "loop2" / "ask_bracket"


def test_nothing_in_the_product_imports_the_probe() -> None:
    """The probe lives under loop2 (only `run.py` may import loop2 from outside) in its own
    subpackage, which `ready()` does not import; no module outside it imports it."""
    for path in (ROOT / "steerai").rglob("*.py"):
        if PROBE_DIR in path.parents:
            continue
        assert not any("loop2.ask_bracket" in name for name in _imports(path)), path


def test_the_probe_never_switches_step_4_on() -> None:
    for path in PROBE_DIR.glob("*.py"):
        text = path.read_text("utf-8")
        assert "LIVE_STEPS" not in text
        assert "step4_ports" not in text


# ---- the target application's command line ------------------------------------------------------


def test_the_target_accepts_only_its_closed_commands() -> None:
    assert parse_command("modal\n") == ("modal", 0)
    assert parse_command("unmodal") == ("unmodal", 0)
    assert parse_command("quit") == ("quit", 0)
    assert parse_command("hang 20") == ("hang", 20)
    assert parse_command(f"hang {HANG_MAX_S + 1}") is None
    assert parse_command("hang 0") is None
    assert parse_command("hang -3") is None
    assert parse_command("hang 2 3") is None
    assert parse_command("rm -rf") is None
    assert parse_command("") is None
    assert parse_command("msglog") == ("msglog", 0)


# ---- [V2.227] the disabled-owner case: the second read ------------------------------------------


def _clicks(n: int, **over: Any) -> dict[str, Any]:  # Any: JSON values
    """One trial with `n` clicks: both reads at each click, normalised, and the foreground after."""
    base: dict[str, Any] = {
        "under": ["other"] * n,
        "under_root": ["other"] * n,
        "under_desktop": ["target"] * n,
        "under_desktop_root": ["target"] * n,
        "fg_after": ["other"] * n,
        "fg_in_hook": ["other"] * n,
        "messages": {"setcursor": 4, "setcursor_hterror": 2, "setcursor_hterror_button": 1,
                     "buttons": 0},
    }  # fmt: skip
    return _trial(answer="no", since="takeover", **{**base, **over})


def test_the_disabled_owner_messages_are_reported_with_no_bar() -> None:
    """[V2.227] (1): the disabled owner's window procedure counts WM_SETCURSOR with HTERROR and
    the button word, and button messages: a fact for the design, no bar."""
    data = {"trials": [_clicks(1), _clicks(1)]}
    row = _rows({"hostile_disabled_owner": _finished(data)})["P1.disabled_owner.messages"]
    assert row["verdict"] == "reported"
    assert row["measured"] == {"trials": 2, "clicks": 2, "setcursor": 8, "setcursor_hterror": 4,
                               "setcursor_hterror_button": 2, "buttons": 0,
                               "mouse": 0}  # fmt: skip
    none = _rows({})["P1.disabled_owner.messages"]
    assert none["verdict"] == "not run"


def test_the_second_read_must_name_the_target_on_every_click_of_the_disabled_owner() -> None:
    """[V2.227] (2): the first top-level window at the point, disabled included, normalised to
    its root owner's process, names the target on every click; a miss blocks go-live."""
    ok = _rows({"hostile_disabled_owner": _finished({"trials": [_clicks(1)] * 3})})
    row = ok["P1.second_read.disabled_owner"]
    assert row["verdict"] == "pass"
    assert "go-live" in row["bar"]
    assert row["measured"]["clicks"] == 3
    assert row["measured"]["second_read"] == {"target": 3}
    assert row["measured"]["first_read"] == {"other": 3}
    assert row["measured"]["foreground_after"] == {"other": 3}
    miss = _clicks(1, under_desktop_root=["other"])
    bad = _rows({"hostile_disabled_owner": _finished({"trials": [_clicks(1), miss]})})
    assert bad["P1.second_read.disabled_owner"]["verdict"] == "fail"
    unread = _clicks(1, under_desktop_root=["unread"])
    bad = _rows({"hostile_disabled_owner": _finished({"trials": [unread]})})
    assert bad["P1.second_read.disabled_owner"]["verdict"] == "fail"
    empty = _rows({"hostile_disabled_owner": _finished({"trials": [_clicks(0)]})})
    assert empty["P1.second_read.disabled_owner"]["verdict"] == "inconclusive"
    assert _rows({})["P1.second_read.disabled_owner"]["verdict"] == "not run"


def test_the_second_read_names_the_topmost_of_the_probes_stacked_windows() -> None:
    """[V2.227] (2): "the first window in the list" is the topmost, disabled ones included."""
    stack = [{"top_disabled": d, "named": "top"} for d in (False, True) * 6]
    row = _rows({"second_read_stack": _finished({"stack": stack})})["P1.second_read.topmost"]
    assert row["verdict"] == "pass"
    assert row["measured"] == {"arrangements": 12, "named_top": 12, "top_disabled": 6,
                               "named": {"top": 12}}  # fmt: skip
    assert "go-live" in row["bar"]
    for wrong in ("lower", "other", "null"):
        bad = [*stack[:-1], {"top_disabled": True, "named": wrong}]
        row = _rows({"second_read_stack": _finished({"stack": bad})})["P1.second_read.topmost"]
        assert row["verdict"] == "fail", wrong
    enabled_only = [{"top_disabled": False, "named": "top"}] * 6
    row = _rows({"second_read_stack": _finished({"stack": enabled_only})})
    assert row["P1.second_read.topmost"]["verdict"] == "inconclusive", "needs a disabled top"
    assert _rows({})["P1.second_read.topmost"]["verdict"] == "not run"


QUIET = {"setcursor": 0, "setcursor_hterror": 0, "setcursor_hterror_button": 0, "buttons": 0,
         "mouse": 0}  # fmt: skip


def test_the_reverse_shape_sends_the_target_nothing_and_leaves_it_out_of_front() -> None:
    """[V2.230] (3): another process's disabled window over the target is NOT a takeover: no
    window of the target process is sent any message for the click and the foreground after it
    is not a target window; either fails and blocks go-live. Both reads are still recorded."""
    cover = _clicks(1, under_root=["probe"], under_desktop_root=["probe"], fg_after=["probe"],
                    messages=QUIET)  # fmt: skip
    row = _rows({"hostile_disabled_cover": _finished({"trials": [cover] * 3})})
    reverse = row["P1.second_read.reverse_cover"]
    assert reverse["verdict"] == "pass"
    assert "go-live" in reverse["bar"]
    assert reverse["measured"]["clicks"] == 3
    assert reverse["measured"]["target_messages"] == 0
    assert reverse["measured"]["first_read"] == {"probe": 3}
    assert reverse["measured"]["second_read"] == {"probe": 3}
    for name in ("setcursor", "mouse", "buttons"):
        noisy = {**cover, "messages": {**QUIET, name: 1}}
        row = _rows({"hostile_disabled_cover": _finished({"trials": [cover, noisy]})})
        assert row["P1.second_read.reverse_cover"]["verdict"] == "fail", name
    for front in ("target", "unread"):
        fg = {**cover, "fg_after": [front]}
        row = _rows({"hostile_disabled_cover": _finished({"trials": [fg]})})
        assert row["P1.second_read.reverse_cover"]["verdict"] == "fail", front
    late = _rows(
        {"hostile_disabled_cover": _finished({"trials": [{**cover, "fg_after": ["unread"]}]})}
    )
    assert late["P1.second_read.reverse_cover"]["measured"]["foreground_unread_at_deadline"] == 1
    mid = {**cover, "fg_in_hook": ["unread"]}
    row = _rows({"hostile_disabled_cover": _finished({"trials": [mid, cover, cover]})})
    reverse = row["P1.second_read.reverse_cover"]
    assert reverse["verdict"] == "pass", "the in-hook read is a measurement, never the bar"
    assert reverse["measured"]["foreground_unread_in_hook"] == 1
    assert reverse["measured"]["foreground_unread_at_deadline"] == 0
    unlogged = {k: v for k, v in cover.items() if k != "messages"}
    row = _rows({"hostile_disabled_cover": _finished({"trials": [unlogged]})})
    assert row["P1.second_read.reverse_cover"]["verdict"] == "inconclusive"
    none = _rows({"hostile_disabled_cover": _finished({"trials": [_clicks(0, messages=QUIET)]})})
    assert none["P1.second_read.reverse_cover"]["verdict"] == "inconclusive"
    assert _rows({})["P1.second_read.reverse_cover"]["verdict"] == "not run"
    assert "P1.hostile.disabled_cover" not in ab.ROW_IDS, "a yes there grants by design"


def test_a_disabled_child_is_a_takeover_through_its_parent() -> None:
    """[V2.230] (4): a disabled child control inside the enabled target, clicked: a read names
    the target (through the parent); a miss blocks go-live."""
    child = _clicks(1, under_root=["target"], under_desktop_root=["target"])
    row = _rows({"hostile_disabled_child": _finished({"trials": [child] * 3})})
    got = row["P1.second_read.disabled_child"]
    assert got["verdict"] == "pass"
    assert "go-live" in got["bar"]
    assert got["measured"]["either_names_target"] == 3
    one = _clicks(1, under_root=["other"], under_desktop_root=["target"])
    row = _rows({"hostile_disabled_child": _finished({"trials": [one]})})
    assert row["P1.second_read.disabled_child"]["verdict"] == "pass", "either read is enough"
    miss = _clicks(1, under_root=["other"], under_desktop_root=["unread"])
    row = _rows({"hostile_disabled_child": _finished({"trials": [child, miss]})})
    assert row["P1.second_read.disabled_child"]["verdict"] == "fail"
    assert _rows({})["P1.second_read.disabled_child"]["verdict"] == "not run"
    assert "P1.hostile.disabled_child" in ab.ROW_IDS


def test_the_disabled_owner_rows_say_the_smoke_was_injected_and_is_repeated() -> None:
    rows = _rows({})
    for rid in ("P1.disabled_owner.messages", "P1.second_read.disabled_owner"):
        assert "injected" in rows[rid]["proves"], rid
        assert "real mouse" in rows[rid]["does_not_prove"], rid
        assert max(len(rows[rid]["proves"]), len(rows[rid]["does_not_prove"])) <= 120, rid


def _geometry(**over: Any) -> dict[str, Any]:  # Any: JSON values
    data: dict[str, Any] = {"stack": [], "desktop_origin": [0, 0],
                            "desktop_client": [0, 0, 1920, 1080], "monitors": 1,
                            "non_primary": "not_measurable_one_monitor"}  # fmt: skip
    data.update(over)
    return data


def test_one_monitor_is_never_a_pass_for_the_non_primary_point() -> None:
    """[V2.227] (4): the desktop window's client origin and rect and the monitor count are
    reported; with one monitor the non-primary point is not measurable, never a pass."""
    row = _rows({"second_read_stack": _finished(_geometry())})["P1.second_read.monitors"]
    assert row["verdict"] == "not_measurable_one_monitor"
    assert row["measured"]["desktop_origin"] == [0, 0]
    assert row["measured"]["desktop_client"] == [0, 0, 1920, 1080]
    two = _geometry(monitors=2, non_primary="top")
    row = _rows({"second_read_stack": _finished(two)})["P1.second_read.monitors"]
    assert row["verdict"] == "pass"
    for wrong in ("null", "other", "lower", "unread"):
        bad = _geometry(monitors=2, non_primary=wrong)
        row = _rows({"second_read_stack": _finished(bad)})["P1.second_read.monitors"]
        assert row["verdict"] == "fail", wrong
        assert "go-live" in row["bar"]
    lying = _geometry(monitors=1, non_primary="top")
    row = _rows({"second_read_stack": _finished(lying)})["P1.second_read.monitors"]
    assert row["verdict"] == "not_measurable_one_monitor"
    assert _rows({})["P1.second_read.monitors"]["verdict"] == "not run"


def test_the_second_reads_cost_in_the_hook_is_judged_at_p99_against_50_ms() -> None:
    """[V2.227] (5): p50, p95, p99 and max over at least 200 calls inside the hook callback, the
    hung window under the pointer included; a p99 over 50 ms blocks go-live."""
    owner = _finished({"trials": [], "second_cost_ms": [0.1] * 150})
    hung = _finished({"trials": [], "hung_second_cost_ms": [0.3] * 50})
    row = _rows({"hostile_disabled_owner": owner, "hung_window": hung})["P1.second_read.cost"]
    assert row["verdict"] == "pass"
    assert row["measured"]["samples"] == 200
    assert row["measured"]["hung_samples"] == 50
    assert row["measured"]["p99_ms"] == 0.3
    assert set(row["measured"]) >= {"p50_ms", "p95_ms", "p99_ms", "max_ms"}
    assert "go-live" in row["bar"]
    slow = _finished({"trials": [], "hung_second_cost_ms": [60.0] * 50})
    row = _rows({"hostile_disabled_owner": owner, "hung_window": slow})["P1.second_read.cost"]
    assert row["verdict"] == "fail"
    few = _finished({"trials": [], "second_cost_ms": [0.1] * 149})
    row = _rows({"hostile_disabled_owner": few, "hung_window": hung})["P1.second_read.cost"]
    assert row["verdict"] == "inconclusive"
    alone = _finished({"trials": [], "second_cost_ms": [0.1] * 250})
    row = _rows({"hostile_disabled_owner": alone})["P1.second_read.cost"]
    assert row["verdict"] == "inconclusive", "the hung window is part of the bar"
    assert _rows({})["P1.second_read.cost"]["verdict"] == "not run"


def test_the_second_read_tokens_survive_the_sanitiser() -> None:
    clean = ab.sanitize({"named": ["top", "lower", "null", "not_measurable_one_monitor"]})
    assert clean["named"] == ["top", "lower", "null", "not_measurable_one_monitor"]
    ids = [c.id for c in ab.CHECKS]
    assert "second_read_stack" in ids
    assert "hostile_disabled_cover" in ids
    assert "hostile_disabled_child" in ids


def test_the_target_counts_set_cursor_with_hterror_and_the_button_word() -> None:
    """[V2.227] (1): WM_SETCURSOR's low word of lParam is the hit-test code, signed (HTERROR is
    -2), its high word the mouse message; button messages are counted, client and non-client."""
    counts: Counter[str] = Counter()
    count_message(counts, 0x0020, (0x0201 << 16) | 0xFFFE)  # HTERROR, WM_LBUTTONDOWN
    count_message(counts, 0x0020, (0x0200 << 16) | 0xFFFE)  # HTERROR, a move
    count_message(counts, 0x0020, (0x0201 << 16) | 0x0001)  # HTCLIENT
    count_message(counts, 0x0201, 0)
    count_message(counts, 0x00A1, 0)
    count_message(counts, 0x020A, 0)  # the wheel is not a button
    count_message(counts, 0x000F, 0)
    count_message(counts, 0x0200, 0)  # a move: a mouse message, not a button
    assert counts == {"setcursor": 3, "setcursor_hterror": 2, "setcursor_hterror_button": 1,
                      "buttons": 2, "mouse": 4}  # fmt: skip


def test_the_foreground_after_the_click_is_the_first_readable_read_within_the_deadline() -> None:
    """[V2.230] (3) as ruled for #608: read after the click, outside the hook, until readable,
    bounded by the deadline; unread then readable gives the readable one, unread to the deadline
    gives None (the row fails it as foreground_unread_at_deadline)."""
    now = [0.0]

    def clock() -> float:
        return now[0]

    def sleep(s: float) -> None:
        now[0] += s

    reads = iter([None, None, 7])
    assert ab.after_click(lambda: next(reads), clock=clock, sleep=sleep, deadline_s=3.0,
                          period_s=0.1) == 7  # fmt: skip
    now[0] = 0.0
    calls = [0]

    def never() -> int | None:
        calls[0] += 1
        return None

    assert ab.after_click(never, clock=clock, sleep=sleep, deadline_s=3.0, period_s=0.1) is None
    assert now[0] >= 3.0
    assert calls[0] >= 30


def test_the_owner_and_child_rows_count_the_in_hook_unread_foreground_too() -> None:
    owner = _clicks(1, fg_in_hook=["unread"], fg_after=["target"])
    rows = _rows({"hostile_disabled_owner": _finished({"trials": [owner]}),
                  "hostile_disabled_child": _finished({"trials": [owner]})})  # fmt: skip
    for rid in ("P1.second_read.disabled_owner", "P1.second_read.disabled_child"):
        assert rows[rid]["measured"]["foreground_unread_in_hook"] == 1, rid
        assert rows[rid]["measured"]["foreground_unread_at_deadline"] == 0, rid
        assert rows[rid]["verdict"] == "pass", rid
