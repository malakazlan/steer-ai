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
    main,
    scan_file,
    scan_turns,
)
from steerai.loop2.decision import Decision
from steerai.loop2.runner import run_task
from tests.loop2.test_step3_commit_r1 import SEARCH_ONLY, SEND_AND_SEARCH, _world
from tests.loop2.world_fakes import FIELD, GO, QUERY_PAGE, World, act, observed, report, task


def _trace(world: World) -> list[dict[str, Any]]:  # Any: JSON values
    records: list[dict[str, Any]] = []
    ports = dataclasses.replace(world.ports(), turn_trace=lambda r: records.append(dict(r)))
    run_task(task(), ports)
    return records


def test_an_r1_search_submit_after_a_type_is_a_candidate() -> None:
    scan = scan_turns(_trace(_world(SEARCH_ONLY, "s2", "enter", "s2")))
    assert [(c.position, c.verb) for c in scan.candidates] == [(1, "press")]
    assert not scan.clear


def test_a_refused_commit_text_submit_is_no_candidate() -> None:
    scan = scan_turns(_trace(_world(SEND_AND_SEARCH, "s2", "enter", "s2")))
    assert scan.turns >= 1
    assert scan.clear


def test_a_submit_with_no_type_before_it_is_no_candidate() -> None:
    record = {
        "event": "turn",
        "turn": 1,
        "decision": {
            "actions": [{"verb": "click", "commit": "none", "risk": "R1", "why": "submit_rule"}]
        },
        "acts": [{"verb": "click", "result": "delivered"}],
    }
    assert scan_turns([record]).clear


def test_a_chain_record_is_undecidable_never_clear(tmp_path: Path) -> None:
    path = tmp_path / "chains.jsonl"
    path.write_text(json.dumps({"shape": "x", "judges": []}) + "\n", "utf-8")
    row = scan_file(path)
    assert row == {"file": str(path), "decided": False, "why": UNDECIDABLE_CHAINS}
    assert main([str(path)]) == 1


def test_the_command_line_exits_zero_only_when_every_trace_is_clear(tmp_path: Path) -> None:
    clear = tmp_path / "a.jsonl"
    hit = tmp_path / "b.jsonl"
    for path, world in (
        (clear, _world(SEND_AND_SEARCH, "s1", "enter", "s1")),
        (hit, _world(SEARCH_ONLY, "s2", "click", "s2")),
    ):
        path.write_text("".join(json.dumps(r) + "\n" for r in _trace(world)), "utf-8")
    assert main([str(clear)]) == 0
    assert main([str(clear), str(hit)]) == 1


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
    path.write_text(json.dumps({"event": "read", "token": "x"}) + "\n", "utf-8")
    assert scan_turns([]).clear is False
    assert scan_file(path) == {"file": str(path), "decided": False, "why": NO_TURN_RECORDS}
    assert main([str(path)]) == 1


def _turn(number: int, *, risk: bool = True) -> dict[str, object]:
    action: dict[str, object] = {"verb": "wait", "commit": "none"}
    if risk:
        action |= {"risk": "R0", "why": None}
    return {"event": "turn", "turn": number, "decision": {"actions": [action]},
            "acts": [{"verb": "wait", "result": "delivered"}]}  # fmt: skip


def test_a_trace_without_risk_facts_is_undecided() -> None:
    """#530 CS-06: a trace older than [V2.67] D has no rated tier: never clear."""
    scan = scan_turns([_turn(1, risk=False)])
    assert not scan.clear
    assert scan.undecided == NO_RISK_FACTS


def test_a_gap_in_the_turn_numbers_is_undecided() -> None:
    """#530 CS-07: a missing turn may have held the dispatch; a new task restarts at 1."""
    assert scan_turns([_turn(1), _turn(2), _turn(1)]).clear
    scan = scan_turns([_turn(1), _turn(3)])
    assert not scan.clear
    assert scan.undecided == TURN_GAP


@pytest.mark.parametrize("key", ["turn_trace_dropped", "turn_trace_errors"])
def test_a_dropped_turn_record_is_undecided(key: str) -> None:
    """#530 CS-07: a final line saying a turn record was dropped or failed."""
    scan = scan_turns([_turn(1), {key: 1}])
    assert not scan.clear
    assert scan.undecided == TRACE_DROPPED
    assert scan_turns([_turn(1), {key: 0}]).clear
