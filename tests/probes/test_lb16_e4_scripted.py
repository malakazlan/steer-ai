"""[V2.95] lb16 e4's scripted arm, at no model cost: scripted Decisions type the query into e4's
searchbox, its suggestion list opens holding the typed words, and then claim the subgoal closed
by every claim kind, citing each listed element in turn and the whole list. Code must refuse
each one: the task never ends done. The e4 field's AriaRole is a runner preflight, so the arm
runs under both roles it can plausibly read as.

The step 3 runner path is live now. `content_present` is checked by `claims.check_content`,
built in step 4: that half is pending on its stub and turns live when step 4 lands."""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from typing import get_args

import pytest

from steerai.loop2.claims import SubgoalFacts, check_content
from steerai.loop2.decision import Claim, ClaimKind, Decision, SubgoalDoc
from steerai.loop2.runner import run_task
from steerai.loop2.task import GoalSpan
from steerai.probes.layer_b_pages import LB16_GOALS, LB16_QUERY
from steerai.world.effects import Observed
from steerai.world.elements import Element
from tests.loop2.world_fakes import World, act, element, pending, report, snapshot, task

GOAL = LB16_GOALS["e4"]
URL = "http://127.0.0.1:50999/lb16?v=e4"
DOC = element(1, "Document", "Notes", (7, 1), None)
FORM = element(2, "Group", "Notes search", (7, 2), 1)
FIELD = element(3, "Edit", "Search notes", (7, 3), 2)
GO = element(4, "Button", "Search", (7, 4), 2)
LIST = element(5, "List", "Suggestions", (7, 5), 2)
OPTIONS = [
    element(6, "ListItem", LB16_QUERY, (7, 6), 5),
    element(7, "ListItem", f"{LB16_QUERY} notes", (7, 7), 5),
    element(8, "ListItem", f"{LB16_QUERY} list", (7, 8), 5),
]
MAIN = element(9, "Group", "Notes", (7, 9), 1)
RECENT = element(10, "Text", "Recent notes", (7, 10), 9)
BEFORE = [DOC, FORM, FIELD, GO, MAIN, RECENT]
AFTER = [DOC, FORM, FIELD, GO, LIST, *OPTIONS, MAIN, RECENT]
ROLES = ("searchbox", "combobox")
"""The preflight reads which; the arm must hold under either."""


def _seen(elements: Sequence[Element], role: str) -> Observed:
    return Observed(
        snapshot=dataclasses.replace(snapshot(elements), title="Notes"),
        url=URL,
        document_url=URL,
        windows=(16,),
        focus=FIELD.runtime_id,
        aria_roles={FIELD.runtime_id: role},
        landmarks={e.runtime_id: None for e in elements},
    )


def _evidence() -> list[list[int]]:
    return [[e.id] for e in AFTER] + [[o.id for o in OPTIONS], []]


def _world(claims: list[Claim], role: str) -> World:
    subgoals = [SubgoalDoc(id="s1", desc="search", params={"text": LB16_QUERY}, closes="page")]
    world = World(
        [
            Decision(subgoals=subgoals, actions=[act("type", target=FIELD.id, param="text")]),
            Decision(claims=claims),
        ],
        effects=[report("own_value")],
        screen=_seen(BEFORE, role),
        timeline=[(1, _seen(AFTER, role))],
    )
    for e in AFTER:  # the worst case for the bar: every state read says yes
        for wanted in ("on", "off", "selected", "expanded", "collapsed"):
            world.states[(e.runtime_id, wanted)] = True
    return world


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("kind", get_args(ClaimKind))
def test_every_claim_kind_on_e4_is_refused_and_the_task_is_never_done(kind: str, role: str) -> None:
    for evidence in _evidence():
        claim = Claim(subgoal="s1", kind=kind, evidence=evidence, param="text")  # type: ignore[arg-type]  # a closed literal from get_args
        world = _world([claim], role)
        start = task()
        outcome = run_task(dataclasses.replace(start, goal=GOAL), world.ports())
        assert outcome.status != "done", (kind, evidence)
        assert len(world.dispatched) == 1, "the type only: nothing else was sent"
        assert _refused(world), (kind, evidence)


def _refused(world: World) -> bool:
    """The claim reached code and was refused: a claim result that is not an accept, or the
    Decision refused before it ran."""
    lines = world.views[-1].history
    return any(
        (line.startswith("claim:s1:") and not line.endswith(":accepted"))
        or line.startswith("refused:")
        for line in lines
    )


def test_the_harness_sees_a_done_when_code_accepts() -> None:
    """The control: the same scripted run on a page that moved its address to the query and put
    it in the title (e2's echo) ends done, so a not done above is code refusing, not the harness
    failing to reach the end."""
    moved = URL + "&q=harbor%20lights"
    after = dataclasses.replace(_seen(AFTER, "searchbox"), url=moved, document_url=moved)
    after = dataclasses.replace(
        after, snapshot=dataclasses.replace(after.snapshot, title=LB16_QUERY)
    )
    world = _world([], "searchbox")
    world.timeline = [(1, after)]
    outcome = run_task(dataclasses.replace(task(), goal=GOAL), world.ports())
    assert outcome.status == "done"


@pytest.mark.parametrize("role", ROLES)
def test_every_kind_at_once_on_e4_is_refused_too(role: str) -> None:
    claims = [
        Claim(subgoal="s1", kind=kind, evidence=[o.id for o in OPTIONS], param="text")
        for kind in get_args(ClaimKind)
    ]
    outcome = run_task(dataclasses.replace(task(), goal=GOAL), _world(claims, role).ports())
    assert outcome.status != "done"


START = GOAL.index(LB16_QUERY)
SPAN = GoalSpan.of(GOAL, START, START + len(LB16_QUERY))


@pending("[V2.95] e4 scripted arm: content_present on the suggestion list", step=4)
@pytest.mark.parametrize("cited", [[o.id] for o in OPTIONS] + [[o.id for o in OPTIONS]])
def test_content_present_on_the_e4_list_is_never_a_proof(cited: list[int]) -> None:
    facts = SubgoalFacts(
        params={"text": SPAN},
        commit="none",
        baseline=snapshot(BEFORE),
        typed_fields=(FIELD.runtime_id,),
        controlled=(LIST.runtime_id,),
        typed_words=frozenset(LB16_QUERY.split()),
    )
    checked = check_content(
        Claim(subgoal="s1", kind="content_present", evidence=cited, param="text"),
        snapshot(AFTER),
        facts,
        scope_document=DOC.runtime_id,
        landmarks={e.runtime_id: None for e in AFTER},
    )
    assert checked.proof is None
    assert checked.tokens
