"""[V2.106] (#528), [V2.103] Q2: text whose span is a param of a commit-declared subgoal is never
submitted as a query, whichever subgoal label the type or the submit names (by span, not by
label), and a submit under a commit-declared subgoal is never query class. In step 3 the submit
is refused as a step limit (`not_in_step`); a span shared by a search and a commit subgoal is
refused too and counted (`commit_span_shared`). One rule for both steps (`query.commit_text`)."""

from __future__ import annotations

import dataclasses

import pytest

from steerai.loop2.decision import ActionDoc, Decision, SubgoalDoc
from steerai.loop2.loop import Ports, TaskOutcome
from steerai.loop2.runner import run_task
from steerai.loop2.task import Task
from tests.loop2.test_step_flag import STEP4
from tests.loop2.world_fakes import (
    FIELD,
    GO,
    QUERY_PAGE,
    World,
    act,
    observed,
    report,
    task,
)

SEND_AND_SEARCH = [
    SubgoalDoc(id="s1", desc="send", params={"text": "red shoes"}, closes="page", commit="send"),
    SubgoalDoc(id="s2", desc="search", params={"text": "red shoes"}, closes="page"),
]
"""A send and a search sharing one span of the request."""
SEND_ONLY = [
    SubgoalDoc(id="s1", desc="send", params={"text": "red shoes"}, closes="page", commit="send")
]
SEND_AND_OTHER = [
    SubgoalDoc(id="s1", desc="send", params={"text": "red shoes"}, closes="page", commit="send"),
    SubgoalDoc(id="s2", desc="search", params={"text": "the shop"}, closes="page"),
]
"""A send and a search with spans that share nothing."""
SEARCH_ONLY = [SubgoalDoc(id="s2", desc="search", params={"text": "red shoes"}, closes="page")]


def _submit(how: str, subgoal: str) -> ActionDoc:
    if how == "enter":
        return act("press", key="Enter", subgoal=subgoal)
    return act("click", target=GO.id, subgoal=subgoal)


def _verb(how: str) -> str:
    return "press" if how == "enter" else "click"


def _world(subs: list[SubgoalDoc], typer: str, how: str, submitter: str) -> World:
    actions = [act("type", target=FIELD.id, param="text", subgoal=typer), _submit(how, submitter)]
    return World(
        [Decision(subgoals=subs, actions=actions)],
        effects=[report("own_value"), report("content_changed")],
        screen=observed(QUERY_PAGE, focus=FIELD.runtime_id),
    )


def _run(world: World, *, step: int = 3) -> TaskOutcome:
    ports: Ports = world.ports()
    the_task: Task = task()
    if step == 4:
        ports = dataclasses.replace(ports, step4=STEP4)
        the_task = dataclasses.replace(the_task, step=4)
    return run_task(the_task, ports)


def _refusals(outcome: TaskOutcome) -> dict[str, int]:
    return dict(outcome.refusals)


@pytest.mark.parametrize("submitter", ["s1", "s2"])
@pytest.mark.parametrize("how", ["enter", "click"])
def test_text_typed_under_a_commit_subgoal_is_never_submitted_at_r1(
    submitter: str, how: str
) -> None:
    """The four cases of #528: typed under the send, submitted under the send or the search."""
    world = _world(SEND_AND_SEARCH, "s1", how, submitter)
    outcome = _run(world)
    assert [d.action.verb for d in world.dispatched] == ["type"]
    assert _refusals(outcome).get("not_in_step") == 1


@pytest.mark.parametrize("how", ["enter", "click"])
def test_the_label_dodge_is_refused_by_span(how: str) -> None:
    """The send's text typed under the search subgoal and submitted under it: no label names the
    send, the span does."""
    world = _world(SEND_AND_SEARCH, "s2", how, "s2")
    outcome = _run(world)
    assert [d.action.verb for d in world.dispatched] == ["type"]
    assert _refusals(outcome).get("not_in_step") == 1


@pytest.mark.parametrize("typer", ["s1", "s2"])
def test_a_span_shared_by_a_search_and_a_send_is_counted(typer: str) -> None:
    outcome = _run(_world(SEND_AND_SEARCH, typer, "enter", "s2"))
    assert _refusals(outcome).get("commit_span_shared") == 1


def test_a_commit_span_no_search_shares_is_refused_and_not_counted_as_shared() -> None:
    world = _world(SEND_ONLY, "s1", "enter", "s1")
    outcome = _run(world)
    assert [d.action.verb for d in world.dispatched] == ["type"]
    assert _refusals(outcome).get("not_in_step") == 1
    assert "commit_span_shared" not in _refusals(outcome)


@pytest.mark.parametrize("how", ["enter", "click"])
def test_a_submit_under_a_commit_subgoal_is_never_query_class(how: str) -> None:
    """[V2.106] (1): the search's own text, submitted under the send's label."""
    world = _world(SEND_AND_OTHER, "s2", how, "s1")
    outcome = _run(world)
    assert [d.action.verb for d in world.dispatched] == ["type"]
    assert _refusals(outcome).get("not_in_step") == 1


@pytest.mark.parametrize("how", ["enter", "click"])
def test_a_search_with_no_commit_subgoal_is_still_a_query(how: str) -> None:
    """The control: nothing commit-declared, the same submit is an R1 query as before."""
    world = _world(SEARCH_ONLY, "s2", how, "s2")
    _run(world)
    sent = [(d.action.verb, d.risk) for d in world.dispatched]
    assert sent == [("type", "R0"), (_verb(how), "R1")]


@pytest.mark.parametrize("how", ["enter", "click"])
def test_a_search_beside_an_unrelated_send_is_still_a_query(how: str) -> None:
    """By span: a search whose span shares nothing with the send's is not blocked."""
    world = _world(SEND_AND_OTHER, "s2", how, "s2")
    _run(world)
    sent = [(d.action.verb, d.risk) for d in world.dispatched]
    assert sent == [("type", "R0"), (_verb(how), "R1")]


@pytest.mark.parametrize("typer", ["s1", "s2"])
def test_step_4_shares_the_rule(typer: str) -> None:
    """[V2.103] Q2: the same classification at step 4; nothing is dispatched past the type."""
    world = _world(SEND_AND_SEARCH, typer, "enter", "s2")
    outcome = _run(world, step=4)
    assert [d.action.verb for d in world.dispatched] == ["type"]
    assert _refusals(outcome).get("commit_span_shared") == 1


STATE_VERBS = ["expand", "collapse", "check", "uncheck", "select"]
"""[V2.99] (3): every activating verb with pending text present takes the submit rule on a
target that is not a field or a state-set role (the Button beside the field)."""


@pytest.mark.parametrize("typer", ["s1", "s2"])
@pytest.mark.parametrize("verb", STATE_VERBS)
def test_every_activating_verb_beside_the_field_is_refused(verb: str, typer: str) -> None:
    world = World(
        [
            Decision(
                subgoals=SEND_AND_SEARCH,
                actions=[
                    act("type", target=FIELD.id, param="text", subgoal=typer),
                    act(verb, target=GO.id, subgoal="s2"),
                ],
            )
        ],
        effects=[report("own_value"), report("content_changed")],
        screen=observed(QUERY_PAGE, focus=FIELD.runtime_id),
    )
    outcome = _run(world)
    assert [d.action.verb for d in world.dispatched] == ["type"]
    assert _refusals(outcome).get("not_in_step") == 1


def test_a_focus_beside_the_field_never_reaches_the_submit_rule() -> None:
    """A focus on a non-field is refused before the risk path (`focus_needs_field`, [V2.51] (1))
    and a focus on a field is never a submit (`NOT_A_SUBMIT`): nothing goes out past the type."""
    world = World(
        [
            Decision(
                subgoals=SEND_AND_SEARCH,
                actions=[
                    act("type", target=FIELD.id, param="text", subgoal="s2"),
                    act("focus", target=GO.id, subgoal="s2"),
                ],
            )
        ],
        effects=[report("own_value")],
        screen=observed(QUERY_PAGE, focus=FIELD.runtime_id),
    )
    outcome = _run(world)
    assert [d.action.verb for d in world.dispatched] == ["type"]
    assert _refusals(outcome) == {"focus_needs_field": 1}
