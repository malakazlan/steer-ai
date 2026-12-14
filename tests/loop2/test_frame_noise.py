"""Step 6 frame noise (design step 6 §3.2, [V2.219] (4), [V2.221]): `frame_change` reads what
changed outside the scope Document with the observer's own comparisons, and `removals_owned`
says whether every removed element belonged to the acted element or to what an earlier action
on it revealed. Every report here comes from the real observer on page-shaped snapshots."""

from __future__ import annotations

import ast
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import pytest

from steerai.loop2.frame_noise import FrameChange, frame_change, removals_owned
from steerai.world.effects import Observed, ValueFact, observe
from steerai.world.elements import Element
from steerai.world.model import Snapshot

URL = "https://mail.test/"


def _el(
    eid: int,
    role: str,
    name: str,
    parent: int | None,
    *,
    rid: tuple[int, ...] | None = None,
    enabled: bool = True,
    offscreen: bool = False,
    caps: tuple[str, ...] = (),
) -> Element:
    return Element(
        id=eid,
        depth=0 if parent is None else 1,
        role=role,
        name=name,
        box=(0, 10 * eid, 100, 10 * eid + 8),
        offscreen=offscreen,
        enabled=enabled,
        runtime_id=(9, eid) if rid is None else rid,
        parent_id=parent,
        caps=caps,
    )


WIN = _el(1, "Window", "Mail", None)
BAR = _el(2, "ToolBar", "Tabs", 1)
TAB = _el(3, "TabItem", "Inbox", 2)
BACK = _el(4, "Button", "Back", 1)
DOC = _el(10, "Document", "Mail", 1)
ROW = _el(11, "Group", "To row", 10)
FIELD = _el(12, "Edit", "To", 11)
WARN = _el(13, "Text", "Required field", 11)
COMBO = _el(14, "ComboBox", "Folder", 10, caps=("expanded",))
OPTIONS = _el(15, "List", "Folders", 14)
OPTION = _el(16, "ListItem", "Archive", 15)
PANEL = _el(17, "Group", "Results", 10)
HIT = _el(18, "ListItem", "First result", 17)
PAGE = [WIN, BAR, TAB, BACK, DOC, ROW, FIELD, WARN, COMBO, OPTIONS, OPTION, PANEL, HIT]

EMPTY = ValueFact(filled=False, digest="empty")
TYPED = ValueFact(filled=True, digest="typed")


def _obs(
    elements: Sequence[Element],
    *,
    title: str = "Mail",
    caps_read: bool = True,
    stable: bool = True,
    value: ValueFact | None = None,
) -> Observed:
    snapshot = Snapshot(
        id="s",
        hwnd=0x10,
        process="app.exe",
        title=title,
        taken_at=0.0,
        elements=list(elements),
        node_count=len(elements),
        stable=stable,
        caps_read=caps_read,
    )
    return Observed(snapshot=snapshot, url=URL, windows=(16,), acted_value=value)


def _set(elements: Sequence[Element], target: Element, **changes: object) -> list[Element]:
    return [replace(e, **changes) if e.id == target.id else e for e in elements]  # type: ignore[arg-type]  # test kwargs are Element fields


def _drop(elements: Sequence[Element], *gone: Element) -> list[Element]:
    ids = {e.id for e in gone}
    return [e for e in elements if e.id not in ids]


def _frame(before: Observed, after: Observed, acted: tuple[int, ...] | None) -> FrameChange:
    return frame_change(before, after, acted, observe(before, after, acted=acted))


Case = tuple[str, Observed, Observed, tuple[int, ...] | None, FrameChange]

BUBBLE = _el(5, "Pane", "Download complete", 1)
SUGGEST = _el(6, "List", "Suggestions", 2)
LOOSE = _el(7, "Text", "3 new", 1, rid=())
SWAP_A = _el(30, "Button", "More", 2, enabled=False)
SWAP_B = _el(31, "MenuItem", "More", 2)
SWAP_C = _el(32, "Button", "More", 2)
"""Outside, A keeps its RuntimeId but turns into a MenuItem; both role changes pair as
re-renders (effects.py:468-488), so A is neither kept by role nor appeared: never frame."""

CASES: list[Case] = [
    ("no change", _obs(PAGE), _obs(PAGE), FIELD.runtime_id, "none"),
    (
        "tab renamed",
        _obs(PAGE),
        _obs(_set(PAGE, TAB, name="Inbox - Memory usage 512 MB")),
        FIELD.runtime_id,
        "names_only",
    ),
    (
        "tab renamed and Back enabled",
        _obs(_set(PAGE, BACK, enabled=False)),
        _obs(_set(_set(PAGE, TAB, name="Inbox (3)"), BACK, enabled=True)),
        FIELD.runtime_id,
        "other",
    ),
    ("list under the toolbar", _obs(PAGE), _obs([*PAGE, SUGGEST]), FIELD.runtime_id, "other"),
    ("bubble gone", _obs([*PAGE, BUBBLE]), _obs(PAGE), FIELD.runtime_id, "other"),
    ("anonymous outside", _obs(PAGE), _obs([*PAGE, LOOSE]), FIELD.runtime_id, "other"),
    (
        "caps outside, read",
        _obs(PAGE),
        _obs(_set(PAGE, BACK, caps=("invoke",))),
        FIELD.runtime_id,
        "other",
    ),
    (
        "caps outside, unread",
        _obs(PAGE, caps_read=False),
        _obs(_set(PAGE, BACK, caps=("invoke",)), caps_read=False),
        FIELD.runtime_id,
        "none",
    ),
    (
        "offscreen outside",
        _obs(PAGE),
        _obs(_set(PAGE, BACK, offscreen=True)),
        FIELD.runtime_id,
        "other",
    ),
    (
        "box outside",
        _obs(PAGE),
        _obs(_set(PAGE, TAB, box=(5, 5, 50, 20))),
        FIELD.runtime_id,
        "none",
    ),
    (
        "name and box outside",
        _obs(PAGE),
        _obs(_set(PAGE, TAB, name="Inbox (3)", box=(5, 5, 50, 20))),
        FIELD.runtime_id,
        "names_only",
    ),
    (
        "role changed outside",
        _obs(PAGE),
        _obs(_set(PAGE, BACK, role="MenuItem")),
        FIELD.runtime_id,
        "other",
    ),
    (
        "inside only",
        _obs(PAGE),
        _obs(_set(PAGE, HIT, name="Other result")),
        FIELD.runtime_id,
        "none",
    ),
    ("title only", _obs(PAGE), _obs(PAGE, title="Mail (3)"), FIELD.runtime_id, "none"),
    (
        "acted element outside its scope after",
        _obs(PAGE),
        _obs(_set(PAGE, FIELD, parent_id=1, name="To: someone")),
        FIELD.runtime_id,
        "none",
    ),
    (
        "a role change paired as a re-render outside",
        _obs([*PAGE, SWAP_A, SWAP_B]),
        _obs([*PAGE, replace(SWAP_A, role="MenuItem", enabled=True), SWAP_C]),
        FIELD.runtime_id,
        "none",
    ),
    ("unstable after", _obs(PAGE), _obs(PAGE, stable=False), FIELD.runtime_id, "unread"),
    (
        "navigated",
        _obs(PAGE),
        _obs(_set(PAGE, DOC, runtime_id=(9, 99), name="Sent")),
        FIELD.runtime_id,
        "unread",
    ),
    ("no target", _obs(PAGE), _obs(_set(PAGE, TAB, name="Inbox (3)")), None, "unread"),
    (
        "no Document above the target",
        _obs(PAGE),
        _obs(_set(PAGE, TAB, name="Inbox (3)")),
        BACK.runtime_id,
        "unread",
    ),
]


@pytest.mark.parametrize(
    ("before", "after", "acted", "expected"),
    [c[1:] for c in CASES],
    ids=[c[0] for c in CASES],
)
def test_frame_change_rows(
    before: Observed, after: Observed, acted: tuple[int, ...] | None, expected: FrameChange
) -> None:
    assert _frame(before, after, acted) == expected


@pytest.mark.parametrize(
    ("before", "after", "acted"), [c[1:4] for c in CASES], ids=[c[0] for c in CASES]
)
def test_frame_none_iff_no_frame_changed_when_not_unread(
    before: Observed, after: Observed, acted: tuple[int, ...] | None
) -> None:
    """R11: whenever the result is not `unread`, it is `none` exactly when the observer's report
    carries no `frame_changed`."""
    report = observe(before, after, acted=acted)
    frame = frame_change(before, after, acted, report)
    if frame != "unread":
        assert (frame == "none") == ("frame_changed" not in report.tokens)


def test_the_acted_element_outside_its_scope_is_not_frame() -> None:
    """The observer skips the acted element in its frame test (effects.py:334-340); so does
    `frame_change`, or R11 would break when the acted element left its scope Document."""
    before, after = _obs(PAGE), _obs(_set(PAGE, FIELD, parent_id=1, name="To: someone"))
    report = observe(before, after, acted=FIELD.runtime_id)
    assert "frame_changed" not in report.tokens
    assert frame_change(before, after, FIELD.runtime_id, report) == "none"


def test_unknown_and_navigated_reports_are_unread_whatever_the_snapshots() -> None:
    """The class rows come first: an `unknown` or `navigated` report is `unread` even when the
    snapshots alone would read as `none`."""
    page = _obs(PAGE)
    for cls in ("unknown", "navigated"):
        report = replace(observe(page, page, acted=FIELD.runtime_id), classes=frozenset({cls}))
        assert frame_change(page, page, FIELD.runtime_id, report) == "unread"


def test_caps_are_compared_only_when_the_report_read_them() -> None:
    """`caps_read` follows `report.unread`, as the observer's does (effects.py:227)."""
    before, after = _obs(PAGE), _obs(_set(PAGE, BACK, caps=("invoke",)))
    report = observe(before, after, acted=FIELD.runtime_id)
    assert frame_change(before, after, FIELD.runtime_id, report) == "other"
    unread = replace(report, unread=frozenset({"caps"}))
    assert frame_change(before, after, FIELD.runtime_id, unread) == "none"


# ---- removals_owned ----------------------------------------------------------------------------


def test_an_empty_gone_list_is_owned_whatever_acted_is() -> None:
    page = _obs(PAGE)
    assert removals_owned(page, page, None, frozenset()) is True
    assert removals_owned(page, page, (7, 7), frozenset()) is True


def test_a_removal_with_no_acted_element_is_not_owned() -> None:
    assert removals_owned(_obs(PAGE), _obs(_drop(PAGE, WARN)), None, frozenset()) is False


def test_a_removal_with_an_acted_element_missing_before_is_not_owned() -> None:
    before, after = _obs(PAGE), _obs(_drop(PAGE, WARN))
    assert removals_owned(before, after, (7, 7), frozenset({WARN.runtime_id})) is False


def test_a_list_under_the_acted_element_closing_is_owned() -> None:
    before, after = _obs(PAGE), _obs(_drop(PAGE, OPTIONS, OPTION))
    assert removals_owned(before, after, COMBO.runtime_id, frozenset()) is True


def test_the_acted_element_itself_going_is_owned() -> None:
    """Its subtree by `parent_id` holds the element itself (`effects._under`)."""
    before, after = _obs(PAGE), _obs(_drop(PAGE, OPTION))
    assert removals_owned(before, after, OPTION.runtime_id, frozenset()) is True


def test_a_list_an_earlier_action_revealed_closing_is_owned() -> None:
    popup = _el(20, "List", "Folders", 10)
    entry = _el(21, "ListItem", "Archive", 20)
    before, after = _obs([*PAGE, popup, entry]), _obs(PAGE)
    revealed = frozenset({popup.runtime_id, entry.runtime_id})
    assert removals_owned(before, after, COMBO.runtime_id, revealed) is True
    assert removals_owned(before, after, COMBO.runtime_id, frozenset()) is False


def test_an_inline_warning_beside_the_field_is_not_owned() -> None:
    before, after = _obs(PAGE), _obs(_drop(PAGE, WARN))
    assert removals_owned(before, after, FIELD.runtime_id, frozenset()) is False


def test_one_unowned_removal_among_owned_ones_is_not_owned() -> None:
    before, after = _obs(PAGE), _obs(_drop(PAGE, OPTIONS, OPTION, WARN))
    assert removals_owned(before, after, COMBO.runtime_id, frozenset()) is False


def test_a_rerender_pair_is_not_a_removal() -> None:
    """The gone list is the observer's, re-render pairs dropped (effects.py:468-488)."""
    swapped = replace(WARN, runtime_id=(9, 77))
    before, after = _obs(PAGE), _obs([*_drop(PAGE, WARN), swapped])
    assert removals_owned(before, after, FIELD.runtime_id, frozenset()) is True


# ---- who imports it ----------------------------------------------------------------------------

ROOT = Path(__file__).resolve().parents[2]


def _imports_frame_noise(path: Path) -> bool:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.module == "steerai.loop2.frame_noise":
                return True
            if node.module == "steerai.loop2" and any(a.name == "frame_noise" for a in node.names):
                return True
        if isinstance(node, ast.Import) and any(
            a.name == "steerai.loop2.frame_noise" for a in node.names
        ):
            return True
    return False


def test_only_ready_and_the_batch_rule_import_frame_noise() -> None:
    """PR 6.3 wires nothing: the module is reached only by `ready()` and `batch.py` until 6.4."""
    importers = sorted(
        str(p.relative_to(ROOT)).replace("\\", "/")
        for p in (ROOT / "steerai").rglob("*.py")
        if _imports_frame_noise(p)
    )
    assert importers == ["steerai/loop2/__init__.py", "steerai/loop2/batch.py"]
