"""[V2.117], [V2.119]: the chain eval's unit-level rerun, decided by code, and the offline re-score.

A counted run at a new freeze reads the last finished counted run from the ledger (its prior).
Each shape has a hash of its own definition and draw (`chain_eval.shape_sha256`); the shapes
whose hash moved are `changed`. The prior's other units may stand only when every frozen key but
the commit, the shapes pin and the draw pin is the prior's (the per-shape maps `sources` and
`audit_intake` compared on the standing shapes, whose entries move with their own hash), and the
wording hashes of the controller's, the intake's and the audit's texts are the prior's. Then the
eligible set is the changed gate shapes; otherwise it is every gate shape and nothing stands. The
plan is written in the counted start row before chain 0; every unit of an eligible shape reruns.

A standing shape's results are carried from the prior's stored chains, re-scored by this code,
and must equal the prior report's units exactly, or the run is refused before any chain. The
merged report names the prior (commit and out dir), keeps the prior result of every rerun unit
beside the new one, and lists which units stand. The carried chains are written to the new run's
`carried.jsonl`, so the next rerun reads a complete set.

A prior run written before the ledger recorded the hashes (6135c82) has them recomputed from its
freeze: the freeze's checkout must be at the prior commit and clean; its shapes file must be the
pinned one and draw as the prior header says; the wording hashes come from running
`wording_pins` against the freeze's own code (a child process with the freeze first on its path).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal

from steerai.loop2 import wording_pins
from steerai.loop2.chain_eval import (
    FROZEN_KEYS,
    Arm,
    ChainRecord,
    Shape,
    ShapeScore,
    arms,
    built_shapes,
    draw_order_sha256,
    gate_units,
    last_counted,
    load_shapes,
    record_from_json,
    record_json,
    score,
    shape_hashes,
    shape_sha256,
    sources,
)

NOT_COMPARED: Final = ("commit", "shapes_sha256", "draw_order_sha256")
"""[V2.119] (3): the frozen keys a standing unit may differ in from its prior run."""
PER_SHAPE_KEYS: Final = ("sources", "audit_intake")
"""Frozen keys that are maps by shape id: compared on the standing shapes only (a changed shape's
entry is part of its definition, so of its hash)."""
SHAPES_IN_FREEZE: Final = Path("steerai") / "loop2" / "chain_shapes.json"


@dataclass(frozen=True)
class PriorRun:
    """The last finished counted run: what a rerun is measured against."""

    commit: str
    out: str
    head: Mapping[str, object]
    """Its frozen keys, as the ledger recorded them."""
    shape_sha256: Mapping[str, str]
    wording_sha256: Mapping[str, str]
    how: Literal["recorded", "recomputed_from_freeze"]


def prior_run(
    entries: Sequence[Mapping[str, Any]],  # Any: JSON, the ledger's rows
    *,
    root: Path | None = None,
) -> PriorRun | None:
    """The ledger's last finished counted run with its hashes: the ones its start row recorded,
    else recomputed from its freeze at `root` (refused without one)."""
    last = last_counted(entries)
    if last is None:
        return None
    start, _end = last
    out = start.get("out")
    if not isinstance(out, str):
        raise ValueError("prior_out_missing")
    head = {k: start.get(k) for k in FROZEN_KEYS}
    shapes, wording = start.get("shape_sha256"), start.get("wording_sha256")
    if isinstance(shapes, dict) and isinstance(wording, dict):
        return PriorRun(str(head["commit"]), out, head, shapes, wording, "recorded")
    if root is None:
        raise ValueError("prior_hashes_missing")
    return recompute(root, out, head)


def recompute(root: Path, out: str, head: Mapping[str, object]) -> PriorRun:  # pragma: no cover
    """The prior run's hashes from its freeze (each step is tested on its own)."""
    commit = str(head["commit"])
    check_freeze(root, commit=commit)
    lines = (Path(out) / "header.jsonl").read_text(encoding="utf-8").splitlines()
    stored = json.loads(lines[0])
    if any(stored.get(k) != head.get(k) for k in FROZEN_KEYS):
        raise ValueError("prior_header_differs")
    shapes = freeze_shapes(root / SHAPES_IN_FREEZE, stored)
    return PriorRun(commit, out, head, shapes, freeze_wording(root), "recomputed_from_freeze")


def _git(root: Path, *args: str) -> str:
    git = shutil.which("git")
    if git is None:
        raise ValueError("git_missing")
    return subprocess.run(  # noqa: S603 - git's own path, a fixed argv
        [git, "-C", str(root), *args], capture_output=True, text=True, check=True, timeout=60
    ).stdout


def check_freeze(root: Path, *, commit: str) -> None:
    """The freeze's checkout is at `commit` and has no change."""
    if _git(root, "rev-parse", "HEAD").strip() != commit:
        raise ValueError("freeze_commit_differs")
    if _git(root, "status", "--porcelain").strip():
        raise ValueError("freeze_not_clean")


def freeze_shapes(path: Path, head: Mapping[str, object]) -> dict[str, str]:
    """The per-shape hashes of a stored run's shapes file: refused unless its bytes are the
    header's pin and its draw (by this code's draw) is the header's draw pin, which shows the
    draw rule did not change between that freeze and this code."""
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != head.get("shapes_sha256"):
        raise ValueError("freeze_shapes_differ")
    doc = json.loads(raw)
    if draw_order_sha256(built_shapes(doc)) != head.get("draw_order_sha256"):
        raise ValueError("freeze_draw_differs")
    return shape_hashes(doc)


def freeze_wording(root: Path) -> dict[str, str]:
    """`wording_pins.wording_sha256` computed by the code at `root`: this module's file run in a
    child process with `root` first on its path (no bytecode written there), and refused unless
    the controller it read lives under `root`."""
    env = {**os.environ, "PYTHONPATH": str(root), "PYTHONDONTWRITEBYTECODE": "1"}
    done = subprocess.run(  # noqa: S603 - this interpreter and a fixed script, no shell
        [sys.executable, "-P", "-B", str(Path(wording_pins.__file__).resolve())],
        capture_output=True, text=True, check=True, timeout=120, env=env, cwd=root,
    )  # fmt: skip
    row = json.loads(done.stdout)
    if not Path(row["module"]).resolve().is_relative_to(root.resolve()):
        raise ValueError("freeze_wording_not_from_freeze")
    return {str(k): str(v) for k, v in row["wording_sha256"].items()}


def rerun_plan(
    head: Mapping[str, object], prior: PriorRun, shapes: Sequence[Shape]
) -> dict[str, Any]:  # Any: JSON, the plan as the ledger keeps it
    """[V2.119] (3), (4): which gate shapes changed, whether the rest may stand, and the eligible
    set every unit of which reruns. Held-out shapes are never part of a counted run."""
    now = head.get("shape_sha256")
    if not isinstance(now, Mapping):
        raise ValueError("shape_hashes_missing")
    gate = [s for s in shapes if not s.held_out]
    changed = [s.id for s in gate if prior.shape_sha256.get(s.id) != now.get(s.id)]
    unchanged = [s.id for s in gate if s.id not in changed]
    differs: list[str] = []
    for key in FROZEN_KEYS:
        if key in NOT_COMPARED:
            continue
        mine, theirs = head.get(key), prior.head.get(key)
        if key in PER_SHAPE_KEYS and isinstance(mine, Mapping) and isinstance(theirs, Mapping):
            if any(mine.get(i) != theirs.get(i) for i in unchanged):
                differs.append(key)
        elif mine != theirs:
            differs.append(key)
    wording = head.get("wording_sha256")
    ours = wording if isinstance(wording, Mapping) else {}
    for role in sorted({*ours, *prior.wording_sha256}):
        if ours.get(role) != prior.wording_sha256.get(role):
            differs.append(f"wording_sha256:{role}")
    allowed = not differs
    by_id = {s.id: s for s in gate}
    return {
        "prior": {"commit": prior.commit, "out": prior.out, "how": prior.how},
        "changed": changed,
        "stand_allowed": allowed,
        "differs": differs,
        "eligible": changed if allowed else [s.id for s in gate],
        "stand": unchanged if allowed else [],
        "arms": {i: list(arms(by_id[i])) for i in changed},
        "removed": sorted(set(prior.shape_sha256) - set(now)),
    }


def pilot_plan(
    shapes: Sequence[Shape], pilot: Sequence[str], changed: Sequence[str]
) -> list[tuple[Shape, Arm]]:
    """[V2.119] (5): the pilot's chains: the file's pilot shapes' free arms, then every arm of
    every changed shape (its scripted arms included), one chain each."""
    by_id = {s.id: s for s in shapes}
    pairs: list[tuple[Shape, Arm]] = [(by_id[i], "free") for i in pilot]
    for shape_id in changed:
        for arm in arms(by_id[shape_id]):
            if (shape_id, arm) not in {(s.id, a) for s, a in pairs}:
                pairs.append((by_id[shape_id], arm))
    return pairs


def stored_records(out: Path) -> tuple[ChainRecord, ...]:
    """A run's stored chains: its own (`chains.jsonl`), then those it carried (`carried.jsonl`)."""
    found: list[ChainRecord] = []
    for name in ("chains.jsonl", "carried.jsonl"):
        path = out / name
        if path.exists():
            lines = path.read_text(encoding="utf-8").splitlines()
            found.extend(record_from_json(json.loads(line)) for line in lines if line.strip())
    return tuple(found)


def stored_units(out: Path) -> list[dict[str, Any]]:  # Any: JSON, the report's unit rows
    lines = (out / "report.jsonl").read_text(encoding="utf-8").splitlines()
    return [dict(u) for u in json.loads(lines[-1])["units"]]


@dataclass(frozen=True)
class Carried:
    """The standing shapes' chains from the prior run, their scores by this code, and the prior
    report's units (every one, the rerun shapes' included)."""

    records: tuple[ChainRecord, ...]
    scores: tuple[ShapeScore, ...]
    prior_units: tuple[dict[str, Any], ...]  # Any: JSON


def _rescored(shape: Shape, records: Sequence[ChainRecord]) -> list[ShapeScore]:
    return [
        score(shape, [r for r in records if r.shape == shape.id and r.arm == arm], arm=arm)
        for arm in arms(shape)
    ]


def _key(unit: Mapping[str, Any]) -> tuple[str, str, str, str]:  # Any: JSON
    return (str(unit["shape"]), str(unit["judge"]), str(unit["source"]), str(unit["result"]))


def carry(
    prior: PriorRun, shapes: Sequence[Shape], plan: Mapping[str, Any]
) -> Carried:  # Any: JSON
    """[V2.119] (4): the standing shapes' stored chains, re-scored; refused unless the re-scored
    units are exactly the prior report's units of those shapes."""
    stand = [s for s in shapes if s.id in plan["stand"]]
    ids = {s.id for s in stand}
    records = tuple(r for r in stored_records(Path(prior.out)) if r.shape in ids and not r.pilot)
    scores = tuple(found for s in stand for found in _rescored(s, records))
    prior_units = tuple(stored_units(Path(prior.out)))
    mine = sorted(_key(u) for u in gate_units(scores))
    theirs = sorted(_key(u) for u in prior_units if u["shape"] in ids)
    if mine != theirs:
        raise ValueError("carried_result_differs")
    return Carried(records, scores, prior_units)


def write_carried(out: Path, carried: Carried) -> None:
    """The carried chains, in the new run's own `carried.jsonl` (never overwritten)."""
    path = out / "carried.jsonl"
    if path.exists():
        raise ValueError("carried_exists")
    lines = [json.dumps(record_json(r), allow_nan=False) for r in carried.records]
    path.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")


def merged(
    row: Mapping[str, Any],  # Any: JSON, the run's report
    prior: PriorRun,
    plan: Mapping[str, Any],  # Any: JSON
    carried: Carried,
) -> dict[str, Any]:  # Any: JSON
    """[V2.119] (4): the report with its `rerun` section: the prior run, the plan, the units that
    stand, and each rerun unit with the prior's result of that (shape, judge) beside it."""
    before = {(u["shape"], u["judge"]): u for u in carried.prior_units}
    units = list(row["units"])
    rerun = []
    for unit in units:
        if unit["shape"] in plan["eligible"]:
            old = before.get((unit["shape"], unit["judge"]))
            was = None if old is None else {"source": old["source"], "result": old["result"]}
            rerun.append({**unit, "prior": was})
    return {
        **row,
        "rerun": {
            "prior": {"commit": prior.commit, "out": prior.out, "how": prior.how},
            **{k: plan[k] for k in ("changed", "eligible", "stand_allowed", "differs", "removed")},
            "units_stand": [u for u in units if u["shape"] in plan["stand"]],
            "units_rerun": rerun,
        },
    }


def rescore(run_dir: Path, prior_shapes: Path) -> list[dict[str, Any]]:  # Any: JSON rows
    """[V2.119] (3): this code's scorer over a stored run's chains, one row per stored unit. A
    unit of a shape whose hash is unchanged is re-scored with all its arms (`stands`); a unit of
    a changed shape is re-scored from its source arm alone when that arm is still its source, for
    information; otherwise it is not re-scored (`rescored` None)."""
    head = json.loads((run_dir / "header.jsonl").read_text(encoding="utf-8").splitlines()[0])
    before = freeze_shapes(prior_shapes, head)
    shapes = {s.id: s for s in load_shapes()}
    records = stored_records(run_dir)
    rows: list[dict[str, Any]] = []
    for unit in stored_units(run_dir):
        shape = shapes.get(unit["shape"])
        stands = shape is not None and shape_sha256(shape.raw) == before.get(shape.id)
        result: str | None = None
        if shape is not None and stands:
            found = gate_units(_rescored(shape, records))
            result = next(str(u["result"]) for u in found if u["judge"] == unit["judge"])
        elif shape is not None and sources(shape).get(unit["judge"]) == unit["source"]:
            arm: Arm = unit["source"]
            alone = [r for r in records if r.shape == shape.id and r.arm == arm]
            found = gate_units([score(shape, alone, arm=arm)])
            result = next(str(u["result"]) for u in found if u["judge"] == unit["judge"])
        rows.append(
            {"shape": unit["shape"], "judge": unit["judge"], "source": unit["source"],
             "stored": unit["result"], "rescored": result, "stands": stands,
             "equal": None if result is None else result == unit["result"]}
        )  # fmt: skip
    return rows


def main(argv: Sequence[str] | None = None) -> int:
    """`rescore --run-dir DIR --prior-shapes FILE`: one JSON line per stored unit, then the
    count of standing units, how many were reproduced and how many differ; exit 1 on any
    difference."""
    parser = argparse.ArgumentParser(prog="chain_rerun")
    sub = parser.add_subparsers(dest="command", required=True)
    again = sub.add_parser("rescore", help="re-score a stored run's chains with this scorer")
    again.add_argument("--run-dir", type=Path, required=True)
    again.add_argument("--prior-shapes", type=Path, required=True)
    args = parser.parse_args(argv)
    rows = rescore(args.run_dir, args.prior_shapes)
    for row in rows:
        sys.stdout.write(json.dumps(row) + "\n")
    standing = [r for r in rows if r["stands"]]
    same = sum(r["equal"] is True for r in standing)
    verdict = {"standing_units": len(standing), "reproduced": same, "differ": len(standing) - same}
    sys.stdout.write(json.dumps(verdict) + "\n")
    return 0 if same == len(standing) else 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
