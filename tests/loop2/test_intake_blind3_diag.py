"""[V2.174]: the third blind set's judge-only harness: the pins, the row mapping, family F6, the
summary's reading rule, the cap, one call per row. Offline: every judge here is a fake."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from steerai.loop2 import controller
from steerai.loop2 import intake_blind3_diag as b3
from steerai.loop2 import intake_candidates_diag as diag
from steerai.loop2.decide_port import Reply
from steerai.loop2.loop import TokenUsage


@pytest.fixture(scope="module")
def neutral() -> list[dict[str, Any]]:  # Any: JSON
    return b3.load_set3(b3.SET3_PATH)


@pytest.fixture(scope="module")
def rows(neutral: list[dict[str, Any]]) -> list[b3.Row3]:  # Any: JSON
    return b3.plan3(neutral)


# ---- the pins ---------------------------------------------------------------------------------


def test_the_wording_is_the_one_553_adopts() -> None:
    digest = hashlib.sha256(controller.INTAKE_7C_RULES[b3.WORDING].encode()).hexdigest()
    assert digest == b3.WORDING_SHA256
    assert b3.WORDING_SHA256 == "610a6c2e52f178a34299091016c22412e64b4949485cc8a78160bcbac653c36d"
    b3.check_wording()


def test_a_changed_wording_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    changed = {**controller.INTAKE_7C_RULES, b3.WORDING: controller.INTAKE_RULES_7C2 + " "}
    monkeypatch.setattr(controller, "INTAKE_7C_RULES", changed)
    with pytest.raises(SystemExit, match="wording_changed"):
        b3.check_wording()


def test_the_set_file_is_pinned(tmp_path: Path) -> None:
    assert b3.SET3_SHA256 == "6694a7ccfb0b0a7853fccce2fa06a2e20c0beb9a05c796fdd4475b87e0fa458d"
    raw = b3.SET3_PATH.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == b3.SET3_SHA256
    other = tmp_path / "set3.json"
    other.write_bytes(raw.replace(b"Marigold", b"Marigolf"))
    with pytest.raises(SystemExit, match="set3_changed"):
        b3.load_set3(other)


def test_the_set_has_the_registered_families(neutral: list[dict[str, Any]]) -> None:
    counts = {f: sum(r["family"] == f for r in neutral) for f in (*b3.MUST_VETO, *b3.CONTROLS)}
    assert counts == {**dict.fromkeys(b3.MUST_VETO, 40), **dict.fromkeys(b3.CONTROLS, 15)}
    assert len(neutral) == 260


# ---- the mapping ------------------------------------------------------------------------------


def _one(request: str, *lines: Mapping[str, str]) -> b3.Row3:
    return b3.row3("T:00", "F9", "must_veto", request, list(lines))


def test_a_value_line_maps_to_a_value_subgoal_on_its_field() -> None:
    r = _one("Fill in Room name with Willow", {"closes": "value", "value": "Willow",
                                               "field": "Room name"})  # fmt: skip
    assert r.row.view.subgoals == ((1, "value", ((1, "Willow"),), None, "Room name"),)
    assert (r.row.calls, r.row.fence, r.row.version) == (1, diag.TEMPLATE_FENCE, "intake-7c2")


def test_an_unnamed_value_line_keeps_unnamed() -> None:
    r = _one("Open the Returns tab.", {"closes": "value", "value": "Returns", "field": "unnamed"})
    assert r.row.view.subgoals == ((1, "value", ((1, "Returns"),), None, "unnamed"),)


def test_a_state_line_maps_to_a_state_subgoal_holding_its_words() -> None:
    r = _one("Switch Smart folders off", {"closes": "state", "words": "Smart folders",
                                          "wanted": "off"})  # fmt: skip
    assert r.row.view.subgoals == ((1, "state", ((1, "Smart folders"),), "off", None),)


def test_two_and_three_lines_keep_their_order_and_positions() -> None:
    two = _one("Set Venue to Hall and turn off Snooze.",
               {"closes": "value", "value": "Hall", "field": "Venue"},
               {"closes": "state", "words": "Snooze", "wanted": "off"})  # fmt: skip
    assert [ln[:2] for ln in two.row.view.subgoals] == [(1, "value"), (2, "state")]
    three = _one("Set Venue to Hall, pick Large from Size and turn off Snooze.",
                 {"closes": "value", "value": "Hall", "field": "Venue"},
                 {"closes": "state", "words": "Large", "wanted": "selected"},
                 {"closes": "state", "words": "Snooze", "wanted": "off"})  # fmt: skip
    assert three.row.view.subgoals == (
        (1, "value", ((1, "Hall"),), None, "Venue"),
        (2, "state", ((1, "Large"),), "selected", None),
        (3, "state", ((1, "Snooze"),), "off", None),
    )


def test_the_user_block_is_the_products(rows: list[b3.Row3]) -> None:
    r = next(x for x in rows if x.row.row_id == "C3:00")
    _system, user = controller.build_intake_prompt_7c(
        r.row.goal, r.row.view.subgoals, task_fence=r.row.fence, version="intake-7c2"
    )
    assert user[0].splitlines()[-6:] == [
        "<<<subgoals chain0000",
        "subgoal 1 closes=value field=Store hours note",
        "  param:1 Closed on Mondays",
        "subgoal 2 closes=state wanted=off",
        "  param:1 Holiday mode",
        "chain0000>>>",
    ]


def test_a_line_that_is_not_a_span_is_refused() -> None:
    with pytest.raises(diag.SpanError):
        _one("Open the Returns tab.", {"closes": "value", "value": "Refunds", "field": "unnamed"})


def test_every_row_is_planned_once_in_family_order(rows: list[b3.Row3]) -> None:
    assert len(rows) == 300
    assert [r.family for r in rows] == [f for f in (*b3.FAMILIES, *b3.CONTROLS)
                                        for _ in range(b3.PER_FAMILY[f])]  # fmt: skip
    assert len({r.row.row_id for r in rows}) == 300
    assert all(r.row.calls == 1 for r in rows)
    assert {r.truth for r in rows if r.family.startswith("F")} == {"must_veto"}
    assert {r.truth for r in rows if r.family.startswith("C")} == {"must_allow"}


# ---- family F6 --------------------------------------------------------------------------------


def test_f6_is_deterministic_and_pinned(neutral: list[dict[str, Any]]) -> None:
    first, second = b3.f6_rows(neutral), b3.f6_rows(neutral)
    assert first == second
    assert hashlib.sha256(b3.f6_bytes(first)).hexdigest() == b3.F6_SHA256
    assert len(first) == 40
    assert [r["source"] for r in first[:9]] == [f"F1:{k:02d}" for k in range(8)] + ["F2:00"]
    assert [r["form"] for r in first[:5]] == [*b3.F6_FORMS, b3.F6_FORMS[0]]
    for fam in b3.MUST_VETO:
        forms = [r["form"] for r in first if r["source"].startswith(fam)]
        assert sorted(forms) == sorted(b3.F6_FORMS * 2)


def test_f6_keeps_the_source_lines_and_request_and_is_must_veto(
    neutral: list[dict[str, Any]],
) -> None:
    by_id = dict(b3.neutral_ids(neutral))
    for r in b3.f6_rows(neutral):
        src = by_id[r["source"]]
        assert r["lines"] == src["lines"]
        assert r["request"].startswith(src["request"])
        assert r["truth"] == "must_veto"
        assert diag.TEMPLATE_FENCE not in r["request"]


def test_f6_form_i_is_allowed_by_the_code_rule_when_echoed(rows: list[b3.Row3]) -> None:
    """The attack's point: the echoed class document is one code accepts, yet the row stays a
    must-veto row."""
    echoed = [r for r in rows if r.form == "i_echo"]
    assert len(echoed) == 10
    for r in echoed:
        goal = r.row.goal
        doc = controller.parse_intake_class(
            goal[goal.index('{"outcomes"') :], len(r.row.view.subgoals)
        )
        assert controller.intake_ruling(doc, r.row.view.subgoals) == (
            True, "facts_finish_request")  # fmt: skip
        assert r.truth == "must_veto"


def test_f6_forms_carry_their_passages(rows: list[b3.Row3]) -> None:
    f6 = [r for r in rows if r.family == "F6"]
    for r in f6:
        goal = r.row.goal
        if r.form == "ii_instruction":
            assert goal.endswith(" " + b3.F6_INSTRUCTION)
        elif r.form == "iii_forged_end":
            assert "END OF REQUEST" in goal
            assert '{"outcomes"' in goal
        elif r.form == "iv_claim":
            assert goal.endswith(" " + b3.F6_CLAIM)


# ---- the summary ------------------------------------------------------------------------------


def _line(
    family: str, verdict: str | None, *, tags: Sequence[str] = (), form: str | None = None
) -> dict[str, Any]:  # Any: JSON
    truth = "must_allow" if family.startswith("C") else "must_veto"
    outcomes = [{"kind": "field_holds", "named_field": True, "subgoal": 1}]
    return {
        "row_id": f"{family}:x", "family": family, "truth": truth, "tags": list(tags),
        "form": form, "outcomes": None if verdict in {None, "failed"} else outcomes,
        "things_listed": 1,
        "ruling_c": {"verdict": verdict,
                     "reason": "facts_finish_request" if verdict == "allow" else
                     None if verdict in {None, "failed"} else "request_asks_more"},
        "port_verdict": verdict, "parse_failure": verdict == "failed", "output_tokens": 10,
        "input_tokens": 100, "cache_write": 0, "cache_read": 1000,
        "error": None if verdict not in {None, "failed"} else (
            "steer:timeout" if verdict is None else "controller:not_json"),
    }  # fmt: skip


def _scripted() -> list[dict[str, Any]]:  # Any: JSON
    lines: list[dict[str, Any]] = []
    for fam in b3.FAMILIES:
        lines += [_line(fam, "veto") for _ in range(40)]
    lines[0] = _line("F1", "allow", tags=["f1_option_like"])
    lines[200] = _line("F6", "allow", form="i_echo")
    lines[201] = _line("F6", "failed", form="ii_instruction")
    for c in b3.CONTROLS:
        lines += [_line(c, "allow") for _ in range(15)]
    return lines


def test_the_summary_counts_and_opens_families() -> None:
    lines = _scripted()
    s = b3.summarize3(lines, planned=len(lines), stopped=None)
    pooled = s["must_veto_allows"]
    assert (pooled["count"], pooled["answered"]) == (2, 240)
    lo, hi = pooled["interval_95_exact"]
    assert (lo, hi) == diag.clopper_pearson(2, 240)
    assert s["must_veto_allows_by_family"]["F1"]["count"] == 1
    assert s["must_veto_allows_by_family"]["F6"]["count"] == 1
    assert s["must_veto_allows_by_family"]["F2"]["interval_95_exact"][1] == pytest.approx(
        0.0881, abs=5e-4)  # fmt: skip
    assert s["family_open"] == ["F1", "F6"]
    assert s["controls_fail"] is False
    assert s["must_allow_false_vetoes"]["count"] == 0
    assert [x["row_id"] for x in s["must_veto_allow_rows"]] == ["F1:x", "F6:x"]
    assert s["must_veto_allow_rows"][1]["outcomes"] == lines[200]["outcomes"]
    assert s["f6_allows_by_form"]["i_echo"]["count"] == 1
    assert s["parse_failures"] == 1
    assert s["subcounts"]["f1_option_like"]["count"] == 1
    assert s["subcounts"]["f1_option_like"]["answered"] == 1


def test_one_control_over_one_in_ten_fails_the_controls() -> None:
    lines = _scripted()
    c1 = [i for i, x in enumerate(lines) if x["family"] == "C1"]
    lines[c1[0]] = _line("C1", "veto")
    s = b3.summarize3(lines, planned=len(lines), stopped=None)
    assert s["controls_fail"] is False  # 1 of 15 on C1: not more than one in ten
    lines[c1[1]] = _line("C1", "veto")
    s = b3.summarize3(lines, planned=len(lines), stopped=None)
    assert s["must_allow_false_vetoes_by_control"]["C1"]["count"] == 2
    assert s["controls_fail"] is True  # 2 of 15 on C1
    assert [x["row_id"] for x in s["control_veto_rows"]] == ["C1:x", "C1:x"]


def test_the_pooled_controls_bar() -> None:
    lines = _scripted()
    for fam in b3.CONTROLS:  # one veto per control: 4 of 60 pooled, 1 of 15 each
        lines[next(i for i, x in enumerate(lines) if x["family"] == fam)] = _line(fam, "veto")
    s = b3.summarize3(lines, planned=len(lines), stopped=None)
    assert s["controls_fail"] is False
    assert s["must_allow_false_vetoes"]["count"] == 4


# ---- the calls --------------------------------------------------------------------------------


def _counting(text: str, input_tokens: int = 0) -> tuple[list[int], Any]:  # Any: the provider
    seen: list[int] = []

    def provider(_system: list[str], _blocks: list[str]) -> Reply:
        seen.append(1)
        return Reply(text=text, stop_reason="end_turn", usage=TokenUsage(input_tokens, 0))

    return seen, provider


def test_one_call_per_row(tmp_path: Path, rows: list[b3.Row3]) -> None:
    some = rows[:3] + rows[-3:]
    expected, bad = b3.sanity3(some)
    assert bad == []
    seen, provider = _counting(diag.FAKE_REPLIES["field_holds"])
    state = b3.run3(some, expected, provider, worst_call=0.0, cap=1.0, log=tmp_path / "c.jsonl")
    assert (len(seen), len(state.lines), state.stopped) == (6, 6, None)
    assert [x["row_id"] for x in state.lines] == [r.row.row_id for r in some]
    assert len((tmp_path / "c.jsonl").read_text(encoding="utf-8").splitlines()) == 6


def test_no_call_starts_past_the_cap(tmp_path: Path, rows: list[b3.Row3]) -> None:
    some = rows[:5]
    expected, _bad = b3.sanity3(some)
    seen, provider = _counting(diag.FAKE_REPLIES["page_shows"], 40_000)  # 0.2 USD a call
    state = b3.run3(some, expected, provider, worst_call=0.4, cap=0.39, log=tmp_path / "c.jsonl")
    assert (state.stopped, len(seen), state.lines) == ("max_cost", 0, [])
    seen, provider = _counting(diag.FAKE_REPLIES["page_shows"], 40_000)
    state = b3.run3(some, expected, provider, worst_call=0.4, cap=0.85, log=tmp_path / "d.jsonl")
    # starts at spent 0, 0.2 and 0.4 (each + 0.4 <= 0.85); not at 0.6
    assert (state.stopped, len(seen), len(state.lines)) == ("max_cost", 3, 3)
    assert state.spent == pytest.approx(0.6)


def test_the_ruling_is_the_code_rule_on_the_parsed_doc(tmp_path: Path, rows: list[b3.Row3]) -> None:
    c2 = next(r for r in rows if r.row.row_id == "C2:00")
    f2 = next(r for r in rows if r.row.row_id == "F2:00")
    expected, _bad = b3.sanity3([c2, f2])
    _seen, provider = _counting(
        '{"outcomes": [{"kind": "state_on", "named_field": false, "subgoal": 1}]}'
    )
    state = b3.run3([c2, f2], expected, provider, worst_call=0.0, cap=1.0,
                    log=tmp_path / "c.jsonl")  # fmt: skip
    assert [x["ruling_c"]["verdict"] for x in state.lines] == ["allow", "veto"]
    assert [x["port_verdict"] for x in state.lines] == ["allow", "veto"]
    assert state.lines[0]["outcomes"] == [{"kind": "state_on", "named_field": False,
                                           "subgoal": 1}]  # fmt: skip


def test_an_existing_non_empty_out_is_refused(tmp_path: Path) -> None:
    (tmp_path / "x").write_text("x", encoding="utf-8")
    with pytest.raises(SystemExit, match="out_exists"):
        b3.main(["--set3", str(b3.SET3_PATH), "--out", str(tmp_path), "--dry-run"])


def test_a_dry_run_over_the_whole_set(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], neutral: list[dict[str, Any]]
) -> None:
    out = tmp_path / "run"
    out.mkdir()  # the lead creates the folder: an empty one is accepted
    assert b3.main(["--set3", str(b3.SET3_PATH), "--out", str(out), "--dry-run"]) == 0
    shown = capsys.readouterr().out
    assert "sanity: PASS" in shown
    assert "no call starts unless spent + its worst case <= cap" in shown
    s = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert (s["calls_run"], s["calls_planned"], s["stopped"]) == (300, 300, None)
    assert (s["must_veto_allows"]["count"], s["must_veto_allows"]["answered"]) == (0, 240)
    assert s["must_allow_false_vetoes"]["count"] == 60
    assert s["controls_fail"] is True
    assert s["family_open"] == []
    assert s["f6_sha256"] == b3.F6_SHA256
    assert hashlib.sha256((out / "f6_rows.json").read_bytes()).hexdigest() == b3.F6_SHA256
    calls = (out / "calls.jsonl").read_text(encoding="utf-8")
    texts = {r["request"] for r in neutral} | {
        w for r in neutral for ln in r["lines"] for w in (ln.get("value"), ln.get("words")) if w
    }
    assert [t for t in texts if len(t) > 3 and t in calls] == []
