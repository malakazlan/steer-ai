"""The step 6 batch rule (design step 6 §3.2, [V2.219] (4), [V2.221]): the quiet tokens
`frame_changed`, `title_only` and `dismissed` continue a batch only when every condition holds;
any other case ends it. Steps 3 to 5 keep `batch_continues` (R10, `test_invariants_batch.py`)."""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from steerai.loop2.batch import QUIET_TOKENS, batch_continues_s6
from steerai.loop2.frame_noise import FrameChange, frame_change, removals_owned
from steerai.orchestrator.contracts import Risk
from steerai.world.effects import EffectClass, EffectReport, Observed, Token, Unread, observe
from steerai.world.elements import Element
from tests.loop2.test_frame_noise import (
    COMBO,
    EMPTY,
    FIELD,
    HIT,
    OPTION,
    OPTIONS,
    PAGE,
    PANEL,
    TYPED,
    WARN,
    _drop,
    _el,
    _obs,
    _set,
)
from tests.loop2.world_fakes import report


def _go(
    effect: EffectReport,
    *,
    verified_type: bool = True,
    same_target: bool = True,
    frame: FrameChange = "none",
    owned: bool = True,
    next_risk: Risk = "R1",
) -> bool:
    return batch_continues_s6(
        effect,
        verified_type=verified_type,
        same_target=same_target,
        frame=frame,
        removals_owned=owned,
        next_risk=next_risk,
    )


TYPED_ONE = report("own_value", tokens=["frame_changed", "moved"])
"""§3.2's worked example: a verified type whose only other effect is a tab-name change."""


def test_the_worked_example_continues() -> None:
    assert _go(TYPED_ONE, frame="names_only", next_risk="R1") is True


def test_the_quiet_tokens_are_the_three_the_design_names() -> None:
    assert frozenset({"frame_changed", "title_only", "dismissed"}) == QUIET_TOKENS


# ---- R12 ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("frame", "expected"),
    [("none", True), ("names_only", True), ("other", False), ("unread", False)],
)
def test_tokens_continue_only_with_frame_none_or_names_only(
    frame: FrameChange, expected: bool
) -> None:
    assert _go(TYPED_ONE, frame=frame) is expected


def test_moved_alone_with_an_unread_frame_ends_the_batch() -> None:
    """Clarification for 6.3: stricter than step 5's rule, never looser."""
    assert _go(report("own_value", tokens=["moved"]), frame="unread") is False


# ---- R13 (pure) --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("risk", "expected"), [("R0", True), ("R1", True), ("R2", False), ("R3", False)]
)
def test_no_quiet_continuation_before_r2_or_r3(risk: Risk, expected: bool) -> None:
    assert _go(TYPED_ONE, frame="names_only", next_risk=risk) is expected


# ---- R14 ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("unread", ["url", "windows", "caps"])
def test_an_unread_fact_still_ends_the_batch_at_step_6(unread: Unread) -> None:
    effect = report("own_value", tokens=["frame_changed"], unread=[unread])
    assert _go(effect, frame="names_only") is False


# ---- R15b and the classes ----------------------------------------------------------------------


@pytest.mark.parametrize("tokens", [["title_only"], ["frame_changed"], ["dismissed"], []])
def test_empty_classes_continue_only_after_a_verified_type(tokens: Sequence[Token]) -> None:
    """[V2.221]: a report whose only effects are quiet tokens has an EMPTY class set; it
    continues only after a verified type, never after a plain click."""
    effect = report(tokens=tokens)
    assert effect.classes == frozenset()
    assert _go(effect, verified_type=True) is True
    assert _go(effect, verified_type=False) is False


def test_none_continues_only_after_a_verified_type() -> None:
    assert _go(report("none"), verified_type=True) is True
    assert _go(report("none"), verified_type=False) is False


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


@pytest.mark.parametrize(
    "token",
    ["rerendered", "windows_changed", "unknown:unstable", "unknown:window_changed"],
)
def test_a_token_neither_continuing_nor_quiet_ends_the_batch(token: Token) -> None:
    assert _go(report("own_value", tokens=[token])) is False


def test_scrolled_still_continues() -> None:
    assert _go(report("own_value", tokens=["scrolled", "frame_changed"]), frame="names_only")


def test_a_target_that_no_longer_resolves_the_same_ends_the_batch() -> None:
    assert _go(TYPED_ONE, frame="names_only", same_target=False) is False


# ---- R15 ---------------------------------------------------------------------------------------


def test_dismissed_continues_only_with_owned_removals_pure() -> None:
    effect = report("own_state", tokens=["dismissed"])
    assert _go(effect, owned=True) is True
    assert _go(effect, owned=False) is False
    assert _go(report("own_state", tokens=["frame_changed"]), owned=False, frame="names_only")


POPUP = _el(20, "List", "Folders", 10)
ENTRY = _el(21, "ListItem", "Archive", 20)
COLLAPSED = _set(PAGE, COMBO, caps=("collapsed",))
LATER = _el(22, "Group", "Results", 10)
LATER_HIT = _el(23, "ListItem", "Second result", 22)

PageCase = tuple[str, Observed, Observed, Element, frozenset[tuple[int, ...]], bool, bool]

PAGE_CASES: list[PageCase] = [
    (
        "under the acted element",
        _obs(PAGE),
        _obs(_drop(COLLAPSED, OPTIONS, OPTION)),
        COMBO,
        frozenset(),
        False,
        True,
    ),
    (
        "under an earlier reveal of the same target",
        _obs([*PAGE, POPUP, ENTRY]),
        _obs(COLLAPSED),
        COMBO,
        frozenset({POPUP.runtime_id, ENTRY.runtime_id}),
        False,
        True,
    ),
    (
        "an inline warning beside the field removed on typing",
        _obs(PAGE, value=EMPTY),
        _obs(_drop(PAGE, WARN), value=TYPED),
        FIELD,
        frozenset(),
        True,
        False,
    ),
    (
        "a staged swap: removed now",
        _obs(PAGE, value=EMPTY),
        _obs(_drop(PAGE, PANEL, HIT), value=TYPED),
        FIELD,
        frozenset(),
        True,
        False,
    ),
    (
        "a staged swap: inserted later",
        _obs(_drop(PAGE, PANEL, HIT), value=TYPED),
        _obs([*_drop(PAGE, PANEL, HIT), LATER, LATER_HIT], value=TYPED),
        FIELD,
        frozenset(),
        True,
        False,
    ),
]


@pytest.mark.parametrize("case", PAGE_CASES, ids=[c[0] for c in PAGE_CASES])
def test_dismissed_continues_only_for_owned_removals(case: PageCase) -> None:
    """R15 on page-shaped snapshots, through the real observer: the frame, the ownership and
    the rule are each computed, never given."""
    _name, before, after, acted, revealed, verified, expected = case
    rid = acted.runtime_id
    effect = observe(before, after, acted=rid)
    frame = frame_change(before, after, rid, effect)
    owned = removals_owned(before, after, rid, revealed)
    assert frame == "none", "every change here is inside the Document"
    decided = _go(effect, verified_type=verified, frame=frame, owned=owned, next_risk="R1")
    assert decided is expected
