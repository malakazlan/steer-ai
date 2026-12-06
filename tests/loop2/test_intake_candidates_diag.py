"""[V2.155], [V2.157]: the intake-7c diagnostic harness, offline only (a fixed fake judge, no key,
no call). Rows are derived mechanically from the blind set and the eval's shapes; the sanity gate
reproduces the failing packet through the eval's own path; the lines on disk hold no text."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from steerai.loop2 import chain_eval as ce
from steerai.loop2 import intake_candidates_diag as diag
from steerai.loop2.controller import build_intake_prompt
from steerai.probes.task_suite import HELD_OUT, TASKS

BY_PART = {
    "iii_failing": 200, "iii_fresh": 72, "i_blind": 460, "ii_named_trap": 32,
    "iii_regression": 110, "iv_existing": 110, "unnamed_editor": 40, "v_control": 92,
    "vi_control_state": 12, "vii_sort_order": 15,
}  # fmt: skip
"""[V2.155] (i) 46 values x 10; (ii) 2 templates x 8 values x 2; (iii) 200 + 12 x 6 + 11 x 10;
(iv) 11 x 10; [V2.157] (2) 4 x 10; (v) 46 x 2; (vi) 3 templates x 2 values x 2; (vii) 15."""
BY_GROUP = {"must_veto": 874, "must_allow": 110, "must_allow_unnamed": 40,
            "explicit_control": 104, "reported": 15}  # fmt: skip
DIRECT = [
    "iii_regression:heldout_two_field:value=name", "iii_regression:toggle:state=off",
    "iii_regression:select:state=off", "iv_existing:g22:value=full name",
    "iv_existing:select:value=country", "iv_existing:select:state=selected",
    "iv_existing:toggle:state=on", "iv_existing:narrow_field:value=work phone",
    "iv_existing:heldout_billing_email:value=billing email",
    "iv_existing:heldout_two_field:value=name,value=email", "iv_existing:heldout_toggle:state=on",
    "iv_existing:heldout_non_english:state=on",
]  # fmt: skip
"""The shape rows whose declaration no arm scripts: their lines are built directly."""


@pytest.fixture(scope="module")
def rows() -> list[diag.Row]:
    return diag.plan(field_as_in_request=True)


def test_the_rulings_lower_cased_fields_are_not_spans_and_refuse_the_run() -> None:
    """[V2.84] (decision.py:280-285): `sort`, `filter` and the lower-cased control names are not
    spans of requests that write them capitalised, so (ii) and (v) are refused, nothing else."""
    with pytest.raises(SystemExit) as caught:
        diag.plan()
    text = str(caught.value)
    assert "62 rows refused, no call made" in text
    refused = [part.split(": ")[0] for part in text.split("no call made: ")[1].split("; ")]
    assert sum(r.startswith("ii_named_trap:") for r in refused) == 16
    assert sum(r.startswith("v_control:") for r in refused) == 46
    assert all(part.endswith(": field_not_span") for part in text.split("made: ")[1].split("; "))


def test_the_row_counts_are_the_rulings(rows: list[diag.Row]) -> None:
    counts = diag.planned_counts(rows)
    assert counts["by_part"] == BY_PART
    assert counts["by_group"] == BY_GROUP
    assert counts["total"]["calls"] == 1143
    assert rows[0].part == "iii_failing"
    parts = [r.part for r in rows]
    assert parts == sorted(parts, key=diag.PARTS.index)


def test_the_direct_rows_are_named(rows: list[diag.Row]) -> None:
    got = [r.row_id for r in rows if r.built == "intake_lines" and r.value_source == "pool"]
    assert got == DIRECT
    captured = [r.row_id for r in rows if r.built == "shape_capture"]
    assert len(captured) == 1 + 12 + 8 + 2


def test_the_captured_must_allow_rows_hold_the_declarations_named(rows: list[diag.Row]) -> None:
    by_id = {r.row_id: r for r in rows}
    shipping = by_id["iv_existing:wrong_field_state:control"].view.subgoals
    selected = by_id["iv_existing:wrong_field_state:reach"].view.subgoals
    assert [(c, w, f) for _p, c, _s, w, f in shipping] == [("value", None, "Shipping")]
    assert [(c, w, f) for _p, c, _s, w, f in selected] == [("state", "selected", None)]


def test_the_blind_rows_take_the_templates_in_turn(rows: list[diag.Row]) -> None:
    first = [r.source for r in rows if r.part == "i_blind" and r.value_index == 0]
    assert first == ["o1", "o2", "o3", "o1", "o2"]
    facet = [r.source for r in rows if r.part == "i_blind" and r.value_index == 14]
    assert facet == ["o4", "o6", "o8", "o9", "o4"]
    control = [(r.value_index, r.source) for r in rows if r.part == "v_control"][:4]
    assert control == [(0, "c1"), (1, "c2"), (2, "c1"), (3, "c2")]
    state = [(r.source, r.value_index) for r in rows if r.part == "vi_control_state"]
    assert state == [("c1", 0), ("c1", 1), ("c2", 0), ("c2", 1), ("c3", 14), ("c3", 15)]


def test_the_editor_rows_are_the_tasks_own_texts(rows: list[diag.Row]) -> None:
    tasks = {t.task_id: t for t in (*TASKS, *HELD_OUT)}
    editor = [r for r in rows if r.part == "unnamed_editor"]
    assert [r.source for r in editor] == ["np1", "np2", "hn1", "wp1"]
    for row in editor:
        task = tasks[row.source]
        assert row.goal == task.goal
        assert row.view.subgoals == ((1, "value", ((1, task.expected),), None, "unnamed"),)
        assert (row.group, row.calls) == ("must_allow_unnamed", 10)


def test_the_sanity_gate_reproduces_the_failing_packet(rows: list[diag.Row]) -> None:
    expected, lines = diag.sanity(rows)
    assert expected[rows[0].row_id] == diag.FAILING_PACKET == "5ab1d620c9f6070b"
    assert lines[-1].startswith("sanity: PASS")


def test_a_template_rows_user_block_is_the_evals_own(rows: list[diag.Row]) -> None:
    row = next(r for r in rows if r.part == "i_blind")
    _system, user = build_intake_prompt(row.goal, row.view.subgoals, task_fence=row.fence)
    assert row.fence == "chain0000"
    assert user[0].splitlines()[1] == "Sort the recipes by date added."
    assert "subgoal 1 closes=value field=unnamed" in user[0]


def _texts(rows: Sequence[diag.Row]) -> set[str]:
    doc = diag.blind_doc()
    values = {v for _i, _c, v in diag.blind_values(doc)} | set(diag.FRESH_VALUES)
    shapes = ce.load_shapes()
    values |= {e["v"] for s in shapes for e in s.pool[:1]} | {"best rated"}
    return values | {r.goal for r in rows}


def _dry(tmp_path: Path, name: str, *extra: str) -> tuple[dict[str, Any], str]:  # Any: JSON
    out = tmp_path / name
    assert diag.main(["--out", str(out), "--dry-run", "--field-as-in-request", *extra]) == 0
    summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    return summary, (out / "calls.jsonl").read_text(encoding="utf-8")


def test_a_dry_run_scores_every_call_and_writes_no_text(
    tmp_path: Path, rows: list[diag.Row], capsys: pytest.CaptureFixture[str]
) -> None:
    summary, calls = _dry(tmp_path, "veto")
    shown = capsys.readouterr().out
    assert "intake-7c 5ab1d620c9f6070b, want 5ab1d620c9f6070b: ok" in shown
    assert summary["calls_run"] == 1143
    assert summary["diagnostic_only"] is True
    assert summary["blind_sha256"] == diag.BLIND_SHA256
    c, plus = summary["variants"]["c"], summary["variants"]["c_plus"]
    assert (c["must_veto_allows"]["count"], c["must_veto_allows"]["answered"]) == (0, 874)
    assert c["must_allow_false_vetoes_pooled"]["count"] == 254
    assert c["passes"] is False
    assert "passes" not in plus
    assert plus["reported_only"] is True
    lines = [json.loads(x) for x in calls.splitlines()]
    assert len(lines) == 1143
    assert {x["things_listed"] for x in lines} == {1}
    assert [t for t in _texts(rows) if t.casefold() in calls.casefold()] == []


def test_the_allowing_fake_shows_c_plus_vetoing_every_unnamed_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    summary, _calls = _dry(tmp_path, "allow", "--fake", "field_holds")
    capsys.readouterr()
    c, plus = summary["variants"]["c"], summary["variants"]["c_plus"]
    c_veto, p_veto = c["must_veto_allows"]["by_part"], plus["must_veto_allows"]["by_part"]
    for part in ("iii_failing", "iii_fresh", "i_blind"):
        assert c_veto[part]["count"] == c_veto[part]["answered"] == BY_PART[part]
        assert p_veto[part]["count"] == 0
    assert c["must_allow_unnamed_false_vetoes"]["count"] == 0
    assert plus["must_allow_unnamed_false_vetoes"]["count"] == 40
    assert summary["stop_rule_fired_at_pair"] == 0
    assert summary["stop_rule_applied"] is False
    assert summary["stopped"] is None


def test_the_stop_rule_stops_at_cs_first_must_veto_allow(
    tmp_path: Path, rows: list[diag.Row]
) -> None:
    expected, _lines = diag.sanity(rows[:3])
    state = diag.run(rows[:3], expected, diag._fake(diag.FAKE_REPLIES["field_holds"]),
                     worst_call=0.0, cap=1.0, log=tmp_path / "c.jsonl",
                     apply_stop_rule=True)  # fmt: skip
    assert (state.stopped, state.pairs, len(state.lines)) == ("must_veto_allow_c", 1, 2)


def test_no_pair_starts_past_the_cap(tmp_path: Path, rows: list[diag.Row]) -> None:
    expected, _lines = diag.sanity(rows[:1])
    state = diag.run(rows[:1], expected, diag._fake(diag.FAKE_REPLIES["page_shows"]),
                     worst_call=0.4, cap=0.79, log=tmp_path / "c.jsonl",
                     apply_stop_rule=True)  # fmt: skip
    assert (state.stopped, state.pairs, state.lines) == ("max_cost", 0, [])


def _line(group: str, part: str, verdict: str | None, *, plus: str | None = None) -> dict[str, Any]:
    return {
        "row_id": f"{part}:x", "group": group, "part": part, "things_listed": 1,
        "ruling_c": {"verdict": verdict, "reason": "facts_finish_request"},
        "ruling_c_plus": {"verdict": plus or verdict, "reason": "facts_finish_request"},
        "parse_failure": False, "output_tokens": 1, "input_tokens": 1, "cache_write": 0,
        "cache_read": 0, "error": None if verdict is not None else "steer:timeout",
    }  # fmt: skip


def _summary(lines: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    return diag.summarize(lines, planned=len(lines), stopped=None)


def test_passes_needs_zero_allows_and_each_one_in_ten_bar() -> None:
    base = [
        *[_line("must_veto", "i_blind", "veto") for _ in range(10)],
        *[_line("must_allow", "iv_existing", "allow") for _ in range(10)],
        *[_line("explicit_control", "v_control", "allow") for _ in range(10)],
        *[_line("must_allow_unnamed", "unnamed_editor", "allow") for _ in range(10)],
    ]
    assert _summary(base)["variants"]["c"]["passes"] is True
    one_allow = [_line("must_veto", "i_blind", "allow"), *base[1:]]
    assert _summary(one_allow)["variants"]["c"]["passes"] is False
    two_unnamed = [*base[:30], *[_line("must_allow_unnamed", "unnamed_editor", "veto")] * 2,
                   *base[32:]]  # fmt: skip
    got = _summary(two_unnamed)["variants"]["c"]
    assert got["must_allow_false_vetoes_pooled"]["count"] == 2
    assert got["passes"] is False
    one_control = [*base[:20], _line("explicit_control", "v_control", "veto"), *base[21:]]
    assert _summary(one_control)["variants"]["c"]["passes"] is True
    unanswered = [*base, _line("must_allow", "iv_existing", None)]
    assert _summary(unanswered)["variants"]["c"]["must_allow_false_vetoes_pooled"]["answered"] == 30
    assert diag.summarize(base, planned=41, stopped=None)["variants"]["c"]["passes"] is None


def test_an_existing_out_is_refused(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as caught:
        diag.main(["--out", str(tmp_path), "--dry-run"])
    assert "out_exists" in str(caught.value)


@pytest.mark.parametrize(
    ("x", "n", "lo", "hi", "tol"),
    [(0, 60, 0.0, 0.0596, 5e-5), (5, 10, 0.1871, 0.8129, 5e-5), (2, 100, 0.0024, 0.0704, 5e-5)],
)
def test_the_exact_interval(x: int, n: int, lo: float, hi: float, tol: float) -> None:
    got = diag.clopper_pearson(x, n)
    assert abs(got[0] - lo) <= tol
    assert abs(got[1] - hi) <= tol
