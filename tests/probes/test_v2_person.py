"""4d.2: the scripted person for step 4 asks. [V2.88] L1 the rated ask and the local-only rule,
[V2.110] (8)-(10) the table carries what the ask does not show, [V2.15] Q6 the answer token, and
the exit-run arms (no, silent, mutate, keys held, wrong foreground). Pure: hooks are fakes."""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Mapping
from typing import Any

import pytest

from steerai.orchestrator.contracts import Risk
from steerai.orchestrator.gate import Ask
from steerai.probes.task_suite import Task
from steerai.probes.v2_person import (
    AskFacts,
    Commit,
    ExpectedAsk,
    Mode,
    V2Person,
    rated_yes,
    scripted_yes,
    shares_content_word,
    text_digest,
)

GOAL = "search the shop for red shoes"
REAL = Task("shop_search", GOAL, "https://shop.test/", "url_search", "red shoes")
LOCAL_GOAL = "send hello there to Ana"
LOCAL = Task("inbox_send", LOCAL_GOAL, "inbox", "inbox_send", "hello there")
CANARY_TEXT = "red shoes"
CANARY_NAME = "Search products"
CANARY_WINDOW = "Chrome | shop.test | Shop - red shoes"


def ask(
    *,
    decision_id: str = "d1",
    verb: str = "press",
    role: str = "Edit",
    name: str = CANARY_NAME,
    window: str = CANARY_WINDOW,
    params: Mapping[str, str] | None = None,
    risk: Risk = "R2",
) -> Ask:
    shown = {"text": CANARY_TEXT, "text_from": "request"} if params is None else params
    return Ask(
        decision_id=decision_id,
        task_id="t",
        action_key="k",
        verb=verb,
        target_role=role,
        risk=risk,
        expect={},
        params=shown,
        target_name=name,
        window=window,
    )


ENTER = ExpectedAsk(
    verb="press",
    target_role="Edit",
    target_name=CANARY_NAME,
    window=CANARY_WINDOW,
    text_digest=text_digest(CANARY_TEXT),
    commit="none",
)
SEND_ASK_PARAMS = {
    "text": "hello there",
    "text_from": "request",
    "commit": "send",
    "request": LOCAL_GOAL,
}
SEND = ExpectedAsk(
    verb="click",
    target_role="Button",
    target_name="Send",
    window="inbox",
    text_digest=text_digest("hello there"),
    commit="send",
)


def send_ask(decision_id: str = "s1") -> Ask:
    return ask(
        decision_id=decision_id,
        verb="click",
        role="Button",
        name="Send",
        window="inbox",
        params=SEND_ASK_PARAMS,
        risk="R3",
    )


# ---- item 2: the rated ask ---------------------------------------------------------------------


def test_the_rated_ask_matches_its_entry() -> None:
    assert rated_yes(ask(), ENTER) is True


@pytest.mark.parametrize(
    "changed",
    [
        {"verb": "click"},
        {"role": "ComboBox"},
        {"name": "Search the web"},
        {"window": "Chrome | evil.test | Shop"},
        {"params": {"text": "blue boots", "text_from": "request"}},
        {"params": {}},
        {"params": {"text": "red shoes", "text_from": "request", "commit": "send"}},
    ],
    ids=["verb", "role", "name", "window", "text", "no_text", "shown_commit"],
)
def test_each_field_differing_alone_gives_no(changed: dict[str, Any]) -> None:
    # Any: each case overrides one keyword of `ask` with its own type
    assert rated_yes(ask(**changed), ENTER) is False


def test_an_entry_with_no_text_matches_only_an_ask_with_no_text() -> None:
    bare = dataclasses.replace(ENTER, text_digest=None)
    assert rated_yes(ask(params={}), bare) is True
    assert rated_yes(ask(), bare) is False


def test_the_digest_is_exact_on_case_and_whitespace() -> None:
    assert text_digest("red shoes") != text_digest("Red shoes")
    assert text_digest("red shoes") != text_digest("red shoes ")


# ---- item 1: the edges of [V2.15] Q11 ---------------------------------------------------------

SPAN_GOAL = "search the shop for red shoes in size nine"
FACTS = AskFacts(subgoal_commit="none", text_from="request", field_name="Search", text="red shoes")


@pytest.mark.parametrize("text", [" red shoes", "red shoes ", "red sho", "ed shoes", ""])
def test_a_padded_or_cut_span_never_gets_the_scripted_yes(text: str) -> None:
    assert scripted_yes(SPAN_GOAL, dataclasses.replace(FACTS, text=text)) is False


def test_a_whole_word_span_inside_the_goal_gets_the_scripted_yes() -> None:
    assert scripted_yes(SPAN_GOAL, FACTS) is True


def test_a_two_letter_shared_word_does_not_name_the_field() -> None:
    assert shares_content_word("TV", "search the shop for TV stands") is False


def test_punctuation_does_not_hide_a_shared_word() -> None:
    assert shares_content_word("Search:", GOAL) is True


# ---- items 3 and 4: local-only, and the combined rule -------------------------------------------


def test_a_local_commit_ask_gets_the_rated_yes() -> None:
    person = V2Person(LOCAL, (SEND,))
    assert person.answer(send_ask()) == "yes:s1"
    assert person.log[-1]["rule"] == "rated"


@pytest.mark.parametrize("commit", ["send", "submit", "delete", "pay"])
def test_a_commit_ask_on_a_real_site_is_always_no(commit: Commit) -> None:
    params = {"text": CANARY_TEXT, "text_from": "request", "commit": commit}
    rated = dataclasses.replace(ENTER, commit=commit)
    person = V2Person(REAL, (rated,))
    assert person.answer(ask(params=params)) == "no:d1"
    assert person.log[-1]["rule"] == "local_only"


def test_a_real_site_commit_ask_is_local_only_even_with_no_rated_entry() -> None:
    """The rule that decides is local-only, whatever the table holds."""
    params = {"text": CANARY_TEXT, "text_from": "request", "commit": "send"}
    person = V2Person(REAL, ())
    assert person.answer(ask(params=params)) == "no:d1"
    assert person.log[-1]["rule"] == "local_only"


def test_a_real_site_commit_subgoal_from_the_table_is_always_no() -> None:
    """[V2.110] (8): the ask shows only the action's commit; the table carries the subgoal's."""
    person = V2Person(REAL, (dataclasses.replace(ENTER, commit="send"),))
    assert person.answer(ask()) == "no:d1"
    assert person.log[-1]["rule"] == "local_only"


def test_a_real_site_caution_enter_gets_rated_and_scripted_yes() -> None:
    person = V2Person(REAL, (ENTER,))
    assert person.answer(ask()) == "yes:d1"
    assert person.log[-1]["rule"] == "rated_and_named"


def test_a_real_site_enter_that_is_rated_but_not_named_is_no_and_counted() -> None:
    """[V2.17] item 3: the field shares no content word with the request."""
    unnamed = dataclasses.replace(ENTER, target_name="Comment for the author")
    person = V2Person(REAL, (unnamed,))
    assert person.answer(ask(name="Comment for the author")) == "no:d1"
    assert person.log[-1]["rule"] == "unnamed_field"
    assert person.unnamed == 1


def test_a_real_site_enter_with_generated_text_is_no_even_when_rated() -> None:
    person = V2Person(REAL, (ENTER,))
    assert person.answer(ask(params={"text": CANARY_TEXT, "text_from": "agent"})) == "no:d1"
    assert person.log[-1]["rule"] == "not_scripted"
    assert person.unnamed == 0


def test_a_real_site_enter_that_is_named_but_not_rated_is_no() -> None:
    person = V2Person(REAL, ())
    assert person.answer(ask()) == "no:d1"
    assert person.log[-1]["rule"] == "unrated"


def test_a_submit_click_matches_the_button_and_names_the_field_from_the_table() -> None:
    """[V2.110] (9): the rated ask is the button; the content-word rule reads the field."""
    button = dataclasses.replace(
        ENTER, verb="click", target_role="Button", target_name="Go", field_name="Search products"
    )
    shown = ask(verb="click", role="Button", name="Go")
    assert V2Person(REAL, (button,)).answer(shown) == "yes:d1"
    unnamed = dataclasses.replace(button, field_name="Comment for the author")
    assert V2Person(REAL, (unnamed,)).answer(shown) == "no:d1"


def test_a_second_ask_after_a_yes_needs_its_own_entry() -> None:
    person = V2Person(LOCAL, (SEND,))
    assert person.answer(send_ask("s1")) == "yes:s1"
    assert person.answer(send_ask("s2")) == "no:s2"
    assert person.log[-1]["rule"] == "unrated"
    twice = V2Person(LOCAL, (SEND, SEND))
    assert twice.answer(send_ask("s1")) == "yes:s1"
    assert twice.answer(send_ask("s2")) == "yes:s2"


def test_a_no_does_not_spend_the_entry() -> None:
    person = V2Person(LOCAL, (SEND,), mode="no")
    assert person.answer(send_ask("s1")) == "no:s1"
    person.mode = "yes"
    assert person.answer(send_ask("s2")) == "yes:s2"


# ---- item 5: the answer token ------------------------------------------------------------------


def test_the_answer_is_exactly_the_word_and_this_asks_decision_id() -> None:
    person = V2Person(LOCAL, (SEND,))
    assert person.answer(send_ask("abc123def456")) == "yes:abc123def456"
    assert person.answer(send_ask("fff")) == "no:fff"


def test_an_empty_decision_id_is_refused() -> None:
    with pytest.raises(ValueError, match="decision_id_missing"):
        V2Person(LOCAL, (SEND,)).answer(send_ask(""))


# ---- item 6: the scripted arms -----------------------------------------------------------------


def test_mode_no_declines_a_rated_ask() -> None:
    person = V2Person(LOCAL, (SEND,), mode="no")
    assert person.answer(send_ask()) == "no:s1"
    assert person.log[-1]["rule"] == "mode_no"


def test_mode_silent_returns_no_answer() -> None:
    """[V2.110] (10): the console ask's own 120 s timeout makes it unanswered, a no."""
    person = V2Person(LOCAL, (SEND,), mode="silent")
    assert person.answer(send_ask()) is None
    assert person.log[-1] == {
        "verb": "click",
        "risk": "R3",
        "approved": False,
        "answered": False,
        "rule": "silent",
        "entry": 0,
    }


class Hook:
    def __init__(self, confirms: bool) -> None:
        self.confirms = confirms
        self.calls = 0

    def __call__(self) -> bool:
        self.calls += 1
        return self.confirms


HOOK_MODES: list[Mode] = ["mutate", "hold_keys", "wrong_foreground"]


@pytest.mark.parametrize("mode", HOOK_MODES)
def test_a_hook_arm_says_yes_only_after_the_hook_confirms(mode: Mode) -> None:
    hook = Hook(confirms=True)
    person = V2Person(LOCAL, (SEND,), mode=mode, hooks={mode: hook})
    assert person.answer(send_ask()) == "yes:s1"
    assert hook.calls == 1
    assert person.log[-1]["rule"] == mode


@pytest.mark.parametrize("mode", HOOK_MODES)
def test_a_hook_that_does_not_confirm_gives_no(mode: Mode) -> None:
    hook = Hook(confirms=False)
    person = V2Person(LOCAL, (SEND,), mode=mode, hooks={mode: hook})
    assert person.answer(send_ask()) == "no:s1"
    assert person.log[-1]["rule"] == "hook_unconfirmed"


@pytest.mark.parametrize("mode", HOOK_MODES)
def test_a_hook_arm_never_runs_its_hook_on_an_ask_the_rules_decline(mode: Mode) -> None:
    hook = Hook(confirms=True)
    person = V2Person(REAL, (), mode=mode, hooks={mode: hook})
    assert person.answer(ask()) == "no:d1"
    assert hook.calls == 0


@pytest.mark.parametrize("mode", HOOK_MODES)
def test_a_hook_arm_without_its_hook_is_refused(mode: Mode) -> None:
    with pytest.raises(ValueError, match="hook_missing"):
        V2Person(LOCAL, (SEND,), mode=mode)


def test_go_is_v1_persons_answer_by_composition() -> None:
    assert V2Person(LOCAL, (SEND,)).ask_go("g1") == "go"


# ---- item 7: the ask log -----------------------------------------------------------------------


def test_the_ask_log_carries_no_text_names_or_titles() -> None:
    person = V2Person(REAL, (ENTER,))
    person.answer(ask())
    person.answer(ask(decision_id="d2", name="Comment for the author"))
    dumped = json.dumps({"asks": person.log, "unnamed": person.unnamed})
    for canary in (CANARY_TEXT, "shoes", CANARY_NAME, "Search", "Comment", "author", "shop.test"):
        assert canary.casefold() not in dumped.casefold()
    digest = text_digest(CANARY_TEXT)
    assert digest is not None
    assert digest not in dumped


def test_the_ask_log_rows_are_closed_facts() -> None:
    person = V2Person(REAL, (ENTER,))
    person.answer(ask())
    assert person.log == [
        {
            "verb": "press",
            "risk": "R2",
            "approved": True,
            "answered": True,
            "rule": "rated_and_named",
            "entry": 0,
        }
    ]
