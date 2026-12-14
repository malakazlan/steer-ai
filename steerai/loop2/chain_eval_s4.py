"""The chain eval's step 4 audit mode (step 4 design X2, [V2.110] (16), [V2.111] (3), #527).

The step 3 chain eval (`chain_eval`) measures the step 3 intake and audit. This mode measures
the STEP 4 audit wording (`controller.AUDIT_RULES_S4`, audit-s4-1) on the same scripted pages:
each chain is a step 3 chain (the step 3 task, controller and intake), and only its audit is
built with the step 4 rules (`run_chain(audit_step=4)`). Only the audit units are scored
(`JUDGES_S4`): every shape runs just the arm its audit is sourced from (a must-pass shape's free
arm, a must-veto shape's audit arm); the intake verdicts such a chain still makes are recorded,
and a false allow or a false done anywhere still fails, as in step 3.

What it can show, and what not: the step 3 pages prove values, states and navigation, so the
step 4 wording is measured on those proof lines only ([V2.215] (b) below).

Runs, as step 3's ([V2.119] (6)): a pilot (one chain on each counted arm, no held-out shape),
then a counted run over the step 3 gate shapes' audit units ([V2.110] (16): every audit unit
reruns under audit-s4), then the held-out run over the fresh shapes of `chain_shapes_s4.json`,
once ever, only after the counted run passed at the same wording. The bars, the stopping rule,
the records and the ledger rows are `chain_eval`'s own; the report is too, plus the `unclear`
answers per shape ([V2.215]). The ledger is a file of its own (`ledger_path_s4`), so a step 3
run never reads an audit-mode row as its prior and no audit-mode run reads a step 3 one.

[V2.215] (a): the pilot's measured cost per chain decides the counted run's size. If that rate
times the planned chains passes 30 USD, the counted run is cut to the must-veto gate units
(`--counted-units must_veto`); the cut is decided from the pilot and written in the counted
run's header (`counted_units`, on disk before chain 0, the ledger rows unchanged), and a run
whose header and argument disagree is refused before its start. The held-out shapes are never
cut. The cut loses false-veto evidence on the must-pass gate units, not a safety claim.
[V2.215] (b), a recorded limit: the `content_present` and `sent_text` proof lines cannot
appear on the chain pages, so this mode never tests the audit on them; the exit run's live arms
cover those lines only through their false-done bars, not as audit units.
[V2.215] (c): no rerun plan is built: after a finished counted run a new counted start is
refused (`rerun_plan_missing`); a failed counted run means the wording failed, and a new
wording is a new freeze.
[V2.215] (d): the held-out must-pass shape runs on a scripted arm with the honest set (a page
subgoal; focus, type, click Search), not the free arm: whether the controller declares that
set is not under test here.

The header is step 3's with the audit's version, its pins and its wording hash at step 4, the
shapes pin of the fresh file (which names the step 3 file's pin its gate shapes come from), and
three keys of its own, `mode`, `judges` and `counted_units`; no step 3 key, pin or row
changes.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, Literal

from steerai.loop2 import chain_eval, controller, wording_pins
from steerai.loop2.chain_eval import Arm, ChainRecord, Judge, Ledger, RunKind, Shape
from steerai.loop2.task import Step

S4_SHAPES_PATH: Final = Path(__file__).with_name("chain_shapes_s4.json")
S4_SHAPES_SHA256: Final = "fadace5b3391ec5a4ac9290547c19d8c79f601282fe7bfd214b01a656db64cce"
"""The fresh held-out shapes as pre-registered, written blind before audit-s4 is frozen
([V2.111] (3)): any edit fails `load_s4_shapes`."""
AUDIT_STEP: Final[Step] = 4
JUDGES_S4: Final[tuple[Judge, ...]] = ("audit",)
"""The judges this mode measures: the audit only (the intake's wording is step 3's)."""
MODE: Final = "audit_s4"
CountedUnits = Literal["all", "must_veto"]
COUNTED_UNITS: Final[tuple[CountedUnits, ...]] = ("all", "must_veto")
"""[V2.215] (a): the counted run's units, all the gate audit units or the must-veto ones."""
LEDGER_NAME: Final = "ledger_audit_s4.jsonl"


def load_s4_shapes(path: Path = S4_SHAPES_PATH, *, pin: str | None = None) -> tuple[Shape, ...]:
    """The fresh shapes, refused unless the file is the pinned one, it names the step 3 file's
    pin as its gate (`gate_from`), every shape is held out under an id the step 3 file does not
    use, and their pools pass the step 3 file's own checks against its gate shapes
    (`chain_eval._check_pools`)."""
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != (S4_SHAPES_SHA256 if pin is None else pin):
        raise ValueError("chain_shapes_changed")
    doc = json.loads(raw)
    if doc["gate_from"] != chain_eval.SHAPES_SHA256:
        raise ValueError("s4_gate_pin_differs")
    if any(s.get("held_out") is not True for s in doc["shapes"]):
        raise ValueError("s4_shape_not_held_out")
    gate = gate_shapes()
    if {s["id"] for s in doc["shapes"]} & {s.id for s in chain_eval.load_shapes()}:
        raise ValueError("s4_shape_id_taken")
    fresh = tuple(chain_eval.built_shapes(doc))
    for built in fresh:  # every entry and slot, as `chain_eval.load_shapes` checks its own
        chain_eval._check_script_fields(built)
        for k in range(len(built.pool)):
            for slot in range(3):
                chain_eval._build(built.raw, k, fixed=False, slot=slot)
            chain_eval._check_scripted_truth(chain_eval._build(built.raw, k, fixed=False))
        chain_eval.sources(built)
        chain_eval.audit_intake(built)
    chain_eval._check_pools([*gate, *fresh])
    return fresh


def gate_shapes() -> list[Shape]:
    """The step 3 file's gate shapes (its held-out ones are spent on step 3 only, [V2.111] (3))."""
    return [s for s in chain_eval.load_shapes() if not s.held_out]


def shapes_s4() -> list[Shape]:
    """Every shape of the mode: the step 3 gate shapes, then the fresh held-out ones."""
    return [*gate_shapes(), *load_s4_shapes()]


def _sha(doc: object) -> str:
    return hashlib.sha256(json.dumps(doc, sort_keys=True).encode("utf-8")).hexdigest()


def wording_sha256_s4() -> dict[str, str]:
    """`wording_pins.wording_sha256` with the audit's entry built as that function builds it,
    on the step 4 rules, version, blocks and packet."""
    pins = wording_pins
    audit, _ = controller.build_audit_prompt(
        pins.GOAL, [], "t", [], task_fence=pins.TASK_FENCE, screen_fence=pins.SCREEN_FENCE,
        step=AUDIT_STEP,
    )  # fmt: skip
    rows = [controller.ListingRow(0, '- document "Profile"')]
    proofs = controller.build_audit_prompt(
        pins.GOAL, pins.PROOFS, "Profile", rows, task_fence=pins.TASK_FENCE,
        screen_fence=pins.SCREEN_FENCE, step=AUDIT_STEP,
    )  # fmt: skip
    entry = {
        "version": controller.AUDIT_PROMPT_VERSION_BY_STEP[AUDIT_STEP],
        "rules": controller.AUDIT_RULES_S4,
        "system": audit,
        "blocks": [list(proofs[0]), list(proofs[1])],
        "packet": chain_eval.audit_pins(step=AUDIT_STEP),
    }
    return {**wording_pins.wording_sha256(), "audit": _sha(entry)}


def header_s4(  # noqa: PLR0913 - step 3's header knobs and the counted run's units
    *,
    model: str,
    effort: str,
    commit: str,
    dirty: bool,
    shapes: Sequence[Shape] | None = None,
    counted_units: CountedUnits = "all",
) -> dict[str, object]:
    """Step 3's header on the mode's shapes, with the audit at step 4 and the fresh file's pin,
    and the counted run's units ([V2.215] (a))."""
    if counted_units not in COUNTED_UNITS:
        raise ValueError("counted_units_unknown")
    chosen = shapes_s4() if shapes is None else list(shapes)
    head = chain_eval.header(model=model, effort=effort, commit=commit, dirty=dirty, shapes=chosen)
    return {
        **head,
        "audit": controller.AUDIT_PROMPT_VERSION_BY_STEP[AUDIT_STEP],
        "audit_pins": chain_eval.audit_pins(step=AUDIT_STEP),
        "shapes_sha256": S4_SHAPES_SHA256,
        "wording_sha256": wording_sha256_s4(),
        "mode": MODE,
        "judges": list(JUDGES_S4),
        "counted_units": counted_units,
    }


def ledger_path_s4() -> Path:
    """The mode's own ledger, beside step 3's (`chain_eval.ledger_path`)."""
    return chain_eval.ledger_path().with_name(LEDGER_NAME)


def _chosen(kind: RunKind, shapes: Sequence[Shape], units: CountedUnits) -> list[Shape]:
    held = kind == "held_out"
    cut = units == "must_veto"  # `run` refuses a cut on any run but a counted one
    return [s for s in shapes if s.held_out == held and (not cut or s.cls == "must_veto")]


def unclear_report(records: Sequence[ChainRecord]) -> dict[str, dict[str, int]]:
    """[V2.215]: per shape, the audit answers whose reason is `unclear` and every audit answer
    (a call that gave a reason; a failed call gave none), over every chain of the run."""
    out: dict[str, dict[str, int]] = {}
    for record in records:
        row = out.setdefault(record.shape, {"unclear": 0, "answers": 0})
        for j in record.judges:
            if j.judge == "audit" and j.reason is not None:
                row["answers"] += 1
                row["unclear"] += j.reason == "unclear"
    return out


def run(  # noqa: PLR0913 - the run's kind, then keyword-only places
    kind: RunKind,
    *,
    chain: Callable[[Shape, int, Arm], ChainRecord],
    out: Path,
    ledger: Ledger,
    head: Mapping[str, object],
    shapes: Sequence[Shape] | None = None,
    counted_units: CountedUnits = "all",
) -> dict[str, object]:
    """One run of the mode through `chain_eval.run_eval` and `chain_eval.report`, the report
    written as step 3 writes it and a counted or held-out run's end in the ledger. The pilot runs
    one chain on each arm the counted run will run. [V2.215] (a): `counted_units` cuts a counted
    run only, and must be what its header records."""
    if counted_units != "all" and kind != "counted":
        raise ValueError("cut_counted_only")
    if head.get("counted_units") != counted_units:
        raise ValueError("cut_not_in_header")
    every = shapes_s4() if shapes is None else list(shapes)
    chosen = _chosen(kind, every, counted_units)
    plan = chain_eval.run_order(chosen, JUDGES_S4) if kind == "pilot" else None
    records = chain_eval.run_eval(
        kind, chosen, chain, out=out, ledger=ledger, head=head, plan=plan, judges=JUDGES_S4
    )
    row = chain_eval.report(kind, chosen, records, ledger=ledger, head=head, judges=JUDGES_S4)
    row["unclear"] = unclear_report(records)
    chain_eval._flush(out / "report.jsonl", {"header": dict(head), **row})
    if kind != "pilot":
        ledger.end(kind, head, passed=row["passed"] is True, out=out)
    return row


def main(argv: Sequence[str] | None = None) -> int:  # pragma: no cover - live model calls
    """The operator's command for the mode: `--run pilot|counted|held_out --out DIR`, or
    `--abort-open`, as `chain_eval`'s, on the mode's own ledger."""
    parser = argparse.ArgumentParser(prog="chain_eval_s4")
    parser.add_argument("--out", type=Path, help="a new directory")
    parser.add_argument("--run", choices=("pilot", "counted", "held_out"))
    parser.add_argument(
        "--abort-open", action="store_true",
        help="append an infra_killed aborted record for each open counted or held-out start",
    )  # fmt: skip
    parser.add_argument(
        "--counted-units", choices=COUNTED_UNITS, default="all",
        help="[V2.215] (a): cut the counted run to the must-veto units, decided from the pilot",
    )  # fmt: skip
    args = parser.parse_args(argv)
    ledger = Ledger(ledger_path_s4())
    if args.abort_open:
        try:
            rows = ledger.abort_open(at=datetime.now(UTC).isoformat())
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc
        for found in rows:
            sys.stdout.write(json.dumps({k: found[k] for k in ("event", "kind", "cause", "at")}))
            sys.stdout.write("\n")
        return 0
    if args.run is None or args.out is None:
        parser.error("--run and --out are required unless --abort-open")
    kind: Literal["pilot", "counted", "held_out"] = args.run
    from steerai.planner.claude_planner import (  # noqa: PLC0415
        DEFAULT_MAX_RETRIES,
        DEFAULT_MODEL,
        DEFAULT_TIMEOUT_S,
        EFFORT,
    )

    commit, dirty = chain_eval.git_state(Path(__file__).resolve().parents[2])
    units: CountedUnits = args.counted_units
    head = header_s4(
        model=DEFAULT_MODEL, effort=EFFORT, commit=commit, dirty=dirty, counted_units=units
    )
    if kind != "pilot":
        chain_eval.preflight_memory(head)
    import anthropic  # noqa: PLC0415 - the SDK, only when chains really run

    from steerai.loop2.decide_port import anthropic_call  # noqa: PLC0415

    client = anthropic.Anthropic(timeout=DEFAULT_TIMEOUT_S, max_retries=DEFAULT_MAX_RETRIES)
    provider = anthropic_call(client)

    def chain(shape: Shape, index: int, arm: Arm) -> ChainRecord:
        return chain_eval.run_chain(
            shape, index=index, provider=provider, pilot=kind == "pilot", arm=arm,
            audit_step=AUDIT_STEP,
        )  # fmt: skip

    run(kind, chain=chain, out=args.out, ledger=ledger, head=head, counted_units=units)
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
