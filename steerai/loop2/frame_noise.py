"""Step 6 frame noise (step 6 design §3.2, [V2.219] (4), [V2.221]): what changed outside the
scope Document, and whether every removal belonged to the acted element. Pure, and built only
from the observer's own comparisons (`steerai.world.effects`), so the two can never disagree:
whenever `frame_change` is not `unread`, it is `none` exactly when the observer's report has
no `frame_changed` (rule R11). Nothing here reads a title, a URL or a site."""

from __future__ import annotations

from collections import Counter
from typing import Final, Literal

from steerai.world.effects import (
    EffectReport,
    Observed,
    _appeared_gone,
    _changed_fields,
    _inside,
    _scopes,
    _split,
    _under,
)
from steerai.world.elements import Element
from steerai.world.model import Snapshot

FrameChange = Literal["none", "names_only", "other", "unread"]
"""`unread`: the observer returned early, or the whole window is the scope (nothing is outside);
`other`: outside the scope something appeared, went, changed among the anonymous elements or
changed a field other than its name; `names_only`: outside, only names changed; `none`:
nothing outside changed beyond a box."""
OWNER_ROLES: Final = frozenset({"Edit", "ComboBox"})
"""[V2.224]: the only roles whose removals can be owned (their own suggestion list closing); a
Document, Pane or List would own the whole page."""


def frame_change(
    before: Observed,
    after: Observed,
    acted: tuple[int, ...] | None,
    report: EffectReport,
) -> FrameChange:
    """The frame result of §3.2's rows, in order; `report` is the observer's for the same
    `before`, `after` and `acted`."""
    if report.classes & {"unknown", "navigated"}:
        return "unread"  # the observer returned early (effects.py:209-224)
    b, a = before.snapshot, after.snapshot
    if _duplicated(b) or _duplicated(a):
        return "unread"  # [V2.224]: the observer collapses elements that share a RuntimeId
    in_b, in_a = _scopes(b, a, acted)
    if in_b is None or in_a is None:
        return "unread"
    b_elems, a_elems, b_by, a_by, appeared, gone, _paired = _appeared_gone(b, a)
    if _split(b_elems, a_elems, appeared, gone, (in_b, in_a))[3]:
        return "other"
    caps_read = "caps" not in report.unread
    differences = [
        _changed_fields(b_by[rid], a_by[rid], caps_read=caps_read) - {"box"}
        for rid in b_by.keys() & a_by.keys()
        if b_by[rid].role == a_by[rid].role
        and rid != acted  # the observer judges the acted element as its own (effects.py:334)
        and not _inside(a_by[rid], in_a)
    ]
    if any(fields - {"name"} for fields in differences):
        return "other"
    return "names_only" if any(differences) else "none"


def removals_owned(before: Snapshot, after: Snapshot, acted: Element | None) -> bool:
    """[V2.224]: True when the observer's gone list is empty; otherwise True only when the acted
    element (found in `before` by RuntimeId) is an Edit or a ComboBox and every removed element
    was under it. For an Edit whose parent is a ComboBox the ComboBox's subtree counts, as in
    `actuate.key_targets`. Any other role, `acted` None, or `acted` not in `before`: False."""
    gone = _appeared_gone(before, after)[5]
    if not gone:
        return True
    rid = acted.runtime_id if acted is not None else ()
    target = next((e for e in before.elements if rid and e.runtime_id == rid), None)
    if target is None or target.role not in OWNER_ROLES:
        return False
    root = target
    if target.role == "Edit" and target.parent_id is not None:
        parent = next((e for e in before.elements if e.id == target.parent_id), None)
        if parent is not None and parent.role == "ComboBox":
            root = parent
    subtree = _under(before, root.id)
    return all(e.id in subtree for e in gone)


def _duplicated(snapshot: Snapshot) -> bool:
    counts = Counter(e.runtime_id for e in snapshot.elements if e.runtime_id)
    return any(n > 1 for n in counts.values())
