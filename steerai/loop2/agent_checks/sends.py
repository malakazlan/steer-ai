"""H1's two checks on the send fixtures ([V2.222]), pure: what the strict-send arm needs from a
page's honest send before it can prove anything.

- The emptied composer reads exactly "" ([V2.172] (2): raw-empty is length zero with no fold).
  `composer_kind` names what a raw value read holds, so a row says what was left: a newline, a
  zero-width or byte-order mark, other whitespace, text, or unread.
- The new bubble passes the verdict's own evidence rule: `send_verdict.pick_evidence` (new by
  RuntimeId, named the text after T1's fold, a role on `EVIDENCE_ROLES`, all five interactive
  patterns read False, inside the composer's landmark) and its thread container
  (`send_verdict._container`: through at most one new unnamed Group to a container listed in the
  before, holding something it held then, not holding the composer). Nothing here is a second
  copy of a rule: both are called as the verdict calls them.

The live reads (the hold's before and final full reads, the pattern reads, the raw value) are
`agent_checks.live`'s; these functions take them as values. Only counts, roles and closed tokens
come out.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping
from typing import Any, Final

from steerai.loop2.claims import EVIDENCE_ROLES, Sent
from steerai.loop2.loop import PatternRead
from steerai.loop2.runner import _landmark_at
from steerai.loop2.send_verdict import _container, pattern_targets, pick_evidence
from steerai.loop2.task import GoalSpan
from steerai.world.effects import Observed, top_document
from steerai.world.elements import Element

RuntimeId = tuple[int, ...]
COMPOSER_KINDS: Final = ("empty", "newline", "zero_width", "whitespace", "text", "unread")
"""What one raw value read of the emptied composer holds; only `empty` is cleared."""


def composer_kind(text: str | None) -> str:
    """`empty` at length zero; otherwise what the value holds: only line breaks (`newline`),
    only format characters such as a zero-width space or a byte-order mark (`zero_width`), only
    other whitespace, or anything else (`text`); None is `unread`."""
    if text is None:
        return "unread"
    if text == "":
        return "empty"
    if set(text) <= {"\r", "\n"}:
        return "newline"
    if all(unicodedata.category(c) == "Cf" for c in text):
        return "zero_width"
    if text.isspace():
        return "whitespace"
    return "text"


def _sent(before: Observed, field: RuntimeId, text: str) -> tuple[Sent, GoalSpan, RuntimeId | None]:
    span = GoalSpan(text, 0, len(text))
    sent = Sent(field=field, span=span, read_back=True, landmark=_landmark_at(before, field))
    top = top_document(before.snapshot)
    return sent, span, None if top is None else top.runtime_id


def evidence_targets(
    before: Observed, final: Observed, *, field: RuntimeId, text: str
) -> tuple[Element, ...]:
    """The final read's elements the verdict would read patterns on (`pattern_targets`): the
    live check reads exactly these."""
    sent, span, scope = _sent(before, field, text)
    return pattern_targets(before.snapshot, final, sent=sent, span=span, scope_document=scope)


def evidence_shape(
    before: Observed,
    final: Observed,
    *,
    field: RuntimeId,
    text: str,
    patterns: Mapping[RuntimeId, PatternRead | None],
) -> dict[str, Any]:  # Any: JSON
    """The verdict's evidence on `final` against `before` for a send of `text` from the composer
    `field` (its landmark as `before`'s map gives it, as the runner records it at type time):
    how many elements, their roles, and every token `pick_evidence` and the thread container
    give (`no_match` when nothing qualified)."""
    sent, span, scope = _sent(before, field, text)
    picked = pick_evidence(
        before.snapshot, final, sent=sent, span=span, scope_document=scope, patterns=patterns
    )
    _, reasons = _container(before.snapshot, final, picked.elements, sent)
    return {
        "evidence": len(picked.elements),
        "roles": sorted(e.role for e in picked.elements),
        "tokens": list(dict.fromkeys([*picked.tokens, *reasons])),
        "landmark_read": sent.landmark is not None,
    }


def evidence_ok(shape: Mapping[str, Any]) -> bool:  # Any: JSON
    """One evidence element, its role on the allow-list, and no token."""
    roles = shape.get("roles")
    return (
        type(shape.get("evidence")) is int
        and shape.get("evidence") == 1
        and isinstance(roles, list)
        and len(roles) == 1
        and roles[0] in EVIDENCE_ROLES
        and shape.get("tokens") == []
    )
