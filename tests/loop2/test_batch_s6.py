"""The step 6 batch rule as ruled after PR #599's review (design step 6 §9, [V2.224]; rows 6 and
9 as ruled by [V2.233]): one table, first match wins. Without a quiet token it is exactly the
existing rule; with one (`frame_changed`, `title_only`, `dismissed`) the batch continues only
onto the acted element, before an R0 or R1 action, on the class rule (a quiet class set only
after a verified `type`), with a quiet frame, and never with `dismissed`. Steps 3 to 5 keep
`batch_continues` (R10, `test_invariants_batch.py`)."""

from __future__ import annotations

import itertools
import random
from collections.abc import Sequence
from typing import get_args

import pytest

from steerai.loop2.batch import (
    CONTINUING_TOKENS,
    OWN_CLASSES,
    QUIET_TOKENS,
    batch_continues,
    batch_continues_s6,
    batch_row_s6,
)
from steerai.loop2.decision import Verb
from steerai.loop2.frame_noise import FrameChange, frame_change
from steerai.orchestrator.contracts import Risk
from steerai.world.effects import EffectClass, EffectReport, Observed, Token, Unread, observe
from steerai.world.elements import Element
from tests.loop2.test_frame_noise import (
    BACK,
    BAR,
    COMBO,
    EMPTY,
    FIELD,
    HIT,
    OPTION,
    OPTIONS,
    PAGE,
    PANEL,
    TAB,
    TYPED,
    WARN,
    _drop,
    _el,
    _obs,
    _set,
)
from tests.loop2.world_fakes import report

FRAMES: tuple[FrameChange, ...] = ("none", "names_only", "other", "unread")
RISKS: tuple[Risk, ...] = ("R0", "R1", "R2", "R3")
VERBS: tuple[Verb, ...] = get_args(Verb)
NOT_TYPE: tuple[Verb, ...] = tuple(v for v in VERBS if v != "type")
CONTINUABLE: tuple[Token, ...] = ("frame_changed", "title_only")


def _go(
    effect: EffectReport,
    *,
    verified_type: bool = True,
    same_target: bool = True,
    frame: FrameChange = "none",
    next_risk: Risk = "R1",
    next_on_acted: bool = True,
    acted_verb: Verb = "type",
) -> bool:
    return batch_continues_s6(
        effect,
        verified_type=verified_type,
        same_target=same_target,
        frame=frame,
        next_risk=next_risk,
        next_on_acted=next_on_acted,
        acted_verb=acted_verb,
    )


def _row(
    effect: EffectReport,
    *,
    verified_type: bool = True,
    same_target: bool = True,
    frame: FrameChange = "none",
    next_risk: Risk = "R1",
    next_on_acted: bool = True,
    acted_verb: Verb = "type",
) -> tuple[int, bool]:
    return batch_row_s6(
        effect,
        verified_type=verified_type,
        same_target=same_target,
        frame=frame,
        next_risk=next_risk,
        next_on_acted=next_on_acted,
        acted_verb=acted_verb,
    )


TYPED_ONE = report("own_value", tokens=["frame_changed", "moved"])
"""§3.2's worked example: a verified type whose only other effect is a tab-name change."""


def test_the_worked_example_continues() -> None:
    assert _go(TYPED_ONE, frame="names_only", next_risk="R1", acted_verb="type") is True
    assert _row(TYPED_ONE, frame="names_only", next_risk="R1", acted_verb="type") == (10, True)


def test_the_quiet_tokens_are_the_three_the_design_names() -> None:
    assert frozenset({"frame_changed", "title_only", "dismissed"}) == QUIET_TOKENS


@pytest.mark.parametrize("verb", VERBS)
@pytest.mark.parametrize(
    "classes", [(), ("none",), ("own_value",), ("own_state", "focus"), ("content_changed",)]
)
def test_dismissed_is_quiet_so_it_never_returns_row_3(
    classes: tuple[EffectClass, ...], verb: Verb
) -> None:
    """[V2.233]: `dismissed` stays in `QUIET_TOKENS` so that it reaches row 9, never the
    existing rule at row 3 (which would end it too, but under the wrong row)."""
    assert "dismissed" in QUIET_TOKENS
    for verified in (True, False):
        row, result = _row(report(*classes, tokens=["dismissed"]), verified_type=verified)
        assert row != 3
        assert result is False


# ---- rows 1 and 2 ------------------------------------------------------------------------------


def test_a_target_that_no_longer_resolves_the_same_ends_the_batch() -> None:
    assert _go(TYPED_ONE, frame="names_only", same_target=False) is False


@pytest.mark.parametrize("unread", ["url", "windows", "caps"])
def test_an_unread_fact_still_ends_the_batch_at_step_6(unread: Unread) -> None:
    effect = report("own_value", tokens=["frame_changed"], unread=[unread])
    assert _go(effect, frame="names_only") is False


# ---- row 3 -------------------------------------------------------------------------------------

_GRID_CLASSES: tuple[frozenset[EffectClass], ...] = (
    frozenset(),
    frozenset({"none"}),
    frozenset({"own_state"}),
    frozenset({"own_value", "focus"}),
    frozenset({"own_value", "content_changed"}),
    frozenset({"revealed"}),
    frozenset({"navigated"}),
    frozenset({"unknown"}),
)
_GRID_TOKENS: tuple[frozenset[Token], ...] = (
    frozenset(),
    frozenset({"moved"}),
    frozenset({"moved", "scrolled"}),
    frozenset({"rerendered"}),
    frozenset({"windows_changed", "moved"}),
    frozenset({"unknown:unstable"}),
)
_GRID_UNREAD: tuple[frozenset[Unread], ...] = (frozenset(), frozenset({"url"}))
_GRID_VERBS: tuple[Verb, ...] = ("type", "choose", "click")


def test_no_quiet_token_equals_the_existing_rule() -> None:
    """Row 3: with no quiet token the answer is exactly `batch_continues`, whatever the frame,
    the risk, the verb or the next target say (key presses and native apps batch at step
    6 as at step 5)."""
    for classes, tokens, unread in itertools.product(_GRID_CLASSES, _GRID_TOKENS, _GRID_UNREAD):
        effect = report(*classes, tokens=list(tokens), unread=list(unread))
        for verified, same in itertools.product((True, False), repeat=2):
            existing = batch_continues(effect, verified_type=verified, same_target=same)
            for frame, risk, on_acted, verb in itertools.product(
                FRAMES, RISKS, (True, False), _GRID_VERBS
            ):
                got = _go(
                    effect,
                    verified_type=verified,
                    same_target=same,
                    frame=frame,
                    next_risk=risk,
                    next_on_acted=on_acted,
                    acted_verb=verb,
                )
                assert got is existing, (classes, tokens, unread, verified, same, frame, verb)


def test_moved_alone_ignores_the_frame_as_step_5_does() -> None:
    """[V2.224] supersedes the earlier "stricter with an unread frame" note."""
    assert _go(report("own_value", tokens=["moved"]), frame="unread", next_risk="R3") is True


# ---- row 4 (R13, pure) -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("risk", "expected"), [("R0", True), ("R1", True), ("R2", False), ("R3", False)]
)
@pytest.mark.parametrize(
    ("effect", "frame"),
    [
        (TYPED_ONE, "names_only"),
        (report("own_value", tokens=["title_only"]), "none"),
    ],
    ids=["frame_changed-names_only", "title_only-none"],
)
def test_no_quiet_continuation_before_r2_or_r3(
    effect: EffectReport, frame: FrameChange, risk: Risk, expected: bool
) -> None:
    assert _go(effect, frame=frame, next_risk=risk) is expected


# ---- row 5 -------------------------------------------------------------------------------------


@pytest.mark.parametrize("token", CONTINUABLE)
def test_a_quiet_token_continues_only_onto_the_acted_element(token: Token) -> None:
    """[V2.224] (5): a quiet change elsewhere may have recycled another target's row."""
    effect = report("own_value", tokens=[token])
    assert _go(effect, verified_type=False, acted_verb="choose", next_on_acted=True) is True
    assert _go(effect, verified_type=False, acted_verb="choose", next_on_acted=False) is False


LIST_OUT = _el(60, "List", "Pinned", 2)
ROW_OUT = _el(61, "ListItem", "Project A", 60)
CHECK = _el(62, "CheckBox", "Done", 61)


def test_a_recycled_row_outside_ends_the_batch_onto_its_checkbox() -> None:
    """The hunter's case: outside the Document a ListItem is renamed while its child CheckBox
    keeps its identity; the frame is only names, but the next target is the CheckBox, not the
    acted field, so the batch ends."""
    rows = [*PAGE, LIST_OUT, ROW_OUT, CHECK]
    before = _obs(rows, value=EMPTY)
    after = _obs(_set(rows, ROW_OUT, name="Project B"), value=TYPED)
    rid = FIELD.runtime_id
    effect = observe(before, after, acted=rid)
    assert effect.classes == frozenset({"own_value"})
    assert effect.tokens == frozenset({"frame_changed"})
    frame = frame_change(before, after, rid, effect)
    assert frame == "names_only"
    for target, expected in ((CHECK, False), (FIELD, True)):
        on_acted = target.runtime_id == rid
        decided = _go(effect, frame=frame, next_on_acted=on_acted)
        assert decided is expected, target.name


# ---- row 6: the class rule (R15b) --------------------------------------------------------------


@pytest.mark.parametrize("tokens", [["title_only"], ["frame_changed"]])
def test_empty_classes_continue_only_after_a_verified_type(tokens: Sequence[Token]) -> None:
    """[V2.221]: a report whose only effects are quiet tokens has an EMPTY class set; it
    continues only after a verified type, never after a plain click."""
    effect = report(tokens=tokens)
    assert effect.classes == frozenset()
    assert _go(effect, verified_type=True) is True
    assert _go(effect, verified_type=False) is False


def test_empty_classes_with_dismissed_never_continue() -> None:
    """After a verified type row 9 ends it ([V2.233]); after a pick, which has no read-back,
    row 6 does."""
    effect = report(tokens=["dismissed"])
    assert _row(effect, verified_type=True, acted_verb="type") == (9, False)
    assert _row(effect, verified_type=False, acted_verb="choose") == (6, False)


@pytest.mark.parametrize("verb", NOT_TYPE)
@pytest.mark.parametrize("classes", [(), ("none",)])
@pytest.mark.parametrize("token", sorted(QUIET_TOKENS))
def test_verified_type_counts_only_after_a_type(
    verb: Verb, classes: tuple[EffectClass, ...], token: Token
) -> None:
    """[V2.233] (2), hunt B6-03: `verified_type` True with any verb but `type`, an empty or
    `{none}` class set and a quiet token: the class rule fails at row 6."""
    effect = report(*classes, tokens=[token])
    assert _row(effect, verified_type=True, acted_verb=verb, frame="names_only") == (6, False)


@pytest.mark.parametrize("classes", [(), ("none",)])
@pytest.mark.parametrize("token", CONTINUABLE)
def test_a_verified_type_passes_row_6_on_a_quiet_class_set(
    classes: tuple[EffectClass, ...], token: Token
) -> None:
    effect = report(*classes, tokens=[token])
    assert _row(effect, verified_type=True, acted_verb="type", frame="names_only") == (10, True)


def test_a_verb_outside_the_vocabulary_fails_row_6_closed() -> None:
    """Not refused: like an unknown `frame` or `next_risk`, a verb outside the vocabulary is
    simply not `type`, so a quiet class set ends at row 6."""
    effect = report(tokens=["title_only"])
    unknown = "drag"
    got = _row(effect, verified_type=True, acted_verb=unknown)  # type: ignore[arg-type]  # a value outside the Literal on purpose
    assert got == (6, False)


def test_none_with_a_quiet_token_continues_only_after_a_verified_type() -> None:
    effect = report("none", tokens=["title_only"])
    assert _go(effect, verified_type=True) is True
    assert _go(effect, verified_type=False) is False


def test_a_plain_click_whose_only_effect_is_a_title_change_ends_the_batch() -> None:
    """The observer's own report (effects.py:233): `title_only`, no class, frame `none`."""
    before, after = _obs(PAGE), _obs(PAGE, title="Mail (3)")
    effect = observe(before, after, acted=FIELD.runtime_id)
    assert effect.classes == frozenset()
    assert effect.tokens == frozenset({"title_only"})
    frame = frame_change(before, after, FIELD.runtime_id, effect)
    assert frame == "none"
    assert _go(effect, verified_type=False, frame=frame) is False
    assert _go(effect, verified_type=True, frame=frame) is True


@pytest.mark.parametrize(
    "classes", [("own_state",), ("own_value",), ("focus",), ("own_value", "focus")]
)
def test_own_classes_continue_without_a_verified_type(classes: tuple[EffectClass, ...]) -> None:
    effect = report(*classes, tokens=["frame_changed"])
    assert _go(effect, verified_type=False, frame="names_only") is True


@pytest.mark.parametrize(
    "classes",
    [
        ("content_changed",),
        ("revealed",),
        ("navigated",),
        ("url_changed_in_place",),
        ("dialog_opened",),
        ("unknown",),
        ("own_value", "content_changed"),
        ("none", "own_value"),
    ],
)
def test_classes_beyond_the_acted_element_end_the_batch(classes: tuple[EffectClass, ...]) -> None:
    assert _go(report(*classes, tokens=["frame_changed"]), frame="names_only") is False


# ---- row 7 -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "token",
    ["rerendered", "windows_changed", "unknown:unstable", "unknown:window_changed"],
)
def test_a_token_neither_continuing_nor_quiet_ends_the_batch(token: Token) -> None:
    assert _go(report("own_value", tokens=[token, "frame_changed"]), frame="names_only") is False


def test_scrolled_still_continues() -> None:
    assert _go(report("own_value", tokens=["scrolled", "frame_changed"]), frame="names_only")


# ---- row 8 (R12) -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("frame", "expected"),
    [("none", True), ("names_only", True), ("other", False), ("unread", False)],
)
def test_tokens_continue_only_with_frame_none_or_names_only(
    frame: FrameChange, expected: bool
) -> None:
    assert _go(TYPED_ONE, frame=frame) is expected


# ---- row 9 (R15, as ruled by [V2.233]) -------------------------------------------------------


@pytest.mark.parametrize("verb", VERBS)
def test_dismissed_ends_the_batch_after_every_verb(verb: Verb) -> None:
    """[V2.233] (1): no exception for a pick; a pick fires change handlers whose effect is late."""
    effect = report("own_value", tokens=["dismissed"])
    for verified in (True, False):
        assert _row(effect, verified_type=verified, acted_verb=verb) == (9, False)


def test_autocomplete_after_a_verified_type_with_dismissed_ends() -> None:
    """[V2.231]'s hole: typing removes the field's own suggestion list (frame none, the class is
    the field's own value, the type verified) while a different list arrives later."""
    effect = report("own_value", tokens=["dismissed"])
    assert _go(effect, verified_type=True, acted_verb="type") is False
    assert _row(effect, verified_type=True, acted_verb="type") == (9, False)


def test_b6_01_own_value_and_dismissed_after_choose_ends_at_row_9() -> None:
    """Hunt B6-01: a choose on an editable ComboBox writes text and the page re-suggests later."""
    effect = report("own_value", tokens=["dismissed"])
    assert _row(effect, verified_type=False, acted_verb="choose") == (9, False)


def test_b6_04_focus_and_dismissed_after_choose_ends_at_row_9() -> None:
    """Hunt B6-04: a missed pick whose only class is focus, the list closed on blur."""
    effect = report("focus", tokens=["dismissed"])
    assert _row(effect, verified_type=False, acted_verb="choose") == (9, False)


def test_dismissed_with_other_quiet_tokens_still_ends_at_row_9() -> None:
    effect = report("own_value", tokens=["dismissed", "frame_changed", "title_only", "moved"])
    assert _row(effect, frame="names_only") == (9, False)


POPUP = _el(20, "List", "Folders", 10)
ENTRY = _el(21, "ListItem", "Archive", 20)
COLLAPSED = _set(PAGE, COMBO, caps=("collapsed",))
LATER = _el(22, "Group", "Results", 10)
LATER_HIT = _el(23, "ListItem", "Second result", 22)
BOX = _el(24, "ComboBox", "Search", 10)
BOX_EDIT = _el(25, "Edit", "Search", 24)
BOX_LIST = _el(26, "List", "Suggestions", 24)
BOX_ITEM = _el(27, "ListItem", "First suggestion", 26)

PageCase = tuple[str, Observed, Observed, Element, bool, Verb]

PAGE_CASES: list[PageCase] = [
    (
        "a list under the acted ComboBox",
        _obs(PAGE),
        _obs(_drop(COLLAPSED, OPTIONS, OPTION)),
        COMBO,
        False,
        "choose",
    ),
    (
        "a list an earlier expand revealed beside the target",
        _obs([*PAGE, POPUP, ENTRY]),
        _obs(COLLAPSED),
        COMBO,
        False,
        "choose",
    ),
    (
        "an inline warning beside the field removed on typing",
        _obs(PAGE, value=EMPTY),
        _obs(_drop(PAGE, WARN), value=TYPED),
        FIELD,
        True,
        "type",
    ),
    (
        "a staged swap: removed now",
        _obs(PAGE, value=EMPTY),
        _obs(_drop(PAGE, PANEL, HIT), value=TYPED),
        FIELD,
        True,
        "type",
    ),
    (
        "a staged swap: inserted later",
        _obs(_drop(PAGE, PANEL, HIT), value=TYPED),
        _obs([*_drop(PAGE, PANEL, HIT), LATER, LATER_HIT], value=TYPED),
        FIELD,
        True,
        "type",
    ),
    (
        "an owned staged swap under a combo box: typing removes its options",
        _obs([*PAGE, BOX, BOX_EDIT, BOX_LIST, BOX_ITEM], value=EMPTY),
        _obs([*PAGE, BOX, BOX_EDIT], value=TYPED),
        BOX_EDIT,
        True,
        "type",
    ),
]


@pytest.mark.parametrize("case", PAGE_CASES, ids=[c[0] for c in PAGE_CASES])
def test_page_shaped_removals_end_the_batch(case: PageCase) -> None:
    """R15 on page-shaped snapshots, through the real observer: the frame and the rule are each
    computed, never given. A removal inside the scope ends the batch whoever owned it."""
    _name, before, after, acted, verified, verb = case
    rid = acted.runtime_id
    effect = observe(before, after, acted=rid)
    frame = frame_change(before, after, rid, effect)
    assert frame == "none", "every change here is inside the Document"
    decided = _go(effect, verified_type=verified, frame=frame, next_risk="R1", acted_verb=verb)
    assert decided is False


def test_the_owned_staged_swap_ends_at_row_9() -> None:
    """P3's seventh page through the real observer: typing into an Edit under a ComboBox removes
    the ComboBox's own options (frame none, a verified type); row 9 ends the batch."""
    before = _obs([*PAGE, BOX, BOX_EDIT, BOX_LIST, BOX_ITEM], value=EMPTY)
    after = _obs([*PAGE, BOX, BOX_EDIT], value=TYPED)
    rid = BOX_EDIT.runtime_id
    effect = observe(before, after, acted=rid)
    assert "dismissed" in effect.tokens
    frame = frame_change(before, after, rid, effect)
    assert frame == "none"
    assert _row(effect, verified_type=True, frame=frame, acted_verb="type") == (9, False)


# ---- the deciding row ([V2.233] (3)) -----------------------------------------------------------

PASSING = report("own_value", tokens=["frame_changed"])
"""Every row passes under `_PASS`, so each test below breaks one."""
_PASS: dict[str, object] = {"verified_type": False, "acted_verb": "choose", "frame": "names_only"}


def _pick_row(effect: EffectReport = PASSING, **changes: object) -> tuple[int, bool]:
    return _row(effect, **{**_PASS, **changes})  # type: ignore[arg-type]  # test kwargs are _row's own


def test_row_1_names_a_target_that_no_longer_resolves() -> None:
    assert _pick_row(same_target=False) == (1, False)


def test_row_2_names_an_unread_fact() -> None:
    assert _pick_row(report("own_value", tokens=["frame_changed"], unread=["url"])) == (2, False)


def test_row_3_names_a_report_without_a_quiet_token() -> None:
    assert _pick_row(report("own_value", tokens=["moved"])) == (3, True)
    assert _pick_row(report("content_changed")) == (3, False)


def test_row_4_names_a_next_action_above_r1() -> None:
    assert _pick_row(next_risk="R2") == (4, False)


def test_row_5_names_a_next_target_other_than_the_acted_element() -> None:
    assert _pick_row(next_on_acted=False) == (5, False)


def test_row_6_names_a_failed_class_rule() -> None:
    assert _pick_row(report("content_changed", tokens=["frame_changed"])) == (6, False)
    assert _pick_row(report(tokens=["frame_changed"]), verified_type=True) == (6, False)


def test_row_7_names_a_token_neither_continuing_nor_quiet() -> None:
    assert _pick_row(report("own_value", tokens=["frame_changed", "rerendered"])) == (7, False)


def test_row_8_names_a_frame_beyond_names() -> None:
    assert _pick_row(frame="other") == (8, False)


def test_row_9_names_a_dismissed() -> None:
    assert _pick_row(report("own_value", tokens=["dismissed"])) == (9, False)


def test_dismissed_with_a_failed_class_rule_decides_at_row_6() -> None:
    """The order around row 9 is an output the probe records: a row-6 failure decides first."""
    assert _pick_row(report("content_changed", tokens=["dismissed"])) == (6, False)


def test_dismissed_with_a_token_neither_continuing_nor_quiet_decides_at_row_7() -> None:
    effect = report("own_value", tokens=["dismissed", "rerendered"])
    assert _pick_row(effect) == (7, False)


def test_dismissed_with_a_frame_beyond_names_decides_at_row_8() -> None:
    effect = report("own_value", tokens=["dismissed", "title_only"])
    assert _pick_row(effect, frame="other") == (8, False)
    assert _pick_row(effect, frame="unread") == (8, False)


def test_dismissed_alone_decides_at_row_9() -> None:
    assert _pick_row(report("own_value", tokens=["dismissed"]), frame="none") == (9, False)


def test_row_10_names_a_continuation() -> None:
    assert _pick_row() == (10, True)


# ---- seeded property check ---------------------------------------------------------------------

SEED = 599
REPORTS = 20_000
EDITS = 2_000
_CLASSES: tuple[EffectClass, ...] = ("none", "own_state", "own_value", "focus", "content_changed")
_TOKENS: tuple[Token, ...] = (
    "moved",
    "scrolled",
    "frame_changed",
    "title_only",
    "dismissed",
    "rerendered",
)
_UNREAD: tuple[Unread, ...] = ("url", "caps")


def _some[T](rng: random.Random, pool: Sequence[T]) -> list[T]:
    return [x for x in pool if rng.random() < 0.3]


def test_the_table_holds_on_seeded_random_reports() -> None:
    """Every implication of §9's table on random inputs (seeded, bounded)."""
    rng = random.Random(SEED)  # noqa: S311 - a deterministic test seed, not a secret
    for _ in range(REPORTS):
        effect = report(
            *_some(rng, _CLASSES), tokens=_some(rng, _TOKENS), unread=_some(rng, _UNREAD)
        )
        verified, same, on_acted = (rng.random() < 0.5 for _ in range(3))
        frame, risk, verb = rng.choice(FRAMES), rng.choice(RISKS), rng.choice(VERBS)
        got = _go(
            effect,
            verified_type=verified,
            same_target=same,
            frame=frame,
            next_risk=risk,
            next_on_acted=on_acted,
            acted_verb=verb,
        )
        row, result = _row(
            effect,
            verified_type=verified,
            same_target=same,
            frame=frame,
            next_risk=risk,
            next_on_acted=on_acted,
            acted_verb=verb,
        )
        assert result is got
        assert 1 <= row <= 10
        assert (row == 10) is (got and bool(effect.tokens & QUIET_TOKENS))
        if row != 3:
            assert got is (row == 10)
        if "dismissed" in effect.tokens:
            assert row <= 9
            assert row != 3
            assert got is False
        if not same or effect.unread:
            assert got is False
        elif not effect.tokens & QUIET_TOKENS:
            assert row == 3
            assert got is batch_continues(effect, verified_type=verified, same_target=same)
        elif got:
            classes = effect.classes
            assert risk in ("R0", "R1")
            assert on_acted
            assert (bool(classes) and classes <= OWN_CLASSES) or (
                classes in (frozenset(), frozenset({"none"})) and verified and verb == "type"
            )
            assert effect.tokens <= CONTINUING_TOKENS | QUIET_TOKENS
            assert frame in ("none", "names_only")
            assert "dismissed" not in effect.tokens


def test_r11_holds_on_seeded_random_page_edits() -> None:
    """R11 through the real observer on random edits of the page (seeded, bounded)."""
    rng = random.Random(SEED)  # noqa: S311 - a deterministic test seed, not a secret
    movable = [TAB, BACK, BAR, WARN, HIT, PANEL, OPTION]
    for _ in range(EDITS):
        after = list(PAGE)
        for element in rng.sample(movable, rng.randint(1, 3)):
            edit = rng.choice(("name", "enabled", "box", "parent", "drop"))
            if edit == "drop":
                after = _drop(after, element)
            elif edit == "name":
                after = _set(after, element, name=element.name + " 2")
            elif edit == "enabled":
                after = _set(after, element, enabled=not element.enabled)
            elif edit == "box":
                after = _set(after, element, box=(1, 2, 3, 4))
            else:
                after = _set(after, element, parent_id=rng.choice((1, 10, 2)))
        before_obs, after_obs = _obs(PAGE), _obs(after)
        acted = rng.choice((FIELD, COMBO, BACK)).runtime_id
        effect = observe(before_obs, after_obs, acted=acted)
        frame = frame_change(before_obs, after_obs, acted, effect)
        if frame != "unread":
            assert (frame == "none") == ("frame_changed" not in effect.tokens), after
