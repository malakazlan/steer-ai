"""The effect observer (V2 §6.1 `Delta`, §6.4 `EffectReport`, as amended by [V2.2]; step 2a).

Pure: two observations and what was acted on give a typed report of what changed. No reads, no
model, no decision. A report is never a proof (step 3's verifier owns the tiers, V2 §7.1).

The owner's four conditions ([V2.2], 2026-11-13):
1. `none` means proven nothing changed. A page re-render (`rerendered`) or a removal such as a
   dropdown closing (`dismissed`) is a token, never `none`. A box move alone (`moved`) may be.
2. `unknown`, and any fact in `unread`, is never `none`.
3. `classes` is the full set; `primary` is one class, for logs only.
4. A changed window list is the token `windows_changed`, never `none`.

The scope ([V2.3], the lead's ruling from the step 2a probe): `own_state`, `revealed` and
`content_changed` are computed inside the outermost Document that holds the acted element (for
a key press, the last targeted one); a change outside it, such as a browser tab's name, is the
token `frame_changed`. An element with no Document above it compares the whole window.

The rules reuse v1's: "outside the field" is `loop._new_outside`'s exemption (NE-01/01b), the
top Document is `loop._top_document`'s (NE-13), and `url_param` is `url_query.carries`.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import unicodedata
import urllib.parse
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Literal

from steerai.verify.url_query import carries
from steerai.world.elements import Element
from steerai.world.landmarks import Landmark
from steerai.world.model import TRANSIENT_ROLES, Snapshot, normalise_name
from steerai.world.reads import ReadCost

EffectClass = Literal[
    "none",
    "own_state",
    "revealed",
    "content_changed",
    "navigated",
    "url_changed_in_place",
    "unknown",
    "own_value",
    "focus",
    "dialog_opened",
]
Token = Literal[
    "rerendered",
    "dismissed",
    "moved",
    "title_only",
    "windows_changed",
    "frame_changed",
    "scrolled",
    "unknown:window_changed",
    "unknown:unstable",
    "unknown:minimized",
    "unknown:top_doc_missing_before",
    "unknown:top_doc_missing_after",
]
"""`scrolled` ([V2.18]): the viewport moved inside the scope. Not emitted by the observer until
a probe shows how Chrome exposes it (unmeasured); never a proof signal, never `none`.
[V2.42] (B): every `unknown` carries its cause, `unknown:<branch>`, in the normal report: another
window, an unstable or a minimized after, or a top Document on one side only (every one that
holds). The class stays `unknown`."""
DialogScope = Literal["inside", "outside"]
Unread = Literal["url", "windows", "caps"]
Carrier = Literal["url_param", "url_path", "title", "results", "heading"]

PRECEDENCE: Final[tuple[EffectClass, ...]] = (
    "unknown",
    "navigated",
    "url_changed_in_place",
    "dialog_opened",
    "own_state",
    "own_value",
    "revealed",
    "content_changed",
    "focus",
    "none",
)
"""The order `primary` is chosen in, for logs only (condition 3). The acted element's own change
ranks above `revealed` ([V2.3]): a tree expand or a menu button gives both."""
NOT_OBSERVED: Final = ("focus", "value", "heading", "dialog", "window_opened", "window_closed")
"""Facts v1's effect log never reads ([V2.3]): fixed, never in `unread`, never blocking `none`.
The v2 observe path reads focus, value, headings and dialog roles into `Observed` (2b)."""
DIALOG_ROLES: Final = frozenset({"dialog", "alertdialog"})
"""AriaRoles that open a dialog ([V2.5]); Chrome also maps `role=dialog` to a Window control
(probe #266)."""
MIN_KEY_BYTES: Final = 16
"""The shortest key a value digest accepts."""
PAGE_ROLES: Final = frozenset({"Document", "Pane", "Window"})
"""As `loop._PAGE_ROLES`: a field whose parent is the page is exempt only for its own subtree."""
RERENDER_SIMILARITY: Final = 0.9
"""A replaced top Document whose element names are this similar (multiset) is a re-render."""
MAX_CHAIN: Final = 64
"""Ancestors kept in a re-render key: deeper chains are cut, never followed further."""
MIN_TOKEN_CHARS: Final = 3
"""A single-token text shorter than this gives no title or results carrier (hunter EO-21)."""


@dataclass(frozen=True, slots=True)
class ValueFact:
    """A field's value as [V2.5] allows it to be kept: whether it is filled, and a keyed digest
    for change detection. The text itself is never kept."""

    filled: bool
    digest: str


def value_fact(text: str, *, key: bytes) -> ValueFact:
    """The value fact of `text` under a per-session `key` (HMAC-SHA256): equal texts give equal
    facts within a session, and the digest says nothing without the key. [V2.25] addendum: the
    digest is over `normalise_name`'s fold (NFKC, whitespace collapsed, case kept), so a trimmed
    space is not a different text; only spaces is not filled."""
    if len(key) < MIN_KEY_BYTES:
        raise ValueError("value digest key is too short")
    folded = normalise_name(text)
    digest = hmac.new(key, folded.encode("utf-8"), hashlib.sha256).hexdigest()
    return ValueFact(filled=bool(folded), digest=digest)


Tier = Literal["poll", "full"]


@dataclass(frozen=True, slots=True)
class Observed:
    """One observation and the facts read with it: None is not read, never assumed. The 2b facts
    ([V2.5]) are kept by RuntimeId: the keyboard focus, the acted element's value, the heading
    levels and the AriaRoles read; an element missing from a mapping is not observed."""

    snapshot: Snapshot
    url: str | None = None
    windows: tuple[int, ...] | None = None
    focus: tuple[int, ...] | None = None
    acted_value: ValueFact | None = None
    headings: Mapping[tuple[int, ...], int] | None = None
    aria_roles: Mapping[tuple[int, ...], str] | None = None
    document_url: str | None = None
    """[V2.7] the top Document's URL: identity, scheme and host (`navigated`, error pages)."""
    url_observed: bool = True
    """[V2.7] False when this window has no address bar: the in-place URL is not observed and
    its absence is never `unread`."""
    landmarks: Mapping[tuple[int, ...], Landmark | None] | None = None
    """[V2.13] each element's nearest landmark ancestor, None when it has none; a missing map or
    element is not observed (the query conditions fail closed)."""
    tier: Tier = "full"
    """[V2.10] which read made it: `poll` (the snapshot only) or `full` (every fact). `observe`
    refuses to compare two reads of different tiers."""
    growing: bool = False
    """[V2.31] the page grew while this observation was held (`observe2.hold_still`): it may be
    partial, and the listing header says so. Never read by `observe`."""
    document_since: float | None = None
    """[V2.31] when the top Document (by RuntimeId) of this window was first seen, on the
    caller's monotonic clock (`observe2.DocumentSince`); None when not stamped or no Document.
    Never read by `observe`."""
    young: bool = False
    """[V2.35] (2) the top Document is younger than the load guard (`observe2.YOUNG_S`) at this
    read's completion (stamped with `document_since`): more may arrive. Separate from
    `growing`: a Document's appearance is not growth. Never read by `observe`."""
    read_cost: ReadCost | None = None
    """[V2.34] the reads `observe2.first_observation` or `hold_still` made for this observation,
    by tier; None for a single read. Never read by `observe`."""


def poll_tier(snapshot: Snapshot) -> Observed:
    """[V2.10] a poll-tier read: the snapshot alone, the URL not observed, no other fact read."""
    return Observed(snapshot=snapshot, url_observed=False, tier="poll")


@dataclass(frozen=True, slots=True)
class EffectReport:
    classes: frozenset[EffectClass]
    """The full set (condition 3). Empty only when tokens or unread facts bar `none`."""
    tokens: frozenset[Token]
    unread: frozenset[Unread]
    primary: EffectClass | None
    """One class by `PRECEDENCE`, for logs only; None when `classes` is empty."""
    revealed_root: int | None
    carriers: frozenset[Carrier]
    stable_after: bool
    dialog_scope: DialogScope | None = None
    """[V2.24] where a dialog that opened sits: `inside` the scope Document (anywhere in it, not
    only under the acted element; the whole window when there is no scope Document, [V2.11]
    item 7), `outside` when any dialog is outside it; None when no dialog opened."""


def observe(  # noqa: PLR0913 - keyword-only facts the caller read, each with a safe default
    before: Observed,
    after: Observed,
    *,
    acted: tuple[int, ...] | None = None,
    text: str | None = None,
    scope: tuple[int, ...] | None = None,
    url_fact: bool = True,
) -> EffectReport:
    """What changed from `before` to `after`, the element `acted` on given by RuntimeId; `scope`
    is the last targeted element's RuntimeId, used when nothing was acted on (a key press);
    `url_fact` says a parsable URL was read in this task, so a missing one is unread ([V2.4])."""
    if before.tier != after.tier:
        raise ValueError("tier_mismatch")
    b, a = before.snapshot, after.snapshot
    unread = _unread(before, after, url_fact=url_fact)
    causes = _unknown_causes(b, a)
    if causes:
        return _report({"unknown"}, causes, unread, None, set(), a.stable)
    top_b, top_a = _top_document(b), _top_document(a)
    tokens: set[Token] = set()
    windows_read = before.windows is not None and after.windows is not None
    if windows_read and set(before.windows or ()) != set(after.windows or ()):
        tokens.add("windows_changed")
    in_b, in_a = _scopes(b, a, acted or scope)
    carriers = _carriers(before, after, acted, text, (in_b, in_a))
    classes: set[EffectClass] = set()
    if top_b is not None and top_a is not None and top_b.runtime_id != top_a.runtime_id:
        if _rerendered_page(before, after, top_b, top_a):
            tokens.add("rerendered")
        else:
            return _report({"navigated"}, tokens, unread, None, carriers, a.stable)
    if before.url is not None and after.url is not None and before.url != after.url:
        classes.add("url_changed_in_place")
    changes = _changes(b, a, acted, (in_b, in_a), caps_read="caps" not in unread)
    classes |= changes.classes
    dialog_classes, dialog_scope = _dialogs(changes.appeared, after.aria_roles, in_a)
    classes |= dialog_classes
    tokens |= changes.tokens
    classes |= _own_facts(before, after, acted)
    if b.title != a.title and not classes and not changes.tokens - {"moved", "frame_changed"}:
        tokens.add("title_only")
    if not classes and not (tokens - {"moved"}) and not unread:
        classes.add("none")
    return _report(
        classes,
        tokens,
        unread,
        changes.revealed_root,
        carriers,
        a.stable,
        dialog_scope=dialog_scope,
    )


# ---- element changes ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Changes:
    classes: frozenset[EffectClass]
    tokens: frozenset[Token]
    revealed_root: int | None
    appeared: tuple[Element, ...] = ()
    """Every element that appeared (re-render pairs dropped), inside the scope or not."""


def _own_facts(
    before: Observed, after: Observed, acted: tuple[int, ...] | None
) -> set[EffectClass]:
    """`own_value` and `focus`, each only when read on both sides ([V2.5]: absent is not false)."""
    out: set[EffectClass] = set()
    values = before.acted_value, after.acted_value
    if acted and values[0] is not None and values[1] is not None and values[0] != values[1]:
        out.add("own_value")
    if before.focus is not None and after.focus is not None and before.focus != after.focus:
        out.add("focus")
    return out


def _dialogs(
    appeared: Sequence[Element],
    aria: Mapping[tuple[int, ...], str] | None,
    scope: set[int] | None,
) -> tuple[set[EffectClass], DialogScope | None]:
    """`dialog_opened` on a new Window control or an AriaRole of dialog or alertdialog, anywhere
    in the window; inside the scope it comes with `revealed` ([V2.5]). With it, where the
    dialogs sit ([V2.24]): `outside` when any is outside the scope, else `inside`."""
    dialogs = [
        e
        for e in appeared
        if e.role == "Window" or (aria is not None and aria.get(e.runtime_id) in DIALOG_ROLES)
    ]
    if not dialogs:
        return set(), None
    where: DialogScope = "inside" if all(_inside(e, scope) for e in dialogs) else "outside"
    if any(_inside(e, scope) for e in dialogs):
        return {"dialog_opened", "revealed"}, where
    return {"dialog_opened"}, where


def _changes(
    before: Snapshot,
    after: Snapshot,
    acted: tuple[int, ...] | None,
    scopes: tuple[set[int] | None, set[int] | None],
    *,
    caps_read: bool,
) -> _Changes:
    b_elems, a_elems, b_by, a_by, appeared, gone, rerendered = _appeared_gone(before, after)
    same = {rid for rid in b_by.keys() & a_by.keys() if b_by[rid].role == a_by[rid].role}
    in_a = scopes[1]
    classes: set[EffectClass] = set()
    tokens: set[Token] = set()
    every = tuple(appeared)
    appeared, gone, inside_changed, frame = _split(b_elems, a_elems, appeared, gone, scopes)
    classes |= {"content_changed"} if inside_changed else set()
    tokens |= {"frame_changed"} if frame else set()
    if rerendered:
        tokens.add("rerendered")
    acted_after = a_by.get(acted) if acted else None
    acted_before = b_by.get(acted) if acted else None
    exempt = _exemption(after, acted_after)
    under_acted = set() if acted_after is None else _under(after, acted_after.id)
    revealed = [e for e in appeared if e.id in under_acted and e.id != acted_after.id]  # type: ignore[union-attr]  # under_acted is empty when acted_after is None
    gained_expanded = (
        caps_read
        and acted_before is not None
        and acted_after is not None
        and "expanded" in acted_after.caps
        and "expanded" not in acted_before.caps
    )
    root = _outermost(revealed)
    if revealed or gained_expanded:
        classes.add("revealed")
    revealed_ids = set() if root is None else _under(after, root)
    for rid in same:
        old, new = b_by[rid], a_by[rid]
        fields = _changed_fields(old, new, caps_read=caps_read)
        if not fields:
            continue
        if rid == acted:
            own = fields - {"box"} == {"caps"}  # an expand may grow its own box
            if own and normalise_name(old.name) == normalise_name(new.name):
                classes.add("own_state")
            elif fields != {"box"}:
                classes.add("content_changed")
            continue
        if fields == {"box"}:
            tokens.add("moved")
        elif not _inside(new, in_a):
            tokens.add("frame_changed")
        elif new.id not in exempt and new.id not in revealed_ids:
            classes.add("content_changed")
    revealed_set = {e.id for e in revealed}
    outside = [
        e
        for e in appeared
        if e.id not in exempt and e.id not in revealed_ids and e.id not in revealed_set
    ]
    if outside:
        classes.add("content_changed")
    if gone:
        tokens.add("dismissed")
    return _Changes(frozenset(classes), frozenset(tokens), root, every)


def _changed_fields(old: Element, new: Element, *, caps_read: bool) -> set[str]:
    fields = set()
    if old.name != new.name:
        fields.add("name")
    if old.enabled != new.enabled:
        fields.add("enabled")
    if old.box != new.box:
        fields.add("box")
    if old.offscreen != new.offscreen:
        fields.add("offscreen")
    if caps_read and set(old.caps) != set(new.caps):
        fields.add("caps")
    return fields


def _chains(snapshot: Snapshot) -> Callable[[Element], tuple[tuple[str, str], ...]]:
    """Each element's ancestors as (role, normalised name), nearest first, at most
    `MAX_CHAIN`, memoised per snapshot and iterative: linear in nodes (hunter EO-29), never
    deep recursion, and a parent cycle in a hostile tree ends at the first repeat."""
    by_id = {e.id: e for e in snapshot.elements}
    memo: dict[int, tuple[tuple[str, str], ...]] = {}

    def chain_of(element: Element) -> tuple[tuple[str, str], ...]:
        out: list[tuple[str, str]] = []
        seen: set[int] = set()
        parent_id = element.parent_id
        while parent_id is not None and parent_id in by_id and len(out) < MAX_CHAIN:
            if parent_id in memo:
                out.extend(memo[parent_id])
                break
            if parent_id in seen:
                break
            seen.add(parent_id)
            parent = by_id[parent_id]
            out.append((parent.role, normalise_name(parent.name)))
            parent_id = parent.parent_id
        chain = tuple(out[:MAX_CHAIN])
        if element.id in by_id:
            memo[element.id] = ((element.role, normalise_name(element.name)), *chain)[:MAX_CHAIN]
        return chain

    return chain_of


def _appeared_gone(
    before: Snapshot, after: Snapshot
) -> tuple[
    list[Element],
    list[Element],
    dict[tuple[int, ...], Element],
    dict[tuple[int, ...], Element],
    list[Element],
    list[Element],
    bool,
]:
    """The observer's one comparison of two snapshots: the non-transient elements of each, each
    side by RuntimeId, what appeared and what went (an element keeping its RuntimeId and role is
    the same), with re-render pairs dropped ([V2.2] §6.1), and whether any was paired."""
    b_elems = [e for e in before.elements if e.role not in TRANSIENT_ROLES]
    a_elems = [e for e in after.elements if e.role not in TRANSIENT_ROLES]
    b_by = {e.runtime_id: e for e in b_elems if e.runtime_id}
    a_by = {e.runtime_id: e for e in a_elems if e.runtime_id}
    same = {rid for rid in b_by.keys() & a_by.keys() if b_by[rid].role == a_by[rid].role}
    appeared = [e for e in a_elems if e.runtime_id and e.runtime_id not in same]
    gone = [e for e in b_elems if e.runtime_id and e.runtime_id not in same]
    appeared, gone, rerendered = _pair_rerenders(before, after, appeared, gone)
    return b_elems, a_elems, b_by, a_by, appeared, gone, rerendered


@dataclass(frozen=True, slots=True)
class ListingDelta:
    """[V2.56]: what the listing marks between the observation the model last saw and this one:
    `new` (appeared; a re-render pair is not new) and `changed` (role, folded name, or a state
    token changed; never position or the offscreen flag), by RuntimeId. `states_read` is False
    when either side's state tokens were not read: no state change is then claimed."""

    new: frozenset[tuple[int, ...]]
    changed: frozenset[tuple[int, ...]]
    states_read: bool


def listing_delta(before: Observed, after: Observed) -> ListingDelta | None:
    """[V2.56] with the observer's own comparison (`_appeared_gone`). It compares only when each
    side has exactly one top Document with the same non-empty RuntimeId, or neither side has a
    Document; otherwise (a replaced Document, several roots, an unread RuntimeId, one side
    without) there is no comparison (#359 review (3)) and None."""
    tops_b, tops_a = _top_documents(before.snapshot), _top_documents(after.snapshot)
    same_one = (
        len(tops_b) == 1
        and len(tops_a) == 1
        and bool(tops_b[0].runtime_id)
        and tops_b[0].runtime_id == tops_a[0].runtime_id
    )
    if not same_one and (tops_b or tops_a):
        return None
    _b, _a, b_by, a_by, appeared, _gone, _paired = _appeared_gone(before.snapshot, after.snapshot)
    states_read = before.snapshot.caps_read and after.snapshot.caps_read
    changed = {
        rid
        for rid in b_by.keys() & a_by.keys()
        if b_by[rid].role != a_by[rid].role
        or normalise_name(b_by[rid].name) != normalise_name(a_by[rid].name)
        or (states_read and b_by[rid].caps != a_by[rid].caps)
    }
    new = {e.runtime_id for e in appeared if e.runtime_id not in b_by}
    return ListingDelta(frozenset(new), frozenset(changed), states_read)


def _pair_rerenders(
    before: Snapshot, after: Snapshot, appeared: list[Element], gone: list[Element]
) -> tuple[list[Element], list[Element], bool]:
    """Drop appeared/gone pairs with the same role, normalised name and ancestor chain: a
    re-render, never an appearance ([V2.2] §6.1)."""
    chain_before, chain_after = _chains(before), _chains(after)
    pool: dict[tuple[object, ...], list[Element]] = {}
    for element in gone:
        key = (element.role, normalise_name(element.name), chain_before(element))
        pool.setdefault(key, []).append(element)
    kept: list[Element] = []
    paired = False
    for element in appeared:
        key = (element.role, normalise_name(element.name), chain_after(element))
        if pool.get(key):
            pool[key].pop()
            paired = True
        else:
            kept.append(element)
    left = [e for group in pool.values() for e in group]
    return kept, left, paired


def _anonymous(
    elements: Sequence[Element], scope: set[int] | None, *, outside: bool = False
) -> Counter[tuple[str, str]]:
    """Elements without a RuntimeId inside the scope (or outside it), as a multiset: a change
    among them is a change."""
    return Counter(
        (e.role, normalise_name(e.name))
        for e in elements
        if not e.runtime_id and _inside(e, scope) != outside
    )


def _split(
    b_elems: Sequence[Element],
    a_elems: Sequence[Element],
    appeared: list[Element],
    gone: list[Element],
    scopes: tuple[set[int] | None, set[int] | None],
) -> tuple[list[Element], list[Element], bool, bool]:
    """The appeared and gone elements inside the scope; whether the anonymous elements inside
    it changed; whether anything outside it appeared, went or changed among the anonymous."""
    in_b, in_a = scopes
    inside_changed = _anonymous(b_elems, in_b) != _anonymous(a_elems, in_a)
    frame = (
        _anonymous(b_elems, in_b, outside=True) != _anonymous(a_elems, in_a, outside=True)
        or any(not _inside(e, in_a) for e in appeared)
        or any(not _inside(e, in_b) for e in gone)
    )
    return (
        [e for e in appeared if _inside(e, in_a)],
        [e for e in gone if _inside(e, in_b)],
        inside_changed,
        frame,
    )


def _inside(element: Element, scope: set[int] | None) -> bool:
    return scope is None or element.id in scope


def _scope_document(snapshot: Snapshot, rid: tuple[int, ...]) -> Element | None:
    """The outermost Document at or above the element with RuntimeId `rid`; None when there is
    no such element or no Document above it. Iterative, and a parent cycle ends at a repeat."""
    by_id = {e.id: e for e in snapshot.elements}
    element = next((e for e in snapshot.elements if e.runtime_id == rid), None)
    found: Element | None = None
    seen: set[int] = set()
    while element is not None and element.id not in seen:
        seen.add(element.id)
        if element.role == "Document":
            found = element
        element = by_id.get(element.parent_id) if element.parent_id is not None else None
    return found


def _scopes(
    before: Snapshot, after: Snapshot, rid: tuple[int, ...] | None
) -> tuple[set[int] | None, set[int] | None]:
    """The ids inside the scope Document on each side ([V2.3]); None, the whole window, when
    there is no target, no Document above it, or no Document after in its place (the same
    RuntimeId, or the new top Document when the scope was the top one)."""
    if not rid:
        return None, None
    doc_b = _scope_document(before, rid)
    if doc_b is None:
        return None, None
    doc_a = _scope_document(after, rid) or next(
        (e for e in after.elements if e.runtime_id == doc_b.runtime_id and e.role == "Document"),
        None,
    )
    top_b = _top_document(before)
    if doc_a is None and top_b is not None and top_b.id == doc_b.id:
        doc_a = _top_document(after)  # the page that replaced it (a navigation)
    if doc_a is None:
        return None, None
    return _under(before, doc_b.id), _under(after, doc_a.id)


def _exemption(after: Snapshot, acted: Element | None) -> set[int]:
    """`loop._new_outside`'s exemption: the acted field's nearest container (its parent and
    everything under it), or its own subtree when that parent is the page or missing."""
    if acted is None:
        return set()
    by_id = {e.id: e for e in after.elements}
    parent = by_id.get(acted.parent_id) if acted.parent_id is not None else None
    root = acted.id if parent is None or parent.role in PAGE_ROLES else parent.id
    return _under(after, root)


exemption: Final = _exemption
"""[V2.183] (2): `_exemption` under a public name, the same function (no copy, no change), for
the strict send verdict, which asks where the observer looked away."""


def _under(snapshot: Snapshot, root_id: int) -> set[int]:
    children: dict[int | None, list[int]] = {}
    for element in snapshot.elements:
        children.setdefault(element.parent_id, []).append(element.id)
    found: set[int] = set()
    pending = [root_id]
    while pending:
        current = pending.pop()
        if current not in found:
            found.add(current)
            pending.extend(children.get(current, []))
    return found


def _outermost(elements: Sequence[Element]) -> int | None:
    """The one appeared element no other appeared element contains; None for several."""
    ids = {e.id for e in elements}
    roots = [e.id for e in elements if e.parent_id not in ids]
    return roots[0] if len(roots) == 1 else None


def top_document(snapshot: Snapshot) -> Element | None:
    """The one Document with no Document above it; none or several is None."""
    return _top_document(snapshot)


def _top_document(snapshot: Snapshot) -> Element | None:
    """As `loop._top_document`: the one Document with no Document above it; none or several is
    None."""
    tops = _top_documents(snapshot)
    return tops[0] if len(tops) == 1 else None


def _top_documents(snapshot: Snapshot) -> list[Element]:
    """Every Document with no Document above it, in tree order."""
    by_id = {e.id: e for e in snapshot.elements}
    tops = []
    for element in snapshot.elements:
        if element.role != "Document":
            continue
        parent = by_id.get(element.parent_id) if element.parent_id is not None else None
        while parent is not None and parent.role != "Document":
            parent = by_id.get(parent.parent_id) if parent.parent_id is not None else None
        if parent is None:
            tops.append(element)
    return tops


def _rerendered_page(before: Observed, after: Observed, top_b: Element, top_a: Element) -> bool:
    """A replaced top Document that is the same page: same name, an unchanged read URL and a
    name multiset at least `RERENDER_SIMILARITY` equal ([V2.2] §6.4, hunter EO-10)."""
    if normalise_name(top_b.name) != normalise_name(top_a.name):
        return False
    if before.url is None or after.url is None or before.url != after.url:
        return False
    old = Counter(normalise_name(e.name) for e in before.snapshot.elements)
    new = Counter(normalise_name(e.name) for e in after.snapshot.elements)
    total = max(sum(old.values()), sum(new.values()), 1)
    return sum((old & new).values()) / total >= RERENDER_SIMILARITY


# ---- facts not read and carriers ---------------------------------------------------------------


def _unread(before: Observed, after: Observed, *, url_fact: bool) -> frozenset[Unread]:
    """The facts not read. The URL is one only once the task has read a parsable URL ([V2.4]
    ruling (i)): before that, a window without a URL can still reach `none`."""
    out: set[Unread] = set()
    url_observed = before.url_observed and after.url_observed
    if url_fact and url_observed and (before.url is None or after.url is None):
        out.add("url")
    if before.windows is None or after.windows is None:
        out.add("windows")
    if not (before.snapshot.caps_read and after.snapshot.caps_read):
        out.add("caps")
    return frozenset(out)


def _tokens(text: str) -> list[str]:
    return re.findall(r"\w+", unicodedata.normalize("NFKC", text).casefold())


def words_of_text(text: str) -> list[str]:
    """The observer's token rule, for callers outside the observer (#530): the text's words,
    NFKC-normalised and case-folded, each a run of word characters, in order."""
    return _tokens(text)


def _contains(haystack: str, needle: Sequence[str]) -> bool:
    words = _tokens(haystack)
    n = len(needle)
    return n > 0 and any(words[i : i + n] == list(needle) for i in range(len(words) - n + 1))


def _segments(url: str) -> list[str]:
    path = urllib.parse.urlsplit(url).path
    return [
        " ".join(unicodedata.normalize("NFKC", urllib.parse.unquote(s)).split()).casefold()
        for s in path.split("/")
        if s
    ]


def _carriers(
    before: Observed,
    after: Observed,
    acted: tuple[int, ...] | None,
    text: str | None,
    scopes: tuple[set[int] | None, set[int] | None],
) -> set[Carrier]:
    """Where the action's text now shows that it did not before ([V2.2] §6.4)."""
    if not text:
        return set()
    needle = _tokens(text)
    if not needle:
        return set()
    out: set[Carrier] = set()
    if before.url is not None and after.url is not None:
        if carries(after.url, text) and not carries(before.url, text):
            out.add("url_param")
        folded = " ".join(unicodedata.normalize("NFKC", text).split()).casefold()
        if folded in _segments(after.url) and folded not in _segments(before.url):
            out.add("url_path")
    if len(needle) == 1 and len(needle[0]) < MIN_TOKEN_CHARS:
        return out
    b, a = before.snapshot, after.snapshot
    if _contains(a.title, needle) and not _contains(b.title, needle):
        out.add("title")
    if _heading_carrier(before, after, needle, scopes):
        out.add("heading")
    if _results_carrier(b, a, acted, needle, scopes):
        out.add("results")
    return out


CarrierHeld = tuple[Carrier, bool, bool | None]
"""[V2.67] D: a carrier, whether it holds the text on the after read, and whether it held it
on the before read (None: that side unread)."""


def carrier_facts(
    before: Observed, after: Observed, *, acted: tuple[int, ...] | None, text: str
) -> tuple[CarrierHeld, ...]:
    """[V2.67] D: each carrier's two halves, from the helpers `_carriers` uses (whose rule is
    held after and not before): the proof trace names which half failed. `results` counts only
    rows absent before (the observer's own rule), so its before half is False when it holds and
    unread otherwise. Never on `observe`'s path."""
    needle = _tokens(text)
    if not needle:
        return ()
    out: list[CarrierHeld] = []
    if after.url is not None:
        was = None if before.url is None else carries(before.url, text)
        out.append(("url_param", carries(after.url, text), was))
        folded = " ".join(unicodedata.normalize("NFKC", text).split()).casefold()
        was_path = None if before.url is None else folded in _segments(before.url)
        out.append(("url_path", folded in _segments(after.url), was_path))
    if len(needle) == 1 and len(needle[0]) < MIN_TOKEN_CHARS:
        return tuple(out)
    b, a = before.snapshot, after.snapshot
    out.append(("title", _contains(a.title, needle), _contains(b.title, needle)))
    scopes = _scopes(b, a, acted)
    if before.headings is not None and after.headings is not None:
        top_a = _top_heading(a, after.headings, scopes[1])
        top_b = _top_heading(b, before.headings, scopes[0])
        held = top_a is not None and _contains(top_a.name, needle)
        out.append(("heading", held, top_b is not None and _contains(top_b.name, needle)))
    new_rows = _results_carrier(b, a, acted, needle, scopes)
    out.append(("results", new_rows, False if new_rows else None))
    return tuple(out)


def _top_heading(
    snapshot: Snapshot, headings: Mapping[tuple[int, ...], int], scope: set[int] | None
) -> Element | None:
    """The scope Document's top-level heading: the first element with the lowest level read."""
    levels = [
        (headings[e.runtime_id], index, e)
        for index, e in enumerate(snapshot.elements)
        if e.runtime_id in headings and _inside(e, scope)
    ]
    return min(levels, key=lambda row: (row[0], row[1]))[2] if levels else None


def _heading_carrier(
    before: Observed,
    after: Observed,
    needle: Sequence[str],
    scopes: tuple[set[int] | None, set[int] | None],
) -> bool:
    """The top-level heading carries the text and did not before ([V2.5]: new or changed since
    the before, or the Document replaced); headings not read on both sides carry nothing."""
    if before.headings is None or after.headings is None:
        return False
    top_a = _top_heading(after.snapshot, after.headings, scopes[1])
    if top_a is None or not _contains(top_a.name, needle):
        return False
    top_b = _top_heading(before.snapshot, before.headings, scopes[0])
    return top_b is None or not _contains(top_b.name, needle)


def result_elements(
    before: Observed, after: Observed, *, acted: tuple[int, ...] | None, text: str
) -> list[Element]:
    """The elements the `results` carrier rests on (§6.4), for a verifier that must apply its own
    exclusions to them ([V2.29] Q1): the same scope, absent-before rule and token threshold as
    `observe`'s carrier, so the two can never disagree."""
    needle = _tokens(text)
    if not needle or (len(needle) == 1 and len(needle[0]) < MIN_TOKEN_CHARS):
        return []
    scopes = _scopes(before.snapshot, after.snapshot, acted)
    return _result_elements(before.snapshot, after.snapshot, acted, needle, scopes)


def _results_carrier(
    b: Snapshot,
    a: Snapshot,
    acted: tuple[int, ...] | None,
    needle: Sequence[str],
    scopes: tuple[set[int] | None, set[int] | None],
) -> bool:
    return bool(_result_elements(b, a, acted, needle, scopes))


def _result_elements(
    b: Snapshot,
    a: Snapshot,
    acted: tuple[int, ...] | None,
    needle: Sequence[str],
    scopes: tuple[set[int] | None, set[int] | None],
) -> list[Element]:
    """The text on an appeared or renamed element inside the scope and outside the acted field's
    exemption, and on no element of the scope before it (an element without a RuntimeId is new
    only by its role and name). A tab name or the address bar is never a result ([V2.3])."""
    in_b, in_a = scopes
    acted_after = next((e for e in a.elements if acted and e.runtime_id == acted), None)
    exempt = _exemption(a, acted_after)
    under = set() if acted_after is None else _under(a, acted_after.id)
    known = {e.runtime_id: e.name for e in b.elements if e.runtime_id}
    if any(
        _contains(e.name, needle)
        for e in b.elements
        if _inside(e, in_b) and not (acted and e.runtime_id == acted)
    ):
        return []
    anonymous_before = _anonymous(b.elements, in_b)
    found: list[Element] = []
    for element in a.elements:
        if not _inside(element, in_a) or element.id in exempt or element.id in under:
            continue
        if not _contains(element.name, needle):
            continue
        if element.runtime_id:
            if known.get(element.runtime_id) != element.name:
                found.append(element)
        elif anonymous_before[(element.role, normalise_name(element.name))] == 0:
            found.append(element)
    return found


def _unknown_causes(b: Snapshot, a: Snapshot) -> set[Token]:
    """[V2.42] (B): why a report is `unknown`, every cause that holds: another window, an
    unstable or a minimized after; else a top Document on one side only. Empty: not unknown."""
    causes: set[Token] = set()
    if b.hwnd != a.hwnd:
        causes.add("unknown:window_changed")
    if not a.stable:
        causes.add("unknown:unstable")
    if a.minimized:
        causes.add("unknown:minimized")
    if causes:
        return causes
    top_b, top_a = _top_document(b), _top_document(a)
    if top_b is None and top_a is not None:
        causes.add("unknown:top_doc_missing_before")
    if top_a is None and top_b is not None:
        causes.add("unknown:top_doc_missing_after")
    return causes


def _report(  # noqa: PLR0913, PLR0917 - the report's fields, one each
    classes: set[EffectClass],
    tokens: set[Token],
    unread: frozenset[Unread],
    revealed_root: int | None,
    carriers: set[Carrier],
    stable_after: bool,
    *,
    dialog_scope: DialogScope | None = None,
) -> EffectReport:
    primary = next((c for c in PRECEDENCE if c in classes), None)
    return EffectReport(
        classes=frozenset(classes),
        tokens=frozenset(tokens),
        unread=unread,
        primary=primary,
        revealed_root=revealed_root,
        carriers=frozenset(carriers),
        stable_after=stable_after,
        dialog_scope=dialog_scope,
    )
