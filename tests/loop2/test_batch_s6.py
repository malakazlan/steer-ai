"""The step 6 batch rule as ruled after PR #599's review (design step 6 §9, [V2.224]): one table,
first match wins. Without a quiet token it is exactly the existing rule; with one
(`frame_changed`, `title_only`, `dismissed`) the batch continues only onto the acted element,
before an R0 or R1 action, on the class rule, with a quiet frame and owned removals. Steps 3 to
5 keep `batch_continues` (R10, `test_invariants_batch.py`)."""

from __future__ import annotations

import itertools
import random
from collections.abc import Sequence

import pytest

from steerai.loop2.batch import (
    CONTINUING_TOKENS,
    OWN_CLASSES,
    QUIET_TOKENS,
    batch_continues,
    batch_continues_s6,
)
from steerai.loop2.frame_noise import FrameChange, frame_change, removals_owned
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


def _go(
    effect: EffectReport,
    *,
    verified_type: bool = True,
    same_target: bool = True,
    frame: FrameChange = "none",
    owned: bool = True,
    next_risk: Risk = "R1",
    next_on_acted: bool = True,
) -> bool:
    return batch_continues_s6(
        effect,
        verified_type=verified_type,
        same_target=same_target,
        frame=frame,
        removals_owned=owned,
        next_risk=next_risk,
        next_on_acted=next_on_acted,
    )


TYPED_ONE = report("own_value", tokens=["frame_changed", "moved"])
"""§3.2's worked example: a verified type whose only other effect is a tab-name change."""


def test_the_worked_example_continues() -> None:
    assert _go(TYPED_ONE, frame="names_only", next_risk="R1") is True


def test_the_quiet_tokens_are_the_three_the_design_names() -> None:
    assert frozenset({"frame_changed", "title_only", "dismissed"}) == QUIET_TOKENS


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


def test_no_quiet_token_equals_the_existing_rule() -> None:
    """Row 3: with no quiet token the answer is exactly `batch_continues`, whatever the frame,
    the risk, the ownership or the next target say (key presses and native apps batch at step
    6 as at step 5)."""
    for classes, tokens, unread in itertools.product(_GRID_CLASSES, _GRID_TOKENS, _GRID_UNREAD):
        effect = report(*classes, tokens=list(tokens), unread=list(unread))
        for verified, same in itertools.product((True, False), repeat=2):
            existing = batch_continues(effect, verified_type=verified, same_target=same)
            for frame, owned, risk, on_acted in itertools.product(
                FRAMES, (True, False), RISKS, (True, False)
            ):
                got = _go(
                    effect,
                    verified_type=verified,
                    same_target=same,
                    frame=frame,
                    owned=owned,
                    next_risk=risk,
                    next_on_acted=on_acted,
                )
                assert got is existing, (classes, tokens, unread, verified, same, frame, risk)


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


@pytest.mark.parametrize("token", sorted(QUIET_TOKENS))
def test_a_quiet_token_continues_only_onto_the_acted_element(token: Token) -> None:
    """[V2.224] (5): a quiet change elsewhere may have recycled another target's row."""
    effect = report("own_value", tokens=[token])
    assert _go(effect, next_on_acted=True) is True
    assert _go(effect, next_on_acted=False) is False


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
    owned = removals_owned(before.snapshot, after.snapshot, FIELD)
    for target, expected in ((CHECK, False), (FIELD, True)):
        on_acted = target.runtime_id == rid
        decided = _go(effect, frame=frame, owned=owned, next_on_acted=on_acted)
        assert decided is expected, target.name


# ---- row 6: the class rule (R15b) --------------------------------------------------------------


@pytest.mark.parametrize("tokens", [["title_only"], ["frame_changed"], ["dismissed"]])
def test_empty_classes_continue_only_after_a_verified_type(tokens: Sequence[Token]) -> None:
    """[V2.221]: a report whose only effects are quiet tokens has an EMPTY class set; it
    continues only after a verified type, never after a plain click."""
    effect = report(tokens=tokens)
    assert effect.classes == frozenset()
    assert _go(effect, verified_type=True) is True
    assert _go(effect, verified_type=False) is False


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


# ---- row 9 (R15) -------------------------------------------------------------------------------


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

PageCase = tuple[str, Observed, Observed, Element, bool, bool]

PAGE_CASES: list[PageCase] = [
    (
        "a list under the acted ComboBox",
        _obs(PAGE),
        _obs(_drop(COLLAPSED, OPTIONS, OPTION)),
        COMBO,
        False,
        True,
    ),
    (
        "a list an earlier expand revealed beside the target",
        _obs([*PAGE, POPUP, ENTRY]),
        _obs(COLLAPSED),
        COMBO,
        False,
        False,
    ),
    (
        "an inline warning beside the field removed on typing",
        _obs(PAGE, value=EMPTY),
        _obs(_drop(PAGE, WARN), value=TYPED),
        FIELD,
        True,
        False,
    ),
    (
        "a staged swap: removed now",
        _obs(PAGE, value=EMPTY),
        _obs(_drop(PAGE, PANEL, HIT), value=TYPED),
        FIELD,
        True,
        False,
    ),
    (
        "a staged swap: inserted later",
        _obs(_drop(PAGE, PANEL, HIT), value=TYPED),
        _obs([*_drop(PAGE, PANEL, HIT), LATER, LATER_HIT], value=TYPED),
        FIELD,
        True,
        False,
    ),
]


@pytest.mark.parametrize("case", PAGE_CASES, ids=[c[0] for c in PAGE_CASES])
def test_dismissed_continues_only_for_owned_removals(case: PageCase) -> None:
    """R15 on page-shaped snapshots, through the real observer: the frame, the ownership and
    the rule are each computed, never given."""
    _name, before, after, acted, verified, expected = case
    rid = acted.runtime_id
    effect = observe(before, after, acted=rid)
    frame = frame_change(before, after, rid, effect)
    owned = removals_owned(before.snapshot, after.snapshot, acted)
    assert frame == "none", "every change here is inside the Document"
    decided = _go(effect, verified_type=verified, frame=frame, owned=owned, next_risk="R1")
    assert decided is expected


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
        verified, same, owned, on_acted = (rng.random() < 0.5 for _ in range(4))
        frame, risk = rng.choice(FRAMES), rng.choice(RISKS)
        got = _go(
            effect,
            verified_type=verified,
            same_target=same,
            frame=frame,
            owned=owned,
            next_risk=risk,
            next_on_acted=on_acted,
        )
        if not same or effect.unread:
            assert got is False
        elif not effect.tokens & QUIET_TOKENS:
            assert got is batch_continues(effect, verified_type=verified, same_target=same)
        elif got:
            classes = effect.classes
            assert risk in ("R0", "R1")
            assert on_acted
            assert (bool(classes) and classes <= OWN_CLASSES) or (
                classes in (frozenset(), frozenset({"none"})) and verified
            )
            assert effect.tokens <= CONTINUING_TOKENS | QUIET_TOKENS
            assert frame in ("none", "names_only")
            assert "dismissed" not in effect.tokens or owned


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
