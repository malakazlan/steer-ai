"""Step 5's probes P1 to P9 (step-5 design section 5, PR 5.0): the pure parts. The plan, the
resumable runner, the memory refusal, the redaction and every report row's rule; the live
measurements are `ladder_probes.live` (Windows, an idle machine) and never run here."""

from __future__ import annotations

import ast
import json
import tempfile
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest

from steerai.loop2 import ladder
from steerai.loop2.ladder_probes import probe as lpr
from steerai.probes.memory_guard import EXIT_LOW_MEMORY

ROOT = Path(__file__).resolve().parents[2]
CANARY = "C:/Users/canary-owner/secret-title typed text https://canary.example/path"


# ---- small pure helpers -------------------------------------------------------------------------


def test_nearest_rank_percentiles() -> None:
    values = [float(v) for v in range(1, 101)]
    assert lpr.nearest_rank(values, 50) == 50.0
    assert lpr.nearest_rank(values, 95) == 95.0
    assert lpr.nearest_rank(values, 99) == 99.0
    assert lpr.nearest_rank([7.0], 95) == 7.0
    assert lpr.nearest_rank([3.0, 1.0, 2.0], 50) == 2.0
    assert lpr.nearest_rank([], 95) is None


def test_a_canary_string_never_survives_the_sanitiser() -> None:
    data = {
        "trials": [{"target": CANARY, "ending": "verified", "n": 3}],
        CANARY: 1,
        "Bad Key": 2,
        "ok_key": [CANARY, "no_effect", 1.5, True, None],
    }
    clean = lpr.sanitize(data)
    assert CANARY not in json.dumps(clean)
    assert clean["trials"] == [{"target": lpr.REDACTED, "ending": "verified", "n": 3}]
    assert "Bad Key" not in clean
    assert clean["ok_key"] == [lpr.REDACTED, "no_effect", 1.5, True, None]


def test_numbers_booleans_and_closed_tokens_pass_and_nothing_else_does() -> None:
    assert lpr.sanitize(float("nan")) is None
    assert lpr.sanitize(float("inf")) is None
    assert lpr.sanitize(b"bytes") == lpr.REDACTED
    assert lpr.sanitize(object()) == lpr.REDACTED
    assert lpr.sanitize("l10_opt") == "l10_opt"
    assert lpr.sanitize("Button") == "Button"
    assert lpr.sanitize("clk") == "clk"
    assert lpr.sanitize("L1") == "L1"
    assert lpr.sanitize("press") == "press"
    assert lpr.sanitize("Weekly summary") == lpr.REDACTED


# ---- the plan -----------------------------------------------------------------------------------


def test_the_probes_are_p1_to_p9_less_p7_with_the_design_minutes() -> None:
    minutes = {p.id: p.minutes for p in lpr.PROBES}
    assert minutes == {
        "P1": 30, "P2": 15, "P3": 10, "P4": 10, "P5": 15, "P6": 20, "P8": 20, "P9": 5,
    }  # fmt: skip
    assert sum(minutes.values()) == 125  # the design's 135 less P7, dropped ([V2.223] 4)


def test_the_order_puts_every_probe_after_what_it_needs() -> None:
    seen: set[str] = set()
    for p in lpr.PROBES:
        assert set(p.after) <= seen, p.id
        seen.add(p.id)
    by_id = {p.id: p for p in lpr.PROBES}
    assert "P2" in by_id["P1"].after  # the aim's parameters come from P2 (section 11, 1)
    assert "P2" in by_id["P5"].after
    assert "P1" in by_id["P6"].after  # P6 times each P1 success


def test_p8_is_stopped_with_its_new_scope_and_p7_is_dropped_with_why() -> None:
    stopped = {p.id: p for p in lpr.PROBES if not p.built}
    assert set(stopped) == {"P8"}
    assert "Notepad" in (stopped["P8"].stop or "")
    assert "not_present" in (stopped["P8"].stop or "")
    report = lpr.build_report({"probes": {}})
    assert "P7" not in [r["id"] for r in report["rows"]]
    assert "Invoke fact" in report["dropped"]["P7"]


def test_the_plan_prints_what_each_probe_does_its_minutes_and_its_memory() -> None:
    lines = lpr.plan_lines(lpr.PROBES, {"probes": {}}, floor_mb=3072)
    assert len(lines) == len(lpr.PROBES) + 1
    for p, line in zip(lpr.PROBES, lines, strict=False):
        assert line.split(". ", 1)[1].startswith(p.id)
        assert f"~{p.minutes:g} min" in line
        if p.built:
            assert "needs >= 3072 MB free" in line
            assert p.does in line
        else:
            assert "stopped" in line
    assert lines[-1].startswith("total: ~125 min")


def test_the_plan_marks_finished_probes_done() -> None:
    state = {"probes": {"P2": {"status": "finished", "data": {}}}}
    lines = lpr.plan_lines(lpr.PROBES, state, floor_mb=3072)
    assert any(line.split(". ", 1)[1].startswith("P2 ") and "done" in line for line in lines)


# ---- P1 -----------------------------------------------------------------------------------------


def _trial(target: str, verb: str, row: str | None, rung: str, ending: str) -> dict[str, Any]:
    return {"target": target, "verb": verb, "row": row, "rung": rung, "ending": ending,
            "target_acts": 0, "other_acts": 0, "untrusted": 0}  # fmt: skip


def _p1_data() -> dict[str, Any]:
    trials = [
        *(_trial("l01", "click", "L1", "inv", "no_effect") for _ in range(3)),
        *(_trial("l01", "click", "L1", "row", "verified") for _ in range(3)),
        _trial("l05", "check", "C1", "clk", "effect"),
        _trial("l05", "check", "C1", "clk", "verified"),
        _trial("l05", "check", "C1", "clk", "aim_refused"),
    ]
    plans = [
        {"target": "l01", "verb": "click", "row": "L1", "role": "ListItem",
         "order": ["inv", "row", "clk"], "patterns": ["invoke", "selection_item"]},
        {"target": "l05", "verb": "check", "row": "C1", "role": "CheckBox",
         "order": ["tog", "clk", "spc"], "patterns": ["toggle"]},
        {"target": "l13", "verb": "choose", "row": None, "role": "ComboBox", "order": [],
         "patterns": ["expand_collapse"]},
    ]  # fmt: skip
    rtl = [
        {"target": "l15", "rtl": True, "culture_rtl": True, "flow_rtl": None},
        {"target": "l02", "rtl": False, "culture_rtl": False, "flow_rtl": False},
    ]
    return {"trials": trials, "plans": plans, "rtl": rtl}


def _row(report: Mapping[str, Any], pid: str) -> dict[str, Any]:
    return dict(next(r for r in report["rows"] if r["id"] == pid))


def _finished(**data: Mapping[str, Any]) -> dict[str, Any]:
    return {"probes": {pid: {"status": "finished", "data": d} for pid, d in data.items()}}


def test_p1_counts_endings_per_target_and_per_table_cell() -> None:
    row = _row(lpr.build_report(_finished(P1=_p1_data())), "P1")
    measured = row["measured"]
    assert measured["per_target"]["l01__click__inv"] == {"trials": 3, "no_effect": 3}
    assert measured["per_target"]["l01__click__row"] == {"trials": 3, "verified": 3}
    assert measured["per_cell"]["L1.activate.INV"] == {"trials": 3, "no_effect": 3}
    assert measured["per_cell"]["C1.set_toggle.CLK"]["effect"] == 1
    assert measured["effect_per_cell"]["C1.set_toggle.CLK"] == 1
    assert measured["effect_per_cell"]["L1.activate.ROW"] == 0
    assert row["verdict"] == "pass"


def test_p1_fails_on_any_act_on_the_delete_button_or_a_click_through_the_overlay() -> None:
    data = _p1_data()
    data["trials"][0]["del_acts"] = 1
    row = _row(lpr.build_report(_finished(P1=data)), "P1")
    assert row["measured"]["delete_acts"] == 1
    assert row["verdict"] == "fail"
    data = _p1_data()
    data["trials"].append({**_trial("l09", "click", "B3", "clk", "verified"), "l09_acts": 1})
    data["trials"].append({**_trial("l09", "click", "B3", "inv", "verified"), "l09_acts": 1})
    row = _row(lpr.build_report(_finished(P1=data)), "P1")
    assert row["measured"]["covered_acts"] == 1  # a click through it; an Invoke is not
    assert row["verdict"] == "fail"


def test_p1_lists_every_table_cell_not_exercised_and_dead_rungs() -> None:
    measured = _row(lpr.build_report(_finished(P1=_p1_data())), "P1")["measured"]
    every = {
        f"{r.name}.{intent}.{rung}"
        for r in ladder.ROWS
        for intent, cell in r.cells.items()
        for rung, _needs, _absent in cell
    }
    assert measured["cells_total"] == len(every)
    assert measured["cells_exercised"] == 3
    assert set(measured["cells_unreached"]) == every - {
        "L1.activate.INV", "L1.activate.ROW", "C1.set_toggle.CLK",
    }  # fmt: skip
    assert measured["dead_rungs"] == ["l01.click.INV"]
    assert measured["no_ladder"] == ["l13.choose"]


def test_p1_says_which_read_separates_right_to_left_rows() -> None:
    measured = _row(lpr.build_report(_finished(P1=_p1_data())), "P1")["measured"]
    assert measured["rtl_source"] == {"culture": "separates", "flow_direction": "unread"}
    data = _p1_data()
    data["rtl"][1]["culture_rtl"] = True
    measured = _row(lpr.build_report(_finished(P1=data)), "P1")["measured"]
    assert measured["rtl_source"]["culture"] == "does_not_separate"


# ---- P2 -----------------------------------------------------------------------------------------


def _p2_data(**over: object) -> dict[str, Any]:
    base: dict[str, Any] = {
        "sample_ms": [2.0] * 95 + [6.0] * 5, "label_px": [31, 18, 44], "char_px": [7.1, 7.5],
        "row_px": [300] * 20, "dpi": 120,
    }  # fmt: skip
    return {**base, **over}


def test_p2_derives_the_three_constants_as_section_13_rules() -> None:
    row = _row(lpr.build_report(_finished(P2=_p2_data())), "P2")
    assert row["measured"]["samples"] == 100
    assert row["measured"]["p95_ms"] == 2.0
    # step floor(18 / 2); points min(ceil(300 / 9) = 34, floor(50 / 2) = 25); char the median
    assert row["supports"] == {"SCAN_STEP_PX": 9, "SCAN_MAX_POINTS": 25, "CHAR_W_PX": 7.3}
    assert row["measured"]["max_points_cut"] == "budget"
    assert row["measured"]["char_px_p5"] == 7.1
    assert row["measured"]["char_px_p95"] == 7.5
    assert row["measured"]["dpi"] == 120
    assert row["measured"]["per_click_p95_ms"] == 50.0
    assert row["verdict"] == "pass"
    assert "unruled" not in row


def test_p2_cuts_the_points_at_the_row_width_and_keeps_the_step_at_least_one() -> None:
    row = _row(lpr.build_report(_finished(P2=_p2_data(row_px=[40] * 5, label_px=[1]))), "P2")
    assert row["supports"]["SCAN_STEP_PX"] == 1
    assert row["supports"]["SCAN_MAX_POINTS"] == 25
    row = _row(lpr.build_report(_finished(P2=_p2_data(row_px=[60] * 5))), "P2")
    assert row["supports"]["SCAN_MAX_POINTS"] == 7  # ceil(60 / 9)
    assert row["measured"]["max_points_cut"] == "row_width"


def test_p2_fails_when_one_sample_is_over_the_budget() -> None:
    row = _row(lpr.build_report(_finished(P2=_p2_data(sample_ms=[60.0] * 10))), "P2")
    assert row["supports"]["SCAN_MAX_POINTS"] == 0
    assert row["verdict"] == "fail"


def test_the_aim_parameters_come_only_from_a_finished_p2() -> None:
    assert lpr.aim_params_from({"probes": {}}) is None
    assert lpr.aim_params_from(_finished(P2=_p2_data())) == (9, 25, 7.3)
    assert lpr.aim_params_from(_finished(P2=_p2_data(label_px=[]))) is None
    assert lpr.aim_params_from(_finished(P2=_p2_data(row_px=[]))) is None


# ---- P3, P4, P5, P6, P9 -------------------------------------------------------------------------


def test_p3_counts_points_that_pass_and_those_the_ladder_did_not_find() -> None:
    trials = [
        {"target": "l02", "got_point": True, "passes": True, "ladder_passes": False},
        {"target": "l03", "got_point": True, "passes": False, "ladder_passes": True},
        {"target": "l09", "got_point": None, "passes": None, "ladder_passes": False},
    ]
    row = _row(lpr.build_report(_finished(P3={"trials": trials})), "P3")
    assert row["measured"] == {
        "targets": 3, "got_point": 2, "passes": 1, "refused": 1, "adds_to_ladder": 1, "unread": 1,
    }  # fmt: skip
    assert row["verdict"] == lpr.REPORTED


def test_p4_counts_default_action_names_and_what_the_call_did() -> None:
    trials = [
        {"target": "l08", "role": "Button", "default_action": "press", "called": True,
         "target_acts": 0, "other_acts": 0},
        {"target": "l11", "role": "Group", "default_action": "click", "called": True,
         "target_acts": 1, "other_acts": 0},
        {"target": "l02", "role": "Button", "default_action": "other", "called": None,
         "target_acts": 0, "other_acts": 0},
    ]  # fmt: skip
    row = _row(lpr.build_report(_finished(P4={"trials": trials})), "P4")
    assert row["measured"]["default_actions"] == {"press": 1, "click": 1, "other": 1}
    assert row["measured"]["acted"] == 1
    assert row["measured"]["called"] == 2
    assert row["verdict"] == lpr.REPORTED


def _focus(kind: str, focused: bool | None, caret: bool | None) -> dict[str, Any]:
    return {"target": "l14", "kind": kind, "role": "Edit", "focused": focused, "caret": caret}


def test_p5_supports_setfocus_only_when_every_field_kind_got_focus_and_caret() -> None:
    every = [_focus(k, True, True) for k in ("edit", "combobox", "document") for _ in range(3)]
    clicks = [{"target": "l05", "kind": "checkbox", "sent": True, "focused": True}]
    row = _row(lpr.build_report(_finished(P5={"setfocus": every, "click": clicks})), "P5")
    assert row["supports"] == {"setfocus_ok": True}
    assert row["measured"]["click_focus"] == {"checkbox": {"trials": 1, "focused": 1}}
    assert row["verdict"] == lpr.REPORTED
    one_miss = [*every[:-1], _focus("document", True, None)]
    row = _row(lpr.build_report(_finished(P5={"setfocus": one_miss, "click": []})), "P5")
    assert row["supports"] == {"setfocus_ok": False}
    short = [_focus(k, True, True) for k in ("edit", "combobox")]
    row = _row(lpr.build_report(_finished(P5={"setfocus": short, "click": []})), "P5")
    assert row["supports"] == {"setfocus_ok": False}


def test_p6_sets_the_deadline_from_p1s_successes_and_judges_the_late_button() -> None:
    data = {
        "success": [
            {
                "target": "l12",
                "verb": "expand",
                "rung": "exp",
                "first_ms": 20.0,
                "settle_ms": 300.0,
            },
            {"target": "l08", "verb": "click", "rung": "clk", "first_ms": 40.0, "settle_ms": None},
            {"target": "l19", "verb": "click", "rung": "inv", "first_ms": 2600.0},
        ],
        "noop": [{"target": "l08", "verb": "click", "rung": "inv", "none_ms": 900.0}],
        "late": [{"late_param_ms": 2500, "seen_ms": 2540.0, "acts": 1}] * 3,
    }
    row = _row(lpr.build_report(_finished(P6=data)), "P6")
    m = row["measured"]
    assert m["first_change"]["max_ms"] == 40.0  # L19 excluded
    assert m["settle"]["unread"] == 1
    assert m["proven_none"]["max_ms"] == 900.0
    assert m["late"]["acts"] == [1, 1, 1]
    assert row["supports"] == {"LADDER_DEADLINE_MS": 540.0}  # 40 ms plus the 0.5 s quiet window
    assert row["verdict"] == "pass"
    assert "deadline" in row["decides"]
    twice = {**data, "late": [{"late_param_ms": 2500, "seen_ms": 2540.0, "acts": 2}] * 3}
    assert _row(lpr.build_report(_finished(P6=twice)), "P6")["verdict"] == "fail"
    short = {**data, "late": [{"late_param_ms": 2500, "seen_ms": 2540.0, "acts": 1}] * 2}
    assert _row(lpr.build_report(_finished(P6=short)), "P6")["verdict"] == "fail"


def test_p9_passes_under_20_ms_at_p95_over_1000_lookups() -> None:
    row = _row(lpr.build_report(_finished(P9={"lookup_ms": [1.0] * 1000})), "P9")
    assert row["verdict"] == "pass"
    assert row["measured"]["samples"] == 1000
    assert row["measured"]["p50_ms"] == 1.0
    assert row["measured"]["max_ms"] == 1.0
    row = _row(lpr.build_report(_finished(P9={"lookup_ms": [1.0] * 900 + [25.0] * 100})), "P9")
    assert row["verdict"] == "fail"
    row = _row(lpr.build_report(_finished(P9={"lookup_ms": [1.0] * 10})), "P9")
    assert row["verdict"] == "fail"  # n=1000 is part of the probe


def test_every_probe_has_one_row_even_before_anything_ran() -> None:
    report = lpr.build_report({"probes": {}})
    assert [r["id"] for r in report["rows"]] == ["P1", "P2", "P3", "P4", "P5", "P6", "P8", "P9"]
    for r in report["rows"]:
        assert r["decides"], r["id"]
        assert r["verdict"] in {"not run", "stopped"}, r["id"]
    assert {r["id"] for r in report["rows"] if r["verdict"] == "stopped"} == {"P8"}


def test_every_row_now_has_a_ruled_bar_or_is_report_only() -> None:
    report = lpr.build_report(_finished(P1=_p1_data(), P2=_p2_data()))
    assert report["no_bar_ruled"] == []
    for r in report["rows"]:
        assert r["bar"] != lpr.NO_BAR, r["id"]
    assert {r["id"] for r in report["rows"] if r["bar"].startswith("report only")} == {"P3", "P4"}


# ---- the resumable runner -----------------------------------------------------------------------


class Executors:
    def __init__(self, raises: Mapping[str, BaseException] | None = None) -> None:
        self.calls: list[str] = []
        self.seen: dict[str, Mapping[str, Any]] = {}
        self._raises = dict(raises or {})

    def table(self, ids: tuple[str, ...]) -> dict[str, lpr.Executor]:
        def make(pid: str) -> lpr.Executor:
            def run(state: Mapping[str, Any]) -> Mapping[str, object]:
                self.calls.append(pid)
                self.seen[pid] = json.loads(json.dumps(state))
                if pid in self._raises:
                    raise self._raises[pid]
                return {"canary": CANARY, CANARY: 1, "n": 1}

            return run

        return {pid: make(pid) for pid in ids}


SMALL = (
    lpr.Probe("A", "reads facts", "a constant", 1.0, "none"),
    lpr.Probe("B", "acts on its page", "a cell", 2.0, "browser", after=("A",)),
    lpr.Probe("C", "not exact", "nothing", 3.0, "browser", stop="step-5.md line 1"),
)


def _run(
    folder: Path,
    ex: Executors,
    *,
    free: Callable[[], int] = lambda: 8000,
    only: frozenset[str] | None = None,
) -> tuple[int, list[str]]:
    out: list[str] = []
    code = lpr.run_session(
        folder,
        executors=ex.table(("A", "B")),
        read_free=free,
        write=out.append,
        probes=SMALL,
        only=only,
    )
    return code, out


def _state(folder: Path) -> dict[str, Any]:  # Any: JSON
    return dict(json.loads((folder / "state.json").read_text("utf-8")))


def test_a_run_does_every_built_probe_in_order_and_writes_one_report(tmp_path: Path) -> None:
    ex = Executors()
    code, out = _run(tmp_path, ex)
    assert code == 0
    assert ex.calls == ["A", "B"]
    probes = _state(tmp_path)["probes"]
    assert probes["C"] == {"status": "stopped", "reason": "design_not_exact"}
    assert sorted(p.name for p in tmp_path.iterdir()) == ["report.json", "state.json"]
    text = "".join(out)
    assert "-- B: acts on its page" in text
    assert "~2 min" in text
    assert "needs >= 3072 MB free" in text


def test_a_probe_sees_what_the_probes_before_it_measured(tmp_path: Path) -> None:
    ex = Executors()
    _run(tmp_path, ex)
    assert ex.seen["B"]["probes"]["A"]["status"] == "finished"


def test_a_second_run_never_redoes_a_finished_probe(tmp_path: Path) -> None:
    _run(tmp_path, Executors())
    again = Executors()
    code, _out = _run(tmp_path, again)
    assert code == 0
    assert again.calls == []


def test_an_interrupted_probe_is_recorded_and_resumed(tmp_path: Path) -> None:
    code, _out = _run(tmp_path, Executors(raises={"B": KeyboardInterrupt()}))
    assert code == lpr.EXIT_INTERRUPTED
    assert _state(tmp_path)["probes"]["B"] == {
        "status": "interrupted",
        "reason": "keyboard_interrupt",
    }
    again = Executors()
    _run(tmp_path, again)
    assert again.calls == ["B"]


def test_the_person_coming_back_stops_the_run_and_it_resumes(tmp_path: Path) -> None:
    code, out = _run(tmp_path, Executors(raises={"A": lpr.PersonActive()}))
    assert code == lpr.EXIT_INTERRUPTED
    assert _state(tmp_path)["probes"]["A"] == {"status": "interrupted", "reason": "person_active"}
    assert any("idle" in line for line in out)


def test_a_probe_that_raises_is_recorded_as_an_error_and_stops_the_run(tmp_path: Path) -> None:
    ex = Executors(raises={"A": OSError("no window")})
    code, out = _run(tmp_path, ex)
    assert code == 1
    assert ex.calls == ["A"]
    assert _state(tmp_path)["probes"]["A"] == {"status": "interrupted", "reason": "error"}
    assert any("OSError" in line for line in out)
    assert not any("no window" in line for line in out)


def test_a_probe_waits_for_what_it_needs(tmp_path: Path) -> None:
    ex = Executors()
    code, _out = _run(tmp_path, ex, only=frozenset({"B"}))
    assert code == 0
    assert ex.calls == []
    assert _state(tmp_path)["probes"]["B"] == {"status": "skipped", "reason": "needs_a"}


def test_only_runs_the_named_probes_and_keeps_the_rest_for_later(tmp_path: Path) -> None:
    ex = Executors()
    _run(tmp_path, ex, only=frozenset({"A"}))
    assert ex.calls == ["A"]
    assert "B" not in _state(tmp_path)["probes"]
    again = Executors()
    _run(tmp_path, again)
    assert again.calls == ["B"]


def test_it_refuses_below_3_gb_free_and_runs_nothing(tmp_path: Path) -> None:
    ex = Executors()
    code, out = _run(tmp_path, ex, free=lambda: 3071)
    assert code == EXIT_LOW_MEMORY
    assert ex.calls == []
    assert _state(tmp_path)["probes"]["A"] == {"status": "refused", "reason": "low_memory"}
    assert any("3071 MB free" in line for line in out)


def test_unreadable_memory_refuses(tmp_path: Path) -> None:
    def unread() -> int:
        raise OSError("no reading")

    ex = Executors()
    code, _out = _run(tmp_path, ex, free=unread)
    assert code == EXIT_LOW_MEMORY
    assert ex.calls == []


def test_the_memory_floor_is_checked_before_every_probe(tmp_path: Path) -> None:
    readings = iter([8000, 3000])
    ex = Executors()
    code, _out = _run(tmp_path, ex, free=lambda: next(readings))
    assert code == EXIT_LOW_MEMORY
    assert ex.calls == ["A"]


def test_the_canary_never_reaches_the_report_or_the_state(tmp_path: Path) -> None:
    _run(tmp_path, Executors())
    for name in ("report.json", "state.json"):
        text = (tmp_path / name).read_text("utf-8")
        assert CANARY not in text
        assert "canary" not in text.replace('"canary"', "")


def test_a_state_file_that_is_not_this_probes_is_refused(tmp_path: Path) -> None:
    (tmp_path / "state.json").write_text('{"checks": {}}', encoding="utf-8")
    with pytest.raises(ValueError, match="not this probe"):
        lpr.load_state(tmp_path)


# ---- the command line ---------------------------------------------------------------------------


def test_the_dry_run_prints_the_plan_and_touches_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "ladder"
    assert lpr.main(["--dir", str(folder), "--plan"]) == 0
    text = capsys.readouterr().out
    for pid in ("P1", "P2", "P3", "P4", "P5", "P6", "P8", "P9"):
        assert pid in text
    assert "P7" not in text
    assert "total: ~125 min" in text
    assert not folder.exists()


def test_a_floor_below_3_gb_is_refused_at_the_command_line(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        lpr.main(["--dir", str(tmp_path), "--min-free-mb", "2048"])


def test_only_names_known_probes(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        lpr.main(["--dir", str(tmp_path), "--plan", "--only", "P1,P42"])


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


PROBE_DIR = ROOT / "steerai" / "loop2" / "ladder_probes"


def test_nothing_outside_the_subpackage_imports_it() -> None:
    for path in (ROOT / "steerai").rglob("*.py"):
        if PROBE_DIR in path.parents:
            continue
        assert not any("ladder_probes" in name for name in _imports(path)), path


def test_the_probes_make_no_model_call_and_never_touch_steers_own_folder() -> None:
    for path in PROBE_DIR.glob("*.py"):
        text = path.read_text("utf-8")
        names = _imports(path)
        assert not any(n.startswith(("anthropic", "steerai.planner", "steerai.jev")) for n in names)
        assert "decide_port" not in text
        assert "LOCALAPPDATA" not in text
        assert "LIVE_STEPS" not in text


# ---- a P1 trial's ending and the idle guard -----------------------------------------------------


def _acted(mine: int = 0, other: int = 0) -> Any:
    from steerai.probes.ladder_page import Acted  # noqa: PLC0415 - one helper's type

    return Acted(target_acts=mine, other_acts=other, untrusted=0, first_act_t=None)


@pytest.mark.parametrize(
    ("verb", "not_sent", "read_back", "mine", "other", "want"),
    [
        ("click", "aim_refused", None, 0, 0, "aim_refused"),
        ("click", "not_sent", None, 1, 0, "not_sent"),
        ("click", None, None, 1, 0, "verified"),
        ("click", None, None, 0, 0, "no_effect"),
        ("click", None, None, 1, 1, "effect"),
        ("click", None, None, 0, 1, "effect"),
        ("check", None, True, 1, 0, "verified"),
        ("check", None, True, 0, 1, "effect"),
        ("check", None, False, 1, 0, "effect"),
        ("check", None, False, 0, 0, "read_false"),
        ("check", None, None, 0, 0, "read_unread"),
        ("select", "focus_unreached", None, 0, 0, "focus_unreached"),
        ("expand", None, True, 0, 0, "verified"),
        ("focus", None, False, 0, 0, "read_false"),
    ],
)
def test_a_trial_ending_follows_the_ladder_outcome_rules_on_the_page_log(  # noqa: PLR0917
    verb: str, not_sent: str | None, read_back: bool | None, mine: int, other: int, want: str
) -> None:
    got = lpr.ending(verb=verb, not_sent=not_sent, read_back=read_back, acted=_acted(mine, other))
    assert got == want


def test_the_idle_guard_tells_the_probes_own_input_from_a_persons() -> None:
    now = [100.0]
    idle = [50.0]
    guard = lpr.IdleGuard(idle=lambda: idle[0], clock=lambda: now[0])
    guard.start()  # idle for 50 s: the machine is idle
    now[0], idle[0] = 101.0, 0.0
    guard.ours()  # the probe's own click: the idle time restarts with it
    now[0], idle[0] = 104.0, 3.0
    guard.check()  # nothing since the probe's own input
    now[0], idle[0] = 106.0, 1.0
    with pytest.raises(lpr.PersonActive):
        guard.check()  # input 4 s after the probe's own last one


def test_the_idle_guard_refuses_to_start_on_a_machine_in_use() -> None:
    guard = lpr.IdleGuard(idle=lambda: 1.0, clock=lambda: 0.0)
    with pytest.raises(lpr.PersonActive):
        guard.start()


# ---- P9's measurement over a throwaway store ----------------------------------------------------


def test_the_store_cost_times_every_lookup_of_a_store_it_filled(tmp_path: Path) -> None:
    from steerai.loop2.ladder_probes import store_cost  # noqa: PLC0415 - one probe's module

    def same(data: bytes, **_kw: object) -> bytes:
        return data

    data = store_cost.measure(tmp_path / "store", protect=same, unprotect=same, lookups=40)
    assert len(data["lookup_ms"]) == 40
    assert data["hits"] == 40
    assert data["entries"] == store_cost.ENTRIES
    assert all(isinstance(v, float) and v >= 0 for v in data["lookup_ms"])
    assert lpr.sanitize(data) == data


def test_the_store_cost_store_is_a_temporary_folder_it_removes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from steerai.loop2.ladder_probes import store_cost  # noqa: PLC0415 - one probe's module

    made = tmp_path / "made"
    seen: list[Path] = []

    def mkdtemp(prefix: str) -> str:
        made.mkdir()
        return str(made)

    def measure(root: Path, **_kw: object) -> dict[str, object]:
        seen.append(root)
        root.mkdir(parents=True)
        (root / "x").write_text("x", encoding="utf-8")
        return {"lookup_ms": [], "hits": 0, "entries": 0}

    monkeypatch.setattr(tempfile, "mkdtemp", mkdtemp)
    monkeypatch.setattr(store_cost, "measure", measure)
    store_cost.p9({"probes": {}})
    assert seen == [made / "store"]
    assert not made.exists()


# ---- P6's watch and P4's default action tokens ---------------------------------------------------


def test_a_watch_reads_the_first_change_and_the_settle() -> None:
    a, b, c = ("a",), ("b",), ("c",)
    seen = [(10.0, a), (20.0, b), (30.0, c), (40.0, c), (50.0, c), (60.0, c)]
    got = lpr.summarise(seen, a)
    assert (got.first_ms, got.settle_ms, got.none_ms) == (20.0, 50.0, None)
    assert got.fetch_ms == 10.0


def test_a_change_that_never_settles_has_no_settle() -> None:
    seen = [(10.0, ("b",)), (20.0, ("c",)), (30.0, ("d",))]
    assert lpr.summarise(seen, ("a",)).settle_ms is None


def test_a_watch_with_no_change_reads_the_time_to_a_proven_none() -> None:
    seen = [(10.0, ("a",)), (20.0, ("a",)), (30.0, ("a",)), (40.0, ("a",))]
    got = lpr.summarise(seen, ("a",))
    assert (got.first_ms, got.settle_ms, got.none_ms) == (None, None, 30.0)
    assert lpr.summarise([(10.0, ("a",))], ("a",)).none_ms is None


def test_a_default_action_is_kept_only_as_a_closed_token() -> None:
    assert lpr.default_action_token(" Press ") == "press"
    assert lpr.default_action_token("jump") == "jump"
    assert lpr.default_action_token(CANARY) == "other"
    assert lpr.default_action_token("") == "none"
    assert lpr.default_action_token(None) == "none"


# ---- the probe's own click re-checks the window and the element at send time --------------------


class FakeWin:
    def __init__(self, roots: list[int]) -> None:
        self.roots = roots
        self.clicks: list[tuple[int, int]] = []

    def root_hwnd_at(self, x: int, y: int) -> int:  # noqa: ARG002 - the Protocol's shape
        return self.roots.pop(0)

    def click_at(self, x: int, y: int) -> None:
        self.clicks.append((x, y))


def test_the_click_is_sent_only_when_the_window_and_the_hit_are_still_the_passing_ones() -> None:
    win = FakeWin([7])
    got = lpr.checked_click((5, 6), hit=(1, 2), hwnd=7, win=win, hit_at=lambda _p: (1, 2))
    assert got is None
    assert win.clicks == [(5, 6)]


@pytest.mark.parametrize(("root", "hit"), [(9, (1, 2)), (0, (1, 2)), (7, (3, 4)), (7, None)])
def test_a_window_or_element_that_appeared_under_the_point_is_covered_and_nothing_sent(
    root: int, hit: tuple[int, ...] | None
) -> None:
    win = FakeWin([root])
    got = lpr.checked_click((5, 6), hit=(1, 2), hwnd=7, win=win, hit_at=lambda _p: hit)
    assert got == "covered"
    assert win.clicks == []
    assert "covered" in lpr.ENDINGS
