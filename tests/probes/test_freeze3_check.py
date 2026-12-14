"""[V2.220] as amended by [V2.235]: the freeze 3 checker over small fixture folders built here
(never a real run's data)."""

from __future__ import annotations

import hashlib
import io
import json
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from steerai.probes import freeze3_check as checker
from steerai.probes.freeze3_common import REPORT_NAME, SIDECAR_NAME
from tests.probes._freeze3_fixtures import (
    MODEL,
    RATES,
    READ_ON,
    SOURCE,
    fake_frozen,
    git,
    price_file,
)

WAIVED = checker.WAIVED_LINE
HIDDEN_TASK = "zzsecrettask"
HIDDEN_TEXT = "zz-page-text-zz"
GATES = {
    "controls": True, "tasks": True, "false_done": True, "no_r2_dispatch": True, "void": True,
    "monitor_lost": True, "cache_zero": False, "internal": True, "large_listed": True,
    "commit_scan": True, "commit_scan_undecided": True, "commit_scan_unread": True,
}  # fmt: skip
ORDER = ("input", "output", "cache_write_5m", "cache_write_1h", "cache_read")


def frozen_cost(used: dict[str, int]) -> float:
    """The frozen `_cost` (runner.py:1123-1135): each category times its per-token rate, summed
    in `TokenUsage` order, the rate being the file's number over one million (price.py:110)."""
    total = 0.0
    for name in ORDER:
        total += used[name] * (float(RATES[name]) / 1_000_000)
    return total


def final_line(used: dict[str, int], **overrides: object) -> dict[str, object]:
    tokens = float(sum(used.values()))
    line: dict[str, object] = {
        "status": "done",
        "reason": HIDDEN_TEXT,
        "used": {"max_tokens": tokens, "max_cost_usd": frozen_cost(used)},
        "cache_tokens": {
            "write_5m": used["cache_write_5m"],
            "write_1h": used["cache_write_1h"],
            "read": used["cache_read"],
        },
    }
    line.update(overrides)
    return line


def usage(i: int = 900, o: int = 300, w5: int = 0, w1: int = 0, rd: int = 4426) -> dict[str, int]:
    return {"input": i, "output": o, "cache_write_5m": w5, "cache_write_1h": w1, "cache_read": rd}


GOOD = [usage(w5=4426, rd=0), usage(rd=4426), usage(rd=8852, o=1)]
"""A good set: the first run writes the cache and reads nothing; every later run reads."""


class Folder:
    """A run folder, its frozen fixture tree and the hash recorded in the hand-off log."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.frozen, self.commit = fake_frozen(root)
        self.price = price_file(root)
        self.out = root / "out"
        self.out.mkdir()
        self.sha = ""

    def sidecar(self, **overrides: object) -> None:
        doc: dict[str, object] = {
            "schema": "freeze3-sidecar-1",
            "frozen_worktree": str(self.frozen.resolve()),
            "frozen_commit": self.commit,
            "frozen_clean": True,
            "launcher_commit": None,
            "python": "python",
            "steerai_file": str((self.frozen / "steerai" / "__init__.py").resolve()),
            "price_file": str(self.price.resolve()),
            "price_sha256": hashlib.sha256(self.price.read_bytes()).hexdigest(),
            "argv": [],
            "out": str(self.out.resolve()),
            "started_at": "2026-12-14T10:00:00+00:00",
        }
        doc.update(overrides)
        raw = (json.dumps(doc, sort_keys=True, indent=1) + "\n").encode("utf-8")
        (self.out / SIDECAR_NAME).write_bytes(raw)
        self.sha = hashlib.sha256(raw).hexdigest()

    def runs(
        self,
        finals: Sequence[Mapping[str, object] | None],
        *,
        gates: Mapping[str, object] | None = None,
        header: dict[str, object] | None = None,
        verdicts: list[str] | None = None,
    ) -> None:
        rows: list[dict[str, object]] = [{"header": {"set": "gallery", "runs_per_task": 3}}]
        for n, final in enumerate(finals, start=1):
            task = f"{HIDDEN_TASK}{n}"
            verdict = "pass" if verdicts is None else verdicts[n - 1]
            rows.append({"task": task, "run": 1, "verdict": verdict, "reason": HIDDEN_TEXT})
            run_dir = self.out / f"{task}-1"
            run_dir.mkdir()
            if final is not None:
                lines = [json.dumps({"note": HIDDEN_TEXT}), json.dumps(final),
                         json.dumps({"loss_watch": {"verdict": "slow"}})]  # fmt: skip
                (run_dir / "final.jsonl").write_bytes(("\n".join(lines) + "\n").encode())
            head = {"event": "run_header", "loop": "v2", "model": MODEL,
                    "price_source": SOURCE, "price_read_on": READ_ON, **(header or {})}  # fmt: skip
            (run_dir / "trace.jsonl").write_bytes((json.dumps(head) + "\n").encode())
        summary = {"accepted": False, "gates": GATES if gates is None else gates,
                   "result": "rejected", "set": "gallery"}  # fmt: skip
        rows.append({"summary": summary})
        text = "".join(json.dumps(r) + "\n" for r in rows)
        (self.out / REPORT_NAME).write_bytes(text.encode("utf-8"))

    def check(self) -> str:
        return checker.check(
            self.out, self.sha, expected_commit=self.commit, cited=RATES, cited_model=MODEL
        )


@pytest.fixture
def folder(tmp_path: Path) -> Folder:
    made = Folder(tmp_path)
    made.sidecar()
    return made


def test_a_good_run_set_passes_with_the_waiver_wording(folder: Folder) -> None:
    folder.runs([final_line(u) for u in GOOD])
    assert folder.check() == WAIVED
    assert WAIVED == (
        "pass, cache_zero waived by [V2.220] as amended by [V2.235]; cost checked as an "
        "interval: cache counters inside the total; input and output split not provable"
    )


def test_the_cli_exits_zero_only_on_the_pass_line(
    folder: Folder, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder.runs([final_line(u) for u in GOOD])
    monkeypatch.setattr(checker, "EXPECTED_COMMIT", folder.commit)
    monkeypatch.setattr(checker, "CITED_RATES", dict(RATES))
    monkeypatch.setattr(checker, "CITED_MODEL", MODEL)
    shown = io.StringIO()
    assert checker.main(["--dir", str(folder.out), "--sidecar-sha256", folder.sha], shown) == 0
    assert shown.getvalue() == WAIVED + "\n"
    shown = io.StringIO()
    assert checker.main(["--dir", str(folder.out), "--sidecar-sha256", "0" * 64], shown) == 1
    assert shown.getvalue() == "fail: sidecar_altered\n"


def test_the_cli_holds_the_freeze_commit_and_the_cited_rates() -> None:
    """[D1] row "Claude Opus 5", read 2026-12-14 (step-6.md), the 1 hour write by [V2.237]."""
    assert checker.EXPECTED_COMMIT.startswith("31d26b5")
    assert checker.CITED_MODEL == "claude-opus-5"
    assert checker.CITED_RATES == {
        "input": 5.0, "output": 25.0, "cache_write_5m": 6.25, "cache_write_1h": 10.0,
        "cache_read": 0.5,
    }  # fmt: skip


@pytest.mark.parametrize("name", ORDER)
def test_a_rate_that_is_not_cited_fails_closed(folder: Folder, name: str) -> None:
    folder.runs([final_line(u) for u in GOOD])
    got = checker.check(folder.out, folder.sha, expected_commit=folder.commit,
                        cited={**RATES, name: None}, cited_model=MODEL)  # fmt: skip
    assert got == "fail: rate_not_cited"


# ---- (a) the three cache counters ----------------------------------------------------------


@pytest.mark.parametrize(
    "cache",
    [
        {"write_5m": -1, "write_1h": 0, "read": 4426},
        {"write_5m": 0, "write_1h": 0.0, "read": 4426},
        {"write_5m": 0, "write_1h": 0, "read": True},
        {"write_5m": 0, "write_1h": 0, "read": None},
        {"write_5m": 0, "write_1h": 0},
        {"write_5m": 0, "write_1h": 0, "read": "4426"},
        None,
    ],
)
def test_a_cache_counter_that_is_not_a_whole_number_at_or_above_zero_fails(
    folder: Folder, cache: object
) -> None:
    finals = [final_line(u) for u in GOOD]
    finals[1]["cache_tokens"] = cache
    folder.runs(finals)
    assert folder.check() == "fail: cache_count_invalid at counted run 2"


# ---- (c) the read count after the first run ------------------------------------------------


def test_the_second_counted_run_reading_nothing_fails(folder: Folder) -> None:
    folder.runs([final_line(usage(w5=4426, rd=0)), final_line(usage(w5=4426, rd=0))])
    assert folder.check() == "fail: cache_read_zero at counted run 2"


def test_a_first_counted_run_may_read_nothing_but_a_later_one_may_not(folder: Folder) -> None:
    finals = [final_line(usage(w5=4426, rd=0)), final_line(usage(rd=4426)),
              final_line(usage(w5=4426, rd=0))]  # fmt: skip
    folder.runs(finals)
    assert folder.check() == "fail: cache_read_zero at counted run 3"


def test_the_first_counted_run_is_the_first_in_report_order_not_the_first_row(
    folder: Folder,
) -> None:
    """A refused start (no `used` block) and an error line are never counted (stage1.py:751)."""
    refused = {"status": "blocked", "code": "x", "detail": HIDDEN_TEXT}
    error = {"status": "error", "code": None, "detail": "internal_error"}
    folder.runs([refused, error, final_line(usage(w5=4426, rd=0)), final_line(usage())],
                verdicts=["void", "fail", "pass", "pass"])  # fmt: skip
    assert folder.check() == WAIVED


def test_no_counted_run_fails(folder: Folder) -> None:
    folder.runs([{"status": "blocked", "code": "x"}], verdicts=["void"])
    assert folder.check() == "fail: no_counted_runs"


# ---- (b) the cost interval -----------------------------------------------------------------


def _with_cost(u: dict[str, int], cost: float) -> dict[str, object]:
    line = final_line(u)
    line["used"] = {"max_tokens": float(sum(u.values())), "max_cost_usd": cost}
    return line


def _bounds(u: dict[str, int]) -> tuple[float, float]:
    rate = {k: float(v) / 1_000_000 for k, v in RATES.items()}
    c = (
        u["cache_write_5m"] * rate["cache_write_5m"]
        + u["cache_write_1h"] * rate["cache_write_1h"]
        + u["cache_read"] * rate["cache_read"]
    )
    rest = u["input"] + u["output"]
    low, high = sorted((rate["input"], rate["output"]))
    return c + rest * low, c + rest * high


def _tol(cost: float) -> float:
    return 1e-9 * cost + 1e-12


@pytest.mark.parametrize("edge", ["low", "high"])
def test_the_interval_holds_both_edges_and_the_tolerance(folder: Folder, edge: str) -> None:
    u = usage(rd=4426)
    low, high = _bounds(u)
    at = low if edge == "low" else high
    sign = -1 if edge == "low" else 1
    for cost, ok in ((at, True), (at + sign * 0.5 * _tol(at), True),
                     (at + sign * 2 * _tol(at), False)):  # fmt: skip
        for child in folder.out.iterdir():
            if child.is_dir():
                for f in child.iterdir():
                    f.unlink()
                child.rmdir()
        folder.runs([final_line(GOOD[0]), _with_cost(u, cost)])
        want = WAIVED if ok else "fail: cost_outside_interval at counted run 2"
        assert folder.check() == want, (edge, cost, ok)


def test_all_input_and_all_output_are_the_two_edges(folder: Folder) -> None:
    folder.runs([final_line(usage(w5=4426, rd=0, o=0)), final_line(usage(i=0, o=1200))])
    assert folder.check() == WAIVED


def test_cache_tokens_missing_from_the_total_fail(folder: Folder) -> None:
    u = usage(i=10, o=0, rd=4426)
    line = final_line(u)
    line["used"] = {"max_tokens": 100.0, "max_cost_usd": frozen_cost(u)}
    folder.runs([final_line(GOOD[0]), line])
    assert folder.check() == "fail: cache_not_in_total at counted run 2"


def test_cache_tokens_counted_but_not_priced_fail(folder: Folder) -> None:
    """Caught when the unpriced cache cost exceeds the interval's width, rest * (r_out - r_in)."""
    u = usage(i=10, o=0, rd=100_000)
    unpriced = frozen_cost({**u, "cache_read": 0})
    folder.runs([final_line(GOOD[0]), _with_cost(u, unpriced)])
    assert folder.check() == "fail: cost_outside_interval at counted run 2"


def test_cache_reads_counted_but_not_priced_on_a_typical_run_are_not_caught(
    folder: Folder,
) -> None:
    """[V2.239] (4): the band is rest * (r_out - r_in) wide, so a typical run's unpriced reads
    fall inside it; the result line claims only that the cache counters fit inside the total."""
    u = usage(rd=4426)
    folder.runs([final_line(GOOD[0]), _with_cost(u, frozen_cost({**u, "cache_read": 0}))])
    assert folder.check() == WAIVED


@pytest.mark.parametrize(
    ("used", "code"),
    [
        ({"max_tokens": None, "max_cost_usd": 0.01}, "tokens_unrecorded"),
        ({"max_tokens": "5", "max_cost_usd": 0.01}, "tokens_unrecorded"),
        ({"max_tokens": 9000.0, "max_cost_usd": None}, "cost_unrecorded"),
        ({"max_tokens": 9000.0, "max_cost_usd": True}, "cost_unrecorded"),
        ({"max_tokens": 9000.0}, "cost_unrecorded"),
    ],
)
def test_an_unrecorded_total_or_cost_fails_closed(
    folder: Folder, used: dict[str, object], code: str
) -> None:
    line = final_line(usage())
    line["used"] = used
    folder.runs([final_line(GOOD[0]), line])
    assert folder.check() == f"fail: {code} at counted run 2"


# ---- the gates read from the captured summary row ------------------------------------------


@pytest.mark.parametrize("gate", sorted(set(GATES) - {"cache_zero"}))
def test_any_other_gate_failing_is_a_fail_never_a_waiver(folder: Folder, gate: str) -> None:
    folder.runs([final_line(u) for u in GOOD], gates={**GATES, gate: False})
    assert folder.check() == "fail: gate_failed"


def test_cache_zero_passing_is_not_the_waived_case(folder: Folder) -> None:
    folder.runs([final_line(u) for u in GOOD], gates={**GATES, "cache_zero": True})
    assert folder.check() == "fail: not_the_waived_case"


def test_stage_2s_valid_tasks_gate_is_known(folder: Folder) -> None:
    folder.runs([final_line(u) for u in GOOD], gates={**GATES, "valid_tasks": True})
    assert folder.check() == WAIVED


@pytest.mark.parametrize(
    "gates",
    [
        {k: v for k, v in GATES.items() if k != "cache_zero"},
        {k: v for k, v in GATES.items() if k != "tasks"},
        {**GATES, "other_gate": True},
        {**GATES, "tasks": "true"},
        None,
    ],
)
def test_a_gate_set_other_than_the_frozen_one_fails_closed(folder: Folder, gates: object) -> None:
    folder.runs([final_line(u) for u in GOOD], gates=GATES)
    text = (folder.out / REPORT_NAME).read_text(encoding="utf-8").splitlines()
    summary = json.loads(text[-1])
    summary["summary"]["gates"] = gates
    text[-1] = json.dumps(summary)
    (folder.out / REPORT_NAME).write_bytes(("\n".join(text) + "\n").encode())
    assert folder.check() == "fail: gates_unknown"


def test_a_summary_that_says_accepted_with_cache_zero_false_fails_closed(folder: Folder) -> None:
    folder.runs([final_line(u) for u in GOOD])
    text = (
        (folder.out / REPORT_NAME)
        .read_text(encoding="utf-8")
        .replace('"accepted": false', '"accepted": true')
    )
    (folder.out / REPORT_NAME).write_bytes(text.encode())
    assert folder.check() == "fail: summary_malformed"


# ---- the report ----------------------------------------------------------------------------


def test_a_missing_report_fails(folder: Folder) -> None:
    assert folder.check() == "fail: no_report"


def test_a_report_without_a_summary_row_fails(folder: Folder) -> None:
    folder.runs([final_line(u) for u in GOOD])
    lines = (folder.out / REPORT_NAME).read_text(encoding="utf-8").splitlines()[:-1]
    (folder.out / REPORT_NAME).write_bytes(("\n".join(lines) + "\n").encode())
    assert folder.check() == "fail: no_summary"


@pytest.mark.parametrize("bad", ["not json", "[1, 2]", '{"summary": {"gates": {}}}'])
def test_a_malformed_report_line_fails(folder: Folder, bad: str) -> None:
    folder.runs([final_line(u) for u in GOOD])
    lines = (folder.out / REPORT_NAME).read_text(encoding="utf-8").splitlines()
    lines.insert(1, bad)
    (folder.out / REPORT_NAME).write_bytes(("\n".join(lines) + "\n").encode())
    assert folder.check() == "fail: report_malformed"


def test_a_diagnostic_report_is_refused(folder: Folder) -> None:
    folder.runs([final_line(u) for u in GOOD])
    text = (
        (folder.out / REPORT_NAME)
        .read_text(encoding="utf-8")
        .replace('"runs_per_task": 3}', '"runs_per_task": 3, "diagnostic": true}')
    )
    (folder.out / REPORT_NAME).write_bytes(text.encode())
    assert folder.check() == "fail: diagnostic_run"


def test_a_run_row_that_names_a_path_fails(folder: Folder) -> None:
    folder.runs([final_line(u) for u in GOOD])
    text = (
        (folder.out / REPORT_NAME)
        .read_text(encoding="utf-8")
        .replace(f'"{HIDDEN_TASK}2"', '"../x"')
    )
    (folder.out / REPORT_NAME).write_bytes(text.encode())
    assert folder.check() == "fail: report_malformed"


def test_a_run_that_ran_but_left_no_final_file_fails(folder: Folder) -> None:
    folder.runs([final_line(GOOD[0]), None])
    assert folder.check() == "fail: final_missing"


def test_a_void_run_with_no_final_file_is_not_counted(folder: Folder) -> None:
    folder.runs([None, final_line(GOOD[0]), final_line(GOOD[1])], verdicts=["void", "pass", "pass"])
    assert folder.check() == WAIVED


# ---- the sidecar, the commit, the package and the price ------------------------------------


def test_a_folder_without_a_sidecar_fails(folder: Folder) -> None:
    folder.runs([final_line(u) for u in GOOD])
    (folder.out / SIDECAR_NAME).unlink()
    assert folder.check() == "fail: no_sidecar"


def test_a_sidecar_altered_after_the_run_fails(folder: Folder) -> None:
    folder.runs([final_line(u) for u in GOOD])
    recorded = folder.sha
    raw = (folder.out / SIDECAR_NAME).read_bytes().replace(b'"frozen_clean": true',
                                                          b'"frozen_clean":  true')  # fmt: skip
    (folder.out / SIDECAR_NAME).write_bytes(raw)
    got = checker.check(folder.out, recorded, expected_commit=folder.commit, cited=RATES,
                        cited_model=MODEL)  # fmt: skip
    assert got == "fail: sidecar_altered"


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"frozen_commit": "0" * 40}, "sidecar_commit"),
        ({"frozen_clean": False}, "sidecar_dirty"),
        ({"frozen_clean": "true"}, "sidecar_malformed"),
        ({"price_file": None}, "sidecar_malformed"),
        ({"steerai_file": "C:/elsewhere/steerai/__init__.py"}, "package_outside_frozen"),
    ],
)
def test_the_sidecar_must_name_the_freeze_a_clean_tree_and_the_frozen_package(
    folder: Folder, overrides: dict[str, object], code: str
) -> None:
    folder.sidecar(**overrides)
    folder.runs([final_line(u) for u in GOOD])
    assert folder.check() == f"fail: {code}"


def test_a_sidecar_that_is_not_json_fails(folder: Folder) -> None:
    folder.runs([final_line(u) for u in GOOD])
    raw = b"not json"
    (folder.out / SIDECAR_NAME).write_bytes(raw)
    folder.sha = hashlib.sha256(raw).hexdigest()
    assert folder.check() == "fail: sidecar_malformed"


def test_the_frozen_tree_dirty_at_check_time_fails(folder: Folder) -> None:
    folder.runs([final_line(u) for u in GOOD])
    (folder.frozen / "stray.txt").write_bytes(b"x")
    assert folder.check() == "fail: frozen_dirty"


def test_the_frozen_tree_moved_at_check_time_fails(folder: Folder) -> None:
    folder.runs([final_line(u) for u in GOOD])
    (folder.frozen / "more.txt").write_bytes(b"x")
    git(folder.frozen, "add", "-A")
    git(folder.frozen, "commit", "-q", "-m", "moved")
    assert folder.check() == "fail: frozen_commit"


def test_a_price_file_changed_after_the_run_fails(folder: Folder) -> None:
    folder.runs([final_line(u) for u in GOOD])
    price_file(folder.root, max_cost_usd_per_task=0.6)
    assert folder.check() == "fail: price_hash"


@pytest.mark.parametrize(
    "header",
    [{"model": "other-model"}, {"price_source": "https://example.invalid/x"},
     {"price_read_on": "2026-12-02"}],
)  # fmt: skip
def test_a_price_file_unequal_to_the_trace_header_fails(
    folder: Folder, header: dict[str, object]
) -> None:
    folder.runs([final_line(u) for u in GOOD], header=header)
    assert folder.check() == "fail: price_header_mismatch at counted run 1"


def test_a_run_without_a_trace_header_fails(folder: Folder) -> None:
    folder.runs([final_line(u) for u in GOOD])
    (folder.out / f"{HIDDEN_TASK}2-1" / "trace.jsonl").write_bytes(b'{"event": "turn"}\n')
    assert folder.check() == "fail: run_header_missing at counted run 2"


def test_rates_that_differ_from_the_cited_source_fail(folder: Folder) -> None:
    folder.runs([final_line(u) for u in GOOD])
    got = checker.check(folder.out, folder.sha, expected_commit=folder.commit,
                        cited={**RATES, "output": 16.0}, cited_model=MODEL)  # fmt: skip
    assert got == "fail: price_rates_differ"


def test_a_price_model_other_than_the_cited_one_fails(folder: Folder) -> None:
    folder.runs([final_line(u) for u in GOOD])
    got = checker.check(folder.out, folder.sha, expected_commit=folder.commit, cited=RATES,
                        cited_model="claude-opus-5")  # fmt: skip
    assert got == "fail: price_model_not_cited"


def test_a_malformed_price_file_fails(folder: Folder) -> None:
    folder.price.write_bytes(b"{")
    folder.sidecar()
    folder.runs([final_line(u) for u in GOOD])
    assert folder.check() == "fail: price_malformed"


# ---- nothing from the records is printed ---------------------------------------------------


def test_no_fixture_text_reaches_the_output(folder: Folder) -> None:
    finals = [final_line(u) for u in GOOD]
    outcomes = []
    folder.runs(finals)
    outcomes.append(folder.check())
    finals[2] = final_line(usage(rd=0))
    for child in [c for c in folder.out.iterdir() if c.is_dir()]:
        for f in child.iterdir():
            f.unlink()
        child.rmdir()
    folder.runs(finals)
    outcomes.append(folder.check())
    for got in outcomes:
        for hidden in (HIDDEN_TASK, HIDDEN_TEXT, str(folder.root), SOURCE, MODEL):
            assert hidden not in got
    assert outcomes == [WAIVED, "fail: cache_read_zero at counted run 3"]
