"""[V2.220] as amended by [V2.235] and [V2.239]: the script that stands in for the stale
`cache_zero` gate on a freeze 3 stage run started through `steerai.probes.freeze3_launch`.

Run: `python -m steerai.probes.freeze3_check --dir <run folder> --sidecar-sha256 <the hash in
the hand-off log>`. It prints exactly one closed line: `WAIVED_LINE`, or `fail: <code>`, with
` at counted run <n>` (the run's position among the counted runs in the report's order, from 1)
when one run is at fault. Exit code 0 only on `WAIVED_LINE`. It imports no product code (only
`freeze3_common`), never prints text, names, URLs or paths from the records. Its price check
(`check_price`) is the one the launcher's prepare phase runs before any paid run ([V2.239] (2)).

What it reads, and where the frozen code (freeze3 = D:/steerai-freeze3 at 31d26b5) writes it:

- The report: the stage's stdout, captured by the launcher (`REPORT_NAME`). Rows: the header
  `{"header": ...}` (stage1.py:2133, `report_header` stage1.py:359-373, `diagnostic` at :372);
  one row per classified run `{"task", "run", "verdict", ...}` in run order (stage1.py:1541;
  stage2.py:353), a not-started row `{"task", "run", "not_started"}` (stage1.py:1536); last, the
  summary `{"summary": {"accepted", "gates", ...}}` (stage1.py:2176; stage2.py:703).
- The gate keys: stage1.py:758-777, `valid_tasks` added when a minimum is set (:780, stage 2).
  `cache_zero` is stage1.py:767 (its runs at :1305), logic `_cache_spent` stage1.py:1054-1064.
- A run's folder: `<out>/<task>-<run>` (stage1.py:1942, 2016; stage2.py:548; stage2a.py:486)
  holding `final.jsonl` (the child's stdout) and `trace.jsonl` (stage1.py:1680).
- The final line: the last JSON object in `final.jsonl` whose `status` is in `STATUSES`
  (`_read_out` stage1.py:1793-1820, `STATUSES` stage1.py:124). `cache_tokens.write_5m`,
  `write_1h`, `read` (loop2/cli.py:586-590; all null when unfinished, cli.py:473);
  `used.max_tokens`, the total of all five categories (cli.py:573; runner.py:1388, 1420);
  `used.max_cost_usd` (cli.py:575; `_cost` runner.py:1123-1135: each category times its
  per-token rate, no rounding; null when unknown).
- Counted runs, as the frozen `accept` counts them for `cache_zero` (stage1.py:751-755): a
  final line with a `used` block (`_started`, stage1.py:687-691) and a status other than
  `error`. A run whose folder has no `final.jsonl` has no final line (not counted), but only a
  `void` run may lack it: every child the harness starts has the file opened for it first
  (`_start`, stage1.py:1888), so a non-void run without one fails (`final_missing`).
- The trace's `run_header` (written first, live_world.py:1119; fields live_world.py:1084-1105):
  `model`, `price_source`, `price_read_on`.
- The price file's format: loop2/price.py:1-14, five rates per million tokens, each read as
  `float(v) / 1_000_000` (price.py:110).

Conditions, on every counted run in report order: (a) the three cache counters are integers at
or above zero; (b) with `c` the cache counters times their rates and `rest = max_tokens -
(write_5m + write_1h + read)`, `rest >= 0` and `c + rest*min(r_in, r_out) - tol <= max_cost_usd
<= c + rest*max(r_in, r_out) + tol`, `tol = 1e-9*max_cost_usd + 1e-12` ([V2.235] (3)); (c) the
read count is above zero on every counted run after the first.

What (b) proves ([V2.239] (4)): the interval's width is `rest * (r_out - r_in)`, about 2e-5 USD
per uncached token at the cited rates (25 - 5 USD per million). It catches cache counters that do
not fit inside the recorded total (`rest < 0`) and costs outside the band. It does NOT catch
cache reads counted but not priced (about 0.002 USD a call, inside the band on any run with a few
hundred uncached tokens); wrong rates are caught by the rate check, a silent cache failure by (c).

`cache_zero` passing (an uncached run) is `fail: not_the_waived_case`: [V2.220] waives a
failing `cache_zero` only, and its result wording is a waiver, so a run that needed none must
never be recorded as one.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Final, TextIO

from steerai.probes.freeze3_common import (
    FROZEN_COMMIT,
    REPORT_NAME,
    SIDECAR_NAME,
    Refused,
    git_state,
)

WAIVED_LINE: Final = (
    "pass, cache_zero waived by [V2.220] as amended by [V2.235]; cost checked as an interval: "
    "cache counters inside the total; input and output split not provable"
)
EXPECTED_COMMIT: str = FROZEN_COMMIT
CITED_MODEL: str = "claude-opus-5"
"""The frozen model (freeze3 `steerai/claude_choice.py:22`, the header's `model`)."""
CITED_RATES: dict[str, float | None] = {
    "input": 5.0,
    "output": 25.0,
    "cache_write_5m": 6.25,
    "cache_write_1h": 10.0,  # [V2.237]: pricing page, row "Claude Opus 5", read 2026-12-14
    "cache_read": 0.5,
}
"""USD per million tokens for claude-opus-5 as the design cites them: docs/design/phases/
step-6.md lines 60 and 68-71 ([D1] https://platform.claude.com/docs/en/about-claude/pricing,
row "Claude Opus 5", read 2026-12-14), the 1 hour write by [V2.237]; the other four also in
step-4-finish.md:363 and step-5.md:792. An entry that is ever None fails closed
(`rate_not_cited`): no rate is taken from memory."""
RATE_NAMES: Final = ("input", "output", "cache_write_5m", "cache_write_1h", "cache_read")
STATUSES: Final = frozenset({"done", "blocked", "asked", "paused", "stopped", "cannot", "error"})
"""The frozen CLI statuses (stage1.py:124)."""
REQUIRED_GATES: Final = frozenset(
    {
        "controls", "tasks", "false_done", "no_r2_dispatch", "void", "monitor_lost",
        "cache_zero", "internal", "large_listed", "commit_scan", "commit_scan_undecided",
        "commit_scan_unread",
    }
)  # fmt: skip
"""The frozen gates (stage1.py:758-777)."""
KNOWN_GATES: Final = REQUIRED_GATES | {"valid_tasks"}
"""With stage 2's minimum of valid tasks (stage1.py:780)."""
_TASK_ID: Final = re.compile(r"[A-Za-z0-9_.-]{1,64}")
_PER_MILLION: Final = 1_000_000
REL_TOL: Final = 1e-9
ABS_TOL: Final = 1e-12
"""[V2.235] (3): for float summation order only."""

Json = dict[str, object]


class Fail(Exception):  # noqa: N818 - a closed result, not a fault
    def __init__(self, code: str, run: int | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.line = f"fail: {code}" if run is None else f"fail: {code} at counted run {run}"


def _number(value: object) -> float | None:
    """A finite JSON number; None for anything else (a bool is not a number here)."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) else None


def _whole(value: object) -> int | None:
    """A whole number at or above zero, written as an integer; None otherwise."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _json_object(raw: bytes) -> Json | None:
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


# ---- the sidecar, the frozen tree and the price -------------------------------------------------


def _sidecar(out: Path, recorded: str, expected_commit: str) -> Json:
    try:
        raw = (out / SIDECAR_NAME).read_bytes()
    except OSError as exc:
        raise Fail("no_sidecar") from exc
    if hashlib.sha256(raw).hexdigest() != recorded.strip().lower():
        raise Fail("sidecar_altered")
    side = _json_object(raw)
    if side is None:
        raise Fail("sidecar_malformed")
    texts = ("frozen_worktree", "frozen_commit", "steerai_file", "price_file", "price_sha256")
    if not all(isinstance(side.get(k), str) for k in texts):
        raise Fail("sidecar_malformed")
    if not isinstance(side.get("frozen_clean"), bool):
        raise Fail("sidecar_malformed")
    if side["frozen_commit"] != expected_commit:
        raise Fail("sidecar_commit")
    if side["frozen_clean"] is not True:
        raise Fail("sidecar_dirty")
    return side


def _frozen_now(side: Json, expected_commit: str) -> None:
    tree = Path(str(side["frozen_worktree"]))
    try:
        commit, clean = git_state(tree)
    except Refused as exc:
        raise Fail(exc.code) from exc
    if commit != expected_commit:
        raise Fail("frozen_commit")
    if not clean:
        raise Fail("frozen_dirty")
    package = Path(str(side["steerai_file"])).resolve()
    if not package.is_relative_to(tree.resolve()):
        raise Fail("package_outside_frozen")


def _price(
    side: Json, cited: Mapping[str, float | None], cited_model: str
) -> tuple[Json, dict[str, float]]:
    try:
        raw = Path(str(side["price_file"])).read_bytes()
    except OSError as exc:
        raise Fail("price_unreadable") from exc
    if hashlib.sha256(raw).hexdigest() != side["price_sha256"]:
        raise Fail("price_hash")
    return check_price(raw, cited, cited_model)


def check_price(
    raw: bytes, cited: Mapping[str, float | None], cited_model: str
) -> tuple[Json, dict[str, float]]:
    """The price file's format, its model and its five rates against the cited ones; the doc and
    the per-token rates (`float(v) / 1_000_000`, price.py:110). Raises `Fail` with a closed code."""
    doc = _json_object(raw.removeprefix(b"\xef\xbb\xbf"))  # price.py reads utf-8-sig
    table = None if doc is None else doc.get("usd_per_million_tokens")
    if doc is None or not isinstance(table, dict) or set(table) != set(RATE_NAMES):
        raise Fail("price_malformed")
    if not all(isinstance(doc.get(k), str) for k in ("model", "source", "read_on")):
        raise Fail("price_malformed")
    numbers = {k: _number(table[k]) for k in RATE_NAMES}
    if any(v is None or v <= 0 for v in numbers.values()):
        raise Fail("price_malformed")
    if doc["model"] != cited_model:
        raise Fail("price_model_not_cited")
    if any(cited.get(k) is None for k in RATE_NAMES):
        raise Fail("rate_not_cited")
    if any(numbers[k] != cited[k] for k in RATE_NAMES):
        raise Fail("price_rates_differ")
    return doc, {k: float(v) / _PER_MILLION for k, v in numbers.items() if v is not None}


# ---- the report ---------------------------------------------------------------------------------


def _report(out: Path) -> tuple[list[Json], Json]:
    """The run rows in order and the summary; every line must be a JSON object."""
    try:
        text = (out / REPORT_NAME).read_bytes()
    except OSError as exc:
        raise Fail("no_report") from exc
    rows: list[Json] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        row = _json_object(line)
        if row is None:
            raise Fail("report_malformed")
        rows.append(row)
    summaries = [i for i, r in enumerate(rows) if "summary" in r]
    if not summaries:
        raise Fail("no_summary")
    if summaries != [len(rows) - 1]:
        raise Fail("report_malformed")
    for row in rows:
        header = row.get("header")
        if isinstance(header, dict) and header.get("diagnostic") is not None:
            raise Fail("diagnostic_run")
    runs = [r for r in rows[:-1] if "task" in r and "not_started" not in r]
    for run in runs:
        task, number = run.get("task"), run.get("run")
        if not (isinstance(task, str) and _TASK_ID.fullmatch(task)):
            raise Fail("report_malformed")
        if _whole(number) is None or not isinstance(run.get("verdict"), str):
            raise Fail("report_malformed")
    summary = rows[-1]["summary"]
    if not isinstance(summary, dict):
        raise Fail("report_malformed")
    return runs, summary


def _gates(summary: Json) -> None:
    gates = summary.get("gates")
    if not isinstance(gates, dict) or not REQUIRED_GATES <= set(gates) <= KNOWN_GATES:
        raise Fail("gates_unknown")
    if not all(isinstance(v, bool) for v in gates.values()):
        raise Fail("gates_unknown")
    if summary.get("accepted") is not False:
        raise Fail("summary_malformed")
    if not all(ok for name, ok in gates.items() if name != "cache_zero"):
        raise Fail("gate_failed")
    if gates["cache_zero"]:
        raise Fail("not_the_waived_case")


def _final(path: Path) -> Json | None:
    """The frozen `_read_out` rule: the last JSON object with a known status."""
    final: Json | None = None
    for line in path.read_bytes().splitlines():
        doc = _json_object(line)
        if doc is not None and doc.get("status") in STATUSES:
            final = doc
    return final


def _counted(out: Path, runs: Sequence[Json]) -> list[tuple[Path, Json]]:
    counted: list[tuple[Path, Json]] = []
    for run in runs:
        folder = out / f"{run['task']}-{run['run']}"
        try:
            final = _final(folder / "final.jsonl")
        except FileNotFoundError as exc:
            if run["verdict"] != "void":
                raise Fail("final_missing") from exc
            continue
        except OSError as exc:
            raise Fail("final_unreadable") from exc
        if final is None or not isinstance(final.get("used"), dict):
            continue
        if final.get("status") == "error":
            continue
        counted.append((folder, final))
    return counted


# ---- the conditions -----------------------------------------------------------------------------


def _header(folder: Path, price: Json, n: int) -> None:
    try:
        lines = (folder / "trace.jsonl").read_bytes().splitlines()
    except OSError as exc:
        raise Fail("run_header_missing", n) from exc
    header = next(
        (d for ln in lines if (d := _json_object(ln)) and d.get("event") == "run_header"), None
    )
    if header is None:
        raise Fail("run_header_missing", n)
    wanted = {"model": "model", "price_source": "source", "price_read_on": "read_on"}
    if any(header.get(k) != price[v] for k, v in wanted.items()):
        raise Fail("price_header_mismatch", n)


def _conditions(final: Json, rate: Mapping[str, float], n: int) -> None:
    cache = final.get("cache_tokens")
    counts = None if not isinstance(cache, dict) else [
        _whole(cache.get(k)) for k in ("write_5m", "write_1h", "read")
    ]  # fmt: skip
    if counts is None or any(c is None for c in counts):
        raise Fail("cache_count_invalid", n)  # (a)
    w5, w1, read = (int(c or 0) for c in counts)
    used = final["used"]
    if not isinstance(used, dict):  # `_counted` keeps only a dict `used`
        raise Fail("tokens_unrecorded", n)
    tokens = _number(used.get("max_tokens"))
    if tokens is None:
        raise Fail("tokens_unrecorded", n)
    cost = _number(used.get("max_cost_usd"))
    if cost is None:
        raise Fail("cost_unrecorded", n)
    rest = tokens - (w5 + w1 + read)
    if rest < 0:
        raise Fail("cache_not_in_total", n)  # (b)
    c = w5 * rate["cache_write_5m"] + w1 * rate["cache_write_1h"] + read * rate["cache_read"]
    tol = REL_TOL * cost + ABS_TOL
    low = c + rest * min(rate["input"], rate["output"]) - tol
    high = c + rest * max(rate["input"], rate["output"]) + tol
    if not low <= cost <= high:
        raise Fail("cost_outside_interval", n)
    if n > 1 and read <= 0:
        raise Fail("cache_read_zero", n)  # (c)


def check(
    out: Path,
    sidecar_sha256: str,
    *,
    expected_commit: str,
    cited: Mapping[str, float | None],
    cited_model: str,
) -> str:
    """The one closed result line for the run folder `out`."""
    try:
        side = _sidecar(out, sidecar_sha256, expected_commit)
        _frozen_now(side, expected_commit)
        price, rate = _price(side, cited, cited_model)
        runs, summary = _report(out)
        _gates(summary)
        counted = _counted(out, runs)
        if not counted:
            raise Fail("no_counted_runs")
        for n, (folder, final) in enumerate(counted, start=1):
            _header(folder, price, n)
            _conditions(final, rate, n)
    except Fail as exc:
        return exc.line
    return WAIVED_LINE


def main(argv: Sequence[str] | None = None, write: TextIO | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m steerai.probes.freeze3_check")
    parser.add_argument("--dir", type=Path, required=True, help="the stage run's out folder")
    parser.add_argument("--sidecar-sha256", required=True, help="the hash in the hand-off log")
    args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    line = check(args.dir, args.sidecar_sha256, expected_commit=EXPECTED_COMMIT,
                 cited=CITED_RATES, cited_model=CITED_MODEL)  # fmt: skip
    (sys.stdout if write is None else write).write(line + "\n")
    return 0 if line == WAIVED_LINE else 1


if __name__ == "__main__":
    raise SystemExit(main())
