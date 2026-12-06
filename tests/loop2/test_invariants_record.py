"""The v2 action key and write-ahead record ([V2.15] Q1, Q9; V2 §8.4). The key is v1's scheme
and never holds the subgoal; the record does. The v1 key values are pinned in
`test_ledger_keys.py`; the durable file is tested in `test_wal.py`."""

from __future__ import annotations

import dataclasses
import itertools

import pytest

from steerai.loop2.claims import Phase
from steerai.loop2.record import (
    CLOSINGS,
    DISPATCH_EVENTS,
    FINDINGS,
    OUTCOMES,
    RELEASED,
    UNNAMED_TARGET,
    Finding,
    Kind,
    UnnamedTargetError,
    V2Record,
    admission,
    close_dispatch,
    close_token,
    done_kind,
    finding_outcome,
    key_for,
    key_state,
    on_kill,
    open_record,
    start_refusal,
    void_token,
)
from steerai.orchestrator.contracts import GateDecision, GateOutcome, Risk, Target
from steerai.orchestrator.ledger import action_key
from steerai.world.effects import EffectClass, Token
from tests.loop2.world_fakes import FIELD, PAGE, SEND, act, element, report, snapshot

SECRET = bytes(range(32))
BEFORE = snapshot(PAGE)


def test_the_same_action_for_two_subgoals_has_one_key() -> None:
    one = key_for(SECRET, act("click", target=SEND.id, subgoal="s1"), SEND, text=None)
    two = key_for(SECRET, act("click", target=SEND.id, subgoal="s2"), SEND, text=None)
    assert one == two


def test_a_click_key_is_v1s_action_key() -> None:
    expected = action_key(SECRET, "click", Target(role="Button", name="Send"), {})
    assert key_for(SECRET, act("click", target=SEND.id), SEND, text=None) == expected


def test_a_type_key_carries_its_text_as_v1_does() -> None:
    expected = action_key(SECRET, "type", Target(role="Edit", name="Search"), {"text": "red shoes"})
    typed = act("type", target=FIELD.id, param="text")
    assert key_for(SECRET, typed, FIELD, text="red shoes") == expected


def test_a_press_key_carries_its_key_param() -> None:
    expected = action_key(SECRET, "press", Target(role="Edit", name="Search"), {"key": "Enter"})
    assert key_for(SECRET, act("press", key="Enter"), FIELD, text=None) == expected


def test_other_text_is_another_key() -> None:
    typed = act("type", target=FIELD.id, param="text")
    assert key_for(SECRET, typed, FIELD, text="red shoes") != key_for(
        SECRET, typed, FIELD, text="blue shoes"
    )


NOTE = element(20, "Edit", "Note", (9, 20), 1)


def test_two_enters_on_different_fields_have_different_keys() -> None:
    enter = act("press", key="Enter")
    assert key_for(SECRET, enter, FIELD, text=None) != key_for(SECRET, enter, NOTE, text=None)


def test_a_type_by_param_and_by_the_same_text_have_one_key() -> None:
    by_param = act("type", target=FIELD.id, param="text")
    by_text = act("type", target=FIELD.id, text="red shoes")
    assert key_for(SECRET, by_param, FIELD, text="red shoes") == key_for(
        SECRET, by_text, FIELD, text="red shoes"
    )


def test_the_declared_commit_is_not_in_the_key() -> None:
    plain = act("click", target=SEND.id)
    declared = act("click", target=SEND.id, commit="send")
    assert key_for(SECRET, plain, SEND, text=None) == key_for(SECRET, declared, SEND, text=None)


def test_a_choose_key_carries_its_option() -> None:
    expected = action_key(SECRET, "choose", Target(role="ComboBox", name="Size"), {"option": "9"})
    size = element(21, "ComboBox", "Size", (9, 21), 1)
    assert key_for(SECRET, act("choose", target=21, option="9"), size, text=None) == expected


def test_an_unnamed_target_has_no_key() -> None:
    """v1's key needs a named target (`Target` refuses an empty name); unclear means fail."""
    icon = element(22, "Image", "  ", (9, 22), 1)
    with pytest.raises(ValueError, match="named"):
        key_for(SECRET, act("click", target=22), icon, text=None)


def test_an_unnamed_commit_target_is_a_limit_on_the_subgoal() -> None:
    """[V2.93] Q2: no position key; the refusal is a limit standing on the subgoal (it never
    clears on that page), never a world refusal, under one token the runner counts."""
    icon = element(22, "Image", "", (9, 22), 1)
    with pytest.raises(UnnamedTargetError) as caught:
        key_for(SECRET, act("click", target=22, commit="send"), icon, text=None)
    assert (caught.value.token, caught.value.kind) == (UNNAMED_TARGET, "limit")


def test_a_type_without_its_resolved_text_has_no_key() -> None:
    with pytest.raises(ValueError, match="text"):
        key_for(SECRET, act("type", target=FIELD.id, param="text"), FIELD, text=None)


def test_a_resolved_text_other_than_the_actions_own_is_refused() -> None:
    typed = act("type", target=FIELD.id, text="red shoes")
    with pytest.raises(ValueError, match="text"):
        key_for(SECRET, typed, FIELD, text="blue shoes")


def decision(key: str = "k-1", outcome: GateOutcome = "confirm") -> GateDecision:
    return GateDecision(decision_id="d-000000000001", action_key=key, outcome=outcome)


def test_the_record_holds_the_subgoal_and_the_key() -> None:
    record = open_record(
        action_key="k-1",
        subgoal="s1",
        verb="click",
        role="Button",
        before=BEFORE,
        decision=decision(),
        kind="commit",
        digest="ab" * 32,
    )
    assert (record.subgoal, record.action_key, record.phase) == ("s1", "k-1", "written")
    assert (record.kind, record.digest) == ("commit", "ab" * 32)
    assert record.decision_id == "d-000000000001"


def test_opening_a_record_consumes_the_decision() -> None:
    granted = decision()
    open_record(
        action_key="k-1",
        kind="caution",
        digest=None,
        subgoal="s1",
        verb="click",
        role="Button",
        before=BEFORE,
        decision=granted,
    )
    assert granted.consumed


def test_a_decision_for_another_key_is_refused() -> None:
    with pytest.raises(ValueError, match="decision"):
        open_record(
            action_key="k-1",
            kind="caution",
            digest=None,
            subgoal="s1",
            verb="click",
            role="Button",
            before=BEFORE,
            decision=decision("k-2"),
        )


def test_a_consumed_decision_never_opens_a_second_record() -> None:
    granted = decision()
    open_record(
        action_key="k-1",
        kind="caution",
        digest=None,
        subgoal="s1",
        verb="click",
        role="Button",
        before=BEFORE,
        decision=granted,
    )
    with pytest.raises(ValueError, match="decision"):
        open_record(
            action_key="k-1",
            kind="caution",
            digest=None,
            subgoal="s1",
            verb="click",
            role="Button",
            before=BEFORE,
            decision=granted,
        )


def test_a_block_decision_is_refused() -> None:
    with pytest.raises(ValueError, match="decision"):
        open_record(
            action_key="k-1",
            kind="caution",
            digest=None,
            subgoal="s1",
            verb="click",
            role="Button",
            before=BEFORE,
            decision=decision(outcome="block"),
        )


def test_an_approve_decision_never_opens_a_record() -> None:
    """§3.4 step 8: bootstrap mode admits only a `confirm` (a yes); grants are not in step 4."""
    granted = decision(outcome="approve")
    with pytest.raises(ValueError, match="decision"):
        open_record(
            action_key="k-1",
            kind="caution",
            digest=None,
            subgoal="s1",
            verb="click",
            role="Button",
            before=BEFORE,
            decision=granted,
        )
    assert not granted.consumed


def test_a_refused_decision_is_not_consumed() -> None:
    other = decision("k-2")
    with pytest.raises(ValueError, match="decision"):
        open_record(
            action_key="k-1",
            kind="caution",
            digest=None,
            subgoal="s1",
            verb="click",
            role="Button",
            before=BEFORE,
            decision=other,
        )
    assert not other.consumed


def record(
    key: str,
    verb: str = "click",
    role: str = "Button",
    *,
    phase: Phase = "acting",
    kind: Kind = "caution",
    digest: str | None = None,
) -> V2Record:
    return V2Record(
        action_key=key,
        subgoal="s1",
        decision_id="d-000000000001",
        verb=verb,
        role=role,
        phase=phase,
        before=BEFORE,
        kind=kind,
        digest=digest,
    )


def test_an_open_record_refuses_the_start_and_names_the_action() -> None:
    refusal = start_refusal([(record("k-1", "press", "Edit"), None)])
    assert refusal is not None
    assert (refusal.token, refusal.verb, refusal.role) == ("unsettled_action", "press", "Edit")


@pytest.mark.parametrize(
    "outcome",
    ["unknown", "delivery_uncertain", "weak_only", "delivered", "nothing_seen", None],
)
def test_an_unsettled_outcome_refuses_the_start(outcome: str | None) -> None:
    assert start_refusal([(record("k-1"), outcome)]) is not None


def test_a_written_record_with_no_outcome_refuses_the_start() -> None:
    """[V2.88] L11, [V2.15] Q9: the process died after the write-ahead and before the dispatch
    was marked: the record is still `written` and holds no outcome."""
    written = dataclasses.replace(record("k-1", "click", "Button"), phase="written")
    refusal = start_refusal([(written, None)])
    assert refusal is not None
    assert (refusal.token, refusal.verb, refusal.role) == ("unsettled_action", "click", "Button")


@pytest.mark.parametrize(
    "outcome", ["delivered_verified", "done_already", "not_delivered", "no_effect"]
)
def test_settled_records_let_the_task_start(outcome: str) -> None:
    assert start_refusal([(record("k-1"), outcome)]) is None


def test_no_records_let_the_task_start() -> None:
    assert start_refusal([]) is None


# ---- the key's state over all its records ([V2.93] Q3; WAL-01) ---------------------------------


@pytest.mark.parametrize(
    ("outcomes", "state"),
    [
        ([], "fresh"),
        (["not_delivered", "no_effect"], "fresh"),
        (["unknown", "no_effect"], "unsettled"),
        (["delivery_uncertain", "not_delivered"], "unsettled"),
        (["weak_only", "no_effect"], "unsettled"),
        (["delivered", "not_delivered"], "unsettled"),
        ([None, "no_effect"], "unsettled"),
        (["unknown", "delivered_verified"], "done"),
        (["done_already", None], "done"),
    ],
    ids=[
        "none",
        "all_released",
        "unknown_then_released",
        "uncertain_then_released",
        "weak_then_released",
        "delivered_then_released",
        "open_then_released",
        "unknown_then_done",
        "done_then_open",
    ],
)
def test_a_keys_state_rolls_up_every_record(outcomes: list[str | None], state: str) -> None:
    """Done, then unsettled, then fresh only when every record is released: a released
    outcome never replaces unknown, delivery_uncertain, weak_only or delivered."""
    assert key_state(outcomes) == state


def test_an_earlier_unsettled_record_refuses_the_start_after_a_released_one() -> None:
    """WAL-01: the latest record does not win."""
    refusal = start_refusal(
        [(record("k-1", "press", "Edit"), "unknown"), (record("k-1"), "no_effect")]
    )
    assert refusal is not None
    assert (refusal.verb, refusal.role) == ("press", "Edit")


def test_a_done_key_is_not_unsettled() -> None:
    """[V2.93] Q4: the scan is over key status; a done commit key is not unsettled."""
    done = [(record("k-1", kind="commit"), "unknown"),
            (record("k-1", kind="commit"), "delivered_verified")]  # fmt: skip
    assert start_refusal(done) is None


def test_a_settled_caution_record_never_masks_an_unsettled_one() -> None:
    """[V2.160] (8) CA-09: each caution record is judged on its own."""
    both = [(record("k-1"), "unknown"), (record("k-1"), "delivered_verified")]
    assert start_refusal(both) is not None


# ---- closing a record and admitting a key ([V2.17] items 4 to 6; [V2.92] W15) -----------------


def test_a_proven_none_on_a_caution_key_closes_no_effect_and_releases_it() -> None:
    closed = close_token(report("none"), kind="caution", full_hold=True)
    assert closed == "no_effect"
    assert closed in RELEASED


def test_nothing_seen_by_the_deadline_is_not_a_proven_none() -> None:
    """W15: a read before the whole submit hold ended has another outcome name, unsettled."""
    closed = close_token(report("none"), kind="caution", full_hold=False)
    assert closed == "nothing_seen"
    assert closed not in RELEASED
    assert closed != "no_effect"


@pytest.mark.parametrize("full_hold", [True, False])
def test_nothing_observed_after_a_declared_commit_is_delivery_uncertain(full_hold: bool) -> None:
    """[V2.93] Q3: for send, submit, delete or pay, nothing observed does not prove nothing
    was sent."""
    closed = close_token(report("none"), kind="commit", full_hold=full_hold)
    assert closed == "delivery_uncertain"
    assert closed not in RELEASED


WEAK: list[tuple[tuple[EffectClass, ...], tuple[Token, ...]]] = [
    (("focus",), ()),
    (("own_state",), ()),
    ((), ("frame_changed",)),
]


@pytest.mark.parametrize(("classes", "tokens"), WEAK, ids=["focus", "own_state", "frame"])
def test_weak_only_keeps_the_key_consumed(
    classes: tuple[EffectClass, ...], tokens: tuple[Token, ...]
) -> None:
    closed = close_token(report(*classes, tokens=tokens), kind="caution", full_hold=True)
    assert closed == "weak_only"
    assert closed not in RELEASED


def test_unknown_keeps_the_key_consumed() -> None:
    assert close_token(report("unknown"), kind="caution", full_hold=True) not in RELEASED
    unread = report("content_changed", unread=["url"])
    assert close_token(unread, kind="caution", full_hold=True) not in RELEASED


def test_unsettled_at_r2_asks_again() -> None:
    assert admission("R2", "unsettled") == "confirm"


def test_a_released_key_is_fresh() -> None:
    assert admission("R2", "fresh") == "fresh"


def test_a_done_r2_key_is_done() -> None:
    assert admission("R3", "done") == "done"


@pytest.mark.parametrize(
    ("risk", "repeats"), [("R0", 2), ("R1", 3)], ids=["next_twice", "page_down_three_times"]
)
def test_r0_and_r1_repeats_are_always_fresh(risk: Risk, repeats: int) -> None:
    seen = [admission(risk, "done") for _ in range(repeats)]
    assert seen == ["fresh"] * repeats


def test_done_with_the_same_digest_is_a_model_fault() -> None:
    """[V2.92] W16, [V2.93] Q6: the same key and the same content digest."""
    assert done_kind(same_digest=True) == ("done_already", "model_fault")


def test_done_with_another_digest_is_a_limit_with_no_strike() -> None:
    assert done_kind(same_digest=False) == ("done_other_content", "limit")


# ---- the kill and the void ([V2.92] W4, W5; [V2.93] Q1, Q7) ------------------------------------


def test_a_record_in_flight_settles_unknown_on_kill() -> None:
    assert on_kill(record("k-1")) == "unknown"


def test_a_written_record_is_voided_by_an_in_process_kill() -> None:
    """Q1: a kill handled in-process before the dispatch call takes the no-dispatch branch
    and writes the void itself; only a process death leaves the record open (read unknown)."""
    assert on_kill(record("k-1", phase="written")) == "not_delivered"


@pytest.mark.parametrize("phase", ["written", "acting"])
def test_a_void_closes_a_record_not_delivered_and_releases_the_key(phase: Phase) -> None:
    """W5, Q7: the first check (before `acting`) or the second one (after it, right before the
    dispatch call) failed: the dispatch was never called."""
    closed = void_token(record("k-1", phase=phase))
    assert closed == "not_delivered"
    assert closed in RELEASED


def test_a_void_closed_record_lets_the_next_start_go() -> None:
    written = record("k-1", phase="written")
    assert start_refusal([(written, void_token(written))]) is None


def test_an_open_written_record_after_a_crash_refuses_the_next_start() -> None:
    refusal = start_refusal([(record("k-1", "press", "Edit", phase="written"), None)])
    assert refusal is not None
    assert (refusal.token, refusal.verb, refusal.role) == ("unsettled_action", "press", "Edit")


def test_a_closed_record_is_never_voided() -> None:
    with pytest.raises(ValueError, match="void"):
        void_token(record("k-1", phase="verified"))


# ---- the closes a dispatch makes, pure ([V2.92] W3, W4; [V2.98] A, B) -------------------------


@pytest.mark.parametrize(
    ("events", "closed"),
    [
        (["raised"], "delivery_uncertain"),
        (["not_delivered", "raised"], "delivery_uncertain"),
        (["delivery_uncertain"], "delivery_uncertain"),
        (["delivered_unverified"], None),
        (["delivered_verified"], None),
        (["not_delivered", "delivered_verified"], None),
        (["delivered_unverified", "killed"], "unknown"),
        (["delivery_uncertain", "killed"], "unknown"),
        (["not_delivered", "not_delivered"], "not_delivered"),
        (["not_delivered", "stopped"], "not_delivered"),
        (["not_delivered"], "not_delivered"),
    ],
    ids=[
        "raised",
        "retry_raised",
        "uncertain",
        "delivered_unverified_left_acting",
        "delivered_verified_left_acting",
        "retry_delivered_left_acting",
        "kill_after_the_call",
        "kill_after_an_uncertain_call",
        "two_sent_nothing",
        "retry_stopped",
        "one_call_sent_nothing",
    ],
)
def test_a_dispatch_closes_by_its_events(events: list[str], closed: str | None) -> None:
    """A raised call may have acted; a kill seen after the call is unknown; only two sends
    that provably sent nothing, or one and a stopped retry, release; a delivered dispatch is
    left acting (None) for the runner's single close."""
    assert close_dispatch(events) == closed


def test_the_dispatch_close_is_total_and_never_releases_by_default() -> None:
    """[V2.98] A: every sequence maps to an outcome (or acting); a sequence not listed maps to
    unknown, never a released outcome."""
    alphabet = sorted(DISPATCH_EVENTS)
    released = {seq for seq, out in CLOSINGS.items() if out in RELEASED}
    assert released == {
        ("not_delivered", "not_delivered"),
        ("not_delivered", "stopped"),
        ("not_delivered", "killed"),
        ("not_delivered",),
    }
    for length in range(5):
        for seq in itertools.product(alphabet, repeat=length):
            closed = close_dispatch(seq)
            assert closed is None or closed in OUTCOMES
            if seq not in CLOSINGS:
                assert closed == "unknown", seq
            if closed in RELEASED:
                assert seq in released


def test_a_kill_after_a_call_that_sent_nothing_releases() -> None:
    """[V2.138] (6), packet c2b note: a first call that provably sent nothing (v1's retry
    codes, no step tried), then the kill flag seen before the retry: v1's certain nothing-sent,
    a release, unlike a kill after a delivered or uncertain call."""
    assert close_dispatch(["not_delivered", "killed"]) == "not_delivered"
    assert close_dispatch(["delivered_verified", "killed"]) == "unknown"


def test_no_events_is_unknown_not_a_void() -> None:
    """A void (no call made) is the gate's own write, never inferred from an empty record."""
    assert close_dispatch([]) == "unknown"


# ---- operator findings ([V2.93] Q1, [V2.98] D) -------------------------------------------------


@pytest.mark.parametrize(
    ("finding", "state"),
    [
        ("sent_once", "done"),
        ("not_sent", "fresh"),
        ("cannot_tell", "unsettled"),
        ("sent_more_than_once", "done"),
        ("accepted_unknown", "done"),
    ],
)
def test_a_finding_sets_the_records_part_of_the_key_state(finding: Finding, state: str) -> None:
    effective = finding_outcome(finding, "unknown")
    assert key_state([effective]) == state
    assert (start_refusal([(record("k-1"), effective)]) is None) is (state != "unsettled")


def test_the_findings_are_a_closed_set() -> None:
    assert {
        "sent_once",
        "not_sent",
        "cannot_tell",
        "sent_more_than_once",
        "accepted_unknown",
    } == FINDINGS
