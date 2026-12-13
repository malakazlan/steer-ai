"""D2 (step 4 design §4, 4c.5d part 2): what `LiveWorld` gives the step 4 go-live builder.

- `step4_uia_reads(task)`: the goal check on its own `DecideCalls` over the platform's goal
  provider, sharing the decide calls' switch and generations ([V2.113], packet 4c.5 A6); the
  live `read_editable`, `read_pattern_facts` and `read_raw_value`, each on the loop thread only.
- `act_checked` (A7): a gated act stopped by the pre-port checks (another thread, the window
  changed) is not delivered with a closed detail, never a raise.
- `Ports.watch` passes `full_hold` through to the world ports' watch (A8).

Step 4 stays off: `step4_ports` still refuses, `LIVE_STEPS` is still {3}.
"""

from __future__ import annotations

import dataclasses
import threading
from collections.abc import Callable
from typing import Any

import pytest

from steerai.action.dispositions import Delivery
from steerai.errors import ErrorCode, SteerError
from steerai.loop2.consent import GoalRow
from steerai.loop2.decide_port import Reply
from steerai.loop2.gate_key import ERROR_BEFORE_SEND, GateKeys
from steerai.loop2.live_world import LIVE_STEPS, LiveWorld, act_checked, step4_ports
from steerai.loop2.loop import ActResult, Dispatch, PortInterrupted, TokenUsage
from steerai.world.watch import SUBMIT_GUARD_S, HeldWatch
from tests.loop2.test_live_world import _world
from tests.loop2.world_fakes import FIELD, GO, act, act_result, task

ROW = GoalRow(
    verb="click", commit="send", role="Button", name="Send", text="hi", text_from="request"
)
SERVES = '{"verdicts": [{"n": 1, "verdict": "serves"}]}'
_KEYS = GateKeys(lambda _action, _target: "key")
"""The task's armed key object at step 4 (never armed here: the checks stop the act first)."""


def _reads(world: LiveWorld) -> Any:  # Any: the Step4UiaReads under test
    return world.step4_uia_reads(task())


def test_step_4_stays_off() -> None:
    assert frozenset({3}) == LIVE_STEPS
    world, _ = _world()
    with pytest.raises(NotImplementedError):
        step4_ports(world)


# ---- A6: the goal check on its own calls -------------------------------------------------------


def test_the_goal_check_calls_the_goal_provider_never_the_decide_provider() -> None:
    world, platform = _world()
    platform.goal_answer = SERVES
    checked = _reads(world).goal_check(ROW)
    assert checked.verdict == "serves"
    assert len(platform.goal_prompts) == 1
    assert platform.prompts == []  # the decide provider was not called


def test_the_goal_calls_share_the_decide_calls_switch_and_generations() -> None:
    """A6: `calls_goal._interrupted` is the decide calls' switch and the generations object is
    the same one."""
    world, _ = _world()
    world.ports(task())
    _reads(world)
    goal, decide = world.goal_calls, world.decide_calls
    assert goal is not decide
    assert goal._interrupted == decide._interrupted == world.interrupted
    assert goal._generations is decide._generations


def test_a_kill_stops_the_goal_check_before_any_call() -> None:
    world, platform = _world()
    platform.monitor.killed = True
    with pytest.raises(PortInterrupted):
        _reads(world).goal_check(ROW)
    assert platform.goal_prompts == []


def test_a_late_goal_reply_after_a_kill_is_dropped_and_moves_the_shared_generation() -> None:
    world, platform = _world()
    started, release = threading.Event(), threading.Event()

    def slow(system: list[str], blocks: list[str]) -> Reply:
        started.set()
        release.wait(5)
        return Reply(SERVES, "end_turn", TokenUsage(1, 1))

    platform.goal_call = slow
    generations = world._config.generations
    before = generations.current()

    def kill_once_started() -> None:
        started.wait(5)
        platform.monitor.killed = True

    killer = threading.Thread(target=kill_once_started)
    killer.start()
    try:
        with pytest.raises(PortInterrupted):
            _reads(world).goal_check(ROW)
    finally:
        release.set()
        killer.join(5)
    assert generations.current() != before  # a decide reply in flight is stale too


def test_the_live_goal_provider_uses_the_goal_timeout_and_one_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """[V2.113] (d): the goal client is built with GOAL_TIMEOUT_S and GOAL_MAX_RETRIES (no
    request is sent: the client is a stand-in)."""
    import anthropic  # noqa: PLC0415 - the SDK's module, patched

    from steerai.loop2 import live_world  # noqa: PLC0415
    from steerai.loop2.prompt_inputs import GOAL_MAX_RETRIES, GOAL_TIMEOUT_S  # noqa: PLC0415

    built: dict[str, object] = {}

    class Client:
        def __init__(self, **kwargs: object) -> None:
            built.update(kwargs)

    monkeypatch.setattr(anthropic, "Anthropic", Client)
    call = live_world.WindowsPlatform().goal_provider()
    assert callable(call)
    assert built == {"timeout": GOAL_TIMEOUT_S, "max_retries": GOAL_MAX_RETRIES}


# ---- the live reads: loop thread only -------------------------------------------------------


@pytest.mark.parametrize("call", ["read_editable", "read_pattern_facts", "read_raw_value"])
def test_the_step_4_reads_refuse_another_thread(call: str) -> None:
    world, _ = _world()
    reads = _reads(world)
    seen: list[BaseException] = []

    def elsewhere() -> None:
        try:
            getattr(reads, call)(FIELD)
        except SteerError as exc:
            seen.append(exc)

    other = threading.Thread(target=elsewhere)
    other.start()
    other.join(timeout=5.0)
    assert [getattr(e, "message", "") for e in seen] == ["wrong_thread"]


def _elsewhere(run: Callable[[], object]) -> list[str]:
    """`run` on another thread; the messages of the SteerErrors it raised."""
    seen: list[str] = []

    def call() -> None:
        try:
            run()
        except SteerError as exc:
            seen.append(exc.message)

    other = threading.Thread(target=call)
    other.start()
    other.join(timeout=5.0)
    return seen


@pytest.mark.parametrize("call", ["read_editable", "read_pattern_facts", "read_raw_value"])
def test_no_uia_or_window_read_runs_off_the_loop_thread(
    call: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """LW-12: the thread is checked before the window read and before the world read."""
    world, platform = _world()
    reads = _reads(world)
    called: list[object] = []
    monkeypatch.setattr(world.world, call, called.append)
    before = platform.identity_reads
    assert _elsewhere(lambda: getattr(reads, call)(FIELD)) == ["wrong_thread"]
    assert called == []
    assert platform.identity_reads == before


def test_an_off_thread_act_makes_no_window_read() -> None:
    world, platform = _world()
    ports = world.ports(task())
    before = platform.identity_reads
    assert _elsewhere(lambda: ports.act(_sent("R0"))) == ["wrong_thread"]
    assert platform.identity_reads == before


@pytest.mark.parametrize("call", ["read_pattern_facts", "read_raw_value"])
def test_the_step_4_verdict_reads_refuse_a_changed_window(call: str) -> None:
    """[V2.214] (3), WIN-01: as the act port, the bound window is read first; a window that
    is not the bound one raises `window_changed` (a port error: no verdict)."""
    world, platform = _world()
    reads = _reads(world)
    platform.identity = dataclasses.replace(platform.identity, pid=1)  # type: ignore[type-var]
    with pytest.raises(SteerError, match="window_changed"):
        getattr(reads, call)(FIELD)


@pytest.mark.parametrize("call", ["read_editable", "read_pattern_facts", "read_raw_value"])
def test_the_step_4_reads_go_to_the_world_ports(call: str, monkeypatch: pytest.MonkeyPatch) -> None:
    world, _ = _world()
    seen: list[object] = []

    def read(element: object) -> str:
        seen.append(element)
        return "read"

    monkeypatch.setattr(world.world, call, read)
    assert getattr(_reads(world), call)(FIELD) == "read"
    assert seen == [FIELD]


# ---- A7: a gated act stopped before the port ---------------------------------------------------


def _sent(risk: str) -> Dispatch:
    return Dispatch(act("click", target=3), GO.runtime_id, "Button", "Go", risk, None)  # type: ignore[arg-type]  # a Risk literal


def _changed() -> None:
    raise SteerError(ErrorCode.APP_CRASHED, "window_changed")


@pytest.mark.parametrize("risk", ["R2", "R3"])
@pytest.mark.parametrize("stop", ["window_changed", "wrong_thread", "bug"])
def test_a_gated_act_stopped_before_the_port_is_not_delivered(risk: str, stop: str) -> None:
    calls: list[Dispatch] = []

    def check() -> None:
        if stop == "window_changed":
            _changed()
        if stop == "wrong_thread":
            raise SteerError(ErrorCode.PERCEPTION_DEGRADED, "wrong_thread")
        raise TypeError("bug")

    result = act_checked(calls.append, _sent(risk), checks=check, keys=_KEYS)  # type: ignore[arg-type]  # never called
    assert calls == []
    assert result.delivery is Delivery.NOT_DELIVERED
    assert result.action.evidence["detail"] == ERROR_BEFORE_SEND
    assert result.action.steps == []
    assert result.read_back is None


def test_a_window_change_keeps_its_taxonomy_code_in_the_evidence() -> None:
    result = act_checked(_never, _sent("R2"), checks=_changed, keys=_KEYS)
    assert result.action.evidence == {
        "detail": ERROR_BEFORE_SEND,
        "error": "SteerError",
        "code": ErrorCode.APP_CRASHED.value,
    }


def _never(_dispatch: Dispatch) -> ActResult:
    raise AssertionError("the act port is never reached")


@pytest.mark.parametrize(("risk", "keys"), [("R0", True), ("R1", True), ("R2", False)])
def test_an_ungated_act_still_raises_the_pre_port_stop(risk: str, keys: bool) -> None:
    """Step 3 unchanged: with no key (step 3) or below R2, the stop raises as before."""
    with pytest.raises(SteerError, match="window_changed"):
        act_checked(_never, _sent(risk), checks=_changed, keys=_KEYS if keys else None)


def test_an_act_that_passes_the_checks_goes_to_the_port() -> None:
    done = act_result("click", Delivery.DELIVERED_VERIFIED)
    sent = _sent("R2")
    got: list[Dispatch] = []

    def port(dispatch: Dispatch) -> ActResult:
        got.append(dispatch)
        return done

    assert act_checked(port, sent, checks=lambda: None, keys=_KEYS) is done
    assert got == [sent]


def test_the_live_act_port_checks_the_window_before_the_port() -> None:
    world, platform = _world()
    ports = world.ports(task())
    platform.identity = dataclasses.replace(platform.identity, pid=1)  # type: ignore[type-var]
    with pytest.raises(SteerError, match="window_changed"):
        ports.act(_sent("R0"))


# ---- A8: the live watch passes full_hold through ----------------------------------------------


def _enter() -> Dispatch:
    return Dispatch(
        act("press", target=2, key="Enter"),
        FIELD.runtime_id,
        "Edit",
        "Search",
        "R0",
        None,
        submit=True,
    )


def test_the_live_watch_passes_full_hold_through() -> None:
    world, _ = _world()
    ports = world.ports(task())
    before = ports.observe()
    clock: Callable[[], float] = world.clock
    start = clock()
    watched = ports.watch(before, _enter(), full_hold=True)
    assert isinstance(watched, HeldWatch)
    assert clock() - start >= SUBMIT_GUARD_S
    assert watched.final == len(watched.reads) - 1
    assert type(ports.watch(before, _enter())) is not HeldWatch


def test_the_live_watch_refuses_another_thread() -> None:
    world, _ = _world()
    ports = world.ports(task())
    before = ports.observe()
    seen: list[BaseException] = []

    def elsewhere() -> None:
        try:
            ports.watch(before, _enter(), full_hold=True)
        except SteerError as exc:
            seen.append(exc)

    other = threading.Thread(target=elsewhere)
    other.start()
    other.join(timeout=5.0)
    assert [getattr(e, "message", "") for e in seen] == ["wrong_thread"]
