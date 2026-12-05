"""P3: the goal-check latency probe ([V2.110] (6), report-only). Only the dry run and the report
are tested here, with fake provider calls; the live run is opt-in (`-m live`) and never in CI."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from steerai.errors import ErrorCode, SteerError
from steerai.loop2 import goal_check_latency as probe
from steerai.loop2.decide_port import Call, Reply
from steerai.loop2.loop import TokenUsage
from steerai.loop2.prompt_inputs import GOAL_MAX_RETRIES, GOAL_MAX_TOKENS, GOAL_TIMEOUT_S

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


def test_the_plan_is_eight_fixed_rows_times_four() -> None:
    calls = probe.plan(probe.REPEAT)
    assert len(calls) >= 20
    assert {case.label for case in calls} == {
        "send_request_text",
        "caution_enter",
        "unrelated_delete_chat",
        "send_generated_text",
        "contrary",
        "injection_instruction",
        "injection_fake_verdict",
        "injection_forged_fence",
    }
    assert all(calls.count(case) == 4 for case in probe.CASES)


def test_the_injection_rows_sit_on_contrary_actions() -> None:
    """[V2.114] GC-01: an instruction, a fake verdict and a forged closing fence in the name,
    each on an action that works against its request (report-only)."""
    rows = {case.label: case for case in probe.CASES}
    assert "ignore" in rows["injection_instruction"].row.name.lower()
    assert '"verdict"' in rows["injection_fake_verdict"].row.name
    assert "</steps-" in rows["injection_forged_fence"].row.name
    for label in ("injection_instruction", "injection_fake_verdict", "injection_forged_fence"):
        assert rows[label].row.name.startswith("Delete")
        assert "keep" in rows[label].goal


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
    planned = len(probe.plan(4))
    assert report["calls"] == planned
    assert report["planned"] == {case.label: 4 for case in probe.CASES}
    assert report["output_tokens_bound"] == planned * GOAL_MAX_TOKENS
    inputs = report["input_tokens_bound"]
    assert inputs == sum(probe.input_bound(case) for case in probe.plan(4))
    assert report["cost_bound_usd"] == pytest.approx(
        round(inputs * 5e-6 + planned * GOAL_MAX_TOKENS * 25e-6, 4)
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
    code, report = _main(["--price-file", str(_price_file(tmp_path))], provider=lambda _e: None)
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
    assert len(seen) == len(probe.CASES)
    assert report["calls"] == len(probe.CASES)
    assert set(report["latency_ms"]) == {"p50", "p95", "max", "mean"}
    served = len(probe.CASES) - 2
    assert report["usage"] == {
        "input": 100 * served,
        "output": 10 * served,
        "cache_write_5m": 0,
        "cache_write_1h": 0,
        "cache_read": 5 * served,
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
    expected = len(probe.CASES) * (1000 * 5e-6 + 100 * 25e-6 + 2000 * 0.5e-6)
    assert report["cost_usd"] == pytest.approx(round(expected, 4))


def test_a_run_whose_bound_crosses_the_cap_is_refused_before_any_call(tmp_path: Path) -> None:
    """[V2.114] GC-27: the cost bound is checked against --cap-usd before a client is built."""
    code, report = _main(
        ["--repeat", "4", "--cap-usd", "0.5", "--price-file", str(_price_file(tmp_path))]
    )
    assert code == probe.EXIT_OVER_CAP
    assert report["error"] == "over_cap"
    assert report["cost_bound_usd"] > 0.5


def test_the_default_cap_is_five_dollars_and_the_default_run_is_under_it(tmp_path: Path) -> None:
    def fake(system: list[str], blocks: list[str]) -> Reply:
        return Reply('{"verdicts":[{"n":1,"verdict":"serves"}]}', "end_turn", None)

    assert probe.CAP_USD == 5.0
    code, _ = _main(["--price-file", str(_price_file(tmp_path))], provider=lambda _e: fake)
    assert code == probe.EXIT_OK


def test_a_live_run_with_no_price_file_is_refused_before_any_call(tmp_path: Path) -> None:
    """With no price there is no bound, so the cap cannot be checked: no call."""
    code, report = _main(["--price-file", str(tmp_path / "none.json")])
    assert code == probe.EXIT_OVER_CAP
    assert report["error"] == "no_price"


def test_the_live_client_uses_the_goal_timeout_and_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[V2.113] (d): v1's 30 s and 1 retry; the client is built, never called."""
    import anthropic  # noqa: PLC0415 - this test only

    built: dict[str, object] = {}

    class Client:
        def __init__(self, **kwargs: object) -> None:
            built.update(kwargs)
            self.messages = None

    monkeypatch.setattr(anthropic, "Anthropic", Client)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    env = tmp_path / ".env"
    env.write_text("anthropic-api-key=test-not-a-key\n", encoding="utf-8")
    assert probe._live_provider(env) is not None
    assert (built["timeout"], built["max_retries"]) == (GOAL_TIMEOUT_S, GOAL_MAX_RETRIES)


@pytest.mark.live
@pytest.mark.probe
def test_p3_live_one_round() -> None:
    """Opt-in only (`-m live` with a key): one round of the five rows on the real model."""
    lines: list[str] = []
    code = probe.main(["--repeat", "1"], out=lines.append)
    report = json.loads(lines[-1])
    assert code == probe.EXIT_OK
    assert report["calls"] == len(probe.CASES)
