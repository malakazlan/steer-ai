"""Packet 4c.4 B1-B4 (PR 4c.4b): a step 4 content_present claim on a commit-none subgoal is
judged by `claims.check_content` in the runner, with the subgoal's page baseline and its rebase,
the [V2.73] (1) scope Document, on the listing's own snapshot (CP-15), and with `SubgoalFacts`
filled by code only ([V2.100], [V2.103] Q4, Q5). The record-only results reach the step 4 outcome
counts; [V2.103] Q14's loop guard ends a subgoal's claims after three identical results on an
unchanged page."""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from steerai.loop2 import runner
from steerai.loop2.claims import Checked, SubgoalFacts, check_content
from steerai.loop2.decision import Claim, Decision, SubgoalDoc
from steerai.loop2.history import ClaimResult, Proven
from steerai.loop2.loop import Ports, RiskVerdict, Step4Outcome, TaskOutcome, action_risk
from steerai.loop2.query import spans_shared
from steerai.loop2.runner import run_task
from steerai.loop2.task import GoalSpan, Task
from steerai.world.effects import Observed, ValueFact
from tests.loop2.step4_fakes import gate_for, r2_spy
from tests.loop2.test_navigated import before, page
from tests.loop2.test_step_flag import STEP4
from tests.loop2.world_fakes import (
    FIELD,
    GO,
    QUERY_PAGE,
    RESULT,
    TYPED_VALUE,
    URL,
    World,
    act,
    element,
    report,
    task,
)

QUERY_URL = URL + "?q=red%20shoes"
NEWS = element(20, "Text", "Red shoes", (9, 20), 1)
"""Content named exactly as the param ([V2.105] CR-06), new since the first observation."""
NEWER = element(21, "Text", "Red Shoes", (9, 21), 1)
"""A second copy of the name ([V2.105] CR-07: new as a multiset)."""
NOTES = element(30, "Edit", "Notes", (9, 30), 1)
"""A second text field."""
PAGE_SUB = [SubgoalDoc(id="s1", desc="results", params={"text": "red shoes"}, closes="page")]
PICKS = element(23, "Text", "The shop", (9, 23), 1)
DEALS = element(24, "Text", "the shop", (9, 24), 1)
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


_ = r2_spy  # the fixture, imported for `usefixtures`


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
    # 4c.4d3 (O6, [V2.171] Q-F): only the send verdict closes it; before any, `no_record`
    assert ClaimResult("s1", "no_record") in logged(world)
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
    assert (
        cli._result(step4, budgets, {})["step4"].items()
        >= {
            "withheld": {"typed_words": 2},
            "selectable_cited": {"TreeItem": 1},
            "submitted_unread": 1,
            "claims_ended": 3,
            "partial_matches": 0,
            "not_settled": 0,
        }.items()
    )  # 4c.5: every step 4 field (test_step4_final_line.py)


# ---- #525 review ------------------------------------------------------------------------------


def _fields(count: int) -> list[Any]:
    return [element(40 + i, "Edit", f"Box {i}", (9, 40 + i), 1) for i in range(count)]


def test_a_four_param_value_subgoal_claimed_in_one_decision_closes() -> None:
    """Principal (1): the loop guard keys on the claim's kind and param too; three `accepted`
    for three different params are not one result repeated."""
    boxes = _fields(4)
    words = ["search", "the shop", "red", "shoes"]
    subs = [SubgoalDoc(id="s1", desc="filled", closes="value", field="unnamed",
                       params={f"p{i}": w for i, w in enumerate(words)})]  # fmt: skip
    claims = [
        Claim(subgoal="s1", kind="value", evidence=[box.id], param=f"p{i}")
        for i, box in enumerate(boxes)
    ]
    world = World(
        [Decision(subgoals=subs, actions=[act("wait")]), Decision(claims=claims)],
        screen=shown(boxes),
    )
    world.values.update({box.runtime_id: TYPED_VALUE for box in boxes})
    outcome = run4(world)
    assert outcome.status == "done"
    assert isinstance(outcome, Step4Outcome)
    assert outcome.claims_ended == 0


def test_different_params_with_the_same_tokens_are_not_one_result(
    spy: Spy, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner, "STRIKE_LIMIT", 10)
    subs = [SubgoalDoc(id="s1", desc="shown", closes="page",
                       params={"a": "search", "b": "the shop", "c": "red shoes"})]  # fmt: skip
    claims = [content("s1", GO.id, param=p) for p in ("a", "b", "c")]
    world = World([Decision(subgoals=subs, actions=[act("wait")]), Decision(claims=claims)],
                  screen=start())  # fmt: skip
    outcome = run4(world)
    assert isinstance(outcome, Step4Outcome)
    assert outcome.claims_ended == 0


LINK = element(25, "Hyperlink", "Red shoes sale", (9, 25), 1)


def test_an_element_acted_on_under_one_subgoal_is_an_input_word_for_another() -> None:
    """Principal (2): acted words are task-wide, whatever label the click carried."""
    subs = [
        SubgoalDoc(id="s1", desc="opened", params={"where": "the shop"}, closes="page"),
        SubgoalDoc(id="s2", desc="shown", params={"text": "red shoes"}, closes="page"),
    ]
    world = World(
        [
            Decision(subgoals=subs, actions=[act("click", target=LINK.id)]),
            Decision(claims=[content("s2", NEWS.id)]),
        ],
        screen=shown([LINK]),
        later=shown([LINK, NEWS]),
    )
    outcome = run4(world)
    assert ClaimResult("s2", "input_echo") in logged(world)
    assert isinstance(outcome, Step4Outcome)
    assert outcome.withheld == (("acted_words", 1),)


HOTELS = "find hotels in Rome"
CITY = element(26, "ComboBox", "City", (9, 26), 1)
NO_HOTELS = element(27, "Text", "Hotels in Rome", (9, 27), 1)


def test_a_chosen_option_is_an_input_word() -> None:
    """Hunter CR-01: `choose` writes the option's text into the control ([V2.100] (1))."""
    subs = [SubgoalDoc(id="s1", desc="listed", params={"text": "hotels in Rome"}, closes="page")]
    world = World(
        [
            Decision(subgoals=subs, actions=[act("choose", target=CITY.id, option="Rome")]),
            Decision(claims=[content("s1", NO_HOTELS.id)]),
        ],
        screen=shown([CITY]),
        later=shown([CITY, NO_HOTELS]),
    )
    outcome = run4(world, goal_task=dataclasses.replace(task(), goal=HOTELS))
    assert [d.action.verb for d in world.dispatched] == ["choose"]
    assert ClaimResult("s1", "input_echo") in logged(world)
    assert isinstance(outcome, Step4Outcome)
    assert outcome.withheld == (("acted_words", 1),)


TRAIL = "search trail running gear"
GEAR = element(28, "Text", "Running gear", (9, 28), 1)


def test_an_arrow_key_on_a_field_makes_the_acted_words_unread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Hunter CR-02: type 'trail', Down highlights 'trail running gear' (the field's value
    unchanged), Enter accepts it. The option's name was never read: fail closed."""
    monkeypatch.setattr(runner, "STRIKE_LIMIT", 10)  # the effectless presses are strikes
    subs = [
        SubgoalDoc(id="s1", desc="searched", params={"q": "trail"}, closes="page"),
        SubgoalDoc(id="s2", desc="shown", params={"what": "running gear"}, closes="page"),
    ]
    world = World(
        [
            Decision(
                subgoals=subs,
                actions=[act("type", target=FIELD.id, param="q"), act("press", key="Down")],
            ),
            Decision(actions=[act("press", key="Enter")]),
            Decision(claims=[content("s2", GEAR.id, param="what")]),
        ],
        screen=dataclasses.replace(observed_query(), focus=FIELD.runtime_id),
        effects=[report("own_value"), report("none"), report("none")],
        later=dataclasses.replace(observed_query([GEAR]), focus=FIELD.runtime_id),
        later_after_acts=3,
    )
    outcome = run4(world, goal_task=dataclasses.replace(task(), goal=TRAIL))
    assert [d.action.key for d in world.dispatched] == [None, "Down", "Enter"]
    assert ClaimResult("s2", "input_echo") in logged(world)
    assert isinstance(outcome, Step4Outcome)
    assert outcome.withheld == (("acted_words_unread", 1),)


PREFILLED = ValueFact(filled=True, digest="prefilled")
NO_RESULTS = element(29, "Text", "Red shoes", (9, 29), 1)


@pytest.mark.usefixtures("r2_spy")  # packet c2b E3: the R2 click is checked
def test_a_prefilled_field_submitted_by_a_click_makes_the_submitted_words_unread(
    tmp_path: Path,
) -> None:
    """Hunter CR-03 (#520's prefilled query): nothing pending, the field held text Steer did not
    type, a click on the button beside it submits it. 4c.4c2c (GR-03): that click is asked
    (`foreign_draft`); the person says yes here."""
    world = World(
        [
            Decision(subgoals=PAGE_SUB, actions=[act("click", target=GO.id)]),
            Decision(claims=[content("s1", NO_RESULTS.id)]),
        ],
        screen=observed_query(),
        later=observed_query([NO_RESULTS]),
    )
    world.values[FIELD.runtime_id] = PREFILLED
    gate = gate_for(world, tmp_path)
    outcome = run_task(dataclasses.replace(task(), step=4), gate.full())
    gate.ledger.inner.close()
    assert len(gate.asks) == 1
    assert ClaimResult("s1", "input_echo") in logged(world)
    assert isinstance(outcome, Step4Outcome)
    assert outcome.withheld == (("submitted_words_unread", 1),)
    assert outcome.submitted_unread == 1


def test_the_audit_is_told_a_content_present_close_as_content_present() -> None:
    """Hunter CR-08: the proof line names the claim kind that closed the page subgoal."""
    world = World(
        [Decision(subgoals=PAGE_SUB, actions=[act("wait")]), Decision(claims=[content("s1", 20)])],
        screen=start(),
        later=shown([NEWS]),
    )
    assert run4(world).status == "done"
    line = world.audits[0].proofs[0]
    assert (line[2], line[3], line[4]) == ("claim", "content_present", ("content_present", "claim"))


def test_a_content_check_outside_step_4_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """CR-18, defence in depth: were validate ever to pass one at step 3, the content check is
    never reached there."""
    monkeypatch.setattr(runner, "validate", lambda *_a, **_k: [])
    monkeypatch.setattr(runner, "check_content", _never_judged)
    world = World(
        [Decision(subgoals=PAGE_SUB, actions=[act("wait")]), Decision(claims=[content("s1", 20)])],
        screen=start(),
        later=shown([NEWS]),
    )
    run_task(task(), world.ports())
    assert ClaimResult("s1", "kind_mismatch") in logged(world)


def _never_judged(*_args: object, **_kwargs: object) -> Checked:
    raise AssertionError("judged outside step 4")


def test_a_claim_before_any_full_read_ends_with_a_token(spy: Spy) -> None:
    """CR-20: no full observation yet (every read a poll): the claim is refused with a token,
    never an AssertionError."""
    poll = dataclasses.replace(shown([NEWS]), tier="poll")
    world = World(
        [Decision(subgoals=PAGE_SUB, claims=[content("s1", NEWS.id)])],
        screen=poll,
    )
    run4(world)
    assert ClaimResult("s1", "tier_mismatch") in logged(world)
    assert spy.calls == []


SHOES = element(31, "ListItem", "Shoes", (9, 31), 1)
TAB_A = element(32, "TabItem", "Overview", (9, 32), 1)
RED_TEXT = element(33, "Text", "Red shoes", (9, 33), 1)


@pytest.mark.parametrize(("target", "key"), [(SHOES, "Down"), (TAB_A, "Right")])
def test_a_navigation_key_after_a_click_on_any_element_makes_the_acted_words_unread(
    target: Any, key: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#525 re-review: Down after clicking a list row selects the next row; Right on a tab shows
    another panel. The newly chosen item's name was never read ([V2.100] (1)): fail closed."""
    monkeypatch.setattr(runner, "STRIKE_LIMIT", 10)  # the effectless presses are strikes
    world = World(
        [
            Decision(subgoals=PAGE_SUB, actions=[act("click", target=target.id)]),
            Decision(actions=[act("press", key=key)]),
            Decision(claims=[content("s1", RED_TEXT.id)]),
        ],
        screen=shown([target]),
        later=shown([target, RED_TEXT]),
        later_after_acts=2,
    )
    world.screen = dataclasses.replace(world.screen, focus=target.runtime_id)
    outcome = run4(world)
    assert [d.action.key for d in world.dispatched] == [None, key]
    assert ClaimResult("s1", "input_echo") in logged(world)
    assert isinstance(outcome, Step4Outcome)
    assert outcome.withheld == (("acted_words_unread", 1),)


# ---- [V2.105] -----------------------------------------------------------------------------------


def test_an_elaborated_name_is_never_proven_and_is_counted() -> None:
    """CR-06: a name that holds the param's words without equalling it."""
    sale = element(34, "Text", "Red shoes on sale", (9, 34), 1)
    world = World(
        [Decision(subgoals=PAGE_SUB, actions=[act("wait")]), Decision(claims=[content("s1", 34)])],
        screen=start(),
        later=shown([sale]),
    )
    outcome = run4(world)
    assert ClaimResult("s1", "words_missing") in logged(world)
    assert isinstance(outcome, Step4Outcome)
    assert outcome.partial_matches == 1


def test_a_claim_on_an_unsettled_listing_is_not_judged_and_is_no_strike(spy: Spy) -> None:
    """CR-06: judged only on a stable, settled full listing; else `not_settled`, claim again."""
    world = World(
        [
            Decision(subgoals=PAGE_SUB, actions=[act("wait")]),
            Decision(claims=[content("s1", NEWS.id)], actions=[act("wait")]),
            Decision(claims=[content("s1", NEWS.id)]),
        ],
        screen=start(),
        timeline=[(1, shown([NEWS], stable=False)), (2, shown([NEWS]))],
    )
    outcome = run4(world)
    assert ClaimResult("s1", "not_settled") in list(world.views[2].log)
    assert len(spy.calls) == 1
    assert outcome.status == "done"
    assert all("claim_rejected" not in reasons for reasons in outcome.strikes)
    assert isinstance(outcome, Step4Outcome)
    assert outcome.not_settled == 1


@pytest.mark.parametrize(("value", "proven"), [(PREFILLED, False), (None, True)])
def test_a_page_that_changed_beside_a_prefilled_field_makes_the_submitted_words_unread(
    value: ValueFact | None, proven: bool
) -> None:
    """CR-04: an instant-update page may read a prefilled field with no submit."""
    world = World(
        [Decision(subgoals=PAGE_SUB, actions=[act("wait")]), Decision(claims=[content("s1", 20)])],
        screen=start(),
        effects=[report("content_changed")],
        later=shown([NEWS]),
    )
    if value is not None:
        world.values[FIELD.runtime_id] = value
    outcome = run4(world)
    assert isinstance(outcome, Step4Outcome)
    assert (outcome.status == "done") is proven
    assert outcome.submitted_unread == (0 if proven else 1)
    if not proven:
        assert outcome.withheld == (("submitted_words_unread", 1),)


POLISH_GOAL = "find red shoes and shoes polish"
POLISH = element(35, "Text", "Shoes polish", (9, 35), 1)


def test_at_step_4_page_subgoals_sharing_any_word_rebase() -> None:
    """CR-13: 'red shoes' and 'shoes polish' do not overlap in the request but share 'shoes'; one
    close rebases the other, so content on that read proves nothing more (counted open)."""
    subs = [
        SubgoalDoc(id="s1", desc="found", params={"text": "red shoes"}, closes="page"),
        SubgoalDoc(id="s2", desc="polish", params={"what": "shoes polish"}, closes="page"),
    ]
    world = World(
        [
            Decision(subgoals=subs, actions=[act("wait")]),
            Decision(claims=[content("s1", NEWS.id), content("s2", POLISH.id, param="what")]),
        ],
        screen=start(),
        later=shown([NEWS, POLISH]),
    )
    outcome = run4(world, goal_task=dataclasses.replace(task(), goal=POLISH_GOAL))
    log = logged(world)
    assert Proven("s1", "claim") in log
    assert ClaimResult("s2", "not_in_delta") in log
    assert outcome.rebased_open == 1


# ---- #525 final re-review: CR-04 reads -------------------------------------------------------


def test_a_field_a_click_filled_is_read_again_after_the_click() -> None:
    """The scope's values are read after the action, never served from the reads taken before
    it: an empty field the click filled with a query Steer did not type is seen."""
    world = World(
        [
            Decision(subgoals=PAGE_SUB, actions=[act("click", target=GO.id)]),
            Decision(claims=[content("s1", NEWS.id)]),
        ],
        screen=start(),
        effects=[report("content_changed")],
        later=shown([NEWS]),
    )
    ports = world.ports()

    def act_and_fill(sent: Any) -> Any:  # Any: the act port's own types
        result = ports.act(sent)
        world.values[FIELD.runtime_id] = PREFILLED  # the page writes its own query
        return result

    run = dataclasses.replace(ports, act=act_and_fill, step4=STEP4)
    outcome = run_task(dataclasses.replace(task(), step=4), run)
    assert isinstance(outcome, Step4Outcome)
    assert outcome.withheld == (("submitted_words_unread", 1),)


def test_a_prefilled_field_missing_from_the_after_read_is_seen_on_the_judged_listing() -> None:
    """The watch's after-read was partial (no field listed); the full listing the claim is
    judged on shows the field filled with text Steer did not type: withheld."""
    partial = page(
        [NEWS], url=URL, base=[e for e in QUERY_PAGE if e.runtime_id != FIELD.runtime_id]
    )
    partial = dataclasses.replace(
        partial, snapshot=dataclasses.replace(partial.snapshot, stable=False)
    )
    world = World(
        [Decision(subgoals=PAGE_SUB, actions=[act("wait")]), Decision(claims=[content("s1", 20)])],
        screen=start(),
        effects=[report("content_changed")],
        later=shown([NEWS]),
    )
    world.after = partial
    world.later_values[FIELD.runtime_id] = PREFILLED
    outcome = run4(world)
    assert isinstance(outcome, Step4Outcome)
    assert outcome.withheld == (("submitted_words_unread", 1),)
