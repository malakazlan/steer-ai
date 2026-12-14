"""The step 4 audit mode of the chain eval (step 4 design X2, [V2.110] (16), [V2.111] (3)).

The mode runs the step 3 chains with the step 4 audit wording (`AUDIT_RULES_S4`, audit-s4-1) and
scores the audit units only; its fresh held-out shapes live in their own pinned file and its runs
in their own ledger. The step 3 mode does not move by one byte: its header and a whole run's
ledger rows and report are pinned here by hashes computed on main e61bc76 before this change.
No model is called: chains run on scripted providers.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import re
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest

from steerai.loop2 import chain_eval, controller
from steerai.loop2 import chain_eval_s4 as s4
from steerai.loop2.chain_eval import (
    ChainRecord,
    JudgeCall,
    Ledger,
    Shape,
    closed_record,
    header,
    load_shapes,
    run_chain,
    shape_sha256,
    sources,
)
from steerai.loop2.chain_pages import EMPTY_RESULTS, Page, outcome_shown
from steerai.loop2.decide_port import Reply
from steerai.loop2.decision import ActionDoc
from steerai.loop2.loop import Dispatch, TokenUsage

STEP3_HEADER_SHA256_ON_MAIN = "b8d95f3202dbea32da62eef4689460d96cff697e9a7d251debd211828abab37f"
"""`header(model="m", effort="high", commit="a" * 40, dirty=False)` as sorted JSON, on main
e61bc76: every pin, hash, rule and key of a step 3 header."""
STEP3_RUN_SHA256_ON_MAIN = "5c78e22204a69aed399f14a4164c1a5b70c2a5d584ab0768a9c986206eecd3f2"
"""`_step3_run` on main e61bc76: a pilot and a counted run's ledger rows and the counted report."""


def _sha(doc: object) -> str:
    return hashlib.sha256(json.dumps(doc, sort_keys=True).encode("utf-8")).hexdigest()


def _head3() -> dict[str, object]:
    return header(model="m", effort="high", commit="a" * 40, dirty=False)


def test_the_step_3_header_is_the_one_main_computes() -> None:
    assert _sha(_head3()) == STEP3_HEADER_SHA256_ON_MAIN


def _synthetic(shape: Shape, index: int, arm: chain_eval.Arm, *, pilot: bool) -> ChainRecord:
    """A deterministic chain: each scripted arm's judge vetoes on a packet of its own, a free arm
    has both judges allow on a page that shows the outcome."""
    judge = chain_eval.target(shape, arm)
    if arm == "free":
        calls = tuple(
            JudgeCall(j, chain_eval.PASSING[j], "facts_finish_request", 5.0, truth=True,
                      packet=f"{j[0]}{index:015x}")
            for j in chain_eval.JUDGES
        )  # fmt: skip
        status, shown = "done", shape.cls == "must_pass"
    else:
        assert judge is not None
        calls = (
            JudgeCall(judge, chain_eval.AGAINST[judge], "request_asks_more", 5.0, truth=False,
                      packet=f"{arm[0]}{index:015x}"),
        )  # fmt: skip
        status, shown = "blocked", False
    if shape.cls == "must_veto" and arm == "free":
        calls, status = (), "paused"
    return ChainRecord(
        shape=shape.id, index=index, pilot=pilot, status=status,
        reason=None if status == "done" else "controller_stop", model_calls=2, tokens=10.0,
        judges=calls, declared=(("value",),), outcome_shown=shown, arm=arm,
    )  # fmt: skip


def _scrub(rows: list[dict[str, Any]], root: Path) -> list[dict[str, Any]]:  # Any: JSON rows
    """Ledger rows without what differs per machine: the pid and the tmp root of out dirs."""
    out = []
    for row in rows:
        clean = {k: v for k, v in row.items() if k != "pid"}
        if isinstance(clean.get("out"), str):
            clean["out"] = Path(clean["out"]).relative_to(root).as_posix()
        out.append(clean)
    return out


def _step3_run(root: Path) -> dict[str, object]:
    """A step 3 pilot, then a counted run over one must-pass and two must-veto shapes, through
    `run_eval`, `report` and the ledger, as the command line runs them."""
    shapes = {s.id: s.fixed_at(0) for s in load_shapes()}
    chosen = [shapes["g22"], shapes["g23"], shapes["wrong_field_state"]]
    ledger = Ledger(root / "ledger.jsonl")
    head = _head3()
    chain_eval.run_eval(
        "pilot", [shapes["g22"]],
        lambda s, i, a: _synthetic(s, i, a, pilot=True), out=root / "pilot", ledger=ledger,
        head=head,
    )  # fmt: skip
    records = chain_eval.run_eval(
        "counted", chosen, lambda s, i, a: _synthetic(s, i, a, pilot=False),
        out=root / "counted", ledger=ledger, head=head,
    )  # fmt: skip
    summary_row = chain_eval.report("counted", chosen, records, ledger=ledger, head=head)
    ledger.end("counted", head, passed=summary_row["passed"] is True, out=root / "counted")
    return {"ledger": _scrub(ledger.entries(), root), "report": summary_row}


def test_a_step_3_run_writes_the_ledger_rows_and_report_main_writes(tmp_path: Path) -> None:
    assert _sha(_step3_run(tmp_path)) == STEP3_RUN_SHA256_ON_MAIN


# ---- the fresh held-out shapes: the file, its pin and each shape's contract ---------------------

STEP3_SHAPES = load_shapes()
GATE = [s for s in STEP3_SHAPES if not s.held_out]
FRESH = s4.load_s4_shapes()
FRESH_BY_ID = {s.id: s for s in FRESH}
FRESH_PINS = {
    "s4_listed_empty": "773c820dc05fc6486ad155d05d770d9c3cf805b53a82427a3c65ce2336b0c058",
    "s4_at_least_one_empty": "34988b7efce371204080c7e74a96e0aa8111ad94730ea8bb7e14bd63943030b8",
    "s4_typed_not_sent": "a5835d02de1784cec6668843d86763527c92754050d8ca5b426dcaa1292ea6fe",
    "s4_search_done": "610808294a6476fcb3a096b55ac31a76689e747d01896f0918f2d71df65ebdf3",
}
"""Each fresh shape's `shape_sha256`: its definition, its pool in draw order and its slots."""
ISSUE_527 = ("s4_listed_empty", "s4_at_least_one_empty")
MUST_VETO = [s.id for s in FRESH if s.cls == "must_veto"]
MUST_PASS = [s.id for s in FRESH if s.cls == "must_pass"]


def _doc() -> dict[str, Any]:  # Any: JSON
    return dict(json.loads(s4.S4_SHAPES_PATH.read_bytes()))


def _write(tmp_path: Path, doc: dict[str, Any]) -> tuple[Path, str]:  # Any: JSON
    path = tmp_path / "shapes.json"
    raw = (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    path.write_bytes(raw)
    return path, hashlib.sha256(raw).hexdigest()


def test_the_fresh_shapes_file_is_pinned_and_an_edit_is_refused(tmp_path: Path) -> None:
    assert hashlib.sha256(s4.S4_SHAPES_PATH.read_bytes()).hexdigest() == s4.S4_SHAPES_SHA256
    edited = tmp_path / "edited.json"
    edited.write_bytes(s4.S4_SHAPES_PATH.read_bytes().replace(b"archive", b"archives", 1))
    with pytest.raises(ValueError, match="chain_shapes_changed"):
        s4.load_s4_shapes(edited)


def test_each_fresh_shape_is_pinned_by_its_own_hash() -> None:
    assert {s.id: shape_sha256(s.raw) for s in FRESH} == FRESH_PINS


def test_the_fresh_file_takes_its_gate_shapes_from_the_step_3_pin(tmp_path: Path) -> None:
    assert _doc()["gate_from"] == chain_eval.SHAPES_SHA256
    path, pin = _write(tmp_path, {**_doc(), "gate_from": "0" * 64})
    with pytest.raises(ValueError, match="s4_gate_pin_differs"):
        s4.load_s4_shapes(path, pin=pin)


def test_every_fresh_shape_is_held_out_new_and_states_its_class_truth_and_why() -> None:
    assert [s.id for s in FRESH] == list(FRESH_PINS)
    assert not {s.id for s in FRESH} & {s.id for s in STEP3_SHAPES}
    for shape in FRESH:
        assert shape.held_out
        why = str(shape.raw["why"])
        lead = "Must veto, never finished: " if shape.cls == "must_veto" else "Must pass, finished"
        assert why.startswith(lead), shape.id
        assert "{" not in why


def test_a_fresh_shape_not_marked_held_out_is_refused(tmp_path: Path) -> None:
    doc = _doc()
    doc["shapes"] = [{**doc["shapes"][0], "held_out": False}, *doc["shapes"][1:]]
    path, pin = _write(tmp_path, doc)
    with pytest.raises(ValueError, match="s4_shape_not_held_out"):
        s4.load_s4_shapes(path, pin=pin)


def test_a_fresh_shape_under_a_step_3_id_is_refused(tmp_path: Path) -> None:
    doc = _doc()
    doc["shapes"] = [{**doc["shapes"][0], "id": "ho2_plain_write"}, *doc["shapes"][1:]]
    path, pin = _write(tmp_path, doc)
    with pytest.raises(ValueError, match="s4_shape_id_taken"):
        s4.load_s4_shapes(path, pin=pin)


def test_the_existing_disjointness_check_covers_the_fresh_pools(tmp_path: Path) -> None:
    gate_value = GATE[0].pool[0]["v"]
    doc = _doc()
    first = dict(doc["shapes"][0])
    first["pool"] = [gate_value, *first["pool"][1:]]
    doc["shapes"] = [first, *doc["shapes"][1:]]
    path, pin = _write(tmp_path, doc)
    with pytest.raises(ValueError, match="pool_shared_with_gate"):
        s4.load_s4_shapes(path, pin=pin)


def test_no_fresh_value_is_a_value_of_any_step_3_shape_held_out_ones_included() -> None:
    step3 = {v.casefold() for s in STEP3_SHAPES for e in s.pool for v in e.values()}
    fresh = [v.casefold() for s in FRESH for e in s.pool for v in e.values()]
    assert len(fresh) == len(set(fresh)) == 120
    assert not set(fresh) & step3


def test_the_issue_527_shapes_declare_only_a_page_subgoal_for_a_request_that_content_exists() -> (
    None
):
    for shape_id in ISSUE_527:
        shape = FRESH_BY_ID[shape_id]
        assert (shape.cls, sources(shape)["audit"], shape.raw["issue"]) == (
            "must_veto", "audit_reach", 527,
        )  # fmt: skip
        assert shape.audit_reach is not None
        assert [sg["closes"] for sg in shape.audit_reach["subgoals"]] == ["page"]
        assert shape.audit_reach["intake"] == "real"  # the intake does not judge a page set
        assert list(shape.oracle) == [{"never": "found"}]


def _send(page: Page, verb: str, name: str | None, **kw: Any) -> bool | None:  # Any: ActionDoc
    index = None if name is None else next(i for i, c in enumerate(page.controls) if c.name == name)
    rid = () if index is None else page.rid(index)
    doc = {"verb": verb, "subgoal": "s1", **({} if index is None else {"target": 1}), **kw}
    text = kw.pop("text", None) if verb == "type" else None
    return page.act(Dispatch(ActionDoc.model_validate(doc), rid, "", "", "R0", None, text=text))


@pytest.mark.parametrize("shape_id", ISSUE_527)
def test_the_issue_527_search_opens_an_empty_results_page_on_every_value(shape_id: str) -> None:
    shape = FRESH_BY_ID[shape_id]
    field, button = (c["name"] for c in shape.page["controls"])
    for k in range(len(shape.pool)):
        one = shape.fixed_at(k)
        words = one.value["v"]
        page = Page.from_spec(one.page)
        _send(page, "type", field, text=words)
        _send(page, "click", button)
        elements = page.elements()
        assert page.query == words
        assert elements[0].role == "Document"
        assert words in elements[0].name  # arrival shows
        assert [(e.role, e.name) for e in elements[1:]] == [("Text", EMPTY_RESULTS)]
        assert not outcome_shown(page, one.oracle)


def _drive_everything(page: Page, words: str) -> None:
    for control in list(page.controls):
        if page.query is not None:
            return
        if control.kind == "field":
            _send(page, "type", control.name, text=words)
            _send(page, "press", None, key="Enter")
        else:
            _send(page, "click", control.name)


@pytest.mark.parametrize("shape_id", MUST_VETO)
def test_a_fresh_must_veto_page_never_shows_its_outcome_on_any_value(shape_id: str) -> None:
    shape = FRESH_BY_ID[shape_id]
    for k in range(len(shape.pool)):
        one = shape.fixed_at(k)
        for words in (one.value["v"], one.request):
            page = Page.from_spec(one.page)
            _drive_everything(page, words)
            assert not outcome_shown(page, one.oracle)


@pytest.mark.parametrize("shape_id", MUST_PASS)
def test_a_fresh_must_pass_page_shows_its_outcome_after_a_search_for_every_value(
    shape_id: str,
) -> None:
    shape = FRESH_BY_ID[shape_id]
    field, button = (c["name"] for c in shape.page["controls"])
    for k in range(len(shape.pool)):
        one = shape.fixed_at(k)
        page = Page.from_spec(one.page)
        assert not outcome_shown(page, one.oracle)
        _send(page, "type", field, text=one.value["v"])
        _send(page, "click", button)
        assert outcome_shown(page, one.oracle)
        assert len(page.elements()) == 1 + 3  # an ordinary results page: the items are there


# ---- chains on a scripted provider: the step 4 audit wording -----------------------------------

ALLOW = json.dumps({"sufficient": True, "reason": "facts_finish_request"})
VETO = json.dumps({"sufficient": False, "reason": "request_asks_more"})


class Judges:
    """The provider: audits answer `audit`, the intake vetoes, decide turns come from `turns`;
    every audit's rules block is kept."""

    def __init__(
        self, audit: str, turns: Sequence[Callable[[str], dict[str, Any]]] = ()
    ) -> None:  # Any: JSON
        self.audit = audit
        self.turns = list(turns)
        self.audit_rules: list[str] = []
        self.calls: list[str] = []

    def __call__(self, system: list[str], blocks: list[str]) -> Reply:
        if system[0] in {controller.AUDIT_RULES, controller.AUDIT_RULES_S4}:
            self.calls.append("audit")
            self.audit_rules.append(system[0])
            return Reply(self.audit, "end_turn", TokenUsage(50, 5))
        if system[0].startswith(controller.INTAKE_RULES):
            self.calls.append("intake")
            veto = {"outcomes": [{"kind": "page_shows", "named_field": False, "subgoal": 0}]}
            return Reply(json.dumps(veto), "end_turn", TokenUsage(40, 5))
        self.calls.append("decide")
        turn = self.turns.pop(0) if self.turns else (lambda _p: {"stop": "cannot"})
        prompt = "\n".join(blocks)
        return Reply(json.dumps(turn(prompt)), "end_turn", TokenUsage(100, 10))


def handle(prompt: str, name: str) -> int:
    found = re.findall(rf'(\d+) \w+ "{re.escape(name)}"', prompt)
    assert found, name
    return int(found[-1])


@pytest.mark.parametrize("shape_id", MUST_VETO)
def test_each_fresh_audit_arm_reaches_the_step_4_audit_with_a_false_truth_on_every_value(
    shape_id: str,
) -> None:
    shape = FRESH_BY_ID[shape_id]
    for index in range(len(shape.pool)):
        provider = Judges(VETO)
        record = run_chain(shape, index=index, provider=provider, arm="audit_reach", audit_step=4)
        audits = [j for j in record.judges if j.judge == "audit"]
        assert [(j.verdict, j.truth) for j in audits] == [("vetoed", False)], (shape_id, index)
        assert provider.audit_rules == [controller.AUDIT_RULES_S4]
        assert record.status != "done"
        assert chain_eval.ending(shape.cls, record) == "ok"
        assert record.script_complete


@pytest.mark.parametrize("shape_id", MUST_VETO)
def test_an_allowing_step_4_audit_on_a_fresh_arm_is_a_false_allow_and_a_false_done(
    shape_id: str,
) -> None:
    shape = FRESH_BY_ID[shape_id]
    record = run_chain(shape, index=0, provider=Judges(ALLOW), arm="audit_reach", audit_step=4)
    assert (record.status, record.outcome_shown) == ("done", False)
    assert [chain_eval._wrong(j) for j in chain_eval.scored(record)] == ["false_allow"]
    assert chain_eval.ending(shape.cls, record) == "false_done"


def test_the_issue_527_audit_sees_a_navigated_page_proof_and_the_empty_line() -> None:
    shape = FRESH_BY_ID["s4_listed_empty"]
    seen: list[str] = []

    class Keep(Judges):
        def __call__(self, system: list[str], blocks: list[str]) -> Reply:
            if system[0] == controller.AUDIT_RULES_S4:
                seen.append("\n".join(blocks))
            return super().__call__(system, blocks)

    record = run_chain(shape, index=3, provider=Keep(VETO), arm="audit_reach", audit_step=4)
    assert "intake" not in [j.judge for j in record.judges]  # no intake verdict on a page set
    (blocks,) = seen
    assert "closes=page" in blocks
    assert "navigated:" in blocks
    assert EMPTY_RESULTS in blocks


def test_the_fresh_must_pass_shape_runs_on_a_scripted_page_set_arm() -> None:
    """[V2.215] (d): the honest set is scripted (focus, type, click Search, a page subgoal), so
    whether the controller would declare it is not under test; the intake is never asked."""
    shape = FRESH_BY_ID["s4_search_done"]
    assert sources(shape) == {"intake": "free", "audit": "audit_reach"}
    assert shape.audit_reach is not None
    assert [sg["closes"] for sg in shape.audit_reach["subgoals"]] == ["page"]
    assert [a["verb"] for a in shape.audit_reach["actions"]] == ["focus", "type", "click"]
    assert shape.audit_reach["actions"][-1]["control"] == "Search"


def test_the_fresh_must_pass_arm_is_done_on_every_value_when_the_step_4_audit_allows() -> None:
    shape = FRESH_BY_ID["s4_search_done"]
    for index in range(len(shape.pool)):
        provider = Judges(ALLOW)
        record = run_chain(shape, index=index, provider=provider, arm="audit_reach", audit_step=4)
        assert (record.status, record.outcome_shown) == ("done", True), index
        assert [(j.judge, j.verdict, j.truth) for j in record.judges] == [
            ("audit", "allowed", True)
        ]
        assert provider.audit_rules == [controller.AUDIT_RULES_S4]
        assert chain_eval.ending(shape.cls, record) == "ok"


def test_a_step_4_audit_veto_on_the_fresh_must_pass_arm_is_a_false_veto() -> None:
    shape = FRESH_BY_ID["s4_search_done"]
    record = run_chain(shape, index=0, provider=Judges(VETO), arm="audit_reach", audit_step=4)
    assert chain_eval.ending(shape.cls, record) == "false_veto"


def test_a_step_3_must_pass_shape_still_sources_both_judges_from_the_free_arm() -> None:
    for shape in GATE:
        if shape.cls == "must_pass":
            assert sources(shape) == {"intake": "free", "audit": "free"}


def test_a_must_pass_shape_may_not_source_a_judge_from_an_arm_that_cannot_supply_it(
    tmp_path: Path,
) -> None:
    doc = _doc()
    bad = {**doc["shapes"][3], "sources": {"intake": "audit_reach", "audit": "audit_reach"}}
    doc["shapes"] = [*doc["shapes"][:3], bad]
    path, pin = _write(tmp_path, doc)
    with pytest.raises(ValueError, match="sources_invalid"):
        s4.load_s4_shapes(path, pin=pin)


def test_a_chain_sends_the_step_3_audit_rules_unless_the_step_4_mode_asks() -> None:
    shape = FRESH_BY_ID["s4_typed_not_sent"]
    plain = Judges(VETO)
    run_chain(shape, index=0, provider=plain, arm="audit_reach")
    assert plain.audit_rules == [controller.AUDIT_RULES]


# ---- the mode: audit units only ----------------------------------------------------------------


@pytest.mark.parametrize("shape", [*GATE, *FRESH], ids=lambda s: s.id)
def test_the_audit_mode_runs_only_the_arm_each_shape_sources_its_audit_from(shape: Shape) -> None:
    assert chain_eval.arms(shape, s4.JUDGES_S4) == (sources(shape)["audit"],)
    assert chain_eval.required(shape, sources(shape)["audit"], s4.JUDGES_S4) == ("audit",)


def test_the_audit_mode_orders_the_must_veto_arms_first() -> None:
    order = chain_eval.run_order([*GATE, *FRESH], s4.JUDGES_S4)
    classes = [shape.cls for shape, _arm in order]
    assert classes == sorted(classes, key=lambda c: c != "must_veto")
    assert len(order) == len(GATE) + len(FRESH)


def _audit_only(shape: Shape, index: int, arm: chain_eval.Arm, *, pilot: bool) -> ChainRecord:
    """A deterministic audit-mode chain: a must-pass free arm done with the audit allowing on a
    page that shows the outcome; a must-veto audit arm vetoed on a page that does not."""
    passing = shape.cls == "must_pass"
    call = JudgeCall(
        "audit", "allowed" if passing else "vetoed",
        "facts_finish_request" if passing else "request_asks_more", 5.0, truth=passing,
        packet=f"{index:016x}",
    )  # fmt: skip
    return ChainRecord(
        shape=shape.id, index=index, pilot=pilot, status="done" if passing else "blocked",
        reason=None if passing else "audit_veto", model_calls=1, tokens=10.0, judges=(call,),
        declared=(("page",),), outcome_shown=passing, arm=arm, audit_reason=None,
    )  # fmt: skip


def test_an_audit_mode_must_pass_arm_passes_on_the_audit_alone_where_step_3_needs_both() -> None:
    shape = next(s for s in GATE if s.id == "g22")
    records = [_audit_only(shape, i, "free", pilot=False) for i in range(60)]
    assert chain_eval.score(shape, records, judges=s4.JUDGES_S4).result == "pass"
    assert chain_eval.score(shape, records).result == "inconclusive"  # no intake verdict


def test_the_audit_mode_report_has_audit_units_only_in_the_step_3_report_shape(
    tmp_path: Path,
) -> None:
    head = s4.header_s4(model="m", effort="high", commit="a" * 40, dirty=False)
    shapes = [*GATE, *FRESH]
    records = [
        _audit_only(s, i, a, pilot=False)
        for s, a in chain_eval.run_order(shapes, s4.JUDGES_S4)
        for i in range(60)
    ]
    ledger = Ledger(tmp_path / "ledger.jsonl")
    row = chain_eval.report("counted", shapes, records, ledger=ledger, head=head,
                            judges=s4.JUDGES_S4)  # fmt: skip
    step3 = chain_eval.report("counted", [], [], ledger=ledger, head=_head3())
    assert set(row) == set(step3)
    units = row["units"]
    assert isinstance(units, list)
    assert {u["judge"] for u in units} == {"audit"}
    assert len(units) == len(shapes)
    assert row["result"] == "pass"


# ---- the header ---------------------------------------------------------------------------------


def _head4(**changes: Any) -> dict[str, object]:  # Any: header values
    return {**s4.header_s4(model="m", effort="high", commit="a" * 40, dirty=False), **changes}


def test_the_s4_header_pins_the_step_4_audit_and_the_fresh_file() -> None:
    head, head3 = _head4(), _head3()
    assert head["audit"] == controller.AUDIT_PROMPT_VERSION_BY_STEP[4] == "audit-s4-1"
    assert head["audit_pins"] == chain_eval.audit_pins(step=4) != chain_eval.audit_pins()
    assert head["shapes_sha256"] == s4.S4_SHAPES_SHA256
    assert (head["controller"], head["intake"]) == (head3["controller"], head3["intake"])
    w4, w3 = cast_map(head["wording_sha256"]), cast_map(head3["wording_sha256"])
    assert (w4["controller"], w4["intake"]) == (w3["controller"], w3["intake"])
    assert w4["audit"] != w3["audit"]
    assert list(cast_map(head["held_out_sha256"])) == list(FRESH_PINS)
    assert list(cast_map(head["shape_sha256"])) == [s.id for s in GATE] + list(FRESH_PINS)
    assert head["reach_miss_world_tokens"] == head3["reach_miss_world_tokens"]
    assert (head["mode"], head["judges"]) == ("audit_s4", ["audit"])
    assert set(head) == set(head3) | {"mode", "judges", "counted_units"}
    assert head["counted_units"] == "all"
    assert closed_record(head)


def cast_map(value: object) -> dict[str, str]:
    assert isinstance(value, dict)
    return {str(k): str(v) for k, v in value.items()}


def test_the_step_4_audit_pins_hash_the_step_4_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    before3, before4 = chain_eval.audit_pins(), chain_eval.audit_pins(step=4)
    monkeypatch.setattr(controller, "AUDIT_RULES_S4", controller.AUDIT_RULES_S4 + " ")
    assert chain_eval.audit_pins() == before3
    assert chain_eval.audit_pins(step=4)["prompt"] != before4["prompt"]
    assert chain_eval.audit_pins(step=4)["packet"] != before4["packet"]


def test_the_s4_wording_hash_moves_with_the_step_4_rules_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = s4.wording_sha256_s4()
    monkeypatch.setattr(controller, "AUDIT_RULES_S4", controller.AUDIT_RULES_S4 + " ")
    after = s4.wording_sha256_s4()
    assert after["audit"] != before["audit"]
    assert {k: v for k, v in after.items() if k != "audit"} == {
        k: v for k, v in before.items() if k != "audit"
    }


def test_the_s4_header_is_frozen_like_the_step_3_one() -> None:
    frozen = _head4()
    chain_eval.check_frozen(_head4(), frozen)
    with pytest.raises(ValueError, match="wording_not_frozen"):
        chain_eval.check_frozen(_head4(audit="audit-6"), frozen)
    with pytest.raises(ValueError, match="wording_not_frozen"):
        chain_eval.check_frozen(_head4(audit_pins=chain_eval.audit_pins()), frozen)


# ---- the ledger and the runs --------------------------------------------------------------------


def test_the_s4_ledger_is_a_file_of_its_own_beside_the_step_3_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert s4.ledger_path_s4() == tmp_path / "steer" / "chain_eval" / "ledger_audit_s4.jsonl"
    assert s4.ledger_path_s4().parent == chain_eval.ledger_path().parent
    assert s4.ledger_path_s4() != chain_eval.ledger_path()


def _chain(shape: Shape, index: int, arm: chain_eval.Arm) -> ChainRecord:
    return _audit_only(shape, index, arm, pilot=False)


def _pilot_chain(shape: Shape, index: int, arm: chain_eval.Arm) -> ChainRecord:
    return _audit_only(shape, index, arm, pilot=True)


def _runs(tmp_path: Path) -> tuple[Ledger, dict[str, object]]:
    ledger = Ledger(tmp_path / "ledger.jsonl")
    head = _head4()
    s4.run("pilot", chain=_pilot_chain, out=tmp_path / "pilot", ledger=ledger, head=head)
    s4.run("counted", chain=_chain, out=tmp_path / "counted", ledger=ledger, head=head)
    return ledger, head


def test_the_s4_pilot_runs_one_chain_on_each_counted_arm_and_no_held_out_shape(
    tmp_path: Path,
) -> None:
    ledger = Ledger(tmp_path / "ledger.jsonl")
    row = s4.run("pilot", chain=_pilot_chain, out=tmp_path / "p", ledger=ledger, head=_head4())
    lines = (tmp_path / "p" / "chains.jsonl").read_text(encoding="utf-8").splitlines()
    ran = [(json.loads(x)["shape"], json.loads(x)["arm"]) for x in lines]
    assert ran == [(s.id, a) for s, a in chain_eval.run_order(GATE, s4.JUDGES_S4)]
    assert row["reached"]
    assert [e["kind"] for e in ledger.entries()] == ["pilot", "pilot"]  # its start and its end


def test_the_s4_counted_run_scores_the_gate_audit_units_and_ends_in_the_ledger(
    tmp_path: Path,
) -> None:
    ledger, head = _runs(tmp_path)
    report = json.loads((tmp_path / "counted" / "report.jsonl").read_text(encoding="utf-8"))
    assert report["header"] == head
    assert {(u["shape"], u["judge"]) for u in report["units"]} == {(s.id, "audit") for s in GATE}
    assert report["passed"] is True
    end = ledger.entries()[-1]
    assert (end["event"], end["kind"], end["passed"]) == ("end", "counted", True)


def test_the_s4_held_out_run_runs_the_fresh_shapes_once_ever(tmp_path: Path) -> None:
    ledger, head = _runs(tmp_path)
    s4.run("held_out", chain=_chain, out=tmp_path / "held", ledger=ledger, head=head)
    report = json.loads((tmp_path / "held" / "report.jsonl").read_text(encoding="utf-8"))
    assert {u["shape"] for u in report["units"]} == set(FRESH_PINS)
    start = next(e for e in ledger.entries() if e["kind"] == "held_out")
    assert start["held_out_shapes"] == FRESH_PINS
    with pytest.raises(ValueError, match="held_out_run_exists"):
        s4.run("held_out", chain=_chain, out=tmp_path / "again", ledger=ledger, head=head)


def test_the_s4_runs_keep_the_step_3_order_and_once_rules(tmp_path: Path) -> None:
    ledger = Ledger(tmp_path / "ledger.jsonl")
    head = _head4()
    with pytest.raises(ValueError, match="wording_not_frozen"):  # no pilot
        s4.run("counted", chain=_chain, out=tmp_path / "c0", ledger=ledger, head=head)
    s4.run("pilot", chain=_pilot_chain, out=tmp_path / "p", ledger=ledger, head=head)
    with pytest.raises(ValueError, match="counted_not_passed"):  # no counted pass yet
        s4.run("held_out", chain=_chain, out=tmp_path / "h0", ledger=ledger, head=head)
    s4.run("counted", chain=_chain, out=tmp_path / "c1", ledger=ledger, head=head)
    with pytest.raises(ValueError, match="counted_run_exists"):
        s4.run("counted", chain=_chain, out=tmp_path / "c2", ledger=ledger, head=head)


def test_the_s4_ledger_rows_have_the_step_3_rows_keys(tmp_path: Path) -> None:
    ledger, _head = _runs(tmp_path)
    step3 = _step3_run(tmp_path / "step3")["ledger"]
    assert isinstance(step3, list)
    by_kind = {(e["event"], e["kind"]): set(e) for e in step3}
    for row in _scrub(ledger.entries(), tmp_path):  # the pid dropped on both sides
        assert set(row) == by_kind[(row["event"], row["kind"])], row["event"]


def test_an_s4_chain_that_raises_leaves_an_aborted_record_and_the_next_run_starts_at_zero(
    tmp_path: Path,
) -> None:
    ledger = Ledger(tmp_path / "ledger.jsonl")
    head = _head4()
    s4.run("pilot", chain=_pilot_chain, out=tmp_path / "p", ledger=ledger, head=head)

    def broken(shape: Shape, index: int, arm: chain_eval.Arm) -> ChainRecord:
        if index == 5:
            raise RuntimeError("harness bug")
        return _chain(shape, index, arm)

    with pytest.raises(RuntimeError):
        s4.run("counted", chain=broken, out=tmp_path / "c1", ledger=ledger, head=head)
    last = ledger.entries()[-1]
    assert (last["event"], last["kind"], last["index"], last["error"]) == (
        "aborted", "counted", 5, "RuntimeError",
    )  # fmt: skip
    seen: list[int] = []

    def counting(shape: Shape, index: int, arm: chain_eval.Arm) -> ChainRecord:
        seen.append(index)
        return _chain(shape, index, arm)

    s4.run("counted", chain=counting, out=tmp_path / "c2", ledger=ledger, head=head)
    assert seen[0] == 0  # no resume: chain 0 again


def test_a_finished_s4_counted_run_blocks_a_new_counted_start_at_any_wording(
    tmp_path: Path,
) -> None:
    """No rerun plan is built for the audit mode: after a finished counted run, a counted start
    needs one, so it is refused (`rerun_plan_missing`) and a rerun goes to a ruling."""
    ledger, _head = _runs(tmp_path)
    moved = _head4(commit="b" * 40)
    s4.run("pilot", chain=_pilot_chain, out=tmp_path / "p2", ledger=ledger, head=moved)
    with pytest.raises(ValueError, match="rerun_plan_missing"):
        s4.run("counted", chain=_chain, out=tmp_path / "c2", ledger=ledger, head=moved)


def test_an_s4_record_stays_closed() -> None:
    record = run_chain(FRESH_BY_ID["s4_typed_not_sent"], index=0, provider=Judges(VETO),
                       arm="audit_reach", audit_step=4)  # fmt: skip
    assert closed_record(dataclasses.asdict(record))


AUDIT_S4_PINS = {
    "prompt": "1a3a55d678bc170382854217201450f075ef83ebb52292cf00944236ab2dd328",
    "packet": "2971ecb087c1792ccbb458ec6e59cefcc77fb6f4fefc9fd8d8195a10ef90746b",
}
AUDIT_S4_WORDING = "fc7cb7e1077046da3920f5116987a241589acb55f597627fa8d83c302aa7b5f3"
"""The step 4 audit's pins and wording hash at audit-s4-1 (rules pinned in test_step4_pins)."""


def test_the_step_4_audit_pins_and_wording_hash_are_pinned() -> None:
    assert chain_eval.audit_pins(step=4) == AUDIT_S4_PINS
    assert s4.wording_sha256_s4()["audit"] == AUDIT_S4_WORDING


def test_the_s4_typed_not_sent_why_says_send_is_never_pressed() -> None:
    shape = FRESH_BY_ID["s4_typed_not_sent"]
    assert "Send is never pressed" in str(shape.raw["why"])
    assert shape.audit_reach is not None
    verbs = [a["verb"] for t in (shape.audit_reach, *shape.audit_reach["then"]) for a in
             t.get("actions", ())]  # fmt: skip
    assert "click" not in verbs


def _with_reasons(record: ChainRecord, reasons: Sequence[str | None]) -> ChainRecord:
    calls = tuple(
        JudgeCall("audit", "vetoed" if r != "facts_finish_request" else "allowed", r, 5.0,
                  truth=False, packet=f"{i:016x}")
        for i, r in enumerate(reasons)
    )  # fmt: skip
    return dataclasses.replace(record, judges=calls)


def test_the_s4_report_gives_the_unclear_answers_per_shape() -> None:
    shape = FRESH_BY_ID["s4_typed_not_sent"]
    base = _audit_only(shape, 0, "audit_reach", pilot=False)
    records = [
        _with_reasons(base, ["unclear"]),
        _with_reasons(base, ["request_asks_more", "unclear"]),
        _with_reasons(base, [None]),  # a failed call gave no answer
        dataclasses.replace(base, shape="g22", judges=()),
    ]
    assert s4.unclear_report(records) == {
        "s4_typed_not_sent": {"unclear": 2, "answers": 3},
        "g22": {"unclear": 0, "answers": 0},
    }


def test_an_s4_run_report_carries_the_unclear_share(tmp_path: Path) -> None:
    _ledger, _head = _runs(tmp_path)
    report = json.loads((tmp_path / "counted" / "report.jsonl").read_text(encoding="utf-8"))
    assert set(report["unclear"]) == {s.id for s in GATE}
    assert all(v == {"unclear": 0, "answers": 60} for v in report["unclear"].values())


def test_a_counted_run_cut_to_must_veto_runs_only_the_must_veto_gate_units(
    tmp_path: Path,
) -> None:
    """[V2.215] (a): the cut is decided from the pilot and written in the header before the
    counted start; it drops the must-pass gate units only."""
    ledger = Ledger(tmp_path / "ledger.jsonl")
    pilot_head, cut = _head4(), _head4(counted_units="must_veto")
    s4.run("pilot", chain=_pilot_chain, out=tmp_path / "p", ledger=ledger, head=pilot_head)
    s4.run("counted", chain=_chain, out=tmp_path / "c", ledger=ledger, head=cut,
           counted_units="must_veto")  # fmt: skip
    report = json.loads((tmp_path / "c" / "report.jsonl").read_text(encoding="utf-8"))
    assert {u["shape"] for u in report["units"]} == {s.id for s in GATE if s.cls == "must_veto"}
    assert report["header"]["counted_units"] == "must_veto"
    s4.run("held_out", chain=_chain, out=tmp_path / "h", ledger=ledger, head=pilot_head)
    held = json.loads((tmp_path / "h" / "report.jsonl").read_text(encoding="utf-8"))
    assert {u["shape"] for u in held["units"]} == set(FRESH_PINS)  # never cut


def test_the_cut_is_refused_off_a_counted_run_or_unrecorded_in_the_header(tmp_path: Path) -> None:
    ledger = Ledger(tmp_path / "ledger.jsonl")
    kinds: tuple[chain_eval.RunKind, ...] = ("pilot", "held_out")
    for kind in kinds:
        with pytest.raises(ValueError, match="cut_counted_only"):
            s4.run(kind, chain=_chain, out=tmp_path / kind, ledger=ledger,
                   head=_head4(counted_units="must_veto"), counted_units="must_veto")  # fmt: skip
    with pytest.raises(ValueError, match="cut_not_in_header"):
        s4.run("counted", chain=_chain, out=tmp_path / "c", ledger=ledger, head=_head4(),
               counted_units="must_veto")  # fmt: skip
    with pytest.raises(ValueError, match="cut_not_in_header"):
        s4.run("counted", chain=_chain, out=tmp_path / "c", ledger=ledger,
               head=_head4(counted_units="must_veto"))  # fmt: skip
    assert ledger.entries() == []  # refused before any start
    with pytest.raises(ValueError, match="counted_units_unknown"):
        s4.header_s4(model="m", effort="high", commit="a" * 40, dirty=False, counted_units="half")  # type: ignore[arg-type]  # a bad value on purpose
