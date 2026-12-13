"""The #561 tester's own chat pages and cases for the strict send verdict, ported: pages built
apart from the builder's fixture (`test_invariants_send_verdict.py`), proving, refusing and
malformed cases. The pattern reads carry each element's own role and name, as the live port
reads them in the same call ([V2.176], [V2.188] SV-09)."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping, Sequence
from functools import partial
from typing import Literal

from steerai.loop2.claims import CommitRecord, Phase, Sent, composer_digest
from steerai.loop2.loop import PatternRead, RawValueRead
from steerai.loop2.send_verdict import SendVerdict, send_verdict
from steerai.loop2.task import GoalSpan
from steerai.world.effects import EffectReport, Observed, ValueFact, observe, poll_tier
from steerai.world.elements import Element
from steerai.world.landmarks import Landmark
from steerai.world.model import Snapshot
from steerai.world.watch import HeldWatch, HoldRead

GOAL = "please say good morning team now"
SPAN = GoalSpan.of(GOAL, 11, 28)
"""`good morning team`."""
GUARD = 5000
URL = "https://chat.invalid/t/1"

R = tuple[int, ...]
Row = tuple[str, str, str, R, str | None]
"""(key, role, name, RuntimeId, parent key)."""
Tier = Literal["poll", "full"]

DOC: R = (9, 1)
MAIN: R = (9, 10)
ASIDE: R = (9, 60)
THREAD: R = (9, 20)
FORM: R = (9, 30)
EDIT: R = (9, 32)
SEND: R = (9, 34)
LANDMARKS: dict[R, Landmark] = {
    MAIN: Landmark(kind="main", runtime_id=MAIN),
    ASIDE: Landmark(kind="custom", runtime_id=ASIDE),
}

HEAD: list[Row] = [
    ("doc", "Document", "Chat app", DOC, None),
    ("side", "Group", "Sidebar", (9, 2), "doc"),
    ("sidet", "Text", "Contacts", (9, 3), "side"),
    ("main", "Group", "Main", MAIN, "doc"),
    ("title", "Text", "Alice", (9, 11), "main"),
]
OLD_GROUPS: list[Row] = [
    ("thread", "List", "Thread", THREAD, "main"),
    ("m1", "Group", "", (9, 21), "thread"),
    ("m1t", "Text", "hi", (9, 22), "m1"),
    ("m2", "Group", "", (9, 23), "thread"),
    ("m2t", "Text", "how are you", (9, 24), "m2"),
    ("m3", "Group", "", (9, 25), "thread"),
    ("m3t", "Text", "fine", (9, 26), "m3"),
]
OLD_ITEMS: list[Row] = [
    ("thread", "List", "Thread", THREAD, "main"),
    ("m1", "ListItem", "hi", (9, 21), "thread"),
    ("m2", "ListItem", "how are you", (9, 23), "thread"),
    ("m3", "ListItem", "fine", (9, 25), "thread"),
]
BUBBLE: list[Row] = [
    ("b", "Group", "", (9, 27), "thread"),
    ("bt", "Text", SPAN.text, (9, 28), "b"),
]
ITEM: list[Row] = [("b", "ListItem", SPAN.text, (9, 27), "thread")]
HINT: list[Row] = [("hint", "Text", "Aa", (9, 33), "edit")]
HINT_BACK: list[Row] = [("hint", "Text", "Aa", (9, 40), "edit")]


def composer(hint: Sequence[Row] = (), *, present: bool = True) -> list[Row]:
    rows: list[Row] = [
        ("form", "Group", "", FORM, "main"),
        ("label", "Text", "Write a message", (9, 31), "form"),
    ]
    if present:
        rows.append(("edit", "Edit", "Write a message", EDIT, "form"))
        rows.extend(hint)
    rows.append(("send", "Button", "Send", SEND, "form"))
    return rows


def build(rows: Sequence[Row], t: float = 0.0, *, stable: bool = True) -> Snapshot:
    ids: dict[str, int] = {}
    els: list[Element] = []
    for i, (key, role, name, rid, parent) in enumerate(rows, start=1):
        if key in ids:
            raise AssertionError(f"duplicate key {key}")
        ids[key] = i
        pid = None if parent is None else ids[parent]
        depth = 0 if pid is None else els[pid - 1].depth + 1
        els.append(
            Element(
                id=i,
                depth=depth,
                role=role,
                name=name,
                box=(0, 10 * rid[-1], 200, 10 * rid[-1] + 8),
                runtime_id=rid,
                parent_id=pid,
            )
        )
    return Snapshot(
        id=f"t{t}",
        hwnd=0x77,
        process="chat.exe",
        title="Chat",
        taken_at=t,
        elements=els,
        node_count=len(els),
        stable=stable,
    )


def marks(s: Snapshot) -> dict[R, Landmark | None]:
    by = {e.id: e for e in s.elements}
    out: dict[R, Landmark | None] = {}
    for e in s.elements:
        node = by.get(e.parent_id) if e.parent_id is not None else None
        found: Landmark | None = None
        while node is not None:
            if node.runtime_id in LANDMARKS:
                found = LANDMARKS[node.runtime_id]
                break
            node = by.get(node.parent_id) if node.parent_id is not None else None
        out[e.runtime_id] = found
    return out


def full(
    s: Snapshot, *, url: str | None = URL, windows: tuple[int, ...] | None = (0x77,)
) -> Observed:
    return Observed(
        snapshot=s,
        url=url,
        document_url=URL,
        windows=windows,
        landmarks=marks(s),
        aria_roles={},
        headings={},
    )


Read = tuple[Tier, Snapshot | Observed, int]


def hold(
    before: Snapshot,
    reads: Sequence[Read],
    *,
    acted: R,
    stable: bool = True,
    still: bool = False,
    timed_out: bool = True,
    final_report: EffectReport | None = None,
) -> HeldWatch:
    base = full(before)
    kept: list[HoldRead] = []
    for tier, seen, at in reads:
        if isinstance(seen, Observed):
            obs = seen
        else:
            obs = full(seen) if tier == "full" else poll_tier(seen)
        old = base if tier == "full" else poll_tier(before)
        kept.append(HoldRead(tier, observe(old, obs, acted=acted), obs, at))
    if final_report is not None:
        kept[-1] = dataclasses.replace(kept[-1], report=final_report)
    last = kept[-1]
    return HeldWatch(
        last.report,
        last.seen,
        None,
        None,
        timed_out,
        reads=tuple(kept),
        final=len(kept) - 1,
        final_stable=stable,
        still_changing=still,
    )


def inert(
    rid: R,
    role: str = "Text",
    name: str = SPAN.text,
    *,
    invoke: bool | None = False,
    toggle: bool | None = False,
    selection: bool | None = False,
    expand: bool | None = False,
    value: bool | None = False,
) -> PatternRead:
    return PatternRead(
        role=role,
        name=name,
        runtime_id=rid,
        invoke=invoke,
        toggle=toggle,
        selection=selection,
        expand=expand,
        value=value,
    )


def unread(rid: R, prop: str) -> PatternRead:
    """An inert read of the bubble's Text with one property unread."""
    return inert(
        rid,
        invoke=None if prop == "invoke" else False,
        toggle=None if prop == "toggle" else False,
        selection=None if prop == "selection" else False,
        expand=None if prop == "expand" else False,
        value=None if prop == "value" else False,
    )


def on_edit(raw_empty: bool, fact: ValueFact) -> RawValueRead:
    """[V2.196] (3): a value read of the composer, carrying its identity."""
    return RawValueRead(raw_empty, fact, role="Edit", name="Write a message", runtime_id=EDIT)


EMPTY_RAW = on_edit(True, ValueFact(filled=False, digest="d0"))
Patterns = Mapping[R, PatternRead | None]


def page(
    old: Sequence[Row],
    new: Sequence[Row] = (),
    hint: Sequence[Row] = (),
    *,
    present: bool = True,
) -> list[Row]:
    return [*HEAD, *old, *new, *composer(hint, present=present)]


def judge(
    before: Snapshot,
    held: HeldWatch,
    *,
    acted: R | None,
    patterns: Patterns,
    raw: RawValueRead = EMPTY_RAW,
    sent: Sent | Literal["default"] | None = "default",
    phase: Phase = "acting",
    scope_document: R | None = DOC,
    span: GoalSpan = SPAN,
) -> SendVerdict:
    empty = build(page(OLD_GROUPS, hint=HINT))
    if sent == "default":
        sent = Sent(
            field=EDIT,
            span=span,
            read_back=True,
            landmark=MAIN,
            empty_digest=composer_digest(empty, EDIT),
        )
    record = CommitRecord(action_key="k", subgoal="s1", phase=phase, before=before)
    return send_verdict(
        record,
        held,
        sent=sent,
        span=span,
        scope_document=scope_document,
        patterns=patterns,
        raw=raw,
        guard_ms=GUARD,
        acted=acted,
    )


ACTS: dict[str, R] = {"click": SEND, "enter": EDIT}
BEFORE = build(page(OLD_GROUPS))
AFTER = build(page(OLD_GROUPS, BUBBLE), 5.0)
TXT: Patterns = {(9, 28): inert((9, 28))}


def simple(
    before_rows: Sequence[Row],
    after_rows: Sequence[Row],
    *,
    acted: str = "click",
    pats: Patterns | None = None,
    stable: bool = True,
    still: bool = False,
    timed_out: bool = True,
    final_report: EffectReport | None = None,
    raw: RawValueRead = EMPTY_RAW,
    sent: Sent | Literal["default"] | None = "default",
    phase: Phase = "acting",
    scope_document: R | None = DOC,
    span: GoalSpan = SPAN,
) -> SendVerdict:
    """A poll before anything changed, then the final full read at the guard."""
    b = build(before_rows)
    a = build(after_rows, 5.0)
    reads: list[Read] = [("poll", build(before_rows, 1.0), 1000), ("full", a, GUARD)]
    h = hold(
        b,
        reads,
        acted=ACTS[acted],
        stable=stable,
        still=still,
        timed_out=timed_out,
        final_report=final_report,
    )
    return judge(
        b,
        h,
        acted=ACTS[acted],
        patterns=TXT if pats is None else pats,
        raw=raw,
        sent=sent,
        phase=phase,
        scope_document=scope_document,
        span=span,
    )


Case = Callable[[], SendVerdict]
PROVE: dict[str, Case] = {}
REFUSE: dict[str, Case] = {}
MALFORMED: dict[str, Case] = {}
"""What must prove; what must not; malformed inputs that never raise and give closed tokens."""

DIRECT_BEFORE: list[Row] = [
    *HEAD,
    *OLD_GROUPS,
    ("edit", "Edit", "Write a message", EDIT, "main"),
    ("send", "Button", "Send", SEND, "main"),
]
DIRECT_AFTER: list[Row] = [
    *DIRECT_BEFORE[: len(HEAD) + len(OLD_GROUPS)],
    *BUBBLE,
    *DIRECT_BEFORE[-2:],
]


def _multi(act: str) -> SendVerdict:
    mid = build(page(OLD_GROUPS, BUBBLE, HINT_BACK), 2.0)
    reads: list[Read] = [
        ("poll", build(page(OLD_GROUPS), 1.0), 900),
        ("poll", mid, 2000),
        ("full", mid, 3000),
        ("poll", dataclasses.replace(mid, taken_at=4.0), 4000),
        ("full", build(page(OLD_GROUPS, BUBBLE, HINT_BACK), 5.0), 5200),
    ]
    return judge(BEFORE, hold(BEFORE, reads, acted=ACTS[act]), acted=ACTS[act], patterns=TXT)


def _direct(act: str, *, acted_given: bool = True) -> SendVerdict:
    b = build(DIRECT_BEFORE)
    h = hold(b, [("full", build(DIRECT_AFTER, 5.0), GUARD)], acted=ACTS[act])
    return judge(b, h, acted=ACTS[act] if acted_given else None, patterns=TXT)


def _group_text(act: str) -> SendVerdict:
    return simple(page(OLD_GROUPS), page(OLD_GROUPS, BUBBLE), acted=act)


def _listitem(act: str) -> SendVerdict:
    pats: Patterns = {(9, 27): inert((9, 27), "ListItem")}
    return simple(page(OLD_ITEMS), page(OLD_ITEMS, ITEM), acted=act, pats=pats)


def _placeholder_back(act: str) -> SendVerdict:
    return simple(page(OLD_GROUPS), page(OLD_GROUPS, BUBBLE, HINT_BACK), acted=act)


for _act in ACTS:
    PROVE[f"group_text_{_act}"] = partial(_group_text, _act)
    PROVE[f"listitem_{_act}"] = partial(_listitem, _act)
    PROVE[f"placeholder_back_{_act}"] = partial(_placeholder_back, _act)
    PROVE[f"multi_read_{_act}"] = partial(_multi, _act)
    PROVE[f"direct_layout_{_act}"] = partial(_direct, _act)


def _gone_by_final(tier: Tier) -> SendVerdict:
    with_b = build(page(OLD_GROUPS, BUBBLE), 2.0)
    reads: list[Read] = [(tier, with_b, 2000), ("full", build(page(OLD_GROUPS), 5.0), GUARD)]
    return judge(BEFORE, hold(BEFORE, reads, acted=SEND), acted=SEND, patterns=TXT)


REFUSE["bubble_full_read_then_gone_by_final"] = lambda: _gone_by_final("full")
REFUSE["bubble_only_on_a_poll_read"] = lambda: _gone_by_final("poll")
TOAST: list[Row] = [("toast", "Text", SPAN.text, (9, 50), "main")]


def _toast() -> SendVerdict:
    reads: list[Read] = [
        ("poll", build([*HEAD, *TOAST, *OLD_GROUPS, *composer()], 1.0), 1000),
        ("poll", build([*HEAD, *TOAST, *OLD_GROUPS, *BUBBLE, *composer()], 2.0), 2000),
        ("poll", build(page(OLD_GROUPS, BUBBLE), 3.0), 3000),
        ("full", AFTER, GUARD),
    ]
    return judge(BEFORE, hold(BEFORE, reads, acted=SEND), acted=SEND, patterns=TXT)


REFUSE["toast_named_span_in_landmark_2s"] = _toast


def _bubble_role(role: str) -> SendVerdict:
    bubble: list[Row] = [
        ("b", "Group", "", (9, 27), "thread"),
        ("bt", role, SPAN.text, (9, 28), "b"),
    ]
    pats: Patterns = {(9, 28): inert((9, 28), role)}
    return simple(page(OLD_GROUPS), page(OLD_GROUPS, bubble), pats=pats)


def _pattern_unread(prop: str) -> SendVerdict:
    pats: Patterns = {(9, 28): unread((9, 28), prop)}
    return simple(page(OLD_GROUPS), page(OLD_GROUPS, BUBBLE), pats=pats)


for _role in ("Button", "Hyperlink", "Edit", "Custom"):
    REFUSE[f"bubble_role_{_role}"] = partial(_bubble_role, _role)
for _prop in ("invoke", "toggle", "selection", "expand", "value"):
    REFUSE[f"pattern_{_prop}_None"] = partial(_pattern_unread, _prop)
REFUSE["pattern_invoke_True"] = lambda: simple(
    page(OLD_GROUPS), page(OLD_GROUPS, BUBBLE), pats={(9, 28): inert((9, 28), invoke=True)}
)
REFUSE["listitem_selection_True"] = lambda: simple(
    page(OLD_ITEMS),
    page(OLD_ITEMS, ITEM),
    pats={(9, 27): inert((9, 27), "ListItem", selection=True)},
)
ASIDE_ROWS: list[Row] = [
    ("aside", "Group", "Aside", ASIDE, "doc"),
    ("athread", "List", "Other thread", (9, 61), "aside"),
    ("a1", "Group", "", (9, 62), "athread"),
    ("a1t", "Text", "old note", (9, 63), "a1"),
]
REFUSE["bubble_in_second_landmark"] = lambda: simple(
    [*page(OLD_GROUPS), *ASIDE_ROWS],
    [
        *page(OLD_GROUPS),
        *ASIDE_ROWS,
        ("ab", "Group", "", (9, 64), "athread"),
        ("abt", "Text", SPAN.text, (9, 65), "ab"),
    ],
    pats={(9, 65): inert((9, 65))},
)
EMPTY_THREAD: list[Row] = [("thread", "List", "Thread", THREAD, "main")]
REFUSE["existing_container_empty_before"] = lambda: simple(
    page(EMPTY_THREAD), page(EMPTY_THREAD, BUBBLE)
)
NEWC: list[Row] = [
    ("nc", "List", "New thread", (9, 70), "main"),
    ("ncb", "Group", "", (9, 71), "nc"),
    ("ncbt", "Text", SPAN.text, (9, 72), "ncb"),
]
REFUSE["new_named_container"] = lambda: simple(
    page(OLD_GROUPS), page(OLD_GROUPS, NEWC), pats={(9, 72): inert((9, 72))}
)
WRAP: list[Row] = [
    ("w", "Group", "", (9, 73), "thread"),
    ("wb", "Group", "", (9, 74), "w"),
    ("wbt", "Text", SPAN.text, (9, 75), "wb"),
]
REFUSE["new_unnamed_wrapper_inside_thread"] = lambda: simple(
    page(OLD_GROUPS), page(OLD_GROUPS, WRAP), pats={(9, 75): inert((9, 75))}
)
NEWU: list[Row] = [
    ("nu", "Group", "", (9, 76), "main"),
    ("nub", "Group", "", (9, 77), "nu"),
    ("nubt", "Text", SPAN.text, (9, 78), "nub"),
]
REFUSE["new_unnamed_region_in_landmark_not_thread"] = lambda: simple(
    page(OLD_GROUPS), page(OLD_GROUPS, NEWU), pats={(9, 78): inert((9, 78))}
)
SECOND: list[Row] = [
    ("t2c", "List", "Pinned", (9, 80), "main"),
    ("p1", "ListItem", "pinned old", (9, 81), "t2c"),
]
REFUSE["evidence_under_two_containers"] = lambda: simple(
    [*page(OLD_GROUPS), *SECOND],
    [*page(OLD_GROUPS, BUBBLE), *SECOND, ("p2", "ListItem", SPAN.text, (9, 82), "t2c")],
    pats={(9, 28): inert((9, 28)), (9, 82): inert((9, 82), "ListItem")},
)
FORM_THREAD_BEFORE: list[Row] = [
    *HEAD,
    ("form", "Group", "", FORM, "main"),
    ("f1", "Group", "", (9, 35), "form"),
    ("f1t", "Text", "hi", (9, 36), "f1"),
    ("edit", "Edit", "Write a message", EDIT, "form"),
    ("send", "Button", "Send", SEND, "form"),
]
FORM_THREAD_AFTER: list[Row] = [
    *FORM_THREAD_BEFORE[:-2],
    ("fb", "Group", "", (9, 37), "form"),
    ("fbt", "Text", SPAN.text, (9, 38), "fb"),
    *FORM_THREAD_BEFORE[-2:],
]
REFUSE["container_holds_composer"] = lambda: simple(
    FORM_THREAD_BEFORE, FORM_THREAD_AFTER, pats={(9, 38): inert((9, 38))}
)
THREAD_KEYS = {"thread", "m1", "m1t", "m2", "m2t", "m3", "m3t", "b", "bt"}


def _container_gone_mid(tier: Tier) -> SendVerdict:
    rows = [r for r in page(OLD_GROUPS, BUBBLE) if r[0] not in THREAD_KEYS]
    reads: list[Read] = [(tier, build(rows, 2.0), 2000), ("full", AFTER, GUARD)]
    return judge(BEFORE, hold(BEFORE, reads, acted=SEND), acted=SEND, patterns=TXT)


REFUSE["container_gone_mid_poll"] = lambda: _container_gone_mid("poll")
REFUSE["container_gone_mid_full"] = lambda: _container_gone_mid("full")
TWO_TEXT: list[Row] = [
    *BUBBLE,
    ("c", "Group", "", (9, 29), "thread"),
    ("ct", "Text", SPAN.text, (9, 39), "c"),
]
REFUSE["two_bubbles_same_role"] = lambda: simple(
    page(OLD_GROUPS),
    page(OLD_GROUPS, TWO_TEXT),
    pats={(9, 28): inert((9, 28)), (9, 39): inert((9, 39))},
)
GROUP_PLUS_TEXT: list[Row] = [
    ("g", "Group", SPAN.text, (9, 27), "thread"),
    ("c", "Group", "", (9, 29), "thread"),
    ("ct", "Text", SPAN.text, (9, 39), "c"),
]
REFUSE["group_named_span_plus_separate_text"] = lambda: simple(
    page(OLD_GROUPS),
    page(OLD_GROUPS, GROUP_PLUS_TEXT),
    pats={(9, 27): inert((9, 27), "Group"), (9, 39): inert((9, 39))},
)
EXTRA: list[Row] = [("x", "Text", "Delivered", (9, 90), "side")]


def _extra_on(index: int) -> SendVerdict:
    tiers: list[Tier] = ["poll", "full", "poll", "full"]
    ats = [1000, 2500, 4000, GUARD]
    reads: list[Read] = []
    for i, (tier, at) in enumerate(zip(tiers, ats, strict=True)):
        rows = page(OLD_GROUPS, BUBBLE) if i else page(OLD_GROUPS)
        if i == index:
            rows = [*rows, *EXTRA]
        reads.append((tier, build(rows, at / 1000), at))
    return judge(BEFORE, hold(BEFORE, reads, acted=SEND), acted=SEND, patterns=TXT)


for _i, _name in enumerate(["poll0", "full1", "poll2", "full3_final"]):
    REFUSE[f"extra_named_on_read_{_name}"] = partial(_extra_on, _i)
REFUSE["composer_holds_span"] = lambda: simple(
    page(OLD_GROUPS),
    page(OLD_GROUPS, BUBBLE),
    raw=on_edit(False, ValueFact(filled=True, digest="x")),
)
REFUSE["composer_holds_newline"] = lambda: simple(
    page(OLD_GROUPS),
    page(OLD_GROUPS, BUBBLE),
    raw=on_edit(False, ValueFact(filled=False, digest="nl")),
)
REFUSE["composer_unread"] = lambda: simple(
    page(OLD_GROUPS), page(OLD_GROUPS, BUBBLE), raw=RawValueRead(None, None)
)
REFUSE["composer_gone"] = lambda: simple(page(OLD_GROUPS), page(OLD_GROUPS, BUBBLE, present=False))
REFUSE["final_unstable"] = lambda: simple(page(OLD_GROUPS), page(OLD_GROUPS, BUBBLE), stable=False)
REFUSE["still_changing"] = lambda: simple(page(OLD_GROUPS), page(OLD_GROUPS, BUBBLE), still=True)


def _at(ms: int, *, timed_out: bool = True) -> SendVerdict:
    h = hold(BEFORE, [("full", AFTER, ms)], acted=SEND, timed_out=timed_out)
    return judge(BEFORE, h, acted=SEND, patterns=TXT)


REFUSE["final_at_4999"] = lambda: _at(4999)
REFUSE["not_timed_out_at_5000"] = lambda: _at(5000, timed_out=False)


def _report(final: Observed) -> SendVerdict:
    h = hold(BEFORE, [("full", final, GUARD)], acted=SEND)
    return judge(BEFORE, h, acted=SEND, patterns=TXT)


REFUSE["report_unknown_windows_unread"] = lambda: _report(full(AFTER, windows=None))
REFUSE["report_unknown_unstable_snapshot"] = lambda: _report(
    full(build(page(OLD_GROUPS, BUBBLE), 5.0, stable=False))
)
REFUSE["unread_url_fact"] = lambda: _report(full(AFTER, url=None))
NONE_REPORT = EffectReport(
    classes=frozenset({"none"}),
    tokens=frozenset(),
    unread=frozenset(),
    primary="none",
    revealed_root=None,
    carriers=frozenset(),
    stable_after=True,
)
REFUSE["evidence_outside_region_with_none_report"] = lambda: simple(
    page(OLD_GROUPS), page(OLD_GROUPS, BUBBLE), final_report=NONE_REPORT
)
OLD_BUBBLE_TEXT: list[Row] = [*OLD_GROUPS[:-1], ("m3t", "Text", SPAN.text, (9, 26), "m3")]
REFUSE["same_element_in_before"] = lambda: simple(
    page(OLD_BUBBLE_TEXT), page(OLD_BUBBLE_TEXT), pats={(9, 26): inert((9, 26))}
)
REUSED: list[Row] = [("b", "Group", "", (9, 27), "thread"), ("bt", "Text", SPAN.text, (9, 24), "b")]
REFUSE["runtimeid_reused_from_before"] = lambda: simple(
    page(OLD_GROUPS),
    page([r for r in OLD_GROUPS if r[0] not in ("m2", "m2t")], REUSED),
    pats={(9, 24): inert((9, 24))},
)
K_SPAN = GoalSpan.of("say k", 4, 5)
K_OLD: list[Row] = [
    ("thread", "List", "Thread", THREAD, "main"),
    *(
        row
        for i in range(20)
        for row in (
            (f"k{i}", "Group", "", (9, 100 + 2 * i), "thread"),
            (f"k{i}t", "Text", "k", (9, 101 + 2 * i), f"k{i}"),
        )
    ),
]
K_NEW: list[Row] = [("b", "Group", "", (9, 27), "thread"), ("bt", "Text", "k", (9, 28), "b")]


def _k() -> SendVerdict:
    b = build(page(K_OLD))
    h = hold(b, [("full", build(page(K_OLD, K_NEW), 5.0), GUARD)], acted=SEND)
    sent = Sent(field=EDIT, span=K_SPAN, read_back=True, landmark=MAIN, empty_digest=None)
    p: Patterns = {(9, 28): inert((9, 28), name="k")}
    return judge(b, h, acted=SEND, patterns=p, sent=sent, span=K_SPAN)


REFUSE["one_char_span_20_times"] = _k
FOLDS = {
    "casefold": "GOOD MORNING TEAM",
    "zero_width": "good\u200b morning team",
    "whitespace": "good  morning\tteam",
    "nbsp": "good\u00a0morning team",
}


def _fold(shown: str) -> SendVerdict:
    bubble: list[Row] = [("b", "Group", "", (9, 27), "thread"), ("bt", "Text", shown, (9, 28), "b")]
    pats: Patterns = {(9, 28): inert((9, 28), name=shown)}
    return simple(page(OLD_GROUPS), page(OLD_GROUPS, bubble), pats=pats)


for _label, _shown in FOLDS.items():
    REFUSE[f"fold_{_label}"] = partial(_fold, _shown)
FACTS_PROVEN = frozenset(
    {"one_char_span_20_times", "fold_casefold", "fold_zero_width", "fold_whitespace", "fold_nbsp"}
)
"""Recorded facts, not judgements ([V2.188] SV-03/SV-12 and the fold): they prove today."""

MALFORMED.update(
    {
        "missing_pattern_key": lambda: simple(page(OLD_GROUPS), page(OLD_GROUPS, BUBBLE), pats={}),
        "pattern_entry_None": lambda: simple(
            page(OLD_GROUPS), page(OLD_GROUPS, BUBBLE), pats={(9, 28): None}
        ),
        "acted_None": lambda: judge(
            BEFORE, hold(BEFORE, [("full", AFTER, GUARD)], acted=SEND), acted=None, patterns=TXT
        ),
        "acted_None_direct_layout": lambda: _direct("click", acted_given=False),
        "scope_document_None": lambda: simple(
            page(OLD_GROUPS), page(OLD_GROUPS, BUBBLE), scope_document=None
        ),
        "scope_document_unknown": lambda: simple(
            page(OLD_GROUPS), page(OLD_GROUPS, BUBBLE), scope_document=(1, 2, 3)
        ),
        "sent_None": lambda: simple(page(OLD_GROUPS), page(OLD_GROUPS, BUBBLE), sent=None),
        "sent_span_other": lambda: simple(
            page(OLD_GROUPS),
            page(OLD_GROUPS, BUBBLE),
            sent=Sent(EDIT, GoalSpan.of(GOAL, 0, 6), True, MAIN, None),
        ),
        "sent_read_back_None": lambda: simple(
            page(OLD_GROUPS), page(OLD_GROUPS, BUBBLE), sent=Sent(EDIT, SPAN, None, MAIN, None)
        ),
        "sent_landmark_None": lambda: simple(
            page(OLD_GROUPS), page(OLD_GROUPS, BUBBLE), sent=Sent(EDIT, SPAN, True, None, None)
        ),
        "sent_landmark_no_landmark": lambda: simple(
            page(OLD_GROUPS),
            page(OLD_GROUPS, BUBBLE),
            sent=Sent(EDIT, SPAN, True, "no_landmark", None),
        ),
        "record_written": lambda: simple(
            page(OLD_GROUPS), page(OLD_GROUPS, BUBBLE), phase="written"
        ),
        "pattern_key_wrong_rid_value": lambda: simple(
            page(OLD_GROUPS), page(OLD_GROUPS, BUBBLE), pats={(9, 28): inert((1, 1), "Button")}
        ),
        "empty_span": lambda: simple(
            page(OLD_GROUPS), page(OLD_GROUPS, BUBBLE), span=GoalSpan.of(GOAL, 3, 3)
        ),
        "final_landmarks_None": lambda: _report(dataclasses.replace(full(AFTER), landmarks=None)),
    }
)
