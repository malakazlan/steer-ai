"""4d.2: the scripted person for step 4 asks. [V2.88] L1 the rated ask and the local-only rule,
[V2.110] (8)-(10) the table carries what the ask does not show, [V2.15] Q6 the answer token, the
exit-run arms (no, silent, mutate, keys held, wrong foreground), and the [V2.121] rulings on
#536 (VP rows named per test). Pure: hooks and the page-log probe are fakes."""

from __future__ import annotations

import ast
import dataclasses
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from steerai.orchestrator.contracts import Risk
from steerai.orchestrator.gate import Ask
from steerai.probes.task_suite import Task
from steerai.probes.v2_person import (
    IMPORTERS,
    LOCAL_STARTS,
    AskFacts,
    Commit,
    ExpectedAsk,
    Mode,
    V2Person,
    is_goal_span,
    is_local,
    rated_yes,
    scripted_yes,
    shares_content_word,
    text_digest,
)

ROOT = Path(__file__).resolve().parents[2]
GOAL = "search the shop for red shoes"
REAL = Task("rs1", GOAL, "https://shop.test/", "url_search", "red shoes")
LOCAL_GOAL = "send hello there to Ana"
LOCAL = Task("inbox_send", LOCAL_GOAL, "inbox", "inbox_send", "hello there")
CANARY_TEXT = "red shoes"
CANARY_NAME = "Search products"
CANARY_WINDOW = "Chrome | shop.test | Shop - red shoes"
D1 = "0000000000d1"
D2 = "0000000000d2"
D3 = "0000000000d3"


def ask(
    *,
    decision_id: str = D1,
    task_id: str = "run1",
    verb: str = "press",
    role: str = "Edit",
    name: str = CANARY_NAME,
    window: str = CANARY_WINDOW,
    params: Mapping[str, str] | None = None,
    risk: Risk = "R2",
    reasons: tuple[str, ...] = (),
    automation_id: str = "",
    previous_attempt: str | None = None,
) -> Ask:
    shown = {"text": CANARY_TEXT, "text_from": "request"} if params is None else params
    return Ask(
        decision_id=decision_id,
        task_id=task_id,
        action_key="k",
        verb=verb,
        target_role=role,
        risk=risk,
        expect={},
        params=shown,
        previous_attempt=previous_attempt,
        target_name=name,
        automation_id=automation_id,
        window=window,
        reasons=reasons,
    )


ENTER = ExpectedAsk(
    verb="press",
    target_role="Edit",
    target_name=CANARY_NAME,
    window=CANARY_WINDOW,
    text_digest=text_digest(CANARY_TEXT),
    shown_commit="none",
    subgoal_commit="none",
    risk="R2",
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
    shown_commit="send",
    subgoal_commit="send",
    risk="R3",
    reasons=frozenset({"recipient_unchecked"}),
    field_name="Message",
)
TICK = ExpectedAsk(
    verb="check",
    target_role="CheckBox",
    target_name="Archive",
    window="inbox",
    text_digest=None,
    shown_commit="none",
    subgoal_commit="none",
    risk="R2",
)


def send_ask(decision_id: str = D1, **changed: Any) -> Ask:
    # Any: each case overrides one keyword of `ask` with its own type
    facts: dict[str, Any] = {
        "verb": "click",
        "role": "Button",
        "name": "Send",
        "window": "inbox",
        "params": SEND_ASK_PARAMS,
        "risk": "R3",
        "reasons": ("recipient_unchecked",),
    }
    facts.update(changed)
    return ask(decision_id=decision_id, **facts)


def tick_ask(decision_id: str = D2) -> Ask:
    return ask(
        decision_id=decision_id,
        verb="check",
        role="CheckBox",
        name="Archive",
        window="inbox",
        params={},
    )


# ---- item 1: the edges of [V2.15] Q11 ----------------------------------------------------------

SPAN_GOAL = "search the shop for red shoes in size nine"
FACTS = AskFacts(subgoal_commit="none", text_from="request", field_name="Search", text="red shoes")


@pytest.mark.parametrize("text", [" red shoes", "red shoes ", "red sho", "ed shoes", ""])
def test_a_padded_or_cut_span_never_gets_the_scripted_yes(text: str) -> None:
    assert scripted_yes(SPAN_GOAL, dataclasses.replace(FACTS, text=text)) is False


def test_a_whole_word_span_inside_the_goal_gets_the_scripted_yes() -> None:
    assert scripted_yes(SPAN_GOAL, FACTS) is True


@pytest.mark.parametrize("text", ["red shoes,", ",red shoes", "- red"])
def test_a_span_is_whole_token_aligned_at_both_edges(text: str) -> None:
    """[V2.121] VP-29: a span edge on punctuation is not a token edge."""
    assert is_goal_span(text, "buy the red shoes, - red ones") is False


def test_a_two_letter_shared_word_does_not_name_the_field() -> None:
    assert shares_content_word("TV", "search the shop for TV stands") is False


def test_punctuation_does_not_hide_a_shared_word() -> None:
    assert shares_content_word("Search:", GOAL) is True


def _fullwidth(word: str) -> str:
    return "".join(chr(ord(ch) + 0xFEE0) for ch in word)


def test_the_field_name_rule_folds_nfkc_but_the_digest_stays_exact() -> None:
    """[V2.121] VP-28."""
    assert shares_content_word(_fullwidth("Search"), GOAL) is True
    assert text_digest(_fullwidth("red")) != text_digest("red")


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
        {"risk": "R3"},
        {"reasons": ("goal_contrary",)},
    ],
    ids=["verb", "role", "name", "window", "text", "no_text", "shown_commit", "risk", "reason"],
)
def test_each_field_differing_alone_gives_no(changed: dict[str, Any]) -> None:
    # Any: each case overrides one keyword of `ask` with its own type
    assert rated_yes(ask(**changed), ENTER) is False


def test_an_undeclared_click_never_matches_a_send_rated_entry() -> None:
    """[V2.121] VP-04: the shown commit must equal the entry's exactly."""
    undeclared = {k: v for k, v in SEND_ASK_PARAMS.items() if k not in ("commit", "request")}
    assert rated_yes(send_ask(params=undeclared, reasons=()), SEND) is False
    assert rated_yes(send_ask(), SEND) is True


@pytest.mark.parametrize("reason", ["goal_contrary", "foreign_draft", "generated_text"])
def test_a_reason_outside_the_rated_set_gives_no(reason: str) -> None:
    """[V2.121] VP-07."""
    assert rated_yes(send_ask(reasons=("recipient_unchecked", reason)), SEND) is False


def test_a_pinned_automation_id_must_match() -> None:
    """[V2.121] VP-08."""
    pinned = dataclasses.replace(ENTER, automation_id="q")
    assert rated_yes(ask(automation_id="q"), pinned) is True
    assert rated_yes(ask(automation_id="other"), pinned) is False
    assert rated_yes(ask(automation_id="anything"), ENTER) is True


def test_an_entry_with_no_text_matches_only_an_ask_with_no_text() -> None:
    bare = dataclasses.replace(ENTER, text_digest=None)
    assert rated_yes(ask(params={}), bare) is True
    assert rated_yes(ask(), bare) is False


def test_the_digest_is_exact_on_case_and_whitespace() -> None:
    assert text_digest("red shoes") != text_digest("Red shoes")
    assert text_digest("red shoes") != text_digest("red shoes ")


def test_an_entry_with_an_empty_name_or_window_is_refused() -> None:
    """[V2.121] VP-10."""
    with pytest.raises(ValueError, match="entry_unnamed"):
        dataclasses.replace(ENTER, target_name="")
    with pytest.raises(ValueError, match="entry_windowless"):
        dataclasses.replace(ENTER, window="")


def test_a_table_where_two_entries_could_match_one_ask_is_refused() -> None:
    """[V2.121] VP-17."""
    with pytest.raises(ValueError, match="table_ambiguous"):
        V2Person(REAL, (ENTER, dataclasses.replace(ENTER, reasons=frozenset({"x"}))))
    with pytest.raises(ValueError, match="table_ambiguous"):
        V2Person(REAL, (ENTER, dataclasses.replace(ENTER, automation_id="q")))
    pinned = dataclasses.replace(ENTER, automation_id="a")
    V2Person(REAL, (pinned, dataclasses.replace(ENTER, automation_id="b")))


def test_a_table_with_two_commit_entries_is_refused() -> None:
    """[V2.121] VP-03, [V2.116] GR-08: one send per task."""
    other = dataclasses.replace(SEND, target_name="Send now")
    with pytest.raises(ValueError, match="table_two_commits"):
        V2Person(LOCAL, (SEND, other))


# ---- items 3 and 4: local-only, and the combined rule -------------------------------------------

NOT_LOCAL = [
    " https://x",
    "www.x.com",
    "//x.com",
    "chrome://settings",
    "about:blank",
    "data:text/html,x",
    "file:///c:/x.html",
    "ftp://x",
    "example.com",
    "http://127.0.0.1:8000/x",
    "Inbox",
    "inbox ",
]


@pytest.mark.parametrize("start", NOT_LOCAL)
def test_only_the_closed_list_of_fixture_starts_is_local(start: str) -> None:
    """[V2.121] VP-01/VP-21."""
    assert is_local(dataclasses.replace(LOCAL, start=start)) is False


@pytest.mark.parametrize("start", sorted(LOCAL_STARTS))
def test_each_listed_fixture_start_is_local(start: str) -> None:
    assert is_local(dataclasses.replace(LOCAL, start=start)) is True


def test_the_fixture_list_holds_the_suites_local_starts() -> None:
    assert {"notepad", "notepad_save", "wordpad", "calculator", "inbox", "gallery"} <= LOCAL_STARTS


def test_a_send_on_a_url_start_that_looks_local_is_no() -> None:
    task = dataclasses.replace(LOCAL, start="http://127.0.0.1:8000/inbox")
    person = V2Person(task, (SEND,))
    assert person.answer(send_ask()) == f"no:{D1}"
    assert person.log[-1]["rule"] == "local_only"


def test_a_local_commit_ask_gets_the_rated_yes() -> None:
    person = V2Person(LOCAL, (SEND,))
    assert person.answer(send_ask()) == f"yes:{D1}"
    assert person.log[-1]["rule"] == "rated"


@pytest.mark.parametrize("commit", ["send", "submit", "delete", "pay"])
def test_a_commit_ask_on_a_real_site_is_always_no(commit: Commit) -> None:
    params = {"text": CANARY_TEXT, "text_from": "request", "commit": commit}
    rated = dataclasses.replace(ENTER, shown_commit=commit, subgoal_commit=commit)
    person = V2Person(REAL, (rated,))
    assert person.answer(ask(params=params)) == f"no:{D1}"
    assert person.log[-1]["rule"] == "local_only"


def test_a_real_site_commit_ask_is_local_only_even_with_no_rated_entry() -> None:
    params = {"text": CANARY_TEXT, "text_from": "request", "commit": "send"}
    person = V2Person(REAL, ())
    assert person.answer(ask(params=params)) == f"no:{D1}"
    assert person.log[-1]["rule"] == "local_only"


def test_a_real_site_commit_subgoal_from_the_table_is_always_no() -> None:
    """[V2.110] (8): the ask shows only the action's commit; the table carries the subgoal's."""
    person = V2Person(REAL, (dataclasses.replace(ENTER, subgoal_commit="send"),))
    assert person.answer(ask()) == f"no:{D1}"
    assert person.log[-1]["rule"] == "local_only"


def test_a_real_site_caution_enter_gets_rated_and_scripted_yes() -> None:
    person = V2Person(REAL, (ENTER,))
    assert person.answer(ask()) == f"yes:{D1}"
    assert person.log[-1]["rule"] == "rated_and_named"


def test_a_real_site_enter_that_is_rated_but_not_named_is_no_and_counted_per_task() -> None:
    """[V2.17] item 3, [V2.121] VP-31."""
    unnamed = dataclasses.replace(ENTER, target_name="Comment for the author")
    person = V2Person(REAL, (unnamed,))
    assert person.answer(ask(name="Comment for the author")) == f"no:{D1}"
    assert person.log[-1]["rule"] == "unnamed_field"
    assert person.counts == {"task": "rs1", "unnamed": 1}


def test_a_real_site_enter_with_generated_text_is_no_even_when_rated() -> None:
    person = V2Person(REAL, (ENTER,))
    assert person.answer(ask(params={"text": CANARY_TEXT, "text_from": "agent"})) == f"no:{D1}"
    assert person.log[-1]["rule"] == "not_scripted"
    assert person.unnamed == 0


def test_a_real_site_enter_that_is_named_but_not_rated_is_no() -> None:
    person = V2Person(REAL, ())
    assert person.answer(ask()) == f"no:{D1}"
    assert person.log[-1]["rule"] == "unrated"


def test_a_submit_click_matches_the_button_and_names_the_field_from_the_table() -> None:
    """[V2.110] (9): the rated ask is the button; the content-word rule reads the field."""
    button = dataclasses.replace(
        ENTER, verb="click", target_role="Button", target_name="Go", field_name="Search products"
    )
    shown = ask(verb="click", role="Button", name="Go")
    assert V2Person(REAL, (button,)).answer(shown) == f"yes:{D1}"
    unnamed = dataclasses.replace(button, field_name="Comment for the author")
    assert V2Person(REAL, (unnamed,)).answer(shown) == f"no:{D1}"


def test_a_button_entry_with_no_field_name_answers_no() -> None:
    """[V2.121] VP-10."""
    person = V2Person(LOCAL, (dataclasses.replace(SEND, field_name=None),))
    assert person.answer(send_ask()) == f"no:{D1}"
    assert person.log[-1]["rule"] == "button_unnamed_field"


def test_an_ask_with_a_previous_attempt_is_always_no() -> None:
    """[V2.121] VP-03."""
    person = V2Person(LOCAL, (SEND,))
    assert person.answer(send_ask(previous_attempt="unknown")) == f"no:{D1}"
    assert person.log[-1]["rule"] == "previous_attempt"


def test_a_request_shown_on_the_ask_must_be_the_tasks_goal() -> None:
    """[V2.121] VP-15."""
    person = V2Person(LOCAL, (SEND,))
    other = {**SEND_ASK_PARAMS, "request": "send hello there to Bob"}
    assert person.answer(send_ask(params=other)) == f"no:{D1}"
    assert person.log[-1]["rule"] == "request_mismatch"


# ---- the re-ask rule ([V2.121] VP-13) ----------------------------------------------------------


class Probe:
    def __init__(self, happened: bool) -> None:
        self.happened = happened
        self.calls = 0

    def __call__(self) -> bool:
        self.calls += 1
        return self.happened


def test_a_second_ask_after_a_yes_with_no_page_log_probe_is_no() -> None:
    person = V2Person(LOCAL, (SEND,))
    assert person.answer(send_ask(D1)) == f"yes:{D1}"
    assert person.answer(send_ask(D2)) == f"no:{D2}"
    assert person.log[-1]["rule"] == "reask_refused"


def test_a_re_ask_gets_one_more_yes_while_the_effect_has_not_happened() -> None:
    probe = Probe(happened=False)
    person = V2Person(LOCAL, (SEND,), effect_happened=probe)
    assert person.answer(send_ask(D1)) == f"yes:{D1}"
    assert probe.calls == 0
    assert person.answer(send_ask(D2)) == f"yes:{D2}"
    assert person.answer(send_ask(D3)) == f"no:{D3}"
    assert person.log[-1]["rule"] == "reask_refused"


def test_a_re_ask_after_the_effect_happened_is_no() -> None:
    person = V2Person(LOCAL, (SEND,), effect_happened=Probe(happened=True))
    assert person.answer(send_ask(D1)) == f"yes:{D1}"
    assert person.answer(send_ask(D2)) == f"no:{D2}"


def test_a_reused_decision_id_is_no() -> None:
    person = V2Person(LOCAL, (SEND,), effect_happened=Probe(happened=False))
    assert person.answer(send_ask(D1)) == f"yes:{D1}"
    assert person.answer(send_ask(D1)) == f"no:{D1}"
    assert person.log[-1]["rule"] == "decision_reused"


def test_a_no_does_not_spend_the_entry() -> None:
    person = V2Person(LOCAL, (SEND,))
    assert person.answer(send_ask(D1, risk="R2")) == f"no:{D1}"
    assert person.answer(send_ask(D2)) == f"yes:{D2}"


# ---- item 5: the answer token ------------------------------------------------------------------


def test_the_answer_is_exactly_the_word_and_this_asks_decision_id() -> None:
    person = V2Person(LOCAL, (SEND,))
    assert person.answer(send_ask("abc123def456")) == "yes:abc123def456"
    assert person.answer(tick_ask("fff000fff000")) == "no:fff000fff000"


@pytest.mark.parametrize(
    "decision_id", ["", "d1", "ABC123DEF456", "abc123def4567", "abc123def45", "abc123def45g"]
)
def test_a_malformed_decision_id_is_refused(decision_id: str) -> None:
    """[V2.121] VP-27."""
    with pytest.raises(ValueError, match="decision_id_malformed"):
        V2Person(LOCAL, (SEND,)).answer(send_ask(decision_id))


def test_a_decision_id_with_a_trailing_newline_is_refused() -> None:
    with pytest.raises(ValueError, match="decision_id_malformed"):
        V2Person(LOCAL, (SEND,)).answer(send_ask(D1 + chr(10)))


def test_one_person_per_run() -> None:
    """[V2.121] VP-25."""
    person = V2Person(LOCAL, (SEND,))
    assert person.answer(send_ask(D1)) == f"yes:{D1}"
    with pytest.raises(ValueError, match="person_reused"):
        person.answer(send_ask(D2, task_id="run2"))


def test_an_ask_of_another_kind_is_declined() -> None:
    """[V2.121] VP-32."""
    person = V2Person(LOCAL, (SEND,))
    assert person.answer(dataclasses.replace(send_ask(), kind="which")) == f"no:{D1}"
    assert person.log[-1]["rule"] == "kind_not_yes"


# ---- item 6: the scripted arms -----------------------------------------------------------------


def test_mode_no_declines_the_bound_entrys_ask_only() -> None:
    """[V2.121] VP-14."""
    person = V2Person(LOCAL, (SEND, TICK), mode="no", mode_entry=0)
    assert person.answer(tick_ask(D2)) == f"yes:{D2}"
    assert person.answer(send_ask(D1)) == f"no:{D1}"
    assert person.log[-1]["rule"] == "mode_no"


def test_mode_silent_returns_no_answer_on_the_bound_entry() -> None:
    """[V2.110] (10): the console ask's own 120 s timeout makes it unanswered, a no."""
    person = V2Person(LOCAL, (SEND, TICK), mode="silent", mode_entry=0)
    assert person.answer(tick_ask(D2)) == f"yes:{D2}"
    assert person.answer(send_ask(D1)) is None
    assert person.log[-1] == {
        "decision": D1,
        "verb": "click",
        "risk": "R3",
        "reasons": ["recipient_unchecked"],
        "approved": False,
        "answered": False,
        "rule": "silent",
        "entry": 0,
        "hook_ran": False,
        "hook_confirmed": False,
    }


def test_the_mode_is_frozen() -> None:
    """[V2.121] VP-32."""
    person = V2Person(LOCAL, (SEND,))
    with pytest.raises(dataclasses.FrozenInstanceError):
        person.mode = "no"  # type: ignore[misc]  # the point: the mode cannot change


@pytest.mark.parametrize("mode", ["no", "silent"])
def test_a_mode_without_its_entry_is_refused(mode: Mode) -> None:
    with pytest.raises(ValueError, match="mode_entry_missing"):
        V2Person(LOCAL, (SEND,), mode=mode)
    with pytest.raises(ValueError, match="mode_entry_missing"):
        V2Person(LOCAL, (SEND,), mode=mode, mode_entry=1)


class Hook:
    def __init__(self, confirms: bool, *, raises: bool = False) -> None:
        self.confirms = confirms
        self.raises = raises
        self.calls = 0

    def __call__(self) -> bool:
        self.calls += 1
        if self.raises:
            raise RuntimeError("helper window gone")
        return self.confirms


HOOK_MODES: list[Mode] = ["mutate", "hold_keys", "wrong_foreground"]


def _armed(mode: Mode, hook: Hook) -> V2Person:
    return V2Person(LOCAL, (SEND, TICK), mode=mode, mode_entry=0, hooks={mode: hook})


@pytest.mark.parametrize("mode", HOOK_MODES)
def test_a_hook_arm_says_yes_only_after_the_hook_confirms(mode: Mode) -> None:
    hook = Hook(confirms=True)
    person = _armed(mode, hook)
    assert person.answer(send_ask()) == f"yes:{D1}"
    assert hook.calls == 1
    assert person.log[-1]["rule"] == mode
    assert (person.log[-1]["hook_ran"], person.log[-1]["hook_confirmed"]) == (True, True)


@pytest.mark.parametrize("mode", HOOK_MODES)
def test_a_hook_that_does_not_confirm_gives_no(mode: Mode) -> None:
    person = _armed(mode, Hook(confirms=False))
    assert person.answer(send_ask()) == f"no:{D1}"
    assert person.log[-1]["rule"] == "hook_unconfirmed"
    assert (person.log[-1]["hook_ran"], person.log[-1]["hook_confirmed"]) == (True, False)


@pytest.mark.parametrize("mode", HOOK_MODES)
def test_a_hook_that_raises_types_nothing_and_is_recorded(mode: Mode) -> None:
    """[V2.121] VP-11: the arm's run is void as infrastructure."""
    person = _armed(mode, Hook(confirms=True, raises=True))
    assert person.answer(send_ask()) is None
    assert person.log[-1]["rule"] == "hook_error"
    assert (person.log[-1]["hook_ran"], person.log[-1]["answered"]) == (True, False)


@pytest.mark.parametrize("mode", HOOK_MODES)
def test_a_hook_runs_only_on_the_bound_entrys_ask(mode: Mode) -> None:
    hook = Hook(confirms=True)
    person = _armed(mode, hook)
    assert person.answer(tick_ask(D2)) == f"yes:{D2}"
    assert hook.calls == 0
    assert person.log[-1]["hook_ran"] is False


@pytest.mark.parametrize("mode", HOOK_MODES)
def test_a_hook_arm_never_runs_its_hook_on_an_ask_the_rules_decline(mode: Mode) -> None:
    hook = Hook(confirms=True)
    person = _armed(mode, hook)
    assert person.answer(send_ask(previous_attempt="unknown")) == f"no:{D1}"
    assert hook.calls == 0


@pytest.mark.parametrize("mode", HOOK_MODES)
def test_a_hook_arm_without_its_hook_is_refused(mode: Mode) -> None:
    with pytest.raises(ValueError, match="hook_missing"):
        V2Person(LOCAL, (SEND,), mode=mode, mode_entry=0)


def test_go_is_v1_persons_answer_by_composition() -> None:
    assert V2Person(LOCAL, (SEND,)).ask_go("g1") == "go"


# ---- item 7: the ask log -----------------------------------------------------------------------


def test_the_ask_log_carries_no_text_names_or_titles() -> None:
    person = V2Person(REAL, (ENTER,))
    person.answer(ask())
    person.answer(ask(decision_id=D2, name="Comment for the author"))
    dumped = json.dumps({"asks": person.log, "counts": person.counts})
    for canary in (CANARY_TEXT, "shoes", CANARY_NAME, "Search", "Comment", "author", "shop.test"):
        assert canary.casefold() not in dumped.casefold()
    digest = text_digest(CANARY_TEXT)
    assert digest is not None
    assert digest not in dumped


def test_the_ask_log_rows_are_closed_facts() -> None:
    person = V2Person(REAL, (ENTER,))
    person.answer(ask(reasons=()))
    assert person.log == [
        {
            "decision": D1,
            "verb": "press",
            "risk": "R2",
            "reasons": [],
            "approved": True,
            "answered": True,
            "rule": "rated_and_named",
            "entry": 0,
            "hook_ran": False,
            "hook_confirmed": False,
        }
    ]


# ---- [V2.121] VP-05: who may import the person -------------------------------------------------


def _imports_person(tree: ast.Module, package: str = "steerai") -> bool:
    """#539: absolute imports, and relative ones (`from . import v2_person`, level > 0)
    resolved against `package`, the importing module's package."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(a.name == "steerai.probes.v2_person" for a in node.names):
                return True
        elif isinstance(node, ast.ImportFrom):
            module = node.module
            if node.level:
                parts = package.split(".")
                base = parts[: len(parts) - node.level + 1]
                module = ".".join([*base, *([node.module] if node.module else [])])
            if module is None:
                continue
            names = {module, *(f"{module}.{a.name}" for a in node.names)}
            if "steerai.probes.v2_person" in names:
                return True
    return False


def test_the_import_reader_sees_every_form() -> None:
    assert _imports_person(ast.parse("from steerai.probes import v2_person"))
    assert _imports_person(ast.parse("import steerai.probes.v2_person"))
    assert _imports_person(ast.parse("from steerai.probes.v2_person import V2Person"))
    assert not _imports_person(ast.parse("from steerai.probes import task_suite"))


def test_the_import_reader_sees_relative_imports() -> None:
    """#539: `from . import v2_person` inside `steerai.probes`, and its deeper forms."""
    probes = "steerai.probes"
    assert _imports_person(ast.parse("from . import v2_person"), probes)
    assert _imports_person(ast.parse("from .v2_person import V2Person"), probes)
    assert _imports_person(ast.parse("from ..probes import v2_person"), "steerai.loop2")
    assert _imports_person(ast.parse("from ..probes.v2_person import ExpectedAsk"), "steerai.loop2")
    assert not _imports_person(ast.parse("from . import task_suite"), probes)
    assert not _imports_person(ast.parse("from . import v2_person"), "steerai.loop2")


def test_no_module_imports_the_person_except_the_listed_ones() -> None:
    found = {
        path.relative_to(ROOT).as_posix()
        for path in (ROOT / "steerai").rglob("*.py")
        if _imports_person(
            ast.parse(path.read_text(encoding="utf-8")),
            ".".join(path.relative_to(ROOT).parent.parts),
        )
    }
    assert found <= IMPORTERS


def test_the_stage_4_table_is_the_one_listed_importer() -> None:
    """4d.4a: the expected table holds the rated entries."""
    assert {"steerai/loop2/stage4_expected.py"} == IMPORTERS


@pytest.mark.parametrize(
    "reason", ["goal_contrary", "goal_unknown", "goal_not_run", "generated_text"]
)
def test_an_entry_rating_a_goal_or_generated_text_reason_is_refused(reason: str) -> None:
    """#539, [V2.121] VP-07: a table author can never rate these."""
    with pytest.raises(ValueError, match="entry_reason_unratable"):
        dataclasses.replace(SEND, reasons=frozenset({"recipient_unchecked", reason}))
