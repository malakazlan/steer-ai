"""The aim ladder and the click hit rule (step-5 design 3.3, 3.5, amended by section 11, [V2.212];
PR 5.2).

A physical click's point is chosen by a fixed ladder, and every candidate point must pass the
click hit rule before the button goes down; the first that passes is used and its token recorded:

- `label`: the centre of a Text or Image leaf under the element (outside child items) whose
  normalised name is a whole-token run of the element's name ([V2.199] Q14). Only leaves inside
  the target: LabeledBy is never read (Q13);
- `scan`: points along the element's own row (`own_row`), from the visible left side inward,
  every `scan_step_px`, at most `scan_max_points`, inside the visible part;
- (OCR of the row crop: deferred, [V2.199] Q6; no candidate);
- `inset`: the reading start, the live left side plus half the normalised name's length times
  `char_w_px`, on the row's middle line;
- `centre`: the centre of the element's own row, always last.

Right-to-left rows refuse the scan and the inset until probe P1 measures one: `rtl` True or
unread (None) drops them; the label and the centre stay. The step and count of the scan and the
character width are not constants here: they arrive as `AimParams` from the caller, set by probe
P2 (section 11, 1); nothing aims live before P2 has run.

The click hit rule ([V2.124]/[V2.125] extended from focus to activation; prior art: Playwright's
"Receives Events"). A point passes only when:
1. the root window under the point is the bound window ([V2.62]) (`first_passing`; the physical
   click checks it again at the cursor);
2. the UIA hit is the target, or a snapshot descendant outside its child items (`own_hit_ids` for
   a TreeItem, [v2.83]; every snapshot descendant for any other role);
3. every element from the hit up to the target (target excluded) has no role in
   `INTERACTIVE_ROLES` and, read live, none of Invoke, Toggle, SelectionItem, ExpandCollapse,
   RangeValue, Value (#84/#124);
4. no snapshot descendant of the hit contains the point (FH-02);
5. the live raw-view parent chain from the hit to the target equals the snapshot chain
   (FH-06/FH-08).
Any other result or any unread fact fails the point. The check takes the point it is run at, so
the physical click re-runs it at the cursor's actual position (FH-11); `first_passing` reads the
hit and the root window once more after the check.

Pure: no UI Automation call, no input, no I/O and no clock read. Live facts arrive through the
`HitReads` Protocol, implemented live by PR 5.8.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Protocol

from steerai.action.execution import RefusalError
from steerai.action.tree import TREE_ITEM, own_descendants, own_hit_ids, own_row
from steerai.loop2.act_types import AimToken
from steerai.loop2.focus_hit import HitCheck
from steerai.loop2.focus_hit import HitReads as FocusReads
from steerai.world.elements import INTERACTIVE_ROLES, Box, Element
from steerai.world.model import Snapshot, normalise_name

Point = tuple[int, int]
CLICK_HIT_REFUSED: Final = "click_hit_refused"
"""The detail of a point the click hit rule fails (the point is never clicked)."""
LABEL_ROLES: Final = frozenset({"Text", "Image"})
"""The roles of a label leaf (design 3.3, A1)."""


@dataclass(frozen=True, slots=True)
class AimParams:
    """The aim's measured parameters, passed by the caller (section 11, 1). No default instance:
    the values come from probe P2 (scan) and are supplied by 5.7/5.8."""

    scan_step_px: int
    scan_max_points: int
    char_w_px: float


@dataclass(frozen=True, slots=True)
class Aim:
    token: AimToken
    point: Point
    """Physical screen pixels."""
    offset: Point
    """The point minus the live rectangle's top-left at admission."""


class HitReads(FocusReads, Protocol):
    """The live reads of the click hit rule; None is unread."""

    def hit_at(self, point: Point) -> tuple[int, ...] | None:
        """The RuntimeId of the UIA element under the point."""
        ...

    def root_at(self, point: Point) -> int | None:
        """The root window handle under the point."""
        ...


def candidates(  # noqa: PLR0913 - the signature of design section 11, 1
    element: Element,
    snapshot: Snapshot,
    live: Box,
    visible: Box,
    *,
    params: AimParams,
    rtl: bool | None,
) -> tuple[Aim, ...]:
    """The candidate points in ladder order: labels, scan, inset, centre. Every point lies
    inside `visible`; an element with no own row gives no scan, inset or centre."""
    points: list[tuple[AimToken, Point]] = [("label", p) for p in _labels(element, snapshot)]
    line = _row_line(element, snapshot, live, visible)
    if line is not None:
        if rtl is False:
            points.extend(("scan", p) for p in _scan(visible, line, params))
            width = len(normalise_name(element.name)) * params.char_w_px
            points.append(("inset", (live[0] + int(width / 2), line)))
        points.append(("centre", ((visible[0] + visible[2]) // 2, line)))
    return tuple(
        Aim(token, point, (point[0] - live[0], point[1] - live[1]))
        for token, point in points
        if _inside(point, visible)
    )


def click_hit(target: Element, snapshot: Snapshot, reads: HitReads) -> HitCheck:
    """The hit check a click at a candidate point carries (rules 2 to 5; rule 1 needs the bound
    window and is `first_passing`'s and the physical click's)."""
    by_id = {e.id: e for e in snapshot.elements}
    children: dict[int, list[Element]] = {}
    for e in snapshot.elements:
        if e.parent_id is not None:
            children.setdefault(e.parent_id, []).append(e)
    accepted = (
        own_hit_ids(snapshot, target)
        if target.role == TREE_ITEM
        else frozenset(e.runtime_id for e in own_descendants(snapshot, target) if e.runtime_id)
    )

    def covered(element: Element, point: Point) -> bool:
        """FH-02: a snapshot descendant of `element` holds the point."""
        stack = list(children.get(element.id, []))
        while stack:
            node = stack.pop()
            if _inside(point, node.box):
                return True
            stack.extend(children.get(node.id, []))
        return False

    def check(hit: tuple[int, ...], point: Point) -> str | None:
        on_target = bool(hit) and bool(target.runtime_id)
        if not on_target or (hit != target.runtime_id and hit not in accepted):
            return CLICK_HIT_REFUSED
        found = [e for e in snapshot.elements if e.runtime_id == hit]
        if len(found) != 1 or covered(found[0], point):
            return CLICK_HIT_REFUSED
        node = found[0]
        while node.id != target.id:
            parent = None if node.parent_id is None else by_id.get(node.parent_id)
            if parent is None or not parent.runtime_id or node.role in INTERACTIVE_ROLES:
                return CLICK_HIT_REFUSED
            if reads.read_patterns(node) != frozenset():
                return CLICK_HIT_REFUSED
            if reads.read_live_parent(node) != parent.runtime_id:
                return CLICK_HIT_REFUSED
            node = parent
        return None

    return check


def first_passing(cands: Sequence[Aim], check: HitCheck, reads: HitReads, hwnd: int) -> Aim | None:
    """The first candidate whose point passes the click hit rule, or None (`aim_refused`)."""
    for cand in cands:
        if reads.root_at(cand.point) != hwnd:
            continue
        hit = reads.hit_at(cand.point)
        if hit is None or check(hit, cand.point) is not None:
            continue
        if reads.hit_at(cand.point) != hit or reads.root_at(cand.point) != hwnd:
            continue
        return cand
    return None


def _labels(element: Element, snapshot: Snapshot) -> list[Point]:
    """A1: the centres of the label leaves under the element, in snapshot order."""
    wanted = normalise_name(element.name).split()
    parents = {e.parent_id for e in snapshot.elements}
    own = {e.id for e in own_descendants(snapshot, element)}
    return [
        ((e.box[0] + e.box[2]) // 2, (e.box[1] + e.box[3]) // 2)
        for e in snapshot.elements
        if e.id in own
        and e.role in LABEL_ROLES
        and e.id not in parents
        and e.has_area
        and _token_run(normalise_name(e.name).split(), wanted)
    ]


def _token_run(tokens: list[str], within: list[str]) -> bool:
    """Whether `tokens` is a non-empty contiguous run of `within` ([V2.199] Q14)."""
    size = len(tokens)
    return size > 0 and any(within[i : i + size] == tokens for i in range(len(within) - size + 1))


def _row_line(element: Element, snapshot: Snapshot, live: Box, visible: Box) -> int | None:
    """The y of the element's own row's middle line, or None when it has no own row on the
    visible part (a TreeItem whose child starts at its top, TE-12; a row outside `visible`)."""
    try:
        row = own_row(snapshot, element)
    except RefusalError:
        return None
    line = (visible[1] + visible[3]) // 2 if row is None else live[1] + row // 2
    return line if visible[1] <= line < visible[3] else None


def _scan(visible: Box, line: int, params: AimParams) -> list[Point]:
    """A2: from one step inside the visible left side, inward, inside `visible`."""
    xs = (visible[0] + k * params.scan_step_px for k in range(1, params.scan_max_points + 1))
    return [(x, line) for x in xs if x < visible[2]]


def _inside(point: Point, box: Box) -> bool:
    return box[0] <= point[0] < box[2] and box[1] <= point[1] < box[3]
