"""`content_present` at the standard tier (packet v2-step4-claims §3.1, §3.2; [V2.3], [V2.15] Q4
and amendment 1), refreshed to the later rulings: the baseline and its rebase ([V2.72],
[V2.73]), task-wide echo guards ([V2.38]), every param on one observation with one element per
param ([V2.39], [V2.40]), the scope ([V2.73] (1)), the own name only ([V2.88] L10) and the
step 3 field-owned function applied to every field typed in the task ([V2.90] (2)) and the
input-words rule ([V2.91] as replaced by [V2.100])."""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence
from typing import Literal

import pytest

from steerai.errors import ErrorCode, SteerError
from steerai.loop2.claims import Checked, RuntimeId, SubgoalFacts, check_content
from steerai.loop2.decision import CLAIM_CLOSES, Claim
from steerai.loop2.task import GoalSpan
from steerai.world.elements import Element
from steerai.world.landmarks import Landmark
from steerai.world.model import Snapshot
from tests.loop2.world_fakes import DOC, FIELD, GOAL, PAGE, element, snapshot

TEXT = GoalSpan.of(GOAL, 20, 29)
"""`red shoes`."""
SHORT = GoalSpan.of("go ox", 3, 5)
BASELINE = snapshot(PAGE)
"""The task's first full observation ([V2.72] One)."""
RESULT = element(10, "Text", "Red Shoes", (9, 10), 1)
"""[V2.105] CR-06: named exactly as the param, after folding."""


UNRELATED_TYPING = frozenset({"kettle"})
"""What a test that types into a field but is not about typed words says Steer typed: words no
fixture's param holds, so the typed-words rules stay out of its way."""


def facts(
    *,
    params: Mapping[str, GoalSpan] | None = None,
    baseline: Snapshot = BASELINE,
    typed_fields: tuple[RuntimeId, ...] = (),
    revealed_roots: tuple[RuntimeId, ...] = (),
    controlled: tuple[RuntimeId, ...] = (),
    typed_words: frozenset[str] | Literal["unrelated"] | None = "unrelated",
    acted_words: frozenset[str] | None = frozenset(),
    submitted_words: frozenset[str] | None = frozenset(),
    generated_typed: bool = False,
) -> SubgoalFacts:
    """The echo-guard facts have no default in `SubgoalFacts` (CP-14); this helper supplies
    them: with a typed field and no words given, `UNRELATED_TYPING`. None is unread."""
    if typed_words == "unrelated":
        typed_words = UNRELATED_TYPING if typed_fields else frozenset()
    return SubgoalFacts(
        params={"text": TEXT} if params is None else params,
        commit="none",
        baseline=baseline,
        typed_fields=typed_fields,
        revealed_roots=revealed_roots,
        controlled=controlled,
        typed_words=typed_words,
        acted_words=acted_words,
        submitted_words=submitted_words,
        generated_typed=generated_typed,
    )


BASE = facts()


def claim(*ids: int, param: str | None = "text") -> Claim:
    return Claim(subgoal="s1", kind="content_present", evidence=list(ids), param=param)


def check(
    cited: Claim,
    extra: Sequence[Element],
    subgoal: SubgoalFacts | None = None,
    *,
    landmarks: Mapping[RuntimeId, Landmark | None] | None = None,
    landmarks_read: bool = True,
) -> Checked:
    """`landmarks` overrides the read map, in which every shown element has no landmark."""
    shown = [*PAGE, *extra]
    read = {e.runtime_id: None for e in shown} | dict(landmarks or {})
    return check_content(
        cited,
        snapshot(shown),
        subgoal or facts(),
        scope_document=DOC.runtime_id,
        landmarks=read if landmarks_read else None,
    )


def test_a_new_element_in_the_scope_holding_the_words_is_a_standard_proof() -> None:
    result = check(claim(RESULT.id), [RESULT])
    assert result.tokens == ()
    assert result.proof is not None
    assert (result.proof.tier, result.proof.preexisting) == ("standard", False)
    assert "in_delta" in result.proof.signals


def test_the_words_in_another_order_are_words_missing() -> None:
    """[V2.105] CR-06 changed this from a proof: the name must equal the param, folded."""
    reordered = element(11, "Text", "Shoes, red", (9, 11), 1)
    result = check(claim(reordered.id), [reordered])
    assert result.proof is None
    assert "words_missing" in result.tokens
    assert result.partial_match


def test_a_missing_word_is_words_missing() -> None:
    boots = element(11, "Text", "Red boots", (9, 11), 1)
    assert "words_missing" in check(claim(boots.id), [boots]).tokens


def test_words_split_over_two_names_are_words_missing() -> None:
    red = element(11, "Text", "Red", (9, 11), 1)
    shoes = element(12, "Text", "Shoes", (9, 12), 1)
    assert "words_missing" in check(claim(red.id, shoes.id), [red, shoes]).tokens


def test_a_word_inside_another_word_is_words_missing() -> None:
    joined = element(11, "Text", "Redshoes", (9, 11), 1)
    assert "words_missing" in check(claim(joined.id), [joined]).tokens


def test_a_claim_without_a_param_is_param_missing() -> None:
    assert "param_missing" in check(claim(RESULT.id, param=None), [RESULT]).tokens


def test_a_param_the_subgoal_lacks_is_param_missing() -> None:
    assert "param_missing" in check(claim(RESULT.id, param="other"), [RESULT]).tokens


def test_no_evidence_is_evidence_missing() -> None:
    assert "evidence_missing" in check(claim(), [RESULT]).tokens


def test_more_than_four_ids_is_too_much_evidence() -> None:
    many = [element(20 + i, "Text", "Red shoes", (9, 20 + i), 1) for i in range(5)]
    assert "too_much_evidence" in check(claim(*(e.id for e in many)), many).tokens


def test_an_id_not_in_the_snapshot_is_not_listed() -> None:
    assert "id_not_listed" in check(claim(99), [RESULT]).tokens


def test_a_tab_name_holding_the_words_is_outside_scope() -> None:
    tab = element(30, "TabItem", "Red shoes - results", (9, 30), None)
    assert "outside_scope" in check(claim(tab.id), [tab]).tokens


def test_the_address_bar_is_outside_scope() -> None:
    bar = element(31, "Edit", "red shoes", (9, 31), None)
    assert "outside_scope" in check(claim(bar.id), [bar]).tokens


def test_words_on_the_page_at_the_tasks_first_observation_never_close_on_that_alone() -> None:
    old = element(11, "Text", "Red shoes", (9, 11), 1)
    subgoal = facts(baseline=snapshot([*PAGE, old]))
    assert "not_in_delta" in check(claim(old.id), [old], subgoal).tokens


def test_content_present_closes_a_page_subgoal_as_navigated_does() -> None:
    """[V2.72], [V2.73]: the runner's baseline and its rebase are per subgoal and per closing
    kind, never per claim kind, so `content_present` shares `navigated`'s baseline and rebase
    exactly while both close a page subgoal."""
    assert CLAIM_CLOSES["content_present"] == CLAIM_CLOSES["navigated"] == "page"


CLOSED_ON = snapshot([*PAGE, RESULT])
"""The observation another page subgoal sharing the `red shoes` span closed on."""


def test_one_proof_does_not_close_two_page_subgoals_sharing_a_span() -> None:
    """`search red shoes` closed citing RESULT; `open the red shoes page` shares the span, so it
    was rebased to the observation of that close, and the same element proves nothing more."""
    rebased = facts(baseline=CLOSED_ON)
    result = check(claim(RESULT.id), [RESULT], rebased)
    assert result.proof is None
    assert "not_in_delta" in result.tokens


def test_after_a_rebase_newer_evidence_closes_the_second_subgoal() -> None:
    newer = element(12, "Heading", "Red shoes", (9, 12), 1)
    result = check(claim(newer.id), [RESULT, newer], facts(baseline=CLOSED_ON))
    assert result.proof is not None


def test_an_element_whose_name_changed_since_the_baseline_is_in_the_delta() -> None:
    before = element(11, "Text", "Loading", (9, 11), 1)
    after = element(11, "Text", "Red shoes", (9, 11), 1)
    subgoal = facts(baseline=snapshot([*PAGE, before]))
    assert check(claim(after.id), [after], subgoal).proof is not None


def test_a_replaced_top_document_gives_the_new_top_document_signal() -> None:
    page = element(40, "Document", "Results", (8, 40), None)
    line = element(41, "Text", "Red shoes", (8, 41), 40)
    result = check_content(
        claim(line.id), snapshot([page, line]), facts(), scope_document=page.runtime_id
    )
    assert result.proof is not None
    assert "new_top_document" in result.proof.signals


def test_an_element_inside_a_typed_fields_container_is_inside_field() -> None:
    """The field was typed into under another subgoal: the echo guards are task-wide."""
    group = element(50, "Group", "", (9, 50), 1)
    field = element(51, "Edit", "Search", (9, 51), 50)
    hint = element(52, "Text", "red shoes", (9, 52), 50)
    subgoal = facts(typed_fields=(field.runtime_id,))
    assert "inside_field" in check(claim(hint.id), [group, field, hint], subgoal).tokens


def test_a_field_steer_typed_never_counts_even_when_its_name_holds_the_words() -> None:
    typed = element(53, "Edit", "red shoes", (9, 53), 1)
    result = check(claim(typed.id), [typed], facts(typed_fields=(typed.runtime_id,)))
    assert result.proof is None
    assert "inside_field" in result.tokens


def test_a_single_token_under_three_characters_is_too_short() -> None:
    ox = element(11, "Text", "ox", (9, 11), 1)
    subgoal = facts(params={"short": SHORT})
    assert "too_short" in check(claim(ox.id, param="short"), [ox], subgoal).tokens


# ---- the element's own name only ([V2.88] L10) -----------------------------------------------

NAMED_GROUP = element(55, "Group", "Red shoes", (9, 55), 1)


def test_words_only_in_the_group_name_are_words_missing() -> None:
    inside = element(56, "Text", "In stock", (9, 56), 55)
    result = check(claim(inside.id), [NAMED_GROUP, inside])
    assert result.proof is None
    assert "words_missing" in result.tokens


def test_an_unnamed_element_in_a_named_group_is_words_missing() -> None:
    unnamed = element(57, "Text", "", (9, 57), 55)
    result = check(claim(unnamed.id), [NAMED_GROUP, unnamed])
    assert result.proof is None
    assert "words_missing" in result.tokens


# ---- every param on one observation, one element per param ([V2.39], [V2.40]) ----------------

PAIR_GOAL = "find red shoes and blue hats"
PAIR = facts(params={"text": GoalSpan.of(PAIR_GOAL, 5, 14), "hats": GoalSpan.of(PAIR_GOAL, 19, 28)})
SHOES = element(90, "Text", "Red shoes", (9, 90), 1)
HATS = element(91, "Text", "Blue hats", (9, 91), 1)
BOTH = element(92, "Text", "Red shoes and blue hats", (9, 92), 1)


def test_a_claim_holding_one_of_two_params_is_param_unproven() -> None:
    result = check(claim(SHOES.id), [SHOES, HATS], PAIR)
    assert result.proof is None
    assert "param_unproven" in result.tokens


def test_each_param_held_by_its_own_element_on_one_observation_is_a_proof() -> None:
    assert check(claim(SHOES.id, HATS.id), [SHOES, HATS], PAIR).proof is not None


def test_a_param_whose_element_is_gone_from_this_observation_is_unproven() -> None:
    result = check(claim(SHOES.id, HATS.id), [HATS], PAIR)
    assert result.proof is None
    assert "id_not_listed" in result.tokens


def test_one_element_holding_two_params_equals_neither() -> None:
    """[V2.105] CR-06 changed this from `evidence_reused`: a name holding both params' words
    equals neither param."""
    result = check(claim(BOTH.id), [BOTH], PAIR)
    assert result.proof is None
    assert {"words_missing", "param_unproven"} <= set(result.tokens)


def test_an_element_holding_both_params_and_one_equal_to_one_is_no_proof() -> None:
    """[V2.105] CR-06 changed this from a proof: `BOTH` equals no param."""
    result = check(claim(BOTH.id, HATS.id), [BOTH, HATS], PAIR)
    assert result.proof is None
    assert result.partial_match


# ---- the scope ([V2.73] (1)) -----------------------------------------------------------------

FRAME = element(95, "Document", "Reviews", (9, 95), 1)
"""A Document nested in the scope Document (an iframe)."""
OTHER_DOC = element(96, "Document", "Other", (7, 96), None)
"""A second top Document, holding nothing Steer acted on."""


def test_with_nothing_acted_the_scope_is_the_top_document() -> None:
    result = check_content(
        claim(RESULT.id), snapshot([*PAGE, RESULT]), facts(), scope_document=None
    )
    assert result.proof is not None


def test_with_nothing_acted_a_tab_name_is_outside_scope() -> None:
    tab = element(30, "TabItem", "Red shoes - results", (9, 30), None)
    after = snapshot([*PAGE, tab])
    assert (
        "outside_scope" in check_content(claim(tab.id), after, facts(), scope_document=None).tokens
    )


def test_with_nothing_acted_and_two_top_documents_there_is_no_scope() -> None:
    after = snapshot([*PAGE, RESULT, OTHER_DOC])
    result = check_content(claim(RESULT.id), after, facts(), scope_document=None)
    assert result.proof is None
    assert "no_scope" in result.tokens


def test_an_element_in_a_document_nested_in_the_scope_is_in_scope() -> None:
    review = element(97, "Text", "Red shoes", (9, 97), 95)
    assert check(claim(review.id), [FRAME, review]).proof is not None


def test_an_element_in_another_top_document_is_outside_scope() -> None:
    elsewhere = element(98, "Text", "Red shoes", (7, 98), 96)
    assert "outside_scope" in check(claim(elsewhere.id), [OTHER_DOC, elsewhere]).tokens


def test_a_rejected_claim_has_no_proof() -> None:
    result = check(claim(99), [RESULT])
    assert result.proof is None
    assert result.tokens != ()


# ---- field-owned lists and options ([V2.15] Q4, packet §3.2) --------------------------------

COMBO = element(60, "ComboBox", "Search", (9, 60), 1)
COMBO_FIELD = element(61, "Edit", "Search", (9, 61), 60)
COMBO_LIST = element(62, "List", "", (9, 62), 60)
COMBO_ITEM = element(63, "Text", "red shoes", (9, 63), 62)


def test_a_list_under_the_fields_combobox_ancestor_is_under_suggestions() -> None:
    subgoal = facts(typed_fields=(COMBO_FIELD.runtime_id,))
    shown = [COMBO, COMBO_FIELD, COMBO_LIST, COMBO_ITEM]
    tokens = check(claim(COMBO_ITEM.id), shown, subgoal).tokens
    assert "under_suggestions" in tokens
    assert "owned_by_combobox" in tokens


def test_a_list_named_by_controller_for_is_under_suggestions() -> None:
    popup = element(64, "List", "", (9, 64), 1)
    line = element(65, "Text", "red shoes", (9, 65), 64)
    subgoal = facts(typed_fields=(FIELD.runtime_id,), controlled=(popup.runtime_id,))
    tokens = check(claim(line.id), [popup, line], subgoal).tokens
    assert "under_suggestions" in tokens
    assert "owned_by_controller_for" in tokens
    assert "owned_by_parent" not in tokens, "the field's parent is the scope Document"


def test_a_field_owned_list_is_rejected_even_when_not_a_revealed_root() -> None:
    subgoal = facts(typed_fields=(COMBO_FIELD.runtime_id,), revealed_roots=())
    shown = [COMBO, COMBO_FIELD, COMBO_LIST, COMBO_ITEM]
    assert "under_suggestions" in check(claim(COMBO_ITEM.id), shown, subgoal).tokens


def test_an_element_under_a_menu_is_under_suggestions() -> None:
    menu = element(66, "Menu", "", (9, 66), 1)
    entry = element(67, "MenuItem", "red shoes", (9, 67), 66)
    assert "under_suggestions" in check(claim(entry.id), [menu, entry]).tokens


def test_an_element_under_a_tooltip_is_under_suggestions() -> None:
    tip = element(68, "ToolTip", "", (9, 68), 1)
    words = element(69, "Text", "red shoes", (9, 69), 68)
    assert "under_suggestions" in check(claim(words.id), [tip, words]).tokens


FORM = element(70, "Group", "Filters", (9, 70), 1)
INNER = element(71, "Group", "", (9, 71), 70)
FORM_FIELD = element(72, "Edit", "Search", (9, 72), 71)
FORM_LIST = element(73, "List", "", (9, 73), 70)


def test_a_list_that_only_shares_a_container_with_the_field_is_not_field_owned() -> None:
    """The list sits under the field's grandparent, not its parent container."""
    row = element(74, "ListItem", "Red shoes", (9, 74), 73)
    subgoal = facts(typed_fields=(FORM_FIELD.runtime_id,))
    result = check(claim(row.id), [FORM, INNER, FORM_FIELD, FORM_LIST, row], subgoal)
    assert result.proof is not None


OWNED = (
    "owned_by_combobox",
    "owned_by_controller_for",
    "owned_by_search_landmark",
    "owned_by_parent",
)


def fired(tokens: Sequence[str]) -> set[str]:
    return {t for t in tokens if t in OWNED}


SEARCH_AREA = element(110, "Group", "Search", (9, 110), 1)
SEARCH_INNER = element(111, "Group", "", (9, 111), 110)
SEARCH_INPUT = element(112, "Edit", "Search", (9, 112), 111)
SEARCH_HINTS = element(113, "List", "", (9, 113), 110)
SEARCH_HINT = element(114, "Text", "red shoes", (9, 114), 113)
IN_SEARCH = Landmark(kind="search", runtime_id=SEARCH_AREA.runtime_id)


def test_a_list_sharing_the_fields_search_landmark_is_field_owned() -> None:
    subgoal = facts(typed_fields=(SEARCH_INPUT.runtime_id,))
    shown = [SEARCH_AREA, SEARCH_INNER, SEARCH_INPUT, SEARCH_HINTS, SEARCH_HINT]
    marks = {e.runtime_id: IN_SEARCH for e in shown[1:]}
    tokens = check(claim(SEARCH_HINT.id), shown, subgoal, landmarks=marks).tokens
    assert "under_suggestions" in tokens
    assert fired(tokens) == {"owned_by_search_landmark"}


def test_a_list_under_the_fields_parent_container_is_field_owned() -> None:
    box = element(120, "Group", "", (9, 120), 1)
    typed = element(121, "Edit", "Search", (9, 121), 120)
    hints = element(122, "List", "", (9, 122), 120)
    hint = element(123, "Text", "red shoes", (9, 123), 122)
    subgoal = facts(typed_fields=(typed.runtime_id,))
    tokens = check(claim(hint.id), [box, typed, hints, hint], subgoal).tokens
    assert "under_suggestions" in tokens
    assert fired(tokens) == {"owned_by_parent"}


def test_a_result_under_the_scope_document_beside_the_field_is_not_field_owned() -> None:
    subgoal = facts(typed_fields=(FIELD.runtime_id,))
    result = check(claim(RESULT.id), [RESULT], subgoal)
    assert result.proof is not None
    assert fired(result.tokens) == set()


def test_a_result_under_the_main_landmark_beside_the_field_is_not_field_owned() -> None:
    main = element(130, "Group", "", (9, 130), 1)
    typed = element(131, "Edit", "Search", (9, 131), 130)
    found = element(132, "Text", "Red shoes", (9, 132), 130)
    in_main = Landmark(kind="main", runtime_id=main.runtime_id)
    marks = {typed.runtime_id: in_main, found.runtime_id: in_main}
    subgoal = facts(typed_fields=(typed.runtime_id,))
    result = check(claim(found.id), [main, typed, found], subgoal, landmarks=marks)
    assert result.proof is not None


def test_the_suggestion_sample_hits_controller_for_landmark_and_parent() -> None:
    group = element(140, "Group", "Search", (9, 140), 1)
    typed = element(141, "Edit", "Search", (9, 141), 140)
    hints = element(142, "List", "", (9, 142), 140)
    hint = element(143, "Text", "red shoes", (9, 143), 142)
    in_search = Landmark(kind="search", runtime_id=group.runtime_id)
    marks = {e.runtime_id: in_search for e in (typed, hints, hint)}
    subgoal = facts(typed_fields=(typed.runtime_id,), controlled=(hints.runtime_id,))
    tokens = check(claim(hint.id), [group, typed, hints, hint], subgoal, landmarks=marks).tokens
    assert "under_suggestions" in tokens
    assert [t for t in tokens if t in OWNED] == [
        "owned_by_controller_for",
        "owned_by_search_landmark",
        "owned_by_parent",
    ], "[V2.23] C: every rule that fires, in a stable order"


def test_the_results_under_the_document_sample_hits_no_rule() -> None:
    form = element(150, "Group", "Search", (9, 150), 1)
    typed = element(151, "Edit", "Search", (9, 151), 150)
    listing = element(152, "List", "Results", (9, 152), 1)
    found = element(153, "Text", "Red shoes", (9, 153), 152)
    in_search = Landmark(kind="search", runtime_id=form.runtime_id)
    marks: dict[RuntimeId, Landmark | None] = {
        typed.runtime_id: in_search,
        listing.runtime_id: None,
        found.runtime_id: None,
    }
    subgoal = facts(typed_fields=(typed.runtime_id,))
    result = check(claim(found.id), [form, typed, listing, found], subgoal, landmarks=marks)
    assert result.proof is not None
    assert fired(result.tokens) == set()


def test_a_missing_landmark_map_with_a_typed_field_fails_closed() -> None:
    subgoal = facts(typed_fields=(FIELD.runtime_id,))
    result = check(claim(RESULT.id), [RESULT], subgoal, landmarks_read=False)
    assert result.proof is None
    assert "landmarks_unread" in result.tokens
    assert fired(result.tokens) == set(), "not read is never owned"


def test_a_missing_landmark_map_without_a_typed_field_is_no_reject() -> None:
    result = check(claim(RESULT.id), [RESULT], facts(), landmarks_read=False)
    assert result.proof is not None
    assert "landmarks_unread" not in result.tokens


def test_an_unread_controller_for_never_fails_closed() -> None:
    subgoal = facts(typed_fields=(FIELD.runtime_id,), controlled=())
    result = check(claim(RESULT.id), [RESULT], subgoal)
    assert result.proof is not None
    assert "landmarks_unread" not in result.tokens


BOX = element(170, "Group", "", (9, 170), 1)
BOX_FIELD = element(171, "Edit", "Search", (9, 171), 170)
BOX_HINTS = element(172, "List", "", (9, 172), 170)
BOX_HINT = element(173, "Text", "red shoes", (9, 173), 172)
TWO_FIELDS = [COMBO, COMBO_FIELD, COMBO_LIST, COMBO_ITEM, BOX, BOX_FIELD, BOX_HINTS, BOX_HINT]


@pytest.mark.parametrize(
    ("cited", "rule"),
    [(COMBO_ITEM, "owned_by_combobox"), (BOX_HINT, "owned_by_parent")],
    ids=["first_field_rule_1", "second_field_rule_4"],
)
@pytest.mark.parametrize("order", [1, -1], ids=["typed_in_order", "typed_in_reverse"])
def test_every_field_typed_in_the_task_owns_its_lists(
    cited: Element, rule: str, order: int
) -> None:
    """Two fields were typed into, under two subgoals; neither is privileged, so a list each one
    owns is rejected whichever was typed last."""
    typed = (COMBO_FIELD.runtime_id, BOX_FIELD.runtime_id)[::order]
    tokens = check(claim(cited.id), TWO_FIELDS, facts(typed_fields=typed)).tokens
    assert "under_suggestions" in tokens
    assert rule in tokens


NO_RESULTS = element(180, "Text", "No results for red shoes", (9, 180), 1)
"""A page's answer to a search that found nothing: outside the field, a new element whose own
name holds every typed word."""


def test_a_no_results_line_echoing_the_typed_words_never_proves_content_present() -> None:
    """#511, closed by [V2.91] once this passes: every word of the param is a word Steer typed
    in the task, so `content_present` cannot prove it, whatever element holds them. Pending
    until 4b; any mark on it names #511 and [V2.91]."""
    subgoal = facts(
        typed_fields=(FIELD.runtime_id,),
        typed_words=frozenset({"red", "shoes"}),
    )
    result = check(claim(NO_RESULTS.id), [NO_RESULTS], subgoal)
    assert result.proof is None
    assert "input_echo" in result.tokens


def test_a_real_result_holding_only_typed_words_is_input_echo() -> None:
    """The accepted consequence: such a search closes by the page or address kind instead."""
    subgoal = facts(typed_fields=(FIELD.runtime_id,), typed_words=frozenset({"red", "shoes"}))
    result = check(claim(RESULT.id), [RESULT], subgoal)
    assert result.proof is None
    assert "input_echo" in result.tokens


def test_a_param_with_one_typed_word_is_never_proven() -> None:
    """[V2.100] (2), replacing [V2.91] points 1 and 2: provable only if NONE of the param's
    words matches an input word; an echo can hold the untyped word too."""
    subgoal = facts(typed_fields=(FIELD.runtime_id,), typed_words=frozenset({"red"}))
    result = check(claim(RESULT.id), [RESULT], subgoal)
    assert (result.proof, result.tokens) == (None, ("input_echo",))
    assert result.withheld == "typed_words"


def test_a_param_disjoint_from_every_input_word_is_still_proven() -> None:
    """[V2.100]: the rule errs only in the safe direction; disjoint content still closes."""
    subgoal = facts(
        typed_fields=(FIELD.runtime_id,),
        typed_words=frozenset({"kettle"}),
        acted_words=frozenset({"go", "search"}),
        submitted_words=frozenset({"kettle"}),
    )
    result = check(claim(RESULT.id), [RESULT], subgoal)
    assert result.proof is not None
    assert result.withheld is None


def test_the_option_rule_comes_before_the_field_owned_rules() -> None:
    box = element(160, "Group", "", (9, 160), 1)
    typed = element(161, "Edit", "Search", (9, 161), 160)
    option = Element(
        id=162,
        depth=2,
        role="ListItem",
        name="Red shoes",
        box=(0, 1620, 100, 1628),
        runtime_id=(9, 162),
        parent_id=160,
        caps=("selectable",),
    )
    subgoal = facts(typed_fields=(typed.runtime_id,))
    tokens = check(claim(option.id), [box, typed, option], subgoal).tokens
    assert tokens[0] == "option_evidence"


def test_a_selectable_list_item_is_option_evidence_for_typed_text() -> None:
    option = Element(
        id=75,
        depth=2,
        role="ListItem",
        name="Red shoes",
        box=(0, 750, 100, 758),
        runtime_id=(9, 75),
        parent_id=73,
        caps=("selectable",),
    )
    subgoal = facts(typed_fields=(FORM_FIELD.runtime_id,))
    shown = [FORM, INNER, FORM_FIELD, FORM_LIST, option]
    assert "option_evidence" in check(claim(option.id), shown, subgoal).tokens


def test_a_selected_list_item_is_option_evidence_for_typed_text() -> None:
    option = Element(
        id=76,
        depth=2,
        role="ListItem",
        name="Red shoes",
        box=(0, 760, 100, 768),
        runtime_id=(9, 76),
        parent_id=73,
        caps=("selected",),
    )
    subgoal = facts(typed_fields=(FORM_FIELD.runtime_id,))
    shown = [FORM, INNER, FORM_FIELD, FORM_LIST, option]
    assert "option_evidence" in check(claim(option.id), shown, subgoal).tokens


def test_a_list_option_is_never_evidence_even_for_words_steer_never_typed() -> None:
    """[V2.100] (3): a selectable option never proves content_present, whatever its words (a
    choice offered, not content shown); it replaces the typed-text option rule (CP-05)."""
    option = Element(
        id=77,
        depth=2,
        role="ListItem",
        name="Red shoes",
        box=(0, 770, 100, 778),
        runtime_id=(9, 77),
        parent_id=73,
        caps=("selectable",),
    )
    subgoal = facts(typed_fields=(FORM_FIELD.runtime_id,))
    shown = [FORM, INNER, FORM_FIELD, FORM_LIST, option]
    result = check(claim(option.id), shown, subgoal)
    assert result.proof is None
    assert "option_evidence" in result.tokens
    assert "option_evidence" in check(claim(option.id), shown).tokens, "nothing typed at all"


def test_a_revealed_list_that_is_not_field_owned_passes_with_under_revealed() -> None:
    panel = element(80, "Group", "Details", (9, 80), 1)
    words = element(81, "Text", "Red shoes", (9, 81), 80)
    subgoal = facts(revealed_roots=(panel.runtime_id,))
    result = check(claim(words.id), [panel, words], subgoal)
    assert result.proof is not None
    assert "under_revealed" in result.proof.signals


def test_evidence_outside_any_revealed_root_has_no_under_revealed() -> None:
    result = check(claim(RESULT.id), [RESULT])
    assert result.proof is not None
    assert "under_revealed" not in result.proof.signals


# ---- typed words and generated text: record-only facts ([V2.91], [V2.94] (2)) ------------------


def test_input_echo_comes_after_param_missing() -> None:
    """[V2.91]: it is decided for the subgoal's params, so a claim naming no param is refused
    first."""
    subgoal = facts(typed_words=frozenset({"red", "shoes"}))
    assert check(claim(RESULT.id, param=None), [RESULT], subgoal).tokens == ("param_missing",)


def test_input_echo_is_the_claims_one_result_with_no_other_token() -> None:
    """[V2.91]: its own claim result, never mixed with refusal tokens."""
    subgoal = facts(typed_words=frozenset({"red", "shoes"}))
    assert check(claim(99), [RESULT], subgoal).tokens == ("input_echo",)


def test_a_input_echo_param_records_that_it_would_have_been_proven() -> None:
    """[V2.91]: the record-only count of how often the rule held back a proof."""
    subgoal = facts(typed_fields=(FIELD.runtime_id,), typed_words=frozenset({"red", "shoes"}))
    result = check(claim(RESULT.id), [RESULT], subgoal)
    assert (result.proof, result.withheld) == (None, "typed_words")


def test_a_input_echo_param_that_would_not_have_been_proven_records_nothing() -> None:
    old = element(11, "Text", "Red shoes", (9, 11), 1)
    subgoal = facts(baseline=snapshot([*PAGE, old]), typed_words=frozenset({"red", "shoes"}))
    result = check(claim(old.id), [old], subgoal)
    assert result.tokens == ("input_echo",)
    assert result.withheld is None


def test_a_proof_or_another_rejection_records_nothing_withheld() -> None:
    assert check(claim(RESULT.id), [RESULT]).withheld is None
    assert check(claim(99), [RESULT]).withheld is None


def test_once_generated_text_was_typed_every_param_is_input_echo() -> None:
    """[V2.94] (2): the generated words are never kept, so the check fails closed on one
    boolean; a param holding a word Steer never typed is held back too."""
    subgoal = facts(typed_words=frozenset({"kettle"}), generated_typed=True)
    result = check(claim(RESULT.id), [RESULT], subgoal)
    assert result.proof is None
    assert result.tokens == ("input_echo",)
    assert result.withheld == "generated_text", "counted as the generated-text rule's block"


def test_generated_text_and_a_param_of_typed_words_counts_as_typed_words() -> None:
    """[V2.100] (2) held it back whatever the generated rule says, so the generated count, the tasks
    where that rule blocked a proof, does not take it."""
    subgoal = facts(typed_words=frozenset({"red", "shoes"}), generated_typed=True)
    assert check(claim(RESULT.id), [RESULT], subgoal).withheld == "typed_words"


@pytest.mark.parametrize(
    "missing", ["typed_fields", "typed_words", "acted_words", "submitted_words", "generated_typed"]
)
def test_the_echo_guard_facts_have_no_default(missing: str) -> None:
    """CP-14: a caller that forgets them never gets 'nothing was typed'; they are keyword-only
    and required."""
    given: dict[str, object] = {
        "typed_fields": (),
        "typed_words": frozenset(),
        "acted_words": frozenset(),
        "submitted_words": frozenset(),
        "generated_typed": False,
    }
    del given[missing]
    with pytest.raises(TypeError):
        SubgoalFacts({"text": TEXT}, "none", BASELINE, **given)  # type: ignore[arg-type]  # a required fact left out on purpose
    field = next(f for f in dataclasses.fields(SubgoalFacts) if f.name == missing)
    assert field.kw_only is True
    assert field.default is dataclasses.MISSING
    assert field.default_factory is dataclasses.MISSING


def test_unread_typed_words_fail_closed() -> None:
    """CP-14, re-review: unread is None, never inferred from an empty set. A field was typed but
    its words are not known, so any param could be words Steer typed."""
    subgoal = facts(typed_fields=(FIELD.runtime_id,), typed_words=None)
    result = check(claim(RESULT.id), [RESULT], subgoal)
    assert (result.proof, result.tokens) == (None, ("input_echo",))
    assert result.withheld == "typed_words_unread"


def test_two_typed_fields_with_one_fields_words_unknown_fail_closed() -> None:
    """Re-review: the words of one field are known and the other's are not; the caller passes
    None for the task (the words are task-wide), never the known half alone."""
    other = element(188, "Edit", "Colour", (9, 188), 1)
    subgoal = facts(typed_fields=(FIELD.runtime_id, other.runtime_id), typed_words=None)
    result = check(claim(RESULT.id), [other, RESULT], subgoal)
    assert (result.proof, result.withheld) == (None, "typed_words_unread")


def test_typed_fields_with_an_empty_known_word_set_are_not_inferred_unread() -> None:
    """Re-review: no inference from emptiness either way; an empty known set is 'typed nothing
    with words' (a field typed with an empty value) and the proof stands on the other rules."""
    subgoal = facts(typed_fields=(FIELD.runtime_id,), typed_words=frozenset())
    assert check(claim(RESULT.id), [RESULT], subgoal).proof is not None


def test_an_unread_submitted_value_fails_closed() -> None:
    """Re-review, CP-06: a value UIA failed to read at the submit is None, never 'nothing
    submitted'."""
    result = check(claim(RESULT.id), [RESULT], facts(submitted_words=None))
    assert (result.proof, result.tokens) == (None, ("input_echo",))
    assert result.withheld == "submitted_words_unread"


def test_one_param_of_two_holding_only_typed_words_holds_the_whole_subgoal_back() -> None:
    """[V2.39]: a page subgoal closes only when every param is proven, so one param that can
    never be proven by content_present keeps the claim from closing it."""
    subgoal = dataclasses.replace(PAIR, typed_words=frozenset({"blue", "hats"}))
    result = check(claim(SHOES.id, HATS.id), [SHOES, HATS], subgoal)
    assert (result.proof, result.tokens) == (None, ("input_echo",))


def test_a_proof_cites_its_evidence_and_has_no_action_id() -> None:
    result = check(claim(RESULT.id), [RESULT])
    assert result.proof is not None
    assert result.proof.action_id is None
    assert result.proof.claim == claim(RESULT.id)


def test_an_empty_param_is_too_short() -> None:
    """Packet §3.1 rule 10: the span has text."""
    blank = GoalSpan(text="...", start=0, end=3)
    subgoal = facts(params={"blank": blank})
    assert "too_short" in check(claim(RESULT.id, param="blank"), [RESULT], subgoal).tokens


# ---- review pins (#519: CP-01, CP-02, CP-19 to CP-33) ------------------------------------------


@pytest.mark.parametrize("nested", [False, True], ids=["top", "nested"])
def test_a_cited_document_is_never_evidence(nested: bool) -> None:
    """CP-01, §7.1: a Document's name is the page or tab title, a window fact, never evidence;
    rejected as `outside_scope` (outside the page's content, as the tab name is)."""
    if nested:
        frame = element(190, "Document", "Red shoes", (9, 190), 1)
        result = check(claim(frame.id), [frame])
    else:
        page = element(191, "Document", "Red shoes", (8, 191), None)
        result = check_content(
            claim(page.id), snapshot([page]), facts(), scope_document=page.runtime_id
        )
    assert result.proof is None
    assert "outside_scope" in result.tokens


def test_a_landmark_map_without_the_cited_element_fails_closed() -> None:
    """CP-02, [V2.13], [V2.23]: an element missing from the map was not observed."""
    shown = [*PAGE, RESULT]
    marks = {e.runtime_id: None for e in shown if e is not RESULT}
    result = check_content(
        claim(RESULT.id),
        snapshot(shown),
        facts(typed_fields=(FIELD.runtime_id,)),
        scope_document=DOC.runtime_id,
        landmarks=marks,
    )
    assert result.proof is None
    assert "landmarks_unread" in result.tokens


def test_a_landmark_map_without_the_typed_field_fails_closed() -> None:
    shown = [*PAGE, RESULT]
    marks = {e.runtime_id: None for e in shown if e is not FIELD}
    result = check_content(
        claim(RESULT.id),
        snapshot(shown),
        facts(typed_fields=(FIELD.runtime_id,)),
        scope_document=DOC.runtime_id,
        landmarks=marks,
    )
    assert result.proof is None
    assert "landmarks_unread" in result.tokens


def test_a_typed_field_gone_from_the_page_needs_no_landmark() -> None:
    """The field is not on `after` (the results replaced it): nothing of it can own anything."""
    shown = [DOC, RESULT]
    result = check_content(
        claim(RESULT.id),
        snapshot(shown),
        facts(typed_fields=(FIELD.runtime_id,)),
        scope_document=DOC.runtime_id,
        landmarks={e.runtime_id: None for e in shown},
    )
    assert result.proof is not None


@pytest.mark.parametrize("role", ["Hyperlink", "Button", "Heading", "Text"])
def test_no_results_for_the_typed_words_never_proves_in_any_role(role: str) -> None:
    """CP-21: #511's echo as a link, a button or a heading."""
    echo = element(182, role, "No results for red shoes", (9, 182), 1)
    subgoal = facts(typed_fields=(FIELD.runtime_id,), typed_words=frozenset({"red", "shoes"}))
    result = check(claim(echo.id), [echo], subgoal)
    assert (result.proof, result.tokens) == (None, ("input_echo",))


@pytest.mark.parametrize("role", ["ToolTip", "Menu"])
def test_a_cited_tooltip_or_menu_itself_is_under_suggestions(role: str) -> None:
    """CP-19, §7.1: the element itself, not only its ancestors."""
    owner = element(183, role, "Red shoes", (9, 183), 1)
    result = check(claim(owner.id), [owner])
    assert result.proof is None
    assert "under_suggestions" in result.tokens


def test_words_typed_into_two_fields_together_cover_the_param() -> None:
    """CP-22: the typed words are task-wide, whichever field took each."""
    other = element(184, "Edit", "Colour", (9, 184), 1)
    subgoal = facts(
        typed_fields=(FIELD.runtime_id, other.runtime_id), typed_words=frozenset({"red", "shoes"})
    )
    assert check(claim(RESULT.id), [other, RESULT], subgoal).tokens == ("input_echo",)


def _fullwidth(text: str) -> str:
    """ASCII letters as their fullwidth forms (U+FF21 on), which NFKC folds back."""
    return "".join(chr(ord(c) + 0xFEE0) if c.isalpha() else c for c in text)


def test_typed_words_are_folded_as_the_word_rule_reads_them() -> None:
    """CP-23: uppercase and fullwidth typed text is the same word."""
    subgoal = facts(
        typed_fields=(FIELD.runtime_id,), typed_words=frozenset({_fullwidth("RED"), "Shoes"})
    )
    assert check(claim(RESULT.id), [RESULT], subgoal).tokens == ("input_echo",)


def test_a_fullwidth_uppercase_echo_holds_the_words() -> None:
    """CP-23: the element's name is folded too, so the echo is caught by the word rule."""
    echo = element(185, "Text", _fullwidth("RED SHOES"), (9, 185), 1)
    assert check(claim(echo.id), [echo]).proof is not None
    subgoal = facts(typed_fields=(FIELD.runtime_id,), typed_words=frozenset({"red", "shoes"}))
    assert check(claim(echo.id), [echo], subgoal).tokens == ("input_echo",)


def test_an_element_under_the_typed_field_is_inside_field() -> None:
    """CP-28: a token chip inside the field."""
    chip = element(186, "Button", "Red shoes", (9, 186), FIELD.id)
    result = check(claim(chip.id), [chip], facts(typed_fields=(FIELD.runtime_id,)))
    assert result.proof is None
    assert "inside_field" in result.tokens


def test_only_a_content_present_claim_is_checked() -> None:
    """CP-30: another kind reaching this check is a caller's bug, never a proof."""
    wrong = Claim(subgoal="s1", kind="navigated", evidence=[RESULT.id], param="text")
    with pytest.raises(SteerError, match="not_content_present") as raised:
        check(wrong, [RESULT])
    assert raised.value.code is ErrorCode.VERIFY_FAILED


def test_exactly_four_ids_are_accepted() -> None:
    """CP-33: the bound is inclusive."""
    four = [element(200 + i, "Text", "Red shoes", (9, 200 + i), 1) for i in range(4)]
    assert check(claim(*(e.id for e in four)), four).proof is not None


def test_an_id_cited_twice_counts_once() -> None:
    """CP-33: a repeated id is one element, so it never proves two params."""
    assert check(claim(RESULT.id, RESULT.id), [RESULT]).proof is not None
    result = check(claim(SHOES.id, SHOES.id), [SHOES], PAIR)
    assert result.proof is None
    assert "param_unproven" in result.tokens


def test_a_live_preview_of_the_typed_words_never_proves_at_the_standard_tier() -> None:
    """CP-27: a preview that appeared while typing, before the submitting action, holds only
    the typed words: typed words only."""
    preview = element(187, "Text", "red shoes", (9, 187), 1)
    subgoal = facts(typed_fields=(FIELD.runtime_id,), typed_words=frozenset({"red", "shoes"}))
    result = check(claim(preview.id), [preview], subgoal)
    assert (result.proof, result.tokens) == (None, ("input_echo",))


# ---- [V2.100]: no word of the param is an input word (#520, CP-03 to CP-06) -------------------


def test_a_related_search_link_holding_the_typed_words_never_proves() -> None:
    """CP-03: typed 'running shoes'; the page links a related search holding them and 'red'."""
    link = element(210, "Hyperlink", "Red running shoes", (9, 210), 1)
    span = GoalSpan.of("find red running shoes", 5, 22)
    subgoal = facts(
        params={"text": span},
        typed_fields=(FIELD.runtime_id,),
        typed_words=frozenset({"running", "shoes"}),
    )
    result = check(claim(link.id), [link], subgoal)
    assert (result.proof, result.withheld) == (None, "typed_words")


def test_a_portalled_suggestion_list_with_no_owner_never_proves() -> None:
    """CP-04: typed 'red'; the suggestions render under the Document, outside every ownership
    rule, completing the query."""
    portal = element(211, "List", "", (9, 211), 1)
    hint = element(212, "Text", "red shoes", (9, 212), 211)
    subgoal = facts(typed_fields=(FIELD.runtime_id,), typed_words=frozenset({"red"}))
    result = check(claim(hint.id), [portal, hint], subgoal)
    assert (result.proof, result.withheld) == (None, "typed_words")


def test_a_typed_prefix_blocks_the_word_it_begins() -> None:
    """[V2.100] (2): Steer types 'run', a suggestion shows 'running shoes'."""
    span = GoalSpan.of("find running shoes", 5, 18)
    shown = element(213, "Text", "Running shoes", (9, 213), 1)
    subgoal = facts(
        params={"text": span}, typed_fields=(FIELD.runtime_id,), typed_words=frozenset({"run"})
    )
    result = check(claim(shown.id), [shown], subgoal)
    assert (result.proof, result.withheld) == (None, "typed_words")


def test_a_param_word_that_is_a_prefix_of_an_input_word_is_blocked_too() -> None:
    """[V2.100] (2): either word a prefix of the other."""
    subgoal = facts(acted_words=frozenset({"reddish"}))
    result = check(claim(RESULT.id), [RESULT], subgoal)
    assert (result.proof, result.withheld) == (None, "acted_words")


def test_a_selectable_option_completing_the_typed_query_never_proves() -> None:
    """CP-05: typed 'red'; a selectable option completes it to 'red shoes'. The option is
    refused by [V2.100] (3) whatever was typed."""
    option = Element(id=214, depth=1, role="ListItem", name="red shoes", box=(0, 2140, 100, 2148),
                     runtime_id=(9, 214), parent_id=1, caps=("selectable",))  # fmt: skip
    result = check(claim(option.id), [option], facts(typed_fields=(FIELD.runtime_id,)))
    assert result.proof is None
    assert "option_evidence" in result.tokens


def test_a_facet_echo_set_by_a_click_never_proves() -> None:
    """CP-06: nothing typed; a click on the 'Red' facet makes the page echo it beside the
    category. The acted element's name is an input word ([V2.100] (1))."""
    facet = element(215, "Text", "Red shoes", (9, 215), 1)
    result = check(claim(facet.id), [facet], facts(acted_words=frozenset({"red"})))
    assert (result.proof, result.withheld) == (None, "acted_words")


def test_an_echo_that_elaborates_the_param_is_never_proven() -> None:
    """[V2.105] CR-06: 'No X', 'Results for X' and every elaboration fail the equality, with
    no word list; the claim is counted as a partial match."""
    for name, words in (("No deals", "deals"), ("Results for red shoes", "red shoes")):
        goal = f"find {words}"
        span = GoalSpan.of(goal, 5, len(goal))
        shown = element(216, "Text", name, (9, 216), 1)
        result = check(claim(shown.id), [shown], facts(params={"text": span}))
        assert (result.proof, result.partial_match) == (None, True), name
        assert "words_missing" in result.tokens


# ---- [V2.105] CR-07: newness by role and folded name, as a multiset --------------------------


def test_a_re_rendered_element_named_as_on_the_baseline_is_not_new() -> None:
    """Same role and folded name as a baseline element, a new RuntimeId: not new."""
    was = element(217, "Text", "Red shoes", (9, 217), 1)
    again = element(218, "Text", "red  SHOES", (9, 218), 1)
    result = check(claim(again.id), [again], facts(baseline=snapshot([*PAGE, was])))
    assert result.proof is None
    assert "not_in_delta" in result.tokens


def test_a_second_copy_of_a_name_that_was_there_once_is_new() -> None:
    was = element(217, "Text", "Red shoes", (9, 217), 1)
    copy = element(219, "Text", "Red shoes", (9, 219), 1)
    result = check(claim(copy.id), [was, copy], facts(baseline=snapshot([*PAGE, was])))
    assert result.proof is not None


def test_a_prefilled_query_submitted_by_steer_never_proves() -> None:
    """[V2.100] (1): the field already held 'red shoes' and Steer only pressed Enter; the value
    at the moment it was submitted is input, read in memory only."""
    result = check(claim(RESULT.id), [RESULT], facts(submitted_words=frozenset({"red", "shoes"})))
    assert (result.proof, result.withheld) == (None, "submitted_words")


# ---- [V2.101] (3): the option rule and the checker never raising on page data ----------------


def _row(eid: int, role: str, caps: tuple[str, ...]) -> Element:
    box = (0, 10 * eid, 100, 10 * eid + 8)
    return Element(id=eid, depth=1, role=role, name="Red shoes", box=box,
                   runtime_id=(9, eid), parent_id=1, caps=caps)  # fmt: skip


def test_a_plain_list_row_without_selection_support_stays_provable() -> None:
    """[V2.101] (3): 'selectable' is role ListItem AND the element supports selection."""
    result = check(claim(220), [_row(220, "ListItem", ())])
    assert result.proof is not None
    assert result.selectable_cited == frozenset()


@pytest.mark.parametrize("caps", [("selectable",), ("selected",), ("selectable", "selected")])
def test_a_list_row_supporting_selection_is_option_evidence(caps: tuple[str, ...]) -> None:
    result = check(claim(221), [_row(221, "ListItem", caps)])
    assert result.proof is None
    assert "option_evidence" in result.tokens


def test_a_list_row_whose_caps_were_not_read_fails_closed_as_an_option() -> None:
    """Unread is never 'no selection support' (fail closed)."""
    row = _row(222, "ListItem", ())
    after = dataclasses.replace(snapshot([*PAGE, row]), caps_read=False)
    result = check_content(claim(row.id), after, facts(), scope_document=DOC.runtime_id)
    assert result.proof is None
    assert "option_evidence" in result.tokens


@pytest.mark.parametrize("role", ["DataItem", "TreeItem", "TabItem"])
def test_another_selection_capable_role_stays_provable_and_is_recorded(role: str) -> None:
    """[V2.101] (3): ListItem only; the other selection-capable roles cited in proofs are
    recorded so the rule can be revisited from the count."""
    result = check(claim(223), [_row(223, role, ("selectable",))])
    assert result.proof is not None
    assert result.selectable_cited == frozenset({role})


def _shown(*elements: Element) -> Checked:
    return check_content(
        claim(*(e.id for e in elements if e.name == "Red shoes")),
        snapshot([*PAGE, *elements]),
        facts(typed_fields=(FIELD.runtime_id,)),
        scope_document=DOC.runtime_id,
        landmarks={e.runtime_id: None for e in [*PAGE, *elements]},
    )


@pytest.mark.parametrize(
    "case",
    ["parent_cycle", "missing_parent", "self_parent", "duplicate_runtime_id", "empty_runtime_id"],
)
def test_malformed_page_structure_is_a_token_never_a_raise(case: str) -> None:
    """[V2.101]: anything a page can cause comes back as not proven with a token, or a proof
    the rules allow; never an exception."""
    shapes: dict[str, list[Element]] = {
        "parent_cycle": [
            element(230, "Group", "", (9, 230), 231),
            element(231, "Group", "", (9, 231), 230),
            element(232, "Text", "Red shoes", (9, 232), 231),
        ],
        "missing_parent": [element(233, "Text", "Red shoes", (9, 233), 999)],
        "self_parent": [element(234, "Text", "Red shoes", (9, 234), 234)],
        "duplicate_runtime_id": [
            element(235, "Text", "Red shoes", (9, 235), 1),
            element(236, "Text", "Other", (9, 235), 1),
        ],
        "empty_runtime_id": [element(237, "Text", "Red shoes", (), 1)],
    }
    result = _shown(*shapes[case])
    assert (result.proof is None) == bool(result.tokens)


def test_a_toast_named_document_cited_is_a_token_never_a_raise() -> None:
    toast = element(238, "Document", "Red shoes", (9, 238), None)
    result = check(claim(toast.id), [toast])
    assert result.proof is None
    assert result.tokens


def test_a_scope_document_gone_from_the_page_is_a_token_never_a_raise() -> None:
    result = check_content(claim(RESULT.id), snapshot([RESULT]), facts(), scope_document=(9, 404))
    assert result.proof is None
    assert "outside_scope" in result.tokens


def test_unread_acted_words_fail_closed() -> None:
    """#525 review CR-02: an option a key may have accepted was never read, so the acted words
    are unknown (None) and nothing is proven."""
    result = check(claim(RESULT.id), [RESULT], facts(acted_words=None))
    assert (result.proof, result.tokens, result.withheld) == (None, ("input_echo",),
                                                               "acted_words_unread")  # fmt: skip
