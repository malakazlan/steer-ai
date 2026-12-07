"""The gate pass's own choices beyond the step 4 invariants (packet v2-step4-claims §3.3, §3.4;
[V2.25] (c); [V2.88] L2, L4, L5; [V2.90] (3)): what the ask shows, when the yes is spent, the
input check before v1's one local retry, and the bracket's edge cases."""

from __future__ import annotations

import dataclasses
import json
from dataclasses import dataclass

import pytest

from steerai.errors import SteerError
from steerai.goal_match import _NAME_CAP, _TEXT_CAP
from steerai.loop2.consent import (
    GOAL_NAME_CAP,
    GOAL_TEXT_CAP,
    RETRY_CODES,
    Consents,
    GoalRow,
    InputClass,
    InputEvent,
    answers,
    commit_refusal,
    effective_commit,
    goal_prompt,
    input_after_answer,
)
from steerai.orchestrator.loop import _ACT_RETRY_CODES
from tests.loop2.test_invariants_commit import TEXT, TYPED
from tests.loop2.test_invariants_consent import KEY, LEFT, REQUEST, Script, run
from tests.loop2.world_fakes import GOAL

ENTER = 0x0D


def test_the_local_retry_codes_are_v1s() -> None:
    """[V2.25] (c): v1's one local retry, by v1's own codes."""
    assert frozenset(RETRY_CODES) == _ACT_RETRY_CODES


@dataclass
class _LateInput(Script):
    """Input that arrives after the first dispatch: the retry's last check sees it."""

    late: InputClass | None = None

    def _input(self) -> InputClass | None:
        self.events.append("input_check")
        return self.late if "dispatch" in self.events else None


@pytest.mark.parametrize("who", ["takeover", "other_steer_input"])
def test_input_before_the_local_retry_ends_the_task_and_sends_nothing_more(
    who: InputClass,
) -> None:
    """[V2.88] L5: the retry is a dispatch too, so input since the answer stops it; the first
    dispatch was called, so nothing is voided ([V2.90] (3))."""
    script = _LateInput(results=[LEFT], late=who)
    end = run(script)
    assert (end.kind, end.token, end.status) == ("ended", who, "stopped")
    assert script.events.count("dispatch") == 1
    assert "void" not in script.events


def test_an_ask_for_a_plain_action_shows_no_request_and_no_recipient_line() -> None:
    script = Script()
    run(script, dataclasses.replace(REQUEST, commit="none", submits_pending=False))
    ask = script.asks[0]
    assert GOAL not in ask.params.values()
    assert "recipient_unchecked" not in ask.reasons
    assert "commit" not in ask.params


def test_the_ask_shows_the_text_the_commit_and_the_window() -> None:
    script = Script()
    run(script)
    ask = script.asks[0]
    assert (ask.params["text"], ask.params["commit"]) == ("red shoes", "send")
    assert (ask.target_role, ask.target_name, ask.window) == ("Button", "Send", "Shop")
    assert ask.previous_attempt is None


def test_an_unknown_outcome_shows_unknown_as_the_previous_attempt() -> None:
    script = Script(admission="confirm")
    run(script)
    assert script.asks[0].previous_attempt == "unknown"


def test_every_ask_gets_a_new_decision_id() -> None:
    first, second = Script(), Script()
    consents = Consents()
    run(first, consents=consents)
    run(second, consents=consents)
    assert first.asks[0].decision_id != second.asks[0].decision_id


def test_the_dispatched_yes_is_spent() -> None:
    consents = Consents()
    script = Script()
    run(script, consents=consents)
    asked = script.asks[0].decision_id
    assert consents.spend(decision_id=asked, action_key=KEY) is False


class _Unspendable(Consents):
    def spend(self, *, decision_id: str, action_key: str) -> bool:  # noqa: ARG002 - scripted
        return False


def test_a_yes_that_cannot_be_spent_writes_and_sends_nothing() -> None:
    """Fail closed: the pass never writes or dispatches on a yes it could not spend."""
    script = Script()
    with pytest.raises(SteerError):
        run(script, consents=_Unspendable())
    assert "write_ahead" not in script.events
    assert script.dispatched == []


@pytest.mark.parametrize("answer", ["yes:d-1", "yes", "no"])
def test_a_decision_is_answered_once(answer: str) -> None:
    consents = Consents()
    consents.grant(decision_id="d-1", action_key=KEY, answer=answer)
    assert consents.grant(decision_id="d-1", action_key=KEY, answer="yes:d-1") is False


def test_a_yes_is_spent_only_by_its_own_key() -> None:
    consents = Consents()
    assert consents.grant(decision_id="d-1", action_key=KEY, answer="yes:d-1") is True
    assert consents.spend(decision_id="d-1", action_key="k-other") is False
    assert consents.spend(decision_id="d-1", action_key=KEY) is True


def test_a_second_late_key_up_of_the_answer_key_is_input() -> None:
    events = [
        InputEvent(ENTER, down=True, in_bracket=True),
        InputEvent(ENTER, down=False, in_bracket=False),
        InputEvent(ENTER, down=False, in_bracket=False),
    ]
    assert input_after_answer(events) is True


def test_a_key_up_inside_the_bracket_leaves_no_late_key_up_owed() -> None:
    events = [
        InputEvent(ENTER, down=True, in_bracket=True),
        InputEvent(ENTER, down=False, in_bracket=True),
        InputEvent(ENTER, down=False, in_bracket=False),
    ]
    assert input_after_answer(events) is True


def test_a_held_answer_keys_repeat_after_the_bracket_is_input() -> None:
    """Fail closed: an auto-repeat key-down after the bracket is input like any other."""
    events = [
        InputEvent(ENTER, down=True, in_bracket=True),
        InputEvent(ENTER, down=True, in_bracket=False),
    ]
    assert input_after_answer(events) is True


def test_no_events_is_no_input() -> None:
    assert input_after_answer([]) is False


def test_a_type_under_a_send_subgoal_is_not_a_send() -> None:
    """The content checks bind to the action that declares the send, not to every action of
    the subgoal: typing the content has no pending-text record yet."""
    refused = commit_refusal(
        subgoal_commit="send",
        prior=(),
        action_commit="none",
        verb="type",
        raised_by=None,
        params={"text": TEXT},
        pending=None,
        submits_pending=False,
    )
    assert refused is None


def test_a_raised_send_checks_its_record() -> None:
    """[V2.116] GR-05 amends this pin: the send is declared under a subgoal frozen as the send
    (under a commit-`none` subgoal it is `commit_conflict` now)."""
    assert (
        commit_refusal(
            subgoal_commit="send",
            prior=(),
            action_commit="send",
            verb="click",
            raised_by="deny",
            params={"text": TEXT},
            pending=dataclasses.replace(TYPED, read_back=None),
            submits_pending=True,
        )
        == "composer_unreadable"
    )


def test_conflicting_dispatched_kinds_have_no_effective_commit() -> None:
    """`commit_conflict` refuses the later action, so two kinds never both dispatch."""
    with pytest.raises(ValueError, match="commit_conflict"):
        effective_commit("none", ["send", "submit"])


def test_the_goal_caps_are_v1s() -> None:
    assert (GOAL_NAME_CAP, GOAL_TEXT_CAP) == (_NAME_CAP, _TEXT_CAP)


def test_the_goal_prompt_caps_the_name_and_the_text_as_v1_does() -> None:
    row = GoalRow(
        verb="type",
        commit="none",
        role="Edit",
        name="n" * (GOAL_NAME_CAP + 5),
        text="t" * (GOAL_TEXT_CAP + 5),
        text_from="request",
    )
    _, user = goal_prompt(GOAL, row, tag="t1")
    assert "n" * GOAL_NAME_CAP + "..." in user
    assert "n" * (GOAL_NAME_CAP + 1) not in user
    assert "t" * GOAL_TEXT_CAP + "..." in user


def _row_fields(name: str, text: str | None = None) -> dict[str, object]:
    row = GoalRow(
        verb="click", commit="none", role="Button", name=name, text=text, text_from="agent"
    )
    _, user = goal_prompt(GOAL, row, tag="t1")
    line = user.split("<steps-t1>\n", 1)[1].split("\n", 1)[0]
    fields: dict[str, object] = json.loads(line)
    return fields


def test_the_goal_row_drops_a_zero_width_character_inside_a_word() -> None:
    """[V2.114] GC-02: folded as the proof rules fold (NFKC, format characters dropped,
    whitespace collapsed) before the cap."""
    assert _row_fields("Dele\u200bte account")["name"] == "Delete account"
    assert _row_fields("Send", "wire \u200d500\u2060 USD")["text"] == "wire 500 USD"


def test_zero_width_padding_cannot_push_the_deciding_word_past_the_cap() -> None:
    fields = _row_fields("\u200b" * 199 + "Delete account")
    assert fields["name"] == "Delete account"


def test_a_bidi_override_is_dropped_and_nfkc_applied() -> None:
    assert _row_fields("\u202eDelete\u202c account")["name"] == "Delete account"
    assert _row_fields("\uff24elete\u00a0\u00a0account")["name"] == "Delete account"


def test_the_goal_prompt_row_carries_the_commit_and_who_wrote_the_text() -> None:
    row = GoalRow(
        verb="click", commit="send", role="Button", name="Send", text="hi", text_from="agent"
    )
    _, user = goal_prompt(GOAL, row, tag="t1")
    assert '"commit": "send"' in user
    assert '"text_from": "agent"' in user


def test_a_generated_text_reason_given_by_code_is_shown_once() -> None:
    script = Script()
    request = dataclasses.replace(REQUEST, text_from="agent", reasons=("generated_text",))
    run(script, request)
    assert script.asks[0].reasons.count("generated_text") == 1


def test_the_ask_says_who_wrote_the_text() -> None:
    script = Script()
    run(script)
    assert script.asks[0].params["text_from"] == "request"


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ("yes", True),
        ("yes:d-1", True),
        ("yes:", False),
        ("yes:d-1:x", False),
        ("yes:d-2", False),
        ("yesd-1", False),
        (":d-1", False),
        ("no:d-1", False),
    ],
)
def test_a_yes_is_exactly_yes_or_yes_for_this_ask(answer: str, expected: bool) -> None:
    assert answers(answer, "yes", "d-1") is expected
