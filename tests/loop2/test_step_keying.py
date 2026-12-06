"""Packet 4c.4 A1-A5, A7 (PR 4c.4a): the runner, the controller and the prompts are keyed by the
task's step. No new behaviour: step 3 stays byte-identical (`test_step3_golden.py`,
`test_step3_pins.py`); step 4 gets its own tables, wording and versions where step 3's aliases
were read before."""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any, get_args

import pytest

from steerai.loop2 import controller, runner
from steerai.loop2.controller import ControllerError, decide, decision_shape
from steerai.loop2.decide_port import DecideCalls, Reply, TaskGenerations
from steerai.loop2.decision import Claim, Decision, SubgoalDoc, ValidateToken, validate
from steerai.loop2.history import ClaimResult
from steerai.loop2.live_world import LIVE_STEPS
from steerai.loop2.loop import (
    AuditView,
    ProofLine,
    ReadKind,
    Reason,
    StepPortsMismatchError,
    TaskOutcome,
    TurnView,
)
from steerai.loop2.prompt_inputs import make_audit, make_decide
from steerai.loop2.runner import run_task
from steerai.loop2.task import GoalSpan, Step, Subgoal
from steerai.loop2.verify import Readers, check_claim
from steerai.run import EXIT_USAGE
from tests.loop2.test_cli_v2 import Run
from tests.loop2.test_live_world import _world
from tests.loop2.test_step_flag import STEP4
from tests.loop2.world_fakes import (
    FIELD,
    GO,
    GOAL,
    TYPED_VALUE,
    World,
    act,
    decision,
    observed,
    report,
    task,
)


@pytest.fixture(autouse=True)
def _localappdata(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """As `test_cli_v2.py`: the default price file lives under LOCALAPPDATA."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))


UNLISTED = 999
"""A handle no listing issued: the claim is refused at both steps (`id_not_listed`), so the
runner never judges it, and only `not_in_step` tells the steps apart."""
CONTENT = Claim(subgoal="s1", kind="content_present", evidence=[UNLISTED])


def _content_turn() -> Decision:
    return decision(claims=[CONTENT], first=True)


def _ports_for(step: Step, world: World) -> Any:  # Any: the runner's Ports
    ports = world.ports()
    return dataclasses.replace(ports, step4=STEP4) if step == 4 else ports


# ---- A1: validate by the task's step, in the runner and in decide ----------------------------


@pytest.mark.parametrize(("step", "limited"), [(3, True), (4, False)])
def test_the_runner_validates_a_content_present_claim_by_the_tasks_step(
    step: Step, limited: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[object, list[ValidateToken]]] = []

    def spy(*args: Any, **kwargs: Any) -> list[ValidateToken]:  # Any: validate's own arguments
        tokens = validate(*args, **kwargs)
        seen.append((kwargs.get("step"), tokens))
        return tokens

    monkeypatch.setattr(runner, "validate", spy)
    world = World([_content_turn()])
    run_task(dataclasses.replace(task(), step=step), _ports_for(step, world))
    assert seen[0][0] == step
    assert ("not_in_step" in seen[0][1]) is limited
    assert "id_not_listed" in seen[0][1]


def _decide_once(step: Step, reply: Mapping[str, object]) -> tuple[list[str], Any]:
    """One `controller.decide` call at `step`: the system blocks sent and the result."""
    systems: list[list[str]] = []

    def ask(system: list[str], _user: list[str]) -> str:
        systems.append(system)
        return json.dumps(reply)

    result = decide(
        ask,
        task_goal=GOAL,
        subgoal_lines=['s1 closes=page commit=none: search; text="red shoes"'],
        action_log=[],
        subgoal_status=[("s1", "open")],
        window_title="Shop",
        listing_rows=[controller.ListingRow(0, '1 edit "Search"', handle=1)],
        listed_ids=frozenset({1}),
        first_turn=False,
        task_fence="f" * 16,
        known_subgoals={"s1": frozenset({"text"})},
        max_repairs=0,
        step=step,
    )
    return systems[0], result


CONTENT_REPLY = {"claims": [{"subgoal": "s1", "kind": "content_present", "evidence": [1]}]}


def test_decide_at_step_4_takes_a_content_present_claim_with_step_4_rules() -> None:
    system, (decision_, record) = _decide_once(4, CONTENT_REPLY)
    assert system[0] == controller.SYSTEM_RULES_S4
    assert [c.kind for c in decision_.claims] == ["content_present"]
    assert record.prompt_version == "controller-s4-1"


def test_decide_at_step_3_refuses_a_content_present_claim_under_controller_15() -> None:
    with pytest.raises(ControllerError) as refused:
        _decide_once(3, CONTENT_REPLY)
    assert "not_in_step" in refused.value.tokens
    assert refused.value.record is not None
    assert refused.value.record.prompt_version == "controller-15"


def test_decide_defaults_to_step_3() -> None:
    system, (_, record) = _decide_once(3, {"stop": "cannot"})
    assert system[0] == controller.SYSTEM_RULES
    assert record.prompt_version == controller.PROMPT_VERSION


# ---- A2: decision_shape by step --------------------------------------------------------------


@pytest.mark.parametrize(("step", "in_step"), [(3, False), (4, True)])
def test_decision_shape_says_in_step_by_the_step(step: Step, in_step: bool) -> None:
    shape = decision_shape(
        _content_turn(), known_subgoals=None, tokens=(), turn=1, attempt=0, step=step
    )
    assert [c["in_step"] for c in shape["claims"]] == [in_step]
    assert [a["in_step"] for a in shape["actions"]] == []


def test_decision_shape_reads_the_verb_table_by_step(monkeypatch: pytest.MonkeyPatch) -> None:
    """A verb in step 4 only is in step at 4 and not at 3 (the table is read, not the alias)."""
    keyed = {3: frozenset({"click"}), 4: frozenset()}
    monkeypatch.setattr(controller, "NOT_IN_STEP_VERBS_BY_STEP", keyed)
    turn = decision(act("click", target=GO.id), first=True)
    three = decision_shape(turn, known_subgoals=None, tokens=(), turn=1, attempt=0, step=3)
    four = decision_shape(turn, known_subgoals=None, tokens=(), turn=1, attempt=0, step=4)
    assert (three["actions"][0]["in_step"], four["actions"][0]["in_step"]) == (False, True)


@pytest.mark.parametrize(("step", "in_step"), [(3, False), (4, True)])
def test_the_turn_trace_shapes_the_decision_by_the_tasks_step(step: Step, in_step: bool) -> None:
    world = World([_content_turn()])
    records: list[dict[str, Any]] = []  # Any: JSON values
    ports = dataclasses.replace(
        _ports_for(step, world), turn_trace=lambda r: records.append(dict(r))
    )
    run_task(dataclasses.replace(task(), step=step), ports)
    shape = records[0]["decision"]
    assert [c["in_step"] for c in shape["claims"]] == [in_step]


# ---- A3: the step-limit refusal's subgoal by step --------------------------------------------


def test_the_step_limit_subgoal_is_read_from_the_steps_table(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keyed = {3: frozenset({"click"}), 4: frozenset()}
    monkeypatch.setattr(runner, "NOT_IN_STEP_VERBS_BY_STEP", keyed)
    turn = decision(act("click", target=GO.id), first=True)
    assert (runner._step_subgoal(turn, 3), runner._step_subgoal(turn, 4)) == ("s1", None)


# ---- A4: the prompts and their versions by step ---------------------------------------------


def _calls(sent: list[list[str]], reply: str) -> DecideCalls:
    def provider(system: list[str], blocks: list[str]) -> Reply:
        sent.append(system)
        del blocks
        return Reply(reply, "end_turn", None)

    return DecideCalls(
        provider,
        interrupted=lambda: None,
        generations=TaskGenerations(),
        late_error=lambda _token: None,
    )


def _view() -> TurnView:
    seen = observed(focus=FIELD.runtime_id)
    return TurnView(
        observed=seen, log=(), first_turn=True, handles={e.id: e.id for e in seen.snapshot.elements}
    )


@pytest.mark.parametrize(
    ("step", "rules"), [(3, controller.SYSTEM_RULES), (4, controller.SYSTEM_RULES_S4)]
)
def test_make_decide_sends_the_steps_rules(step: Step, rules: str) -> None:
    sent: list[list[str]] = []
    make_decide(_calls(sent, '{"stop": "blocked"}'), goal=GOAL, task_fence="pinfence01", step=step)(
        _view()
    )
    assert sent[0][0] == rules


def _audit_view() -> AuditView:
    seen = observed()
    lines: tuple[ProofLine, ...] = (
        (
            1,
            "page",
            "claim",
            "content_present",
            ("content_present", "claim"),
            ((1, "red shoes"),),
            None,
        ),
    )
    return AuditView(
        observed=seen, handles={e.id: e.id for e in seen.snapshot.elements}, proofs=lines
    )


@pytest.mark.parametrize(
    ("step", "rules", "version"),
    [(3, controller.AUDIT_RULES, "audit-6"), (4, controller.AUDIT_RULES_S4, "audit-s4-1")],
)
def test_make_audit_sends_the_steps_rules_and_records_its_version(
    step: Step, rules: str, version: str
) -> None:
    sent: list[list[str]] = []
    audit = make_audit(_calls(sent, "not json"), goal=GOAL, task_fence="pinfence01", step=step)
    with pytest.raises(ControllerError) as failed:
        audit(_audit_view())
    assert sent[0][0] == rules
    assert failed.value.record is not None
    assert failed.value.record.prompt_version == version


@pytest.mark.parametrize(
    ("step", "decide_version", "audit_version"),
    [(3, "controller-15", "audit-6"), (4, "controller-s4-1", "audit-s4-1")],
)
def test_the_live_header_names_the_steps_prompt_versions(
    step: Step, decide_version: str, audit_version: str
) -> None:
    world, _ = _world()
    header = world.header(dataclasses.replace(task(), step=step))
    assert (header["prompt_version"], header["audit_prompt_version"]) == (
        decide_version,
        audit_version,
    )
    assert header["intake_prompt_version"] == "intake-7"  # [V2.88] L6: one intake for both steps


@pytest.mark.parametrize(
    ("step", "rules"), [(3, controller.SYSTEM_RULES), (4, controller.SYSTEM_RULES_S4)]
)
def test_live_ports_decide_with_the_tasks_step(step: Step, rules: str) -> None:
    world, platform = _world()
    systems: list[list[str]] = []
    real = platform.reply

    def spy(system: list[str], blocks: list[str]) -> Reply:
        systems.append(system)
        return real(system, blocks)

    platform.reply = spy  # type: ignore[method-assign,assignment]  # the provider the ports use
    ports = world.ports(dataclasses.replace(task(), step=step))
    ports.decide(_view())
    assert systems[0][0] == rules


# ---- A5: the content_present read token ------------------------------------------------------


def test_the_read_kinds_name_content_present() -> None:
    assert "content_present" in get_args(ReadKind)


def test_a_subgoal_closed_by_content_present_reads_content_present_claim() -> None:
    page = Subgoal(
        id="s1", desc="results", params={"text": GoalSpan.of(GOAL, 20, 29)}, closes="page"
    )
    assert runner._read_token(page, "claim", "content_present") == ("content_present", "claim")
    assert runner._read_token(page, "claim", "navigated") == ("navigated", "claim")
    assert runner._read_token(page, "title", "navigated") == ("navigated", "title")


# ---- A7: the command line refuses a step its world cannot build ports for --------------------


def _never_run(_task: object, _ports: object) -> TaskOutcome:
    raise AssertionError("never run")


def test_step_4_without_live_step_4_ports_refuses_before_the_world(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr("steerai.loop2.cli.run_task", _never_run)
    run = Run(tmp_path)  # a test `ready` says step 4 is built; the world still builds step 3 only
    assert run("--step", "4") == EXIT_USAGE
    result = run.result()
    assert (result["status"], result["detail"]) == ("error", StepPortsMismatchError().args[0])
    assert "session" not in run.platform.calls  # no acquire_session
    assert run.platform.calls == []  # nothing built, nothing raised


def test_step_3_still_starts_with_the_live_world(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: list[int] = []

    def canned(task_: Any, _ports: object) -> TaskOutcome:  # Any: the CLI's Task
        seen.append(task_.step)
        return TaskOutcome(
            status="cannot", cause=Reason("controller_cannot"), dispatched=(), model_calls=1,
            strikes=(), tokens=10.0, cost_usd=0.0, wall_s=1.0,
        )  # fmt: skip

    monkeypatch.setattr("steerai.loop2.cli.run_task", canned)
    run = Run(tmp_path)
    run()
    assert seen == [3]
    assert "session" in run.platform.calls


def test_run_task_still_refuses_a_mismatch_itself() -> None:
    """The CLI's refusal is in front of the runner's own, which stays."""
    with pytest.raises(StepPortsMismatchError):
        run_task(dataclasses.replace(task(), step=4), World([]).ports())


# ---- review #524 (1): a content_present claim is never judged as a value claim at step 4 ------


def _typed_then_content_present() -> World:
    """A page subgoal whose param Steer typed into the search field, then a content_present claim
    citing that field with the param: judged as a value claim it would read back Steer's own text
    and close the subgoal ([V2.88] L10)."""
    subs = [SubgoalDoc(id="s1", desc="results", params={"text": "red shoes"}, closes="page")]
    claim = Claim(subgoal="s1", kind="content_present", evidence=[FIELD.id], param="text")
    return World(
        [
            Decision(subgoals=subs, actions=[act("type", target=FIELD.id, param="text")]),
            Decision(claims=[claim]),
        ],
        effects=[report("own_value")],
    )


def test_a_step_4_content_present_claim_on_the_typed_field_never_closes_its_subgoal() -> None:
    """4c.4b: routed to `claims.check_content`, where the typed words hold it back first."""
    world = _typed_then_content_present()
    outcome = run_task(dataclasses.replace(task(), step=4), _ports_for(4, world))
    assert ClaimResult("s1", "input_echo") in world.views[-1].log
    assert outcome.status != "done"
    assert world.audits == []  # never about to end done


@pytest.mark.parametrize("kind", ["content_present", "content_gone", "window", "file", "answer"])
def test_check_claim_refuses_a_kind_it_does_not_judge(kind: str) -> None:
    seen = observed()
    subgoal = Subgoal(
        id="s1", desc="results", params={"text": GoalSpan.of(GOAL, 20, 29)}, closes="page"
    )
    claim = Claim.model_validate(
        {"subgoal": "s1", "kind": kind, "evidence": [FIELD.id], "param": "text"}
    )
    readers = Readers(
        read_state=lambda _e, _w: True, read_value=lambda _e: None, fact_of=lambda _t: TYPED_VALUE
    )
    with pytest.raises(ValueError, match="content_present_unrouted"):
        check_claim(claim, subgoal, seen, seen, readers=readers)


@pytest.mark.parametrize("step", [3, 4])
def test_live_steps_names_exactly_the_steps_live_world_builds_step_4_ports_for(step: Step) -> None:
    """#524 review: the CLI's refusal reads `LIVE_STEPS`; it must agree with what `ports` builds
    (step 4 exactly when `Ports.step4` is set)."""
    world, _ = _world()
    ports = world.ports(dataclasses.replace(task(), step=step))
    assert (step in LIVE_STEPS) == ((step == 4) == (ports.step4 is not None))
