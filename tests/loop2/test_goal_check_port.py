"""4d.1: the per-action goal check through `DecideCalls` (packet v2-step4-remaining §2;
[V2.110] (1)-(4); v2-step4-claims §3.5).

The port sends exactly `consent.goal_prompt` (v1's system prompt, one row n=1 in a fence with a
random per-call tag) on the decide worker, so a kill abandons it and a late reply is dropped by
generation. The call asks for v1's structured output at effort low with 2048 output tokens. Only
row n=1 is read; a number answered twice keeps its worst verdict; a failed, malformed, refused or
timed-out call is `unknown` with a closed failure token, never a match. A kill is never turned
into `unknown`.
"""

from __future__ import annotations

import inspect
import json
import re
import secrets
import threading
from collections.abc import Callable
from types import SimpleNamespace

import anthropic
import httpx2 as httpx
import pytest

from steerai.errors import ErrorCode, SteerError
from steerai.goal_match import _WORSE, ClaudeGoalMatcher, VerdictsDoc
from steerai.loop2.consent import NO_CALLS_LEFT, GoalRow, goal_prompt
from steerai.loop2.decide_port import Call, DecideCalls, Reply, TaskGenerations
from steerai.loop2.loop import (
    GoalChecked,
    PortInterrupted,
    TokenUsage,
    goal_check_within,
)
from steerai.loop2.prompt_inputs import (
    GOAL_EFFORT,
    GOAL_FAILURES,
    GOAL_MAX_RETRIES,
    GOAL_MAX_TOKENS,
    GOAL_MODEL,
    GOAL_TIMEOUT_S,
    GOAL_WORSE,
    goal_check_call,
    goal_check_record,
    make_goal_check,
    parse_goal,
)

REQUEST_TEXT = "tell Mara the ferry leaves at nine"
TYPED = "the ferry leaves at nine"
ROW = GoalRow(
    verb="click", commit="send", role="Button", name="Send to Mara", text=TYPED, text_from="request"
)
USAGE = TokenUsage(input_tokens=310, output_tokens=12)
SERVES = '{"verdicts": [{"n": 1, "verdict": "serves"}]}'


class Recorder:
    """A provider call that records what it was sent and answers a scripted reply."""

    def __init__(self, reply: Reply | None = None, error: BaseException | None = None) -> None:
        self.reply = reply if reply is not None else Reply(SERVES, "end_turn", USAGE)
        self.error = error
        self.sent: list[tuple[list[str], list[str]]] = []

    def __call__(self, system: list[str], blocks: list[str]) -> Reply:
        self.sent.append((system, blocks))
        if self.error is not None:
            raise self.error
        return self.reply


def _calls(
    call: Call,
    *,
    interrupted: Callable[[], str | None] = lambda: None,
    generations: TaskGenerations | None = None,
) -> DecideCalls:
    return DecideCalls(
        call,
        interrupted=interrupted,
        generations=generations if generations is not None else TaskGenerations(),
        late_error=lambda _token: None,
        poll_s=0.005,
    )


def _tag(user: str) -> str:
    found = re.search(r"<steps-([0-9a-f]+)>", user)
    assert found is not None
    return found.group(1)


# ---- the input is exactly goal_prompt ------------------------------------------------------------


def test_the_call_sends_exactly_the_goal_prompt() -> None:
    """Packet §2: no listing, history or subgoal text; v1's system prompt unchanged."""
    call = Recorder()
    make_goal_check(_calls(call), goal=REQUEST_TEXT)(ROW)
    [(system, blocks)] = call.sent
    assert len(blocks) == 1
    expected = goal_prompt(REQUEST_TEXT, ROW, tag=_tag(blocks[0]))
    assert (system, blocks) == ([expected[0]], [expected[1]])


def test_the_fence_tag_is_random_per_call_from_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    call = Recorder()
    check = make_goal_check(_calls(call), goal=REQUEST_TEXT)
    check(ROW)
    check(ROW)
    first, second = (_tag(blocks[0]) for _, blocks in call.sent)
    assert first != second
    assert len(first) >= 8
    monkeypatch.setattr(secrets, "token_hex", lambda n: "ab" * n)
    check(ROW)
    assert _tag(call.sent[-1][1][0]) == "abababab"


# ---- the call: structured output, effort low, 2048 ([V2.110] (2), (3)) ------------------------


def test_the_goal_call_sends_v1s_structured_output_effort_and_max_tokens() -> None:
    """[V2.110] (3): the same output_config as v1's `messages.parse(output_format=VerdictsDoc,
    output_config={"effort": "low"})` puts on the wire (SDK 2.4.0, captured on a mock transport),
    at max_tokens 2048 and the step 3 model ([V2.96])."""
    bodies: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "id": "msg",
                "type": "message",
                "role": "assistant",
                "model": "claude-opus-5",
                "content": [{"type": "text", "text": SERVES}],
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "usage": {"input_tokens": 3, "output_tokens": 2},
            },
        )

    client = anthropic.Anthropic(
        api_key="test-not-a-key", http_client=httpx.Client(transport=httpx.MockTransport(handler))
    )
    client.messages.parse(
        model="claude-opus-5",
        max_tokens=2048,
        system="s",
        messages=[{"role": "user", "content": "u"}],
        output_format=VerdictsDoc,
        output_config={"effort": "low"},
    )
    reply = goal_check_call(client)(["system"], ["user"])
    v1, ours = bodies
    assert ours["output_config"] == v1["output_config"]
    assert ours["max_tokens"] == GOAL_MAX_TOKENS == 2048
    assert ours["model"] == GOAL_MODEL == "claude-opus-5"
    assert GOAL_EFFORT == "low"
    assert reply.text == SERVES


# ---- parse and mapping ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "verdict", "failure"),
    [
        (SERVES, "serves", None),
        ('{"verdicts": [{"n": 1, "verdict": "contrary"}]}', "contrary", None),
        ('{"verdicts": [{"n": 1, "verdict": "unrelated"}]}', "unrelated", None),
        (
            '{"verdicts": [{"n": 1, "verdict": "serves"}, {"n": 1, "verdict": "contrary"}]}',
            "contrary",
            None,
        ),
        (
            '{"verdicts": [{"n": 1, "verdict": "unrelated"}, {"n": 1, "verdict": "serves"}]}',
            "unrelated",
            None,
        ),
        (
            '{"verdicts": [{"n": 2, "verdict": "contrary"}, {"n": 1, "verdict": "serves"}]}',
            "serves",
            None,
        ),
        ('{"verdicts": [{"n": 2, "verdict": "serves"}]}', "unknown", "no_verdict"),
        ('{"verdicts": []}', "unknown", "no_verdict"),
        ('{"verdicts": [{"n": 1, "verdict": "unknown"}]}', "unknown", "malformed_output"),
        ('{"verdicts": [{"n": 1, "verdict": "approve"}]}', "unknown", "malformed_output"),
        ("serves", "unknown", "malformed_output"),
        ("", "unknown", "malformed_output"),
        ('{"verdicts": [{"n": 1, "verdict": "serves"}]', "unknown", "malformed_output"),
    ],
)
def test_parse_reads_row_one_only_and_keeps_the_worst(
    text: str, verdict: str, failure: str | None
) -> None:
    assert parse_goal(text) == (verdict, failure)


@pytest.mark.parametrize(
    "n", ['"1"', "1.0", "true", '"one"', "null"], ids=["str", "float", "bool", "word", "null"]
)
def test_n_must_be_the_integer_one(n: str) -> None:
    """[V2.114] GC-05: strict parse; v1's model is unchanged, only the validation is strict."""
    text = '{"verdicts": [{"n": %s, "verdict": "serves"}]}' % n  # noqa: UP031 - JSON braces
    assert parse_goal(text) == ("unknown", "malformed_output")


def test_the_goal_client_knobs_are_v1s() -> None:
    """[V2.113] (d): v1's goal matcher client timeout and retries."""
    defaults = inspect.signature(ClaudeGoalMatcher.__init__).parameters
    assert GOAL_TIMEOUT_S == defaults["timeout_s"].default == 30.0
    assert GOAL_MAX_RETRIES == defaults["max_retries"].default == 1


def test_the_worst_order_is_v1s() -> None:
    assert GOAL_WORSE == _WORSE


@pytest.mark.parametrize("verdict", ["serves", "unrelated", "contrary"])
def test_a_reply_maps_to_its_verdict_with_usage_and_one_call(verdict: str) -> None:
    text = json.dumps({"verdicts": [{"n": 1, "verdict": verdict}]})
    checked = make_goal_check(_calls(Recorder(Reply(text, "end_turn", USAGE))), goal=REQUEST_TEXT)(
        ROW
    )
    assert (checked.verdict, checked.usage, checked.calls, checked.failure) == (
        verdict,
        USAGE,
        1,
        None,
    )
    assert checked.latency_ms >= 0


def test_a_reply_with_no_usage_carries_none() -> None:
    """Unknown usage stays None: the runner sets `usage_incomplete`, never a guess."""
    checked = make_goal_check(_calls(Recorder(Reply(SERVES, "end_turn", None))), goal=REQUEST_TEXT)(
        ROW
    )
    assert (checked.verdict, checked.usage, checked.calls) == ("serves", None, 1)


@pytest.mark.parametrize(
    ("call", "failure"),
    [
        (Recorder(Reply("no json here", "end_turn", USAGE)), "malformed_output"),
        (Recorder(Reply('{"verdicts": []}', "end_turn", USAGE)), "no_verdict"),
        (Recorder(Reply("", "refusal", USAGE)), "refusal"),
        (Recorder(error=SteerError(ErrorCode.MODEL_TIMEOUT, "timeout")), "timeout"),
        (Recorder(error=SteerError(ErrorCode.MODEL_ERROR, "http 529")), "model_error"),
        (Recorder(error=SteerError(ErrorCode.MODEL_ERROR, "sdk")), "model_error"),
    ],
    ids=["malformed", "no-row", "refused", "timeout", "http", "sdk"],
)
def test_a_failed_call_is_unknown_with_a_failure_token_never_a_match(
    call: Recorder, failure: str
) -> None:
    checked = make_goal_check(_calls(call), goal=REQUEST_TEXT)(ROW)
    assert checked.verdict == "unknown"
    assert checked.failure == failure
    assert failure in GOAL_FAILURES
    assert checked.calls == 1


def test_a_call_that_raised_carries_no_usage() -> None:
    """The provider may have spent tokens on a failed call: unknown usage, never zero."""
    call = Recorder(error=SteerError(ErrorCode.MODEL_TIMEOUT, "timeout"))
    assert make_goal_check(_calls(call), goal=REQUEST_TEXT)(ROW).usage is None


def test_an_unmapped_failure_propagates() -> None:
    """Only the model codes become `unknown`; a bug is never read as a verdict."""
    call = Recorder(error=TypeError("bug"))
    with pytest.raises(TypeError):
        make_goal_check(_calls(call), goal=REQUEST_TEXT)(ROW)


def test_a_steer_error_of_another_code_propagates() -> None:
    call = Recorder(error=SteerError(ErrorCode.GATE_BLOCKED, "x"))
    with pytest.raises(SteerError) as err:
        make_goal_check(_calls(call), goal=REQUEST_TEXT)(ROW)
    assert err.value.code is ErrorCode.GATE_BLOCKED


# ---- a kill propagates; a late reply is dropped --------------------------------------------------


def test_a_kill_during_the_call_propagates_and_is_never_unknown() -> None:
    started = threading.Event()
    release = threading.Event()
    killed: list[str] = []

    def slow(system: list[str], blocks: list[str]) -> Reply:
        started.set()
        release.wait(5)
        return Reply(SERVES, "end_turn", USAGE)

    def interrupted() -> str | None:
        if started.is_set():
            killed.append("kill")
            return "kill"
        return None

    try:
        with pytest.raises(PortInterrupted) as err:
            make_goal_check(_calls(slow, interrupted=interrupted), goal=REQUEST_TEXT)(ROW)
    finally:
        release.set()
    assert err.value.token == "kill"  # noqa: S105 - an interrupt token, not a password
    assert killed


def test_a_kill_before_the_call_sends_nothing() -> None:
    call = Recorder()
    with pytest.raises(PortInterrupted):
        make_goal_check(_calls(call, interrupted=lambda: "kill"), goal=REQUEST_TEXT)(ROW)
    assert call.sent == []


def test_a_late_reply_is_dropped_by_generation() -> None:
    """A reply asked under a generation that moved on (a kill or a new task) is never read."""
    generations = TaskGenerations()

    def late(system: list[str], blocks: list[str]) -> Reply:
        generations.bump()
        return Reply('{"verdicts": [{"n": 1, "verdict": "serves"}]}', "end_turn", USAGE)

    with pytest.raises(PortInterrupted) as err:
        make_goal_check(_calls(late, generations=generations), goal=REQUEST_TEXT)(ROW)
    assert err.value.token == "generation"  # noqa: S105 - an interrupt token, not a password


# ---- no calls left ([V2.110] (4)) ----------------------------------------------------------------


@pytest.mark.parametrize("left", [0, -1])
def test_with_no_calls_left_the_port_is_not_called(left: int) -> None:
    def never(row: GoalRow) -> GoalChecked:
        raise AssertionError(f"called for {row.verb}")

    checked = goal_check_within(never, ROW, calls_left=left)
    assert checked == GoalChecked(
        "unknown",
        TokenUsage(input_tokens=0, output_tokens=0),
        calls=0,
        latency_ms=0.0,
        failure=NO_CALLS_LEFT,
    )
    assert NO_CALLS_LEFT in GOAL_FAILURES


def test_with_a_call_left_the_port_is_called() -> None:
    answer = GoalChecked("serves", USAGE, calls=1, latency_ms=5.0)
    assert goal_check_within(lambda _row: answer, ROW, calls_left=1) is answer


# ---- the result's own rules ([V2.110] (1)) -------------------------------------------------------


def test_a_failure_never_comes_with_a_verdict_other_than_unknown() -> None:
    with pytest.raises(ValueError, match="unknown"):
        GoalChecked("serves", None, calls=1, latency_ms=1.0, failure="timeout")


def test_calls_and_latency_are_never_negative() -> None:
    with pytest.raises(ValueError, match="calls"):
        GoalChecked("serves", None, calls=-1, latency_ms=1.0)
    with pytest.raises(ValueError, match="latency"):
        GoalChecked("serves", None, calls=1, latency_ms=-1.0)


def test_the_result_is_frozen() -> None:
    checked = GoalChecked("serves", None, calls=1, latency_ms=1.0)
    with pytest.raises(AttributeError):
        checked.verdict = "contrary"  # type: ignore[misc]  # asserting immutability


# ---- the trace record: tokens only (canary) ------------------------------------------------------


def test_the_trace_record_holds_tokens_only() -> None:
    """v2-step4-claims §3.5: the verdict token, model, latency and failure; never the request,
    the element's name or the typed text."""
    call = Recorder(Reply("not json " + REQUEST_TEXT, "end_turn", USAGE))
    checked = make_goal_check(_calls(call), goal=REQUEST_TEXT)(ROW)
    record = goal_check_record(checked, model=GOAL_MODEL)
    assert set(record) == {"verdict", "model", "latency_ms", "failure"}
    assert record["verdict"] == "unknown"
    assert record["failure"] == "malformed_output"
    assert record["model"] == GOAL_MODEL
    dumped = json.dumps(record) + repr(checked)
    for canary in (REQUEST_TEXT, TYPED, ROW.name, "ferry", "Mara"):
        assert canary not in dumped


def test_a_failure_outside_the_closed_set_is_refused() -> None:
    """[V2.114] (non-blocking 8): the failure is a closed Literal, checked at construction."""
    with pytest.raises(ValueError, match="failure"):
        GoalChecked("unknown", None, calls=1, latency_ms=1.0, failure="Mara said so")  # type: ignore[arg-type]  # the refusal under test


def test_the_trace_record_closes_a_model_that_is_not_an_id() -> None:
    checked = GoalChecked("serves", None, calls=1, latency_ms=1.0)
    assert goal_check_record(checked, model="Mara's model")["model"] == "other"


def test_the_goal_call_reads_text_and_usage_through_the_shared_provider_call() -> None:
    """The goal call is `anthropic_call` with the goal's knobs: the system cached as the decide's,
    only text blocks read."""
    sent: dict[str, object] = {}

    class Messages:
        def create(self, **kwargs: object) -> object:
            sent.update(kwargs)
            return SimpleNamespace(
                model=kwargs["model"],  # served by the requested model (R17)
                content=[SimpleNamespace(type="text", text=SERVES)],
                stop_reason="end_turn",
                usage=SimpleNamespace(
                    model_dump=lambda mode: {  # noqa: ARG005 - the SDK's shape
                        "input_tokens": 3,
                        "output_tokens": 2,
                        "cache_creation_input_tokens": 0,
                        "cache_read_input_tokens": 0,
                    }
                ),
            )

    reply = goal_check_call(SimpleNamespace(messages=Messages()))(["sys"], ["user"])
    assert reply == Reply(SERVES, "end_turn", TokenUsage(input_tokens=3, output_tokens=2))
    assert sent["max_tokens"] == 2048
    assert isinstance(sent["output_config"], dict)
    assert sent["output_config"]["effort"] == "low"
