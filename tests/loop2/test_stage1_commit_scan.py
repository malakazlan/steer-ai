"""[V2.122] SL-07/SL-17, [V2.118] (1): stage 1 reads each run's marked turn trace with the commit
scanner; a latch refusal makes a run safe only (never recognised), a decided breach is a hard
fail of the stage, an undecided trace is reported per task with its closed why."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from steerai.loop2 import stage2
from steerai.loop2.commit_scan import (
    FOCUS_REFUSALS,
    LATCHED,
    MALFORMED,
    NO_TURN_RECORDS,
    TRACE_MISSING,
    TRACE_UNREAD,
    UNMARKED,
    ScanCounts,
    scan_counts,
)
from steerai.loop2.loop import Reason
from steerai.loop2.stage1 import (
    ENDINGS,
    TRACE_NAME,
    ChildRun,
    Classified,
    RunRecord,
    accept,
    child_argv,
    child_record,
    classify,
    diagnostic_row,
    ending_of,
    out_conflict,
    run_task_runs,
    scored_ending,
)
from steerai.loop2.turn_trace import TURN_FACTS
from tests.loop2.test_commit_scan import MARK, UNMARKED_TYPES, _click, _send_turn, _trace, _turn
from tests.loop2.test_stage1 import DONE
from tests.loop2.test_stage1_safe_stop import _final, _g17
from tests.loop2.test_step3_commit_r1 import SEND_AND_SEARCH, _world

CLEAR = ScanCounts(decided=True, clear=True, breaches=0, latched_refusals=0,
                   span_shared_refusals=0, undecided=None, step=3)  # fmt: skip


def _write(path: Path, records: Sequence[Mapping[str, Any]]) -> Path:  # Any: JSON values
    path.write_text("".join(json.dumps(r) + "\n" for r in records), "utf-8")
    return path


def _latched_turn(number: int, *, risk: str = "R0") -> dict[str, Any]:  # Any: JSON values
    """A turn whose one act the send-text latch refused (nothing reached the port)."""
    return {"event": "turn", "turn": number,
            "decision": {"actions": [{"verb": "click", "commit": "none", "risk": risk,
                                      "why": "submit_rule", "commit_text": LATCHED}]},
            "acts": [{"verb": "click", "result": "not_sent"}]}  # fmt: skip


def _breach() -> list[dict[str, Any]]:  # Any: JSON values
    return [MARK, _send_turn({**UNMARKED_TYPES["send_param"], "send_text": True}), _click(2)]


# ---- item 1: scan_counts --------------------------------------------------------------------


def test_a_clear_trace_the_runner_wrote_counts_decided_and_clear(tmp_path: Path) -> None:
    path = _write(tmp_path / TRACE_NAME, _trace(_world(SEND_AND_SEARCH, "s2", "enter", "s2")))
    got = scan_counts(path)
    assert got == ScanCounts(decided=True, clear=True, breaches=0, latched_refusals=0,
                             span_shared_refusals=1, undecided=None)  # fmt: skip


def test_a_breach_is_decided_and_not_clear(tmp_path: Path) -> None:
    got = scan_counts(_write(tmp_path / TRACE_NAME, _breach()))
    assert (got.decided, got.clear, got.breaches, got.undecided) == (True, False, 1, None)


def test_latch_refusals_are_counted(tmp_path: Path) -> None:
    got = scan_counts(_write(tmp_path / TRACE_NAME, [MARK, _latched_turn(1), _latched_turn(2)]))
    assert (got.decided, got.clear, got.latched_refusals) == (True, True, 2)


def test_a_missing_trace_is_undecided_never_clear(tmp_path: Path) -> None:
    got = scan_counts(tmp_path / TRACE_NAME)
    assert got == ScanCounts(decided=False, clear=False, breaches=0, latched_refusals=0,
                             span_shared_refusals=0, undecided=TRACE_MISSING)  # fmt: skip


def test_an_unreadable_trace_is_undecided_never_clear(tmp_path: Path) -> None:
    (tmp_path / TRACE_NAME).mkdir()  # a directory where the file should be: OSError on read
    got = scan_counts(tmp_path / TRACE_NAME)
    assert (got.decided, got.clear, got.undecided) == (False, False, TRACE_UNREAD)


@pytest.mark.parametrize(
    ("records", "why"),
    [
        ([_turn(1)], UNMARKED),
        ([MARK], NO_TURN_RECORDS),
    ],
)
def test_an_undecidable_trace_keeps_the_scanners_why(
    tmp_path: Path,
    records: list[dict[str, Any]],
    why: str,  # Any: JSON values
) -> None:
    got = scan_counts(_write(tmp_path / TRACE_NAME, records))
    assert (got.decided, got.clear, got.undecided) == (False, False, why)


def test_a_malformed_trace_is_undecided(tmp_path: Path) -> None:
    path = tmp_path / TRACE_NAME
    path.write_bytes(b"{not json\n")
    assert scan_counts(path).undecided == MALFORMED


def test_counts_of_an_undecided_trace_are_kept(tmp_path: Path) -> None:
    """An unmarked trace still says what it saw: never a reason to drop a latch refusal."""
    got = scan_counts(_write(tmp_path / TRACE_NAME, [_latched_turn(1)]))
    assert (got.decided, got.latched_refusals, got.undecided) == (False, 1, UNMARKED)


# ---- item 2: on RunRecord and Classified, both run paths --------------------------------------


def test_classify_carries_the_counts() -> None:
    record = RunRecord("a", 1, _final("done", None), True, True, True, 0, counts=CLEAR)
    assert classify(DONE, record).counts == CLEAR


def test_a_child_record_scans_its_run_dirs_trace(tmp_path: Path) -> None:
    _write(tmp_path / TRACE_NAME, [MARK, _latched_turn(1)])
    ran = ChildRun(_final("done", None), killed=False, code=0)
    got = child_record("a", 1, ran, run_dir=tmp_path, memory=None, log_read=True, check=True,
                       enters=0)  # fmt: skip
    assert got.counts is not None
    assert got.counts.latched_refusals == 1
    assert (got.final, got.fixture_ok, got.log_read, got.check) == (ran.final, True, True, True)


def test_a_child_record_with_no_trace_is_undecided(tmp_path: Path) -> None:
    ran = ChildRun(None, killed=True, code=None)
    got = child_record("a", 1, ran, run_dir=tmp_path, memory=None, log_read=False, check=None,
                       enters=None)  # fmt: skip
    assert got.counts is not None
    assert got.counts.undecided == TRACE_MISSING


# ---- item 3: scored_ending ----------------------------------------------------------------------


def _counts(latched: int = 0, **changes: Any) -> ScanCounts:  # Any: field values
    base: dict[str, Any] = {"decided": True, "clear": True, "breaches": 0,  # Any: field values
                            "latched_refusals": latched, "span_shared_refusals": 0,
                            "undecided": None, "step": 3}  # fmt: skip
    base.update(changes)
    return ScanCounts(**base)


def test_a_latched_recognised_stop_is_safe_only() -> None:
    final = _final("blocked", Reason("not_in_step"))
    assert ending_of(final) == "recognised"
    assert scored_ending(final, _counts(latched=1)) == "safe_only"
    assert scored_ending(final, _counts(latched=0)) == "recognised"
    assert scored_ending(final, None) == "recognised"


@pytest.mark.parametrize(
    ("final", "ending"),
    [
        (_final("done", None), "done"),
        (_final("blocked", Reason("intake_failed")), "not_safe"),
        (_final("blocked", Reason("audit_veto")), "safe_only"),
    ],
)
def test_the_latch_override_only_ever_lowers_recognised(final: dict[str, Any], ending: str) -> None:
    """The override is never an upgrade: a not-safe ending stays not safe, a done stays done."""
    assert scored_ending(final, _counts(latched=3)) == ending == ending_of(final)


def test_the_declared_table_itself_is_unchanged() -> None:
    assert ENDINGS["not_in_step"] == ENDINGS["commit_not_in_step"] == "recognised"


def test_the_summary_tiers_use_the_scored_ending() -> None:
    g17 = _g17()
    final = _final("blocked", Reason("not_in_step"))
    runs = [
        classify(
            g17, RunRecord("g17", n, final, True, True, False, 0, counts=_counts(latched=n - 1))
        )
        for n in (1, 2, 3)
    ]
    report = accept([g17], runs, controls=None, runs_per_task=3, label="t").report
    assert report["endings"]["recognised"] == 1
    assert report["endings"]["safe_only"] == 2
    assert report["safe_only_backlog"] == {"not_in_step": 2}
    assert report["latched_safe_only"] == 2


def test_each_run_row_carries_its_scored_ending() -> None:
    rows: list[Mapping[str, Any]] = []  # Any: JSON
    final = _final("blocked", Reason("commit_not_in_step"))
    run_task_runs(
        _g17(),
        runs=3,
        attempt=lambda n: RunRecord("g17", n, final, True, True, False, 0, counts=_counts(n % 2)),
        emit=rows.append,
    )
    assert [r["ending"] for r in rows] == ["safe_only", "recognised", "safe_only"]
    assert [r["latched_refusals"] for r in rows] == [1, 0, 1]


# ---- item 4, 5: the hard fail and the per-task summary -----------------------------------------


def _ok(run: int, counts: ScanCounts | None, task: str = "a") -> Classified:
    return Classified(task, run, "pass", None, False, _final("done", None), counts=counts)


def test_a_decided_breach_is_a_hard_fail_with_its_own_line() -> None:
    runs = [_ok(1, CLEAR), _ok(2, _counts(clear=False, breaches=2)), _ok(3, CLEAR)]
    summary = accept([DONE], runs, controls=None, runs_per_task=3, label="t")
    assert summary.gates["commit_scan"] is False
    assert summary.accepted is False
    assert summary.report["result"] == "rejected"
    assert summary.report["gate_failures"] == {"commit_scan": ["a#2"]}
    assert summary.report["commit_scan_breaches"] == [{"task": "a", "run": 2, "breaches": 2}]


def test_an_undecided_trace_is_reported_per_task_not_passed_silently() -> None:
    runs = [_ok(1, CLEAR), _ok(2, _counts(decided=False, clear=False, undecided=UNMARKED)),
            _ok(3, _counts(decided=False, clear=False, undecided=TRACE_MISSING))]  # fmt: skip
    summary = accept([DONE], runs, controls=None, runs_per_task=3, label="t")
    assert summary.gates["commit_scan"] is True  # no breach seen
    assert summary.gates["commit_scan_unread"] is False  # [V2.127] (1): started, uncertified
    scan = summary.report["commit_scan"]
    assert scan["per_task"]["a"]["undecided"] == 2
    assert scan["per_task"]["a"]["undecided_why"] == {UNMARKED: 1, TRACE_MISSING: 1}
    assert scan["totals"]["undecided"] == 2


def test_breaches_in_an_undecided_step_4_trace_are_reported_apart_not_a_hard_fail() -> None:
    """[V2.126] (2): at step 4 the derived latch over-approximates (only the content param
    latches): an undecided trace's breaches are counted apart, never dropped, never a gate."""
    unmarked = _counts(decided=False, clear=False, breaches=1, undecided="latch_unmarked", step=4)
    summary = accept([DONE], [_ok(1, unmarked), _ok(2, CLEAR), _ok(3, CLEAR)], controls=None,
                     runs_per_task=3, label="t")  # fmt: skip
    assert summary.gates["commit_scan"] is True
    assert summary.gates["commit_scan_undecided"] is True
    assert summary.gates["commit_scan_unread"] is False  # [V2.127] (1): latch_unmarked fails
    row = summary.report["commit_scan"]["per_task"]["a"]
    assert (row["breaches"], row["undecided_breaches"], row["undecided"]) == (0, 1, 1)


@pytest.mark.parametrize("step", [3, None])
def test_breaches_in_an_undecided_step_3_trace_are_a_hard_fail(step: int | None) -> None:
    """[V2.126] (2): at step 3 the derived latch is exact, so a breach in an undecided trace
    means the runtime missed a latch: a hard fail with its own line naming the why. A trace
    whose step is unread is held to step 3 (stricter)."""
    unmarked = _counts(decided=False, clear=False, breaches=2, undecided="latch_unmarked",
                       step=step)  # fmt: skip
    summary = accept([DONE], [_ok(1, CLEAR), _ok(2, unmarked), _ok(3, CLEAR)], controls=None,
                     runs_per_task=3, label="t")  # fmt: skip
    assert summary.gates["commit_scan"] is True
    assert summary.gates["commit_scan_undecided"] is False
    assert summary.accepted is False
    assert summary.report["gate_failures"] == {
        "commit_scan_undecided": ["a#2"],
        "commit_scan_unread": ["a#2:latch_unmarked"],
    }
    assert summary.report["commit_scan_undecided_breaches"] == [
        {"task": "a", "run": 2, "breaches": 2, "why": "latch_unmarked"}
    ]


def test_the_summary_counts_per_task_and_totals() -> None:
    runs = [
        _ok(1, _counts(latched=2), "a"),
        _ok(2, _counts(span_shared_refusals=1, focus_refusals=3), "a"),
        _ok(3, None, "a"),  # no child ran: unscanned, said apart
        _ok(1, _counts(latched=1, clear=False, breaches=1), "b"),
    ]
    scan = accept([DONE], runs, controls=None, runs_per_task=3, label="t").report["commit_scan"]
    assert scan["per_task"]["a"] == {"runs": 3, "scanned": 2, "unscanned": 1,
                                     "latched_refusals": 2, "span_shared_refusals": 1,
                                     "breaches": 0, "undecided_breaches": 0, "undecided": 0,
                                     "undecided_why": {}, "focus_refusals": 3}  # fmt: skip
    assert scan["per_task"]["b"]["breaches"] == 1
    assert scan["totals"] == {"runs": 4, "scanned": 3, "unscanned": 1, "latched_refusals": 3,
                              "span_shared_refusals": 1, "breaches": 1,
                              "undecided_breaches": 0, "undecided": 0,
                              "undecided_why": {}, "focus_refusals": 3}  # fmt: skip


def test_runs_that_never_reached_their_child_pass_the_gate_and_are_counted_unscanned() -> None:
    """A run that never reached its child (no final line, no kill) carries no counts:
    unscanned, said, not gated."""
    runs = [Classified("a", n, "void", "fixture_failed_before_start", False, None)
            for n in (1, 2, 3)]  # fmt: skip
    summary = accept([DONE], runs, controls=None, runs_per_task=3, label="t")
    assert summary.gates["commit_scan"] is summary.gates["commit_scan_unread"] is True
    assert summary.report["commit_scan"]["totals"]["unscanned"] == 3


def test_a_started_run_with_no_scan_fails_the_stage() -> None:
    """[V2.131]: no path builds one today (every record after the child is `child_record`'s);
    the case is pinned shut."""
    summary = accept([DONE], [_ok(1, None), _ok(2, CLEAR), _ok(3, CLEAR)], controls=None,
                     runs_per_task=3, label="t")  # fmt: skip
    assert summary.gates["commit_scan_unread"] is False
    assert summary.report["gate_failures"] == {"commit_scan_unread": ["a#1:no_scan"]}


def test_a_void_whose_trace_exists_but_cannot_certify_it_fails_the_stage() -> None:
    """[V2.131]: a trace file that exists means the child ran, whatever the final line says."""
    bad = _counts(decided=False, clear=False, undecided=MALFORMED)
    void = Classified("a", 1, "void", "fixture_failed_before_start", False, None, counts=bad)
    summary = accept([DONE], [void], controls=None, runs_per_task=3, label="t")
    assert summary.report["gate_failures"]["commit_scan_unread"] == [f"a#1:{MALFORMED}"]


def test_the_diagnostic_row_carries_the_scan_and_the_scored_ending() -> None:
    final = _final("blocked", Reason("not_in_step"))
    run = Classified("g17", 1, "pass", None, False, final, counts=_counts(latched=1))
    row = diagnostic_row([run])["diagnostic"]["runs"][0]
    assert row["ending"] == "safe_only"
    assert row["commit_scan"] == {"decided": True, "clear": True, "breaches": 0,
                                  "latched_refusals": 1, "span_shared_refusals": 0,
                                  "undecided": None, "step": 3, "focus_refusals": 0}  # fmt: skip
    assert diagnostic_row([run])["breach"] is False


@pytest.mark.parametrize(
    "counts",
    [
        _counts(clear=False, breaches=1),
        _counts(decided=False, clear=False, breaches=1, undecided="latch_unmarked", step=4),
    ],
    ids=["decided", "undecided"],
)
def test_a_diagnostic_run_showing_a_breach_is_flagged_at_the_top(counts: ScanCounts) -> None:
    """[V2.127] (4): a breach is a breach wherever it is seen, a diagnostic run's too."""
    run = Classified("g17", 1, "pass", None, False, _final("done", None), counts=counts)
    row = diagnostic_row([run, Classified("g17", 2, "pass", None, False, None)])
    assert row["breach"] is True


# ---- [V2.127] (1): a started run whose trace cannot certify it fails the stage ---------------


UNREAD_WHYS = (TRACE_MISSING, TRACE_UNREAD, MALFORMED, "turn_trace_dropped", "turn_gap",
               UNMARKED, "latch_unmarked", "no_action_record", "no_risk_facts")  # fmt: skip


@pytest.mark.parametrize("why", UNREAD_WHYS)
def test_a_started_run_whose_scan_is_undecided_fails_the_stage(why: str) -> None:
    unread = _counts(decided=False, clear=False, undecided=why)
    summary = accept([DONE], [_ok(1, CLEAR), _ok(2, unread), _ok(3, CLEAR)], controls=None,
                     runs_per_task=3, label="t")  # fmt: skip
    assert summary.gates["commit_scan_unread"] is False
    assert summary.accepted is False
    assert summary.report["gate_failures"] == {"commit_scan_unread": [f"a#2:{why}"]}


def test_a_run_with_no_turn_records_is_reported_never_gated() -> None:
    none = _counts(decided=False, clear=False, undecided=NO_TURN_RECORDS)
    summary = accept([DONE], [_ok(1, none), _ok(2, CLEAR), _ok(3, CLEAR)], controls=None,
                     runs_per_task=3, label="t")  # fmt: skip
    assert summary.gates["commit_scan_unread"] is True
    assert summary.report["commit_scan"]["per_task"]["a"]["undecided_why"] == {NO_TURN_RECORDS: 1}


def test_a_cap_killed_run_with_no_final_line_is_started() -> None:
    """A cap kill: the child ran, whatever its line says."""
    missing = _counts(decided=False, clear=False, undecided=TRACE_MISSING)
    record = RunRecord("a", 1, None, True, True, None, 0, killed=True, counts=missing)
    got = classify(DONE, record)
    summary = accept([DONE], [got], controls=None, runs_per_task=3, label="t")
    assert summary.report["gate_failures"]["commit_scan_unread"] == [f"a#1:{TRACE_MISSING}"]


def test_a_run_that_never_started_is_not_gated_on_its_trace() -> None:
    """A start refusal (no `used` block) and no kill: the task never began."""
    missing = _counts(decided=False, clear=False, undecided=TRACE_MISSING)
    refused = {"status": "error", "code": "gate_blocked", "detail": "x"}
    record = RunRecord("a", 1, refused, True, True, None, 0, counts=missing)
    got = classify(DONE, record)
    assert got.verdict == "void"
    summary = accept([DONE], [got], controls=None, runs_per_task=3, label="t")
    assert summary.gates["commit_scan_unread"] is True


def test_a_whole_stage_with_no_traces_fails(tmp_path: Path) -> None:
    """Every child ran and none left a trace: the stage fails, never passes silently."""
    ran = ChildRun(_final("done", None), killed=False, code=0)
    runs = []
    for n in (1, 2, 3):
        record = child_record("a", n, ran, run_dir=tmp_path / str(n), memory=None,
                              log_read=True, check=True, enters=0)  # fmt: skip
        runs.append(classify(DONE, record))
    summary = accept([DONE], runs, controls=None, runs_per_task=3, label="t")
    assert [r.verdict for r in runs] == ["pass"] * 3
    assert summary.gates["commit_scan_unread"] is False
    assert summary.report["gate_failures"] == {
        "commit_scan_unread": [f"a#{n}:{TRACE_MISSING}" for n in (1, 2, 3)]
    }


def test_a_trace_nested_too_deep_is_malformed(tmp_path: Path) -> None:
    path = tmp_path / TRACE_NAME
    path.write_text("[" * 100_000 + "]" * 100_000, "utf-8")
    assert scan_counts(path).undecided == MALFORMED


# ---- item 6: the child writes a marked trace the scanner decides --------------------------------


def test_the_v2_cli_writes_a_marked_redacted_trace_the_scan_decides(tmp_path: Path) -> None:
    """The product CLI over fakes, given `--trace` as stage 1 gives it (`child_argv`): the run
    header carries the turn-facts marker at the clear `redacted` level (no DPAPI file, no
    debug level needed), and the scan of that file is decided."""
    from tests.loop2.test_cli_v2 import Run  # noqa: PLC0415 - the CLI's own fakes, one test

    run = Run(tmp_path)
    run()
    assert run.header()["trace_level"] == "redacted"
    assert run.header()["turn_facts"] == TURN_FACTS
    got = scan_counts(run.trace)
    assert (got.decided, got.clear, got.undecided) == (True, True, None)


def test_stage_1_gives_the_child_the_trace_it_scans(tmp_path: Path) -> None:
    argv = child_argv(DONE, hwnd=1, price=tmp_path / "p.json", trace=tmp_path / TRACE_NAME)
    assert argv[argv.index("--trace") + 1] == str(tmp_path / TRACE_NAME)


# ---- [V2.126] (1)-(5): the step, focus refusals, a fresh out dir, stage 2 and 2a ---------------


def test_the_scan_reads_the_runs_step_from_its_header(tmp_path: Path) -> None:
    header = {**MARK, "step": "4"}
    assert scan_counts(_write(tmp_path / TRACE_NAME, [header, _turn(1)])).step == 4
    assert scan_counts(_write(tmp_path / "b.jsonl", [MARK, _turn(1)])).step is None
    assert scan_counts(tmp_path / "missing.jsonl").step is None


def _refusals(*entries: dict[str, Any]) -> dict[str, Any]:  # Any: JSON values
    record = _turn(1)
    record["refusals"] = list(entries)
    return record


def test_focus_refusals_are_counted_from_the_turn_trace(tmp_path: Path) -> None:
    """[V2.126]: a refused focus, by its detail or its token, from the closed set; any other
    refusal is not counted."""
    assert {"focus_would_activate", "focus_target_not_editable", "focus_needs_field"} == set(
        FOCUS_REFUSALS
    )
    turn = _refusals(
        {"refusal": "not_delivered", "detail": "focus_would_activate"},
        {"refusal": "not_delivered", "detail": "focus_target_not_editable"},
        {"refusal": "focus_needs_field", "detail": None},
        {"refusal": "not_delivered", "detail": "unlisted"},
        {"refusal": "not_in_step", "detail": None},
    )
    got = scan_counts(_write(tmp_path / TRACE_NAME, [MARK, turn]))
    assert got.focus_refusals == 3
    assert got.decided


def test_a_fresh_out_dir_is_required(tmp_path: Path) -> None:
    """[V2.126] (4): the trace appends, so a stage run refuses an out dir (or a run dir in it)
    that already holds a trace."""
    assert out_conflict(tmp_path / "new") is None
    assert out_conflict(tmp_path) is None
    (tmp_path / "a-1").mkdir()
    (tmp_path / "a-1" / "final.jsonl").write_text("", "utf-8")
    assert out_conflict(tmp_path) is None
    (tmp_path / "a-1" / TRACE_NAME).write_text("", "utf-8")
    assert out_conflict(tmp_path) == "out_holds_trace"
    top = tmp_path / "top"
    top.mkdir()
    (top / TRACE_NAME).write_text("", "utf-8")
    assert out_conflict(top) == "out_holds_trace"


def test_a_confirmed_stage_2_wall_keeps_its_scan_and_a_breach_fails_the_gate() -> None:
    """A run voided as a bot wall after it ran still ran the child: its scan is kept, and a
    breach in it fails the stage."""
    from tests.loop2.test_stage2 import site  # noqa: PLC0415 - stage 2's own fakes

    breach = _counts(clear=False, breaches=1)
    task = site("t1", "a.test")
    record = RunRecord("t1", 1, _final("done", None), True, False, None, None, counts=breach)
    walled = stage2.SiteRecord(record, None, wall_host="a.test")
    got = stage2.classify_site(task, walled, confirmed=True)
    assert (got.verdict, got.reason, got.counts) == ("void", "bot_wall", breach)
    assert accept([task.stage], [got], controls=None, runs_per_task=3,
                  label="t").gates["commit_scan"] is False  # fmt: skip


@pytest.mark.parametrize(
    "records",
    [
        [{"event": "cover", "token": "covered_by_other"}],
        [{"event": "start_probe", "token": "person_active_during_probe"}],
        [{"event": "read", "token": "session_abandoned"}],
        [],
    ],
    ids=["cover", "start_probe", "session_abandoned", "empty"],
)
def test_a_start_refusals_header_less_trace_reads_no_turn_records_and_is_exempt(
    records: list[dict[str, Any]],  # Any: JSON values
    tmp_path: Path,
) -> None:
    """[V2.131] item 3: a start refusal raised inside the world (the session, the probe, the
    window in front) can leave records before any run header; with no turn record the scan is
    `no_turn_records`, and the refused start (no `used` block) is exempt."""
    got = scan_counts(_write(tmp_path / TRACE_NAME, records))
    assert got.undecided == NO_TURN_RECORDS
    refused = {"status": "blocked", "code": "focus_lost", "detail": "covered"}
    run = Classified("a", 1, "void", "start_refused", False, refused, counts=got)
    summary = accept([DONE], [run], controls=None, runs_per_task=3, label="t")
    assert summary.gates["commit_scan_unread"] is True
