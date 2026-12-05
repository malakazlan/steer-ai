"""[V2.116] ROOT FIX (#535; GR-01, GR-02, GR-26): the send-text quarantine is a task-level latch,
not a function of the pending records. It is set when Steer dispatches a type whose span is a
send param, or any free-text type while a send is declared, whatever the delivery or read-back
result, and it holds for the rest of the task: a dropped record, an emptied or re-mounted field,
a replaced top Document, a navigation or a retype never lift it. While latched only a type, a
focus, a scroll or a wait passes, at R0 or R1; at step 3 an act already at R2 keeps ending
`commit_not_in_step` (#530 CS-11). One rule for steps 3 and 4 (step 4 reads `not_in_step` on
this branch; #533 turns it into `commit_undeclared`). A pending record is never dropped on a
read that is not complete (GR-01)."""

from __future__ import annotations

import dataclasses
from typing import Any, Literal, get_args

import pytest

from steerai.action.dispositions import Delivery
from steerai.loop2.commit_scan import scan_turns
from steerai.loop2.controller import _prompt_schema
from steerai.loop2.decision import ActionDoc, Decision, SubgoalDoc, Verb
from steerai.loop2.loop import Step4Outcome, TaskOutcome
from steerai.loop2.query import TEXT_VERBS
from steerai.loop2.runner import _Run, run_task
from steerai.loop2.turn_trace import TURN_FACTS
from steerai.world.effects import Observed
from tests.loop2.test_step3_commit_r1 import (
    ICON,
    MESSAGE,
    NOTES,
    REPLY,
    REPLY_GOAL,
    SEARCH_ONLY,
    _compose,
    _run,
    _sent,
)
from tests.loop2.test_step_flag import STEP4
from tests.loop2.world_fakes import (
    FIELD,
    GO,
    QUERY_PAGE,
    URL,
    World,
    act,
    act_result,
    element,
    observed,
    report,
    task,
)

CLICK_ICON = act("click", target=ICON.id, subgoal="s2")


def _drop(seen: Observed, *gone: Any) -> Observed:  # Any: elements
    """`seen` without the elements `gone`."""
    rids = {e.runtime_id for e in gone}
    kept = [e for e in seen.snapshot.elements if e.runtime_id not in rids]
    return dataclasses.replace(seen, snapshot=dataclasses.replace(seen.snapshot, elements=kept))


def _new_document(seen: Observed, *, stable: bool, url: str | None = None) -> Observed:
    """`seen` with its top Document replaced (a new RuntimeId) and the composer gone."""
    doc = element(1, "Document", "Shop", (9, 99), None)
    rest = [e for e in seen.snapshot.elements if e.id != 1 and e.runtime_id != MESSAGE.runtime_id]
    snap = dataclasses.replace(seen.snapshot, elements=[doc, *rest], stable=stable)
    out = dataclasses.replace(seen, snapshot=snap)
    if url is not None:
        out = dataclasses.replace(out, url=url, document_url=url)
    return out


def _then(first: ActionDoc, *later: ActionDoc, **kw: Any) -> World:
    return World(
        [
            Decision(subgoals=kw.pop("subs", REPLY), actions=[first]),
            *(Decision(actions=[a]) for a in later),
        ],
        effects=[report("own_value"), *(report("content_changed") for _ in later)],
        screen=kw.pop("screen", None) or _compose(),
        **kw,
    )


TYPE_SEND = act("type", target=MESSAGE.id, param="text")


def _run_step(world: World, step: int) -> TaskOutcome:
    return _run(world, step=step, goal=REPLY_GOAL)


def _refused(outcome: TaskOutcome) -> dict[str, int]:
    return dict(outcome.refusals)


def _guards(outcome: TaskOutcome) -> dict[str, int]:
    assert isinstance(outcome, Step4Outcome)
    return dict(outcome.commit_guards)


@pytest.mark.parametrize("step", [3, 4])
def test_gr01_a_partial_read_with_another_top_document_keeps_the_quarantine(step: int) -> None:
    world = _then(TYPE_SEND, CLICK_ICON)
    world.later = _new_document(_compose(), stable=False)
    outcome = _run_step(world, step)
    assert _sent(world) == ["type"]
    assert _refused(outcome) == {"not_in_step": 1}
    if step == 4:  # GR-01 keeps the record, so the submit rule names it by span first
        assert _guards(outcome) == {"span": 1}


@pytest.mark.parametrize("step", [3, 4])
def test_gr02_an_emptied_composer_keeps_the_quarantine(step: int) -> None:
    world = _then(TYPE_SEND, CLICK_ICON)
    world.cleared[MESSAGE.runtime_id] = 1
    outcome = _run_step(world, step)
    assert _sent(world) == ["type"]
    assert _refused(outcome) == {"not_in_step": 1}


def test_gr02_a_re_mounted_composer_keeps_the_quarantine() -> None:
    remounted = element(49, "Edit", "Message", (9, 49), 40)
    world = _then(TYPE_SEND, CLICK_ICON)
    seen = _drop(_compose(), MESSAGE)
    world.later = dataclasses.replace(
        seen,
        snapshot=dataclasses.replace(seen.snapshot, elements=[*seen.snapshot.elements, remounted]),
    )
    outcome = _run_step(world, 3)
    assert _sent(world) == ["type"]
    assert _refused(outcome) == {"not_in_step": 1}


def test_gr26_an_unverified_retype_with_another_span_keeps_the_quarantine() -> None:
    subs = [REPLY[0], SubgoalDoc(id="s2", desc="look", params={"what": "red shoes"},
                                 closes="page")]  # fmt: skip
    retype = act("type", target=MESSAGE.id, param="what", subgoal="s2")
    world = _then(TYPE_SEND, retype, CLICK_ICON, read_backs=[True, None], subs=subs)
    outcome = _run_step(world, 3)
    assert _sent(world) == ["type", "type"]
    assert _refused(outcome) == {"not_in_step": 1}


def test_the_latch_holds_after_a_navigation() -> None:
    world = _then(TYPE_SEND, CLICK_ICON)
    world.later = _new_document(_compose(), stable=True, url=URL + "sent")
    outcome = _run_step(world, 3)
    assert _sent(world) == ["type"]
    assert _refused(outcome) == {"not_in_step": 1}


def test_free_text_while_a_send_is_declared_latches() -> None:
    free = act("type", target=MESSAGE.id, text="hello there", subgoal="s1")
    world = _then(free, CLICK_ICON)
    world.cleared[MESSAGE.runtime_id] = 1
    outcome = _run_step(world, 3)
    assert _sent(world) == ["type"]
    assert _refused(outcome) == {"not_in_step": 1}


@pytest.mark.parametrize("step", [3, 4])
def test_no_send_declared_latches_nothing(step: int) -> None:
    world = World(
        [
            Decision(subgoals=SEARCH_ONLY, actions=[act("type", target=FIELD.id, text="red",
                                                        subgoal="s2")]),
            Decision(actions=[act("click", target=ICON.id, subgoal="s2")]),
        ],
        effects=[report("own_value"), report("content_changed")],
        screen=observed([*QUERY_PAGE, ICON], focus=FIELD.runtime_id),
    )  # fmt: skip
    world.cleared[FIELD.runtime_id] = 1
    _run_step(world, step)
    assert _sent(world) == ["type", "click"]


def test_typing_and_focus_still_go_out_while_latched() -> None:
    world = _then(
        TYPE_SEND,
        act("focus", target=NOTES.id, subgoal="s2"),
        act("type", target=NOTES.id, param="text", subgoal="s2"),
    )
    outcome = _run_step(world, 3)
    assert _sent(world) == ["type", "focus", "type"]
    assert "not_in_step" not in _refused(outcome)


ODD = element(50, "Edit", "Odd", (9, 50), 77)
"""A field whose parent the snapshot does not hold: a type into it is R2 (`parent_unread`)."""


def test_gr13_an_r2_type_while_latched_is_refused_at_step_4() -> None:
    world = _then(
        TYPE_SEND,
        act("focus", target=ODD.id, subgoal="s2"),
        act("type", target=ODD.id, param="text", subgoal="s2"),
        screen=_with_odd(),
    )
    outcome = _run_step(world, 4)
    assert "type" not in _sent(world)[1:]
    assert _guards(outcome) == {"latched": 1}


def test_cs11_an_r2_type_while_latched_still_ends_commit_not_in_step_at_step_3() -> None:
    world = _then(
        TYPE_SEND,
        act("focus", target=ODD.id, subgoal="s2"),
        act("type", target=ODD.id, param="text", subgoal="s2"),
        screen=_with_odd(),
    )
    outcome = _run_step(world, 3)
    assert "type" not in _sent(world)[1:]
    assert (outcome.status, outcome.reason) == ("blocked", "commit_not_in_step")


def _with_odd() -> Observed:
    seen = _compose()
    snap = dataclasses.replace(seen.snapshot, elements=[*seen.snapshot.elements, ODD])
    marks = dict(seen.landmarks or {})
    marks[ODD.runtime_id] = None
    return dataclasses.replace(seen, snapshot=snap, landmarks=marks)


def test_the_latch_refusal_is_written_to_the_trace() -> None:
    world = _then(TYPE_SEND, CLICK_ICON)
    world.cleared[MESSAGE.runtime_id] = 1
    records: list[dict[str, Any]] = []  # Any: JSON values
    ports = dataclasses.replace(world.ports(), turn_trace=lambda r: records.append(dict(r)))
    outcome = run_task(dataclasses.replace(task(), goal=REPLY_GOAL), ports)
    assert (outcome.turn_trace_dropped, outcome.turn_trace_errors) == (0, 0)
    acts = [a for r in records for a in (r["decision"] or {}).get("actions", [])]
    assert any(a.get("commit_text") == "latched" for a in acts)


# ---- [V2.118] (1): the setter covers every text verb; the latch refusals are counted -------


@pytest.mark.parametrize("step", [3, 4])
def test_every_verb_that_carries_text_or_a_param_is_a_latch_verb(step: Literal[3, 4]) -> None:
    """A verb the schema lets carry text or a param must be one the latch handles: a future
    text-carrying verb fails here until `_latch` covers it."""
    defs = _prompt_schema(first_turn=True, step=step)["$defs"]
    carrying = {
        verb
        for verb in get_args(Verb)
        if f"Action_{verb}" in defs
        and {"text", "param"} & set(defs[f"Action_{verb}"]["properties"])
    }
    assert carrying == TEXT_VERBS


@pytest.mark.parametrize("how", ["param", "text"])
def test_a_text_verb_sets_the_latch_by_param_or_by_free_text(how: str) -> None:
    typed = (
        act("type", target=MESSAGE.id, param="text")
        if how == "param"
        else act("type", target=MESSAGE.id, text="hello there", subgoal="s1")
    )
    world = _then(typed)
    run = _Run(dataclasses.replace(task(), goal=REPLY_GOAL), world.ports())
    run.go()
    assert run.send_latched


def test_the_scanner_counts_latch_refusals_and_gr13_by_why() -> None:
    """[V2.118] (1): per task, from the marked trace (step 3 has no outcome field for them)."""
    world = _then(
        TYPE_SEND,
        CLICK_ICON,
        act("focus", target=ODD.id, subgoal="s2"),
        act("type", target=ODD.id, param="text", subgoal="s2"),
        screen=_with_odd(),
    )
    records: list[dict[str, Any]] = [{"event": "run_header", "turn_facts": TURN_FACTS}]
    ports = dataclasses.replace(
        world.ports(), step4=STEP4, turn_trace=lambda r: records.append(dict(r))
    )
    outcome = run_task(dataclasses.replace(task(), goal=REPLY_GOAL, step=4), ports)
    scan = scan_turns(records)
    assert _guards(outcome)["latched"] == scan.latched_refusals == 2
    assert scan.latched_high_by_why == {"parent_unread": 1}


# ---- #537 review: the tester's tests, GR-01 without a send, an unknown subgoal ---------------


@pytest.mark.parametrize("step", [3, 4])
def test_a_verified_retype_with_another_span_never_lifts_the_latch(step: int) -> None:
    """[V2.116]: a retype never lifts it, even one delivered and read back equal."""
    subs = [REPLY[0], SubgoalDoc(id="s2", desc="look", params={"what": "red shoes"},
                                 closes="page")]  # fmt: skip
    retype = act("type", target=MESSAGE.id, param="what", subgoal="s2")
    world = _then(TYPE_SEND, retype, CLICK_ICON, read_backs=[True, True], subs=subs)
    outcome = _run_step(world, step)
    assert _sent(world) == ["type", "type"]
    assert _refused(outcome) == {"not_in_step": 1}


@pytest.mark.parametrize("step", [3, 4])
def test_a_wait_goes_out_while_latched_with_no_pending_record(step: int) -> None:
    """[V2.116]: with the composer emptied only the latch holds; a wait still passes, a click
    after it does not."""
    world = _then(TYPE_SEND, act("wait", subgoal="s2"), CLICK_ICON)
    world.cleared[MESSAGE.runtime_id] = 1
    outcome = _run_step(world, step)
    assert _sent(world) == ["type", "wait"]
    assert _refused(outcome) == {"not_in_step": 1}


def test_gr13_an_r2_type_at_the_focus_while_latched_is_refused_at_step_4() -> None:
    """GR-13 on the type itself: the focus is already in the R2 field, so no focus is needed
    and the latch, not `type_not_at_focus`, must refuse the type."""
    world = _then(TYPE_SEND, act("type", target=ODD.id, param="text", subgoal="s2"),
                  screen=_with_odd())  # fmt: skip
    later = _with_odd()
    world.later = dataclasses.replace(later, focus=ODD.runtime_id)
    outcome = _run_step(world, 4)
    assert _sent(world) == ["type"]
    assert _guards(outcome) == {"latched": 1}


@pytest.mark.parametrize("step", [3, 4])
def test_an_undelivered_type_latches_with_the_composer_emptied(step: int) -> None:
    """Whatever the delivery, and with no pending record left to hold the quarantine."""
    world = _then(TYPE_SEND, CLICK_ICON)
    world.results = [act_result("type", Delivery.DELIVERY_UNCERTAIN)]
    world.cleared[MESSAGE.runtime_id] = 1
    outcome = _run_step(world, step)
    assert _sent(world) == ["type"]
    assert _refused(outcome) == {"not_in_step": 1}


def test_gr01_changes_a_task_with_no_send_too() -> None:
    """#537 principal, [V2.120]: GR-01 is not send-only. On a read that is not complete, with
    the top Document replaced, the typed record is kept (its place unknown), so the field still
    present reads unread and a click beside it is a submit of unread text: R2, which step 3
    ends `commit_not_in_step` (on main the record was dropped and the click went out at R0)."""
    world = _then(
        act("type", target=FIELD.id, param="text", subgoal="s2"),
        act("click", target=GO.id, subgoal="s2"),
        subs=SEARCH_ONLY,
        screen=observed(QUERY_PAGE, focus=FIELD.runtime_id),
    )
    seen = observed(QUERY_PAGE, focus=None)
    doc = element(1, "Document", "Shop", (9, 99), None)
    rest = [e for e in seen.snapshot.elements if e.id != 1]
    world.later = dataclasses.replace(
        seen, snapshot=dataclasses.replace(seen.snapshot, elements=[doc, *rest], stable=False)
    )
    run = _Run(task(), world.ports())
    outcome = run.go()
    assert _sent(world) == ["type"]
    assert (outcome.status, outcome.reason) == ("blocked", "commit_not_in_step")
    assert len(run.typed) == 1


@pytest.mark.parametrize("verb", sorted(TEXT_VERBS))
def test_an_unknown_subgoal_on_a_text_verb_never_reaches_the_latch_or_the_port(verb: str) -> None:
    """`_latch` reads the action's subgoal with no default: validation refuses an unknown
    subgoal id first (`subgoal_unknown`), so nothing is dispatched and nothing raises."""
    world = World(
        [Decision(subgoals=REPLY, actions=[act(verb, target=MESSAGE.id, text="ok",
                                                subgoal="zz")])],
        effects=[report("own_value")],
        screen=_compose(),
    )  # fmt: skip
    run = _Run(dataclasses.replace(task(), goal=REPLY_GOAL), world.ports())
    outcome = run.go()  # no StopIteration: the decision never reaches `_latch`
    assert _sent(world) == []
    assert not run.send_latched
    assert "subgoal_unknown" in dict(outcome.refusals)

