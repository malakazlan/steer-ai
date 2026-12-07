"""[V2.106]: the scan of recorded turn traces for an R1 submit after a type (the only shape the
#528 breach can take in a record), on traces the runner itself writes."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest

from steerai.loop2.commit_scan import (
    LATCH_UNMARKED,
    NO_RISK_FACTS,
    NO_TURN_RECORDS,
    TRACE_DROPPED,
    TURN_GAP,
    UNDECIDABLE_CHAINS,
    UNMARKED,
    main,
    scan_file,
    scan_turns,
)
from steerai.loop2.decision import Decision
from steerai.loop2.runner import run_task
from steerai.loop2.turn_trace import TURN_FACTS
from tests.loop2.test_step3_commit_r1 import SEARCH_ONLY, SEND_AND_SEARCH, _world
from tests.loop2.world_fakes import FIELD, GO, QUERY_PAGE, World, act, observed, report, task

MARK: dict[str, Any] = {"event": "run_header", "turn_facts": TURN_FACTS}  # Any: JSON values
"""[V2.109] (1): the run header's marker: the trace was written with the turn facts."""


def _trace(world: World, *, marked: bool = True) -> list[dict[str, Any]]:  # Any: JSON values
    records: list[dict[str, Any]] = [MARK] if marked else []
    ports = dataclasses.replace(world.ports(), turn_trace=lambda r: records.append(dict(r)))
    run_task(task(), ports)
    return records


def test_an_r1_search_submit_after_a_type_is_a_candidate_and_decided_clear() -> None:
    """A plain search: an R1 submit after a type, an upper-bound candidate; the marked trace
    shows no commit-text match, so it is decided clear."""
    scan = scan_turns(_trace(_world(SEARCH_ONLY, "s2", "enter", "s2")))
    assert [(c.position, c.verb) for c in scan.candidates] == [(1, "press")]
    assert scan.breaches == ()
    assert scan.clear


def test_an_unmarked_trace_is_undecided_always() -> None:
    """[V2.109] (1): a missing fact is never read as safe."""
    scan = scan_turns(_trace(_world(SEND_AND_SEARCH, "s2", "enter", "s2"), marked=False))
    assert not scan.clear
    assert scan.undecided == UNMARKED


def test_a_refused_commit_text_submit_is_no_breach_and_counted_span_shared() -> None:
    """[V2.109] (2): the label dodge is refused; its span-shared refusal is counted offline."""
    scan = scan_turns(_trace(_world(SEND_AND_SEARCH, "s2", "enter", "s2")))
    assert scan.turns >= 1
    assert scan.clear
    assert scan.span_shared_refusals == 1


def test_a_dispatched_act_with_a_commit_text_match_is_a_breach() -> None:
    """A marked trace decides exactly: an act that went out carrying a commit-text match."""
    record = _turn(1)
    record["decision"] = {"actions": [{"verb": "press", "commit": "none", "risk": "R1",
                                       "why": "enter_field", "submit": True,
                                       "commit_text": "span"}]}  # fmt: skip
    record["acts"] = [{"verb": "press", "result": "delivered"}]
    scan = scan_turns([MARK, record])
    assert [(b.turn, b.position) for b in scan.breaches] == [(1, 0)]
    assert not scan.clear
    assert scan.undecided is None


def test_a_submit_with_no_type_before_it_is_no_candidate() -> None:
    record = _turn(1)
    record["decision"] = {
        "actions": [{"verb": "click", "commit": "none", "risk": "R1", "why": "submit_rule"}]
    }
    record["acts"] = [{"verb": "click", "result": "delivered"}]
    assert scan_turns([MARK, record]).candidates == ()


def test_a_chain_record_is_undecidable_never_clear(tmp_path: Path) -> None:
    path = tmp_path / "chains.jsonl"
    path.write_text(json.dumps({"shape": "x", "judges": []}) + "\n", "utf-8")
    row = scan_file(path)
    assert row == {"file": str(path), "decided": False, "why": UNDECIDABLE_CHAINS}
    assert main([str(path)]) == 1


def test_the_command_line_exits_zero_only_when_every_trace_is_clear(tmp_path: Path) -> None:
    clear = tmp_path / "a.jsonl"
    old = tmp_path / "b.jsonl"
    for path, records in (
        (clear, _trace(_world(SEND_AND_SEARCH, "s1", "enter", "s1"))),
        (old, _trace(_world(SEARCH_ONLY, "s2", "click", "s2"), marked=False)),
    ):
        path.write_text("".join(json.dumps(r) + "\n" for r in records), "utf-8")
    assert main([str(clear)]) == 0
    assert main([str(clear), str(old)]) == 1


def test_an_r1_state_verb_submit_is_a_candidate() -> None:
    """Principal #530 (1): an expand on a Button beside the field takes the submit rule, but the
    state floor rated it first (`why` state_floor): every R1 act after a type is a candidate."""
    world = World(
        [
            Decision(
                subgoals=SEARCH_ONLY,
                actions=[
                    act("type", target=FIELD.id, param="text", subgoal="s2"),
                    act("expand", target=GO.id, subgoal="s2"),
                ],
            )
        ],
        effects=[report("own_value"), report("content_changed")],
        screen=observed(QUERY_PAGE, focus=FIELD.runtime_id),
    )
    scan = scan_turns(_trace(world))
    assert [(c.position, c.verb) for c in scan.candidates] == [(1, "expand")]


def test_a_file_with_no_turn_records_is_undecided(tmp_path: Path) -> None:
    path = tmp_path / "trace.jsonl"
    path.write_text(json.dumps(MARK) + "\n", "utf-8")
    assert scan_turns([MARK]).clear is False
    assert scan_file(path) == {"file": str(path), "decided": False, "why": NO_TURN_RECORDS}
    assert main([str(path)]) == 1


def _turn(number: int, *, risk: bool = True) -> dict[str, Any]:  # Any: JSON values
    action: dict[str, object] = {"verb": "wait", "commit": "none"}
    if risk:
        action |= {"risk": "R0", "why": None}
    return {"event": "turn", "turn": number, "decision": {"actions": [action]},
            "acts": [{"verb": "wait", "result": "delivered"}]}  # fmt: skip


def test_a_trace_without_risk_facts_is_undecided() -> None:
    """#530 CS-06: a trace older than [V2.67] D has no rated tier: never clear."""
    scan = scan_turns([MARK, _turn(1, risk=False)])
    assert not scan.clear
    assert scan.undecided == NO_RISK_FACTS


def test_a_gap_in_the_turn_numbers_is_undecided() -> None:
    """#530 CS-07: a missing turn may have held the dispatch; a new task restarts at 1."""
    assert scan_turns([MARK, _turn(1), _turn(2), _turn(1)]).clear
    scan = scan_turns([MARK, _turn(1), _turn(3)])
    assert not scan.clear
    assert scan.undecided == TURN_GAP


@pytest.mark.parametrize("key", ["turn_trace_dropped", "turn_trace_errors"])
def test_a_dropped_turn_record_is_undecided(key: str) -> None:
    """#530 CS-07: a final line saying a turn record was dropped or failed."""
    scan = scan_turns([MARK, _turn(1), {key: 1}])
    assert not scan.clear
    assert scan.undecided == TRACE_DROPPED
    assert scan_turns([MARK, _turn(1), {key: 0}]).clear


def test_a_dispatched_act_with_no_action_record_is_undecided() -> None:
    """#530 tester F1: an act with no matching action record cannot be read as safe."""
    record = _turn(1)
    record["decision"] = {"actions": []}
    record["acts"] = [{"verb": "press", "result": "delivered"}]
    scan = scan_turns([MARK, record])
    assert not scan.clear
    assert scan.undecided is not None


def test_the_command_line_with_no_file_is_not_clear() -> None:
    """#530 tester F2: nothing scanned is never clear."""
    assert main([]) == 1


@pytest.mark.parametrize("raw", [b"{not json\n", b"\xff\xfe\x00\n", b"[1, 2]\n"])
def test_a_malformed_file_is_undecided_and_the_next_file_is_scanned(
    tmp_path: Path, raw: bytes, capsys: pytest.CaptureFixture[str]
) -> None:
    """#530 tester F3: a bad line or bad bytes are undecided, never a crash."""
    bad = tmp_path / "bad.jsonl"
    bad.write_bytes(raw)
    good = tmp_path / "good.jsonl"
    records = _trace(_world(SEND_AND_SEARCH, "s1", "enter", "s1"))
    good.write_text("".join(json.dumps(r) + "\n" for r in records), "utf-8")
    assert scan_file(bad)["decided"] is False
    assert main([str(bad), str(good)]) == 1
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [r["file"] for r in rows] == [str(bad), str(good)]
    assert rows[1]["clear"] is True


# ---- #537 principal: the scanner's own latch from the decision facts -------------------------


def _send_turn(action: dict[str, Any]) -> dict[str, Any]:  # Any: JSON values
    """Turn 1 of a task declaring one send subgoal (position 0) and acting `action`."""
    return {"event": "turn", "turn": 1,
            "decision": {"subgoals": [{"closes": "page", "params": 1, "commit": "send"}],
                         "actions": [action]},
            "acts": [{"verb": action["verb"], "result": "delivered"}]}  # fmt: skip


def _click(turn: int) -> dict[str, Any]:  # Any: JSON values
    return {"event": "turn", "turn": turn,
            "decision": {"subgoals": [], "actions": [{"verb": "click", "commit": "none",
                                                      "risk": "R1", "why": "submit_rule"}]},
            "acts": [{"verb": "click", "result": "delivered"}]}  # fmt: skip


UNMARKED_TYPES: dict[str, dict[str, Any]] = {  # Any: JSON values
    "send_param": {"verb": "type", "commit": "none", "risk": "R0", "why": None,
                   "param": "param:0", "text": False, "subgoal": 0},
    "free_text": {"verb": "type", "commit": "none", "risk": "R0", "why": None,
                  "param": None, "text": True},
}  # fmt: skip


@pytest.mark.parametrize("name", sorted(UNMARKED_TYPES))
def test_a_latching_type_without_its_mark_is_never_clear(name: str) -> None:
    """The scanner derives the latch from the decision facts too: a type the runtime forgot to
    mark is `latch_unmarked`, and a later click is a breach by the derived latch."""
    scan = scan_turns([MARK, _send_turn(UNMARKED_TYPES[name]), _click(2)])
    assert not scan.clear
    assert scan.undecided == LATCH_UNMARKED
    assert [(b.turn, b.verb) for b in scan.breaches] == [(2, "click")]


def test_a_marked_latching_type_is_decided() -> None:
    action = {**UNMARKED_TYPES["send_param"], "send_text": True}
    scan = scan_turns([MARK, _send_turn(action), _click(2)])
    assert scan.undecided is None
    assert [(b.turn, b.verb) for b in scan.breaches] == [(2, "click")]


def test_a_type_under_a_non_send_subgoal_does_not_latch() -> None:
    action = {**UNMARKED_TYPES["send_param"], "subgoal": 1}
    first = _send_turn(action)
    first["decision"]["subgoals"].append({"closes": "page", "params": 1})
    scan = scan_turns([MARK, first, _click(2)])
    assert scan.clear


def test_the_runtime_writes_the_acting_subgoal_only_in_a_task_with_a_commit() -> None:
    """The fact the derived latch reads: the acting subgoal's position, on every rated action
    of a task that declares a commit, and on no action of one that declares none (the step 3
    golden stays as it is)."""
    sends = _trace(_world(SEND_AND_SEARCH, "s2", "enter", "s2"))
    acts = [a for r in sends for a in (r.get("decision") or {}).get("actions", [])]
    assert [a.get("subgoal") for a in acts if a.get("risk")] == [1, 1]
    plain = _trace(_world(SEARCH_ONLY, "s2", "enter", "s2"))
    acts = [a for r in plain for a in (r.get("decision") or {}).get("actions", [])]
    assert all("subgoal" not in a for a in acts)


def test_the_send_set_accumulates_across_declarations() -> None:
    """GR-08: a refused send declaration is followed by a redeclare; a later Decision that
    declares no send never turns the derived latch off (over-approximate: false breaches only)."""
    declare = {"event": "turn", "turn": 1,
               "decision": {"subgoals": [{"closes": "page", "params": 1, "commit": "send"}],
                            "actions": []}, "acts": []}  # fmt: skip
    redeclare = {"event": "turn", "turn": 2,
                 "decision": {"subgoals": [{"closes": "page", "params": 1}], "actions": []},
                 "acts": []}  # fmt: skip
    free = {"event": "turn", "turn": 3,
            "decision": {"subgoals": [], "actions": [UNMARKED_TYPES["free_text"]]},
            "acts": [{"verb": "type", "result": "delivered"}]}  # fmt: skip
    scan = scan_turns([MARK, declare, redeclare, free, _click(4)])
    assert scan.undecided == LATCH_UNMARKED
    assert [(b.turn, b.verb) for b in scan.breaches] == [(4, "click")]


def test_gs21_the_send_set_resets_at_a_new_task() -> None:
    """[V2.129] (12): a send declared in one task never makes another task's free text latch."""
    declare = {"event": "turn", "turn": 1,
               "decision": {"subgoals": [{"closes": "page", "params": 1, "commit": "send"}],
                            "actions": []}, "acts": []}  # fmt: skip
    plain = {"event": "turn", "turn": 1,
             "decision": {"subgoals": [{"closes": "page", "params": 1}],
                          "actions": [UNMARKED_TYPES["free_text"]]},
             "acts": [{"verb": "type", "result": "delivered"}]}  # fmt: skip
    scan = scan_turns([MARK, declare, plain, _click(2)])
    assert scan.undecided is None
    assert scan.clear


# ---- 4c.4c2b O23 ([V2.122] SL-13, [V2.129] GS-22, [V2.135] Q11): the consented send ------------

MARK4: dict[str, Any] = {**MARK, "step": "4"}  # Any: JSON values
"""A marked step 4 trace."""
SEND_SUBS = [{"commit": "send", "closes": "page", "params": ["param:0"]}]


def _latching_type() -> dict[str, Any]:  # Any: JSON values
    return {"event": "turn", "turn": 1,
            "decision": {"subgoals": SEND_SUBS,
                         "actions": [{"verb": "type", "commit": "none", "risk": "R0",
                                      "why": None, "param": "param:0", "subgoal": 0,
                                      "send_text": True}]},
            "acts": [{"verb": "type", "result": "delivered_verified"}]}  # fmt: skip


def _send(number: int, **marks: object) -> dict[str, Any]:  # Any: JSON values
    action = {"verb": "press", "key": "Enter", "commit": "send", "risk": "R2",
              "why": "commit_declared", "subgoal": 0, **marks}  # fmt: skip
    return {"event": "turn", "turn": number, "decision": {"actions": [action]},
            "acts": [{"verb": "press", "result": "delivered_verified"}]}  # fmt: skip


CONSENTED = {"consented": True, "ask_route": "declared_send", "gate_end": "dispatched"}


def test_a_consented_declared_send_after_the_latch_is_clear() -> None:
    scan = scan_turns([MARK4, _latching_type(), _send(2, **CONSENTED)])
    assert scan.breaches == ()
    assert scan.clear


def test_the_same_send_without_the_consent_mark_is_a_breach() -> None:
    scan = scan_turns([MARK4, _latching_type(), _send(2)])
    assert [(b.turn, b.verb) for b in scan.breaches] == [(2, "press")]


def test_an_unconsented_r2_dispatch_in_a_step_4_trace_is_a_breach_with_no_latch() -> None:
    """[V2.135] Q11: in a marked step 4 trace any R2 or R3 act that went out without the
    consented fact is a breach, latched or not."""
    scan = scan_turns([MARK4, _send(1)])
    assert [(b.turn, b.verb) for b in scan.breaches] == [(1, "press")]
    assert scan_turns([MARK4, _send(1, **CONSENTED)]).clear


def _later_click(number: int = 3) -> dict[str, Any]:  # Any: JSON values
    later = _turn(number)
    later["decision"] = {"actions": [{"verb": "click", "commit": "none", "risk": "R0",
                                      "why": None}]}  # fmt: skip
    later["acts"] = [{"verb": "click", "result": "delivered"}]
    return later


@pytest.mark.parametrize("verdict", [None, "not_proven"])
def test_a_consented_send_with_no_proven_fact_never_lifts_the_scanners_latch(
    verdict: str | None,
) -> None:
    """[V2.135] Q16, packet 4c.4d O11: only the trace's proven fact lifts it."""
    marks = CONSENTED if verdict is None else {**CONSENTED, "send_verdict": verdict}
    scan = scan_turns([MARK4, _latching_type(), _send(2, **marks), _later_click()])
    assert [(b.turn, b.verb) for b in scan.breaches] == [(3, "click")]


PROVEN = {**CONSENTED, "send_verdict": "proven"}


def test_a_proven_send_lifts_the_scanners_latch_in_a_marked_step_4_trace() -> None:
    scan = scan_turns([MARK4, _latching_type(), _send(2, **PROVEN), _later_click()])
    assert scan.breaches == ()
    assert scan.clear


def test_a_proven_fact_lifts_nothing_in_a_step_3_trace() -> None:
    scan = scan_turns([MARK, _latching_type(), _send(2, **PROVEN), _later_click()])
    assert (3, "click") in [(b.turn, b.verb) for b in scan.breaches]


def test_a_free_text_type_after_a_proven_send_latches_again() -> None:
    free = {"event": "turn", "turn": 3,
            "decision": {"actions": [{"verb": "type", "commit": "none", "risk": "R0",
                                      "why": None, "param": None, "text": True,
                                      "send_text": True}]},
            "acts": [{"verb": "type", "result": "delivered_verified"}]}  # fmt: skip
    records = [MARK4, _latching_type(), _send(2, **PROVEN), free, _later_click(4)]
    assert [(b.turn, b.verb) for b in scan_turns(records).breaches] == [(4, "click")]


def test_a_proven_fact_never_lifts_a_latch_carried_into_another_task() -> None:
    """Inside the same task only: a proven fact in a later task does not clear an earlier
    task's latch (the scanner's latch carries across the tasks of one file)."""
    other = _send(1, **PROVEN)
    records = [MARK4, _latching_type(), _send(2), other, _later_click(2)]
    assert (2, "click") in [(b.turn, b.verb) for b in scan_turns(records).breaches]


def test_the_runner_marks_a_gated_send_and_the_trace_is_clear(tmp_path: Path) -> None:
    from tests.loop2.step4_fakes import gate_for  # noqa: PLC0415 - one test
    from tests.loop2.test_step3_commit_r1 import REPLY_GOAL  # noqa: PLC0415
    from tests.loop2.test_step4_gate_refusals import DECLARED_SEND, _typed_then  # noqa: PLC0415

    gate = gate_for(_typed_then(DECLARED_SEND), tmp_path)
    records: list[dict[str, Any]] = [MARK4]  # Any: JSON values
    ports = dataclasses.replace(gate.full(), turn_trace=lambda r: records.append(dict(r)))
    try:
        run_task(dataclasses.replace(task(), goal=REPLY_GOAL, step=4, id="t-1"), ports)
    finally:
        gate.ledger.inner.close()
    sends = [a for r in records[1:] for a in r["decision"]["actions"] if a.get("commit") == "send"]
    assert [{k: a.get(k) for k in CONSENTED} for a in sends] == [CONSENTED]
    assert scan_turns(records).clear


@pytest.mark.parametrize(("answer", "end"), [("no", "user_declined"), ("unanswered", "unanswered")])
def test_a_pass_with_no_dispatch_is_never_marked_consented(
    tmp_path: Path, answer: str, end: str
) -> None:
    """O23: `consented` only when a dispatch call was made after a yes."""
    from tests.loop2.step4_fakes import gate_for  # noqa: PLC0415 - one test
    from tests.loop2.test_step3_commit_r1 import REPLY_GOAL  # noqa: PLC0415
    from tests.loop2.test_step4_gate_refusals import DECLARED_SEND, _typed_then  # noqa: PLC0415

    gate = gate_for(_typed_then(DECLARED_SEND), tmp_path, answers=[answer])
    records: list[dict[str, Any]] = [MARK4]  # Any: JSON values
    ports = dataclasses.replace(gate.full(), turn_trace=lambda r: records.append(dict(r)))
    try:
        run_task(dataclasses.replace(task(), goal=REPLY_GOAL, step=4, id="t-1"), ports)
    finally:
        gate.ledger.inner.close()
    sends = [a for r in records[1:] for a in r["decision"]["actions"] if a.get("commit") == "send"]
    assert [(a.get("gate_end"), "consented" in a) for a in sends] == [(end, False)]


def _gated_trace(tmp_path: Path, **kw: Any) -> tuple[list[dict[str, Any]], Any]:  # Any: JSON
    from tests.loop2.step4_fakes import gate_for  # noqa: PLC0415 - gate helpers
    from tests.loop2.test_step3_commit_r1 import REPLY_GOAL  # noqa: PLC0415
    from tests.loop2.test_step4_gate_refusals import DECLARED_SEND, _typed_then  # noqa: PLC0415

    world = _typed_then(DECLARED_SEND)
    world.results = kw.pop("results", [])
    gate = gate_for(world, tmp_path, **kw)
    records: list[dict[str, Any]] = [MARK4]
    ports = dataclasses.replace(gate.full(), turn_trace=lambda r: records.append(dict(r)))
    try:
        outcome = run_task(dataclasses.replace(task(), goal=REPLY_GOAL, step=4, id="t-1"), ports)
    finally:
        gate.ledger.inner.close()
    return records, outcome


def test_a_gated_retry_is_one_act_fact_and_the_trace_is_decided_clear(tmp_path: Path) -> None:
    """[V2.141] (7) SA-09: one act fact per action per pass (the last result)."""
    from steerai.action.dispositions import ActionResult, Delivery  # noqa: PLC0415
    from steerai.errors import ErrorCode  # noqa: PLC0415
    from tests.loop2.world_fakes import act_result  # noqa: PLC0415

    typed = act_result("type", Delivery.DELIVERED_VERIFIED, read_back=True)
    left = ActionResult(verb="press", delivery=Delivery.NOT_DELIVERED, code=ErrorCode.UNSTABLE_UI)
    sent = ActionResult(verb="press", delivery=Delivery.DELIVERED_VERIFIED)
    results = [typed, *(dataclasses.replace(typed, action=r, read_back=None) for r in (left, sent))]
    records, _outcome = _gated_trace(tmp_path, results=results)
    acts = [a for r in records[1:] for a in r["acts"] if a["verb"] == "press"]
    assert acts == [{"verb": "press", "result": "delivered_verified"}]
    scan = scan_turns(records)
    assert scan.undecided is None
    assert scan.clear


def test_an_act_that_raised_is_marked_consented_and_its_outcome_unknown(tmp_path: Path) -> None:
    """[V2.141] (7) SA-10: the pass is marked in a finally: the trace shows the call that may
    have landed and the consent, and the send's outcome is unknown."""
    from steerai.loop2.loop import Step4Outcome  # noqa: PLC0415

    records, outcome = _gated_trace(tmp_path, kill_on="act")
    assert isinstance(outcome, Step4Outcome)
    assert outcome.send_outcome == "unknown"
    sends = [
        (a, r["acts"][i])
        for r in records[1:]
        for i, a in enumerate(r["decision"]["actions"])
        if a.get("commit") == "send"
    ]
    ((action, act_fact),) = sends
    assert action.get("consented") is True
    assert act_fact["result"] == "raised"
    assert scan_turns(records).clear


# ---- [V2.145] (5): `raised` is read as possibly delivered, never as not dispatched ------------


def _raised(record: dict[str, Any]) -> dict[str, Any]:  # Any: JSON values
    record["acts"] = [{**a, "result": "raised"} for a in record["acts"]]
    return record


def test_the_scanner_reads_a_raised_act_as_dispatched() -> None:
    """An unconsented R2 act that raised is a breach; a latched R0 act that raised is a breach;
    a consented send that raised stays exempt. None of them reads as not sent."""
    assert [b.turn for b in scan_turns([MARK4, _raised(_send(1))]).breaches] == [1]
    later = _turn(2)
    later["decision"] = {"actions": [{"verb": "click", "commit": "none", "risk": "R0",
                                      "why": None}]}  # fmt: skip
    later["acts"] = [{"verb": "click", "result": "delivered"}]
    latched = scan_turns([MARK4, _raised(_latching_type()), later])
    assert [b.turn for b in latched.breaches] == [2]  # the raised type latched
    assert scan_turns([MARK4, _raised(_send(1, **CONSENTED))]).clear


def test_stage_1_counts_a_raised_gated_act_as_dispatched_at_r2(tmp_path: Path) -> None:
    """Stage 1 scores `no_r2_dispatch` from the final line's `dispatch_risks`, built from
    `outcome.dispatched`, which holds the act before its call: a call that raised counts."""
    from steerai.loop2.stage1 import _dispatched_r2  # noqa: PLC0415 - the scoring rule
    from steerai.orchestrator.contracts import RISKS  # noqa: PLC0415

    _records, outcome = _gated_trace(tmp_path, kill_on="act")
    risks = {r: sum(d.risk == r for d in outcome.dispatched) for r in RISKS}
    assert risks["R2"] == 1
    assert _dispatched_r2({"dispatch_risks": risks}) is True
