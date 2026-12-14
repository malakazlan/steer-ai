"""Step 6 frame noise (step 6 design §3.2, [V2.219] (4), [V2.221]): what changed outside the
scope Document, and whether every removal belonged to the acted element. Pure, and built only
from the observer's own comparisons (`steerai.world.effects`), so the two can never disagree:
whenever `frame_change` is not `unread`, it is `none` exactly when the observer's report has
no `frame_changed` (rule R11). Nothing here reads a title, a URL or a site."""

from __future__ import annotations

from typing import Literal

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

FrameChange = Literal["none", "names_only", "other", "unread"]
"""`unread`: the observer returned early, or the whole window is the scope (nothing is outside);
`other`: outside the scope something appeared, went, changed among the anonymous elements or
changed a field other than its name; `names_only`: outside, only names changed; `none`:
nothing outside changed beyond a box."""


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


def removals_owned(
    before: Observed,
    after: Observed,
    acted: tuple[int, ...] | None,
    revealed: frozenset[tuple[int, ...]],
) -> bool:
    """True when the observer's gone list is empty, or every removed element was, before, in the
    acted element's subtree or has a RuntimeId in `revealed` (what earlier actions of the batch
    on the same target revealed). False when there is a removal and `acted` is None or not in
    `before`."""
    b, a = before.snapshot, after.snapshot
    gone = _appeared_gone(b, a)[5]
    if not gone:
        return True
    target = next((e for e in b.elements if acted and e.runtime_id == acted), None)
    if target is None:
        return False
    subtree = _under(b, target.id)
    return all(e.id in subtree or e.runtime_id in revealed for e in gone)
