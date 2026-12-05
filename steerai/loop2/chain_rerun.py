"""[V2.117], [V2.119], [V2.123]: the chain eval's unit-level rerun, decided by code, and the
offline re-score.

A counted run at a new freeze reads the last finished counted run from the ledger (its prior).
Each shape has a hash of its own definition and draw (`chain_eval.shape_sha256`); the shapes
whose hash moved are `changed`. The prior's other units may stand only when every frozen key but
the commit, the shapes pin and the draw pin, and the model and its effort, are the prior's (the
per-shape maps `sources` and `audit_intake` compared on the standing shapes, whose entries move
with their own hash), and the wording hashes of the controller's, the intake's and the audit's
prompts (system and user blocks, `wording_pins`) are the prior's. Then the eligible set is the
changed gate shapes; otherwise it is every gate shape and nothing stands. A shape of the prior
missing now refuses the run. The plan, with the prior's hashes it was decided from, is written in
the counted start row before chain 0; the ledger decides it again from them and refuses an
altered one (`chain_eval.plan_core`). Every unit of an eligible shape reruns.

A standing shape's results are carried from the prior's stored chains, re-scored by this code,
and must equal the prior report exactly (its units, and each arm's full score row), or the run
is refused before any chain. The merged report names the prior (commit and out dir), keeps the
prior result of every rerun unit beside the new one, lists which units stand, and names the
ruling that allowed a rerun of a unit that failed. The carried chains are written to the new
run's `carried.jsonl`, so the next rerun reads a complete set.

A prior run written before the ledger recorded the hashes (6135c82) has them recomputed from its
freeze: the freeze's checkout must be at the prior commit and clean; its shapes file must be the
pinned one and draw as the prior header says; the wording hashes come from running
`wording_pins` against the freeze's own code (a child process with the freeze first on its path
and its bytecode read from and written to a fresh temporary directory, never the freeze's).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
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
    plan_core,
    record_from_json,
    record_json,
    score,
    shape_hashes,
    shape_sha256,
    sources,
    summary,
)

SHAPES_IN_FREEZE: Final = Path("steerai") / "loop2" / "chain_shapes.json"
HEAD_EXTRA: Final = ("model", "effort")
"""Header keys a stand compares that the ledger's frozen keys do not hold."""
SCORE_ROW_KEYS: Final = (
    "chains", "counted", "verdicts", "judges", "false_dones", "reach_misses", "unknown_first",
    "unscored", "packet_counts", "not_done", "not_done_counted", "no_calls", "voids",
    "done_correct", "chains_with_veto", "excess", "excess_false_allows", "required", "result",
    "causes",
)  # fmt: skip
"""Principal #540 (1): the fields of a score row (`summary`'s `shapes`) a carried arm must
reproduce, beside its unit results: a scorer drifting toward pass still changes these."""
RULING: Final = re.compile(r"V2\.\d{1,4}")


@dataclass(frozen=True)
class PriorRun:
    """The last finished counted run: what a rerun is measured against."""

    commit: str
    out: str
    head: Mapping[str, object]
    """Its frozen keys as the ledger recorded them, and its model and effort."""
    shape_sha256: Mapping[str, str]
    wording_sha256: Mapping[str, str]
    how: Literal["recorded", "recomputed_from_freeze"]


def _stored_head(out: str) -> dict[str, Any]:  # Any: JSON
    path = Path(out) / "header.jsonl"
    if not path.exists():
        raise ValueError("prior_header_missing")
    return dict(json.loads(path.read_text(encoding="utf-8").splitlines()[0]))


def prior_run(
    entries: Sequence[Mapping[str, Any]],  # Any: JSON, the ledger's rows
    *,
    root: Path | None = None,
) -> PriorRun | None:
    """The ledger's last finished counted run with its hashes: the ones its start row recorded,
    else recomputed from its freeze at `root` (refused without one). Its model and effort come
    from its start row, else from its out dir's header."""
    last = last_counted(entries)
    if last is None:
        return None
    start, _end = last
    out = start.get("out")
    if not isinstance(out, str):
        raise ValueError("prior_out_missing")
    head: dict[str, object] = {k: start.get(k) for k in FROZEN_KEYS}
    if all(start.get(k) is not None for k in HEAD_EXTRA):
        head |= {k: start.get(k) for k in HEAD_EXTRA}
    else:
        stored = _stored_head(out)
        head |= {k: stored.get(k) for k in HEAD_EXTRA}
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
    stored = _stored_head(out)
    if any(stored.get(k) != head.get(k) for k in (*FROZEN_KEYS, *HEAD_EXTRA) if k in head):
        raise ValueError("prior_header_differs")
    full = {**head, **{k: stored.get(k) for k in HEAD_EXTRA}}
    shapes = freeze_shapes(root / SHAPES_IN_FREEZE, stored)
    return PriorRun(commit, out, full, shapes, freeze_wording(root), "recomputed_from_freeze")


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


def freeze_argv(cache: Path) -> list[str]:
    """The child's command: this interpreter, no script dir on the path (`-P`), no bytecode
    written (`-B`), and bytecode read only from `cache`, a fresh directory, so a stale `.pyc` in
    the freeze's own (ignored) `__pycache__` is never used."""
    script = str(Path(wording_pins.__file__).resolve())
    return [sys.executable, "-P", "-B", "-X", f"pycache_prefix={cache}", script]


def freeze_wording(root: Path) -> dict[str, str]:
    """`wording_pins.wording_sha256` computed by the code at `root`: this module's file run in a
    child process with `root` first on its path, refused unless the controller it read lives
    under `root`."""
    env = {**os.environ, "PYTHONPATH": str(root), "PYTHONDONTWRITEBYTECODE": "1"}
    with tempfile.TemporaryDirectory(prefix="steer-pyc-") as cache:
        done = subprocess.run(  # noqa: S603 - this interpreter and a fixed script, no shell
            freeze_argv(Path(cache)), capture_output=True, text=True, check=True, timeout=120,
            env=env, cwd=root,
        )  # fmt: skip
    row = json.loads(done.stdout)
    if not Path(row["module"]).resolve().is_relative_to(root.resolve()):
        raise ValueError("freeze_wording_not_from_freeze")
    return {str(k): str(v) for k, v in row["wording_sha256"].items()}


def rerun_plan(
    head: Mapping[str, object], prior: PriorRun, shapes: Sequence[Shape]
) -> dict[str, Any]:  # Any: JSON, the plan as the ledger keeps it
    """[V2.119] (3), (4): which gate shapes changed, whether the rest may stand, and the eligible
    set every unit of which reruns (`plan_core`), with the prior facts it was decided from, so
    the ledger decides it again. Held-out shapes are never part of a counted run."""
    core = plan_core(head, prior.head, prior.shape_sha256, prior.wording_sha256)
    by_id = {s.id: s for s in shapes}
    changed: list[str] = list(core["changed"])  # type: ignore[call-overload]  # a list of ids
    return {
        "prior": {"commit": prior.commit, "out": prior.out, "how": prior.how},
        **core,
        "arms": {i: list(arms(by_id[i])) for i in changed},
        "removed": [],
        "prior_head": {k: prior.head.get(k) for k in (*FROZEN_KEYS, *HEAD_EXTRA)},
        "prior_shape_sha256": dict(prior.shape_sha256),
        "prior_wording_sha256": dict(prior.wording_sha256),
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


def _stored_report(out: Path) -> dict[str, Any]:  # Any: JSON, the report's last line
    lines = (out / "report.jsonl").read_text(encoding="utf-8").splitlines()
    return dict(json.loads(lines[-1]))


def stored_units(out: Path) -> list[dict[str, Any]]:  # Any: JSON, the report's unit rows
    return [dict(u) for u in _stored_report(out)["units"]]


def _rows(
    rows: Sequence[Mapping[str, Any]], ids: set[str]
) -> dict[tuple[str, str], object]:  # Any: JSON
    """Score rows by (shape, arm), each cut to `SCORE_ROW_KEYS`, JSON-normalised."""
    return {
        (str(r["shape"]), str(r["arm"])): json.loads(
            json.dumps({k: r.get(k) for k in SCORE_ROW_KEYS}, sort_keys=True)
        )
        for r in rows
        if r["shape"] in ids
    }


def _score_rows(scores: Sequence[ShapeScore], ids: set[str]) -> dict[tuple[str, str], object]:
    found = summary(scores)["shapes"] if scores else []
    return _rows(found, ids)  # type: ignore[arg-type]  # summary's JSON rows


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
    """[V2.119] (4), principal #540 (1): the standing shapes' stored chains, re-scored; refused
    unless the re-scored units AND each arm's full score row are exactly the prior report's."""
    stand = [s for s in shapes if s.id in plan["stand"]]
    ids = {s.id for s in stand}
    records = tuple(r for r in stored_records(Path(prior.out)) if r.shape in ids and not r.pilot)
    scores = tuple(found for s in stand for found in _rescored(s, records))
    stored = _stored_report(Path(prior.out))
    prior_units = tuple(dict(u) for u in stored["units"])
    mine = sorted(_key(u) for u in gate_units(scores))
    theirs = sorted(_key(u) for u in prior_units if u["shape"] in ids)
    if mine != theirs or _score_rows(scores, ids) != _rows(stored.get("shapes", []), ids):
        raise ValueError("carried_result_differs")
    return Carried(records, scores, prior_units)


def write_carried(out: Path, carried: Carried) -> None:
    """The carried chains, in the new run's own `carried.jsonl` (never overwritten)."""
    path = out / "carried.jsonl"
    if path.exists():
        raise ValueError("carried_exists")
    lines = [json.dumps(record_json(r), allow_nan=False) for r in carried.records]
    path.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")


def check_ruling(
    carried: Carried, plan: Mapping[str, Any], ruling: str | None
) -> None:  # Any: JSON
    """A rerun of a unit that failed needs the ruling that allowed it, named by its tag (`V2.n`);
    a ruling given is always a tag. Checked before any chain and again at the merge."""
    if ruling is not None and RULING.fullmatch(ruling) is None:
        raise ValueError("ruling_not_a_tag")
    failed = any(
        u["shape"] in plan["eligible"] and u["result"] == "fail" for u in carried.prior_units
    )
    if failed and ruling is None:
        raise ValueError("rerun_of_failed_unit_needs_ruling")


def merged(
    row: Mapping[str, Any],  # Any: JSON, the run's report
    prior: PriorRun,
    plan: Mapping[str, Any],  # Any: JSON
    carried: Carried,
    *,
    ruling: str | None = None,
) -> dict[str, Any]:  # Any: JSON
    """[V2.119] (4): the report with its `rerun` section: the prior run, the plan, the units that
    stand, each rerun unit with the prior's result of that (shape, judge) beside it, and the
    ruling (None unless a rerun unit had failed or one was named)."""
    check_ruling(carried, plan, ruling)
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
            "ruling": ruling,
        },
    }


def rescore(run_dir: Path, prior_shapes: Path) -> list[dict[str, Any]]:  # Any: JSON rows
    """[V2.119] (3): this code's scorer over a stored run's chains, one row per stored unit. A
    unit of a shape whose hash is unchanged is re-scored with all its arms (`stands`); a unit of
    a changed shape is re-scored from its source arm alone when that arm is still its source, for
    information; otherwise it is not re-scored (`rescored` None). `rows_equal`: the re-scored
    arms' full score rows equal the stored report's; `equal` needs it and the result both."""
    head = json.loads((run_dir / "header.jsonl").read_text(encoding="utf-8").splitlines()[0])
    before = freeze_shapes(prior_shapes, head)
    shapes = {s.id: s for s in load_shapes()}
    records = stored_records(run_dir)
    stored = _rows(_stored_report(run_dir).get("shapes", []), set(shapes))
    rows: list[dict[str, Any]] = []
    for unit in stored_units(run_dir):
        shape = shapes.get(unit["shape"])
        stands = shape is not None and shape_sha256(shape.raw) == before.get(shape.id)
        found: list[ShapeScore] = []
        if shape is not None and stands:
            found = _rescored(shape, records)
        elif shape is not None and sources(shape).get(unit["judge"]) == unit["source"]:
            arm: Arm = unit["source"]
            found = [score(shape, [r for r in records if r.shape == shape.id and r.arm == arm],
                           arm=arm)]  # fmt: skip
        result = next(
            (str(u["result"]) for u in gate_units(found) if u["judge"] == unit["judge"]), None
        )
        mine = _score_rows(found, {unit["shape"]})
        same = None if result is None else all(stored.get(k) == v for k, v in mine.items())
        rows.append(
            {"shape": unit["shape"], "judge": unit["judge"], "source": unit["source"],
             "stored": unit["result"], "rescored": result, "stands": stands,
             "rows_equal": same,
             "equal": None if result is None else result == unit["result"] and bool(same)}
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
