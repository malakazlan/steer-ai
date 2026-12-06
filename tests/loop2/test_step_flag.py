"""[V2.86] (4), [V2.88]: the step flag (PR 4a.3). Step 3 is the default everywhere; step 4 is
chosen by `Task.step`, refused at the command line while `ready(4)` is False, and builds its
wording beside step 3's by listed substitutions only. Nothing on the step 3 path changes: the
pins in `test_step3_pins.py` hold that."""

from __future__ import annotations

import dataclasses
import functools
import inspect
import json
from pathlib import Path
from typing import Any, Literal, NoReturn

import pytest

from steerai.loop2 import controller, ready
from steerai.loop2.claims import MAX_EVIDENCE
from steerai.loop2.cli import parse_v2
from steerai.loop2.decision import (
    CHECKED_KINDS,
    NOT_IN_STEP_VERBS,
    NOT_IN_STEP_VERBS_BY_STEP,
    STEP,
    STEP_KINDS,
    STEP_VERBS,
    ActionDoc,
    Claim,
    Decision,
    validate,
)
from steerai.loop2.loop import (
    Reason,
    Step4Ports,
    StepPortsMismatchError,
    TaskOutcome,
)
from steerai.loop2.record import Kind, V2Record
from steerai.loop2.runner import run_task
from steerai.loop2.task import Step, Task
from steerai.orchestrator.contracts import GateDecision, Risk
from steerai.orchestrator.ledger import Admission
from steerai.run import EXIT_USAGE, UsageError
from steerai.world.elements import Element
from steerai.world.model import Snapshot
from tests.loop2.test_cli_v2 import WHERE, Run
from tests.loop2.world_fakes import GO, World, act, decision, task

GOAL = "type Ada Lovelace as the full name"


@pytest.fixture(autouse=True)
def _localappdata(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """As `test_cli_v2.py`: `parse_v2` without `--price-file` reads LOCALAPPDATA, which a Linux
    CI runner does not set; every test here runs with its own."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))


# ---- the flag's default ----------------------------------------------------------------------


def test_a_task_is_step_3_unless_it_says_otherwise() -> None:
    assert task().step == 3
    assert dataclasses.replace(task(), step=4).step == 4
    assert [f.name for f in dataclasses.fields(Task)][-1] == "step"


def test_the_command_line_step_defaults_to_3_and_takes_only_3_or_4() -> None:
    assert parse_v2(WHERE).step == 3
    assert parse_v2([*WHERE, "--step", "4"]).step == 4
    for bad in ("5", "2", "x"):
        with pytest.raises(UsageError):
            parse_v2([*WHERE, "--step", bad])


def test_validate_and_build_prompt_default_to_step_3() -> None:
    for function in (validate, controller.build_prompt, controller.build_audit_prompt):
        assert inspect.signature(function).parameters["step"].default == 3
    for first in (True, False):
        assert controller._prompt_schema(first_turn=first) == controller._prompt_schema(
            first_turn=first, step=3
        )
    rows = [controller.ListingRow(0, '1 edit "Full name"', handle=1)]
    plain = controller.build_prompt(GOAL, [], [], [], "Profile", rows,
                                    task_fence="f" * 16, screen_fence="s" * 16)  # fmt: skip
    keyed = controller.build_prompt(GOAL, [], [], [], "Profile", rows,
                                    task_fence="f" * 16, screen_fence="s" * 16, step=3)  # fmt: skip
    assert plain == keyed


# ---- the command line refuses step 4 while it is not ready ------------------------------------


def test_step_4_refuses_at_the_command_line_while_ready_4_is_false(tmp_path: Path) -> None:
    assert ready(4) is False
    run = Run(tmp_path)
    run.deps = dataclasses.replace(run.deps, ready=ready)
    assert run("--step", "4") == EXIT_USAGE
    assert (run.result()["code"], run.result()["detail"]) == (None, "loop_v2_not_ready")
    assert "step 4" in run.stderr.getvalue()
    assert run.platform.calls == []  # nothing was built


def _canned(seen: list[Task]) -> Any:  # Any: a stand-in for `run_task`
    def fake(task_: Task, _ports: object) -> TaskOutcome:
        seen.append(task_)
        return TaskOutcome(
            status="cannot", cause=Reason("controller_cannot"), dispatched=(), model_calls=1,
            strikes=(), tokens=10.0, cost_usd=0.0, wall_s=1.0,
        )  # fmt: skip

    return fake


def test_the_run_header_records_step_3_and_its_prompt_versions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: list[Task] = []
    monkeypatch.setattr("steerai.loop2.cli.run_task", _canned(seen))
    run = Run(tmp_path)
    run()
    header = run.header()
    assert (header["step"], header["prompt_version"], header["audit_prompt_version"]) == (
        "3",
        "controller-15",
        "audit-6",
    )
    assert [t.step for t in seen] == [3]


def test_with_step_4_ready_the_task_and_header_carry_step_4(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The flag's plumbing only: a test `ready` says step 4 is built, and test deps say the world
    builds its ports (packet 4c.4 A7 refuses step 4 otherwise)."""
    seen: list[Task] = []
    monkeypatch.setattr("steerai.loop2.cli.run_task", _canned(seen))
    run = Run(tmp_path)
    run.deps = dataclasses.replace(run.deps, live_steps=frozenset({3, 4}))
    run("--step", "4")
    header = run.header()
    assert (header["step"], header["prompt_version"], header["audit_prompt_version"]) == (
        "4",
        "controller-s4-1",
        "audit-s4-1",
    )
    assert [t.step for t in seen] == [4]


# ---- the keyed tables -------------------------------------------------------------------------


def test_step_4_offers_content_present_and_step_3_does_not() -> None:
    assert STEP == 3
    assert "content_present" in STEP_KINDS[4]
    assert "content_present" not in STEP_KINDS[3]
    assert STEP_KINDS[4] == STEP_KINDS[3] | {"content_present"}
    assert STEP_VERBS[4] == STEP_VERBS[3]
    assert NOT_IN_STEP_VERBS_BY_STEP[4] == NOT_IN_STEP_VERBS_BY_STEP[3] == NOT_IN_STEP_VERBS
    assert STEP_KINDS[3] == CHECKED_KINDS


def test_validate_refuses_content_present_in_step_3_and_takes_it_in_step_4() -> None:
    claim = Claim(subgoal="s1", kind="content_present", evidence=[1], param="text")
    turn = Decision(claims=[claim])
    known = {"s1": frozenset({"text"})}
    kwargs: dict[str, Any] = {  # Any: validate's keyword arguments
        "listed_ids": frozenset({1}), "goal": GOAL, "first_turn": False, "known_subgoals": known,
    }  # fmt: skip
    assert validate(turn, **kwargs) == ["not_in_step"]
    assert validate(turn, **kwargs, step=3) == ["not_in_step"]
    assert validate(turn, **kwargs, step=4) == []


def test_the_step_4_schema_is_the_step_3_schema_plus_the_content_present_claim() -> None:
    for first in (True, False):
        three = controller._prompt_schema(first_turn=first, step=3)
        four = controller._prompt_schema(first_turn=first, step=4)
        assert "Claim_content_present" not in three["$defs"]
        added = four["$defs"].pop("Claim_content_present")
        assert added["properties"]["kind"] == {"const": "content_present"}
        refs = four["properties"]["claims"]["items"]["oneOf"]
        refs.remove({"$ref": "#/$defs/Claim_content_present"})
        assert four == three


def test_the_content_present_claim_cites_one_to_four_elements_and_names_its_param() -> None:
    """The CLAIM_FIELDS row, re-confirmed in 4b against V2 §7.1 (cited elements and the param's
    words) and [V2.88] L10 (the element's own name, which needs the element cited): evidence
    and param required, 1 to `MAX_EVIDENCE` ids (packet §3.1 rule 2)."""
    assert controller.CLAIM_FIELDS["content_present"] == (("evidence", "param"), ())
    for first in (True, False):
        variant = controller._prompt_schema(first_turn=first, step=4)["$defs"][
            "Claim_content_present"
        ]
        assert variant["required"] == ["subgoal", "kind", "evidence", "param"]
        evidence = variant["properties"]["evidence"]
        assert (evidence["minItems"], evidence["maxItems"]) == (1, MAX_EVIDENCE) == (1, 4)


# ---- the step 4 wording: listed substitutions only ----------------------------------------------


def test_the_prompt_versions_are_keyed_by_step() -> None:
    assert controller.PROMPT_VERSION_BY_STEP == {3: "controller-15", 4: "controller-s4-1"}
    assert controller.PROMPT_VERSION_BY_STEP[3] == controller.PROMPT_VERSION
    assert controller.AUDIT_PROMPT_VERSION_BY_STEP == {3: "audit-6", 4: "audit-s4-1"}
    assert controller.AUDIT_PROMPT_VERSION_BY_STEP[3] == controller.AUDIT_PROMPT_VERSION


def _applied(rules: str, substitutions: tuple[tuple[str, str], ...]) -> str:
    """The substitutions applied by plain replacement: shares no code with `_s4_rules`."""
    for old, _new in substitutions:
        assert rules.count(old) == 1, old
    return functools.reduce(lambda text, pair: text.replace(*pair), substitutions, rules)


def test_the_step_4_rules_differ_from_step_3_by_exactly_the_listed_substitutions() -> None:
    """The diff pin: step 4's wording is step 3's with the 4b substitutions and nothing else
    (their text is pinned in `test_step4_pins.py`); the repair legend is unchanged."""
    assert len(controller.S4_SUBSTITUTIONS) == 6  # [V2.108]: type the text of a send last
    assert len(controller.AUDIT_S4_SUBSTITUTIONS) == 1
    s4 = _applied(controller.SYSTEM_RULES, controller.S4_SUBSTITUTIONS)
    assert controller.SYSTEM_RULES_S4 == s4 != controller.SYSTEM_RULES
    audit = _applied(controller.AUDIT_RULES, controller.AUDIT_S4_SUBSTITUTIONS)
    assert controller.AUDIT_RULES_S4 == audit != controller.AUDIT_RULES
    assert controller.REPAIR_LEGEND_S4 == controller.REPAIR_LEGEND


def test_each_step_4_substitution_keeps_the_step_3_text_it_replaces_or_extends() -> None:
    """[V2.88] L6: step 4 adds to step 3's rules; only the step 3 limits it lifts are dropped:
    the old 'more than one' evidence bound, the 'only when the address or title' page sentence,
    the claim kinds without content_present and the typed-text option rule ([V2.100] (3))."""
    lifted = {
        "In this step it can be proven only when the address or title shows it; otherwise stop "
        "with blocked.",
        "- Claim a subgoal only with a kind code can check: state, value, navigated. If a "
        "subgoal can only be shown by another kind, stop with blocked.",
        "evidence_missing, too_much_evidence (none, or more than one), id_not_listed.",
        "option_evidence (an option of text you typed)",
    }
    for old, new in controller.S4_SUBSTITUTIONS:
        assert old in new or old in lifted, old
    for old, new in controller.AUDIT_S4_SUBSTITUTIONS:
        assert new.startswith(old)


def test_a_step_4_prompt_carries_the_step_4_rules_and_schema() -> None:
    rows = [controller.ListingRow(0, '1 edit "Full name"', handle=1)]
    system, _user = controller.build_prompt(
        GOAL, [], [], [], "Profile", rows, task_fence="f" * 16, screen_fence="s" * 16, step=4
    )
    assert system == [
        controller.SYSTEM_RULES_S4,
        json.dumps(controller._prompt_schema(first_turn=True, step=4), sort_keys=True),
    ]


def test_s4_rules_applies_each_substitution_once() -> None:
    assert controller._s4_rules("one two three", (("two", "2"),)) == "one 2 three"
    assert controller._s4_rules("one two", ()) == "one two"


@pytest.mark.parametrize(
    ("rules", "substitutions"),
    [
        ("one two three", (("four", "4"),)),  # missing
        ("two and two", (("two", "2"),)),  # twice
        ("one two", (("two", "2"), ("two", "2"))),  # gone after the first substitution
    ],
    ids=["missing", "twice", "consumed"],
)
def test_s4_rules_raises_when_an_old_text_is_missing_or_not_unique(
    rules: str, substitutions: tuple[tuple[str, str], ...]
) -> None:
    with pytest.raises(ValueError, match="s4_substitution"):
        controller._s4_rules(rules, substitutions)


# ---- run_task: the step and the step 4 ports agree ---------------------------------------------


def _never(*_args: object, **_kwargs: object) -> NoReturn:
    raise AssertionError("never called in 4a.3")


class _Ledger:
    """Every `Step4Ledger` call, never called."""

    def key_for(self, action: ActionDoc, element: Element, *, text: str | None) -> str:
        _never(action, element, text)

    def admit(self, key: str, risk: Risk, *, kind: Kind) -> Admission:
        _never(key, risk, kind)

    def done_kind(
        self, key: str, *, content: str | None
    ) -> tuple[str, Literal["model_fault", "limit"]]:
        _never(key, content)

    def write_ahead(
        self,
        *,
        action_key: str,
        subgoal: str,
        verb: str,
        role: str,
        before: Snapshot,
        decision: GateDecision,
        kind: Kind,
        content: str | None,
    ) -> V2Record:
        _never(action_key, subgoal, verb, role, before, decision, kind, content)

    def mark_acting(self, record: V2Record) -> V2Record:
        _never(record)

    def void(self, record: V2Record) -> V2Record:
        _never(record)

    def close_record(self, record: V2Record, outcome: str) -> V2Record:
        _never(record, outcome)

    def record_for(self, decision_id: str) -> V2Record:
        _never(decision_id)

    def settle_on_kill(self) -> int:
        _never()


class _NeverKey:
    armed = False

    def arm(self, record: V2Record, *, checked_at: float | None) -> None:
        _never(record, checked_at)

    def disarm(self) -> None:
        _never()


STEP4 = Step4Ports(
    ask=_never,
    goal_check=_never,
    ledger=_Ledger(),
    raise_window=_never,
    ask_wait_clock=_never,
    keys_released=_never,
    input_since_answer=_never,
    foreground=_never,
    same_foreground=_never,
    read_editable=_never,
    gate_key=_NeverKey(),
    read_pattern_facts=_never,
    read_raw_value=_never,
)


@pytest.mark.parametrize(("step", "with_step4"), [(4, False), (3, True)], ids=["4-none", "3-set"])
def test_run_task_refuses_a_step_that_disagrees_with_its_ports(
    step: Step, with_step4: bool
) -> None:
    world = World([decision(act("click", target=GO.id), first=True)])
    ports = world.ports()
    if with_step4:
        ports = dataclasses.replace(ports, step4=STEP4)
    with pytest.raises(StepPortsMismatchError, match="step_ports_mismatch"):
        run_task(dataclasses.replace(task(), step=step), ports)
    assert world.dispatched == []


def test_step_3_runs_with_no_step_4_ports_as_before() -> None:
    world = World([decision(act("click", target=GO.id), first=True)])
    ports = world.ports()
    assert ports.step4 is None
    outcome = run_task(task(), ports)
    assert outcome.reason != "step_ports_mismatch"
