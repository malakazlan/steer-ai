"""[V2.106]: the scan of recorded turn traces for an R1 submit after a type (the only shape the
#528 breach can take in a record), on traces the runner itself writes."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest

from steerai.loop2.commit_scan import (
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
