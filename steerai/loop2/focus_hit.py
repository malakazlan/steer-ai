"""[V2.122] SL-02, [V2.124], [V2.125]: the v2 focus's rules.

A v2 `focus` is v1's physical click at the centre of the target's visible area, and v1's hit test
accepts any element inside the target. A focus on a Document (a FIELD_ROLE: a page, an iframe, a
rich composer) could then click a link or a button lying at that point, while the gate rated the
Document's own name. A focus has one purpose in the v2 loop: placing the caret in an editable
field so a type can follow ([V2.125]).

1. The target must be editable by a LIVE read (`editable_target`), else the act port refuses it
   before any cursor move with `focus_needs_field`: an Edit or a Document whose Value pattern is
   present and not read-only, or a ComboBox with an own Edit (`actuate.key_targets`) that is.
2. Inside an editable target, the element under the click point (at admission, at the cursor's
   actual position at the last look, and once more after a passing check) must be:
   a. where keys for the target go (the target itself, or a ComboBox's own Edit); or
   b. a non-interactive text descendant: role Text or Document, and it and every element between
      it and the target has no role in `INTERACTIVE_ROLES` and exposes, read live, none of
      Invoke, Toggle, SelectionItem, ExpandCollapse, RangeValue or Value; a Document there must
      itself be editable by the same live read (FH-03), and then its Value is the caret.
   In both cases no snapshot descendant of the hit may contain the click point (FH-02: an
   unexposed overlay or backdrop would take the click), and every element from the hit up to the
   target must have, on the LIVE raw-view tree, the parent the snapshot gives it (FH-06/FH-08: a
   live wrapper the snapshot does not hold, or a moved node, refuses).
   Anything else, and any unread fact, refuses with `FOCUS_WOULD_ACTIVATE`.

Why these facts (Microsoft Learn, UI Automation):
- Invoke is the pattern of controls that "initiate or perform a single, unambiguous action",
  "generally performed by clicking" (Invoke control pattern); controls that keep state implement
  Toggle or SelectionItem instead, and ExpandCollapse opens or closes on activation.
- A Text "never supports the Value control pattern. If the text is editable, it is the Edit
  control type", and a Text may hold children "such as a hyperlink" (Text control type).
- Value's IsReadOnly says "whether the value of the element is read-only"; a control allows
  SetValue only with IsReadOnly FALSE (Value control pattern): present and not read-only is
  "editable".
- The raw view is "the full tree of automation elements"; the control view a subset of it
  (UI Automation Tree Overview), so the raw-view parent sees wrappers the snapshot may not hold.
- The snapshot carries no Invoke fact (`world.capabilities`: Invoke has no token), so the patterns
  are read live on each element of the chain; unread is never plain.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Final, Protocol

from steerai.action.execution import (
    UIA_EXPAND_COLLAPSE_PATTERN,
    UIA_INVOKE_PATTERN,
    UIA_SELECTION_ITEM_PATTERN,
    UIA_TOGGLE_PATTERN,
    UIA_VALUE_PATTERN,
)
from steerai.loop2.actuate import key_targets
from steerai.loop2.history import HiddenDetail
from steerai.world.elements import INTERACTIVE_ROLES, Element
from steerai.world.model import Snapshot

FOCUS_WOULD_ACTIVATE: Final[HiddenDetail] = "focus_would_activate"
"""The closed detail of a focus refused by this rule (a `HiddenDetail`: the trace records it,
the history shows `not_delivered`)."""
UIA_RANGE_VALUE_PATTERN: Final = 10003
"""UIA_RangeValuePatternId (Microsoft Learn, Control Pattern Identifiers)."""
UIA_TEXT_PATTERN: Final = 10014
"""UIA_TextPatternId (Microsoft Learn, Control Pattern Identifiers)."""
ACTING_PATTERN_IDS: Final[tuple[tuple[str, int], ...]] = (
    ("invoke", UIA_INVOKE_PATTERN),
    ("toggle", UIA_TOGGLE_PATTERN),
    ("selection_item", UIA_SELECTION_ITEM_PATTERN),
    ("expand_collapse", UIA_EXPAND_COLLAPSE_PATTERN),
    ("range_value", UIA_RANGE_VALUE_PATTERN),
    ("value", UIA_VALUE_PATTERN),
)
"""Each acting pattern's token and its UIA pattern id, in the order the live read asks."""
PATTERNS: Final = frozenset(token for token, _id in ACTING_PATTERN_IDS)
"""The patterns a live read reports, as tokens (`LiveElements.acting_patterns`)."""
TEXT_HITS: Final = frozenset({"Text", "Document"})
"""The roles a focus click may land on inside its target."""
CARET_ROLES: Final = frozenset({"Document"})
"""The roles whose Value pattern is a caret target, not an activation."""

Point = tuple[int, int]
HitCheck = Callable[[tuple[int, ...], Point], str | None]
"""`PhysicalAction.hit_check`: the RuntimeId under a screen point and that point."""


class HitReads(Protocol):
    """The live reads the rules use (`act_port.Reads`); None is unread."""

    def read_patterns(self, element: Element) -> frozenset[str] | None: ...
    def read_editable(self, element: Element) -> bool | None: ...
    def read_has_text(self, element: Element) -> bool | None: ...
    def read_live_parent(self, element: Element) -> tuple[int, ...] | None: ...


def editable_target(target: Element, snapshot: Snapshot, reads: HitReads) -> bool:
    """[V2.125]: the focus target is editable by a live read: an Edit or a Document with Value
    present and not read-only, or a ComboBox with such an own Edit. Unread is not editable.

    A ComboBox with no own Edit (Chromium's `<input list>` and `<input role=combobox>`, measured)
    is editable when its own Value is present and not read-only AND it supports the Text pattern:
    Microsoft, Text pattern: control types "that enable the user to enter text" support it;
    measured on Chromium, the editable comboboxes carry it and `<select>` and a `div` combobox
    (both also Value present, not read-only) do not."""
    if target.role in {"Edit", "Document"}:
        return reads.read_editable(target) is True
    if target.role == "ComboBox":
        own = key_targets(target, snapshot) - {target.runtime_id}
        edits = [e for e in snapshot.elements if e.runtime_id in own]
        if edits:
            return any(reads.read_editable(e) is True for e in edits)
        return reads.read_editable(target) is True and reads.read_has_text(target) is True
    return False


def focus_hit(target: Element, snapshot: Snapshot, reads: HitReads) -> HitCheck:
    """The hit check a v2 focus click carries (`PhysicalAction.hit_check`)."""
    own = key_targets(target, snapshot)
    by_id = {e.id: e for e in snapshot.elements}
    children: dict[int, list[Element]] = {}
    for e in snapshot.elements:
        if e.parent_id is not None:
            children.setdefault(e.parent_id, []).append(e)

    def covered(element: Element, point: Point) -> bool:
        """FH-02: a snapshot descendant of `element` holds the point."""
        stack = list(children.get(element.id, []))
        while stack:
            node = stack.pop()
            left, top, right, bottom = node.box
            if left <= point[0] < right and top <= point[1] < bottom:
                return True
            stack.extend(children.get(node.id, []))
        return False

    def plain(node: Element) -> bool:
        if node.runtime_id in own:
            return True  # the target's own Edit: editable, where keys go
        read = reads.read_patterns(node)
        if read is None or node.role in INTERACTIVE_ROLES:
            return False
        if node.role in CARET_ROLES:
            return reads.read_editable(node) is True and not read - {"value"}  # FH-03
        return not read

    def check(hit: tuple[int, ...], point: Point) -> str | None:
        found = [e for e in snapshot.elements if hit and e.runtime_id == hit]
        if len(found) != 1 or covered(found[0], point):
            return FOCUS_WOULD_ACTIVATE
        node = found[0]
        if hit not in own and node.role not in TEXT_HITS:
            return FOCUS_WOULD_ACTIVATE
        while node.id != target.id:
            parent = None if node.parent_id is None else by_id.get(node.parent_id)
            if parent is None or not parent.runtime_id or not plain(node):
                return FOCUS_WOULD_ACTIVATE
            if reads.read_live_parent(node) != parent.runtime_id:  # FH-06/FH-08
                return FOCUS_WOULD_ACTIVATE
            node = parent
        return None

    return check
