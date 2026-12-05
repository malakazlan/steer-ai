"""[V2.122] SL-02: the v2 focus's hit rule.

A v2 `focus` is v1's physical click at the centre of the target's visible area, and v1's hit test
accepts any element inside the target. A focus on a Document (a FIELD_ROLE: a page, an iframe, a
rich composer) could then click a link or a button lying at that point, while the gate rated the
Document's own name. In the v2 loop a focus is sent only when the element under the point, read
at admission and again at the last look before the button goes down, is:

1. where keys for the target go (`actuate.key_targets`: the target itself, or a ComboBox's own
   Edit), exactly as today; or
2. a non-interactive text descendant: its role is Text or Document, and it and every element
   between it and the target (a) has no role in `INTERACTIVE_ROLES` and (b) exposes, read live,
   none of the acting patterns: Invoke, Toggle, SelectionItem, ExpandCollapse, RangeValue, and
   Value on anything but a Document.

Anything else, including an element not in the snapshot exactly once, a chain that does not reach
the target and a pattern read that failed, refuses with `FOCUS_WOULD_ACTIVATE`: nothing is sent
and nothing is clicked elsewhere.

Why these facts (Microsoft Learn, UI Automation):
- Invoke is the pattern of controls that "initiate or perform a single, unambiguous action",
  "generally performed by clicking" (Invoke control pattern); controls that keep state implement
  Toggle or SelectionItem instead, and ExpandCollapse opens or closes on activation: a click on an
  element exposing any of them acts.
- A Text "never supports the Value control pattern. If the text is editable, it is the Edit
  control type", and a Text may hold children "such as a hyperlink" (Text control type): so the
  innermost hit can be a link's own text, and the chain up to the target is read, not only the
  hit.
- A Document with Value is a rich composer's body: a click there places the caret, the caret case
  the ruling keeps.
- The snapshot carries no Invoke fact (`world.capabilities`: Invoke has no token), so the patterns
  are read live on each element of the chain; unread is never plain.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Final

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

PatternRead = Callable[[Element], frozenset[str] | None]
"""The live patterns of one element (`act_port.Reads.read_patterns`); None when unread."""


def focus_hit(
    target: Element, snapshot: Snapshot, patterns: PatternRead
) -> Callable[[tuple[int, ...]], str | None]:
    """The hit check a v2 focus click carries (`PhysicalAction.hit_check`)."""
    own = key_targets(target, snapshot)
    by_id = {e.id: e for e in snapshot.elements}

    def check(hit: tuple[int, ...]) -> str | None:
        if hit in own:
            return None
        found = [e for e in snapshot.elements if hit and e.runtime_id == hit]
        if len(found) != 1 or found[0].role not in TEXT_HITS:
            return FOCUS_WOULD_ACTIVATE
        node: Element | None = found[0]
        while node is not None and node.id != target.id:
            if node.runtime_id not in own and not _plain(node, patterns(node)):
                return FOCUS_WOULD_ACTIVATE
            node = None if node.parent_id is None else by_id.get(node.parent_id)
        return None if node is not None else FOCUS_WOULD_ACTIVATE

    return check


def _plain(element: Element, read: frozenset[str] | None) -> bool:
    if read is None or element.role in INTERACTIVE_ROLES:
        return False
    acting = read - {"value"} if element.role in CARET_ROLES else read
    return not acting
