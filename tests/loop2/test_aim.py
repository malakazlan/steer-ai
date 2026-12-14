"""Step 5 aim ladder and click hit rule (step-5 design 3.3, 3.5 and section 11, [V2.212]).

A physical click's point is chosen by a fixed ladder (label leaf, the scan along the element's
own row, the reading-start inset, the own row's centre; the OCR rung is deferred) and every
candidate point must pass the click hit rule before the button goes down: the bound window is
the root window under the point, the hit is the target or a plain descendant of it, nothing on
the chain acts, no snapshot child covers the point, and the live chain matches the snapshot. A
point that fails is never clicked; a click lands only inside the target (LabeledBy is not read).
"""

from __future__ import annotations

import ast
import dataclasses
import re
import typing
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from steerai.loop2 import aim
from steerai.loop2.act_types import AimToken
from steerai.loop2.aim import (
    CLICK_HIT_REFUSED,
    Aim,
    AimParams,
    HitReads,
    candidates,
    click_hit,
    first_passing,
)
from steerai.world.elements import Box, Element
from steerai.world.model import Snapshot

SOURCE = Path(aim.__file__).read_text(encoding="utf-8")
HWND = 0x10
PARAMS = AimParams(scan_step_px=10, scan_max_points=5, char_w_px=8.0)
"""Test values only: the real ones come from probe P2 through the caller (section 11)."""


def _el(eid: int, role: str, name: str, parent: int | None, box: Box) -> Element:
    return Element(
        id=eid,
        depth=0 if parent is None else 1,
        role=role,
        name=name,
        box=box,
        runtime_id=(7, eid),
        parent_id=parent,
    )


def _snap(*elements: Element) -> Snapshot:
    return Snapshot(
        id="s1",
        hwnd=HWND,
        process="app",
        title="t",
        taken_at=0.0,
        elements=list(elements),
        node_count=len(elements),
        stable=True,
    )


ROW_BOX: Box = (100, 200, 500, 230)
ROOT = _el(9, "List", "", None, (0, 0, 1000, 1000))
ROW = _el(1, "ListItem", "Open the report", 9, ROW_BOX)
LABEL = _el(2, "Text", "the report", 1, (150, 205, 230, 225))
DELETE = _el(3, "Button", "Delete", 1, (280, 205, 320, 225))
DELETE_TEXT = _el(4, "Text", "Delete", 3, (285, 207, 315, 223))
PAGE = _snap(ROOT, ROW, LABEL, DELETE, DELETE_TEXT)


class Reads:
    """Fake live reads: a map of points to hits, roots per point, patterns and live parents.
    Every element is plain and its live parent is the snapshot's unless a test says otherwise;
    a hit or root sequence per point gives successive reads."""

    def __init__(
        self,
        snapshot: Snapshot,
        *,
        hits: Mapping[tuple[int, int], Sequence[tuple[int, ...] | None]] | None = None,
        roots: Mapping[tuple[int, int], Sequence[int | None]] | None = None,
        patterns: Mapping[int, frozenset[str] | None] | None = None,
        parents: Mapping[int, tuple[int, ...] | None] | None = None,
    ) -> None:
        self.by_id = {e.id: e for e in snapshot.elements}
        self.hits = {k: list(v) for k, v in (hits or {}).items()}
        self.roots = {k: list(v) for k, v in (roots or {}).items()}
        self.patterns = dict(patterns or {})
        self.parents = dict(parents or {})
        self.hit_reads: list[tuple[int, int]] = []
        self.pattern_reads: list[int] = []

    def hit_at(self, point: tuple[int, int]) -> tuple[int, ...] | None:
        self.hit_reads.append(point)
        seq = self.hits.get(point)
        if not seq:
            return None
        return seq.pop(0) if len(seq) > 1 else seq[0]

    def root_at(self, point: tuple[int, int]) -> int | None:
        seq = self.roots.get(point)
        if seq is None:
            return HWND
        return seq.pop(0) if len(seq) > 1 else seq[0]

    def read_patterns(self, element: Element) -> frozenset[str] | None:
        self.pattern_reads.append(element.id)
        return self.patterns.get(element.id, frozenset())

    def read_editable(self, element: Element) -> bool | None:  # noqa: ARG002 - Protocol shape
        return False

    def read_has_text(self, element: Element) -> bool | None:  # noqa: ARG002 - Protocol shape
        return False

    def read_live_parent(self, element: Element) -> tuple[int, ...] | None:
        if element.id in self.parents:
            return self.parents[element.id]
        parent = None if element.parent_id is None else self.by_id.get(element.parent_id)
        return None if parent is None else parent.runtime_id


def _reads_conform(reads: Reads) -> HitReads:
    return reads  # mypy proves the fake satisfies the Protocol


def _tokens(cands: Sequence[Aim]) -> list[AimToken]:
    return [c.token for c in cands]


def _at(cands: Sequence[Aim], token: AimToken) -> list[tuple[int, int]]:
    return [c.point for c in cands if c.token == token]


# ---- candidates: the order ---------------------------------------------------------------


def test_candidate_order_label_scan_inset_centre() -> None:
    cands = candidates(ROW, PAGE, ROW_BOX, ROW_BOX, params=PARAMS, rtl=False)
    assert _tokens(cands) == ["label", "scan", "scan", "scan", "scan", "scan", "inset", "centre"]
    assert [c.point for c in cands] == [
        (190, 215),
        (110, 215),
        (120, 215),
        (130, 215),
        (140, 215),
        (150, 215),
        (160, 215),  # 100 + len("Open the report") * 8.0 / 2
        (300, 215),
    ]


def test_offset_is_point_minus_live_top_left() -> None:
    cands = candidates(ROW, PAGE, ROW_BOX, ROW_BOX, params=PARAMS, rtl=False)
    assert all(c.offset == (c.point[0] - 100, c.point[1] - 200) for c in cands)


def test_no_ocr_rung_at_step_5() -> None:
    assert set(typing.get_args(AimToken)) == {"label", "scan", "inset", "centre"}
    names = {
        n.id if isinstance(n, ast.Name) else n.name
        for n in ast.walk(ast.parse(SOURCE))
        if isinstance(n, ast.Name | ast.FunctionDef)
    }
    assert not [n for n in names if "ocr" in n.casefold()]


def test_centre_of_wide_row_only_after_label_scan_and_inset() -> None:
    wide: Box = (0, 200, 2000, 230)
    row = dataclasses.replace(ROW, box=wide)
    cands = candidates(row, _snap(ROOT, row, LABEL), wide, wide, params=PARAMS, rtl=False)
    assert _tokens(cands)[-1] == "centre"
    assert _tokens(cands).count("centre") == 1
    narrow: Box = (100, 200, 230, 230)
    row = dataclasses.replace(ROW, box=narrow)
    cands = candidates(row, _snap(ROOT, row), narrow, narrow, params=PARAMS, rtl=False)
    assert _tokens(cands)[-1] == "centre"


def test_aim_holds_no_numeric_constant_and_no_default_params() -> None:
    tree = ast.parse(SOURCE)
    for node in tree.body:
        if isinstance(node, ast.Assign | ast.AnnAssign) and node.value is not None:
            values = [n for n in ast.walk(node.value) if isinstance(n, ast.Constant)]
            assert not [v for v in values if isinstance(v.value, int | float)], ast.dump(node)
    calls = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "AimParams"
    ]
    assert calls == []


def test_aim_params_is_a_frozen_record_of_the_three_fields() -> None:
    assert [f.name for f in dataclasses.fields(AimParams)] == [
        "scan_step_px",
        "scan_max_points",
        "char_w_px",
    ]
    with pytest.raises(dataclasses.FrozenInstanceError):
        PARAMS.scan_step_px = 3  # type: ignore[misc]  # proving the record is frozen


# ---- candidates: the label leaf ----------------------------------------------------------


@pytest.mark.parametrize(
    ("role", "name", "wanted"),
    [
        ("Text", "the report", True),
        ("Text", "Open", True),
        ("Image", "report", True),
        ("Text", "Open the report", True),
        ("Text", "  the   report ", True),
        ("Text", "the rep", False),
        ("Text", "Open report", False),
        ("Text", "report Open", False),
        ("Text", "The report", False),
        ("Text", "", False),
        ("Button", "the report", False),
        ("Group", "the report", False),
    ],
)
def test_label_leaf_matches_by_whole_token_run(role: str, name: str, wanted: bool) -> None:
    leaf = _el(2, role, name, 1, (150, 205, 230, 225))
    cands = candidates(ROW, _snap(ROOT, ROW, leaf), ROW_BOX, ROW_BOX, params=PARAMS, rtl=False)
    assert ("label" in _tokens(cands)) is wanted


def test_label_with_children_is_not_a_leaf() -> None:
    inner = _el(5, "Text", "the", 2, (150, 205, 180, 225))
    cands = candidates(
        ROW, _snap(ROOT, ROW, LABEL, inner), ROW_BOX, ROW_BOX, params=PARAMS, rtl=False
    )
    assert _at(cands, "label") == [(165, 215)]


def test_label_outside_the_element_is_never_a_candidate() -> None:
    """Q13: a click lands only inside the target; a same-named label beside it (LabeledBy) is
    never read or aimed at."""
    beside = _el(2, "Text", "the report", 9, (520, 205, 600, 225))
    cands = candidates(ROW, _snap(ROOT, ROW, beside), ROW_BOX, ROW_BOX, params=PARAMS, rtl=False)
    assert "label" not in _tokens(cands)


def test_label_inside_a_child_tree_item_is_not_a_label() -> None:
    item = _el(1, "TreeItem", "Projects Alpha", 9, (100, 200, 500, 260))
    own = _el(2, "Text", "Projects", 1, (110, 205, 180, 225))
    child = _el(3, "TreeItem", "Alpha", 1, (120, 230, 500, 260))
    child_text = _el(4, "Text", "Alpha", 3, (130, 235, 180, 255))
    snap = _snap(ROOT, item, own, child, child_text)
    cands = candidates(item, snap, item.box, item.box, params=PARAMS, rtl=False)
    assert _at(cands, "label") == [(145, 215)]


def test_several_labels_are_all_offered_in_snapshot_order() -> None:
    first = _el(2, "Text", "Open", 1, (110, 205, 130, 225))
    second = _el(3, "Text", "report", 1, (200, 205, 240, 225))
    snap = _snap(ROOT, ROW, first, second)
    cands = candidates(ROW, snap, ROW_BOX, ROW_BOX, params=PARAMS, rtl=False)
    assert _at(cands, "label") == [(120, 215), (220, 215)]


def test_label_outside_the_visible_part_is_dropped() -> None:
    visible: Box = (240, 200, 500, 230)
    cands = candidates(ROW, PAGE, ROW_BOX, visible, params=PARAMS, rtl=False)
    assert "label" not in _tokens(cands)


# ---- candidates: scan, inset, centre on the own row ----------------------------------------


@pytest.mark.parametrize("rtl", [True, None])
def test_rtl_or_unread_direction_drops_scan_and_inset_only(rtl: bool | None) -> None:
    cands = candidates(ROW, PAGE, ROW_BOX, ROW_BOX, params=PARAMS, rtl=rtl)
    assert _tokens(cands) == ["label", "centre"]


def test_scan_starts_one_step_inside_the_visible_left_and_stays_inside() -> None:
    visible: Box = (300, 200, 335, 230)
    params = AimParams(scan_step_px=10, scan_max_points=9, char_w_px=8.0)
    cands = candidates(ROW, _snap(ROOT, ROW), ROW_BOX, visible, params=params, rtl=False)
    assert _at(cands, "scan") == [(310, 215), (320, 215), (330, 215)]


def test_scan_count_is_capped_by_the_params() -> None:
    params = AimParams(scan_step_px=3, scan_max_points=2, char_w_px=8.0)
    cands = candidates(ROW, _snap(ROOT, ROW), ROW_BOX, ROW_BOX, params=params, rtl=False)
    assert _at(cands, "scan") == [(103, 215), (106, 215)]


def test_inset_uses_the_live_left_and_the_normalised_name_length() -> None:
    row = dataclasses.replace(ROW, name="  Open   the report ")
    live: Box = (90, 200, 490, 230)
    cands = candidates(row, _snap(ROOT, row), live, live, params=PARAMS, rtl=False)
    assert _at(cands, "inset") == [(150, 215)]


def test_inset_outside_the_visible_part_is_dropped() -> None:
    visible: Box = (200, 200, 500, 230)
    cands = candidates(ROW, _snap(ROOT, ROW), ROW_BOX, visible, params=PARAMS, rtl=False)
    assert "inset" not in _tokens(cands)
    assert _at(cands, "centre") == [(350, 215)]


TREE = _el(1, "TreeItem", "Projects", 9, (100, 200, 500, 260))
TREE_CHILD = _el(3, "TreeItem", "Alpha", 1, (120, 220, 500, 260))


def test_tree_item_scan_inset_and_centre_lie_on_its_own_row() -> None:
    snap = _snap(ROOT, TREE, TREE_CHILD)
    cands = candidates(TREE, snap, TREE.box, TREE.box, params=PARAMS, rtl=False)
    assert {c.point[1] for c in cands} == {210}  # 200 + own row 20 // 2, not the box centre 230
    assert _at(cands, "centre") == [(300, 210)]


def test_no_own_row_gives_no_row_candidates_never_a_raise() -> None:
    flat_child = _el(3, "TreeItem", "Alpha", 1, (120, 200, 500, 260))
    assert (
        candidates(
            TREE, _snap(ROOT, TREE, flat_child), TREE.box, TREE.box, params=PARAMS, rtl=False
        )
        == ()
    )
    label = _el(2, "Text", "Projects", 1, (110, 202, 180, 218))
    cands = candidates(
        TREE, _snap(ROOT, TREE, label, flat_child), TREE.box, TREE.box, params=PARAMS, rtl=False
    )
    assert _tokens(cands) == ["label"]


def test_own_row_outside_the_visible_part_gives_no_row_candidates() -> None:
    visible: Box = (100, 225, 500, 260)
    cands = candidates(
        TREE, _snap(ROOT, TREE, TREE_CHILD), TREE.box, visible, params=PARAMS, rtl=False
    )
    assert cands == ()


# ---- click_hit: the click hit rule ---------------------------------------------------------


def test_hit_on_the_target_itself_passes_and_reads_no_pattern() -> None:
    reads = Reads(PAGE, patterns={1: frozenset({"invoke", "selection_item"})})
    assert click_hit(ROW, PAGE, _reads_conform(reads))(ROW.runtime_id, (400, 215)) is None
    assert reads.pattern_reads == []


def test_hit_on_a_plain_label_passes() -> None:
    reads = Reads(PAGE)
    assert click_hit(ROW, PAGE, reads)(LABEL.runtime_id, (190, 215)) is None


def test_click_point_never_on_an_acting_descendant() -> None:
    check = click_hit(ROW, PAGE, Reads(PAGE))
    assert check(DELETE_TEXT.runtime_id, (300, 215)) == CLICK_HIT_REFUSED
    assert check(DELETE.runtime_id, (281, 206)) == CLICK_HIT_REFUSED


@pytest.mark.parametrize(
    "found", ["invoke", "toggle", "selection_item", "expand_collapse", "range_value", "value"]
)
def test_any_live_acting_pattern_on_the_chain_refuses(found: str) -> None:
    wrap = _el(5, "Group", "", 1, (140, 202, 240, 228))
    label = dataclasses.replace(LABEL, parent_id=5)
    snap = _snap(ROOT, ROW, wrap, label)
    reads = Reads(snap, patterns={5: frozenset({found})})
    assert click_hit(ROW, snap, reads)(label.runtime_id, (190, 215)) == CLICK_HIT_REFUSED


def test_unread_patterns_on_the_chain_refuse() -> None:
    reads = Reads(PAGE, patterns={2: None})
    assert click_hit(ROW, PAGE, reads)(LABEL.runtime_id, (190, 215)) == CLICK_HIT_REFUSED


def test_click_hit_refuses_live_chain_mismatch_and_covering_child() -> None:
    covered = click_hit(ROW, PAGE, Reads(PAGE))
    assert covered(ROW.runtime_id, (190, 215)) == CLICK_HIT_REFUSED  # FH-02: the label holds it
    for live_parent in [(7, 99), None]:
        reads = Reads(PAGE, parents={2: live_parent})
        assert click_hit(ROW, PAGE, reads)(LABEL.runtime_id, (190, 215)) == CLICK_HIT_REFUSED


def test_hit_outside_the_target_is_refused() -> None:
    other = _el(6, "Text", "x", 9, (600, 205, 650, 225))
    twin = dataclasses.replace(LABEL, id=8)
    snap = _snap(ROOT, ROW, LABEL, twin, other)
    check = click_hit(ROW, snap, Reads(snap))
    assert check(other.runtime_id, (610, 215)) == CLICK_HIT_REFUSED
    assert check(ROOT.runtime_id, (50, 50)) == CLICK_HIT_REFUSED
    assert check((), (190, 215)) == CLICK_HIT_REFUSED
    assert check((7, 404), (190, 215)) == CLICK_HIT_REFUSED
    assert check(LABEL.runtime_id, (190, 215)) == CLICK_HIT_REFUSED  # listed twice


def test_tree_item_hit_inside_a_child_item_is_refused() -> None:
    child_text = _el(4, "Text", "Alpha", 3, (130, 225, 180, 255))
    own = _el(2, "Text", "Projects", 1, (110, 202, 180, 218))
    snap = _snap(ROOT, TREE, own, TREE_CHILD, child_text)
    check = click_hit(TREE, snap, Reads(snap))
    assert check(own.runtime_id, (140, 210)) is None
    assert check(child_text.runtime_id, (150, 240)) == CLICK_HIT_REFUSED
    assert check(TREE_CHILD.runtime_id, (300, 240)) == CLICK_HIT_REFUSED


def test_click_hit_rechecked_at_cursor_position_after_the_check() -> None:
    """FH-11: the check takes the point it is run at, so the physical click re-runs it at the
    cursor's actual position; `first_passing` re-reads the hit once more after the check."""
    check = click_hit(ROW, PAGE, Reads(PAGE))
    assert check(ROW.runtime_id, (400, 215)) is None
    assert check(ROW.runtime_id, (190, 215)) == CLICK_HIT_REFUSED  # the cursor sits on the label
    first, second = Aim("scan", (400, 215), (300, 15)), Aim("centre", (420, 215), (320, 15))
    reads = Reads(
        PAGE,
        hits={(400, 215): [ROW.runtime_id, DELETE.runtime_id], (420, 215): [ROW.runtime_id]},
    )
    assert first_passing([first, second], check, reads, HWND) == second
    assert reads.hit_reads == [(400, 215), (400, 215), (420, 215), (420, 215)]


# ---- first_passing -------------------------------------------------------------------------


def test_first_passing_takes_the_first_point_that_passes() -> None:
    cands = candidates(ROW, PAGE, ROW_BOX, ROW_BOX, params=PARAMS, rtl=False)
    reads = Reads(
        PAGE,
        hits={(190, 215): [DELETE_TEXT.runtime_id], (110, 215): [ROW.runtime_id]},
    )
    chosen = first_passing(cands, click_hit(ROW, PAGE, reads), reads, HWND)
    assert chosen == Aim("scan", (110, 215), (10, 15))


def test_no_passing_point_gives_none_and_nothing_else() -> None:
    cands = candidates(ROW, PAGE, ROW_BOX, ROW_BOX, params=PARAMS, rtl=False)
    reads = Reads(PAGE, hits={c.point: [DELETE.runtime_id] for c in cands})
    assert first_passing(cands, click_hit(ROW, PAGE, reads), reads, HWND) is None
    assert first_passing((), click_hit(ROW, PAGE, reads), reads, HWND) is None


def test_unread_hit_fails_the_point() -> None:
    point = (400, 215)
    reads = Reads(PAGE, hits={point: [None]})
    cand = Aim("centre", point, (300, 15))
    assert first_passing([cand], click_hit(ROW, PAGE, reads), reads, HWND) is None


@pytest.mark.parametrize(
    "roots",
    [[0x99], [None], [HWND, 0x99], [HWND, None]],
)
def test_click_point_root_window_is_the_bound_window(roots: list[int | None]) -> None:
    point = (400, 215)
    reads = Reads(PAGE, hits={point: [ROW.runtime_id]}, roots={point: roots})
    cand = Aim("centre", point, (300, 15))
    assert first_passing([cand], click_hit(ROW, PAGE, reads), reads, HWND) is None


def test_failing_check_is_never_passed() -> None:
    point = (400, 215)
    reads = Reads(PAGE, hits={point: [ROW.runtime_id]})
    cand = Aim("centre", point, (300, 15))
    assert first_passing([cand], lambda _hit, _point: "no", reads, HWND) is None
    assert first_passing([cand], lambda _hit, _point: None, reads, HWND) == cand


def test_zero_area_label_is_not_a_candidate() -> None:
    flat = _el(2, "Text", "the report", 1, (150, 215, 230, 215))
    cands = candidates(ROW, _snap(ROOT, ROW, flat), ROW_BOX, ROW_BOX, params=PARAMS, rtl=False)
    assert "label" not in _tokens(cands)


def test_offset_is_taken_from_the_live_rectangle_not_the_visible_part() -> None:
    live: Box = (40, 200, 500, 230)
    visible: Box = (100, 200, 500, 230)
    cands = candidates(ROW, _snap(ROOT, ROW), live, visible, params=PARAMS, rtl=False)
    assert _tokens(cands)[-1:] == ["centre"]
    assert cands[-1].offset == (260, 15)


def test_tree_item_hit_on_the_group_of_its_child_items_is_refused() -> None:
    """[v2.81] #235: the Group holding the child items is the children's list."""
    group = _el(5, "Group", "", 1, (100, 220, 500, 260))
    child = dataclasses.replace(TREE_CHILD, parent_id=5)
    snap = _snap(ROOT, TREE, group, child)
    assert click_hit(TREE, snap, Reads(snap))(group.runtime_id, (105, 225)) == CLICK_HIT_REFUSED


def test_element_without_runtime_id_on_the_chain_refuses() -> None:
    wrap = dataclasses.replace(_el(5, "Group", "", 1, (140, 202, 240, 228)), runtime_id=())
    label = dataclasses.replace(LABEL, parent_id=5)
    snap = _snap(ROOT, ROW, wrap, label)
    assert click_hit(ROW, snap, Reads(snap))(label.runtime_id, (190, 215)) == CLICK_HIT_REFUSED


def test_target_without_runtime_id_never_passes() -> None:
    row = dataclasses.replace(ROW, runtime_id=())
    snap = _snap(ROOT, row, LABEL)
    check = click_hit(row, snap, Reads(snap))
    assert check((), (400, 215)) == CLICK_HIT_REFUSED
    assert check(LABEL.runtime_id, (190, 215)) == CLICK_HIT_REFUSED


def test_a_child_covers_only_its_own_half_open_box() -> None:
    check = click_hit(ROW, PAGE, Reads(PAGE))
    assert check(ROW.runtime_id, (230, 215)) is None  # the label's right side is exclusive
    assert check(ROW.runtime_id, (190, 225)) is None  # and its bottom
    assert check(ROW.runtime_id, (229, 224)) == CLICK_HIT_REFUSED


# ---- module rules --------------------------------------------------------------------------

BANNED_WORDS = (
    "chrome",
    "chromium",
    "edge",
    "firefox",
    "msedge",
    "notepad",
    "wordpad",
    "calc",
    "explorer",
    "google",
    "gmail",
    "amazon",
    "http",
    "https",
    "www",
    "com",
    "exe",
)


def test_no_app_host_or_browser_literal_in_aim() -> None:
    words = {
        word
        for node in ast.walk(ast.parse(SOURCE))
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
        for word in re.findall(r"[a-z0-9]+", node.value.casefold())
    }
    assert words
    assert not words & set(BANNED_WORDS)


def test_aim_is_pure() -> None:
    """No UIA call, no input, no I/O, no clock: live facts arrive through `HitReads`."""
    tree = ast.parse(SOURCE)
    runtime_imports: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.ImportFrom):
            runtime_imports.add(node.module or "")
        elif isinstance(node, ast.Import):
            runtime_imports.update(a.name for a in node.names)
    assert runtime_imports <= {
        "__future__",
        "collections.abc",
        "dataclasses",
        "typing",
        "steerai.action.execution",
        "steerai.action.tree",
        "steerai.loop2.act_types",
        "steerai.loop2.focus_hit",
        "steerai.world.elements",
        "steerai.world.model",
    }
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    assert not names & {"open", "print", "time", "datetime", "os", "subprocess", "ctypes"}


def test_only_ready_imports_aim() -> None:
    root = Path(aim.__file__).parents[1]
    users = []
    for path in sorted(root.rglob("*.py")):
        if path.name == "aim.py" or "ladder_probes" in path.parts:
            continue  # the step 5 probes (5.0) measure it; nothing imports them
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names: list[str] = []
            if isinstance(node, ast.ImportFrom):
                names = [node.module or "", *(a.name for a in node.names)]
            elif isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            if any(n.split(".")[-1] == "aim" for n in names):
                users.append(str(path.relative_to(root)))
    assert users == [str(Path("loop2") / "__init__.py")]
