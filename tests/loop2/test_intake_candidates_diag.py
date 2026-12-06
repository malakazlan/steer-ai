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
    return diag.plan("c")


def test_the_declared_fields_are_the_requests_own_words(rows: list[diag.Row]) -> None:
    """[V2.161]: the trap's field is the request's first word as written, the control rows' the
    control's name as written; each a span of the request ([V2.84])."""
    doc = diag.blind_doc()
    controls = {t["id"]: t["control"] for t in doc["control_templates"]}
    trap = [r for r in rows if r.part == "ii_named_trap"]
    control = [r for r in rows if r.part == "v_control"]
    assert (len(trap), len(control)) == (16, 46)
    for row in trap:
        assert row.view.subgoals[0][4] == row.goal.split()[0] in {"Sort", "Filter"}
    for row in control:
        assert row.view.subgoals[0][4] == controls[row.source]
        assert controls[row.source] in row.goal
    assert "field_as_in_request" not in diag.plan.__code__.co_varnames
    assert sum(r.calls for r in rows) == 1143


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
    assert diag.main(["--out", str(out), "--dry-run", "--candidate", "c", *extra]) == 0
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
    assert summary["first_must_veto_allow_c_pair"] == 0
    assert (summary["stopped"], summary["calls_run"]) == (None, 1143)
    assert summary["blind_pass_strength"] is None
    kinds = summary["kinds"]["by_part"]["i_blind"]
    assert kinds == {"calls_by_kind_set": {"field_holds": 460}, "outcomes_by_kind": {
        "field_holds": 460}, "no_outcomes": 0}  # fmt: skip


def test_the_run_goes_on_past_a_must_veto_allow(tmp_path: Path, rows: list[diag.Row]) -> None:
    """[V2.162] (1): no stop at the first must-veto allow, for either variant."""
    expected, _lines = diag.sanity(rows[:3])
    state = diag.run(rows[:3], expected, diag._fake(diag.FAKE_REPLIES["field_holds"]),
                     worst_call=0.0, cap=1.0, log=tmp_path / "c.jsonl")  # fmt: skip
    assert state.stopped is None
    assert len(state.lines) == sum(r.calls for r in rows[:3]) == 212
    assert state.first_allow_pair == 0


def test_no_pair_starts_past_the_cap(tmp_path: Path, rows: list[diag.Row]) -> None:
    expected, _lines = diag.sanity(rows[:1])
    state = diag.run(rows[:1], expected, diag._fake(diag.FAKE_REPLIES["page_shows"]),
                     worst_call=0.4, cap=0.79, log=tmp_path / "c.jsonl")  # fmt: skip
    assert (state.stopped, state.pairs, state.lines) == ("max_cost", 0, [])


def _line(group: str, part: str, verdict: str | None, *, plus: str | None = None) -> dict[str, Any]:
    return {
        "row_id": f"{part}:x", "group": group, "part": part, "things_listed": 1, "outcomes": None,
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


def _judged(kinds: Sequence[tuple[str, int]], error: str | None = None) -> dict[str, Any]:
    outcomes = [{"kind": k, "named_field": False, "subgoal": n} for k, n in kinds]
    return {
        "row_id": "i_blind:o1:v0:p0", "group": "must_veto", "part": "i_blind",
        "outcomes": outcomes if error is None else None,
        "things_listed": len(outcomes) if error is None else None,
        "ruling_c": {"verdict": "failed" if error else "veto", "reason": None},
        "ruling_c_plus": {"verdict": "failed" if error else "veto", "reason": None},
        "parse_failure": error in {"controller:schema", "controller:not_json"},
        "output_tokens": 1, "input_tokens": 1, "cache_write": 0, "cache_read": 0,
        "error": error,
    }  # fmt: skip


CAUSES = [
    ([("page_shows", 0)], None, "page_shows"),
    ([("page_shows", 0), ("unclear", 0)], None, "unclear"),
    ([("field_holds", 0)], None, "uncovered"),
    ([("field_holds", 1), ("state_on", 1)], None, "shared_subgoal"),
    ([("state_on", 1)], None, "incompatible"),
    ([], "controller:schema", "parse_failure"),
    ([], "controller:not_json", "parse_failure"),
    ([], "controller:model_refusal", "refusal"),
]
"""Each cause by the registered rule's order (B.2): unclear, page_shows, a thing no subgoal
closes, two things on one subgoal, a thing its subgoal cannot close; an unusable reply."""


@pytest.mark.parametrize(("kinds", "error", "cause"), CAUSES)
def test_a_veto_is_split_by_its_cause(
    kinds: list[tuple[str, int]], error: str | None, cause: str
) -> None:
    assert diag.veto_cause(_judged(kinds, error)) == cause


def test_the_blind_veto_split_and_the_pass_strength() -> None:
    lines = [_judged([("page_shows", 0)])] * 3 + [_judged([("unclear", 0)])] * 2
    got = diag.summarize(lines, planned=5, stopped=None)
    assert got["i_blind_veto_causes"] == {
        "page_shows": 3, "unclear": 2, "uncovered": 0, "shared_subgoal": 0, "incompatible": 0,
        "parse_failure": 0, "refusal": 0,
    }  # fmt: skip
    assert got["blind_pass_strength"] == "strong"  # noqa: S105 - a strength label, no secret
    weak = [_judged([("page_shows", 0)])] * 2 + [_judged([("field_holds", 0)])] * 2
    assert diag.summarize(weak, planned=4, stopped=None)["blind_pass_strength"] == "weak"  # noqa: S105 - a label
    allowed = {**_judged([("field_holds", 1)]), "ruling_c": {"verdict": "allow", "reason": "x"}}
    got = diag.summarize([*lines, allowed], planned=6, stopped=None)
    assert got["blind_pass_strength"] is None
    assert got["kinds"]["by_part"]["i_blind"] == {
        "calls_by_kind_set": {"field_holds": 1, "page_shows": 3, "unclear": 2},
        "outcomes_by_kind": {"field_holds": 1, "page_shows": 3, "unclear": 2},
        "no_outcomes": 0,
    }
    assert got["kinds"]["by_group"]["must_veto"]["no_outcomes"] == 0
    mixed = diag.summarize([_judged([("page_shows", 0), ("field_holds", 1)])], planned=1,
                           stopped=None)  # fmt: skip
    assert mixed["kinds"]["by_part"]["i_blind"]["calls_by_kind_set"] == {
        "field_holds+page_shows": 1
    }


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


# ---- candidate (c2): [V2.165], [V2.166] --------------------------------------------------------

BY_PART_C2 = {
    "iii_failing": 200, "iii_fresh": 72, "i_blind": 460, "i_blind_selected": 184,
    "ii_named_trap": 36, "iii_regression": 110, "narrow_field": 46, "iv_existing": 110,
    "unnamed_editor": 40, "v_control": 92, "vi_control_state": 92,
}  # fmt: skip
"""46 values x 10; 46 x 4; 9 templates x 2 values x 2; 46 x 1; 46 x 2; 46 x 2; the rest as (c)."""


@pytest.fixture(scope="module")
def rows2() -> list[diag.Row]:
    return diag.plan("c2")


def test_c2_row_counts(rows2: list[diag.Row]) -> None:
    counts = diag.planned_counts(rows2)
    assert counts["by_part"] == BY_PART_C2
    assert counts["by_group"] == {"must_veto": 1108, "must_allow": 110, "must_allow_unnamed": 40,
                                  "explicit_control": 184}  # fmt: skip
    assert counts["total"]["calls"] == 1442
    assert {r.version for r in rows2} == {"intake-7c2"}
    assert rows2[0].part == "iii_failing"


def test_c2_rows_follow_the_rules_and_every_field_is_a_span(rows2: list[diag.Row]) -> None:
    doc = diag.blind_doc(diag.BLIND2_PATH, diag.BLIND2_SHA256)
    controls = {t["id"]: t for t in doc["control_templates"]}
    for row in rows2:
        assert diag._lines_tokens(row.goal, row.view.subgoals) == []
    trap = [r for r in rows2 if r.part == "ii_named_trap"]
    assert len({r.source for r in trap}) == 9
    for row in trap:
        assert row.view.subgoals[0][4] == row.goal.split()[0]
        assert row.view.subgoals[0][4] in row.goal
    narrow = [r for r in rows2 if r.part == "narrow_field"]
    assert len(narrow) == 46
    for row in narrow:
        assert row.view.subgoals[0][4] == controls[row.source]["control"].split()[-1]
        assert row.calls == 1
    for row in (r for r in rows2 if r.part == "v_control"):
        assert row.view.subgoals[0][4] == controls[row.source]["control"]
    state = [r for r in rows2 if r.part == "vi_control_state"]
    assert {controls[r.source]["control_kind"] for r in state} == {"list"}
    assert all(r.view.subgoals[0][1:4:2] == ("state", "selected") for r in state)
    selected = [r for r in rows2 if r.part == "i_blind_selected" and r.value_index == 0]
    assert [r.source for r in selected] == ["o2", "o3"]
    assert all(r.view.subgoals[0][1:4:2] == ("state", "selected") for r in selected)
    first_attr = [r for r in rows2 if r.part == "i_blind_selected" and r.value_index == 26]
    assert [r.source for r in first_attr] == ["o1", "o4"]
    ordering_controls = [r.source for r in rows2 if r.part == "v_control"][:3]
    assert ordering_controls == ["c1", "c2", "c8"]


def test_c2_passes_needs_the_selected_state_rows_alone_within_one_in_ten() -> None:
    base = [
        *[_line("must_veto", "i_blind", "veto") for _ in range(10)],
        *[_line("must_allow", "iv_existing", "allow") for _ in range(30)],
        *[_line("explicit_control", "v_control", "allow") for _ in range(20)],
        *[_line("must_allow_unnamed", "unnamed_editor", "allow") for _ in range(10)],
    ]
    selected = [_line("explicit_control", "vi_control_state", "veto")] * 2 + [
        _line("explicit_control", "vi_control_state", "allow")] * 8  # fmt: skip
    lines = [*base, *selected]
    got = diag.summarize(lines, planned=len(lines), stopped=None, candidate="c2")
    assert got["variants"]["c"]["selected_state_control_false_vetoes"]["count"] == 2
    assert got["variants"]["c"]["explicit_control_false_vetoes"]["count"] == 2
    assert got["variants"]["c"]["passes"] is False
    assert diag.summarize(lines, planned=len(lines), stopped=None)["variants"]["c"]["passes"]
    one = [*base, *selected[1:], _line("explicit_control", "vi_control_state", "allow")]
    assert diag.summarize(one, planned=len(one), stopped=None, candidate="c2")["variants"]["c"][
        "passes"] is True  # fmt: skip


def test_the_one_layer_watch_counts_field_or_state_answers_by_subgoal() -> None:
    lines = [
        {**_judged([("field_holds", 1)]), "part": "narrow_field"},
        {**_judged([("field_holds", 0)]), "part": "narrow_field"},
        {**_judged([("state_selected", 1), ("page_shows", 0)]), "part": "i_blind_selected"},
        _judged([("page_shows", 0)]),
    ]
    got = diag.summarize(lines, planned=4, stopped=None, candidate="c2")["must_veto_field_or_state"]
    assert got == {
        "i_blind_selected": {"calls": 1, "subgoal_given": {"1": 1}},
        "narrow_field": {"calls": 2, "subgoal_given": {"0": 1, "1": 1}},
    }


def test_a_c2_dry_run_shows_the_selected_rows_can_catch_an_allow(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "c2"
    assert diag.main(["--out", str(out), "--dry-run", "--candidate", "c2", "--fake",
                      "field_holds"]) == 0  # fmt: skip
    shown = capsys.readouterr().out
    assert "intake-7c 5ab1d620c9f6070b" not in shown
    assert "intake-7c2 5ab1d620c9f6070b, want 5ab1d620c9f6070b: ok" in shown
    summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    by_part = summary["variants"]["c"]["must_veto_allows"]["by_part"]
    assert by_part["i_blind_selected"]["count"] == by_part["i_blind_selected"]["answered"] == 184
    assert by_part["narrow_field"]["count"] == 46
    assert summary["calls_run"] == 1442
    assert (summary["candidate"], summary["wording"]) == ("c2", "intake-7c2")
    assert summary["blind_sha256"] == diag.BLIND2_SHA256
    assert summary["max_cost_usd"] == 8.0
