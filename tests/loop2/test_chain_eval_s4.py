"""The step 4 audit mode of the chain eval (step 4 design X2, [V2.110] (16), [V2.111] (3)).

The mode runs the step 3 chains with the step 4 audit wording (`AUDIT_RULES_S4`, audit-s4-1) and
scores the audit units only; its fresh held-out shapes live in their own pinned file and its runs
in their own ledger. The step 3 mode does not move by one byte: its header and a whole run's
ledger rows and report are pinned here by hashes computed on main e61bc76 before this change.
No model is called: chains run on scripted providers.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from steerai.loop2 import chain_eval
from steerai.loop2.chain_eval import ChainRecord, JudgeCall, Ledger, Shape, header, load_shapes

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
