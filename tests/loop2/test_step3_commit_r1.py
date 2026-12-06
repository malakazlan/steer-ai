"""[V2.106] (#528) as [V2.108] narrows and widens it, one rule for steps 3 and 4: a send's text
never leaves by another route. A submit of text whose span is a send's is never a query, by
span whatever label the type or the submit used; a submit under any commit-declared subgoal is
never query class; while a send's text is pending only a type, a focus, a scroll or a wait goes
out (the quarantine, over the whole scope Document); an activation of an element named with
every word of a send param is refused (the target-name rule). The model sees `not_in_step` in
step 3; the rule is counted apart on step 4's outcome (`commit_guards`). An action other rules
already rated R2 keeps its own path (#530 CS-11: step 3 ends `commit_not_in_step`)."""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from steerai.loop2.commit_scan import scan_turns
from steerai.loop2.decision import ActionDoc, Decision, SubgoalDoc
from steerai.loop2.loop import Ports, Step4Outcome, TaskOutcome
from steerai.loop2.runner import _Run, run_task
from steerai.loop2.task import Task
from steerai.loop2.turn_trace import TURN_FACTS
from steerai.world.effects import Observed, ValueFact
from steerai.world.landmarks import Landmark
from tests.loop2.test_step_flag import STEP4
from tests.loop2.world_fakes import (
    FIELD,
    GO,
    QUERY_PAGE,
    World,
    act,
    element,
    observed,
    report,
    task,
)

SEND_AND_SEARCH = [
    SubgoalDoc(id="s1", desc="send", params={"text": "red shoes"}, closes="page", commit="send"),
    SubgoalDoc(id="s2", desc="search", params={"text": "red shoes"}, closes="page"),
]
"""A send and a search sharing one span of the request."""
SEND_AND_OTHER = [
    SubgoalDoc(id="s1", desc="send", params={"text": "red shoes"}, closes="page", commit="send"),
    SubgoalDoc(id="s2", desc="search", params={"text": "the shop"}, closes="page"),
]
"""A send and a search with spans that share nothing."""
DELETE_AND_SEARCH = [
    SubgoalDoc(id="s1", desc="delete", params={"text": "red shoes"}, closes="page",
               commit="delete"),
    SubgoalDoc(id="s2", desc="find", params={"text": "red shoes"}, closes="page"),
]  # fmt: skip
"""[V2.108]: find X, then delete X: the delete's param names a target, never sent text."""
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


def _run(world: World, *, step: int = 3, goal: str | None = None) -> TaskOutcome:
    ports: Ports = world.ports()
    the_task: Task = task()
    if goal is not None:
        the_task = dataclasses.replace(the_task, goal=goal)
    if step == 4:
        ports = dataclasses.replace(ports, step4=STEP4)
        the_task = dataclasses.replace(the_task, step=4)
    return run_task(the_task, ports)


_STEP_TOKEN = {3: "not_in_step", 4: "commit_undeclared"}
"""The refusal the model sees: step 3's step limit; at step 4 the commit refusal's (4c.4c1)."""


def _refusals(outcome: TaskOutcome) -> dict[str, int]:
    return dict(outcome.refusals)


def _guards(outcome: TaskOutcome) -> dict[str, int]:
    assert isinstance(outcome, Step4Outcome)
    return dict(outcome.commit_guards)


def _sent(world: World) -> list[str]:
    return [d.action.verb for d in world.dispatched]


# ---- the submit of a send's text (#528) ------------------------------------------------------


@pytest.mark.parametrize("submitter", ["s1", "s2"])
@pytest.mark.parametrize("how", ["enter", "click"])
def test_text_typed_under_a_commit_subgoal_is_never_submitted_at_r1(
    submitter: str, how: str
) -> None:
    """The four cases of #528: typed under the send, submitted under the send or the search."""
    world = _world(SEND_AND_SEARCH, "s1", how, submitter)
    outcome = _run(world)
    assert _sent(world) == ["type"]
    assert _refusals(outcome) == {"not_in_step": 1}


@pytest.mark.parametrize("how", ["enter", "click"])
def test_the_label_dodge_is_refused_by_span(how: str) -> None:
    """The send's text typed under the search subgoal and submitted under it: no label names the
    send, the span does."""
    world = _world(SEND_AND_SEARCH, "s2", how, "s2")
    outcome = _run(world)
    assert _sent(world) == ["type"]
    assert _refusals(outcome) == {"not_in_step": 1}


@pytest.mark.parametrize("typer", ["s1", "s2"])
def test_step_4_shares_the_rule_and_counts_a_shared_span(typer: str) -> None:
    world = _world(SEND_AND_SEARCH, typer, "enter", "s2")
    outcome = _run(world, step=4)
    assert _sent(world) == ["type"]
    assert _refusals(outcome) == {"commit_undeclared": 1}  # the step 4 token (4c.4c1)
    assert _guards(outcome) == {"span_shared": 1}


def test_a_send_span_no_search_shares_is_counted_as_span() -> None:
    """The send's text, submitted under a search whose own span shares nothing with it."""
    world = _world(SEND_AND_OTHER, "s1", "enter", "s2")
    outcome = _run(world, step=4)
    assert _sent(world) == ["type"]
    assert _guards(outcome) == {"span": 1}


@pytest.mark.parametrize("how", ["enter", "click"])
def test_a_submit_under_a_commit_subgoal_is_never_query_class(how: str) -> None:
    """[V2.106] (1): the search's own text, submitted under the send's label."""
    world = _world(SEND_AND_OTHER, "s2", how, "s1")
    outcome = _run(world)
    assert _sent(world) == ["type"]
    assert _refusals(outcome) == {"not_in_step": 1}


def test_a_shared_span_submitted_under_the_send_label_is_counted_as_subgoal() -> None:
    """#530 principal: the act's own subgoal declares the send, so the reason is `subgoal`,
    never `span_shared` (no span-shared cost is counted for it)."""
    world = _world(SEND_AND_SEARCH, "s1", "enter", "s1")
    records: list[dict[str, Any]] = [{"event": "run_header", "turn_facts": TURN_FACTS}]
    ports = dataclasses.replace(
        world.ports(), step4=STEP4, turn_trace=lambda r: records.append(dict(r))
    )
    outcome = run_task(dataclasses.replace(task(), step=4), ports)
    assert _guards(outcome) == {"subgoal": 1}
    assert scan_turns(records).span_shared_refusals == 0


def test_a_submit_under_a_commit_subgoal_label_is_counted_apart() -> None:
    """#530 CS-22: the `subgoal` reason has its own count."""
    outcome = _run(_world(SEND_AND_OTHER, "s2", "enter", "s1"), step=4)
    assert _guards(outcome) == {"subgoal": 1}


def test_find_then_delete_still_searches() -> None:
    """[V2.108]: the span rule is a send's only; searching for the thing to delete is normal."""
    world = _world(DELETE_AND_SEARCH, "s2", "enter", "s2")
    _run(world)
    assert [(d.action.verb, d.risk) for d in world.dispatched] == [("type", "R0"), ("press", "R1")]


@pytest.mark.parametrize("how", ["enter", "click"])
def test_a_submit_under_a_delete_label_is_still_never_query_class(how: str) -> None:
    world = _world(DELETE_AND_SEARCH, "s2", how, "s1")
    outcome = _run(world)
    assert _sent(world) == ["type"]
    assert _refusals(outcome) == {"not_in_step": 1}


@pytest.mark.parametrize("how", ["enter", "click"])
def test_a_search_with_no_commit_subgoal_is_still_a_query(how: str) -> None:
    """The control: nothing commit-declared, the same submit is an R1 query as before."""
    world = _world(SEARCH_ONLY, "s2", how, "s2")
    _run(world)
    assert [(d.action.verb, d.risk) for d in world.dispatched] == [
        ("type", "R0"),
        (_verb(how), "R1"),
    ]


@pytest.mark.parametrize("how", ["enter", "click"])
def test_a_search_beside_an_unrelated_send_is_still_a_query(how: str) -> None:
    """By span: a search whose span shares nothing with the send's is not blocked."""
    world = _world(SEND_AND_OTHER, "s2", how, "s2")
    _run(world)
    assert [(d.action.verb, d.risk) for d in world.dispatched] == [
        ("type", "R0"),
        (_verb(how), "R1"),
    ]


STATE_VERBS = ["expand", "collapse", "check", "uncheck", "select"]
"""[V2.99] (3): every activating verb with pending text present."""


@pytest.mark.parametrize("typer", ["s1", "s2"])
@pytest.mark.parametrize("verb", STATE_VERBS)
def test_every_activating_verb_beside_the_field_is_refused(verb: str, typer: str) -> None:
    actions = [act("type", target=FIELD.id, param="text", subgoal=typer),
               act(verb, target=GO.id, subgoal="s2")]  # fmt: skip
    world = World(
        [Decision(subgoals=SEND_AND_SEARCH, actions=actions)],
        effects=[report("own_value"), report("content_changed")],
        screen=observed(QUERY_PAGE, focus=FIELD.runtime_id),
    )
    outcome = _run(world)
    assert _sent(world) == ["type"]
    assert _refusals(outcome) == {"not_in_step": 1}


def test_a_focus_beside_the_field_never_reaches_the_submit_rule() -> None:
    """A focus on a non-field is refused before the risk path (`focus_needs_field`, [V2.51] (1))
    and a focus on a field is never a submit (`NOT_A_SUBMIT`): nothing goes out past the type."""
    actions = [act("type", target=FIELD.id, param="text", subgoal="s2"),
               act("focus", target=GO.id, subgoal="s2")]  # fmt: skip
    world = World(
        [Decision(subgoals=SEND_AND_SEARCH, actions=actions)],
        effects=[report("own_value")],
        screen=observed(QUERY_PAGE, focus=FIELD.runtime_id),
    )
    outcome = _run(world)
    assert _sent(world) == ["type"]
    assert _refusals(outcome) == {"focus_needs_field": 1}


# ---- #530 hunt: CS-01 the Enter's form scope, CS-04 an unseen field, CS-11 -------------------

NOTES = element(30, "Edit", "Notes", (9, 30), 1)
"""A second search field beside FIELD, under the same Document."""


def _two_fields() -> Observed:
    seen = observed([*QUERY_PAGE, NOTES], focus=FIELD.runtime_id)
    roles = {FIELD.runtime_id: "searchbox", NOTES.runtime_id: "searchbox"}
    return dataclasses.replace(seen, aria_roles=roles)


def test_an_enter_on_a_search_field_sends_the_send_text_beside_it() -> None:
    """CS-01: implicit form submission sends every field of the form, so an Enter on a plain
    search field is a submit of the send's text beside it (`span`, not only the quarantine)."""
    world = World(
        [
            Decision(subgoals=SEND_AND_OTHER, actions=[act("type", target=FIELD.id, param="text")]),
            Decision(actions=[act("focus", target=NOTES.id, subgoal="s2")]),
            Decision(actions=[act("type", target=NOTES.id, param="text", subgoal="s2")]),
            Decision(actions=[act("press", key="Enter", subgoal="s2")]),
        ],
        effects=[
            report("own_value"),
            report("focus"),
            report("own_value"),
            report("content_changed"),
        ],
        screen=_two_fields(),
    )
    outcome = _run(world, step=4)
    assert _sent(world) == ["type", "focus", "type"]
    assert _guards(outcome) == {"span": 1}


def test_a_send_text_field_missing_from_a_partial_read_still_blocks_a_click() -> None:
    """CS-04: the typed field is kept pending but absent from an unstable read; a click beside
    where it was is a submit of its text, by its span."""
    partial = observed(QUERY_PAGE, focus=None)
    unseen = [e for e in partial.snapshot.elements if e.runtime_id != FIELD.runtime_id]
    snap = dataclasses.replace(partial.snapshot, elements=unseen, stable=False)
    world = World(
        [
            Decision(
                subgoals=SEND_AND_SEARCH, actions=[act("type", target=FIELD.id, param="text")]
            ),
            Decision(actions=[act("click", target=GO.id, subgoal="s2")]),
        ],
        effects=[report("own_value"), report("content_changed")],
        screen=observed(QUERY_PAGE, focus=FIELD.runtime_id),
        later=dataclasses.replace(partial, snapshot=snap),
    )
    outcome = _run(world, step=4)
    assert _sent(world) == ["type"]
    assert _guards(outcome) == {"span_shared": 1}


def test_a_submit_already_r2_still_ends_commit_not_in_step_in_step_3() -> None:
    """CS-11: on a field that is not a search field the Enter was R2 before [V2.106]; step 3
    keeps ending `commit_not_in_step` there at once, with no new refusal first."""
    actions = [act("type", target=FIELD.id, param="text"),
               act("press", key="Enter", subgoal="s2")]  # fmt: skip
    world = World(
        [Decision(subgoals=SEND_AND_SEARCH, actions=actions)],
        effects=[report("own_value"), report("content_changed")],
        screen=observed(QUERY_PAGE, focus=FIELD.runtime_id, searchbox=False),
    )
    outcome = _run(world)
    assert (outcome.status, outcome.reason) == ("blocked", "commit_not_in_step")
    assert "not_in_step" not in _refusals(outcome)
    assert _sent(world) == ["type"]


# ---- [V2.108] (1) the quarantine and (2) the target-name rule --------------------------------

FORM = element(40, "Group", "Compose", (9, 40), 1)
MESSAGE = element(41, "Edit", "Message", (9, 41), 40)
"""The composer, in its own container and form landmark."""
ICON = element(43, "Button", "", (9, 43), 1)
"""An unnamed icon button outside the composer's container and landmark."""
SUGGESTION = element(44, "ListItem", "Suggestion", (9, 44), 1)
SORT = element(45, "ComboBox", "Sort", (9, 45), 1)
"""A control that submits on change."""
CHIP = element(46, "Button", "ok \U0001f44d", (9, 46), 1)
"""A quick-reply chip."""
COMPOSE = [*QUERY_PAGE, FORM, MESSAGE, ICON, SUGGESTION, SORT, CHIP, NOTES]
REPLY_GOAL = "reply ok to the shop and look for red shoes"
REPLY = [
    SubgoalDoc(id="s1", desc="reply", params={"text": "ok"}, closes="page", commit="send"),
    SubgoalDoc(id="s2", desc="look", params={"text": "red shoes"}, closes="page"),
]


def _compose() -> Observed:
    seen = observed(COMPOSE, focus=MESSAGE.runtime_id)
    marks: dict[tuple[int, ...], Landmark | None] = {
        e.runtime_id: None for e in seen.snapshot.elements
    }
    marks[MESSAGE.runtime_id] = Landmark("form", FORM.runtime_id)
    marks[FORM.runtime_id] = Landmark("form", FORM.runtime_id)
    return dataclasses.replace(seen, landmarks=marks)


QUARANTINED = {
    "suggestion_click": act("click", target=SUGGESTION.id, subgoal="s2"),
    "choose_on_change": act("choose", target=SORT.id, option="Newest", subgoal="s2"),
    "icon_outside": act("click", target=ICON.id, subgoal="s2"),
    "key_tab": act("press", key="Tab", subgoal="s1"),
    "key_backspace": act("press", key="Backspace", subgoal="s1"),
}
"""[V2.109] (3): every key that is not typing, Backspace included (`Key` has no Delete)."""


@pytest.mark.parametrize("step", [3, 4])
@pytest.mark.parametrize("name", sorted(QUARANTINED))
def test_nothing_but_typing_goes_out_while_send_text_is_pending(name: str, step: int) -> None:
    world = World(
        [
            Decision(subgoals=REPLY, actions=[act("type", target=MESSAGE.id, param="text")]),
            Decision(actions=[QUARANTINED[name]]),
        ],
        effects=[report("own_value"), report("content_changed")],
        screen=_compose(),
    )
    outcome = _run(world, step=step, goal=REPLY_GOAL)
    assert _sent(world) == ["type"]
    assert _refusals(outcome) == {_STEP_TOKEN[step]: 1}
    if step == 4:
        assert _guards(outcome) == {"latched": 1}  # [V2.116]


def test_typing_focus_and_wait_still_go_out_while_send_text_is_pending() -> None:
    world = World(
        [
            Decision(subgoals=REPLY, actions=[act("type", target=MESSAGE.id, param="text")]),
            Decision(actions=[act("focus", target=NOTES.id, subgoal="s2")]),
            Decision(actions=[act("type", target=NOTES.id, param="text", subgoal="s2")]),
            Decision(actions=[act("wait", subgoal="s2")]),
        ],
        effects=[report("own_value"), report("focus"), report("own_value"), report("none")],
        screen=_compose(),
    )
    outcome = _run(world, goal=REPLY_GOAL)
    assert _sent(world) == ["type", "focus", "type", "wait"]
    assert "not_in_step" not in _refusals(outcome)


@pytest.mark.parametrize("step", [3, 4])
def test_a_chip_named_with_the_send_words_is_refused_with_nothing_typed(step: int) -> None:
    """[V2.108] (2): "ok 👍" still sends "ok"; no pending text is needed."""
    world = World(
        [Decision(subgoals=REPLY, actions=[act("click", target=CHIP.id, subgoal="s2")])],
        effects=[report("content_changed")],
        screen=_compose(),
    )
    outcome = _run(world, step=step, goal=REPLY_GOAL)
    assert _sent(world) == []
    assert _refusals(outcome) == {_STEP_TOKEN[step]: 1}
    if step == 4:
        assert _guards(outcome) == {"target_name": 1}


@pytest.mark.parametrize("step", [3, 4])
def test_free_text_is_send_text_while_a_send_is_declared(step: int) -> None:
    """#530 re-review: text typed with `text` has no span, so it cannot be told apart from a
    send's; while the task declares a send it is quarantined too (errs safe), counted apart."""
    world = World(
        [
            Decision(
                subgoals=REPLY,
                actions=[act("type", target=MESSAGE.id, text="ok", subgoal="s1")],
            ),
            Decision(actions=[act("click", target=ICON.id, subgoal="s2")]),
        ],
        effects=[report("own_value"), report("content_changed")],
        screen=_compose(),
    )
    outcome = _run(world, step=step, goal=REPLY_GOAL)
    assert _sent(world) == ["type"]
    assert _refusals(outcome) == {_STEP_TOKEN[step]: 1}
    if step == 4:
        assert _guards(outcome) == {"latched": 1}  # [V2.116]


def test_free_text_with_no_send_declared_is_not_quarantined() -> None:
    world = World(
        [
            Decision(
                subgoals=SEARCH_ONLY,
                actions=[act("type", target=FIELD.id, text="red shoes", subgoal="s2")],
            ),
            Decision(actions=[act("click", target=SUGGESTION.id, subgoal="s2")]),
        ],
        effects=[report("own_value"), report("content_changed")],
        screen=observed([*QUERY_PAGE, SUGGESTION], focus=FIELD.runtime_id),
    )
    _run(world)
    assert _sent(world) == ["type", "click"]


# ---- [V2.109] (1) the turn facts, (3) a retype -----------------------------------------------


def test_the_turn_trace_writes_the_commit_facts_only_where_they_apply() -> None:
    world = _world(SEND_AND_SEARCH, "s2", "enter", "s2")
    records: list[dict[str, Any]] = []  # Any: JSON values
    ports = dataclasses.replace(world.ports(), turn_trace=lambda r: records.append(dict(r)))
    outcome = run_task(task(), ports)
    assert (outcome.turn_trace_dropped, outcome.turn_trace_errors) == (0, 0)
    shape = records[0]["decision"]
    assert shape["subgoals"] == [
        {"closes": "page", "params": 1, "commit": "send"},
        {"closes": "page", "params": 1},
    ]
    typed, enter = shape["actions"]
    assert "submit" not in typed
    assert "commit_text" not in typed
    assert (enter["submit"], enter["commit_text"]) == (True, "span_shared")


def test_a_retype_replaces_the_pending_record_with_the_new_text() -> None:
    """[V2.109] (3): retyping through the type verb leaves one pending record for the field,
    holding the new text's digest and span, so the send checks bind to the corrected text."""
    subs = [SubgoalDoc(id="s1", desc="reply", params={"text": "ok", "alt": "the shop"},
                       closes="page", commit="send")]  # fmt: skip
    world = World(
        [
            Decision(subgoals=subs, actions=[act("type", target=MESSAGE.id, param="text")]),
            Decision(actions=[act("type", target=MESSAGE.id, param="alt")]),
        ],
        effects=[report("own_value"), report("own_value")],
        screen=_compose(),
    )
    ports = dataclasses.replace(world.ports(), fact_of=lambda text: ValueFact(True, text))
    run = _Run(dataclasses.replace(task(), goal=REPLY_GOAL), ports)
    run.go()
    assert [d.text for d in world.dispatched] == ["ok", "the shop"]
    (record,) = run.typed
    assert record.field == MESSAGE.runtime_id
    assert record.typed == ValueFact(True, "the shop")
    assert record.span is not None
    assert record.span.text == "the shop"
