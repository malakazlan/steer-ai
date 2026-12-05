"""Packet 4c.4 B1-B4 (PR 4c.4b): a step 4 content_present claim on a commit-none subgoal is
judged by `claims.check_content` in the runner, with the subgoal's page baseline and its rebase,
the [V2.73] (1) scope Document, on the listing's own snapshot (CP-15), and with `SubgoalFacts`
filled by code only ([V2.100], [V2.103] Q4, Q5). The record-only results reach the step 4 outcome
counts; [V2.103] Q14's loop guard ends a subgoal's claims after three identical results on an
unchanged page."""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from typing import Any

import pytest

from steerai.loop2 import runner
from steerai.loop2.claims import Checked, SubgoalFacts, check_content
from steerai.loop2.decision import Claim, Decision, SubgoalDoc
from steerai.loop2.history import ClaimResult, Proven
from steerai.loop2.loop import Ports, RiskVerdict, Step4Outcome, TaskOutcome, action_risk
from steerai.loop2.runner import run_task, spans_shared
from steerai.loop2.task import GoalSpan, Task
from steerai.world.effects import Observed, ValueFact
from tests.loop2.test_navigated import before, page
from tests.loop2.test_step_flag import STEP4
from tests.loop2.world_fakes import (
    FIELD,
    GO,
    QUERY_PAGE,
    RESULT,
    URL,
    World,
    act,
    element,
    report,
    task,
)

QUERY_URL = URL + "?q=red%20shoes"
NEWS = element(20, "Text", "Red shoes on sale", (9, 20), 1)
"""Content holding the param's words, new since the task's first observation."""
NEWER = element(21, "Text", "Red shoes in stock", (9, 21), 1)
NOTES = element(30, "Edit", "Notes", (9, 30), 1)
"""A second text field."""
PAGE_SUB = [SubgoalDoc(id="s1", desc="results", params={"text": "red shoes"}, closes="page")]
PICKS = element(23, "Text", "The shop picks", (9, 23), 1)
DEALS = element(24, "Text", "The shop deals", (9, 24), 1)
REBASE_SUBS = [
    SubgoalDoc(id="s1", desc="search", params={"text": "red shoes", "where": "the shop"},
               closes="page"),
    SubgoalDoc(id="s2", desc="shown", params={"text": "red shoes", "where": "the shop"},
               closes="page"),
]  # fmt: skip
"""Two page subgoals sharing their spans. The address carries `red shoes` only, so neither
closes by the auto proof ("the shop" needs a cited row) and a claim decides each."""
TWO_PAGE_SUBS = [
    SubgoalDoc(id="s1", desc="search", params={"text": "red shoes"}, closes="page"),
    SubgoalDoc(id="s2", desc="results shown", params={"text": "red shoes"}, closes="page"),
]


def start() -> Observed:
    """The task's first full observation: the query page, focus in the search field."""
    return dataclasses.replace(before(), focus=FIELD.runtime_id)


def shown(extra: Sequence[Any] = (), *, url: str = URL, stable: bool = True) -> Observed:
    """The query page with `extra` elements, the same Document and URL unless given."""
    seen = dataclasses.replace(page(extra, url=url), focus=FIELD.runtime_id)
    if stable:
        return seen
    return dataclasses.replace(seen, snapshot=dataclasses.replace(seen.snapshot, stable=False))


def content(sid: str, *evidence: int, param: str = "text") -> Claim:
    return Claim(subgoal=sid, kind="content_present", evidence=list(evidence), param=param)


def run4(world: World, *, goal_task: Task | None = None) -> TaskOutcome:
    ports: Ports = dataclasses.replace(world.ports(), step4=STEP4)
    return run_task(dataclasses.replace(goal_task or task(), step=4), ports)


def logged(world: World) -> list[object]:
    return list(world.views[-1].log)


class Spy:
    """`runner.check_content`, recorded and passed through."""

    def __init__(self) -> None:
        self.calls: list[tuple[SubgoalFacts, Any, dict[str, Any]]] = []  # Any: its arguments
        self.results: list[Checked] = []

    def __call__(self, claim: Claim, after: Any, subgoal: SubgoalFacts, **kw: Any) -> Checked:
        self.calls.append((subgoal, after, kw))
        result = check_content(claim, after, subgoal, **kw)
        self.results.append(result)
        return result


@pytest.fixture
def spy(monkeypatch: pytest.MonkeyPatch) -> Spy:
    seen = Spy()
    monkeypatch.setattr(runner, "check_content", seen)
    return seen


# ---- B1: routed, with navigated's baseline and rebase ----------------------------------------


def test_a_step_4_content_present_claim_closes_its_page_subgoal() -> None:
    world = World(
        [Decision(subgoals=PAGE_SUB, actions=[act("wait")]), Decision(claims=[content("s1", 20)])],
        screen=start(),
        later=shown([NEWS]),
    )
    outcome = run4(world)
    assert outcome.status == "done"
    assert outcome.cause is None


def test_navigated_closing_by_claim_rebases_a_content_present_subgoal_sharing_its_span() -> None:
    """Restored from #509 at the runner: `s1` closes by a navigated claim on X, so `s2` (same
    span, same closing kind) takes X as its baseline; content already on X is `not_in_delta`;
    only content newer than X closes `s2`."""
    x = shown([RESULT, NEWS, PICKS], url=QUERY_URL)
    y = shown([RESULT, NEWS, PICKS, NEWER, DEALS], url=QUERY_URL)
    navigated = Claim(subgoal="s1", kind="navigated", evidence=[PICKS.id], param="where")
    world = World(
        [
            Decision(subgoals=REBASE_SUBS, actions=[act("wait")]),
            Decision(claims=[navigated, content("s2", NEWS.id, PICKS.id)], actions=[act("wait")]),
            Decision(claims=[content("s2", NEWER.id, DEALS.id)]),
        ],
        screen=start(),
        timeline=[(1, x), (2, y)],
    )
    outcome = run4(world)
    third = list(world.views[2].log)
    assert Proven("s1", "claim") in third
    assert ClaimResult("s2", "not_in_delta") in third
    assert outcome.status == "done"


def test_without_the_rebase_the_same_content_would_have_closed_the_second_subgoal() -> None:
    """The control: with `s1` not closed, `s2`'s baseline stays the first observation and the
    same element proves it."""
    x = shown([RESULT, NEWS, PICKS], url=QUERY_URL)
    world = World(
        [
            Decision(subgoals=REBASE_SUBS, actions=[act("wait")]),
            Decision(claims=[content("s2", NEWS.id, PICKS.id)]),
        ],
        screen=start(),
        later=x,
    )
    run4(world)
    assert Proven("s2", "claim") in logged(world)


def test_the_scope_document_is_the_one_holding_the_last_acted_element(spy: Spy) -> None:
    """[V2.73] (1): with an element acted on, its outermost Document; with none, None (the
    checker then takes the top Document)."""
    world = World(
        [
            Decision(subgoals=PAGE_SUB, actions=[act("click", target=GO.id)]),
            Decision(claims=[content("s1", NEWS.id)]),
        ],
        screen=start(),
        later=shown([NEWS]),
    )
    run4(world)
    assert spy.calls[0][2]["scope_document"] == (9, 1)


def test_with_nothing_acted_the_scope_document_is_left_to_the_checker(spy: Spy) -> None:
    world = World(
        [Decision(subgoals=PAGE_SUB, actions=[act("wait")]), Decision(claims=[content("s1", 20)])],
        screen=start(),
        later=shown([NEWS]),
    )
    run4(world)
    assert spy.calls[0][2]["scope_document"] is None


def test_a_commit_subgoal_is_still_refused_at_step_4(spy: Spy) -> None:
    subs = [SubgoalDoc(id="s1", desc="sent", params={"text": "red shoes"}, closes="page",
                       commit="send")]  # fmt: skip
    world = World(
        [Decision(subgoals=subs, actions=[act("wait")]), Decision(claims=[content("s1", 20)])],
        screen=start(),
        later=shown([NEWS]),
    )
    run4(world)
    assert ClaimResult("s1", "standard_only") in logged(world)
    assert spy.calls == []


# ---- B2 (CP-15): judged on the listing the Decision was made on --------------------------------


def test_the_claim_is_judged_on_the_listings_own_snapshot(spy: Spy) -> None:
    listing = shown([NEWS])
    fresh = shown()  # read after the decision: the same page, the content gone
    world = World(
        [Decision(subgoals=PAGE_SUB, actions=[act("wait")]), Decision(claims=[content("s1", 20)])],
        screen=start(),
        later=listing,
    )
    ports = world.ports()

    def observe() -> Observed:
        return fresh if len(world.views) >= 2 else ports.observe()  # from the second turn on

    run = dataclasses.replace(ports, observe=observe, step4=STEP4)
    outcome = run_task(dataclasses.replace(task(), step=4), run)
    assert spy.calls[0][1] is listing.snapshot
    assert outcome.status == "done"


# ---- B3: SubgoalFacts from code only --------------------------------------------------------


def test_nothing_typed_is_empty_never_unread(spy: Spy) -> None:
    world = World(
        [Decision(subgoals=PAGE_SUB, actions=[act("wait")]), Decision(claims=[content("s1", 20)])],
        screen=start(),
        later=shown([NEWS]),
    )
    run4(world)
    facts = spy.calls[0][0]
    assert facts.typed_fields == ()
    assert facts.typed_words == frozenset()
    assert facts.acted_words == frozenset()
    assert facts.submitted_words == frozenset()
    assert facts.generated_typed is False
    assert facts.commit == "none"
    assert facts.baseline is world.read_log[0].snapshot


def test_one_type_whose_read_back_was_not_true_makes_the_typed_words_unread_for_the_task(
    spy: Spy,
) -> None:
    world = World(
        [
            Decision(subgoals=PAGE_SUB, actions=[act("type", target=FIELD.id, param="text")]),
            Decision(
                actions=[act("focus", target=NOTES.id), act("type", target=NOTES.id, param="text")]
            ),
            Decision(claims=[content("s1", NEWS.id)]),
        ],
        screen=shown([NOTES]),
        effects=[report("own_value"), report("focus"), report("own_value")],
        read_backs=[False, True, True],
        timeline=[(3, shown([NOTES, NEWS]))],
    )
    run4(world)
    assert [d.action.verb for d in world.dispatched] == ["type", "focus", "type"]
    facts = spy.calls[0][0]
    assert facts.typed_words is None
    assert facts.typed_fields == (FIELD.runtime_id, NOTES.runtime_id)


def test_typed_and_acted_words_come_from_the_dispatches(spy: Spy) -> None:
    world = World(
        [
            Decision(subgoals=PAGE_SUB, actions=[act("type", target=FIELD.id, param="text")]),
            Decision(claims=[content("s1", NEWS.id)]),
        ],
        screen=start(),
        effects=[report("own_value")],
        later=shown([NEWS]),
    )
    run4(world)
    facts = spy.calls[0][0]
    assert facts.typed_words == frozenset({"red", "shoes"})
    assert facts.acted_words == frozenset({"search"})  # the field's own name, tokenised
    assert facts.generated_typed is False


def test_text_typed_under_one_subgoal_is_an_input_word_for_another() -> None:
    world = World(
        [
            Decision(subgoals=TWO_PAGE_SUBS, actions=[act("type", target=FIELD.id, param="text")]),
            Decision(claims=[content("s2", NEWS.id)]),
        ],
        screen=start(),
        effects=[report("own_value")],
        later=shown([NEWS]),
    )
    outcome = run4(world)
    assert ClaimResult("s2", "input_echo") in logged(world)
    assert isinstance(outcome, Step4Outcome)
    assert outcome.withheld == (("typed_words", 1),)


def test_generated_text_makes_every_param_an_input_echo(spy: Spy) -> None:
    """[V2.94] (2), [V2.103] Q5: free text (not a param) sets the memory-only flag; its words
    share nothing with the param, so only the flag holds the proof back."""
    world = World(
        [
            Decision(subgoals=PAGE_SUB, actions=[act("type", target=FIELD.id, text="the shop")]),
            Decision(claims=[content("s1", NEWS.id)]),
        ],
        screen=start(),
        effects=[report("own_value")],
        later=shown([NEWS]),
    )
    outcome = run4(world)
    assert spy.calls[0][0].generated_typed is True
    assert ClaimResult("s1", "input_echo") in logged(world)
    assert isinstance(outcome, Step4Outcome)
    assert outcome.withheld == (("generated_text", 1),)


def _typed_then_entered(world_value: ValueFact | None) -> World:
    world = World(
        [
            Decision(
                subgoals=PAGE_SUB,
                actions=[act("type", target=FIELD.id, param="text"), act("press", key="Enter")],
            ),
            Decision(claims=[content("s1", NEWS.id)]),
        ],
        screen=dataclasses.replace(observed_query(), focus=FIELD.runtime_id),
        effects=[report("own_value"), report("none")],
        later=dataclasses.replace(observed_query([NEWS]), focus=FIELD.runtime_id),
        later_after_acts=2,
    )
    if world_value is not None:
        world.autocomplete[FIELD.runtime_id] = world_value
    return world


def observed_query(extra: Sequence[Any] = ()) -> Observed:
    return page(extra, url=URL, base=QUERY_PAGE)


def test_a_submitted_value_equal_to_the_typed_text_gives_the_typed_words(spy: Spy) -> None:
    """[V2.103] Q4: the field's value digest at the submit equals the typed text's."""
    world = _typed_then_entered(None)
    outcome = run4(world)
    assert [d.submit for d in world.dispatched] == [False, True]
    assert spy.calls[0][0].submitted_words == frozenset({"red", "shoes"})
    assert isinstance(outcome, Step4Outcome)
    assert outcome.submitted_unread == 0


def test_a_submitted_value_that_differs_from_the_typed_text_is_unread(
    spy: Spy, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[V2.103] Q4: no text read; the page completed it, so the submitted words are unknown
    (None, fail closed) and counted. Today's risk rules raise such an Enter to R2 first (a
    changed value is never a query), so the double lets it through at R1 to reach the rule."""
    real = action_risk

    def let_through(action: Any, *args: Any, **kw: Any) -> RiskVerdict:  # Any: its arguments
        verdict = real(action, *args, **kw)
        if action.verb != "press":
            return verdict
        return dataclasses.replace(verdict, risk="R1", submit=True, refusal=None)

    monkeypatch.setattr("steerai.loop2.runner.action_risk", let_through)
    world = _typed_then_entered(ValueFact(filled=True, digest="completed"))
    outcome = run4(world)
    assert [d.submit for d in world.dispatched] == [False, True]
    assert spy.calls[0][0].submitted_words is None
    assert isinstance(outcome, Step4Outcome)
    assert outcome.submitted_unread == 1


# ---- B4: the record-only results reach the step 4 counts -----------------------------------


def test_a_selection_capable_element_cited_in_a_proof_is_counted_by_role() -> None:
    tree_item = element(22, "TreeItem", "Red shoes", (9, 22), 1)
    row = dataclasses.replace(tree_item, caps=("selectable",))
    world = World(
        [Decision(subgoals=PAGE_SUB, actions=[act("wait")]), Decision(claims=[content("s1", 22)])],
        screen=start(),
        later=shown([row]),
    )
    outcome = run4(world)
    assert outcome.status == "done"
    assert isinstance(outcome, Step4Outcome)
    assert outcome.selectable_cited == (("TreeItem", 1),)


def test_a_step_3_outcome_is_the_plain_task_outcome() -> None:
    world = World([Decision(subgoals=PAGE_SUB, actions=[act("wait")])], screen=start())
    outcome = run_task(task(), world.ports())
    assert type(outcome) is TaskOutcome


# ---- [V2.103] Q14: the loop guard -----------------------------------------------------------


def _same_claim_turns(count: int, claim: Claim) -> list[Decision]:
    return [Decision(subgoals=PAGE_SUB, actions=[act("wait")])] + [
        Decision(claims=[claim]) for _ in range(count)
    ]


def test_three_identical_results_on_an_unchanged_page_end_the_subgoals_claims(
    spy: Spy, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner, "STRIKE_LIMIT", 10)  # the strike limit would end it first
    world = World(_same_claim_turns(4, content("s1", GO.id)), screen=start())
    outcome = run4(world)
    assert len(spy.calls) == 3  # the fourth claim is never judged
    results = [r for r in logged(world) if isinstance(r, ClaimResult)]
    assert [r.result for r in results].count("claims_ended") == 2  # at the third, then the fourth
    assert isinstance(outcome, Step4Outcome)
    assert outcome.claims_ended == 1


def test_a_changed_page_restarts_the_count(spy: Spy, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner, "STRIKE_LIMIT", 10)
    turns = [
        Decision(subgoals=PAGE_SUB, actions=[act("wait")]),
        Decision(claims=[content("s1", GO.id)]),
        Decision(claims=[content("s1", GO.id)], actions=[act("wait")]),  # the page changes
        Decision(claims=[content("s1", GO.id)]),
        Decision(claims=[content("s1", GO.id)]),
    ]
    world = World(turns, screen=start(), timeline=[(2, shown([NEWER]))])
    outcome = run4(world)
    assert len(spy.calls) == 4
    assert isinstance(outcome, Step4Outcome)
    assert outcome.claims_ended == 0


def test_the_loop_guard_is_step_4_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner, "STRIKE_LIMIT", 10)
    navigated = Claim(subgoal="s1", kind="navigated", evidence=[GO.id], param="text")
    world = World(_same_claim_turns(4, navigated), screen=start())
    run_task(task(), world.ports())
    results = [r.result for r in logged(world) if isinstance(r, ClaimResult)]
    assert len(results) == 4
    assert "claims_ended" not in results


# ---- CP-16: the same words at two places in the request ------------------------------------


TWICE = "find red shoes then buy red shoes"


def test_the_same_words_at_two_offsets_share_a_span() -> None:
    first = GoalSpan.of(TWICE, 5, 14)
    second = GoalSpan.of(TWICE, 24, 33)
    assert first.text == second.text == "red shoes"
    assert spans_shared(first, second)


def test_one_content_proof_never_closes_two_subgoals_of_the_same_words() -> None:
    subs = [
        SubgoalDoc(id="s1", desc="found", params={"text": "red shoes"}, closes="page"),
        SubgoalDoc(id="s2", desc="bought", params={"item": "red shoes"}, closes="page"),
    ]
    world = World(
        [
            Decision(subgoals=subs, actions=[act("wait")]),
            Decision(claims=[content("s1", NEWS.id), content("s2", NEWS.id, param="item")]),
        ],
        screen=start(),
        later=shown([NEWS]),
    )
    run4(world, goal_task=dataclasses.replace(task(), goal=TWICE))
    log = logged(world)
    assert Proven("s1", "claim") in log
    assert ClaimResult("s2", "not_in_delta") in log


def test_the_step_4_counts_are_on_step_4s_final_line_only() -> None:
    """[V2.103] Q10: step 3's final line is unchanged; step 4's carries its own counts."""
    from steerai.loop2 import cli  # noqa: PLC0415

    plain = TaskOutcome(status="cannot", cause=None, dispatched=(), model_calls=0, strikes=())
    step4 = Step4Outcome(status="cannot", cause=None, dispatched=(), model_calls=0, strikes=(),
                         withheld=(("typed_words", 2),), selectable_cited=(("TreeItem", 1),),
                         submitted_unread=1, claims_ended=3)  # fmt: skip
    budgets = task().budgets
    assert "step4" not in cli._result(plain, budgets, {})
    assert cli._result(step4, budgets, {})["step4"] == {
        "withheld": {"typed_words": 2},
        "selectable_cited": {"TreeItem": 1},
        "submitted_unread": 1,
        "claims_ended": 3,
    }
