"""4c.4d3 (packet 4c.4d O1, O3-O6, O11, O12; [V2.171], [V2.172], [V2.176], [V2.186], [V2.188]):
the strict send verdict wired into the runner. A gated declared send gets the full hold; then,
in this order, one raw value read of the sent field, the pattern read of each candidate, and
the verdict once, stored by action key. Every R2 dispatch here is checked by the spy (E3)."""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

import pytest

from steerai.loop2.loop import Step4Outcome, TaskOutcome, observer_scope
from steerai.loop2.runner import _Run
from steerai.loop2.send_verdict import MIN_GUARD_MS, SendVerdict, send_verdict
from steerai.world.watch import watch as world_watch
from tests.loop2.step4_fakes import TASK_ID, Gate, gate_for, r2_spy
from tests.loop2.step4_send_pages import (
    BUBBLE_TEXT,
    OLD,
    TOAST,
    hold_of,
    send_gate,
    sent_with,
    thread_page,
    with_elements,
)
from tests.loop2.test_step4_caution_asks import _caution_enter
from tests.loop2.test_step4_send_ask import _task
from tests.loop2.test_world_ports import _class_dispatch, _held_ports
from tests.loop2.world_fakes import World, report, task

pytestmark = pytest.mark.usefixtures("r2_spy")
_ = r2_spy  # the fixture, imported for `usefixtures`
HOWS = ("enter", "click")


def _run(gate: Gate) -> _Run:
    run = _Run(_task(), gate.full())
    run.outcome = run.go()  # type: ignore[attr-defined]  # kept on the run for the test
    return run


def _out(run: _Run) -> Step4Outcome:
    outcome: TaskOutcome = run.outcome  # type: ignore[attr-defined]  # set by `_run`
    assert isinstance(outcome, Step4Outcome)
    return outcome


class _Spy:
    """`send_judge.send_verdict`, counted, with its arguments kept and an event in the world's."""

    def __init__(self, gate: Gate) -> None:
        self.gate = gate
        self.calls: list[dict[str, Any]] = []  # Any: the verdict's keyword arguments
        self.real = send_verdict

    def __call__(self, *args: Any, **kw: Any) -> SendVerdict:  # Any: the verdict's arguments
        self.gate.world.events.append("verdict")
        self.calls.append(kw)
        return self.real(*args, **kw)


def _spied(monkeypatch: pytest.MonkeyPatch, gate: Gate) -> _Spy:
    spy = _Spy(gate)
    monkeypatch.setattr("steerai.loop2.send_judge.send_verdict", spy)
    return spy


# ---- W1 (O1): the full hold, the reads in order, the verdict once ----------------------------


@pytest.mark.parametrize("how", HOWS)
def test_a_gated_declared_send_is_held_in_full_and_judged_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    gate = send_gate(tmp_path, how)
    spy = _spied(monkeypatch, gate)
    run = _run(gate)
    assert gate.holds == [False, True]  # the type's own watch, then the send's full hold
    assert len(spy.calls) == 1
    ((subgoal, verdict),) = run.verdicts.values()
    assert subgoal == "s1"
    assert verdict.proven is True
    assert verdict.evidence == (BUBBLE_TEXT.runtime_id,)
    assert ("submit", 1, 1) in _out(run).watch_deadlines  # [V2.176]: a held submit, counted


@pytest.mark.parametrize("how", HOWS)
def test_the_reads_after_the_hold_run_in_the_ruled_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """[V2.186]: the hold, then ONE raw value read, then one pattern read per candidate, then
    the verdict once."""
    gate = send_gate(tmp_path, how)
    _spied(monkeypatch, gate)
    _run(gate)
    events = gate.world.events
    after = events[len(events) - 1 - events[::-1].index("act") :]
    assert [e for e in after if e in ("watch", "raw", "pattern", "verdict")] == [
        "watch",
        "raw",
        "pattern",
        "verdict",
    ]


def test_no_candidate_means_no_pattern_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = thread_page()
    gate = send_gate(tmp_path, holds=[hold_of(page, page)])
    spy = _spied(monkeypatch, gate)
    _run(gate)
    assert gate.reads == ["raw"]
    assert spy.calls[0]["patterns"] == {}


@pytest.mark.parametrize("how", HOWS)
def test_the_verdict_gets_the_observers_acted_element_and_scope_and_the_watchs_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """[V2.186], #561 re-review: `acted` and the scope Document are the values the observer was
    given; the guard is the watch's own (`MIN_GUARD_MS`, from `SUBMIT_GUARD_S`)."""
    gate = send_gate(tmp_path, how)
    spy = _spied(monkeypatch, gate)
    _run(gate)
    (kw,) = spy.calls
    sent = gate.world.dispatched[-1]
    acted, scope = observer_scope(gate.world.screen, sent, full_hold=True)
    assert kw["acted"] == sent.runtime_id == acted
    assert kw["scope_document"] == scope
    assert kw["guard_ms"] == MIN_GUARD_MS


def test_the_live_watch_gives_its_observer_the_same_acted_element_and_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The world adapter takes its observer's two facts from `observer_scope`, which the runner
    passes to the verdict."""
    ports, _, _, before = _held_ports()
    told: list[dict[str, Any]] = []  # Any: the watch's keyword arguments
    real = world_watch

    def watch(*args: Any, **kw: Any) -> Any:  # Any: the world watch's own signature
        told.append(kw)
        return real(*args, **kw)

    monkeypatch.setattr("steerai.loop2.world_ports.watch", watch)
    dispatch = _class_dispatch("submit")
    ports.watch(before, dispatch, full_hold=True)
    (kw,) = told
    assert (kw["acted"], kw["scope"]) == observer_scope(before, dispatch, full_hold=True)


def test_a_caution_act_and_an_ungated_act_are_not_held(tmp_path: Path) -> None:
    gate = gate_for(_caution_enter(report("navigated", carriers=["url_param"])), tmp_path)
    run = _Run(dataclasses.replace(task(), step=4, id=TASK_ID), gate.full())
    run.go()
    assert gate.holds == [False, False]
    assert run.verdicts == {}


# ---- W2 (O3): the verdict's before is the after-yes read --------------------------------------


EARLY = dataclasses.replace(
    BUBBLE_TEXT, id=79, runtime_id=(9, 79), parent_id=OLD.id, box=(0, 790, 100, 798)
)
"""A second text named the span inside the older message, arrived during the ask."""


def test_an_element_that_arrived_while_the_ask_was_open_is_neither_evidence_nor_an_effect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[V2.141] (2): the record's before is the read after the yes, so a toast and a message
    named the span that arrived during the ask are in the before: not evidence, not extra."""
    page = with_elements(thread_page(), EARLY, TOAST)
    gate = send_gate(tmp_path, holds=[hold_of(page, sent_with(page))])

    def arrived(world: World) -> None:
        world.screen = page

    gate.during_ask = arrived
    spy = _spied(monkeypatch, gate)
    run = _run(gate)
    ((_, verdict),) = run.verdicts.values()
    assert (verdict.tokens, verdict.evidence) == ((), (BUBBLE_TEXT.runtime_id,))
    record = spy.calls[0]
    assert record["patterns"].keys() == {BUBBLE_TEXT.runtime_id}
    assert EARLY in gate.ledger.befores[-1].elements
