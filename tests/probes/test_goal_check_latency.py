"""P3: the goal-check latency probe ([V2.110] (6), report-only). Only the dry run and the report
are tested here, with fake provider calls; the live run is opt-in (`-m live`) and never in CI."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from steerai.errors import ErrorCode, SteerError
from steerai.loop2.decide_port import Call, Reply
from steerai.loop2.loop import TokenUsage
from steerai.loop2.prompt_inputs import GOAL_MAX_TOKENS
from steerai.probes import goal_check_latency as probe

PRICE = {
    "model": "claude-opus-5",
    "source": "https://platform.claude.com/docs/en/about-claude/pricing",
    "read_on": "2026-11-15",
    "usd_per_million_tokens": {
        "input": 5.0,
        "output": 25.0,
        "cache_write_5m": 6.25,
        "cache_write_1h": 10.0,
        "cache_read": 0.5,
    },
    "max_cost_usd_per_task": 2.0,
}
"""A test price file: the shape `load_price` reads; the rates are this test's own."""


def _price_file(tmp_path: Path) -> Path:
    path = tmp_path / "price.json"
    path.write_text(json.dumps(PRICE), encoding="utf-8")
    return path


def _never(_env: Path) -> Call | None:
    raise AssertionError("a dry run built a client")


def _main(argv: list[str], provider: Callable[[Path], Call | None] = _never) -> tuple[int, dict]:  # type: ignore[type-arg]  # the report's JSON object
    lines: list[str] = []
    code = probe.main(argv, out=lines.append, provider=provider)
    [line] = lines
    return code, json.loads(line)


def test_the_plan_is_five_fixed_rows_times_four() -> None:
    calls = probe.plan(probe.REPEAT)
    assert len(calls) >= 20
    assert {case.label for case in calls} == {
        "send_request_text",
        "caution_enter",
        "unrelated_delete_chat",
        "send_generated_text",
        "contrary",
    }
    assert all(calls.count(case) == 4 for case in probe.CASES)


def test_the_rows_are_the_packets_kinds() -> None:
    rows = {case.label: case.row for case in probe.CASES}
    assert (rows["send_request_text"].name, rows["send_request_text"].text_from) == (
        "Send",
        "request",
    )
    assert (rows["caution_enter"].verb, rows["caution_enter"].name) == ("press", "Search")
    assert rows["unrelated_delete_chat"].name == "Delete chat"
    assert rows["send_generated_text"].text_from == "agent"


def test_a_repeat_below_one_is_refused() -> None:
    with pytest.raises(ValueError, match="repeat"):
        probe.plan(0)


def test_the_dry_run_prints_the_plan_and_a_cost_bound_without_a_client(tmp_path: Path) -> None:
    code, report = _main(["--dry-run", "--price-file", str(_price_file(tmp_path))])
    assert code == probe.EXIT_OK
    assert report["dry_run"] is True
    assert report["calls"] == 20
    assert report["planned"] == {case.label: 4 for case in probe.CASES}
    assert report["output_tokens_bound"] == 20 * GOAL_MAX_TOKENS
    inputs = report["input_tokens_bound"]
    assert inputs == sum(probe.input_bound(case) for case in probe.plan(4))
    assert report["cost_bound_usd"] == pytest.approx(
        round(inputs * 5e-6 + 20 * GOAL_MAX_TOKENS * 25e-6, 4)
    )
    assert report["input_cost_bound_usd"] == pytest.approx(round(inputs * 5e-6, 4))


def test_the_dry_run_with_no_price_file_says_unmeasured(tmp_path: Path) -> None:
    _, report = _main(["--dry-run", "--price-file", str(tmp_path / "none.json")])
    assert report["cost_bound_usd"] == "unmeasured: no price file"


def test_the_dry_run_prints_no_request_name_or_text(tmp_path: Path) -> None:
    lines: list[str] = []
    probe.main(["--dry-run", "--price-file", str(_price_file(tmp_path))], out=lines.append)
    printed = "\n".join(lines)
    for case in probe.CASES:
        assert case.goal not in printed
        if case.row.text is not None:
            assert case.row.text not in printed
    assert "Mara" not in printed
    assert "Discard" not in printed


def test_no_key_exits_without_a_call(tmp_path: Path) -> None:
    code, report = _main(["--price-file", str(tmp_path / "none.json")], provider=lambda _e: None)
    assert code == probe.EXIT_NO_KEY
    assert report == {"probe": probe.PROBE, "error": "no_api_key"}


def test_the_report_counts_latency_usage_verdicts_and_failures(tmp_path: Path) -> None:
    """A fake provider: the contrary row answers contrary, the Enter times out, the rest serve;
    one reply carries no usage."""
    seen: list[str] = []

    def fake(system: list[str], blocks: list[str]) -> Reply:
        user = blocks[0]
        seen.append(user)
        if "Discard draft" in user:
            return Reply('{"verdicts":[{"n":1,"verdict":"contrary"}]}', "end_turn", None)
        if '"press"' in user:
            raise SteerError(ErrorCode.MODEL_TIMEOUT, "timeout")
        return Reply(
            '{"verdicts":[{"n":1,"verdict":"serves"}]}',
            "end_turn",
            TokenUsage(input_tokens=100, output_tokens=10, cache_read=5),
        )

    code, report = _main(
        ["--repeat", "1", "--price-file", str(_price_file(tmp_path))],
        provider=lambda _env: fake,
    )
    assert code == probe.EXIT_OK
    assert len(seen) == 5
    assert report["calls"] == 5
    assert set(report["latency_ms"]) == {"p50", "p95", "max", "mean"}
    assert report["usage"] == {
        "input": 300,
        "output": 30,
        "cache_write_5m": 0,
        "cache_write_1h": 0,
        "cache_read": 15,
    }
    assert report["usage_missing"] == 2  # the timeout and the reply with no usage
    assert report["cost_usd"] == "incomplete: a call reported no usage"
    assert report["verdicts"]["contrary"] == {"contrary": 1}
    assert report["verdicts"]["caution_enter"] == {"unknown": 1}
    assert report["verdicts"]["send_request_text"] == {"serves": 1}
    assert report["failures"] == {"timeout": 1}
    printed = json.dumps(report)
    assert "Mara" not in printed
    assert "ferry" not in printed


def test_the_cost_is_each_category_times_its_rate(tmp_path: Path) -> None:
    def fake(system: list[str], blocks: list[str]) -> Reply:
        return Reply(
            '{"verdicts":[{"n":1,"verdict":"serves"}]}',
            "end_turn",
            TokenUsage(input_tokens=1000, output_tokens=100, cache_read=2000),
        )

    _, report = _main(
        ["--repeat", "1", "--price-file", str(_price_file(tmp_path))], provider=lambda _e: fake
    )
    expected = 5 * (1000 * 5e-6 + 100 * 25e-6 + 2000 * 0.5e-6)
    assert report["cost_usd"] == pytest.approx(round(expected, 4))


@pytest.mark.live
@pytest.mark.probe
def test_p3_live_one_round() -> None:
    """Opt-in only (`-m live` with a key): one round of the five rows on the real model."""
    lines: list[str] = []
    code = probe.main(["--repeat", "1"], out=lines.append)
    report = json.loads(lines[-1])
    assert code == probe.EXIT_OK
    assert report["calls"] == 5
