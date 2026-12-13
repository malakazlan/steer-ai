"""4c.4d3 (packet 4c.4d O1, O3-O6, O11, O12; [V2.171], [V2.172], [V2.176], [V2.186], [V2.188]):
the strict send verdict wired into the runner. A gated declared send gets the full hold; then,
in this order, one raw value read of the sent field, the pattern read of each candidate, and
the verdict once, stored by action key. Every R2 dispatch here is checked by the spy (E3)."""

from __future__ import annotations

import ast
import dataclasses
from pathlib import Path
from typing import Any, NoReturn

import pytest

from steerai.action.dispositions import ActionResult, Delivery
from steerai.errors import ErrorCode, SteerError
from steerai.loop2 import cli, ready, runner
from steerai.loop2._stub import PENDING_STEP
from steerai.loop2.decision import Claim, Decision
from steerai.loop2.gate_ledger import DispatchClose
from steerai.loop2.history import ClaimResult, Entered, LogEntry, Proven, ProvenHow, render
from steerai.loop2.loop import (
    Dispatch,
    RawValueRead,
    RiskVerdict,
    Step4Outcome,
    TaskOutcome,
    observer_scope,
)
from steerai.loop2.record import StartRefusal
from steerai.loop2.runner import _Run, run_task
from steerai.loop2.send_verdict import MIN_GUARD_MS, VERDICT_TOKENS, SendVerdict, send_verdict
from steerai.loop2.step4_endings import step4_ending
from steerai.loop2.task import Commit, GoalSpan, Subgoal
from steerai.loop2.turn_trace import closed
from steerai.loop2.wal import V2Ledger, WalError
from steerai.world.effects import Observed, ValueFact
from steerai.world.watch import HoldRead, Watched
from steerai.world.watch import watch as world_watch
from tests.loop2.step4_fakes import TASK_ID, Gate, gate_for, on_disk, r2_spy
from tests.loop2.step4_send_pages import (
    BUBBLE_TEXT,
    EMPTY_RAW,
    OLD,
    OLD_TEXT,
    SENT_REPORT,
    TOAST,
    composer,
    hold_of,
    send_gate,
    sent_with,
    thread_page,
    with_elements,
)
from tests.loop2.test_step3_commit_r1 import MESSAGE, REPLY, REPLY_GOAL
from tests.loop2.test_step4_caution_asks import _caution_enter
from tests.loop2.test_step4_gate_refusals import DECLARED_SEND, INNER_SEND, SEND_BUTTON, _typed_then
from tests.loop2.test_step4_send_ask import _restart, _results, _task
from tests.loop2.test_world_ports import _class_dispatch, _held_ports
from tests.loop2.world_fakes import World, act, held, report, task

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


# ---- W3 (O4, [V2.171] Q-C): not proven is terminal ---------------------------------------------


def _closes(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every effect close the runner writes, by outcome."""
    seen: list[str] = []
    real = DispatchClose.close_effect

    def close_effect(self: DispatchClose, outcome: str) -> None:
        seen.append(outcome)
        real(self, outcome)

    monkeypatch.setattr(DispatchClose, "close_effect", close_effect)
    return seen


def _not_proven(root: Path, how: str = "enter", **kw: Any) -> Gate:  # Any: `Gate` fields
    gate = send_gate(root, how, **kw)
    page = gate.world.screen
    gate.world.holds = [hold_of(page, page)]  # the bubble never appears
    return gate


@pytest.mark.parametrize("how", HOWS)
def test_a_send_not_proven_ends_send_not_confirmed_with_no_model_call_and_no_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    closes = _closes(monkeypatch)
    gate = _not_proven(tmp_path, how)
    run = _run(gate)
    outcome = _out(run)
    assert (outcome.status, outcome.reason) == ("blocked", "send_not_confirmed")
    assert outcome.send_outcome == "dispatched_not_confirmed"
    assert len(gate.world.views) == 2  # no model call after the dispatch
    assert [d.action.verb for d in gate.world.dispatched if d.risk == "R2"] == [
        "press" if how == "enter" else "click"
    ]  # no retry
    assert run.send_latched is True
    assert closes == ["delivered"]  # close_token of the final report, never the proven close
    gate.ledger.inner.close()
    assert isinstance(_restart(tmp_path), StartRefusal)  # unsettled: the next start is refused
    assert step4_ending(outcome.status, outcome.reason) == "not_safe"


def test_a_toast_shown_at_one_second_and_hidden_at_three_ends_not_proven(
    tmp_path: Path,
) -> None:
    """[V2.171] Q-A, packet §3 invariant 4: the extra-effect test runs over every read."""
    gate = send_gate(tmp_path)
    page = gate.world.screen
    sent = sent_with(page)
    reads = [
        HoldRead("full", SENT_REPORT, sent_with(page, TOAST), 1000),
        HoldRead("full", SENT_REPORT, sent, 3000),
        HoldRead("full", SENT_REPORT, sent, MIN_GUARD_MS),
    ]
    gate.world.holds = [held(reads)]
    run = _run(gate)
    assert (_out(run).status, _out(run).reason) == ("blocked", "send_not_confirmed")
    ((_, verdict),) = run.verdicts.values()
    assert "extra_effect" in verdict.tokens


# ---- W4 (O5, [V2.171] Q-E, [V2.172] (5)): proven continues -------------------------------------


@pytest.mark.parametrize("how", HOWS)
def test_a_proven_send_closes_done_ticks_its_subgoal_and_the_task_goes_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """The composer empties (the Enter table's row 2 would stop the task): the Enter table is
    skipped for a declared send, and the next decide is made."""
    closes = _closes(monkeypatch)
    gate = send_gate(tmp_path, how)
    gate.world.cleared[composer(how).runtime_id] = 2
    run = _run(gate)
    outcome = _out(run)
    assert outcome.reason != "unexpected_effect"
    assert len(gate.world.views) == 3  # the task went on to the next decide
    assert closes == ["delivered_verified"]
    assert outcome.send_outcome == "appeared"
    assert run.proven_how["s1"] == "send_verdict"
    assert Proven("s1", "send_verdict") in run.log
    assert not any(isinstance(r, Entered) for r in run.log)  # no Enter table row
    gate.ledger.inner.close()
    assert isinstance(_restart(tmp_path), V2Ledger)  # done: the next start is accepted


def test_a_task_whose_one_subgoal_is_the_proven_send_ends_done_with_the_send_read_line(
    tmp_path: Path,
) -> None:
    gate = send_gate(tmp_path)
    first = gate.world.decisions[0]
    gate.world.decisions[0] = first.model_copy(update={"subgoals": [REPLY[0]]})
    run = _Run(dataclasses.replace(_task(), goal="reply ok to the shop"), gate.full())
    outcome = run.go()
    assert (outcome.status, outcome.reason) == ("done", None)
    ((line,),) = [a.proofs for a in gate.world.audits]
    assert line[2:5] == ("send_verdict", "send_verdict", ("sent_text", "appeared"))
    assert len(gate.world.views) == 2  # the turn-start judgement closed it: no third call


# ---- W5 (O6, [V2.171] Q-F): a commit subgoal closes only through the verdict ------------------


SEND_CLAIM = Claim(subgoal="s1", kind="content_present", param="text", evidence=[84])


def _no_check(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """A spy that counts every claim check the runner could run on the send subgoal."""
    calls: list[int] = []

    def counted(*_args: object, **_kw: object) -> NoReturn:
        calls.append(1)
        raise AssertionError("no claim check on a send subgoal at step 4")

    for name in ("check_content", "check_claim"):
        monkeypatch.setattr(f"steerai.loop2.runner.{name}", counted)
    return calls


def test_a_claim_on_the_send_subgoal_before_any_dispatch_gets_no_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _no_check(monkeypatch)
    gate = send_gate(tmp_path)
    first = gate.world.decisions[0]
    early = SEND_CLAIM.model_copy(update={"evidence": [OLD_TEXT.id]})  # listed on that read
    gate.world.decisions[0] = first.model_copy(update={"claims": [early]})
    run = _run(gate)
    assert ClaimResult("s1", "no_record") in run.log
    assert calls == []
    assert _out(run).send_claims == 1


def test_a_claim_on_a_proven_send_subgoal_gets_the_stored_result_with_no_new_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _no_check(monkeypatch)
    gate = send_gate(tmp_path)
    gate.world.decisions.append(Decision(claims=[SEND_CLAIM]))
    run = _run(gate)
    assert [r for r in run.log if isinstance(r, Proven)] == [Proven("s1", "send_verdict")] * 2
    assert calls == []
    assert len(run.verdicts) == 1  # never computed again
    assert _out(run).send_claims == 1


def test_step_3_still_answers_standard_only_on_a_commit_subgoal() -> None:
    run = _Run(dataclasses.replace(task(), goal=REPLY_GOAL), _typed_then(DECLARED_SEND).ports())
    subgoal = Subgoal(
        id="s1", desc="reply", params={"text": GoalSpan.of(REPLY_GOAL, 6, 8)}, closes="page",
        commit="send",
    )  # fmt: skip
    run.subgoals = (subgoal,)
    assert run._refused(SEND_CLAIM, subgoal, "text", thread_page()) == "standard_only"


def _runner_tree() -> ast.Module:
    return ast.parse(Path(runner.__file__).read_text(encoding="utf-8"))


def _methods(tree: ast.Module) -> dict[str, ast.FunctionDef]:
    return {f.name: f for f in ast.walk(tree) if isinstance(f, ast.FunctionDef)}


def _calls_in(node: ast.AST, attr: str) -> list[ast.Call]:
    return [
        n
        for n in ast.walk(node)
        if isinstance(n, ast.Call) and getattr(n.func, "attr", None) == attr
    ]


def test_a_commit_subgoal_is_ticked_only_from_the_verdicts_proven_branch() -> None:
    """§8.8, packet §3 invariant 1: the only `_tick` with `send_verdict` is in `_send_proven`;
    `_send_proven` is called once, in `_sent_verdict`, after the not-proven branch that ends
    the task; the done close of a send record is written there alone."""
    methods = _methods(_runner_tree())
    for name, method in methods.items():
        for call in _calls_in(method, "_tick"):
            how = next(k.value for k in call.keywords if k.arg == "how")
            verdict = isinstance(how, ast.Constant) and how.value == "send_verdict"
            assert verdict == (name == "_send_proven"), name
    callers = [n for n, m in methods.items() if _calls_in(m, "_send_proven")]
    assert callers == ["_sent_verdict"]
    body = methods["_sent_verdict"].body
    guard = next(s for s in body if isinstance(s, ast.If))
    assert ast.unparse(guard.test) == "not verdict.proven"
    assert [ast.unparse(c.func) for c in _calls_in(guard, "_close_sent")] == ["self._close_sent"]
    assert body.index(guard) < next(i for i, s in enumerate(body) if _calls_in(s, "_send_proven"))
    done = [n for n, m in methods.items() if "DONE_SENT" in ast.unparse(m)]
    assert done == ["_send_proven"]


@pytest.mark.parametrize(("how", "commit"), [("claim", "send"), ("title", "send"),
                                             ("send_verdict", "none")])  # fmt: skip
def test_tick_closes_a_commit_subgoal_by_the_send_verdict_and_nothing_else(
    tmp_path: Path, how: ProvenHow, commit: Commit
) -> None:
    run = _Run(_task(), send_gate(tmp_path).full())
    subgoal = Subgoal(id="s1", desc="r", params={}, closes="page", commit=commit)
    with pytest.raises(AssertionError):
        run._tick(subgoal, how=how, at=thread_page())


# ---- W11 ([V2.172], [V2.176], [V2.186], #561): a kill, a port error, an internal fault -------


KILLS = [("watch", "unknown"), ("raw", "delivered"), ("pattern", "delivered"),
         ("after_raw", "delivered")]  # fmt: skip


@pytest.mark.parametrize(("at", "disk"), KILLS)
def test_a_kill_after_the_dispatch_gives_no_verdict_and_closes_by_the_close_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, at: str, disk: str
) -> None:
    """In the hold (the settle closes it `unknown`, which is the close token of an unread
    report), at the raw read, at a pattern read, or latched after the reads: no verdict, the
    kill's own ending, `send_outcome` unknown, the latch set, the record unsettled."""
    gate = send_gate(tmp_path, kill_on=at)
    spy = _spied(monkeypatch, gate)
    run = _run(gate)
    outcome = _out(run)
    assert (outcome.status, outcome.reason) == ("stopped", "killed")
    assert (spy.calls, run.verdicts) == ([], {})
    assert outcome.send_outcome == "unknown"
    assert run.send_latched is True
    gate.ledger.inner.close()
    assert [o for _p, o in on_disk(tmp_path)] == [disk]
    assert isinstance(_restart(tmp_path), StartRefusal)


@pytest.mark.parametrize("at", ["raw", "pattern"])
def test_a_port_error_at_a_verdict_read_gives_no_verdict_and_its_own_ending(
    tmp_path: Path, at: str
) -> None:
    gate = send_gate(tmp_path, raises={at: SteerError(ErrorCode.PERCEPTION_TIMEOUT, "read")})
    run = _run(gate)
    outcome = _out(run)
    assert (outcome.status, outcome.reason) == (
        "stopped",
        f"port_{ErrorCode.PERCEPTION_TIMEOUT.value}",
    )
    assert run.verdicts == {}
    assert outcome.send_outcome == "unknown"
    assert run.send_latched is True
    gate.ledger.inner.close()
    assert [o for _p, o in on_disk(tmp_path)] == ["delivered"]


def test_a_port_error_raised_by_the_hold_watch_gives_no_verdict_and_its_own_ending(
    tmp_path: Path,
) -> None:
    """[V2.205] (DW-04): the hold's own watch raises a `SteerError`: no verdict, the port's
    ending, `send_outcome` unknown, the latch set, the record unsettled, the restart refused."""
    gate = send_gate(tmp_path)
    ports = gate.full()
    plain = ports.watch

    def watch(before: Observed, sent: Dispatch, *, full_hold: bool = False) -> Watched:
        if full_hold:
            raise SteerError(ErrorCode.PERCEPTION_TIMEOUT, "hold read")
        return plain(before, sent, full_hold=full_hold)

    run = _Run(_task(), dataclasses.replace(ports, watch=watch))
    run.outcome = run.go()  # type: ignore[attr-defined]  # kept on the run for the test
    outcome = _out(run)
    assert (outcome.status, outcome.reason) == (
        "stopped",
        f"port_{ErrorCode.PERCEPTION_TIMEOUT.value}",
    )
    assert run.verdicts == {}
    assert outcome.send_outcome == "unknown"
    assert run.send_latched is True
    gate.ledger.inner.close()
    assert [o for _p, o in on_disk(tmp_path)] == ["unknown"]
    assert isinstance(_restart(tmp_path), StartRefusal)


@pytest.mark.parametrize(("branch", "refused"), [("proven", "delivered_verified"),
                                                 ("not_proven", "delivered")])  # fmt: skip
def test_a_refused_close_write_ends_wal_unavailable_and_the_line_and_ledger_agree(
    tmp_path: Path, branch: str, refused: str
) -> None:
    """[V2.205] (DW-05): the ledger refuses the close write of a held send, proven or not:
    `blocked/wal_unavailable`, the latch stays set, and the final line and the ledger agree on
    what was written: the refused close is counted once, nothing else is written (no settle
    writes `unknown` behind it), the record stays acting and the next start is refused."""
    gate = send_gate(tmp_path) if branch == "proven" else _not_proven(tmp_path)
    real = gate.ledger.close_record

    def close_record(record: Any, outcome: str) -> Any:  # Any: the ledger's own record type
        if outcome == refused:
            raise WalError("wal_unavailable", "disk full")
        return real(record, outcome)

    gate.ledger.close_record = close_record  # type: ignore[method-assign]  # the injected refusal
    run = _run(gate)
    outcome = _out(run)
    assert (outcome.status, outcome.reason) == ("blocked", "wal_unavailable")
    assert run.send_latched is True
    assert (outcome.ledger_errors, outcome.settle_failed) == (1, 0)
    assert not [e for e in gate.ledger.events if e.startswith("close:") or e == "settle"]
    gate.ledger.inner.close()
    assert on_disk(tmp_path) == [("acting", None)]
    assert isinstance(_restart(tmp_path), StartRefusal)


def _fails(*_args: object, **_kw: object) -> NoReturn:
    raise ValueError("the guard is below the watch's own guard: a wiring fault")


@pytest.mark.parametrize("fault", ["read", "verdict", "hold"])
@pytest.mark.usefixtures("injects_fault")
def test_any_other_fault_is_not_proven_counted_gate_internal_never_a_raise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    closes = _closes(monkeypatch)
    gate = send_gate(tmp_path, raises={"raw": RuntimeError("odd")} if fault == "read" else {})
    if fault == "verdict":
        monkeypatch.setattr("steerai.loop2.send_judge.send_verdict", _fails)
    ports = gate.full()
    if fault == "hold":  # a full hold that is not a `HeldWatch`: a wiring fault of the port
        plain = ports.watch

        def watch(before: Observed, sent: Dispatch, *, full_hold: bool = False) -> Watched:
            got = plain(before, sent, full_hold=full_hold)
            return Watched(got.report, got.after, None, None, got.timed_out)

        ports = dataclasses.replace(ports, watch=watch)
    run = _Run(_task(), ports)
    run.outcome = run.go()  # type: ignore[attr-defined]  # kept on the run for the test
    outcome = _out(run)
    assert (outcome.status, outcome.reason) == ("blocked", "send_not_confirmed")
    assert outcome.gate_internal == 1
    assert outcome.send_outcome == "dispatched_not_confirmed"
    assert run.verdicts == {}
    assert closes == ["delivered"]
    assert run.send_latched is True


# ---- W13 (O15, [V2.103] Q9): the stub moves to the 4c.5 live step 4 port builder -------------


def test_the_live_step_4_port_builder_is_a_module_level_stub_nothing_imports() -> None:
    from steerai.loop2 import live_world  # noqa: PLC0415 - the module under test

    assert PENDING_STEP["steerai.loop2.live_world.step4_ports"] == 4
    with pytest.raises(NotImplementedError):
        live_world.step4_ports(None)  # type: ignore[arg-type]  # never reaches its argument
    package = Path(runner.__file__).parent
    importers = []
    for path in package.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            imported = isinstance(node, ast.ImportFrom) and any(
                a.name == "step4_ports" for a in node.names
            )
            reached = isinstance(node, ast.Attribute) and ast.unparse(node).endswith(
                "live_world.step4_ports"
            )
            if imported or reached:
                importers.append(path.name)
    assert importers == []
    assert ready(4) is False


# ---- W6 (O11): the latch lifts only on a proven verdict --------------------------------------


def _traced(gate: Gate) -> tuple[_Run, list[dict[str, Any]]]:  # Any: JSON values
    records: list[dict[str, Any]] = []
    ports = dataclasses.replace(gate.full(), turn_trace=lambda r: records.append(dict(r)))
    run = _Run(_task(), ports)
    run.outcome = run.go()  # type: ignore[attr-defined]  # kept on the run for the test
    return run, records


def _verdict_facts(records: list[dict[str, Any]]) -> list[object]:  # Any: JSON values
    actions = [a for r in records for a in r["decision"]["actions"]]
    return [a["send_verdict"] for a in actions if "send_verdict" in a]


def test_a_proven_send_lifts_the_latch_and_the_trace_says_proven(tmp_path: Path) -> None:
    run, records = _traced(send_gate(tmp_path))
    assert run.send_latched is False
    assert _out(run).latch_lifted is True
    assert _verdict_facts(records) == ["proven"]
    assert all(closed(r) for r in records)


def test_a_send_not_proven_keeps_the_latch_and_the_trace_says_not_proven(tmp_path: Path) -> None:
    run, records = _traced(_not_proven(tmp_path))
    assert run.send_latched is True
    assert _out(run).latch_lifted is False
    assert _verdict_facts(records) == ["not_proven"]


@pytest.mark.parametrize("answer", ["no", "unanswered"])
def test_a_send_never_dispatched_keeps_the_latch(tmp_path: Path, answer: str) -> None:
    run = _run(send_gate(tmp_path, answers=[answer]))
    assert run.send_latched is True
    assert _out(run).latch_lifted is False


def test_free_text_typed_after_a_proven_send_latches_again(tmp_path: Path) -> None:
    gate = send_gate(tmp_path, "enter", act("type", target=MESSAGE.id, text="thanks", subgoal="s2"))
    run = _run(gate)
    assert _out(run).latch_lifted is True
    assert run.send_latched is True


# ---- W7 (O12, [V2.171] Q-D, [V2.172] (4)): one send per task ---------------------------------

CLICK_SEND = act("click", target=SEND_BUTTON.id, subgoal="s1", commit="send")


@pytest.mark.parametrize("later", ["click", "enter"])
def test_after_a_proven_send_any_later_declared_send_is_refused_done_already_before_any_ask(
    tmp_path: Path, later: str
) -> None:
    """Whatever its key: a click-send (a fresh key) and the same Enter again."""
    gate = send_gate(tmp_path, "enter", CLICK_SEND if later == "click" else DECLARED_SEND)
    run = _run(gate)
    outcome = _out(run)
    assert len(gate.asks) == 1
    assert len(gate.rows) == 1  # no second goal call
    assert gate.world.events.count("write") == 1  # no second ledger write
    assert [d.action.verb for d in gate.world.dispatched if d.risk == "R2"] == ["press"]
    assert outcome.sends_after_send == 1
    assert dict(outcome.refusals)["done_already"] == 1


def test_a_single_call_that_sent_nothing_keeps_its_retry_through_a_new_ask(
    tmp_path: Path,
) -> None:
    """[V2.172] (4), [V2.141] (3): the released record does not trip the one-send rule."""
    gate = send_gate(tmp_path, "enter", DECLARED_SEND, answers=["yes", "yes"])
    gate.world.results = _results(
        ActionResult(verb="press", delivery=Delivery.NOT_DELIVERED, code=ErrorCode.VERIFY_FAILED)
    )
    run = _run(gate)
    assert len(gate.asks) == 2
    assert _out(run).sends_after_send == 0
    assert _out(run).send_outcome == "appeared"


def test_the_one_send_refusal_comes_before_the_send_guards_exemption() -> None:
    source = ast.unparse(_methods(_runner_tree())["_classify"])
    assert source.index("_sent_already") < source.index("_send_guard")


# ---- W8 (O13, [V2.167], [V2.171] Q-H): shared keys once a proven send continues ---------------


@pytest.mark.parametrize("how", HOWS)
def test_a_caution_act_on_the_key_of_a_proven_send_is_answered_done(
    tmp_path: Path, how: str
) -> None:
    """[V2.172] note, checked: the key is the verb, the target's identity and the params, never
    the commit, so a click-send and a foreign-draft click on its button share a key, and an
    Enter-send and a query-caution Enter on its composer share one. On the runner's own
    ledger after a proven send, a caution act on that key is `done`."""
    gate = send_gate(tmp_path, how)
    run = _run(gate)
    assert _out(run).send_outcome == "appeared"
    if how == "click":
        caution, target = act("click", target=INNER_SEND.id, subgoal="s2"), INNER_SEND
    else:
        caution, target = act("press", key="Enter", subgoal="s2"), MESSAGE
    key = gate.ledger.key_for(caution, target, text=None)
    assert key in run.verdicts
    assert gate.ledger.admit(key, "R2", kind="caution") == "done"
    gate.ledger.inner.close()


@pytest.mark.parametrize("how", HOWS)
def test_after_a_proven_send_an_undeclared_act_on_its_target_is_never_asked(
    tmp_path: Path, how: str
) -> None:
    """On these pages the caution route never reaches the send's own target: the Send button is
    send class and the composer's Enter submits its form, so an undeclared act on either is
    refused `commit_undeclared` before any ask (O13's runner case, as reachable)."""
    later = (
        act("click", target=INNER_SEND.id, subgoal="s2")
        if how == "click"
        else act("press", key="Enter", subgoal="s2")
    )
    gate = send_gate(tmp_path, how, later)
    run = _run(gate)
    assert len(gate.asks) == 1
    assert dict(_out(run).refusals) == {"commit_undeclared": 1}
    assert len([d for d in gate.world.dispatched if d.risk == "R2"]) == 1


# ---- W9 (O10, [V2.116] GR-27, [V2.118] (12)): text left in the field --------------------------

FILLED_RAW = RawValueRead(raw_empty=False, fact=ValueFact(filled=True, digest="typed"))
UNREAD_RAW = RawValueRead(raw_empty=None, fact=None)


@pytest.mark.parametrize(
    ("case", "left"),
    [
        ("proven", 0),
        ("not_proven_cleared", 0),
        ("not_proven_filled", 1),
        ("not_proven_unread", "unknown"),
        ("declined", 1),
        ("killed_in_hold", "unknown"),
    ],
)
def test_a_step_4_ending_counts_the_send_text_left_in_its_field(
    tmp_path: Path, case: str, left: int | str
) -> None:
    kw: dict[str, Any] = {}  # Any: `Gate` fields
    if case == "declined":
        kw["answers"] = ["no"]
    if case == "killed_in_hold":
        kw["kill_on"] = "watch"
    gate = _not_proven(tmp_path, **kw) if case.startswith("not_") else send_gate(tmp_path, **kw)
    raws = {"filled": FILLED_RAW, "unread": UNREAD_RAW}
    for name, raw in raws.items():
        if case.endswith(name):
            gate.raw_values[MESSAGE.runtime_id] = raw
    outcome = _out(_run(gate))
    assert outcome.text_left_in_field == left


@pytest.mark.parametrize("how", HOWS)
def test_a_raw_value_read_on_another_identity_is_unread_and_the_send_not_proven(
    tmp_path: Path, how: str
) -> None:
    """[V2.196] (3): the read carries the identity it was made on; one made on another element
    is unread, so the composer is `composer_unreadable` and the text left is `unknown`."""
    gate = send_gate(tmp_path, how)
    field = composer(how)
    gate.raw_values[field.runtime_id] = dataclasses.replace(
        EMPTY_RAW, role=field.role, name=field.name, runtime_id=(9, 999)
    )
    run = _run(gate)
    ((_, verdict),) = run.verdicts.values()
    assert "composer_unreadable" in verdict.tokens
    outcome = _out(run)
    assert (outcome.status, outcome.reason) == ("blocked", "send_not_confirmed")
    assert outcome.text_left_in_field == "unknown"
    assert dict(outcome.verdict_tokens)["composer_unreadable"] == 1


def test_a_step_4_task_that_typed_no_send_text_does_not_count_it(tmp_path: Path) -> None:
    gate = gate_for(_caution_enter(report("navigated", carriers=["url_param"])), tmp_path)
    outcome = run_task(dataclasses.replace(task(), step=4, id=TASK_ID), gate.full())
    assert isinstance(outcome, Step4Outcome)
    assert outcome.text_left_in_field is None


# ---- W10 ([V2.173], [V2.174] (4)): a send subgoal declares that it closes the page ------------


@pytest.mark.parametrize("closes", ["value", "state"])
def test_a_send_subgoal_not_closing_the_page_is_refused_before_the_intake_and_any_act(
    tmp_path: Path, closes: str
) -> None:
    sub = REPLY[0].model_copy(
        update={"closes": closes, "field": "unnamed" if closes == "value" else None,
                "wanted": "on" if closes == "state" else None}
    )  # fmt: skip
    gate = send_gate(tmp_path)
    first = gate.world.decisions[0]
    gate.world.decisions[0] = first.model_copy(update={"subgoals": [sub]})
    run = _run(gate)
    assert gate.world.intakes == []  # all value or state: the intake would run (paid)
    assert gate.world.dispatched == []
    assert dict(_out(run).refusals)["commit_undeclared"] >= 1
    assert run.frozen is False


def test_step_3_never_refuses_that_declaration_by_this_rule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def never(*_args: object) -> NoReturn:
        raise AssertionError("step 3 reached the step 4 declaration rule")

    monkeypatch.setattr(_Run, "_send_declared", never)
    run = _Run(dataclasses.replace(task(), goal=REPLY_GOAL), _typed_then(DECLARED_SEND).ports())
    sub = REPLY[0].model_copy(update={"closes": "value", "field": "unnamed"})
    assert run._first_passes(Decision(subgoals=[sub])) in (True, False)


def test_a_commit_subgoal_closing_a_value_never_closes_on_a_value_read(tmp_path: Path) -> None:
    """[V2.174] (4), IA-09: frozen anyway (built with its subgoals), a send subgoal declared as
    closing a value takes no value claim and no auto proof: only the send verdict closes it."""
    gate = send_gate(tmp_path)
    run = _Run(_task(), gate.full())
    span = GoalSpan.of(REPLY_GOAL, 6, 8)
    run.subgoals = (
        Subgoal(id="s1", desc="reply", params={"text": span}, closes="value", commit="send",
                field="unnamed"),
    )  # fmt: skip
    run.frozen = True
    page = thread_page()
    run.handles.bind(page)
    run._claims([Claim(subgoal="s1", kind="value", param="text", evidence=[MESSAGE.id])], page)
    assert "s1" not in run.proven
    assert ClaimResult("s1", "no_record") in run.log


# ---- W12 (O16, [V2.184], [V2.186], #562): counting ---------------------------------------------


def test_every_token_of_a_not_proven_verdict_is_counted_and_none_reaches_history(
    tmp_path: Path,
) -> None:
    gate = send_gate(tmp_path)
    page = gate.world.screen
    reads = [
        HoldRead("full", SENT_REPORT, sent_with(page, TOAST), 1000),
        HoldRead("full", SENT_REPORT, page, MIN_GUARD_MS),
    ]
    gate.world.holds = [held(reads)]
    run = _run(gate)
    ((_, verdict),) = run.verdicts.values()
    assert verdict.tokens
    assert set(verdict.tokens) == set(verdict.final_tokens) | set(verdict.mid_tokens)
    assert dict(_out(run).verdict_tokens) == dict.fromkeys(verdict.final_tokens, 1)
    assert dict(_out(run).verdict_mid_tokens) == {"extra_effect": 1}  # the toast at 1 s
    sent_at = max(i for i, r in enumerate(run.log) if isinstance(r, LogEntry))
    later = [render(r) for r in run.log[sent_at:]]
    assert not [line for line in later for t in VERDICT_TOKENS if t in line.split(":")]
    assert len(gate.world.views) == 2  # and no model view after the dispatch at all
    line = cli._result(_out(run), task().budgets, {})
    step4 = line["step4"]
    assert step4["verdict_tokens"] == dict(sorted(dict.fromkeys(verdict.final_tokens, 1).items()))
    assert step4["verdict_mid_tokens"] == {"extra_effect": 1}


def test_an_extra_effect_on_the_final_read_is_counted_apart_from_a_mid_one(tmp_path: Path) -> None:
    """[V2.196] (3): the toast on the final read only counts in `verdict_tokens`, none mid."""
    gate = send_gate(tmp_path)
    page = gate.world.screen
    reads = [
        HoldRead("full", SENT_REPORT, sent_with(page), 1000),
        HoldRead("full", SENT_REPORT, sent_with(page, TOAST), MIN_GUARD_MS),
    ]
    gate.world.holds = [held(reads)]
    outcome = _out(_run(gate))
    assert dict(outcome.verdict_tokens)["extra_effect"] == 1
    assert outcome.verdict_mid_tokens == ()


def test_a_not_proven_verdict_counts_every_final_token_once(tmp_path: Path) -> None:
    """O16 (tester A32): each of several final tokens is counted, once."""
    gate = _not_proven(tmp_path)
    gate.raw_values[MESSAGE.runtime_id] = FILLED_RAW
    run = _run(gate)
    ((_, verdict),) = run.verdicts.values()
    assert len(verdict.final_tokens) >= 2
    assert dict(_out(run).verdict_tokens) == dict.fromkeys(verdict.final_tokens, 1)


def test_a_proven_send_counts_no_verdict_token(tmp_path: Path) -> None:
    outcome = _out(_run(send_gate(tmp_path)))
    assert (outcome.verdict_tokens, outcome.verdict_mid_tokens) == ((), ())


def test_a_latched_refusal_with_no_why_counts_no_none_key(tmp_path: Path) -> None:
    """#562 at its producer: `latched_high` is keyed by the rule that set the tier, and a rating
    with no rule adds no key (never "None")."""
    run = _Run(_task(), send_gate(tmp_path).full())
    run.subgoals = (Subgoal(id="s1", desc="r", params={}, closes="page"),)
    run.send_latched = True
    rated = RiskVerdict(risk="R2", why=None)
    target = thread_page().snapshot.elements[0]
    run._step4_refused(
        act("click", target=target.id, subgoal="s1"), target, thread_page(), rated,
        guard="latched", token="commit_undeclared", rated=rated,  # noqa: S106 - a refusal token
    )  # fmt: skip
    assert run.step4.latched_high == {}
    assert run.commit_guards == {"latched": 1}


@pytest.mark.parametrize("how", HOWS)
def test_a_send_not_proven_is_never_sent_again_even_with_a_resend_queued(
    tmp_path: Path, how: str
) -> None:
    """O4: no retry. The model's next Decision (a second declared send) is never decided on."""
    again = (
        DECLARED_SEND
        if how == "enter"
        else act("click", target=INNER_SEND.id, subgoal="s1", commit="send")
    )
    gate = send_gate(tmp_path, how, again, answers=["yes", "yes"])
    page = gate.world.screen
    gate.world.holds = [hold_of(page, page), hold_of(page, sent_with(page))]
    run = _run(gate)
    assert (_out(run).status, _out(run).reason) == ("blocked", "send_not_confirmed")
    assert len(gate.asks) == 1
    assert len([d for d in gate.world.dispatched if d.risk == "R2"]) == 1
