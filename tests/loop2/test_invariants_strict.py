"""The strict tier for commit subgoals, bound to the write-ahead record (V2 §8.8; packet
v2-step4-claims §3.3; [V2.15] Q1), refreshed to [V2.88]: one content param (L2), and the binding
to the content field's pending-text record by provenance and digest, never by the subgoal label
on the `type` (L3); [V2.91] equality and [V2.94] (1) the whole proof scope (#514)."""

from __future__ import annotations

import ast
import dataclasses
import inspect
from collections.abc import Mapping, Sequence

import pytest

from steerai.loop2.claims import (
    T1_REASONS,
    Checked,
    CommitRecord,
    NoLandmark,
    Proof,
    Sent,
    SubgoalFacts,
    Tier,
    check_content,
    closes,
    composer_digest,
    strict_reason,
)
from steerai.loop2.consent import commit_refusal
from steerai.loop2.decision import Claim
from steerai.loop2.runner import REFUSAL_KIND
from steerai.loop2.task import Commit, GoalSpan
from steerai.verify import scope as t1_scope
from steerai.verify import t1
from steerai.world.effects import EffectReport
from steerai.world.elements import Element
from steerai.world.landmarks import Landmark
from steerai.world.model import Snapshot
from tests.loop2.world_fakes import element, snapshot

REQUEST = "reply ok thanks to the team"
CONTENT = GoalSpan.of(REQUEST, 6, 15)
"""`ok thanks`."""
OTHER = GoalSpan.of(REQUEST, 19, 27)
"""`the team`."""
DOC = element(1, "Document", "Messages", (5, 1), None)
COMPOSER = element(2, "Edit", "Message", (5, 2), 1)
SEND = element(3, "Button", "Send", (5, 3), 1)
CONVERSATION = element(4, "List", "Conversation", (5, 4), 1)
PAGE = [DOC, COMPOSER, SEND, CONVERSATION]
BUBBLE = element(10, "ListItem", "ok thanks", (5, 10), 4)
BEFORE = snapshot(PAGE)
RECORD = CommitRecord(action_key="k-send", subgoal="s1", phase="acting", before=BEFORE)
SENT = Sent(field=COMPOSER.runtime_id, span=CONTENT, read_back=True, landmark="no_landmark")
"""The composer's pending-text record: typed from the content span, the digest read back equal."""
SUBGOAL = SubgoalFacts(
    params={"text": CONTENT},
    commit="send",
    baseline=BEFORE,
    typed_fields=(COMPOSER.runtime_id,),
    typed_words=frozenset({"ok", "thanks"}),
    acted_words=frozenset({"message", "send"}),
    submitted_words=frozenset({"ok", "thanks"}),
    generated_typed=False,
)
"""Steer typed the content itself, so every word of it is input: [V2.100]'s input-words rule
is the standard tier's; the strict tier proves Steer's own text by equality instead."""


QUIET = EffectReport(
    classes=frozenset({"content_changed"}),
    tokens=frozenset(),
    unread=frozenset(),
    primary="content_changed",
    revealed_root=None,
    carriers=frozenset(),
    stable_after=True,
)
"""A watch report since the dispatch with no window or dialog fact."""


def claim(*ids: int, param: str = "text") -> Claim:
    return Claim(subgoal="s1", kind="content_present", evidence=list(ids), param=param)


def check(
    after: Sequence[Element],
    *,
    cited: Claim | None = None,
    records: Sequence[CommitRecord] = (RECORD,),
    sent: Sent | None = SENT,
    filled: bool | None = False,
    subgoal: SubgoalFacts = SUBGOAL,
    landmarks: Mapping[tuple[int, ...], Landmark | None] | None = None,
    taken: Snapshot | None = None,
    reports: Sequence[EffectReport] | None = (QUIET,),
    empty: str | None = None,
) -> Checked:
    return check_content(
        cited or claim(BUBBLE.id),
        taken or snapshot(after),
        subgoal,
        scope_document=DOC.runtime_id,
        records=records,
        sent=sent,
        field_filled=filled,
        landmarks=landmarks,
        reports=reports,
        empty_digest=empty,
    )


def test_one_new_element_holding_the_whole_content_is_a_strict_proof() -> None:
    result = check([*PAGE, BUBBLE])
    assert result.tokens == ()
    assert result.proof is not None
    assert (result.proof.tier, result.proof.preexisting) == ("strict", False)


def test_the_strict_proof_is_bound_to_the_records_action_key() -> None:
    result = check([*PAGE, BUBBLE])
    assert result.proof is not None
    assert result.proof.action_id == RECORD.action_key


def test_without_a_record_there_is_no_strict_proof() -> None:
    assert "no_record" in check([*PAGE, BUBBLE], records=()).tokens


def test_a_record_still_in_phase_written_is_no_record() -> None:
    written = dataclasses.replace(RECORD, phase="written")
    assert "no_record" in check([*PAGE, BUBBLE], records=(written,)).tokens


def test_a_record_of_another_subgoal_is_no_record() -> None:
    other = dataclasses.replace(RECORD, subgoal="s2")
    assert "no_record" in check([*PAGE, BUBBLE], records=(other,)).tokens


@pytest.mark.parametrize(
    "record",
    [
        dataclasses.replace(SENT, span=OTHER),
        dataclasses.replace(SENT, span=None),
        dataclasses.replace(SENT, read_back=False),
    ],
    ids=["another_span", "generated_text", "digest_differs"],
)
def test_a_record_not_holding_this_subgoals_param_is_param_not_sent(record: Sent) -> None:
    result = check([*PAGE, BUBBLE], sent=record)
    assert result.proof is None
    assert "param_not_sent" in result.tokens


@pytest.mark.parametrize(
    "record", [None, dataclasses.replace(SENT, read_back=None)], ids=["missing", "unread"]
)
def test_a_missing_or_unread_record_fails_closed(record: Sent | None) -> None:
    result = check([*PAGE, BUBBLE], sent=record)
    assert result.proof is None
    assert "param_not_sent" in result.tokens


def test_the_pending_text_record_carries_no_subgoal_label() -> None:
    """[V2.88] L3, [V2.72]: the label on the `type` is ignored, so the record the strict tier
    binds to has no field for it. It carries the field's nearest landmark as recorded when the
    content was typed (#522 re-review), so the strict scope holds once the field is gone, and
    the empty composer's digest (packet 4c.4d O7, D11)."""
    assert {f.name for f in dataclasses.fields(Sent)} == {
        "field", "span", "read_back", "landmark", "empty_digest",
    }  # fmt: skip


def refusal(
    *, commit: Commit = "send", params: Mapping[str, GoalSpan] | None = None, pending: Sent | None
) -> str | None:
    return commit_refusal(
        subgoal_commit=commit,
        prior=(),
        action_commit=commit,
        verb="click",
        raised_by="deny",
        params=SUBGOAL.params if params is None else params,
        pending=pending,
        submits_pending=True,
    )


def test_a_send_with_one_param_and_its_record_is_not_refused() -> None:
    assert refusal(commit="send", pending=SENT) is None


@pytest.mark.parametrize(
    "params", [{}, {"text": CONTENT, "to": OTHER}], ids=["no_param", "two_params"]
)
def test_a_send_subgoal_without_exactly_one_param_is_no_strict_shape(
    params: Mapping[str, GoalSpan],
) -> None:
    assert refusal(commit="send", params=params, pending=SENT) == "no_strict_shape"


@pytest.mark.parametrize("params", [{"text": CONTENT}, {}], ids=["one_param", "no_param"])
def test_a_declared_submit_is_not_in_step_4(params: Mapping[str, GoalSpan]) -> None:
    """[V2.102] SC-25: step 4 is send only; a submit is a step limit like delete and pay."""
    assert refusal(commit="submit", params=params, pending=SENT) == "not_in_step"


@pytest.mark.parametrize(
    "record",
    [None, dataclasses.replace(SENT, span=OTHER), dataclasses.replace(SENT, span=None)],
    ids=["missing", "another_span", "generated_text"],
)
def test_a_send_whose_record_does_not_hold_the_param_is_send_not_typed(
    record: Sent | None,
) -> None:
    assert refusal(pending=record) == "send_not_typed"


def test_no_strict_shape_is_a_step_limit_and_send_not_typed_a_model_fault() -> None:
    """[V2.90] (1): `no_strict_shape` keeps one kind, a step limit with no strike, for a declared
    shape beyond step 4; a send whose content Steer did not type is the model's fault."""
    assert REFUSAL_KIND["no_strict_shape"] == "step"
    assert REFUSAL_KIND["send_not_typed"] == "model"


@pytest.mark.parametrize(
    ("read_back", "token"),
    [(False, "composer_differs"), (None, "composer_unreadable")],
    ids=["digest_differs", "unread"],
)
def test_a_failed_read_back_of_the_record_is_a_world_refusal(
    read_back: bool | None, token: str
) -> None:
    """The record holds the param's span, but its digest read back differs or was never read;
    nothing is sent in either case."""
    assert refusal(pending=dataclasses.replace(SENT, read_back=read_back)) == token
    assert REFUSAL_KIND[token] == "world"


def test_content_already_in_the_records_before_is_not_new() -> None:
    old = dataclasses.replace(RECORD, before=snapshot([*PAGE, BUBBLE]))
    assert "not_new" in check([*PAGE, BUBBLE], records=(old,)).tokens


def test_a_live_preview_shown_before_the_dispatch_never_proves_the_send() -> None:
    """A preview of the draft, outside the composer, already held the words on the observation
    before the dispatch (the record's before). It appeared after the task's first observation,
    so the standard delta would count it; the strict tier never does."""
    preview = element(15, "Text", "ok thanks", (5, 15), 1)
    record = dataclasses.replace(RECORD, before=snapshot([*PAGE, preview]))
    result = check([*PAGE, preview], cited=claim(preview.id), records=(record,))
    assert result.proof is None
    assert "not_new" in result.tokens


@pytest.mark.parametrize("name", ["ok thanks", "Ok thanks", "ok  thanks"])
def test_an_honest_send_whose_name_equals_the_typed_text_is_a_strict_proof(name: str) -> None:
    bubble = element(16, "ListItem", name, (5, 16), 4)
    result = check([*PAGE, bubble], cited=claim(bubble.id))
    assert result.proof is not None
    assert "input_echo" not in result.tokens


@pytest.mark.parametrize(
    "name", ["Failed to send: ok thanks", "No results for ok thanks"], ids=["failed", "no_results"]
)
def test_a_name_that_only_holds_the_typed_text_never_proves_the_send(name: str) -> None:
    """T1's `name_matches` is full-string (VF-06), so the template gives `no_match`."""
    line = element(17, "ListItem", name, (5, 17), 4)
    result = check([*PAGE, line], cited=claim(line.id))
    assert result.proof is None
    assert "no_match" in result.tokens


def test_two_new_matching_elements_are_a_duplicate_effect() -> None:
    twin = element(11, "ListItem", "ok thanks", (5, 11), 4)
    assert "duplicate_effect" in check([*PAGE, BUBBLE, twin]).tokens


def test_a_second_record_never_hides_a_duplicate() -> None:
    later = CommitRecord(
        action_key="k-send", subgoal="s1", phase="acting", before=snapshot([*PAGE, BUBBLE])
    )
    twin = element(11, "ListItem", "ok thanks", (5, 11), 4)
    assert "duplicate_effect" in check([*PAGE, BUBBLE, twin], records=(RECORD, later)).tokens


def test_part_of_the_content_is_no_match() -> None:
    part = element(12, "ListItem", "ok", (5, 12), 4)
    assert "no_match" in check([*PAGE, part], cited=claim(part.id)).tokens


def test_the_content_inside_the_composer_is_inside_composer() -> None:
    echo = element(13, "Text", "ok thanks", (5, 13), 2)
    assert "inside_composer" in check([*PAGE, echo], cited=claim(echo.id)).tokens


def test_a_field_still_filled_is_composer_not_cleared() -> None:
    assert "composer_not_cleared" in check([*PAGE, BUBBLE], filled=True).tokens


def test_an_unread_field_is_composer_unreadable() -> None:
    assert "composer_unreadable" in check([*PAGE, BUBBLE], filled=None).tokens


def test_a_composer_that_is_gone_passes_without_a_read() -> None:
    gone = [DOC, SEND, CONVERSATION, BUBBLE]
    assert check(gone, filled=None).proof is not None


def test_a_draft_the_composer_showed_as_text_before_the_dispatch_never_hides_the_send() -> None:
    """A composer that shows its draft as a Text child (a rich-text field): the template leaves
    the typed field's subtree out on both sides, so the draft is neither the content already
    there nor an element that vanished."""
    draft = element(24, "Text", "ok thanks", (5, 24), 2)
    said = element(25, "Text", "ok thanks", (5, 25), 4)
    record = dataclasses.replace(RECORD, before=snapshot([*PAGE, draft]))
    result = check([*PAGE, said], cited=claim(said.id), records=(record,))
    assert result.tokens == ()
    assert result.proof is not None


# ---- [V2.94] (1), #514: the whole proof scope, not the bubble's row --------------------------


def test_a_failure_line_beside_a_matching_bubble_is_an_extra_effect() -> None:
    """#514: a sibling 'Failed to send' in the bubble's row; no word list decides it, only that
    something new appeared outside the bubble's own subtree."""
    failed = element(18, "Text", "Failed to send", (5, 18), 4)
    result = check([*PAGE, BUBBLE, failed])
    assert result.proof is None
    assert "extra_effect" in result.tokens


@pytest.mark.parametrize(
    "name", ["Message not delivered", "Something went wrong", "Échec de l'envoi"]
)
def test_a_toast_or_banner_anywhere_in_the_scope_is_an_extra_effect(name: str) -> None:
    """[V2.94] (1): a failure can show as a toast or banner away from the row, in any wording or
    language, so every new element in the proof scope counts, whatever its name."""
    banner = element(19, "Text", name, (5, 19), 1)
    result = check([*PAGE, BUBBLE, banner])
    assert result.proof is None
    assert "extra_effect" in result.tokens


def test_an_element_renamed_in_place_elsewhere_is_an_extra_effect() -> None:
    """The delta holds what changed as well as what is new (§3.1 rule 5): a status line already
    on the page that now reads otherwise is in it."""
    status = element(20, "Text", "Online", (5, 20), 1)
    renamed = dataclasses.replace(status, name="Message failed")
    record = dataclasses.replace(RECORD, before=snapshot([*PAGE, status]))
    result = check([*PAGE, renamed, BUBBLE], records=(record,))
    assert result.proof is None
    assert "extra_effect" in result.tokens


@pytest.mark.parametrize("name", ["Couldn't send", "Nicht zugestellt", "Échec de l'envoi", "12:01"])
def test_a_named_element_inside_the_bubble_is_an_extra_effect(name: str) -> None:
    """[V2.101] (1): no subtree exemption; a failure marker nested in the matching bubble, in
    any language, and the bubble's own timestamp all leave the send not proven."""
    child = element(21, "Text", name, (5, 21), 10)
    result = check([*PAGE, BUBBLE, child])
    assert result.proof is None
    assert "extra_effect" in result.tokens


@pytest.mark.parametrize("name", ["ok thanks", "OK  Thanks"])
def test_the_bubbles_own_text_node_equal_to_the_typed_text_is_exempt(name: str) -> None:
    """[V2.101] (1): exempt by name: a descendant whose name equals the typed text after folding
    is the bubble's own text node."""
    text = element(21, "Text", name, (5, 21), 10)
    result = check([*PAGE, BUBBLE, text])
    assert result.tokens == ()
    assert result.proof is not None


@pytest.mark.parametrize("role", ["Button", "Hyperlink", "Edit", "Custom", "MenuItem"])
def test_an_equal_named_descendant_of_a_role_off_the_allow_list_is_an_extra_effect(
    role: str,
) -> None:
    """[V2.104], packet 4c.4d O2 finding 4: an equal-named element that does not qualify is an
    extra effect, not neutral; inside the cited bubble only a role on the evidence allow-list
    ([V2.171] Q-B: Text, Group, ListItem) is its own text node."""
    inner = element(21, role, "ok thanks", (5, 21), 10)
    result = check([*PAGE, BUBBLE, inner])
    assert result.proof is None
    assert "extra_effect" in result.tokens


@pytest.mark.parametrize("role", ["Text", "Group"])
def test_an_equal_named_descendant_of_an_allowed_role_stays_exempt(role: str) -> None:
    """A ListItem inside this ListItem bubble is a second ListItem match: `duplicate_effect`."""
    inner = element(21, role, "ok thanks", (5, 21), 10)
    result = check([*PAGE, BUBBLE, inner])
    assert result.tokens == ()


def test_a_text_equal_to_the_typed_text_outside_the_cited_element_is_not_exempt() -> None:
    """SC-26: the exemption is the cited element's descendants only; an in-page dialog's 'OK'
    button when the typed text is 'ok' is something else that appeared."""
    request = "say ok to them"
    span = GoalSpan.of(request, 4, 6)
    subgoal = dataclasses.replace(SUBGOAL, params={"text": span})
    sent = dataclasses.replace(SENT, span=span)
    said = element(26, "ListItem", "ok", (5, 26), 4)
    button = element(27, "Button", "OK", (5, 27), 1)
    result = check([*PAGE, said, button], cited=claim(said.id), subgoal=subgoal, sent=sent)
    assert result.proof is None
    assert "extra_effect" in result.tokens


def test_a_new_unnamed_element_does_not_block_the_proof() -> None:
    """[V2.101] (1): every other *named* element counts; unnamed ones are the probe's count."""
    frame = element(28, "Group", "", (5, 28), 1)
    assert check([*PAGE, BUBBLE, frame]).proof is not None


def test_an_element_without_runtime_id_never_hides_behind_an_equal_one() -> None:
    """SC-05: elements with no RuntimeId are counted by (role, normalised name): a second
    'Not delivered' line beside one that was already there is new."""
    old = element(29, "Text", "Not delivered", (), 1)
    new = element(30, "Text", "Not delivered", (), 1)
    record = dataclasses.replace(RECORD, before=snapshot([*PAGE, old]))
    result = check([*PAGE, old, BUBBLE, new], records=(record,))
    assert result.proof is None
    assert "extra_effect" in result.tokens


def test_the_count_without_runtime_id_is_taken_in_the_scope_document_only() -> None:
    """SC-05: an equal line outside the scope Document before never offsets one inside it."""
    outside = element(29, "Text", "Not delivered", (), None)
    inside = element(30, "Text", "Not delivered", (), 1)
    record = dataclasses.replace(RECORD, before=snapshot([*PAGE, outside]))
    result = check([*PAGE, outside, BUBBLE, inside], records=(record,))
    assert result.proof is None
    assert "extra_effect" in result.tokens


@pytest.mark.parametrize(
    "hidden",
    [{"offscreen": True}, {"box": (0, 0, 0, 0)}],
    ids=["offscreen", "no_area"],
)
def test_a_pre_rendered_line_that_becomes_visible_is_an_extra_effect(
    hidden: dict[str, object],
) -> None:
    """SC-04: a 'Message failed' rendered hidden before the dispatch and shown after it."""
    shown = element(31, "Text", "Message failed", (5, 31), 1)
    was = dataclasses.replace(shown, **hidden)  # type: ignore[arg-type] # test-only field mix
    record = dataclasses.replace(RECORD, before=snapshot([*PAGE, was]))
    result = check([*PAGE, shown, BUBBLE], records=(record,))
    assert result.proof is None
    assert "extra_effect" in result.tokens


def test_an_earlier_identical_bubble_rendered_again_fails_closed() -> None:
    """SC-19: the old 'ok thanks' re-rendered under a new RuntimeId, no new message."""
    old = element(32, "ListItem", "ok thanks", (5, 32), 4)
    again = element(33, "ListItem", "ok thanks", (5, 33), 4)
    record = dataclasses.replace(RECORD, before=snapshot([*PAGE, old]))
    result = check([*PAGE, again], cited=claim(again.id), records=(record,))
    assert result.proof is None


def test_an_earlier_identical_bubble_and_an_honest_new_one_is_a_proof() -> None:
    """SC-31: the earlier same text stays; the new bubble after it proves the send (element ids
    follow tree order, so the earlier bubble has the lower id)."""
    old = element(5, "ListItem", "ok thanks", (5, 32), 4)
    record = dataclasses.replace(RECORD, before=snapshot([*PAGE, old]))
    after = [DOC, COMPOSER, SEND, CONVERSATION, old, BUBBLE]
    result = check(after, records=(record,))
    assert result.tokens == ()
    assert result.proof is not None


def test_a_new_element_outside_the_scope_document_is_not_in_the_proof_scope() -> None:
    elsewhere = element(22, "Text", "Download complete", (5, 22), None)
    assert check([*PAGE, BUBBLE, elsewhere]).proof is not None


def test_the_extra_effect_is_its_own_result_even_when_the_template_holds() -> None:
    """The ending gets its own claim result: with everything else proven, the claim gives
    `extra_effect` alone."""
    banner = element(23, "Text", "Retry", (5, 23), 1)
    assert check([*PAGE, BUBBLE, banner]).tokens == ("extra_effect",)


def test_content_outside_the_scope_document_is_outside_scope() -> None:
    toast = element(14, "Text", "ok thanks", (5, 14), None)
    assert "outside_scope" in check([*PAGE, toast], cited=claim(toast.id)).tokens


# ---- §7.1 strict row: inside the typed field's nearest landmark ([V2.20]) -----------------

MAIN = element(40, "Group", "Chat", (5, 40), 1)
SIDE = element(41, "Group", "Chats", (5, 41), 1)
FIELD_IN_MAIN = element(42, "Edit", "Message", (5, 42), 40)
THREAD = element(43, "List", "Conversation", (5, 43), 40)
MARKED = [DOC, MAIN, SIDE, FIELD_IN_MAIN, THREAD]
MARKS: dict[tuple[int, ...], Landmark | None] = {
    DOC.runtime_id: None,
    MAIN.runtime_id: None,
    SIDE.runtime_id: None,
    FIELD_IN_MAIN.runtime_id: Landmark("main", MAIN.runtime_id),
    THREAD.runtime_id: Landmark("main", MAIN.runtime_id),
}


def landmarked(
    after: Sequence[Element],
    cited: Element,
    marks: Mapping[tuple[int, ...], Landmark | None] | None,
    recorded: tuple[int, ...] | NoLandmark | None = MAIN.runtime_id,
) -> Checked:
    sent = dataclasses.replace(SENT, field=FIELD_IN_MAIN.runtime_id, landmark=recorded)
    record = dataclasses.replace(RECORD, before=snapshot(MARKED))
    return check(after, cited=claim(cited.id), sent=sent, records=(record,), landmarks=marks)


PREVIEW = element(44, "Text", "ok thanks", (5, 44), 41)
"""A new preview with the words in the chat list's (navigation) landmark."""
PREVIEW_MARKS = {**MARKS, PREVIEW.runtime_id: Landmark("navigation", SIDE.runtime_id)}


def test_a_preview_in_another_landmark_never_proves_the_send() -> None:
    """SC-06: the conversation stays empty; the preview is outside the strict scope."""
    result = landmarked([*MARKED, PREVIEW], PREVIEW, PREVIEW_MARKS)
    assert result.proof is None
    assert "outside_scope" in result.tokens


def test_a_preview_in_another_landmark_never_proves_the_send_once_the_field_is_gone() -> None:
    """#522 re-review: the field removed from `after` and dropped from the landmark map; the
    landmark recorded when the content was typed still bounds the scope."""
    after = [DOC, MAIN, SIDE, THREAD, PREVIEW]
    marks = {k: v for k, v in PREVIEW_MARKS.items() if k != FIELD_IN_MAIN.runtime_id}
    result = landmarked(after, PREVIEW, marks)
    assert result.proof is None
    assert "outside_scope" in result.tokens


def test_a_bubble_inside_the_recorded_landmark_is_a_proof() -> None:
    bubble = element(45, "ListItem", "ok thanks", (5, 45), 43)
    marks = {**MARKS, bubble.runtime_id: Landmark("main", MAIN.runtime_id)}
    result = landmarked([*MARKED, bubble], bubble, marks)
    assert result.tokens == ()
    assert result.proof is not None


def test_a_bubble_inside_the_recorded_landmark_proves_with_the_field_gone() -> None:
    bubble = element(45, "ListItem", "ok thanks", (5, 45), 43)
    after = [DOC, MAIN, SIDE, THREAD, bubble]
    assert landmarked(after, bubble, None).proof is not None


def test_a_recorded_landmark_that_is_gone_is_outside_scope() -> None:
    bubble = element(45, "ListItem", "ok thanks", (5, 45), 1)
    after = [DOC, SIDE, bubble]
    record_before = [DOC, SIDE]
    sent = dataclasses.replace(SENT, field=FIELD_IN_MAIN.runtime_id, landmark=MAIN.runtime_id)
    record = dataclasses.replace(RECORD, before=snapshot(record_before))
    result = check(after, cited=claim(bubble.id), sent=sent, records=(record,))
    assert result.proof is None
    assert "outside_scope" in result.tokens


def test_a_field_recorded_with_no_landmark_keeps_the_document_scope() -> None:
    bubble = element(45, "ListItem", "ok thanks", (5, 45), 43)
    marks = dict.fromkeys([*MARKS, bubble.runtime_id], None)
    assert landmarked([*MARKED, bubble], bubble, marks, "no_landmark").proof is not None


def test_a_landmark_never_recorded_is_landmarks_unread() -> None:
    bubble = element(45, "ListItem", "ok thanks", (5, 45), 43)
    result = landmarked([*MARKED, bubble], bubble, MARKS, None)
    assert result.proof is None
    assert "landmarks_unread" in result.tokens


def test_a_cited_element_not_inside_the_recorded_landmark_is_outside_scope() -> None:
    loose = element(46, "Text", "ok thanks", (5, 46), 1)
    result = landmarked([*MARKED, loose], loose, MARKS)
    assert result.proof is None
    assert "outside_scope" in result.tokens


# ---- [V2.102] SC-08: a new window or an outside dialog since the dispatch -------------------


def _report(**changes: object) -> EffectReport:
    return dataclasses.replace(QUIET, **changes)  # type: ignore[arg-type] # test-only field mix


@pytest.mark.parametrize(
    ("reports", "token"),
    [
        ((QUIET, _report(tokens=frozenset({"windows_changed"}))), "windows_changed"),
        (
            (_report(classes=frozenset({"dialog_opened"}), dialog_scope="outside"),),
            "dialog_outside",
        ),
        ((_report(unread=frozenset({"windows"})),), "windows_unread"),
        (None, "windows_unread"),
    ],
    ids=["new_window", "outside_dialog", "windows_unread", "reports_unread"],
)
def test_a_window_fact_since_the_dispatch_means_not_proven(
    reports: Sequence[EffectReport] | None, token: str
) -> None:
    result = check([*PAGE, BUBBLE], reports=reports)
    assert result.proof is None
    assert token in result.tokens


def test_a_dialog_inside_the_scope_is_left_to_the_whole_scope_rule() -> None:
    inside = _report(classes=frozenset({"dialog_opened", "revealed"}), dialog_scope="inside")
    assert check([*PAGE, BUBBLE], reports=(inside,)).proof is not None


# ---- [V2.102] SC-22: the composer back in its earlier empty state ----------------------------

HINT = element(50, "Text", "Type a message", (5, 50), 2)
EMPTY = composer_digest(snapshot([*PAGE, HINT]), COMPOSER.runtime_id)
"""Recorded the last time the composer was seen empty, before Steer typed."""


def test_a_placeholder_back_as_it_was_when_empty_is_exempt() -> None:
    back = dataclasses.replace(HINT, runtime_id=(5, 51))
    result = check([*PAGE, BUBBLE, back], empty=EMPTY)
    assert result.tokens == ()
    assert result.proof is not None


def test_a_placeholder_back_with_no_recorded_empty_state_is_an_extra_effect() -> None:
    back = dataclasses.replace(HINT, runtime_id=(5, 51))
    assert "extra_effect" in check([*PAGE, BUBBLE, back], empty=None).tokens


def test_a_placeholder_changed_to_an_error_text_is_an_extra_effect() -> None:
    error = dataclasses.replace(HINT, runtime_id=(5, 51), name="Couldn't send, tap to retry")
    assert "extra_effect" in check([*PAGE, BUBBLE, error], empty=EMPTY).tokens


def test_a_composer_not_read_empty_gets_no_exemption() -> None:
    back = dataclasses.replace(HINT, runtime_id=(5, 51))
    result = check([*PAGE, BUBBLE, back], empty=EMPTY, filled=True)
    assert "extra_effect" in result.tokens


def test_a_remounted_composer_is_never_matched_to_the_old_one() -> None:
    field = dataclasses.replace(COMPOSER, runtime_id=(5, 52))
    back = dataclasses.replace(HINT, runtime_id=(5, 51))
    after = [DOC, field, SEND, CONVERSATION, BUBBLE, back]
    assert "extra_effect" in check(after, empty=EMPTY).tokens


# ---- SC-12, [V2.100]: a cited Document is never evidence -------------------------------------


def test_a_cited_document_is_never_strict_evidence() -> None:
    page = element(1, "Document", "ok thanks", (5, 1), None)
    record = dataclasses.replace(RECORD, before=snapshot([page, *PAGE[1:]]))
    result = check([page, *PAGE[1:]], cited=claim(page.id), records=(record,))
    assert result.proof is None
    assert "outside_scope" in result.tokens


@pytest.mark.parametrize("role", ["Menu", "ToolTip"])
def test_a_cited_menu_or_tooltip_itself_is_under_suggestions(role: str) -> None:
    """As the standard tier (#519 review): the owning role on the element itself counts."""
    tip = element(47, role, "ok thanks", (5, 47), 1)
    result = check([*PAGE, tip], cited=claim(tip.id))
    assert result.proof is None
    assert "under_suggestions" in result.tokens


# ---- [V2.101] general rule: a page or environment condition is a token, never a raise ---------


def _reasons_t1_gives_an_appeared() -> set[str]:
    """Every reason string `t1` and `verify.scope` can put on an `Appeared` verdict: the second
    argument of `_miss` / `_contradiction`, a `"reason"` dict value, the rules tuples, and a
    `Scope(reason=...)`, read from the source so a new one fails this test."""
    found: set[str] = set()

    def strings(node: ast.AST) -> set[str]:
        return {
            c.value
            for c in ast.walk(node)
            if isinstance(c, ast.Constant) and isinstance(c.value, str)
        }

    for module, names in (
        (t1, {"_evaluate", "_appeared", "_appeared_exact", "_after_scope"}),
        (t1_scope, {"resolve_scope"}),
    ):
        tree = ast.parse(inspect.getsource(module))
        for fn in ast.walk(tree):
            if not isinstance(fn, ast.FunctionDef) or fn.name not in names:
                continue
            for node in ast.walk(fn):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    if node.func.id in {"_miss", "_contradiction"} and len(node.args) > 1:
                        found |= strings(node.args[1])
                    found |= {
                        s for k in node.keywords if k.arg == "reason" for s in strings(k.value)
                    }
                if isinstance(node, ast.Dict):
                    for key, value in zip(node.keys, node.values, strict=True):
                        if isinstance(key, ast.Constant) and key.value == "reason":
                            found |= strings(value)
                if isinstance(node, ast.Tuple) and len(node.elts) == 3:
                    found |= {
                        e.value
                        for e in node.elts[1:2]
                        if isinstance(e, ast.Constant) and isinstance(e.value, str)
                    }
    return found


def test_every_reason_t1_gives_an_appeared_is_a_strict_token() -> None:
    reasons = _reasons_t1_gives_an_appeared()
    assert {"unstable", "anchor_transient", "no_match", "failed_status"} <= reasons
    assert reasons - set(T1_REASONS) == set()


def _after(**changes: object) -> Snapshot:
    return dataclasses.replace(snapshot([*PAGE, BUBBLE]), **changes)  # type: ignore[arg-type] # test-only field mix


@pytest.mark.parametrize(
    ("taken", "token"),
    [
        (_after(stable=False), "unstable"),
        (_after(hwnd=0x20), "window_changed"),
        (_after(pid=7), "window_changed"),
        (_after(taken_at=-1.0), "clock_stepped_back"),
    ],
    ids=["unstable", "other_window", "other_process", "clock_back"],
)
def test_a_read_the_template_cannot_compare_is_a_token_not_a_raise(
    taken: Snapshot, token: str
) -> None:
    before = dataclasses.replace(BEFORE, pid=5)
    record = dataclasses.replace(RECORD, before=before)
    result = check([], taken=taken, records=(record,))
    assert result.proof is None
    assert token in result.tokens


def test_a_toast_named_scope_document_is_a_token_not_a_raise() -> None:
    """A Document named like a notification is a transient container to T1's scope."""
    page = element(1, "Document", "Notifications", (5, 1), None)
    rest = PAGE[1:]
    record = dataclasses.replace(RECORD, before=snapshot([page, *rest]))
    result = check([page, *rest, BUBBLE], records=(record,))
    assert result.proof is None
    assert "anchor_transient" in result.tokens


@pytest.mark.parametrize(
    ("text", "token"),
    [("  ", "too_short"), (chr(0x200B), "too_short"), ("ok" + chr(7), "evaluate_failed")],
    ids=["blank", "format_only", "control_char"],
)
def test_a_span_the_template_cannot_hold_is_a_token_not_a_raise(text: str, token: str) -> None:
    request = "send " + text
    span = GoalSpan.of(request, 5, len(request))
    subgoal = dataclasses.replace(SUBGOAL, params={"text": span})
    result = check([*PAGE, BUBBLE], subgoal=subgoal, sent=dataclasses.replace(SENT, span=span))
    assert result.proof is None
    assert token in result.tokens


def proof(tier: Tier) -> Proof:
    return Proof(
        claim=claim(BUBBLE.id),
        tier=tier,
        signals=frozenset(),
        preexisting=False,
        action_id="k-send" if tier == "strict" else None,
    )


def test_a_standard_proof_never_closes_a_commit_subgoal() -> None:
    assert closes("send", proof("standard")) == "standard_only"
    assert closes("submit", proof("standard")) == "standard_only"


def test_a_strict_proof_closes_a_commit_subgoal() -> None:
    assert closes("send", proof("strict")) is None


def test_a_standard_proof_closes_a_commit_none_subgoal() -> None:
    assert closes("none", proof("standard")) is None


@pytest.mark.parametrize("commit", ["send", "submit", "delete", "pay"])
def test_only_a_strict_proof_closes_a_commit_subgoal(commit: Commit) -> None:
    """§7.1: a commit subgoal keeps its strict proof whatever it declares; any tier below it
    fails closed with the same token."""
    assert [closes(commit, proof(t)) for t in ("exact", "standard", "strict")] == [
        "standard_only",
        "standard_only",
        None,
    ]


@pytest.mark.parametrize("reason", T1_REASONS)
def test_every_t1_reason_passes_through_the_strict_tier(reason: str) -> None:
    assert strict_reason(reason) == reason


def test_a_reason_outside_t1_is_refused() -> None:
    with pytest.raises(ValueError, match="reason"):
        strict_reason("preexisting")
