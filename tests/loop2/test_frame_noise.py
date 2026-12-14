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
ICON = _el(8, "Button", "Clear", 12)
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
        "one outside element renamed and enabled",
        _obs(_set(PAGE, BACK, enabled=False)),
        _obs(_set(PAGE, BACK, name="Back to list", enabled=True)),
        FIELD.runtime_id,
        "other",
    ),
    (
        "an element leaving the Document renamed",
        _obs(PAGE),
        _obs(_set(PAGE, HIT, parent_id=1, name="Moved result")),
        FIELD.runtime_id,
        "names_only",
    ),
    (
        "a child of the acted field leaving with it renamed",
        _obs([*PAGE, ICON]),
        _obs([*_set(PAGE, FIELD, parent_id=1), replace(ICON, name="Clear text")]),
        FIELD.runtime_id,
        "names_only",
    ),
    (
        "a duplicate RuntimeId before",
        _obs([*PAGE, replace(BUBBLE, runtime_id=BACK.runtime_id)]),
        _obs(PAGE),
        FIELD.runtime_id,
        "unread",
    ),
    (
        "a duplicate RuntimeId after",
        _obs(PAGE),
        _obs([*PAGE, replace(BUBBLE, runtime_id=TAB.runtime_id)]),
        FIELD.runtime_id,
        "unread",
    ),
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


@pytest.mark.parametrize(
    "name",
    [
        "an element leaving the Document renamed",
        "a child of the acted field leaving with it renamed",
        "one outside element renamed and enabled",
    ],
)
def test_the_observer_sees_frame_changed_on_these_cases(name: str) -> None:
    """The cases above are real frame changes to the observer, so R11 bites on them."""
    _name, before, after, acted, _expected = next(c for c in CASES if c[0] == name)
    assert "frame_changed" in observe(before, after, acted=acted).tokens


def test_duplicate_runtime_id_is_unread() -> None:
    """[V2.224]: the observer collapses two elements that share a RuntimeId, so its frame
    comparison is not trusted: `unread`, on either side."""
    twin = replace(BUBBLE, runtime_id=BACK.runtime_id)
    for before, after in ((_obs([*PAGE, twin]), _obs(PAGE)), (_obs(PAGE), _obs([*PAGE, twin]))):
        assert _frame(before, after, FIELD.runtime_id) == "unread"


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


# ---- removals_owned ([V2.224]) -----------------------------------------------------------------

BOX_EDIT = _el(40, "Edit", "Folder name", 14)
"""An Edit whose parent is the ComboBox: the ComboBox's subtree counts (`key_targets`)."""


def _owned(before: Sequence[Element], after: Sequence[Element], acted: Element | None) -> bool:
    return removals_owned(_obs(before).snapshot, _obs(after).snapshot, acted)


def test_an_empty_gone_list_is_owned_whatever_acted_is() -> None:
    assert _owned(PAGE, PAGE, None) is True
    assert _owned(PAGE, PAGE, BACK) is True
    assert _owned(PAGE, PAGE, _el(77, "Edit", "Gone", 10)) is True


def test_a_removal_with_no_acted_element_is_not_owned() -> None:
    assert _owned(PAGE, _drop(PAGE, WARN), None) is False


def test_a_removal_with_an_acted_element_missing_before_is_not_owned() -> None:
    stranger = _el(77, "ComboBox", "Gone", 10)
    assert _owned(PAGE, _drop(PAGE, OPTIONS, OPTION), stranger) is False


@pytest.mark.parametrize(
    ("role", "owned"),
    [
        ("Edit", True),
        ("ComboBox", True),
        ("Document", False),
        ("Pane", False),
        ("List", False),
        ("Group", False),
        ("Button", False),
    ],
)
def test_removals_are_owned_only_by_an_edit_or_combobox(role: str, owned: bool) -> None:
    """Every removed element sits under the acted element; only an Edit or a ComboBox (their own
    suggestion list closing) owns it. A Document, Pane or List would own the whole page."""
    host = _el(50, role, "Host", 10)
    child = _el(51, "List", "Suggestions", 50)
    row = _el(52, "ListItem", "First", 51)
    assert _owned([*PAGE, host, child, row], [*PAGE, host], host) is owned


def test_an_edit_inside_a_combobox_owns_the_combobox_subtree() -> None:
    with_edit = [*PAGE, BOX_EDIT]
    assert _owned(with_edit, _drop(with_edit, OPTIONS, OPTION), BOX_EDIT) is True
    assert _owned(with_edit, _drop(with_edit, OPTIONS, OPTION, WARN), BOX_EDIT) is False


def test_a_combobox_inside_a_combobox_owns_only_its_own_subtree() -> None:
    """Only an Edit borrows its ComboBox parent's subtree (`key_targets`), never a ComboBox."""
    inner = _el(41, "ComboBox", "Subfolder", 14)
    assert _owned([*PAGE, inner], _drop([*PAGE, inner], OPTIONS, OPTION), inner) is False


def test_an_edit_outside_a_combobox_owns_only_its_own_subtree() -> None:
    hint = _el(53, "List", "Suggestions", 12)
    assert _owned([*PAGE, hint], PAGE, FIELD) is True
    assert _owned(PAGE, _drop(PAGE, WARN), FIELD) is False, "an inline warning beside it"


def test_a_list_under_the_acted_combobox_closing_is_owned() -> None:
    assert _owned(PAGE, _drop(PAGE, OPTIONS, OPTION), COMBO) is True


def test_a_list_an_earlier_action_revealed_beside_the_target_is_not_owned() -> None:
    """[V2.224]: the `revealed` path is dropped; a list outside the target is never owned."""
    popup = _el(20, "List", "Folders", 10)
    entry = _el(21, "ListItem", "Archive", 20)
    assert _owned([*PAGE, popup, entry], PAGE, COMBO) is False


def test_one_unowned_removal_among_owned_ones_is_not_owned() -> None:
    assert _owned(PAGE, _drop(PAGE, OPTIONS, OPTION, WARN), COMBO) is False


def test_the_role_is_read_from_the_before_snapshot() -> None:
    """The acted element is found in `before` by RuntimeId; its role there decides."""
    as_button = replace(COMBO, role="Button")
    assert _owned(PAGE, _drop(PAGE, OPTIONS, OPTION), as_button) is True
    assert _owned(_set(PAGE, COMBO, role="Button"), _drop(PAGE, OPTIONS, OPTION), COMBO) is False


def test_a_rerender_pair_is_not_a_removal() -> None:
    """The gone list is the observer's, re-render pairs dropped (effects.py:468-488)."""
    swapped = replace(WARN, runtime_id=(9, 77))
    assert _owned(PAGE, [*_drop(PAGE, WARN), swapped], BACK) is True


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
    """PR 6.3 wires nothing: the module is reached only by `ready()`, `batch.py` and probe P3
    (PR 6.0b, imported by nothing in the product) until 6.4."""
    importers = sorted(
        str(p.relative_to(ROOT)).replace("\\", "/")
        for p in (ROOT / "steerai").rglob("*.py")
        if _imports_frame_noise(p)
    )
    assert importers == [
        "steerai/loop2/__init__.py",
        "steerai/loop2/batch.py",
        "steerai/loop2/speed_probe/frame_probe.py",
    ]
