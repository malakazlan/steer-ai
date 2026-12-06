"""#514, [V2.137]: what a real send looks like to UIA, recorded observe-only, one JSON line a send.

    uv run python -m steerai.loop2.send_shape --app <opaque label> --out <new dir>

Packet v2-step4-remaining-packets section 1, with the lead's answers ([V2.137]). Per send the
owner, in the app's window:

1. clicks into the empty composer and presses Ctrl+Alt+1 (the foreground window is bound; the
   focused element is the composer; its empty digest and landmark are recorded);
2. types the message and presses Ctrl+Alt+2 (the before read; the composer's value is read and
   held in memory only, never written);
3. optionally rests the pointer on the control they will send with and presses Ctrl+Alt+3 (the
   send control, item 11); with no third hotkey the send is recorded as `enter`;
4. sends by hand, then does not touch the mouse or keyboard for 10 s.

The probe reads the window about every 0.3 s. The send moment is the last input before 10 s of
quiet (`GetLastInputInfo`: "the time of the last input event", a tick count for this session
only, "not guaranteed to be incremental"; Microsoft Learn, GetLastInputInfo function); the reads
after it, to 10 s, are the after reads. Ctrl+Alt+0 quits. It lives in `loop2` because only
`loop2` may import `loop2` ([V2.11] decision 8).

The hotkeys are registered hotkeys (`RegisterHotKey` with no window posts `WM_HOTKEY` to the
calling thread's queue; Microsoft Learn, RegisterHotKey function), never hooks. The probe sends
no input, takes no session mutex and installs no hook (a contract test reads this source). An
exception becomes a token in that send's line, never a raise out of the loop.

`record_send` is pure: from the stored reads it returns tokens, booleans, counts, roles (UIA
control types only), milliseconds, the opaque `--app` label and the rule version. No name,
value, URL, title or automation id reaches disk.
"""

from __future__ import annotations

import argparse
import json
import re
import secrets
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any, Final, TypeVar

from steerai.errors import SteerError
from steerai.loop2.claims import NoLandmark, _in_landmark, composer_digest
from steerai.loop2.decision import ActionDoc
from steerai.loop2.focus_hit import PATTERNS
from steerai.loop2.form import beside, under
from steerai.loop2.history import UIA_CONTROL_TYPES
from steerai.loop2.loop import deny_facts
from steerai.loop2.record import unnamed
from steerai.loop2.runner import _landmark_at, _narrow
from steerai.loop2.send_class import carries_send_word, money_reading
from steerai.loop2.verify import _inside
from steerai.verify.predicates import FIELD_ROLES, comparable, name_matches
from steerai.world.effects import Observed, observe, top_document
from steerai.world.elements import INTERACTIVE_ROLES, Element
from steerai.world.model import Snapshot

RuntimeId = tuple[int, ...]
Mark = RuntimeId | NoLandmark | None
"""The composer's nearest landmark at hotkey 1 (`runner._landmark_at`); None: unread."""
T = TypeVar("T")
RULES: Final = "send-shape-1"
"""The version of this record's rules; a changed rule is a new version."""
VERDICT_NOT_BUILT: Final = "verdict_not_built"
"""[V2.137] (1): item 10 until 4c.4d lifts the strict check's stub."""
MAX_BUBBLES: Final = 8
"""Equal-named elements described one by one in a read; the rest are counted only."""
COMPOSER_ROLES: Final = frozenset({"Edit", "ComboBox", "Document"})
APP_LABEL: Final = re.compile(r"[A-Za-z0-9_-]{1,32}")
"""The opaque app label: letters, digits, `_` and `-` only, so no URL or title fits in it."""
OUT_NAME: Final = "send_shape.jsonl"
READ_EVERY_S: Final = 0.3
WINDOW_MS: Final = 10_000
ARMED_CAP_S: Final = 120.0
"""An armed send with no 10 s of quiet in this long is recorded as `no_quiet_window`."""
PUMP_S: Final = 0.02
MOD_ALT: Final = 0x0001
MOD_CONTROL: Final = 0x0002
MOD_NOREPEAT: Final = 0x4000
WM_HOTKEY: Final = 0x0312
PM_REMOVE: Final = 0x0001
HOTKEY_EMPTY, HOTKEY_BEFORE, HOTKEY_CONTROL, HOTKEY_QUIT = 0x5E1, 0x5E2, 0x5E3, 0x5E0
HOTKEYS: Final = {
    HOTKEY_EMPTY: ord("1"),
    HOTKEY_BEFORE: ord("2"),
    HOTKEY_CONTROL: ord("3"),
    HOTKEY_QUIT: ord("0"),
}
"""Hotkey id to virtual key, each with Ctrl+Alt (VK_0..VK_9 are the ASCII digits)."""
TICK_MASK: Final = 0xFFFF_FFFF


@dataclass(frozen=True)
class After:
    """One read after the send: `at_ms` from the send moment; `observed` None when the read
    failed (`error` its token); the composer's value read live (None: unread or gone); the
    acting patterns read live on that read's equal-named new elements (missing: unread)."""

    at_ms: int
    observed: Observed | None
    composer_filled: bool | None
    patterns: Mapping[RuntimeId, frozenset[str] | None] = field(default_factory=dict)
    error: str | None = None


@dataclass(frozen=True)
class ControlMark:
    """Item 11: the read at the third hotkey, the element under the pointer, and the live
    value of each field in its scope (`scope_fields_of`) as filled (missing or None: unread)."""

    observed: Observed
    control: RuntimeId
    values: Mapping[RuntimeId, bool | None]


@dataclass(frozen=True)
class SendReads:
    """Everything one send recorded, in memory: `text` is the composer's value at the before
    read (None: unread) and never leaves this object."""

    app: str
    empty: Observed
    composer: RuntimeId
    before: Observed
    text: str | None
    afters: Sequence[After]
    control: ControlMark | None = None
    composer_editable: bool | None = None


def shadow_verdict() -> str:
    """Item 10, the seam 4c.4d fills: it will call the strict check on the stored reads and
    return its verdict with its rule version. Until then the strict check is `@stub(4)` and is
    never called here; the probe never acts on a verdict."""
    return VERDICT_NOT_BUILT


def equal_new(before: Snapshot, after: Snapshot, text: str) -> list[Element]:
    """The elements of `after`'s scope whose name equals `text` after folding and that are new
    since `before` or renamed to it (the live main reads their patterns)."""
    return [e for e, _how in _matches(before, after, text)]


def scope_fields_of(observed: Observed, composer: RuntimeId, control: RuntimeId) -> list[Element]:
    """[V2.129] (3), (5), GS-19: the fields other than the composer in the control's [V2.22]
    scope, as the runner's other-field rule walks them: every field role, the top page Document
    and the browser frame excepted, a missing fact read as in scope."""
    snapshot = observed.snapshot
    target = _by_rid(snapshot, control)
    if target is None:
        return []
    top = top_document(snapshot)
    out: list[Element] = []
    for held in snapshot.elements:
        if held.role not in FIELD_ROLES or held.runtime_id in (composer, control):
            continue
        if top is not None and held.runtime_id == top.runtime_id:
            continue
        if top is not None and under(held, top.id, observed) is False:
            continue
        if beside(observed, held.runtime_id, target) is False:
            continue
        out.append(held)
    return out


def record_send(reads: SendReads) -> dict[str, Any]:  # Any: JSON
    """Items 1 to 11 of one send as one JSON-serialisable record of tokens and counts."""
    record: dict[str, Any] = {
        "probe": "send_shape",
        "rules": RULES,
        "app": reads.app,
        "kind": "enter" if reads.control is None else "control",
        "verdict": shadow_verdict(),
    }
    try:
        record.update(_record(reads))
    except Exception as exc:  # noqa: BLE001 - [V2.137]: a token in the record, never a raise
        record["error"] = _failed(exc)
    return record


def _record(reads: SendReads) -> dict[str, Any]:  # Any: JSON
    composer = _by_rid(reads.before.snapshot, reads.composer)
    if composer is None:
        return {"error": "composer_not_in_before"}
    mark = _landmark_at(reads.empty, reads.composer)
    afters = [a for a in reads.afters if a.observed is not None]
    out: dict[str, Any] = {
        "composer": _composer_facts(reads, composer),
        "reads": {
            "count": len(reads.afters),
            "failed": len(reads.afters) - len(afters),
            "last_ms": afters[-1].at_ms if afters else None,
        },
        "control": None if reads.control is None else _guarded(lambda: _control(reads)),
    }
    text = reads.text
    if text is None or not comparable(text):
        return out | {
            "text": {"error": "text_unread"},
            "timing": {"error": "text_unread"},
            "final": {"error": "text_unread"},
            "first_match": None,
        }
    words = text.split()
    out["text"] = {
        "words": len(words),
        "url": any("://" in w or w.startswith("www.") for w in words),
    }
    digest = composer_digest(reads.empty.snapshot, reads.composer)
    timing = _guarded(lambda: _timing(reads.before, afters, text, mark))
    out["timing"] = timing
    first = timing.get("first_equal_ms")
    hit = next((i for i, a in enumerate(afters) if a.at_ms == first), None)

    def pair(upto: int) -> dict[str, Any]:  # Any: JSON
        return _guarded(lambda: _pair(reads, afters[: upto + 1], text, mark, digest))

    out["final"] = pair(len(afters) - 1) if afters else {"error": "no_after_read"}
    out["first_match"] = None if hit is None else pair(hit)
    return out


def _guarded(make: Callable[[], dict[str, Any]]) -> dict[str, Any]:  # Any: JSON
    try:
        return make()
    except Exception as exc:  # noqa: BLE001 - [V2.137], [V2.101]: a token, never a raise
        return {"error": _failed(exc)}


def _failed(exc: Exception) -> str:
    """The exception's type only: its message may hold page text."""
    return f"record_failed:{type(exc).__name__}"


def _composer_facts(reads: SendReads, composer: Element) -> dict[str, Any]:  # Any: JSON
    """Item 11's composer half ([V2.128], [V2.133]) and the landmark recorded at hotkey 1."""
    mark = _landmark_at(reads.empty, reads.composer)
    again = _landmark_at(reads.before, reads.composer)
    editable = reads.composer_editable
    return {
        "role": composer.role if composer.role in COMPOSER_ROLES else "other",
        "editable_live": "unread" if editable is None else editable,
        "listed_at_empty": _by_rid(reads.empty.snapshot, reads.composer) is not None,
        "landmark": _mark_token(mark),
        "landmark_same_at_before": "unread" if mark is None or again is None else mark == again,
    }


def _mark_token(mark: Mark) -> str:
    if mark is None:
        return "unread"
    return "no_landmark" if mark == "no_landmark" else "recorded"


# ---- items 1 to 9 on one read ------------------------------------------------------------------


def _pair(
    reads: SendReads,
    afters: Sequence[After],
    text: str,
    mark: Mark,
    digest: str | None,
) -> dict[str, Any]:  # Any: JSON
    """Items 1 to 7 and 9 on the last of `afters` against the before read; item 9 over every
    read up to it (a window or dialog since the send)."""
    last = afters[-1]
    before, now = reads.before, last.observed
    if now is None:
        return {"error": "read_failed"}
    scope, where = _scope(now.snapshot)
    was, _ = _scope(before.snapshot)
    matches = _matches(before.snapshot, now.snapshot, text)
    top_b, top_a = top_document(before.snapshot), top_document(now.snapshot)
    by_id = {e.id: e for e in now.snapshot.elements}
    old = {e.runtime_id: e for e in before.snapshot.elements if e.runtime_id}
    bubbles = [
        _bubble(e, how=how, now=now, old=old, text=text, mark=mark, patterns=last.patterns)
        for e, how in matches
    ]
    return {
        "at_ms": last.at_ms,
        "scope": where,
        "document_remounted": bool(top_b and top_a and top_b.runtime_id != top_a.runtime_id),
        "delta": _delta(was, scope, now.snapshot, old),
        "bubble_count": len(bubbles),
        "bubbles": bubbles[:MAX_BUBBLES],
        "equal": _equal(bubbles, matches, by_id, reads.composer),
        "other": _other(scope, matches, by_id, old, reads.composer),
        "composer": _composer(reads, now, last.composer_filled, old, digest),
        "visibility": _visibility(scope, old),
        "landmarks": _landmarks(before, now, mark),
        "window": _window(before, afters, reads.composer),
    }


def _scope(snapshot: Snapshot) -> tuple[list[Element], str]:
    """The top Document's elements (the strict check's scope); the whole window when the window
    has no Document (a desktop app)."""
    top = top_document(snapshot)
    if top is None:
        return list(snapshot.elements), "window"
    by_id = {e.id: e for e in snapshot.elements}
    return [e for e in snapshot.elements if _inside(e, by_id, top.runtime_id)], "document"


def _matches(before: Snapshot, after: Snapshot, text: str) -> list[tuple[Element, str]]:
    """Equal-named elements of `after`'s scope that are `new` (a RuntimeId the before did not
    hold), `renamed` (held, under another name) or `unkeyed` (no RuntimeId, more of them than
    the before held)."""
    old = {e.runtime_id: e for e in before.elements if e.runtime_id}
    unkeyed = Counter(
        e.role
        for e in before.elements
        if not e.runtime_id and name_matches(e.name, text, scoped=True)
    )
    scope, _ = _scope(after)
    out: list[tuple[Element, str]] = []
    for element in scope:
        if not name_matches(element.name, text, scoped=True):
            continue
        if not element.runtime_id:
            unkeyed[element.role] -= 1
            if unkeyed[element.role] < 0:
                out.append((element, "unkeyed"))
            continue
        was = old.get(element.runtime_id)
        if was is None:
            out.append((element, "new"))
        elif not name_matches(was.name, text, scoped=True):
            out.append((element, "renamed"))
    return out


def _named(element: Element) -> bool:
    return bool(comparable(element.name))


def _role(element: Element | None) -> str | None:
    if element is None:
        return None
    return element.role if element.role in UIA_CONTROL_TYPES else "other"


def _count(roles: Iterable[str | None]) -> dict[str, int]:
    return dict(sorted(Counter(r or "none" for r in roles).items()))


def _is_new(element: Element, old: Mapping[RuntimeId, Element]) -> bool:
    return not element.runtime_id or element.runtime_id not in old


def _delta(
    was: Sequence[Element],
    now: Sequence[Element],
    after: Snapshot,
    old: Mapping[RuntimeId, Element],
) -> dict[str, Any]:  # Any: JSON
    """Item 1: new and gone elements of the scope by role; no-RuntimeId elements by count."""
    shown = {e.runtime_id for e in after.elements if e.runtime_id}
    looks = Counter((e.role, comparable(e.name)) for e in was if not e.runtime_id)
    looks.subtract(Counter((e.role, comparable(e.name)) for e in now if not e.runtime_id))
    return {
        "new": _count(_role(e) for e in now if e.runtime_id and e.runtime_id not in old),
        "gone": _count(_role(e) for e in was if e.runtime_id and e.runtime_id not in shown),
        "unkeyed_new": -sum(n for n in looks.values() if n < 0),
        "unkeyed_gone": sum(n for n in looks.values() if n > 0),
    }


def _bubble(  # noqa: PLR0913 - one equal-named element and the facts it is judged on
    element: Element,
    *,
    how: str,
    now: Observed,
    old: Mapping[RuntimeId, Element],
    text: str,
    mark: Mark,
    patterns: Mapping[RuntimeId, frozenset[str] | None],
) -> dict[str, Any]:  # Any: JSON
    """Items 2 and 7 for one equal-named element: its role, its patterns as read live, its
    subtree and its siblings, and whether it sits in the composer's recorded landmark."""
    snapshot = now.snapshot
    children: dict[int, list[Element]] = {}
    for e in snapshot.elements:
        if e.parent_id is not None:
            children.setdefault(e.parent_id, []).append(e)
    below = _descendants(element, children)
    others = [d for d in below if _named(d) and not name_matches(d.name, text, scoped=True)]
    parent = next((e for e in snapshot.elements if e.id == element.parent_id), None)
    siblings = [] if parent is None else [s for s in children[parent.id] if s.id != element.id]
    read = patterns.get(element.runtime_id) if element.runtime_id else None
    return {
        "role": _role(element),
        "how": how,
        "interactive_role": element.role in INTERACTIVE_ROLES,
        "patterns": "unread" if read is None else sorted(read & PATTERNS),
        "hyperlink": element.role == "Hyperlink",
        "landmark": _landmark_of(element, now, mark),
        "child_roles": _count(_role(c) for c in children.get(element.id, [])),
        "equal_descendants": sum(name_matches(d.name, text, scoped=True) for d in below),
        "named_other_descendants": len(others),
        "new_named_other_descendants": sum(_is_new(d, old) for d in others),
        "unnamed_descendants": sum(not _named(d) for d in below),
        "parent_role": _role(parent),
        "siblings_named": sum(_named(s) for s in siblings),
        "siblings_named_new": sum(_named(s) and _is_new(s, old) for s in siblings),
    }


def _descendants(element: Element, children: Mapping[int, list[Element]]) -> list[Element]:
    out: list[Element] = []
    stack = list(children.get(element.id, []))
    seen: set[int] = set()
    while stack:
        node = stack.pop()
        if node.id in seen:
            continue
        seen.add(node.id)
        out.append(node)
        stack.extend(children.get(node.id, []))
    return out


def _landmark_of(element: Element, now: Observed, mark: Mark) -> str:
    """[V2.104] (3), by the strict check's own rule (`claims._in_landmark`: the ancestors first,
    then the landmark map's chain): `same`, `other`, `unread` (the mark, or the element's map
    entry, was not read), `no_landmark` (the scope Document) or `landmark_gone`."""
    if mark is None:
        return "unread"
    if isinstance(mark, str):
        return "no_landmark"
    snapshot = now.snapshot
    if _by_rid(snapshot, mark) is None:
        return "landmark_gone"
    by_id = {e.id: e for e in snapshot.elements}
    if not _in_landmark(element, snapshot, by_id, mark, now.landmarks):
        return "same"
    marks = now.landmarks
    return "unread" if marks is None or element.runtime_id not in marks else "other"


def _equal(
    bubbles: Sequence[Mapping[str, Any]],  # Any: JSON
    matches: Sequence[tuple[Element, str]],
    by_id: dict[int, Element],
    composer: RuntimeId,
) -> dict[str, int]:
    """Item 7: every equal-named element by where it sits, how it came, and its kind."""
    places = Counter(str(b["landmark"]) for b in bubbles)
    return {
        "count": len(matches),
        "same_landmark": places["same"] + places["no_landmark"],
        "other_landmark": places["other"] + places["landmark_gone"],
        "landmark_unread": places["unread"],
        "renamed": sum(how == "renamed" for _e, how in matches),
        "hyperlinks": sum(e.role == "Hyperlink" for e, _how in matches),
        "inside_composer": sum(_inside(e, by_id, composer) for e, _how in matches),
    }


def _other(
    scope: Sequence[Element],
    matches: Sequence[tuple[Element, str]],
    by_id: dict[int, Element],
    old: Mapping[RuntimeId, Element],
    composer: RuntimeId,
) -> dict[str, dict[str, int]]:
    """Item 3: every other change of the scope, outside the composer's subtree (item 4), by
    role: new named, new unnamed, renamed, and named elements whose visibility changed."""
    skip = {e.id for e, _how in matches}
    new_named: list[str | None] = []
    new_unnamed: list[str | None] = []
    renamed: list[str | None] = []
    visibility: list[str | None] = []
    for element in scope:
        if element.id in skip or _inside(element, by_id, composer):
            continue
        was = old.get(element.runtime_id) if element.runtime_id else None
        if was is None:
            (new_named if _named(element) else new_unnamed).append(_role(element))
        elif comparable(was.name) != comparable(element.name):
            renamed.append(_role(element))
        elif _named(element) and _shows(was) != _shows(element):
            visibility.append(_role(element))
    return {
        "new_named": _count(new_named),
        "new_unnamed": _count(new_unnamed),
        "renamed": _count(renamed),
        "visibility_named": _count(visibility),
    }


def _shows(element: Element) -> bool:
    return not element.offscreen and element.has_area


def _composer(
    reads: SendReads,
    now: Observed,
    filled: bool | None,
    old: Mapping[RuntimeId, Element],
    digest: str | None,
) -> dict[str, Any]:  # Any: JSON
    """Item 4: the composer's state read live, whether its subtree is back to the digest
    recorded empty (the placeholder's return, [V2.102] SC-22), and a re-mount."""
    snapshot = now.snapshot
    listed = _by_rid(snapshot, reads.composer) is not None
    by_id = {e.id: e for e in snapshot.elements}
    inside = [e for e in snapshot.elements if listed and _inside(e, by_id, reads.composer)]
    changed = [
        e
        for e in inside
        if _named(e)
        and (_is_new(e, old) or comparable(old[e.runtime_id].name) != comparable(e.name))
    ]
    was = _by_rid(reads.before.snapshot, reads.composer)
    candidates = [
        e
        for e in snapshot.elements
        if not listed
        and was is not None
        and _is_new(e, old)
        and e.role == was.role
        and e.automation_id == was.automation_id
    ]
    if not listed:
        state = "gone"
    else:
        state = "unread" if filled is None else ("filled" if filled else "empty")
    back: bool | str = (
        "unread" if digest is None else composer_digest(snapshot, reads.composer) == digest
    )
    return {
        "state": state,
        "listed": listed,
        "back_to_empty": back,
        "changed_named_inside": len(changed),
        "remount_candidates": len(candidates),
    }


def _visibility(scope: Sequence[Element], old: Mapping[RuntimeId, Element]) -> dict[str, int]:
    """Item 5: elements held before, with the same role and name, that now show or hide."""
    shown = hidden = named = 0
    for element in scope:
        was = old.get(element.runtime_id) if element.runtime_id else None
        if was is None or (was.role, comparable(was.name)) != (
            element.role,
            comparable(element.name),
        ):
            continue
        if _shows(was) == _shows(element):
            continue
        shown += _shows(element)
        hidden += not _shows(element)
        named += _named(element)
    return {"shown": shown, "hidden": hidden, "named": named}


def _landmarks(before: Observed, now: Observed, mark: Mark) -> dict[str, Any]:  # Any: JSON
    """Item 6: landmarks gone and new by kind, a re-mount being one of each of a kind, and
    whether the composer's recorded landmark is still listed."""
    if mark is None:
        kept = "unread"
    elif isinstance(mark, str):
        kept = "no_landmark"
    else:
        kept = "kept" if _by_rid(now.snapshot, mark) is not None else "gone"
    if before.landmarks is None or now.landmarks is None:
        return {"read": False, "gone": {}, "new": {}, "remounted": {}, "composer_landmark": kept}
    was = {m.runtime_id: m.kind for m in before.landmarks.values() if m is not None}
    is_ = {m.runtime_id: m.kind for m in now.landmarks.values() if m is not None}
    gone = Counter(kind for r, kind in was.items() if r not in is_)
    new = Counter(kind for r, kind in is_.items() if r not in was)
    return {
        "read": True,
        "gone": dict(sorted(gone.items())),
        "new": dict(sorted(new.items())),
        "remounted": {k: min(gone[k], new[k]) for k in sorted(gone) if new[k]},
        "composer_landmark": kept,
    }


def _window(
    before: Observed, afters: Sequence[After], composer: RuntimeId
) -> dict[str, Any]:  # Any: JSON
    """Item 9 ([V2.102] SC-08): over every read since the send, a new window of the process, an
    unread window list, another window read, a dialog outside the scope; the observer's own
    report, by its tokens only."""
    facts = {"windows_changed": False, "windows_unread": False, "window_changed": False}
    facts["dialog_outside"] = False
    for after in afters:
        if after.observed is None:
            continue
        report = observe(before, after.observed, scope=composer)
        facts["windows_changed"] |= "windows_changed" in report.tokens
        facts["windows_unread"] |= "windows" in report.unread
        facts["window_changed"] |= "unknown:window_changed" in report.tokens
        facts["dialog_outside"] |= report.dialog_scope == "outside"
    return dict(facts)


def _timing(
    before: Observed, afters: Sequence[After], text: str, mark: Mark
) -> dict[str, Any]:  # Any: JSON
    """Item 8: ms from the send to the first read holding an equal-named new element (and one
    in the composer's landmark), and to the first read with the composer empty."""
    first = in_mark = empty = None
    for after in afters:
        now = after.observed
        if now is None:
            continue
        found = _matches(before.snapshot, now.snapshot, text)
        if found and first is None:
            first = after.at_ms
        places = {_landmark_of(e, now, mark) for e, _how in found}
        if places & {"same", "no_landmark"} and in_mark is None:
            in_mark = after.at_ms
        if after.composer_filled is False and empty is None:
            empty = after.at_ms
    return {
        "first_equal_ms": first,
        "first_equal_in_landmark_ms": in_mark,
        "first_composer_empty_ms": empty,
        "window_ms": WINDOW_MS,
    }


# ---- item 11: the send control -----------------------------------------------------------------


def _control(reads: SendReads) -> dict[str, Any]:  # Any: JSON
    """[V2.137] (3): the control's role; an empty name ([V2.129] (9)'s one predicate); a
    send-class word by v1's whole-word reading ([V2.129] (7)); a money reading ([V2.129] (8));
    the composer in its [V2.22] scope and in a container narrower than Document or Main
    ([V2.129] (4), the runner's own rule); the other fields of the scope by state ((3), GS-19)."""
    mark = reads.control
    if mark is None:
        return {"error": "no_control"}
    observed = mark.observed
    control = _by_rid(observed.snapshot, mark.control)
    if control is None:
        return {"error": "control_not_listed"}
    composer = _by_rid(observed.snapshot, reads.composer)
    if composer is None:
        return {"error": "composer_not_listed"}
    click = ActionDoc(verb="click", target=control.id, subgoal="_scope", commit="send")
    facts = deny_facts(click, control, observed)
    in_scope = beside(observed, composer.runtime_id, control)
    fields = Counter(
        _field_state(f, observed, mark.values)
        for f in scope_fields_of(observed, reads.composer, mark.control)
    )
    return {
        "role": _role(control),
        "name_empty": unnamed(control.name),
        "send_word": carries_send_word(facts),
        "money": money_reading(facts),
        "in_scope": "unread" if in_scope is None else in_scope,
        "narrow": _narrow(observed, composer, control),
        "fields": {k: fields[k] for k in ("filled", "empty", "unread", "secure")},
    }


def _field_state(held: Element, observed: Observed, values: Mapping[RuntimeId, bool | None]) -> str:
    """As the runner's other-field rule reads a field: a Document's editability is unread
    ([V2.133] (1)); a secure or unread-secure field is never read; else its live value."""
    if held.role == "Document":
        return "unread"
    if held.secure or held.id in observed.snapshot.unread_secure:
        return "secure"
    value = values.get(held.runtime_id)
    if value is None:
        return "unread"
    return "filled" if value else "empty"


def _by_rid(snapshot: Snapshot, runtime_id: RuntimeId) -> Element | None:
    found = [e for e in snapshot.elements if runtime_id and e.runtime_id == runtime_id]
    return found[0] if len(found) == 1 else None


# ---- the live main (Windows only, never run by the tests) -------------------------------------


def _app_label(text: str) -> str:
    if not APP_LABEL.fullmatch(text):
        raise argparse.ArgumentTypeError("app label: 1-32 of A-Z a-z 0-9 _ -")
    return text


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--app", required=True, type=_app_label, help="an opaque label")
    parser.add_argument("--out", required=True, type=Path, help="a directory that does not exist")
    args = parser.parse_args(argv)
    if args.out.exists():
        parser.error("out_exists: --out must be a new directory")
    if sys.platform != "win32":
        sys.stdout.write(json.dumps({"skipped": "windows only"}) + "\n")
        return 0
    args.out.mkdir(parents=True)
    return _run(args.app, args.out / OUT_NAME)  # pragma: no cover - live


class _Win32:  # pragma: no cover - live, Windows only
    """The user32 and kernel32 calls the probe makes: registered hotkeys and their messages, the
    foreground window, the cursor position, the last input time and the tick count. Reads only."""

    def __init__(self) -> None:
        import ctypes  # noqa: PLC0415 - Windows only
        from ctypes import wintypes  # noqa: PLC0415

        class LastInput(ctypes.Structure):
            _fields_ = (("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD))

        self._ctypes = ctypes
        self._wintypes = wintypes
        self._last_input = LastInput
        u = ctypes.WinDLL("user32", use_last_error=True)
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        u.RegisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT)
        u.RegisterHotKey.restype = wintypes.BOOL
        u.UnregisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int)
        u.UnregisterHotKey.restype = wintypes.BOOL
        u.PeekMessageW.argtypes = (
            ctypes.POINTER(wintypes.MSG),
            wintypes.HWND,
            wintypes.UINT,
            wintypes.UINT,
            wintypes.UINT,
        )
        u.PeekMessageW.restype = wintypes.BOOL
        u.GetForegroundWindow.argtypes = ()
        u.GetForegroundWindow.restype = wintypes.HWND
        u.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)
        u.GetCursorPos.restype = wintypes.BOOL
        u.GetLastInputInfo.argtypes = (ctypes.POINTER(LastInput),)
        u.GetLastInputInfo.restype = wintypes.BOOL
        k.GetTickCount.argtypes = ()
        k.GetTickCount.restype = wintypes.DWORD
        self._u, self._k = u, k

    def register(self, hotkey_id: int, vk: int) -> bool:
        mods = MOD_CONTROL | MOD_ALT | MOD_NOREPEAT
        return bool(self._u.RegisterHotKey(None, hotkey_id, mods, vk))

    def unregister(self, hotkey_id: int) -> None:
        self._u.UnregisterHotKey(None, hotkey_id)

    def hotkey(self) -> int | None:
        """The id of one pending `WM_HOTKEY` of this thread, removed from the queue; None."""
        msg = self._wintypes.MSG()
        found = self._u.PeekMessageW(self._ctypes.byref(msg), None, WM_HOTKEY, WM_HOTKEY, PM_REMOVE)
        return int(msg.wParam) if found else None

    def foreground(self) -> int:
        return int(self._u.GetForegroundWindow() or 0)

    def cursor(self) -> tuple[int, int] | None:
        point = self._wintypes.POINT()
        if not self._u.GetCursorPos(self._ctypes.byref(point)):
            return None
        return int(point.x), int(point.y)

    def last_input(self) -> int | None:
        info = self._last_input()
        info.cbSize = self._ctypes.sizeof(self._last_input)
        if not self._u.GetLastInputInfo(self._ctypes.byref(info)):
            return None
        return int(info.dwTime) & TICK_MASK

    def tick(self) -> int:
        return int(self._k.GetTickCount()) & TICK_MASK


class _Live:  # pragma: no cover - live, Windows only
    """UIA reads on this (MTA) thread: the bound window's full read as the v2 loop reads it,
    and live reads of single elements by RuntimeId on one read (never a secure field)."""

    def __init__(self) -> None:
        from steerai.loop2.live_world import UiaElements, WindowsPlatform  # noqa: PLC0415

        self._platform = WindowsPlatform()
        self._platform.dpi_aware()
        self._client, bindings = self._platform.uia()
        self._observe = self._platform.observer(self._client, time.monotonic, time.sleep)
        self._facts = self._platform.facts(self._client)
        self._elements = UiaElements(self._client, bindings)
        self._key = secrets.token_bytes(32)

    def close(self) -> None:
        self._platform.release_com()

    def identity(self, hwnd: int) -> Any:  # Any: WindowIdentity | None, compared only
        return self._platform.window_identity(hwnd)

    def read(self, hwnd: int) -> Observed:
        from steerai.world.observe2 import read_observed  # noqa: PLC0415

        snapshot = self._observe(hwnd)
        return read_observed(
            snapshot,
            self._facts,
            key=self._key,
            windows=lambda: self._platform.windows(snapshot.pid),
            page_facts=top_document(snapshot) is not None,
        )

    def at_point(self, point: tuple[int, int]) -> RuntimeId:
        return tuple(self._client.runtime_id_at(*point))

    def _handle(self, observed: Observed, runtime_id: RuntimeId) -> Any:  # Any: a COM element
        snapshot = observed.snapshot
        hits = [
            i for i, e in enumerate(snapshot.elements) if runtime_id and e.runtime_id == runtime_id
        ]
        if len(hits) != 1 or len(snapshot.handles) != len(snapshot.elements):
            return None
        found = snapshot.elements[hits[0]]
        if found.secure or found.id in snapshot.unread_secure:
            return None
        return snapshot.handles[hits[0]]

    def _read(
        self, observed: Observed, runtime_id: RuntimeId, read: Callable[[Any], T]
    ) -> T | None:
        handle = self._handle(observed, runtime_id)
        if handle is None:
            return None
        try:
            return read(handle)
        except (SteerError, OSError):  # a COM failure is unread (its code is not page text)
            return None

    def value(self, observed: Observed, runtime_id: RuntimeId) -> str | None:
        return self._read(observed, runtime_id, self._elements.value)

    def filled(self, observed: Observed, runtime_id: RuntimeId) -> bool | None:
        from steerai.world.model import normalise_name  # noqa: PLC0415

        text = self.value(observed, runtime_id)
        return None if text is None else bool(normalise_name(text))

    def patterns(self, observed: Observed, runtime_id: RuntimeId) -> frozenset[str] | None:
        return self._read(observed, runtime_id, self._elements.acting_patterns)

    def editable(self, observed: Observed, composer: RuntimeId) -> bool | None:
        """[V2.128]: `focus_hit.editable_target` on the composer, every fact read live."""
        from steerai.loop2.focus_hit import editable_target  # noqa: PLC0415

        element = _by_rid(observed.snapshot, composer)
        if element is None:
            return None
        live = self

        class Reads:
            def read_patterns(self, e: Element) -> frozenset[str] | None:
                return live.patterns(observed, e.runtime_id)

            def read_editable(self, e: Element) -> bool | None:
                return live._read(observed, e.runtime_id, live._elements.value_editable)

            def read_has_text(self, e: Element) -> bool | None:
                return live._read(observed, e.runtime_id, live._elements.text_pattern)

            def read_live_parent(self, e: Element) -> tuple[int, ...] | None:
                return live._read(observed, e.runtime_id, live._elements.raw_parent)

        return editable_target(element, observed.snapshot, Reads())


@dataclass
class _Taken:
    tick: int
    observed: Observed | None
    filled: bool | None
    patterns: dict[RuntimeId, frozenset[str] | None]
    error: str | None = None


class _Probe:  # pragma: no cover - live, Windows only
    """The hotkeys' state machine for one send at a time; every step's exception is a token."""

    def __init__(self, live: _Live, win: _Win32, app: str, sink: IO[str]) -> None:
        self._live, self._win, self._app, self._sink = live, win, app, sink
        self.sends = 0
        self._reset()

    def _reset(self) -> None:
        self._hwnd = 0
        self._identity: Any = None  # Any: WindowIdentity, compared only
        self._empty: Observed | None = None
        self._composer: RuntimeId = ()
        self._before: Observed | None = None
        self._text: str | None = None
        self._editable: bool | None = None
        self._control: ControlMark | None = None
        self._armed_at = 0.0
        self._taken: list[_Taken] = []
        self._input: int | None = None
        self._next = 0.0

    def _status(self, token: str) -> None:
        sys.stderr.write(json.dumps({"send": self.sends + 1, "status": token}) + "\n")

    def _write(self, record: Mapping[str, Any]) -> None:  # Any: JSON tokens and counts
        self._sink.write(json.dumps(record, sort_keys=True) + "\n")
        self._sink.flush()

    def on(self, hotkey: int) -> None:
        steps = {
            HOTKEY_EMPTY: self._on_empty,
            HOTKEY_BEFORE: self._on_before,
            HOTKEY_CONTROL: self._on_control,
        }
        step = steps.get(hotkey)
        if step is None:
            return
        try:
            step()
        except Exception as exc:  # noqa: BLE001 - [V2.137]: a token in the line, never a raise
            self.fail(f"hotkey_failed:{type(exc).__name__}")

    def fail(self, token: str) -> None:
        """One line for this send holding only `token`; the send's state is dropped."""
        self.sends += 1
        line = {"probe": "send_shape", "rules": RULES, "app": self._app, "send": self.sends}
        self._write(line | {"error": token, "verdict": shadow_verdict()})
        self._status(token)
        self._reset()

    def _on_empty(self) -> None:
        self._reset()
        hwnd = self._win.foreground()
        seen = self._live.read(hwnd)
        focus = seen.focus
        if not focus or _by_rid(seen.snapshot, focus) is None:
            self._status("composer_not_focused")
            return
        self._hwnd, self._identity = hwnd, self._live.identity(hwnd)
        self._empty, self._composer = seen, focus
        self._status("empty_recorded")

    def _on_before(self) -> None:
        if self._empty is None or self._before is not None:
            self._status("press_1_first")
            return
        if (
            self._win.foreground() != self._hwnd
            or self._live.identity(self._hwnd) != self._identity
        ):
            self.fail("window_changed")
            return
        seen = self._live.read(self._hwnd)
        if _by_rid(seen.snapshot, self._composer) is None:
            self.fail("composer_not_in_before")
            return
        self._before = seen
        self._text = self._live.value(seen, self._composer)
        self._editable = self._live.editable(seen, self._composer)
        self._armed_at = time.monotonic()
        self._status("armed_send_now")

    def _on_control(self) -> None:
        if self._before is None:
            self._status("press_2_first")
            return
        point = self._win.cursor()
        seen = self._live.read(self._hwnd)
        control = () if point is None else self._live.at_point(point)
        values = {
            f.runtime_id: self._live.filled(seen, f.runtime_id)
            for f in scope_fields_of(seen, self._composer, control)
            if f.role != "Document" and not f.secure
        }
        self._control = ControlMark(observed=seen, control=control, values=values)
        self._status("control_recorded")

    def tick(self) -> None:
        """While armed: one read every `READ_EVERY_S`; reads older than the last input are
        dropped; 10 s of quiet after an input ends the send."""
        if self._before is None:
            return
        now = time.monotonic()
        if now - self._armed_at > ARMED_CAP_S:
            self.fail("no_quiet_window")
            return
        if now < self._next:
            return
        self._next = now + READ_EVERY_S
        last = self._win.last_input()
        if last is not None and last != self._input:
            self._input = last
            self._taken = [t for t in self._taken if (t.tick - last) & TICK_MASK < 2**31]
        self._taken.append(self._take())
        if self._input is not None and (self._win.tick() - self._input) & TICK_MASK >= WINDOW_MS:
            self._finish(self._input)

    def _take(self) -> _Taken:
        tick = self._win.tick()
        try:
            seen = self._live.read(self._hwnd)
        except Exception as exc:  # noqa: BLE001 - [V2.137]: a failed read is a token
            return _Taken(tick, None, None, {}, error=f"read_failed:{type(exc).__name__}")
        before, text = self._before, self._text
        found = (
            []
            if before is None or text is None
            else equal_new(before.snapshot, seen.snapshot, text)
        )
        patterns = {
            e.runtime_id: self._live.patterns(seen, e.runtime_id) for e in found[:MAX_BUBBLES]
        }
        return _Taken(tick, seen, self._live.filled(seen, self._composer), patterns)

    def _finish(self, sent: int) -> None:
        if self._empty is None or self._before is None:
            return
        afters = [
            After(
                at_ms=(t.tick - sent) & TICK_MASK,
                observed=t.observed,
                composer_filled=t.filled,
                patterns=t.patterns,
                error=t.error,
            )
            for t in self._taken
            if (t.tick - sent) & TICK_MASK <= WINDOW_MS
        ]
        reads = SendReads(
            app=self._app,
            empty=self._empty,
            composer=self._composer,
            before=self._before,
            text=self._text,
            afters=afters,
            control=self._control,
            composer_editable=self._editable,
        )
        self.sends += 1
        self._write({"send": self.sends, **record_send(reads)})
        self._status("recorded")
        self._reset()


def _run(app: str, path: Path) -> int:  # pragma: no cover - live, Windows only
    win = _Win32()
    registered: list[int] = []
    try:
        for hotkey, vk in HOTKEYS.items():
            if not win.register(hotkey, vk):
                sys.stderr.write(json.dumps({"error": "hotkey_taken", "key": chr(vk)}) + "\n")
                return 1
            registered.append(hotkey)
        live = _Live()
        try:
            with path.open("x", encoding="utf-8") as sink:
                probe = _Probe(live, win, app, sink)
                sys.stderr.write(json.dumps({"status": "ready"}) + "\n")
                while (pressed := win.hotkey()) != HOTKEY_QUIT:
                    if pressed is not None:
                        probe.on(pressed)
                    try:
                        probe.tick()
                    except Exception as exc:  # noqa: BLE001 - [V2.137]: a token, never a raise
                        probe.fail(f"tick_failed:{type(exc).__name__}")
                    time.sleep(PUMP_S)
        finally:
            live.close()
    except KeyboardInterrupt:
        sys.stderr.write(json.dumps({"status": "interrupted"}) + "\n")
    finally:
        for hotkey in registered:
            win.unregister(hotkey)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
