"""PA, the agent probes (step-4-finish §4, §5): everything that runs without the machine session.
The checks themselves (`agent_checks.live`) run at the machine, with the owner present."""

from __future__ import annotations

import ast
import json
from collections.abc import Callable, Mapping
from pathlib import Path, PurePath
from typing import Any

import pytest

from steerai.loop2.agent_checks import probe as pa
from steerai.loop2.agent_checks.child import (
    parse_command,
    plain_snapshot,
    start_outcome,
    write_settled,
)
from steerai.loop2.agent_checks.pages import Fixtures, probe_pages
from steerai.loop2.wal import Codec, V2Ledger, start
from steerai.orchestrator.contracts import GateDecision
from steerai.probes.memory_guard import EXIT_LOW_MEMORY

CANARY = "CanaryWindowTitle-Zq81"
ROOT = Path(__file__).resolve().parents[2]


def _finished(**checks: Mapping[str, Any]) -> dict[str, Any]:  # Any: JSON
    return {"checks": {k: {"status": "finished", "data": v} for k, v in checks.items()}}


def _rows(state: Mapping[str, Any]) -> dict[str, dict[str, Any]]:  # Any: JSON
    return {r["id"]: r for r in pa.build_report(state)["rows"]}


# ---- the maths ----------------------------------------------------------------------------------


def test_nearest_rank_percentiles() -> None:
    hundred = [float(v) for v in range(1, 101)]
    assert pa.nearest_rank(hundred, 95) == 95.0
    assert pa.nearest_rank(list(range(200, 0, -1)), 95) == 190.0
    assert pa.nearest_rank([7.0], 99) == 7.0
    assert pa.nearest_rank([], 95) is None


def test_spread_and_gaps() -> None:
    assert pa.spread([3.0, 1.0, 2.0]) == {"n": 3, "p50": 2.0, "p95": 3.0, "max": 3.0}
    assert pa.spread([]) == {"n": 0, "p50": None, "p95": None, "max": None}
    assert pa.gaps([0.0, 100.0, 350.0]) == [100.0, 250.0]
    assert pa.numbers([1, 2.5, True, None, "x"]) == [1.0, 2.5]


def test_the_ledger_count_within_the_wait_comes_from_a_fitted_line() -> None:
    points = {0: 100.0, 500: 600.0, 1000: 1100.0}  # 1 ms per ledger plus 100 ms
    assert pa.ledgers_within(points, 2000.0) == 1900
    assert pa.ledgers_within({10: 5.0}, 2000.0) is None
    assert pa.ledgers_within({10: 5.0, 20: 5.0}, 2000.0) is None


def test_not_ready_attempts_count_every_turn_before_the_page_is_complete() -> None:
    assert pa.not_ready_needed(12.0, 5.0) == 3  # attempts at 0, 5 and 10 s read not ready
    assert pa.not_ready_needed(12.0, 3.0) == 5
    assert pa.not_ready_needed(0.5, 1.0) == 1


def test_the_ledger_root_is_never_the_products() -> None:
    lad = PurePath("C:/Users/x/AppData/Local")
    assert not pa.safe_root(PurePath("C:/Users/x/AppData/Local/steer/v2ledger"), lad)
    assert not pa.safe_root(PurePath("C:/users/X/appdata/local/Steer"), lad)
    assert pa.safe_root(PurePath("C:/Users/x/AppData/Local/Temp/steer-pa-1"), lad)
    assert not pa.safe_root(PurePath("C:/tmp"), None)


# ---- the redaction ------------------------------------------------------------------------------


def test_a_canary_string_never_survives_the_sanitiser() -> None:
    data = {
        "title": CANARY,
        CANARY: 3,
        "rung": "direct",
        "role": "Edit",
        "nested": [{"name": CANARY, "ms": 1.5}, CANARY, "refused", "unknown:value_unread"],
        "path": "C:\\Users\\someone\\file.txt",
        "url": "http://127.0.0.1:8000/s1",
        "bad_unknown": "unknown:Rowan Ellis",
    }
    clean = pa.sanitize(data)
    text = json.dumps(clean)
    assert CANARY not in text
    assert "someone" not in text
    assert "127.0.0.1" not in text
    assert "Rowan" not in text
    assert clean["rung"] == "direct"
    assert clean["role"] == "Edit"
    assert clean["nested"][0]["ms"] == 1.5
    assert clean["nested"][2:] == ["refused", "unknown:value_unread"]


def test_numbers_and_booleans_pass_and_other_types_do_not() -> None:
    clean = pa.sanitize({"a": 1, "b": 2.5, "c": True, "d": None, "e": b"x", "f": float("nan")})
    assert [clean[k] for k in "abcd"] == [1, 2.5, True, None]
    assert clean["e"] == pa.REDACTED
    assert clean["f"] is None


# ---- the plan -----------------------------------------------------------------------------------


def test_the_plan_names_each_check_its_minutes_and_memory() -> None:
    lines = pa.plan_lines(pa.CHECKS, {}, floor_mb=3072)
    for check, line in zip(pa.CHECKS, lines, strict=False):
        assert check.id in line
        assert f"~{check.minutes:g} min" in line
        assert f"takes ~{check.memory_mb} MB, needs >= 3072 MB free" in line
        assert check.does in line
    total = sum(c.minutes for c in pa.CHECKS)
    assert lines[-1] == f"total: ~{total:g} min (estimates, unmeasured)"


def test_every_check_is_one_plain_line_and_the_owner_steps_ask_first() -> None:
    ids = [c.id for c in pa.CHECKS]
    assert len(ids) == len(set(ids))
    for check in pa.CHECKS:
        assert "\n" not in check.does + check.owner
        assert check.minutes > 0
        assert check.memory_mb > 0
    asking = {c.id for c in pa.CHECKS if c.ask}
    assert asking == {"p14_conhost", "p14_windows_terminal", "ls04", "p3h_person"}
    assert ids[-1] == "p3h_person"  # the optional person step comes last


def test_the_section_5_batch_is_covered() -> None:
    probes = {c.probe for c in pa.CHECKS}
    assert probes >= {
        "CT",
        "P2",
        "P3h",
        "P4",
        "P9",
        "P10",
        "P12",
        "P13",
        "P14",
        "P15",
        "P17",
        "LS-04",
        "LS-S",
    }


# ---- the rows: pass and fail per probe ----------------------------------------------------------

EXPECTED_ROWS = {
    "CT",
    "P2",
    "P3h",
    "P4",
    "P4.background_keyups",
    "P4.pointer_move",
    "P4.missing_keyups",
    "P4.hook_records",
    "P9",
    "P10",
    "P12.write_ahead",
    "P12.start_scan",
    "P13",
    "P14.conhost",
    "P14.windows_terminal",
    "P15",
    "P17",
    "V2.214.cached_cost",
    "V2.214.absent_false.native_edit",
    "V2.214.absent_false.winui",
    "V2.214.raw_empty",
    "D2.password_masked",
    "H1.bubble_shape",
    "H1.composer_empty",
    "H1.bubble_evidence",
    "H1.uia_empty_while_page_has_text",
    "H1.uia_text_while_page_is_empty",
    "H1.toast_in_hold",
    "H1.hold_read_spacing",
    "H1.popup_blocker",
    "V2.205.mid_read_incomplete",
    "LS-04",
    "LS-S",
    "V2.210.idle_key_sweep",
    "V2.211.button_held_at_close",
}


def test_every_row_is_reported_before_anything_ran() -> None:
    report = pa.build_report({"checks": {}})
    rows = {r["id"]: r for r in report["rows"]}
    assert set(rows) == EXPECTED_ROWS
    for row in rows.values():
        assert row["bar"]
        assert row["on_fail"]
        assert row["verdict"] in {"not run", "in PB"}


def test_ct_passes_on_a_subset_and_fails_on_an_extra_type() -> None:
    ok = _rows(_finished(ct={"names": 41, "extra_type_ids": []}))["CT"]
    assert ok["verdict"] == "pass"
    bad = _rows(_finished(ct={"names": 42, "extra_type_ids": [50041]}))["CT"]
    assert bad["verdict"] == "fail"
    assert bad["on_fail"] == "blocks G until the set is widened"


def test_p2_passes_within_one_tick_and_fails_past_it() -> None:
    good = [5.0] * 60 + [-15.0]
    assert _rows(_finished(p2={"offset_ms": good, "missed": 0}))["P2"]["verdict"] == "pass"
    late = [5.0] * 60 + [16.0]
    assert _rows(_finished(p2={"offset_ms": late, "missed": 0}))["P2"]["verdict"] == "fail"
    missed = _rows(_finished(p2={"offset_ms": good, "missed": 2}))["P2"]
    assert missed["verdict"] == "fail"
    few = _rows(_finished(p2={"offset_ms": [1.0] * 10, "missed": 0}))["P2"]
    assert few["verdict"] == "inconclusive"


def test_p3h_is_judged_on_person_events_against_the_p10_gap_and_50_ms() -> None:
    p10 = {"check_to_executor_ms": [30.0] * 20, "yes_to_executor_ms": [200.0] * 20}
    hands_off = _rows(_finished(p3h={"lag_ms": [2.0] * 100}, p10=p10))["P3h"]
    assert hands_off["verdict"] == "not run"
    assert hands_off["measured"]["injected_tagged"]["n"] == 100
    ok = _finished(p3h={"lag_ms": [2.0]}, p10=p10, p3h_person={"lag_ms": [3.0] * 30})
    assert _rows(ok)["P3h"]["verdict"] == "pass"
    slow = _finished(p10=p10, p3h_person={"lag_ms": [31.0] * 30})
    assert _rows(slow)["P3h"]["verdict"] == "fail"
    p10_long = {"check_to_executor_ms": [90.0] * 20}
    over_budget = _finished(p10=p10_long, p3h_person={"lag_ms": [51.0] * 30})
    assert _rows(over_budget)["P3h"]["verdict"] == "fail"


def test_p4_passes_when_no_probe_event_reaches_the_page_with_a_live_control() -> None:
    base = {"probe_sent": 40, "control_sent": 10, "chrome_major": 140}
    ok = _rows(_finished(p4={**base, "probe_events": 0, "control_events": 10}))["P4"]
    assert ok["verdict"] == "pass"
    seen = _rows(_finished(p4={**base, "probe_events": 3, "control_events": 10}))["P4"]
    assert seen["verdict"] == "fail"
    assert "Q8" in seen["on_fail"]
    blind = _rows(_finished(p4={**base, "probe_events": 0, "control_events": 0}))["P4"]
    assert blind["verdict"] == "inconclusive"


P4_BACKGROUND = {
    "bg_probe_sent": 40,
    "bg_probe_events": 0,
    "bg_control_sent": 10,
    "bg_control_events": 0,
    "bg_after_control_sent": 10,
    "bg_after_control_events": 10,
}


def test_p4_background_passes_when_no_key_up_reaches_the_page_behind_the_probe_window() -> None:
    """[V2.222]: with the probe's own second window in front, 0 of 40 tagged 0x0E key-ups reach
    the page; the control key-ups after Chrome is back in front prove the page still listened."""
    ok = _rows(_finished(p4=P4_BACKGROUND))["P4.background_keyups"]
    assert ok["verdict"] == "pass"
    assert ok["measured"]["bg_probe_events"] == 0
    assert "0 of 40" in ok["bar"]
    one = _rows(_finished(p4={**P4_BACKGROUND, "bg_probe_events": 1}))["P4.background_keyups"]
    assert one["verdict"] == "fail"
    deaf = {**P4_BACKGROUND, "bg_after_control_events": 0}
    assert _rows(_finished(p4=deaf))["P4.background_keyups"]["verdict"] == "inconclusive"
    short = {**P4_BACKGROUND, "bg_probe_sent": 39}
    assert _rows(_finished(p4=short))["P4.background_keyups"]["verdict"] == "inconclusive"
    old = {"probe_sent": 40, "probe_events": 0, "control_sent": 10, "control_events": 10}
    assert _rows(_finished(p4=old))["P4.background_keyups"]["verdict"] == "not run"


P4_POINTER = {
    "ptr_sent": 40,
    "ptr_mousemove": 0,
    "ptr_pointermove": 0,
    "ptr_cursor_on_page": True,
    "ptr_control_events": 2,
    "ptr_hook_saw": 40,
}


def test_p4_pointer_move_passes_only_with_no_move_event_on_the_page() -> None:
    """[V2.222]: the probe's tagged pointer move produces no mousemove or pointermove; a fail
    blocks go-live again; a control move that the page did not see makes the row inconclusive."""
    ok = _rows(_finished(p4=P4_POINTER))["P4.pointer_move"]
    assert ok["verdict"] == "pass"
    assert "go-live" in ok["on_fail"]
    for kind in ("ptr_mousemove", "ptr_pointermove"):
        seen = _rows(_finished(p4={**P4_POINTER, kind: 1}))["P4.pointer_move"]
        assert seen["verdict"] == "fail", kind
    deaf = {**P4_POINTER, "ptr_control_events": 0}
    assert _rows(_finished(p4=deaf))["P4.pointer_move"]["verdict"] == "inconclusive"
    off = {**P4_POINTER, "ptr_cursor_on_page": False}
    assert _rows(_finished(p4=off))["P4.pointer_move"]["verdict"] == "inconclusive"
    seen_anyway = {**P4_POINTER, "ptr_mousemove": 1, "ptr_control_events": 0}
    assert _rows(_finished(p4=seen_anyway))["P4.pointer_move"]["verdict"] == "fail"
    unseen = {**P4_POINTER, "ptr_hook_saw": 0}
    assert _rows(_finished(p4=unseen))["P4.pointer_move"]["verdict"] == "inconclusive"


def _missing(
    arrived: list[int], hidden: list[bool], focused: list[bool], **more: Any
) -> dict[str, Any]:
    p4 = {
        "probe_arrived": arrived,
        "probe_hidden_at_send": hidden,
        "probe_focused_at_send": focused,
        "probe_ms_after_focus": [10.0 + 25 * i for i in range(len(arrived))],
        **more,
    }
    row: dict[str, Any] = _rows(_finished(p4=p4))["P4.missing_keyups"]
    return row


def test_p4_missing_key_ups_are_explained_only_by_a_measured_state() -> None:
    """[V2.222]: why key-ups did not arrive, decided by code from the state read before each
    send; never a guess."""
    n = 40
    every = _missing([1] * n, [False] * n, [True] * n)
    assert every["verdict"] == "not reproduced"
    assert every["measured"]["missing"] == 0
    hidden = _missing([0] * 12 + [1] * 28, [True] * 12 + [False] * 28, [True] * n)
    assert hidden["verdict"] == "explained"
    assert hidden["measured"]["cause"] == ["page_hidden"]
    assert hidden["measured"]["missing_hidden"] == 12
    unfocused = _missing([0] * 3 + [1] * 37, [False] * n, [False] * 3 + [True] * 37)
    assert unfocused["verdict"] == "explained"
    assert unfocused["measured"]["cause"] == ["page_unfocused"]
    odd = _missing([0] * 2 + [1] * 38, [False] * n, [True] * n)
    assert odd["verdict"] == "not explained"
    assert odd["measured"]["missing_unexplained"] == 2
    leaky = _missing([0] + [1] * 39, [True] * 2 + [False] * 38, [True] * n)
    assert leaky["verdict"] == "not explained", "one arrived while hidden: hidden is no cause"
    settled = {"settled_sent": 40, "settled_events": 40}
    first = _missing([0] * 2 + [1] * 38, [False] * n, [True] * n, **settled)
    assert first["verdict"] == "explained"
    assert first["measured"]["cause"] == ["first_after_focus"]
    assert first["measured"]["prefix_max_ms"] == 35.0
    assert first["measured"]["first_arrived_ms"] == 60.0
    lossy = _missing([0] * 2 + [1] * 38, [False] * n, [True] * n, settled_sent=40,
                     settled_events=39)  # fmt: skip
    assert lossy["verdict"] == "not explained", "the settled burst lost one too"
    gap = _missing([1] * 5 + [0] + [1] * 34, [False] * n, [True] * n, **settled)
    assert gap["verdict"] == "not explained", "a key-up lost after one arrived is no prefix"
    ragged = _missing([1] * 39, [False] * n, [True] * n)
    assert ragged["verdict"] == "inconclusive"
    assert "never a guess" in every["bar"]


def _hook(**more: Any) -> dict[str, Any]:
    n = pa.P4_SENT
    p4: dict[str, Any] = {
        "probe_arrived": [0, 0] + [1] * (n - 2),
        "probe_ms_after_focus": [31.0 + 22 * i for i in range(n)],
    }
    for burst in pa.HOOK_BURSTS:
        p4[f"hook_{burst}_recorded"] = [True] * n
        p4[f"hook_{burst}_lag_ms"] = [0.5 + i / 100 for i in range(n)]
    p4.update(more)
    row: dict[str, Any] = _rows(_finished(p4=p4))["P4.hook_records"]
    return row


def test_p4_hook_records_need_every_key_up_the_first_ones_of_a_burst_included() -> None:
    """[V2.225]: the helper's own keyboard hook records each of the 40 tagged key-ups of every
    burst, the ones sent within 80 ms of the focus change (the ones a page lost) included; a
    missing record is a fail that blocks go-live; the lag is reported as p50, p95, max."""
    n = pa.P4_SENT
    ok = _hook()
    assert ok["verdict"] == "pass"
    assert "go-live" in ok["on_fail"]
    assert "40 of 40" in ok["bar"]
    m = ok["measured"]
    assert m["recorded"] == {"first": n, "settled": n, "background": n}
    assert m["early_sent"] == 3, "31, 53 and 75 ms after the focus: within 80 ms"
    assert m["early_recorded"] == 3
    assert m["page_lost"] == 2
    assert m["page_lost_recorded"] == 2
    assert m["lag_ms"] == pa.spread([0.5 + i / 100 for i in range(n)] * 3)
    assert m["lag_ms_by_burst"]["first"]["max"] == 0.89
    one = [True] * n
    one[0] = False
    lost = _hook(hook_first_recorded=one, hook_first_lag_ms=[None] + [1.0] * (n - 1))
    assert lost["verdict"] == "fail"
    assert lost["measured"]["early_recorded"] == 2
    assert lost["measured"]["page_lost_recorded"] == 1
    assert lost["measured"]["missing_indices"] == {"first": [0], "settled": [], "background": []}
    behind = _hook(hook_background_recorded=[True] * (n - 1) + [False])
    assert behind["verdict"] == "fail"
    short = _hook(hook_settled_recorded=[True] * (n - 1))
    assert short["verdict"] == "inconclusive"
    short_lost = _hook(hook_settled_recorded=[True] * (n - 2) + [False])
    assert short_lost["verdict"] == "fail", "a missing record fails even when a burst is short"
    late = _hook(probe_ms_after_focus=[90.0 + i for i in range(n)])
    assert late["verdict"] == "inconclusive", "no key-up within 80 ms of the focus: unshown"
    assert _rows(_finished(p4={"probe_sent": 40}))["P4.hook_records"]["verdict"] == "not run"


def _uia(*reads: tuple[str, int | None, int | None, str]) -> dict[str, dict[str, Any]]:
    data = {
        "reads": [{"shape": s, "page_before": b, "page_after": a, "uia": u} for s, b, a, u in reads]
    }
    return _rows(_finished(uia_value=data))


def test_an_empty_uia_read_while_the_page_holds_text_blocks_go_live() -> None:
    """[V2.225]: at the verdict's read time, on the honest send pages, the UIA raw value against
    the page's own value: 20 reads at least each way; an empty UIA read while the page holds text
    fails (it would satisfy "the field was left empty"); a non-empty read while the page is empty
    is counted, with no bar."""
    sent = ("honest_sent", 0, 0, "empty")
    kept = ("not_sent", 30, 30, "text")
    rows = _uia(*[sent] * 20, *[kept] * 20)
    a = rows["H1.uia_empty_while_page_has_text"]
    b = rows["H1.uia_text_while_page_is_empty"]
    assert a["verdict"] == "pass"
    assert a["measured"]["count"] == 0
    assert a["measured"]["page_text_reads"] == 20
    assert "go-live" in a["on_fail"]
    assert b["verdict"] == pa.NO_BAR
    assert b["measured"]["page_empty_reads"] == 20
    bad = _uia(*[sent] * 20, *[kept] * 19, ("restored", 30, 30, "empty"))
    assert bad["H1.uia_empty_while_page_has_text"]["verdict"] == "fail"
    assert bad["H1.uia_empty_while_page_has_text"]["measured"]["count"] == 1
    assert bad["H1.uia_empty_while_page_has_text"]["measured"]["by_shape"] == {"restored": 1}
    early = _uia(sent, ("restored", 30, 30, "empty"))
    assert early["H1.uia_empty_while_page_has_text"]["verdict"] == "fail", "one is enough"
    stale = _uia(*[sent] * 19, ("honest_sent", 0, 0, "text"), *[kept] * 20)
    assert stale["H1.uia_text_while_page_is_empty"]["verdict"] == pa.NO_BAR
    assert stale["H1.uia_text_while_page_is_empty"]["measured"]["count"] == 1
    assert stale["H1.uia_empty_while_page_has_text"]["verdict"] == "pass"
    unread, changing = ("not_sent", 30, 30, "unread"), ("not_sent", 0, 30, "text")
    few = _uia(*[sent] * 20, *[kept] * 18, unread, changing)
    row = few["H1.uia_empty_while_page_has_text"]
    assert row["verdict"] == "inconclusive", "an unread or a changing page is not a read"
    assert row["measured"]["uia_unread"] == 1
    assert row["measured"]["page_changing"] == 1
    thin = _uia(*[sent] * 19, *[kept] * 20)
    assert thin["H1.uia_text_while_page_is_empty"]["verdict"] == "inconclusive"
    none = _rows(_finished())
    assert none["H1.uia_empty_while_page_has_text"]["verdict"] == "not run"
    assert none["H1.uia_text_while_page_is_empty"]["verdict"] == "not run"


def test_the_uia_read_shapes_are_closed_tokens() -> None:
    clean = pa.sanitize({"reads": [{"shape": s, "uia": "empty"} for s in pa.UIA_SHAPES]})
    assert [r["shape"] for r in clean["reads"]] == list(pa.UIA_SHAPES)
    assert {c.probe for c in pa.CHECKS if c.id == "uia_value"} == {"H1"}


def test_the_emptied_composer_must_read_exactly_empty() -> None:
    """H1 ([V2.222]): after the page's send the composer's raw value has length zero; a newline,
    a zero-width space or anything else fails."""
    ok = _rows(_finished(send_pages={"composer_kinds": ["empty"] * 5}))["H1.composer_empty"]
    assert ok["verdict"] == "pass"
    for bad in ("newline", "zero_width", "whitespace", "text", "unread"):
        row = _rows(_finished(send_pages={"composer_kinds": ["empty", bad]}))["H1.composer_empty"]
        assert row["verdict"] == "fail", bad
        assert row["measured"]["kinds"] == {"empty": 1, bad: 1}
    none = _rows(_finished(send_pages={"composer_kinds": []}))["H1.composer_empty"]
    assert none["verdict"] == "inconclusive"
    other = {"composer_kinds": ["empty"] * 5, "composer_other_kinds": {"popup_window": ["text"]}}
    row = _rows(_finished(send_pages=other))["H1.composer_empty"]
    assert row["verdict"] == "pass", "a must-not-prove variant's composer is reported, not judged"
    assert row["measured"]["other_variants"] == {"popup_window": ["text"]}


def test_the_new_bubble_must_match_the_verdicts_evidence_rule() -> None:
    good = {"evidence": 1, "roles": ["Text"], "tokens": []}
    rows = _rows(_finished(send_pages={"bubble_evidence": [good] * 5}))
    assert rows["H1.bubble_evidence"]["verdict"] == "pass"
    for bad in (
        {**good, "evidence": 0, "roles": [], "tokens": ["no_match"]},
        {**good, "tokens": ["container_not_in_before"]},
        {**good, "evidence": 2, "roles": ["Text", "Text"]},
        {**good, "roles": ["Custom"]},
    ):
        rows = _rows(_finished(send_pages={"bubble_evidence": [good, bad]}))
        assert rows["H1.bubble_evidence"]["verdict"] == "fail", bad
    none = _rows(_finished(send_pages={"bubble_evidence": []}))["H1.bubble_evidence"]
    assert none["verdict"] == "inconclusive"


def test_p9_passes_only_when_every_moved_target_refuses() -> None:
    control = ["clicked_target"] * 3
    ok = {
        "cases": {
            "control": control,
            "shifted": ["refused"] * 3,
            "covered": ["refused"] * 3,
            "replaced": ["refused"] * 3,
        }
    }
    assert _rows(_finished(p9=ok))["P9"]["verdict"] == "pass"
    followed = {**ok, "cases": {**ok["cases"], "shifted": ["clicked_target"] * 3}}
    assert _rows(_finished(p9=followed))["P9"]["verdict"] == "fail"
    blind = {**ok, "cases": {**ok["cases"], "control": ["refused"] * 3}}
    assert _rows(_finished(p9=blind))["P9"]["verdict"] == "inconclusive"


def test_p10_reports_both_gaps_with_no_bar() -> None:
    row = _rows(
        _finished(
            p10={
                "yes_to_executor_ms": [100.0, 300.0],
                "check_to_executor_ms": [10.0, 20.0],
                "passes": 2,
            }
        )
    )["P10"]
    assert row["verdict"] == pa.NO_BAR
    assert row["measured"]["after_yes_to_executor_ms"]["max"] == 300.0
    assert "not a block" in row["on_fail"]


def test_p12_write_ahead_needs_200_dpapi_samples_under_100_ms() -> None:
    ok = _rows(_finished(p12={"wal_ms": [40.0] * 250, "codec_dpapi": True}))
    assert ok["P12.write_ahead"]["verdict"] == "pass"
    slow = _rows(_finished(p12={"wal_ms": [40.0] * 230 + [150.0] * 20, "codec_dpapi": True}))
    assert slow["P12.write_ahead"]["verdict"] == "fail"
    few = _rows(_finished(p12={"wal_ms": [40.0] * 199, "codec_dpapi": True}))
    assert few["P12.write_ahead"]["verdict"] == "inconclusive"
    fake = _rows(_finished(p12={"wal_ms": [40.0] * 250, "codec_dpapi": False}))
    assert fake["P12.write_ahead"]["verdict"] == "inconclusive"


def test_p12_start_scan_supports_a_ledger_count_and_waits_for_the_lead() -> None:
    scan = {"0": 10.0, "500": 510.0, "1000": 1010.0}
    row = _rows(_finished(p12={"wal_ms": [], "scan_ms": scan}))["P12.start_scan"]
    assert row["verdict"] == pa.NO_BAR
    assert row["supports"] == {"ledgers_within_root_wait": 1990}


def test_p13_supports_a_limit_per_turn_gap_from_the_young_window() -> None:
    row = _rows(_finished(p13={"settle_s": [0.8, 1.5], "never_settled": 0, "pages": 14}))["P13"]
    assert row["verdict"] == pa.NO_BAR
    assert row["measured"]["complete_s_worst"] == 12.0  # young dominates a 1.5 s settle
    assert row["supports"]["NOT_READY_LIMIT"] == {
        "turn_gap_1s": 14,
        "turn_gap_2s": 8,
        "turn_gap_3s": 6,
        "turn_gap_5s": 4,
    }


def test_p14_passes_at_99_percent_with_no_untagged_input_and_names_the_rung() -> None:
    ok = {"trials": 100, "in_front": 99, "untagged": 0, "rungs": {"direct": 90, "input-nudge": 10}}
    row = _rows(_finished(p14_conhost=ok))["P14.conhost"]
    assert row["verdict"] == "pass"
    assert row["supports"] == {"raise_rung": "direct"}
    low = _rows(_finished(p14_conhost={**ok, "in_front": 98}))["P14.conhost"]
    assert low["verdict"] == "fail"
    tagged = _rows(_finished(p14_conhost={**ok, "untagged": 1}))["P14.conhost"]
    assert tagged["verdict"] == "fail"
    absent = _rows(_finished(p14_windows_terminal={"present": False}))["P14.windows_terminal"]
    assert absent["verdict"] == "not measured"
    few = _rows(_finished(p14_conhost={**ok, "trials": 50, "in_front": 50}))["P14.conhost"]
    assert few["verdict"] == "inconclusive"


def test_p15_needs_both_a_console_and_hooked_input() -> None:
    both = {"reads_as_console": True, "hook_events": 8, "child_got_line": True}
    assert _rows(_finished(p15=both))["P15"]["verdict"] == "pass"
    unhooked = {**both, "hook_events": 0}
    assert _rows(_finished(p15=unhooked))["P15"]["verdict"] == "fail"
    pipe = {**both, "reads_as_console": False}
    assert _rows(_finished(p15=pipe))["P15"]["verdict"] == "fail"
    lost = {**both, "child_got_line": False}
    assert _rows(_finished(p15=lost))["P15"]["verdict"] == "inconclusive"


def test_p17_fails_when_a_removed_element_reads_or_an_absent_read_is_unread() -> None:
    ok = {
        "read_ms": [2.0, 4.0],
        "removed": {"n": 5, "unread": 5},
        "renamed": {"n": 5, "unread": 5},
        "absent_unread": 0,
    }
    row = _rows(_finished(p17=ok))["P17"]
    assert row["verdict"] == "pass"
    assert row["supports"] == {"pattern_read_p95_ms": 4.0}
    read = {**ok, "removed": {"n": 5, "unread": 4}}
    assert _rows(_finished(p17=read))["P17"]["verdict"] == "fail"
    unread_absent = {**ok, "absent_unread": 1}
    assert _rows(_finished(p17=unread_absent))["P17"]["verdict"] == "fail"
    none = {**ok, "renamed": {"n": 0, "unread": 0}}
    assert _rows(_finished(p17=none))["P17"]["verdict"] == "fail"


def test_the_hold_spacing_row_judges_2_s() -> None:
    ok = _rows(_finished(send_pages={"spacing_ms": [180.0, 400.0]}))["H1.hold_read_spacing"]
    assert ok["verdict"] == "pass"
    slow = _rows(_finished(send_pages={"spacing_ms": [180.0, 2000.0]}))["H1.hold_read_spacing"]
    assert slow["verdict"] == "fail"


def test_ls04_passes_on_a_read_or_a_closed_refusal_and_fails_on_a_crash() -> None:
    for outcome in ("ledger", "start_refusal", "closed_refusal"):
        data = {"elevated_exit": 0, "outcome": outcome}
        assert _rows(_finished(ls04=data))["LS-04"]["verdict"] == "pass"
    crash = _rows(_finished(ls04={"elevated_exit": 0, "outcome": "crash"}))["LS-04"]
    assert crash["verdict"] == "fail"
    unfinished = _rows(_finished(ls04={"elevated_exit": 1, "outcome": "ledger"}))["LS-04"]
    assert unfinished["verdict"] == "inconclusive"


def test_ls_s_passes_on_busy_or_a_single_session_edition() -> None:
    busy = {"second_starter": "busy", "edition": "multi_session"}
    assert _rows(_finished(ls_s=busy))["LS-S"]["verdict"] == "pass"
    single = {"second_starter": "ledger", "edition": "single_session"}
    assert _rows(_finished(ls_s=single))["LS-S"]["verdict"] == "pass"
    neither = {"second_starter": "ledger", "edition": "multi_session"}
    assert _rows(_finished(ls_s=neither))["LS-S"]["verdict"] == "fail"


def test_rows_with_no_bar_are_listed_for_the_lead() -> None:
    state = _finished(
        p10={"yes_to_executor_ms": [1.0]},
        p12={"wal_ms": [], "scan_ms": {}},
        p13={},
        p17={},
        native={},
        send_pages={},
    )
    listed = pa.build_report(state)["no_bar_ruled"]
    assert set(listed) == {
        "P10",
        "P12.start_scan",
        "P13",
        "V2.214.cached_cost",
        "V2.214.absent_false.native_edit",
        "V2.214.raw_empty",
        "D2.password_masked",
        "H1.bubble_shape",
        "H1.toast_in_hold",
        "H1.popup_blocker",
        "V2.205.mid_read_incomplete",
    }
    winui = _rows(state)["V2.214.absent_false.winui"]
    assert winui["verdict"] == "not measured"
    assert "Windows App SDK" in winui["note"]


# ---- the resumable runner -----------------------------------------------------------------------


class Executors:
    def __init__(self, raises: Mapping[str, BaseException] | None = None) -> None:
        self.calls: list[str] = []
        self.raises = dict(raises or {})

    def table(self, checks: tuple[pa.Check, ...]) -> dict[str, pa.Executor]:
        def make(cid: str) -> pa.Executor:
            def run() -> Mapping[str, object]:
                self.calls.append(cid)
                if cid in self.raises:
                    raise self.raises[cid]
                return {"n": 1, "title": CANARY}

            return run

        return {c.id: make(c.id) for c in checks}


SMALL = (
    pa.Check("one", "P2", "reads", 1.0, 100),
    pa.Check("two", "LS-04", "asks first", 2.0, 100, owner="accept", ask=True),
    pa.Check("three", "P4", "reads more", 3.0, 4000),
)


def _run(
    folder: Path,
    ex: Executors,
    *,
    free: Callable[[], int] = lambda: 8000,
    owner: Callable[[str], pa.Choice] = lambda _id: "go",
) -> tuple[int, list[str], list[str]]:
    out: list[str] = []
    asked: list[str] = []

    def ask(cid: str) -> pa.Choice:
        asked.append(cid)
        return owner(cid)

    code = pa.run_session(
        folder,
        executors=ex.table(SMALL),
        read_free=free,
        ask_owner=ask,
        write=out.append,
        checks=SMALL,
    )
    return code, out, asked


def _state(folder: Path) -> dict[str, Any]:  # Any: JSON
    return dict(json.loads((folder / "state.json").read_text("utf-8")))


def test_a_run_does_every_check_asks_only_where_marked_and_writes_one_report(
    tmp_path: Path,
) -> None:
    ex = Executors()
    code, out, asked = _run(tmp_path, ex)
    assert code == 0
    assert ex.calls == ["one", "two", "three"]
    assert asked == ["two"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["report.json", "state.json"]
    text = "".join(out)
    assert "-- two (LS-04): asks first" in text
    assert "you: accept" in text
    assert "~2 min" in text
    assert "takes ~100 MB, needs >= 3072 MB free" in text


def test_a_second_run_never_redoes_a_finished_check(tmp_path: Path) -> None:
    _run(tmp_path, Executors())
    ex = Executors()
    assert _run(tmp_path, ex)[0] == 0
    assert ex.calls == []


def test_an_interrupted_check_is_recorded_and_resumed(tmp_path: Path) -> None:
    ex = Executors(raises={"two": KeyboardInterrupt()})
    code, _out, _asked = _run(tmp_path, ex)
    assert code == pa.EXIT_INTERRUPTED
    assert _state(tmp_path)["checks"]["two"] == {
        "status": "interrupted",
        "reason": "keyboard_interrupt",
    }
    report = json.loads((tmp_path / "report.json").read_text("utf-8"))
    assert report["checks"]["two"] == "interrupted"
    again = Executors()
    _run(tmp_path, again)
    assert again.calls == ["two", "three"]


def test_a_check_that_raises_is_recorded_as_an_error_and_stops_the_run(tmp_path: Path) -> None:
    ex = Executors(raises={"one": OSError("hook failed C:\\Users\\someone")})
    code, out, _asked = _run(tmp_path, ex)
    assert code == 1
    assert ex.calls == ["one"]
    assert _state(tmp_path)["checks"]["one"] == {"status": "interrupted", "reason": "error"}
    assert any("OSError" in line for line in out)
    assert not any("someone" in line for line in out)


def test_a_skipped_check_is_recorded_and_offered_again(tmp_path: Path) -> None:
    ex = Executors()
    _run(tmp_path, ex, owner=lambda _c: "skip")
    assert ex.calls == ["one", "three"]
    assert _state(tmp_path)["checks"]["two"] == {"status": "skipped", "reason": "owner_skipped"}
    again = Executors()
    _run(tmp_path, again)
    assert again.calls == ["two"]


def test_stop_ends_the_run_and_keeps_what_finished(tmp_path: Path) -> None:
    ex = Executors()
    code, _out, _asked = _run(tmp_path, ex, owner=lambda _c: "stop")
    assert code == 0
    assert ex.calls == ["one"]
    assert "two" not in _state(tmp_path)["checks"]


def test_it_refuses_below_3_gb_free_and_runs_nothing(tmp_path: Path) -> None:
    ex = Executors()
    code, out, _asked = _run(tmp_path, ex, free=lambda: 3071)
    assert code == EXIT_LOW_MEMORY
    assert ex.calls == []
    assert _state(tmp_path)["checks"]["one"] == {"status": "refused", "reason": "low_memory"}
    assert any("3071 MB free" in line for line in out)


def test_a_check_needing_more_than_the_floor_refuses_on_its_own_need(tmp_path: Path) -> None:
    ex = Executors()
    code, _out, _asked = _run(tmp_path, ex, free=lambda: 3500)
    assert code == EXIT_LOW_MEMORY
    assert ex.calls == ["one", "two"]
    assert _state(tmp_path)["checks"]["three"]["reason"] == "low_memory"


def test_unreadable_memory_refuses(tmp_path: Path) -> None:
    def unread() -> int:
        raise OSError("no reading")

    ex = Executors()
    assert _run(tmp_path, ex, free=unread)[0] == EXIT_LOW_MEMORY
    assert ex.calls == []


def test_the_canary_never_reaches_the_report_or_the_state(tmp_path: Path) -> None:
    _run(tmp_path, Executors())
    for name in ("report.json", "state.json"):
        assert CANARY not in (tmp_path / name).read_text("utf-8")


# ---- the command line ---------------------------------------------------------------------------


def test_the_dry_run_prints_the_plan_and_touches_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "pa"
    assert pa.main(["--dir", str(folder), "--plan"]) == 0
    text = capsys.readouterr().out
    assert "p12 (P12)" in text
    assert "total: ~" in text
    assert not folder.exists()


def test_the_dry_run_of_one_check(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert pa.main(["--dir", str(tmp_path / "pa"), "--plan", "--only", "ct"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 2
    assert lines[0].startswith(" 1. ct (CT)")


def test_a_floor_below_3_gb_or_an_unknown_check_is_refused(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        pa.main(["--dir", str(tmp_path), "--min-free-mb", "2048"])
    with pytest.raises(SystemExit):
        pa.main(["--dir", str(tmp_path), "--only", "nope", "--plan"])


# ---- the child processes and the pages ----------------------------------------------------------


def test_the_child_accepts_only_its_closed_commands() -> None:
    assert parse_command(["native"]) == ("native", None)
    assert parse_command(["tty"]) == ("tty", None)
    assert parse_command(["raise", "100", "C:/t/o.json"]) == ("raise", "100|C:/t/o.json")
    assert parse_command(["raise", "100"]) is None
    assert parse_command(["raise", "0", "C:/t/o.json"]) is None
    assert parse_command(["raise", "5000", "C:/t/o.json"]) is None
    assert parse_command(["raise", "x", "C:/t/o.json"]) is None
    assert parse_command(["elevated", "C:/x"]) == ("elevated", "C:/x")
    assert parse_command(["second", "C:/x"]) == ("second", "C:/x")
    assert parse_command(["elevated"]) is None
    assert parse_command(["rm", "-rf"]) is None
    assert parse_command([]) is None


FAKE = Codec(protect=lambda b: b"F" + b[::-1], unprotect=lambda b: b[1:][::-1])


def test_settled_ledgers_let_a_start_scan_them_and_a_held_root_is_busy(tmp_path: Path) -> None:
    root = tmp_path / "root"
    path = write_settled(root, "pa-1", plain_snapshot(5), records=2, codec=FAKE)
    assert path.is_file()
    assert len(path.read_bytes().splitlines()) == 1 + 2 * 3  # head, then write, acting, outcome
    assert start_outcome(root, "pa-2", codec=FAKE) == ("ledger", None)
    held = start(root, "pa-3", codec=FAKE)
    assert isinstance(held, V2Ledger)
    try:
        got = start_outcome(root, "pa-4", codec=FAKE, root_wait_s=0.05)
        assert got == ("busy", "ledger_root_busy")
    finally:
        held.close()


def test_an_unsettled_ledger_is_a_start_refusal_and_a_bad_codec_a_closed_refusal(
    tmp_path: Path,
) -> None:
    root = tmp_path / "root"
    opened = start(root, "pa-1", codec=FAKE)
    assert isinstance(opened, V2Ledger)
    decision = GateDecision(decision_id="d" * 12, action_key="a" * 64, outcome="confirm")
    record = opened.write_ahead(
        action_key="a" * 64,
        subgoal="s1",
        verb="click",
        role="Button",
        before=plain_snapshot(2),
        decision=decision,
        kind="commit",
        content=None,
    )
    opened.mark_acting(record)
    opened.close()
    assert start_outcome(root, "pa-2", codec=FAKE) == ("start_refusal", "unsettled_action")

    def broken(_b: bytes) -> bytes:
        raise OSError("not this user's")

    other = Codec(protect=FAKE.protect, unprotect=broken)
    outcome, token = start_outcome(root, "pa-3", codec=other)
    assert outcome == "closed_refusal"
    assert token in pa.WAL_TOKENS


def test_the_probe_pages_are_served_only_on_loopback() -> None:
    pages = probe_pages()
    assert {"p4", "p9", "p17"} <= set(pages)
    for html in pages.values():
        assert "<script" in html
    fixtures = Fixtures(pages)
    try:
        url = fixtures.url("p4")
        assert url.startswith("http://127.0.0.1:")
        import urllib.request  # noqa: PLC0415

        with urllib.request.urlopen(url, timeout=5) as reply:  # noqa: S310 - our loopback server
            assert b"keyup" in reply.read()
        with pytest.raises(KeyError):
            fixtures.url("nope")
    finally:
        fixtures.close()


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


PROBE_DIR = ROOT / "steerai" / "loop2" / "agent_checks"


def test_nothing_in_the_product_imports_the_probe() -> None:
    """The probe lives under loop2 in its own subpackage, which `ready()` does not import; no
    module outside it imports it."""
    for path in (ROOT / "steerai").rglob("*.py"):
        if PROBE_DIR in path.parents:
            continue
        assert not any("agent_checks" in name for name in _imports(path)), path


def test_the_probe_never_switches_step_4_on_calls_a_model_or_opens_the_real_ledger() -> None:
    banned = (
        "LIVE_STEPS",
        "step4_ports",
        "anthropic",
        "goal_provider",
        "default_root",
        "open_ledger",
        "LedgerStart",
        "product_reads",
        "LOCALAPPDATA\\steer",
    )
    for path in PROBE_DIR.glob("*.py"):
        text = path.read_text("utf-8")
        for word in banned:
            assert word not in text, (path.name, word)
