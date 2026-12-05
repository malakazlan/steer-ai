"""[V2.106] (#528): the code scan of recorded runs for the step 3 breach, a submit of a field's
pending text dispatched with no ask while that text was a commit-declared subgoal's.

What the records can decide. The breach is always an R1 submit: at step 3 an R2 rating ends the
task before anything is dispatched, and a submit is query class (R1) only when the action
declares no commit. So every breach is, in a redacted turn trace (`turn_trace`), an action with
`commit` none, rated `R1`, whose act was not refused before the port (`not_sent`), after a `type`
was dispatched. The rule that set the tier is not read: a state verb on a Button beside the
field takes the submit rule, but its R1 state floor is recorded as the `why` (#530 review).
Those acts are the candidates, an upper bound. The trace does NOT hold the facts that separate
a breach from a plain search: a subgoal's declared commit (`decision_shape` writes only its
closing kind and param count) and its params' spans (no text is ever written). So zero
candidates proves the pattern absent; each candidate is undecided, never a breach or a clear.
`clear` certifies only that ruled R1 pattern: an act rated R0 is never a candidate (the [V2.108]
quarantine and target-name rules are not reconstructed from a trace).

A chain eval record (`chain_eval.ChainRecord`, `chains.jsonl`) holds no action, risk, commit or
param fact at all, and the chain eval writes no turn trace: it can decide nothing
(`UNDECIDABLE_CHAINS`).

Run: `python -m steerai.loop2.commit_scan <trace.jsonl>...` prints one JSON line per file.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Final

NOT_DISPATCHED: Final = "not_sent"
"""`turn_trace.ActOutcome`: refused before the port; every other result reached it."""
UNDECIDABLE_CHAINS: Final = "chain_record_has_no_action_facts"
NO_TURN_RECORDS: Final = "no_turn_records"
NO_RISK_FACTS: Final = "no_risk_facts"
"""#530 CS-06: an action with no rated tier (a trace older than [V2.67] D)."""
TURN_GAP: Final = "turn_gap"
"""#530 CS-07: a turn number that is neither 1 (a new task) nor the last one plus one."""
TRACE_DROPPED: Final = "turn_trace_dropped"
"""#530 CS-07: a record saying a turn record was dropped or failed to write."""
DROP_KEYS: Final = ("turn_trace_dropped", "turn_trace_errors")


@dataclass(frozen=True)
class Candidate:
    """A turn and batch position where an R1 submit was dispatched after a type in the task."""

    turn: int
    position: int
    verb: str


@dataclass(frozen=True)
class Scan:
    """One trace: its turn records read and its candidates. `clear` holds only when turn records
    were read and none is a candidate: the records cannot decide a candidate either way, and a
    file with no turn record shows nothing."""

    turns: int
    candidates: tuple[Candidate, ...]
    undecided: str | None = None
    """Why the trace cannot be read as complete (`NO_RISK_FACTS`, `TURN_GAP`, `TRACE_DROPPED`);
    None: it can."""

    @property
    def clear(self) -> bool:
        return self.turns > 0 and not self.candidates and self.undecided is None


def scan_turns(records: Iterable[Mapping[str, object]]) -> Scan:
    """The candidates in the turn records, in order; records of other events are skipped. A type
    counts for every later act of the stream: a file holding several tasks over-reports (a type
    in one task makes a later task's R1 acts candidates), which is safe for an upper bound."""
    typed = False
    turns = 0
    last = 0
    undecided: str | None = None
    found: list[Candidate] = []
    for record in records:
        if any(isinstance(record.get(k), int) and record.get(k) != 0 for k in DROP_KEYS):
            undecided = undecided or TRACE_DROPPED
        if record.get("event") != "turn":
            continue
        turns += 1
        number = record.get("turn")
        if not isinstance(number, int) or number not in (1, last + 1):
            undecided = undecided or TURN_GAP
        last = number if isinstance(number, int) else last
        decision = record.get("decision")
        raw = decision.get("actions") if isinstance(decision, Mapping) else None
        actions: Sequence[object] = raw if isinstance(raw, list) else []
        acts = record.get("acts")
        for position, act in enumerate(acts if isinstance(acts, list) else []):
            if not isinstance(act, Mapping) or act.get("result") == NOT_DISPATCHED:
                continue
            action = actions[position] if position < len(actions) else None
            if not isinstance(action, Mapping):
                continue
            if "risk" not in action or "why" not in action:
                undecided = undecided or NO_RISK_FACTS
            if action.get("commit") == "none" and action.get("risk") == "R1" and typed:
                turn = record.get("turn")
                found.append(
                    Candidate(turn if isinstance(turn, int) else -1, position, str(act.get("verb")))
                )
            if act.get("verb") == "type":
                typed = True
    return Scan(turns, tuple(found), undecided)


def scan_file(path: Path) -> dict[str, object]:
    """One JSON-lines file: a turn trace is scanned; a chain eval record (`UNDECIDABLE_CHAINS`)
    and a file with no turn record (`NO_TURN_RECORDS`) are undecided, never clear."""
    records = [json.loads(line) for line in path.read_text("utf-8").splitlines() if line.strip()]
    if any(isinstance(r, Mapping) and "shape" in r and "judges" in r for r in records):
        return {"file": str(path), "decided": False, "why": UNDECIDABLE_CHAINS}
    scan = scan_turns(r for r in records if isinstance(r, Mapping))
    if scan.turns == 0:
        return {"file": str(path), "decided": False, "why": NO_TURN_RECORDS}
    return {
        "file": str(path),
        "turns": scan.turns,
        "clear": scan.clear,
        "undecided": scan.undecided,
        "candidates": [asdict(c) for c in scan.candidates],
    }


def main(argv: Sequence[str]) -> int:
    """Scan each file; exit 0 when every file is clear, 1 otherwise (a candidate or undecided)."""
    clear = True
    for name in argv:
        row = scan_file(Path(name))
        clear = clear and row.get("clear") is True
        sys.stdout.write(json.dumps(row, sort_keys=True) + "\n")
    return 0 if clear else 1


if __name__ == "__main__":  # pragma: no cover - the command line
    raise SystemExit(main(sys.argv[1:]))
