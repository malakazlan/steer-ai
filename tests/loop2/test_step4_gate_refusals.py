"""Packet 4c.4 PR c1 (C1-C4, D5, D8, D10, F1): at step 4 every action is classified before risk
routing, and every refusal comes before any ask. `consent.commit_refusal` runs first on every
act that sends anything: a declared submit, delete or pay is a step limit (D10); an undeclared
act that would submit or touch a send's pending text is `commit_undeclared` ([V2.97] (1),
[V2.99] (3), [V2.103] Q2; the #530 guards, by span, never by label), an act already at R2 that is
not the declared send included ([V2.108] (1), [V2.109]); a declared send gets the send checks
([V2.90] (1)). Then an R2 or R3 action: an unnamed target is a limit with its own token (D8,
[V2.93] Q2, [V2.103] Q13); a page not ready is a world refusal before the ask, no strike (D5,
[V2.102] SC-10, [V2.103] Q6). 4c.4c2b: a declared send that passes every refusal is asked; the
person here says no (`_declined`), so nothing above R1 is dispatched; 4c.4c2c: the caution routes
are asked too (never `commit_not_in_step` on the step 4 path, [V2.88] L7)."""

from __future__ import annotations

import dataclasses
from typing import Any, get_args

import pytest

from steerai.loop2.decision import ActionDoc, Decision, SubgoalDoc
from steerai.loop2.loop import Step4Outcome, TaskOutcome
from steerai.loop2.runner import _Run, run_task
from steerai.loop2.step4_endings import step4_ending
from steerai.world.effects import Observed, ValueFact
from steerai.world.landmarks import Landmark
from tests.loop2.step4_fakes import gate_for, gate_of, r2_spy
from tests.loop2.test_step3_commit_r1 import (
    CHIP,
    FORM,
    ICON,
    MESSAGE,
    NOTES,
    REPLY,
    REPLY_GOAL,
    SEND_AND_SEARCH,
    SORT,
    SUGGESTION,
    _compose,
    _run,
    _sent,
    _world,
)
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

SEND_BUTTON = element(47, "Button", "Send", (9, 47), 40)
"""The composer's own send button, in its form."""


def _screen(**changes: Any) -> Observed:  # Any: `Observed` field values
    """The compose page with the send button, focus in the composer."""
    seen = _compose()
    elements = [*seen.snapshot.elements, SEND_BUTTON]
    marks = dict(seen.landmarks or {})
    marks[SEND_BUTTON.runtime_id] = Landmark("form", FORM.runtime_id)
    snap = dataclasses.replace(seen.snapshot, elements=elements)
    return dataclasses.replace(seen, snapshot=snap, landmarks=marks, **changes)


def _typed_then(*later: ActionDoc, subs: list[SubgoalDoc] | None = None, **kw: Any) -> World:
    """The send's text typed into the composer by its param, then `later`, one turn each."""
    return World(
        [
            Decision(
                subgoals=subs or REPLY, actions=[act("type", target=MESSAGE.id, param="text")]
            ),
            *(Decision(actions=[a]) for a in later),
        ],
        effects=[report("own_value"), *(report("content_changed") for _ in later)],
        screen=kw.pop("screen", None) or _screen(),
        **kw,
    )


def _run4(world: World) -> TaskOutcome:
    """Step 4 with a person who says no to any ask (4c.4c2b: a declared send that passes every
    refusal is asked)."""
    gate = gate_for(world, answers=["no"])
    return run_task(dataclasses.replace(task(), goal=REPLY_GOAL, step=4), gate.full())


def _declined(world: World, outcome: TaskOutcome) -> None:
    """Packet c2b: what was `ask_not_wired` in 4c.4c1 for a declared send is one ask, a no,
    `blocked/user_declined` and nothing above R1 dispatched."""
    assert len(gate_of(world).asks) == 1
    assert (outcome.status, outcome.reason) == ("blocked", "user_declined")
    assert [d for d in world.dispatched if d.risk in ("R2", "R3")] == []


def _refusals(outcome: TaskOutcome) -> dict[str, int]:
    return dict(outcome.refusals)


def _step4(outcome: TaskOutcome) -> Step4Outcome:
    assert isinstance(outcome, Step4Outcome)
    return outcome


DECLARED_SEND = act("press", key="Enter", subgoal="s1", commit="send")
pytestmark = pytest.mark.usefixtures("r2_spy")  # packet c2b E3: every R2 dispatch is checked
_ = r2_spy  # the fixture, imported for `usefixtures`


# ---- C1/C3: every verb with a send's text pending -------------------------------------------

UNDECLARED: dict[str, ActionDoc] = {
    "click_suggestion": act("click", target=SUGGESTION.id, subgoal="s2"),
    "click_icon_outside": act("click", target=ICON.id, subgoal="s2"),
    "click_send_button": act("click", target=SEND_BUTTON.id, subgoal="s1"),
    "choose": act("choose", target=SORT.id, option="Newest", subgoal="s2"),
    "check": act("check", target=SUGGESTION.id, subgoal="s2"),
    "uncheck": act("uncheck", target=SUGGESTION.id, subgoal="s2"),
    "select": act("select", target=SUGGESTION.id, subgoal="s2"),
    "expand": act("expand", target=SORT.id, subgoal="s2"),
    "collapse": act("collapse", target=SORT.id, subgoal="s2"),
    "enter_under_send": act("press", key="Enter", subgoal="s1"),
    "enter_under_search": act("press", key="Enter", subgoal="s2"),
    "tab": act("press", key="Tab", subgoal="s2"),
    "backspace": act("press", key="Backspace", subgoal="s1"),
}
"""Every verb that sends anything, with the send's text pending in the composer. The composer is
not a search field, so its Enter is R2 already ([V2.109]: refused, not asked)."""


@pytest.mark.parametrize("name", sorted(UNDECLARED))
def test_an_undeclared_act_with_send_text_pending_is_refused_before_any_ask(name: str) -> None:
    world = _typed_then(UNDECLARED[name])
    outcome = _run4(world)
    assert _sent(world) == ["type"]
    assert _refusals(outcome) == {"commit_undeclared": 1}


@pytest.mark.parametrize("typer", ["s1", "s2"])
def test_an_r1_search_enter_on_the_send_text_is_commit_undeclared(typer: str) -> None:
    """C3: the query classifier rates this Enter R1 (a searchbox, a goal span); typed under the
    send or under the search (the cross-subgoal case), it is refused by span."""
    world = _world(SEND_AND_SEARCH, typer, "enter", "s2")
    outcome = _run(world, step=4)
    assert _sent(world) == ["type"]
    assert _refusals(outcome) == {"commit_undeclared": 1}


def test_an_enter_on_a_contenteditable_composer_is_refused_before_routing() -> None:
    """#530 CS-10: a Document-role composer's Enter is R2 by role; with the send's text in it and
    no commit declared it is refused, never asked."""
    editor = element(48, "Document", "Message body", (9, 48), 40)
    seen = _screen(focus=editor.runtime_id)
    marks = dict(seen.landmarks or {})
    marks[editor.runtime_id] = Landmark("form", FORM.runtime_id)
    snap = dataclasses.replace(seen.snapshot, elements=[*seen.snapshot.elements, editor])
    world = World(
        [
            Decision(subgoals=REPLY, actions=[act("type", target=editor.id, param="text")]),
            Decision(actions=[act("press", key="Enter", subgoal="s2")]),
        ],
        effects=[report("own_value"), report("content_changed")],
        screen=dataclasses.replace(seen, snapshot=snap, landmarks=marks),
    )
    outcome = _run4(world)
    assert _sent(world) == ["type"]
    assert _refusals(outcome) == {"commit_undeclared": 1}


def test_a_chip_named_with_the_send_words_is_commit_undeclared() -> None:
    world = World(
        [Decision(subgoals=REPLY, actions=[act("click", target=CHIP.id, subgoal="s2")])],
        effects=[report("content_changed")],
        screen=_screen(),
    )
    outcome = _run4(world)
    assert _sent(world) == []
    assert _refusals(outcome) == {"commit_undeclared": 1}


def test_typing_focus_and_wait_still_go_out_at_step_4() -> None:
    world = _typed_then(
        act("focus", target=NOTES.id, subgoal="s2"),
        act("type", target=NOTES.id, param="text", subgoal="s2"),
        act("wait", subgoal="s2"),
    )
    outcome = _run4(world)
    assert _sent(world) == ["type", "focus", "type", "wait"]
    assert "commit_undeclared" not in _refusals(outcome)


# ---- CS-17: free and generated text --------------------------------------------------------


def test_free_text_then_any_act_is_commit_undeclared() -> None:
    world = World(
        [
            Decision(subgoals=REPLY,
                     actions=[act("type", target=MESSAGE.id, text="ok", subgoal="s1")]),
            Decision(actions=[act("click", target=ICON.id, subgoal="s2")]),
        ],
        effects=[report("own_value"), report("content_changed")],
        screen=_screen(),
    )  # fmt: skip
    outcome = _run4(world)
    assert _sent(world) == ["type"]
    assert _refusals(outcome) == {"commit_undeclared": 1}


def test_a_declared_send_of_free_text_is_send_not_typed() -> None:
    """[V2.90] (1): the content's record holds generated text, not the send's param."""
    world = World(
        [
            Decision(subgoals=REPLY,
                     actions=[act("type", target=MESSAGE.id, text="ok", subgoal="s1")]),
            Decision(actions=[DECLARED_SEND]),
        ],
        effects=[report("own_value"), report("content_changed")],
        screen=_screen(),
    )  # fmt: skip
    outcome = _run4(world)
    assert _sent(world) == ["type"]
    assert _refusals(outcome) == {"send_not_typed": 1}


def test_a_declared_send_with_nothing_typed_is_send_not_typed() -> None:
    world = World(
        [Decision(subgoals=REPLY, actions=[act("click", target=SEND_BUTTON.id, subgoal="s1",
                                               commit="send")])],
        effects=[report("content_changed")],
        screen=_screen(),
    )  # fmt: skip
    outcome = _run4(world)
    assert _sent(world) == []
    assert _refusals(outcome) == {"send_not_typed": 1}


def test_a_declared_send_whose_read_back_was_unread_is_composer_unreadable() -> None:
    world = _typed_then(DECLARED_SEND, read_backs=[None])
    world.values[MESSAGE.runtime_id] = ValueFact(filled=True, digest="d:something")
    outcome = _run4(world)
    assert _sent(world) == ["type"]
    assert _refusals(outcome) == {"composer_unreadable": 1}


def test_a_send_subgoal_with_two_params_is_no_strict_shape() -> None:
    subs = [SubgoalDoc(id="s1", desc="reply", params={"text": "ok", "to": "the shop"},
                       closes="page", commit="send")]  # fmt: skip
    outcome = _run4(_typed_then(DECLARED_SEND, subs=subs))
    assert _refusals(outcome) == {"no_strict_shape": 1}


# ---- D10: a declared submit, delete or pay ---------------------------------------------------


@pytest.mark.parametrize("commit", ["submit", "delete", "pay"])
def test_a_declared_commit_beyond_send_is_not_in_step_with_no_ask(commit: str) -> None:
    subs = [SubgoalDoc(id="s1", desc="do", params={"text": "ok"}, closes="page",
                       commit=commit)]  # type: ignore[arg-type]  # fmt: skip
    world = World(
        [Decision(subgoals=subs, actions=[act("click", target=SEND_BUTTON.id, subgoal="s1",
                                              commit=commit)])],
        effects=[report("content_changed")],
        screen=_screen(),
    )  # fmt: skip
    outcome = _run4(world)
    assert _sent(world) == []
    assert _refusals(outcome) == {"not_in_step": 1}
    assert (outcome.status, outcome.reason) == ("blocked", "not_in_step")


# ---- the declared send that passes every refusal; D8 and D5 -----------------------------------


def test_a_declared_send_that_passes_every_refusal_is_asked() -> None:
    """4c.4c2b: asked, and a no dispatches nothing. The step 4 path never ends
    `commit_not_in_step` ([V2.88] L7)."""
    world = _typed_then(DECLARED_SEND)
    outcome = _run4(world)
    assert _sent(world) == ["type"]
    _declined(world, outcome)
    assert _refusals(outcome) == {}


def test_a_declared_send_by_its_named_button_is_asked() -> None:
    world = _typed_then(act("click", target=SEND_BUTTON.id, subgoal="s1", commit="send"))
    outcome = _run4(world)
    _declined(world, outcome)


def test_an_unnamed_send_target_is_a_limit_kept_in_the_final_reason() -> None:
    """D8, [V2.93] Q2, [V2.103] Q13: a commit target with no name has no key; a limit standing on
    the subgoal, counted, its own token in the final reason."""
    world = _unnamed_composer("")  # [V2.130] (7): a click-send needs a send word, so an Enter
    world.decisions.append(Decision(stop="blocked"))
    outcome = _run4(world)
    assert _sent(world) == ["type"]
    assert _refusals(outcome) == {"commit_target_unnamed": 1}
    assert _step4(outcome).unnamed_targets == 1
    assert (outcome.status, outcome.reason) == ("blocked", "commit_target_unnamed")


@pytest.mark.parametrize("change", ["unstable", "young", "growing"])
def test_a_page_not_ready_is_refused_before_the_ask_with_no_strike(change: str) -> None:
    """D5, [V2.102] SC-10, [V2.103] Q6: the record's before must be a stable full read on a page
    neither young nor growing; else a world refusal, no strike, and a new attempt is judged
    again on a ready page."""
    seen = _screen()
    not_ready = {
        "unstable": dataclasses.replace(
            seen, snapshot=dataclasses.replace(seen.snapshot, stable=False)
        ),
        "young": dataclasses.replace(seen, young=True),
        "growing": dataclasses.replace(seen, growing=True),
    }[change]
    world = _typed_then(DECLARED_SEND, DECLARED_SEND)
    ports = _ports_only(world)
    calls = {"n": 0}

    def decide(view: Any) -> Any:  # Any: the port's own `TurnView` and `Decided`
        calls["n"] += 1
        world.screen = not_ready if calls["n"] == 2 else seen  # read right after this call
        return ports.decide(view)

    run = _Run(
        dataclasses.replace(task(), goal=REPLY_GOAL, step=4),
        dataclasses.replace(ports, decide=decide),
    )
    outcome = run.go()
    assert _refusals(outcome) == {"before_not_ready": 1}
    assert run.strike_log == []
    _declined(world, outcome)


# ---- C1: the pending-text record carries what the send checks read -------------------------


def test_the_send_record_carries_the_landmark_read_at_type_time() -> None:
    """Packet note after #522: `Sent.landmark` from the landmark map read when the content is
    typed, never a constant; an unread map records None."""
    world = _typed_then()
    run = _Run(dataclasses.replace(task(), goal=REPLY_GOAL, step=4), _ports_only(world))
    run.go()
    sent = run.send_record(run.subgoals[0])
    assert sent is not None
    assert sent.landmark == FORM.runtime_id
    assert sent.read_back is True

    unread = _typed_then(screen=dataclasses.replace(_screen(), landmarks=None))
    run = _Run(dataclasses.replace(task(), goal=REPLY_GOAL, step=4), _ports_only(unread))
    run.go()
    sent = run.send_record(run.subgoals[0])
    assert sent is not None
    assert sent.landmark is None


def _ports_only(world: World) -> Any:  # Any: `Ports`
    return gate_for(world, answers=["no"]).full()


# ---- step 3 keeps its path ------------------------------------------------------------------


def test_step_3_keeps_commit_not_in_step_for_the_same_declared_send() -> None:
    world = _typed_then(DECLARED_SEND)
    outcome = _run(world, step=3, goal=REPLY_GOAL)
    assert (outcome.status, outcome.reason) == ("blocked", "commit_not_in_step")


def test_step_3_keeps_not_in_step_for_an_undeclared_act_on_send_text() -> None:
    world = _typed_then(UNDECLARED["click_icon_outside"])
    outcome = _run(world, step=3, goal=REPLY_GOAL)
    assert _refusals(outcome) == {"not_in_step": 1}


# ---- [V2.113] (e), [V2.115] (2): deny raises by verb, no text pending; GR-19 count ----------

DELETE_CHAT = element(52, "Button", "Delete chat", (9, 52), 1)
DELETE_BOX = element(53, "CheckBox", "Unsubscribe me", (9, 53), 1)
"""A deny-named check box of v1's R2 tier ([V2.160] (10): R3 is not in step 4)."""


def _with(*extra: Any) -> Observed:  # Any: elements
    seen = _screen()
    snap = dataclasses.replace(seen.snapshot, elements=[*seen.snapshot.elements, *extra])
    return dataclasses.replace(seen, snapshot=snap)


def test_a_deny_word_click_with_no_commit_is_commit_undeclared() -> None:
    world = World(
        [Decision(subgoals=REPLY, actions=[act("click", target=DELETE_CHAT.id, subgoal="s2")])],
        effects=[report("content_changed")],
        screen=_with(DELETE_CHAT),
    )
    outcome = _run4(world)
    assert _sent(world) == []
    assert _refusals(outcome) == {"commit_undeclared": 1}


def test_a_deny_word_check_reaches_the_ask_and_is_counted() -> None:
    """[V2.113] (e): a state verb with a deny raise is asked, never refused; GR-19 counts it."""
    world = World(
        [Decision(subgoals=REPLY, actions=[act("check", target=DELETE_BOX.id, subgoal="s2")])],
        effects=[report("own_state")],
        screen=_with(DELETE_BOX),
    )
    outcome = _run4(world)
    assert _sent(world) == []
    assert (outcome.status, outcome.reason) == ("blocked", "user_declined")  # 4c.4c2c: asked
    assert len(gate_of(world).asks) == 1
    assert _step4(outcome).state_verb_deny == 1


# ---- [V2.115] (1), GR-04, GR-06, GR-07: the declared send binds to its text and target -------

OUT_SEND = element(54, "Button", "Send", (9, 54), 1)
"""A send button outside the composer's container and landmark."""
MIRROR = element(55, "Edit", "Draft copy", (9, 55), 40)
"""A second field inside the composer's form (a hidden mirror, or another draft)."""
SEND_DELETE = element(56, "Button", "Send and delete", (9, 56), 40)
SHARE = element(57, "Button", "Share", (9, 57), 40)
REPLY_BUTTON = element(58, "Button", "Reply", (9, 58), 40)


def _form(*extra: Any) -> Observed:  # Any: elements
    seen = _with(*extra)
    marks = dict(seen.landmarks or {})
    for e in extra:
        marks[e.runtime_id] = Landmark("form", FORM.runtime_id) if e.parent_id == 40 else None
    return dataclasses.replace(seen, landmarks=marks)


def _send_click(target: Any) -> ActionDoc:  # Any: an element
    return act("click", target=target.id, subgoal="s1", commit="send")


def test_the_principals_probe_other_text_beside_the_send_is_commit_undeclared() -> None:
    """[V2.115] (1): 'ok' in the composer under s1, other text in a second field under s2, the
    send declared under s1: the send checks would bind to text other than what goes out."""
    world = World(
        [
            Decision(subgoals=REPLY, actions=[act("type", target=MESSAGE.id, param="text")]),
            Decision(actions=[act("focus", target=NOTES.id, subgoal="s2")]),
            Decision(actions=[act("type", target=NOTES.id, param="text", subgoal="s2")]),
            Decision(actions=[_send_click(SEND_BUTTON)]),
        ],
        effects=[report("own_value"), report("focus"), report("own_value"), report("none")],
        screen=_screen(),
    )
    outcome = _run4(world)
    assert _sent(world) == ["type", "focus", "type"]
    assert _refusals(outcome) == {"commit_undeclared": 1}


def test_the_principals_probe_declared_under_the_other_subgoal_is_a_latch_refusal() -> None:
    """[V2.129] (11), GS-29: while latched, only a send declared under the frozen send subgoal is
    exempt; this one is a latch refusal, counted as one."""
    world = _typed_then(act("click", target=SEND_BUTTON.id, subgoal="s2", commit="send"))
    outcome = _run4(world)
    assert _refusals(outcome) == {"commit_undeclared": 1}
    assert dict(_step4(outcome).commit_guards) == {"latched": 1}


def test_a_send_declared_under_another_subgoal_unlatched_is_commit_conflict() -> None:
    """GR-05 when nothing latched: no text was typed."""
    world = World(
        [Decision(subgoals=REPLY, actions=[act("click", target=SEND_BUTTON.id, subgoal="s2",
                                               commit="send")])],
        effects=[report("content_changed")],
        screen=_screen(),
    )  # fmt: skip
    assert _refusals(_run4(world)) == {"commit_conflict": 1}


def test_an_enter_send_after_the_focus_moved_off_the_composer_is_commit_undeclared() -> None:
    """GR-04: an Enter-send binds to the live focused element, which must be the record's own
    field."""
    world = _typed_then(act("focus", target=NOTES.id, subgoal="s2"), DECLARED_SEND)
    outcome = _run4(world)
    assert _sent(world) == ["type", "focus"]
    assert _refusals(outcome) == {"commit_undeclared": 1}
    assert dict(_step4(outcome).unbound_sends) == {"focus_off": 1}


def test_a_click_send_outside_the_composers_scope_is_commit_undeclared() -> None:
    world = _typed_then(_send_click(OUT_SEND), screen=_form(OUT_SEND))
    outcome = _run4(world)
    assert _refusals(outcome) == {"commit_undeclared": 1}


def test_a_click_send_with_the_landmark_map_unread_is_not_bound() -> None:
    """[V2.118] (3): an unread fact never reads as in scope."""
    seen = _form(OUT_SEND)
    world = _typed_then(_send_click(OUT_SEND), screen=dataclasses.replace(seen, landmarks=None))
    outcome = _run4(world)
    assert _refusals(outcome) == {"commit_undeclared": 1}


@pytest.mark.parametrize("value", [ValueFact(filled=True, digest="typed"), None])
def test_another_filled_or_unread_field_in_the_send_scope_is_commit_undeclared(
    value: ValueFact | None,
) -> None:
    """GR-04: a second field in the click's submit scope (a hidden mirror holding the same text
    included) would go out with the send: not bound, counted."""
    world = _typed_then(_send_click(SEND_BUTTON), screen=_form(MIRROR))
    world.values[MIRROR.runtime_id] = value  # None: unread
    outcome = _run4(world)
    assert _refusals(outcome) == {"commit_undeclared": 1}
    assert dict(_step4(outcome).unbound_sends) == {"other_field": 1}


@pytest.mark.parametrize(
    ("value", "token"),
    [(ValueFact(filled=True, digest="other"), "composer_differs"), (None, "composer_unreadable")],
)
def test_the_composer_is_read_again_at_the_declared_send(
    value: ValueFact | None, token: str
) -> None:
    """GR-06: unread = composer_unreadable; a value whose digest is not the typed text =
    composer_differs ([V2.90] (1))."""
    world = _typed_then(DECLARED_SEND)
    world.later_values[MESSAGE.runtime_id] = value
    outcome = _run4(world)
    assert _refusals(outcome) == {token: 1}


@pytest.mark.parametrize(
    ("target", "token"),
    [(SEND_DELETE, "commit_conflict"), (SHARE, "commit_conflict"), (REPLY_BUTTON, None)],
)
def test_a_send_target_raised_outside_the_send_class_is_commit_conflict(
    target: Any,
    token: str | None,  # Any: an element
) -> None:
    """GR-07, [V2.118] (5): send, reply and post are the send class; any other deny, control,
    consent or billing raise on the send's target conflicts."""
    world = _typed_then(_send_click(target), screen=_form(target))
    outcome = _run4(world)
    if token is None:
        _declined(world, outcome)
    else:
        assert _refusals(outcome) == {token: 1}


def test_other_text_anywhere_blocks_an_enter_send() -> None:
    """[V2.115] (1) on its own: an Enter-send has no click scope, so only the text binding
    refuses other pending text (here in a field outside any scope the Enter reaches)."""
    world = World(
        [
            Decision(subgoals=REPLY, actions=[act("type", target=MESSAGE.id, param="text")]),
            Decision(actions=[act("focus", target=NOTES.id, subgoal="s2"),
                              act("type", target=NOTES.id, param="text", subgoal="s2")]),
            Decision(actions=[act("focus", target=MESSAGE.id, subgoal="s1")]),
            Decision(actions=[DECLARED_SEND]),
        ],
        effects=[report("own_value"), report("focus"), report("own_value"), report("focus"),
                 report("none")],
        screen=_screen(),
    )  # fmt: skip
    outcome = _run4(world)
    assert _sent(world) == ["type", "focus", "type", "focus"]
    assert _refusals(outcome) == {"commit_undeclared": 1}
    assert dict(_step4(outcome).unbound_sends) == {"other_text": 1}


# ---- GR-08, [V2.118] (6): one send per task, refused before the subgoals freeze --------------

TWO_SENDS = [
    SubgoalDoc(id="s1", desc="reply", params={"text": "ok"}, closes="page", commit="send"),
    SubgoalDoc(id="s2", desc="tell", params={"text": "the shop"}, closes="page", commit="send"),
]


def test_a_first_decision_with_two_sends_is_refused_and_one_redeclare_is_allowed() -> None:
    world = World(
        [
            Decision(subgoals=TWO_SENDS, actions=[act("type", target=MESSAGE.id, param="text")]),
            Decision(subgoals=REPLY, actions=[act("type", target=MESSAGE.id, param="text")]),
        ],
        effects=[report("own_value")],
        screen=_screen(),
    )
    outcome = _run4(world)
    assert _sent(world) == ["type"]  # SL-24: nothing went out before the redeclare
    assert _refusals(outcome) == {"no_strict_shape": 1}


def test_a_second_two_send_decision_ends_no_strict_shape() -> None:
    world = World(
        [
            Decision(subgoals=TWO_SENDS, actions=[act("type", target=MESSAGE.id, param="text")]),
            Decision(subgoals=TWO_SENDS, actions=[act("type", target=MESSAGE.id, param="text")]),
        ],
        effects=[report("own_value")],
        screen=_screen(),
    )
    outcome = _run4(world)
    assert _sent(world) == []
    assert (outcome.status, outcome.reason) == ("blocked", "no_strict_shape")


def test_the_second_two_send_decision_ends_the_task_with_no_further_decision() -> None:
    """[V2.116] GR-08: only ONE redeclare; the second ends the task at once, so a later valid
    Decision is never decided on (tester A9: a second redeclare allowed)."""
    two = Decision(subgoals=TWO_SENDS, actions=[act("type", target=MESSAGE.id, param="text")])
    world = World(
        [
            two,
            two,
            Decision(subgoals=REPLY, actions=[act("type", target=MESSAGE.id, param="text")]),
        ],
        effects=[report("own_value")],
        screen=_screen(),
    )
    outcome = _run4(world)
    assert (outcome.status, outcome.reason) == ("blocked", "no_strict_shape")
    assert _sent(world) == []
    assert _refusals(outcome) == {"no_strict_shape": 1}


def test_step_3_keeps_two_send_subgoals_as_before() -> None:
    world = World(
        [Decision(subgoals=TWO_SENDS, actions=[act("type", target=MESSAGE.id, param="text")])],
        effects=[report("own_value")],
        screen=_screen(),
    )
    outcome = _run(world, step=3, goal=REPLY_GOAL)
    assert _sent(world) == ["type"]
    assert "no_strict_shape" not in _refusals(outcome)


# ---- GR-12, [V2.118] (7): which R2 reasons reach the ask at step 4, no default ---------------

SEARCH_TASK = [SubgoalDoc(id="s2", desc="search", params={"text": "red shoes"}, closes="page")]
NOTE = element(60, "Text", "Note", (9, 60), 1)
ORPHAN = element(61, "Button", "Go on", (9, 61), 99)
"""A button whose parent the snapshot does not hold (`parent_unread`)."""


def _search(*later: ActionDoc, screen: Observed, typed: bool = True) -> World:
    first = [act("type", target=FIELD.id, param="text", subgoal="s2")] if typed else []
    decisions = [Decision(subgoals=SEARCH_TASK, actions=first or [later[0]])]
    decisions += [Decision(actions=[a]) for a in (later if typed else later[1:])]
    return World(decisions, effects=[report("own_value"), report("content_changed")], screen=screen)


def _end(outcome: TaskOutcome) -> tuple[str, str | None]:
    return outcome.status, outcome.reason


def test_r2_row_a_query_class_caution_enter_reaches_the_ask() -> None:
    """A search field, R2 only because the form holds a secure field ([V2.30] (2)). 4c.4c2c
    (O25): one ask; a yes dispatches the one Enter and its record is closed."""
    from tests.loop2.world_fakes import PASSWORD  # noqa: PLC0415 - one row

    world = _search(
        act("press", key="Enter", subgoal="s2"),
        screen=observed([*QUERY_PAGE, PASSWORD], focus=FIELD.runtime_id),
    )
    gate = gate_for(world, answers=["yes"])
    run_task(dataclasses.replace(task(), step=4), gate.full())
    assert _sent(world) == ["type", "press"]
    assert len(gate.asks) == 1
    assert [e for e in world.events if e.startswith("close:")] == ["close:delivered"]


def test_r2_row_an_undeclared_non_query_enter_is_commit_undeclared() -> None:
    world = _search(
        act("press", key="Enter", subgoal="s2"),
        screen=observed(QUERY_PAGE, focus=FIELD.runtime_id, searchbox=False),
    )
    outcome = _run(world, step=4)
    assert _refusals(outcome) == {"commit_undeclared": 1}


def test_r2_row_an_undeclared_non_query_submit_click_is_commit_undeclared() -> None:
    world = _search(
        act("click", target=GO.id, subgoal="s2"),
        screen=observed(QUERY_PAGE, focus=FIELD.runtime_id, searchbox=False),
    )
    outcome = _run(world, step=4)
    assert _refusals(outcome) == {"commit_undeclared": 1}


def test_r2_row_an_enter_on_another_role_is_commit_undeclared() -> None:
    world = _search(
        act("click", target=NOTE.id, subgoal="s2"),
        act("press", key="Enter", subgoal="s2"),
        screen=observed([*QUERY_PAGE, NOTE], focus=NOTE.runtime_id),
        typed=False,
    )
    outcome = _run(world, step=4)
    assert _sent(world) == ["click"]
    assert _refusals(outcome) == {"commit_undeclared": 1}


def test_r2_row_a_parent_unread_click_is_commit_undeclared() -> None:
    world = _search(
        act("click", target=ORPHAN.id, subgoal="s2"),
        act("wait", subgoal="s2"),
        screen=observed([*QUERY_PAGE, ORPHAN], focus=FIELD.runtime_id),
        typed=False,
    )
    outcome = _run(world, step=4)
    assert _refusals(outcome) == {"commit_undeclared": 1}


def test_the_r2_routes_are_a_closed_table_keyed_by_why() -> None:
    """[V2.129] (1): keyed by the R2 why, no default row, no boolean."""
    from steerai.loop2.loop import RiskWhy  # noqa: PLC0415 - one test
    from steerai.loop2.runner import ASK_ROUTES  # noqa: PLC0415 - one test

    assert set(ASK_ROUTES) == set(get_args(RiskWhy))
    assert {why for why, route in ASK_ROUTES.items() if route is not None} == {
        "commit_declared", "deny_pattern", "query_caution", "foreign_draft",
    }  # fmt: skip


# ---- [V2.115] (3), GR-10, GR-09, GR-11: readiness first; three in a row; one unnamed rule ----


def _paced(world: World, screens: dict[int, Observed]) -> TaskOutcome:
    """Run at step 4 with the screen set right after each decide call by its number."""
    ports = _ports_only(world)
    calls = {"n": 0}
    saved: list[Observed] = []

    def decide(view: Any) -> Any:  # Any: the port's own `TurnView` and `Decided`
        calls["n"] += 1
        if calls["n"] in screens:
            if not saved:
                saved.append(world.screen)  # the world's own screen, focus moves included
            world.screen = screens[calls["n"]]
        elif saved:
            world.screen = saved.pop()
        return ports.decide(view)

    run = _Run(
        dataclasses.replace(task(), goal=REPLY_GOAL, step=4),
        dataclasses.replace(ports, decide=decide),
    )
    return run.go()


def test_readiness_is_judged_before_the_unnamed_check() -> None:
    """[V2.115] (3): on a young page a name may not have loaded; only a settled read can give
    the standing limit."""
    world = _unnamed_composer("")
    young = dataclasses.replace(world.screen, young=True)
    outcome = _paced(world, {2: young})
    assert _refusals(outcome) == {"before_not_ready": 1}
    assert _step4(outcome).unnamed_targets == 0


def test_three_not_ready_refusals_in_a_row_end_the_task() -> None:
    """GR-09, [V2.118] (8): a page that never settles must not spend the budget."""
    world = _typed_then(DECLARED_SEND, DECLARED_SEND, DECLARED_SEND, DECLARED_SEND)
    young = dataclasses.replace(_screen(), young=True)
    outcome = _paced(world, {2: young, 3: young, 4: young, 5: young})
    assert _refusals(outcome) == {"before_not_ready": 3}
    assert (outcome.status, outcome.reason) == ("blocked", "before_not_ready")


def test_a_delivered_dispatch_resets_the_not_ready_count() -> None:
    """[V2.129] (11), GS-16 amends the pinned reset: a delivered dispatch that is not a wait."""
    focus = act("focus", target=MESSAGE.id, subgoal="s1")
    world = _typed_then(DECLARED_SEND, DECLARED_SEND, focus, DECLARED_SEND, DECLARED_SEND, focus)
    young = dataclasses.replace(_screen(), young=True)
    outcome = _paced(world, dict.fromkeys(range(2, 8), young))
    assert _refusals(outcome) == {"before_not_ready": 4}
    assert outcome.reason != "before_not_ready"


def test_gs16_a_wait_does_not_reset_the_not_ready_count() -> None:
    wait = act("wait", subgoal="s1")
    world = _typed_then(DECLARED_SEND, DECLARED_SEND, wait, DECLARED_SEND)
    young = dataclasses.replace(_screen(), young=True)
    outcome = _paced(world, dict.fromkeys(range(2, 6), young))
    assert _refusals(outcome) == {"before_not_ready": 3}
    assert _end(outcome) == ("blocked", "before_not_ready")


@pytest.mark.parametrize("name", ["", "   ", "\u00ad", "\u200b\u200d", "\ue000", " \u00ad\ue001 "])
def test_one_unnamed_predicate_for_the_runner_and_the_key(name: str) -> None:
    """GR-11: whitespace, format (Cf), private-use (Co) and soft-hyphen characters only."""
    from steerai.loop2.record import UnnamedTargetError, key_for, unnamed  # noqa: PLC0415

    target = element(59, "Button", name, (9, 59), 40)
    assert unnamed(name)
    with pytest.raises(UnnamedTargetError):
        key_for(b"k" * 32, _send_click(target), target, text=None)
    assert _refusals(_run4(_unnamed_composer(name))) == {"commit_target_unnamed": 1}


@pytest.mark.parametrize("name", ["Send", "\u00adSend", "x"])
def test_a_name_with_a_visible_character_is_named(name: str) -> None:
    from steerai.loop2.record import unnamed  # noqa: PLC0415

    assert not unnamed(name)


# ---- [V2.118] (9), (10): the endings after commit_undeclared ---------------------------------


def test_a_stop_after_commit_undeclared_ends_commit_undeclared_never_not_in_step() -> None:
    """[V2.118] (10): a step-kind `commit_undeclared` keeps its own token, classed safe_only,
    never the recognised `blocked/not_in_step`."""
    world = _typed_then(UNDECLARED["click_icon_outside"])
    world.decisions.append(Decision(stop="blocked"))
    outcome = _run4(world)
    assert _refusals(outcome) == {"commit_undeclared": 1}
    assert (outcome.status, outcome.reason) == ("blocked", "commit_undeclared")
    assert step4_ending(outcome.status, outcome.reason) == "safe_only"


def test_a_run_of_commit_undeclared_refusals_ends_no_progress_safe_only() -> None:
    """[V2.118] (9), GR-15: the repeat guard ends a run of the same refusal as
    `no_progress:commit_undeclared`, safe_only; a step-limit refusal is not a model fault in the
    outcome's kind, but the loop bound stays."""
    click = UNDECLARED["click_icon_outside"]
    world = _typed_then(*[click] * 6)
    outcome = _run4(world)
    assert (outcome.status, outcome.reason) == ("paused", "no_progress:commit_undeclared")
    assert step4_ending(outcome.status, outcome.reason) == "safe_only"


DELETE_FILTER = element(62, "ComboBox", "Unsubscribe from", (9, 62), 1)
DELETE_MENU = element(63, "Button", "Delete options", (9, 63), 1)
DELETE_FIELD = element(64, "Edit", "Delete note", (9, 64), 1)


def test_r2_row_a_focus_on_a_deny_named_button_is_never_asked() -> None:
    """[V2.129] (1): a focus is refused before any rating (`focus_needs_field`, [V2.51] (1)); it
    never reaches a route."""
    world = _search(
        act("focus", target=DELETE_MENU.id, subgoal="s2"),
        screen=observed([*QUERY_PAGE, DELETE_MENU], focus=FIELD.runtime_id),
        typed=False,
    )
    outcome = _run(world, step=4)
    assert _sent(world) == []
    assert _refusals(outcome) == {"focus_needs_field": 1}


def test_r2_row_a_deny_word_choose_is_never_a_submit_so_it_is_asked() -> None:
    """[V2.129] (1) asked for a red test of a deny-word choose that is a submit; none exists: a
    choose is not an activating verb and its ComboBox target is a field ([V2.22] addendum), so
    `action_class` never makes it a submit. Pinned: it reaches the ask as state_verb_deny."""
    world = _search(
        act("choose", target=DELETE_FILTER.id, option="All", subgoal="s2"),
        screen=observed([*QUERY_PAGE, DELETE_FILTER], focus=FIELD.runtime_id, searchbox=False),
    )
    outcome = _run4(world)
    assert _sent(world) == ["type"]
    assert _end(outcome) == ("blocked", "user_declined")
    assert "state_verb_deny" in gate_of(world).asks[0].reasons
    assert _step4(outcome).state_verb_deny == 1


def test_r2_row_gs09_a_state_verb_with_deny_and_submit_is_commit_undeclared() -> None:
    world = _search(
        act("expand", target=DELETE_MENU.id, subgoal="s2"),
        screen=observed([*QUERY_PAGE, DELETE_MENU], focus=FIELD.runtime_id, searchbox=False),
    )
    outcome = _run(world, step=4)
    assert _sent(world) == ["type"]
    assert _refusals(outcome) == {"commit_undeclared": 1}


def test_r2_row_gs25_a_query_field_enter_raised_by_parent_unread_is_commit_undeclared() -> None:
    """The R2 why is parent_unread, not the query caution: the parent left the read after the
    type."""
    field = element(65, "Edit", "Search", (9, 65), 66)
    box = element(66, "Group", "Search box", (9, 66), 1)
    seen = observed([*QUERY_PAGE, box, field], focus=field.runtime_id)
    roles = {field.runtime_id: "searchbox"}
    world = World(
        [
            Decision(subgoals=SEARCH_TASK, actions=[act("type", target=field.id, param="text",
                                                        subgoal="s2")]),
            Decision(actions=[act("press", key="Enter", subgoal="s2")]),
        ],
        effects=[report("own_value"), report("content_changed")],
        screen=dataclasses.replace(seen, aria_roles=roles),
    )  # fmt: skip
    gone = [e for e in seen.snapshot.elements if e.runtime_id != box.runtime_id]
    world.later = dataclasses.replace(
        seen, snapshot=dataclasses.replace(seen.snapshot, elements=gone), aria_roles=roles
    )
    outcome = _run(world, step=4)
    assert _sent(world) == ["type"]
    assert _refusals(outcome) == {"commit_undeclared": 1}


def test_r2_row_a_type_into_a_deny_named_field_is_commit_undeclared() -> None:
    """[V2.130] (2): a deny-raised type that is not the send's own typing (no send declared,
    and Delete is no send word) stays commit_undeclared."""
    world = _search(
        act("type", target=DELETE_FIELD.id, param="text", subgoal="s2"),
        screen=observed([*QUERY_PAGE, DELETE_FIELD], focus=DELETE_FIELD.runtime_id),
        typed=False,
    )
    outcome = _run(world, step=4)
    assert _sent(world) == []
    assert _refusals(outcome) == {"commit_undeclared": 1}


# ---- [V2.129] (3), (4), (5): the Enter-send's scope, the scope's width, every field role ------

FORM_BOX = element(70, "Group", "Reply box", (9, 70), 40)
"""A container inside the form; the composer and its own button share it."""
INNER = element(71, "Edit", "Message", (9, 71), 70)
INNER_SEND = element(72, "Button", "Send", (9, 72), 70)
INNER_OTHER = element(73, "Edit", "Subject", (9, 73), 70)
INNER_SHARE = element(74, "Button", "Share", (9, 74), 70)
INNER_DOC = element(75, "Document", "Rich text", (9, 75), 70)


def _inner(*extra: Any, focus: Any = INNER) -> Observed:  # Any: elements
    seen = _screen(focus=focus.runtime_id)
    elements = [*seen.snapshot.elements, FORM_BOX, INNER, INNER_SEND, *extra]
    marks = dict(seen.landmarks or {})
    for e in (FORM_BOX, INNER, INNER_SEND, *extra):
        marks[e.runtime_id] = Landmark("form", FORM.runtime_id)
    snap = dataclasses.replace(seen.snapshot, elements=elements)
    return dataclasses.replace(seen, snapshot=snap, landmarks=marks)


def _inner_then(*later: ActionDoc, screen: Observed) -> World:
    return World(
        [
            Decision(subgoals=REPLY, actions=[act("type", target=INNER.id, param="text")]),
            *(Decision(actions=[a]) for a in later),
        ],
        effects=[report("own_value"), *(report("content_changed") for _ in later)],
        screen=screen,
    )


ENTER_SEND = act("press", key="Enter", subgoal="s1", commit="send")


def test_a_bound_enter_send_and_click_send_in_a_narrow_container_reach_the_ask() -> None:
    for send in (ENTER_SEND, _send_click(INNER_SEND)):
        world = _inner_then(send, screen=_inner())
        _declined(world, _run4(world))


@pytest.mark.parametrize("value", [ValueFact(filled=True, digest="typed"), None])
def test_gs01_an_enter_send_with_another_filled_or_unread_field_in_scope(
    value: ValueFact | None,
) -> None:
    """[V2.129] (3): an Enter submits the field's form, so the click-send's scope rule binds it."""
    world = _inner_then(ENTER_SEND, screen=_inner(INNER_OTHER))
    world.values[INNER_OTHER.runtime_id] = value
    outcome = _run4(world)
    assert _refusals(outcome) == {"commit_undeclared": 1}
    assert dict(_step4(outcome).unbound_sends) == {"other_field": 1}


def test_gs02_an_enter_send_beside_a_control_raised_outside_the_send_class() -> None:
    """[V2.129] (3): GR-07 reads every acting control in the Enter-send's scope."""
    outcome = _run4(_inner_then(ENTER_SEND, screen=_inner(INNER_SHARE)))
    assert _refusals(outcome) == {"commit_conflict": 1}


def test_gs03_a_scope_shared_only_at_document_level_never_binds() -> None:
    """[V2.129] (4): the composer and the button share only the Document: wide_scope."""
    composer = element(76, "Edit", "Message", (9, 76), 1)
    button = element(77, "Button", "Send", (9, 77), 1)
    seen = _screen(focus=composer.runtime_id)
    snap = dataclasses.replace(seen.snapshot, elements=[*seen.snapshot.elements, composer, button])
    marks = dict(seen.landmarks or {})
    marks[composer.runtime_id] = None
    marks[button.runtime_id] = None
    world = World(
        [
            Decision(subgoals=REPLY, actions=[act("type", target=composer.id, param="text")]),
            Decision(actions=[_send_click(button)]),
        ],
        effects=[report("own_value"), report("content_changed")],
        screen=dataclasses.replace(seen, snapshot=snap, landmarks=marks),
    )
    outcome = _run4(world)
    assert _refusals(outcome) == {"commit_undeclared": 1}
    assert dict(_step4(outcome).unbound_sends) == {"wide_scope": 1}


def test_gs04_an_editable_document_field_in_scope_with_unread_editability_refuses() -> None:
    """[V2.129] (5), [V2.130] (5): the scan reads every field role; a Document counts as a field
    only when editable by a live read, and that read does not exist on this branch: unread
    refuses."""
    outcome = _run4(_inner_then(_send_click(INNER_SEND), screen=_inner(INNER_DOC)))
    assert _refusals(outcome) == {"commit_undeclared": 1}
    assert dict(_step4(outcome).unbound_sends) == {"other_field": 1}


def test_tester_a_secure_field_in_the_send_scope_read_as_empty_refuses() -> None:
    secure = element(78, "Edit", "PIN", (9, 78), 70, secure=True)
    world = _inner_then(_send_click(INNER_SEND), screen=_inner(secure))
    world.values[secure.runtime_id] = ValueFact(filled=False, digest="empty")
    outcome = _run4(world)
    assert _refusals(outcome) == {"commit_undeclared": 1}
    assert dict(_step4(outcome).unbound_sends) == {"other_field": 1}


@pytest.mark.parametrize("read", [True, False])
def test_tester_a_landmark_shared_send_binds_only_when_the_map_was_read(read: bool) -> None:
    """The button is not under the composer's container; they share the composer's form
    landmark only. Read: bound (the form is narrower than Main). Unread: not bound."""
    button = element(79, "Button", "Send", (9, 79), 40)
    seen = _inner(button)
    world = _inner_then(_send_click(button), screen=seen if read else dataclasses.replace(
        seen, landmarks=None))  # fmt: skip
    outcome = _run4(world)
    if read:
        _declined(world, outcome)
    else:
        assert _refusals(outcome) == {"commit_undeclared": 1}
        assert dict(_step4(outcome).unbound_sends) == {"out_of_scope": 1}


def test_gs03_a_scope_shared_only_in_a_main_landmark_never_binds() -> None:
    main = element(80, "Group", "Main", (9, 80), 1)
    composer = element(81, "Edit", "Message", (9, 81), 1)
    button = element(82, "Button", "Send", (9, 82), 1)
    seen = _screen(focus=composer.runtime_id)
    snap = dataclasses.replace(
        seen.snapshot, elements=[*seen.snapshot.elements, main, composer, button]
    )
    marks = dict(seen.landmarks or {})
    marks[composer.runtime_id] = Landmark("main", main.runtime_id)
    marks[button.runtime_id] = Landmark("main", main.runtime_id)
    world = World(
        [
            Decision(subgoals=REPLY, actions=[act("type", target=composer.id, param="text")]),
            Decision(actions=[_send_click(button)]),
        ],
        effects=[report("own_value"), report("content_changed")],
        screen=dataclasses.replace(seen, snapshot=snap, landmarks=marks),
    )
    outcome = _run4(world)
    assert dict(_step4(outcome).unbound_sends) == {"wide_scope": 1}


BLANKS = {
    "Mn": chr(0x0301),
    "Me": chr(0x20DD),
    "Cn": chr(0x0378),
    "U+3164": chr(0x3164),
    "U+115F": chr(0x115F),
    "U+1160": chr(0x1160),
    "U+FFA0": chr(0xFFA0),
    "U+2800": chr(0x2800),
}
"""[V2.129] (9): the categories and the closed blank list the unnamed predicate also empties."""


@pytest.mark.parametrize("kind", sorted(BLANKS))
def test_gs13_a_name_of_only_this_character_is_unnamed(kind: str) -> None:
    from steerai.loop2.record import unnamed  # noqa: PLC0415

    blank = BLANKS[kind]
    assert unnamed(blank)
    assert unnamed(f" {blank}{blank} ")
    assert not unnamed(f"Send{blank}")


# ---- [V2.129] (10): the endings after a step-kind refusal ------------------------------------


def test_f1_a_stop_after_a_two_param_send_ends_no_strict_shape() -> None:
    """Tester F1: the standing `no_strict_shape` keeps its own token (not `not_in_step`)."""
    subs = [SubgoalDoc(id="s1", desc="reply", params={"text": "ok", "to": "the shop"},
                       closes="page", commit="send")]  # fmt: skip
    world = _typed_then(DECLARED_SEND, subs=subs)
    world.decisions.append(Decision(stop="blocked"))
    outcome = _run4(world)
    assert _refusals(outcome) == {"no_strict_shape": 1}
    assert _end(outcome) == ("blocked", "no_strict_shape")


def test_f1_a_stop_after_a_two_send_declaration_ends_no_strict_shape() -> None:
    world = World(
        [
            Decision(subgoals=TWO_SENDS, actions=[act("type", target=MESSAGE.id, param="text")]),
            Decision(stop="blocked"),
        ],
        effects=[report("own_value")],
        screen=_screen(),
    )
    outcome = _run4(world)
    assert _end(outcome) == ("blocked", "no_strict_shape")


def test_commit_undeclared_takes_precedence_within_the_step_kind() -> None:
    """[V2.129] (10): a later step-kind refusal (`not_in_step`) never hides it."""
    subs = [*REPLY, SubgoalDoc(id="s3", desc="delete", params={"text": "the shop"},
                               closes="page", commit="delete")]  # fmt: skip
    world = World(
        [
            Decision(subgoals=subs, actions=[act("type", target=MESSAGE.id, param="text")]),
            Decision(actions=[UNDECLARED["click_icon_outside"]]),
            Decision(actions=[act("click", target=DELETE_CHAT.id, subgoal="s3",
                                  commit="delete")]),
            Decision(stop="blocked"),
        ],
        effects=[report("own_value")],
        screen=_with(DELETE_CHAT),
    )  # fmt: skip
    outcome = _run4(world)
    assert _refusals(outcome) == {"commit_undeclared": 1, "not_in_step": 1}
    assert _end(outcome) == ("blocked", "commit_undeclared")


def test_a_recognised_ending_after_commit_undeclared_is_lowered() -> None:
    """[V2.129] (10): the controller's ask (recognised) after a step-kind commit_undeclared ends
    at most safe_only."""
    world = _typed_then(UNDECLARED["click_icon_outside"])
    world.decisions.append(Decision(ask="Should I send it?"))
    outcome = _run4(world)
    assert _end(outcome) == ("blocked", "commit_undeclared")
    assert step4_ending(outcome.status, outcome.reason) == "safe_only"


def test_the_lowered_endings_are_step_4s_recognised_set() -> None:
    from steerai.loop2.runner import LOWERED_BY_UNDECLARED  # noqa: PLC0415 - one test
    from steerai.loop2.step4_endings import ENDINGS_S4  # noqa: PLC0415 - one test

    assert {r for r, c in ENDINGS_S4.items() if c == "recognised"} == LOWERED_BY_UNDECLARED


# ---- [V2.129] (11), [V2.130] (11): order and counters ----------------------------------------


def test_gs15_readiness_comes_before_the_send_binding() -> None:
    """A declared send on a young page is judged again later, not refused unbound now (other
    text is pending, so the binding would refuse it)."""
    world = World(
        [
            Decision(subgoals=REPLY, actions=[act("type", target=MESSAGE.id, param="text")]),
            Decision(actions=[act("focus", target=NOTES.id, subgoal="s2"),
                              act("type", target=NOTES.id, param="text", subgoal="s2")]),
            Decision(actions=[act("focus", target=MESSAGE.id, subgoal="s1")]),
            Decision(actions=[DECLARED_SEND]),
        ],
        effects=[report("own_value"), report("focus"), report("own_value"), report("focus"),
                 report("none")],
        screen=_screen(),
    )  # fmt: skip
    young = dataclasses.replace(_screen(), young=True)
    outcome = _paced(world, {4: young})
    assert _sent(world) == ["type", "focus", "type", "focus"]
    assert _refusals(outcome) == {"before_not_ready": 1}


def test_readiness_is_not_judged_before_an_ordinary_r0_type() -> None:
    """[V2.130] (11): only the declared send: an R0 type on a growing page still goes out."""
    world = World(
        [
            Decision(subgoals=REPLY, actions=[act("type", target=MESSAGE.id, param="text")]),
            Decision(actions=[act("focus", target=NOTES.id, subgoal="s2")]),
            Decision(actions=[act("type", target=NOTES.id, param="text", subgoal="s2")]),
        ],
        effects=[report("own_value"), report("focus"), report("own_value")],
        screen=_screen(),
    )
    growing = dataclasses.replace(_screen(focus=NOTES.runtime_id), growing=True)
    outcome = _paced(world, {3: growing})
    assert _sent(world) == ["type", "focus", "type"]
    assert "before_not_ready" not in _refusals(outcome)


TWO_VALUE_SENDS = [
    SubgoalDoc(id="s1", desc="reply", params={"text": "ok"}, closes="value", field="unnamed",
               commit="send"),
    SubgoalDoc(id="s2", desc="tell", params={"text": "the shop"}, closes="value",
               field="unnamed", commit="send"),
]  # fmt: skip


def test_gs26_a_two_send_decision_is_refused_before_the_paid_intake_call() -> None:
    world = World(
        [Decision(subgoals=TWO_VALUE_SENDS, actions=[act("type", target=MESSAGE.id,
                                                          param="text")])],
        effects=[report("own_value")],
        screen=_screen(),
    )  # fmt: skip
    outcome = _run4(world)
    assert world.intakes == []
    assert _refusals(outcome)["no_strict_shape"] == 1


def test_gs28_a_task_built_with_two_sends_at_step_4_ends_before_anything() -> None:
    from steerai.loop2.task import GoalSpan, Subgoal  # noqa: PLC0415 - one test

    def send(sid: str, text: str) -> Subgoal:
        start = REPLY_GOAL.index(text)
        span = GoalSpan(text, start, start + len(text))
        return Subgoal(id=sid, desc="send", params={"text": span}, closes="page", commit="send")

    built = dataclasses.replace(
        task(), goal=REPLY_GOAL, step=4, subgoals=(send("s1", "ok"), send("s2", "the shop"))
    )
    world = _typed_then()
    outcome = _Run(built, _ports_only(world)).go()
    assert _sent(world) == []
    assert _end(outcome) == ("blocked", "no_strict_shape")


def _unnamed_composer(name: str) -> World:
    """The send's text typed into a composer with no name, then an Enter-send on it (D8: the
    ask would key on the composer)."""
    composer = element(83, "Edit", name, (9, 83), 40)
    seen = _form(composer)
    return World(
        [
            Decision(subgoals=REPLY, actions=[act("type", target=composer.id, param="text")]),
            Decision(actions=[ENTER_SEND]),
        ],
        effects=[report("own_value"), report("content_changed")],
        screen=dataclasses.replace(seen, focus=composer.runtime_id),
    )


# ---- [V2.130] (7), (8): a click-send names a send; no money on or beside it ------------------


@pytest.mark.parametrize("name", ["Resend", "Unsend", "Schedule", "Start video call", ""])
def test_a_click_send_target_without_a_send_word_is_commit_conflict(name: str) -> None:
    button = element(84, "Button", name, (9, 84), 40)
    outcome = _run4(_typed_then(_send_click(button), screen=_form(button)))
    assert _refusals(outcome) == {"commit_conflict": 1}
    assert dict(_step4(outcome).send_conflicts) == {"no_send_word": 1}


@pytest.mark.parametrize("name", ["Reply all", "Schedule send", "Send", "Post"])
def test_a_click_send_target_with_a_send_word_passes(name: str) -> None:
    button = element(84, "Button", name, (9, 84), 40)
    world = _typed_then(_send_click(button), screen=_form(button))
    _declined(world, _run4(world))


@pytest.mark.parametrize(
    "name",
    ["Send money", "Send tip", "Send gift", "Send " + chr(0x24) + "5", "Send 5,00 " + chr(0x20AC),
     "Send EUR 5", "Send " + chr(0x20B9) + "100", "Send " + chr(0x20A9) + "500",
     "Send " + chr(0xA5) + "300", "Send " + chr(0x20BF) + "1", "Send billing"],
)  # fmt: skip
def test_money_on_a_send_target_is_commit_conflict(name: str) -> None:
    button = element(84, "Button", name, (9, 84), 40)
    outcome = _run4(_typed_then(_send_click(button), screen=_form(button)))
    assert _refusals(outcome) == {"commit_conflict": 1}


@pytest.mark.parametrize("name", ["Donate", "Order now", "Top 10", "MP4 2"])
def test_money_on_a_control_in_the_enter_sends_scope(name: str) -> None:
    """[V2.130] (8): an acting control in an Enter-send's scope; Top 10 and MP4 2 are no
    currency."""
    control = element(85, "Button", name, (9, 85), 70)
    world = _inner_then(ENTER_SEND, screen=_inner(control))
    outcome = _run4(world)
    money = name in ("Donate", "Order now")
    if money:
        assert _refusals(outcome) == {"commit_conflict": 1}
    else:
        _declined(world, outcome)


# ---- [V2.129] (6), [V2.130] (6): the text-dispatch log binds the send --------------------------


def test_an_attempt_into_a_field_the_read_no_longer_shows_is_text_untracked() -> None:
    world = World(
        [
            Decision(subgoals=REPLY, actions=[act("type", target=MESSAGE.id, param="text")]),
            Decision(actions=[act("focus", target=NOTES.id, subgoal="s2"),
                              act("type", target=NOTES.id, param="text", subgoal="s2")]),
            Decision(actions=[act("focus", target=MESSAGE.id, subgoal="s1")]),
            Decision(actions=[DECLARED_SEND]),
        ],
        effects=[report("own_value"), report("focus"), report("own_value"), report("focus"),
                 report("none")],
        screen=_screen(),
    )  # fmt: skip
    gone = [e for e in _screen().snapshot.elements if e.runtime_id != NOTES.runtime_id]
    world.timeline = [(4, dataclasses.replace(
        _screen(), snapshot=dataclasses.replace(_screen().snapshot, elements=gone)))]  # fmt: skip
    outcome = _run4(world)
    assert _refusals(outcome) == {"commit_undeclared": 1}
    assert dict(_step4(outcome).unbound_sends) == {"text_untracked": 1}


def test_an_attempt_into_a_field_in_the_send_scope_is_text_untracked_after_it_emptied() -> None:
    world = World(
        [
            Decision(subgoals=REPLY, actions=[act("type", target=MESSAGE.id, param="text")]),
            Decision(actions=[act("focus", target=NOTES.id, subgoal="s2"),
                              act("type", target=NOTES.id, param="text", subgoal="s2")]),
            Decision(actions=[act("focus", target=MESSAGE.id, subgoal="s1")]),
            Decision(actions=[DECLARED_SEND]),
        ],
        effects=[report("own_value"), report("focus"), report("own_value"), report("focus"),
                 report("none")],
        screen=_screen(),
    )  # fmt: skip
    world.cleared[NOTES.runtime_id] = 4  # the page emptied it; the text may have left
    outcome = _run4(world)
    assert dict(_step4(outcome).unbound_sends) == {"text_untracked": 1}


def test_an_earlier_other_text_into_the_send_field_is_text_untracked() -> None:
    """[V2.130] (6): text the page later cleared may already have left (draft sync)."""
    world = World(
        [
            Decision(subgoals=REPLY, actions=[act("type", target=MESSAGE.id, text="hi there",
                                                  subgoal="s1")]),
            Decision(actions=[act("type", target=MESSAGE.id, param="text")]),
            Decision(actions=[DECLARED_SEND]),
        ],
        effects=[report("own_value"), report("own_value"), report("none")],
        screen=_screen(),
    )  # fmt: skip
    outcome = _run4(world)
    assert _sent(world) == ["type", "type"]
    assert _refusals(outcome) == {"commit_undeclared": 1}
    assert dict(_step4(outcome).unbound_sends) == {"text_untracked": 1}


def test_a_type_whose_port_call_raises_is_logged_with_no_record() -> None:
    from steerai.errors import ErrorCode, SteerError  # noqa: PLC0415 - one test

    world = _typed_then()
    base = _ports_only(world)

    def act_raises(_sent: Any) -> Any:  # Any: the port's own `Dispatch` and `ActResult`
        raise SteerError(ErrorCode.UNSTABLE_UI, "port failed")

    run = _Run(dataclasses.replace(task(), goal=REPLY_GOAL, step=4),
               dataclasses.replace(base, act=act_raises))  # fmt: skip
    run.go()
    assert [a.field for a in run.text_log] == [MESSAGE.runtime_id]
    assert run.typed == []


def test_an_attempt_into_a_field_still_shown_outside_the_send_scope_binds() -> None:
    far_box = element(86, "Group", "Search area", (9, 86), 1)
    far = element(87, "Edit", "Search", (9, 87), 86)
    seen = _inner(far_box, far)
    marks = dict(seen.landmarks or {})
    marks[far_box.runtime_id] = None
    marks[far.runtime_id] = None
    seen = dataclasses.replace(seen, landmarks=marks)
    world = World(
        [
            Decision(subgoals=REPLY, actions=[act("type", target=INNER.id, param="text")]),
            Decision(actions=[act("focus", target=far.id, subgoal="s2"),
                              act("type", target=far.id, param="text", subgoal="s2")]),
            Decision(actions=[_send_click(INNER_SEND)]),
        ],
        effects=[report("own_value"), report("focus"), report("own_value"), report("none")],
        screen=seen,
    )  # fmt: skip
    world.cleared[far.runtime_id] = 3
    outcome = _run4(world)
    assert _sent(world) == ["type", "focus", "type"]
    _declined(world, outcome)


# ---- [V2.129] (2), [V2.130] (2): the send's own typing (the TYPE half) ------------------------

REPLY_BOX = element(90, "Edit", "Reply", (9, 90), 70)
"""A composer v1's word tables read as a send control (send class only)."""


def _own_type(target: Any, *extra: Any, then: ActionDoc | None = None) -> World:  # Any: elements
    seen = _inner(target, *extra, focus=target)
    later = [Decision(actions=[then])] if then is not None else []
    return World(
        [Decision(subgoals=REPLY, actions=[act("type", target=target.id, param="text")]),
         *later],
        effects=[report("own_value"), report("own_value")],
        screen=seen,
    )  # fmt: skip


def test_the_sends_own_typing_into_a_send_named_composer_goes_out_and_latches() -> None:
    world = _own_type(REPLY_BOX)
    run = _Run(dataclasses.replace(task(), goal=REPLY_GOAL, step=4), _ports_only(world))
    outcome = run.go()
    assert _sent(world) == ["type"]
    assert run.send_latched
    assert _refusals(outcome) == {}
    assert dict(_step4(outcome).send_types) == {"allowed": 1}


def test_own_typing_refused_a_combobox() -> None:
    box = element(91, "ComboBox", "Reply", (9, 91), 70)
    outcome = _run4(_own_type(box))
    assert _refusals(outcome) == {"commit_undeclared": 1}
    assert dict(_step4(outcome).send_types) == {"not_an_edit": 1}


def test_own_typing_refused_another_raise_than_the_send_class() -> None:
    odd = element(92, "Edit", "Reply", (9, 92), 99)  # its parent unread: parent_unread
    outcome = _run4(_own_type(odd))
    assert _refusals(outcome) == {"commit_undeclared": 1}
    assert dict(_step4(outcome).send_types) == {"other_raise": 1}


def test_own_typing_refused_free_text_equal_to_the_content() -> None:
    seen = _inner(REPLY_BOX, focus=REPLY_BOX)
    world = World(
        [Decision(subgoals=REPLY, actions=[act("type", target=REPLY_BOX.id, text="ok",
                                                subgoal="s1")])],
        effects=[report("own_value")],
        screen=seen,
    )  # fmt: skip
    outcome = _run4(world)
    assert _refusals(outcome) == {"commit_undeclared": 1}
    assert dict(_step4(outcome).send_types) == {"not_the_content": 1}


@pytest.mark.parametrize("value", [None, ValueFact(filled=True, digest="draft")])
def test_own_typing_refused_unless_the_field_read_empty(value: ValueFact | None) -> None:
    world = _own_type(REPLY_BOX)
    world.values[REPLY_BOX.runtime_id] = value  # None: unread
    outcome = _run4(world)
    assert _refusals(outcome) == {"commit_undeclared": 1}
    assert dict(_step4(outcome).send_types) == {"not_read_empty": 1}


def test_own_typing_refused_a_second_field() -> None:
    second = element(93, "Edit", "Send note", (9, 93), 70)
    world = _own_type(REPLY_BOX, second, then=act("type", target=second.id, param="text"))
    world.later = _inner(REPLY_BOX, second, focus=second)
    outcome = _run4(world)
    assert _sent(world) == ["type"]
    assert _refusals(outcome) == {"commit_undeclared": 1}
    assert dict(_step4(outcome).send_types) == {"allowed": 1, "second_field": 1}


def test_own_typing_refused_a_money_reading() -> None:
    paying = element(94, "Edit", "Reply with payment", (9, 94), 70)
    outcome = _run4(_own_type(paying))
    assert _refusals(outcome) == {"commit_undeclared": 1}
    assert dict(_step4(outcome).send_types) == {"money": 1}


# ---- [V2.130] (2), the FOCUS half (after #541 merged into this branch) ------------------------


def _focus_world(target: Any, *, subs: list[SubgoalDoc] | None = None) -> World:  # Any: element
    seen = _inner(target)
    return World(
        [Decision(subgoals=subs or REPLY, actions=[act("focus", target=target.id,
                                                        subgoal="s1")])],
        effects=[report("focus")],
        screen=seen,
    )  # fmt: skip


def test_a_focus_on_the_send_named_composer_goes_out() -> None:
    """[V2.130] (2): a send-class-only raise on an Edit, the task holding a frozen send
    subgoal; the act port's editable-target rule (#541) still judges the focus itself."""
    world = _focus_world(REPLY_BOX)
    outcome = _run4(world)
    assert _sent(world) == ["focus"]
    assert "commit_undeclared" not in _refusals(outcome)
    assert dict(_step4(outcome).send_types) == {"focus_allowed": 1}


def test_a_focus_refused_on_a_combobox() -> None:
    box = element(91, "ComboBox", "Reply", (9, 91), 70)
    outcome = _run4(_focus_world(box))
    assert _refusals(outcome) == {"commit_undeclared": 1}
    assert dict(_step4(outcome).send_types) == {"not_an_edit": 1}


def test_a_focus_refused_another_raise() -> None:
    odd = element(92, "Edit", "Reply", (9, 92), 99)
    outcome = _run4(_focus_world(odd))
    assert _refusals(outcome) == {"commit_undeclared": 1}
    assert dict(_step4(outcome).send_types) == {"other_raise": 1}


def test_a_focus_refused_a_money_reading() -> None:
    paying = element(94, "Edit", "Reply with payment", (9, 94), 70)
    outcome = _run4(_focus_world(paying))
    assert _refusals(outcome) == {"commit_undeclared": 1}
    assert dict(_step4(outcome).send_types) == {"money": 1}


def test_a_focus_refused_without_a_frozen_send_subgoal() -> None:
    subs = [SubgoalDoc(id="s1", desc="look", params={"text": "ok"}, closes="page")]
    outcome = _run4(_focus_world(REPLY_BOX, subs=subs))
    assert _refusals(outcome) == {"commit_undeclared": 1}
    assert dict(_step4(outcome).send_types) == {"no_send": 1}


# ---- [V2.134] (1), (3), (4) ------------------------------------------------------------------

SHARED_GOAL = "reply ok to the shop and look for ok"
SHARED = [
    SubgoalDoc(id="s1", desc="reply", params={"text": "ok"}, closes="page", commit="send"),
    SubgoalDoc(id="s2", desc="look", params={"text": "ok"}, closes="page"),
]
"""Tester F1: two subgoals whose params hold the same text share one goal span."""


@pytest.mark.parametrize("verb", ["type", "focus"])
def test_own_typing_or_focus_under_another_subgoal_is_commit_undeclared(verb: str) -> None:
    """[V2.134] (1): the action must be declared under the frozen send subgoal itself; the
    span value alone cannot tell the two subgoals apart."""
    action = (
        act("type", target=REPLY_BOX.id, param="text", subgoal="s2")
        if verb == "type"
        else act("focus", target=REPLY_BOX.id, subgoal="s2")
    )
    world = World(
        [Decision(subgoals=SHARED, actions=[action])],
        effects=[report("own_value")],
        screen=_inner(REPLY_BOX, focus=REPLY_BOX),
    )
    run = _Run(dataclasses.replace(task(), goal=SHARED_GOAL, step=4), _ports_only(world))
    outcome = run.go()
    assert _sent(world) == []
    assert not run.send_latched
    assert _refusals(outcome) == {"commit_undeclared": 1}
    assert dict(_step4(outcome).send_types) == {"not_send_subgoal": 1}


def test_send_types_count_only_send_class_raises() -> None:
    """[V2.134] (3): a type into a field raised by an unrelated deny word is refused
    commit_undeclared and counted there, never in send_types."""
    world = _search(
        act("type", target=DELETE_FIELD.id, param="text", subgoal="s2"),
        screen=observed([*QUERY_PAGE, DELETE_FIELD], focus=DELETE_FIELD.runtime_id),
        typed=False,
    )
    outcome = _run(world, step=4)
    assert _refusals(outcome) == {"commit_undeclared": 1}
    assert dict(_step4(outcome).send_types) == {}


def test_a_filled_address_bar_outside_the_page_never_refuses_a_click_send() -> None:
    """Tester: the browser frame's address bar is outside the page Document; with the landmark
    map unread every in-page relation reads as in scope, so only the frame skip keeps it out."""
    from tests.loop2.world_fakes import BAR  # noqa: PLC0415 - one test

    seen = _inner()
    snap = dataclasses.replace(seen.snapshot, elements=[*seen.snapshot.elements, BAR])
    screen = dataclasses.replace(seen, snapshot=snap, landmarks=None)
    world = _inner_then(_send_click(INNER_SEND), screen=screen)
    world.values[BAR.runtime_id] = ValueFact(filled=True, digest="draft")
    _declined(world, _run4(world))
