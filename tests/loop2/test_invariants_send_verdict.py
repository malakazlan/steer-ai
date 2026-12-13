"""The strict send verdict as pure functions (packet 4c.4d O2, O8, O9; [V2.104] as amended by
[V2.171] Q-A, Q-B, Q-G, Q-I and [V2.172] (1), (2), (7); [V2.176]): code picks the evidence on
the hold's final full read, and judges every read of the hold for extra effects. No caller in
the runner yet (4c.4d3 wires it); the strict tier's `@stub(4)` marks stay on."""

from __future__ import annotations

import ast
import dataclasses
import inspect
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Literal, get_args

import pytest

from steerai.loop2 import ready
from steerai.loop2 import send_verdict as verdict_module
from steerai.loop2._stub import PENDING
from steerai.loop2.claims import EVIDENCE_ROLES, ClaimToken, CommitRecord, Sent, composer_digest
from steerai.loop2.loop import PatternRead, RawValueRead
from steerai.loop2.send_judge import judge_send
from steerai.loop2.send_verdict import (
    INTERACTIVE,
    SendVerdict,
    pattern_targets,
    pick_evidence,
    send_verdict,
)
from steerai.loop2.task import GoalSpan
from steerai.world.effects import EffectClass, EffectReport, Observed, ValueFact, observe, poll_tier
from steerai.world.elements import Element
from steerai.world.landmarks import Landmark
from steerai.world.model import Snapshot
from steerai.world.watch import SUBMIT_GUARD_S, HeldWatch, HoldRead, watch
from tests.loop2.world_fakes import element, report

REQUEST = "reply ok thanks to the team"
SPAN = GoalSpan.of(REQUEST, 6, 15)
"""`ok thanks`."""
GUARD_MS = round(SUBMIT_GUARD_S * 1000)
URL = "https://example.test/chat"
MAIN = (7, 2)
"""The chat's main landmark, holding the thread and the composer."""

Row = tuple[str, str, str, tuple[int, ...], str | None]
"""(key, role, name, RuntimeId, parent key)."""
Tier = Literal["poll", "full"]

NAV: tuple[Row, ...] = (
    ("doc", "Document", "Chat", (7, 1), None),
    ("nav", "Group", "Chats", (7, 12), "doc"),
    ("navtext", "Text", "Inbox", (7, 13), "nav"),
)
"""The page's frame, before the main landmark in tree order."""
THREAD: tuple[Row, ...] = (
    ("main", "Group", "Conversation", MAIN, "doc"),
    ("thread", "List", "Messages", (7, 3), "main"),
    ("b1", "Group", "", (7, 4), "thread"),
    ("t1", "Text", "hello there", (7, 5), "b1"),
    ("b2", "Group", "", (7, 6), "thread"),
    ("t2", "Text", "see you", (7, 7), "b2"),
)
"""A thread of earlier bubbles: unnamed Groups, each with a Text child."""
BUBBLE: tuple[Row, ...] = (
    ("b3", "Group", "", (7, 30), "thread"),
    ("t3", "Text", "ok thanks", (7, 31), "b3"),
)
"""The send's new bubble at the end of the thread (above the composer)."""
REGION: Row = ("region", "Group", "", (7, 14), "main")
"""The composer's own unnamed container (a form row) below the thread."""
EDIT: Row = ("edit", "Edit", "Message", (7, 9), "region")
"""The composer, named by its own name (no separate label node)."""
HINT: tuple[Row, ...] = (("hint", "Text", "Type a message", (7, 10), "edit"),)
"""The composer's placeholder, present while it is empty."""
HINT_BACK: tuple[Row, ...] = (("hint", "Text", "Type a message", (7, 40), "edit"),)
"""The placeholder back after the send, re-created (a new RuntimeId)."""
FIELD = (7, 9)
SEND = (7, 11)


def build(*parts: Sequence[Row], taken_at: float = 0.0, stable: bool = True) -> Snapshot:
    """A snapshot whose element ids are positional, as a live read assigns them: an element
    inserted earlier in tree order shifts every later id."""
    ids: dict[str, int] = {}
    elements: list[Element] = []
    for index, (key, role, name, rid, parent) in enumerate(
        (row for part in parts for row in part), start=1
    ):
        ids[key] = index
        made = element(index, role, name, rid, None if parent is None else ids[parent])
        box = (0, 10 * rid[-1], 100, 10 * rid[-1] + 8)  # by RuntimeId: nothing moves unasked
        elements.append(dataclasses.replace(made, box=box))
    return Snapshot(
        id=f"s{taken_at}",
        hwnd=0x10,
        process="browser.exe",
        title="Chat",
        taken_at=taken_at,
        elements=elements,
        node_count=len(elements),
        stable=stable,
    )


def landmarks_of(snapshot: Snapshot) -> dict[tuple[int, ...], Landmark | None]:
    """Each element's nearest landmark: the main landmark for its subtree, None elsewhere."""
    by_id = {e.id: e for e in snapshot.elements}
    out: dict[tuple[int, ...], Landmark | None] = {}
    for e in snapshot.elements:
        node: Element | None = by_id.get(e.parent_id) if e.parent_id is not None else None
        mark = None
        walked: set[int] = set()
        while node is not None and node.id not in walked:
            walked.add(node.id)
            if node.runtime_id == MAIN:
                mark = Landmark(kind="main", runtime_id=MAIN)
                break
            node = by_id.get(node.parent_id) if node.parent_id is not None else None
        out[e.runtime_id] = mark
    return out


def full(
    snapshot: Snapshot,
    *,
    url: str | None = URL,
    windows: tuple[int, ...] | None = (16,),
    landmarks: Mapping[tuple[int, ...], Landmark | None] | Literal["auto"] | None = "auto",
) -> Observed:
    """A full read of `snapshot`: every fact read, the landmarks from its tree."""
    return Observed(
        snapshot=snapshot,
        url=url,
        document_url=URL,
        windows=windows,
        landmarks=landmarks_of(snapshot) if landmarks == "auto" else landmarks,
        aria_roles={},
        headings={},
    )


def page(
    *middle: Sequence[Row],
    label: bool = False,
    hint: Sequence[Row] = (),
    direct: bool = False,
    edit: Row = EDIT,
    region: str = "Group",
) -> list[Row]:
    """The chat page: the frame, the thread, `middle` at the thread's end, then the composer
    below the thread in the same landmark: in its own container, or `direct`ly in the landmark;
    `label` adds a visible label node beside it; `region` is the composer container's role."""
    rows = [*NAV, *THREAD, *(row for part in middle for row in part)]
    holder = "main" if direct else "region"
    if not direct:
        rows.append((REGION[0], region, *REGION[2:]))
    if label:
        rows.append(("label", "Text", "Message", (7, 8), holder))
    rows.append((*edit[:4], holder))
    rows.extend(hint)
    rows.append(("send", "Button", "Send", (7, 11), holder))
    return rows


EMPTY_PAGE = build(page(hint=HINT))
"""The page the last time the composer was seen empty, before Steer typed."""
EMPTY_DIGEST = composer_digest(EMPTY_PAGE, FIELD)
BEFORE = build(page())
"""The after-yes read: the text typed (the placeholder gone), not yet sent."""
AFTER = build(page(BUBBLE, hint=HINT_BACK), taken_at=5.0)
"""The final read: the bubble at the end of the thread, the composer empty again."""
RECORD = CommitRecord(action_key="k-send", subgoal="s1", phase="acting", before=BEFORE)
SENT = Sent(field=FIELD, span=SPAN, read_back=True, landmark=MAIN, empty_digest=EMPTY_DIGEST)
CLEAR = PatternRead(
    role="Text",
    name="ok thanks",
    runtime_id=(7, 31),
    invoke=False,
    toggle=False,
    selection=False,
    expand=False,
    value=False,
)


def on_field(raw_empty: bool, fact: ValueFact) -> RawValueRead:
    """[V2.196] (3): a value read of the sent field, carrying its identity (`EDIT`'s)."""
    return RawValueRead(raw_empty, fact, role="Edit", name="Message", runtime_id=FIELD)


EMPTIED = on_field(True, ValueFact(filled=False, digest="e"))


class Clear(dict[tuple[int, ...], PatternRead | None]):
    """Inert pattern reads that `judge` gives the identity (role, name) each element has on the
    final read, as the live port reads it in the same call."""


def clear(*rids: tuple[int, ...]) -> Clear:
    return Clear({rid: dataclasses.replace(CLEAR, runtime_id=rid) for rid in rids})


def identified(
    patterns: Mapping[tuple[int, ...], PatternRead | None], final: Snapshot
) -> Mapping[tuple[int, ...], PatternRead | None]:
    if not isinstance(patterns, Clear):
        return patterns
    seen = {e.runtime_id: e for e in final.elements}
    return {
        rid: read
        if read is None or rid not in seen
        else dataclasses.replace(read, role=seen[rid].role, name=seen[rid].name)
        for rid, read in patterns.items()
    }


def held(
    *reads: tuple[Tier, Observed, int],
    stable: bool = True,
    still: bool = False,
    before: Snapshot = BEFORE,
    acted: tuple[int, ...] = SEND,
) -> HeldWatch:
    """A hold from scripted reads ((tier, read, at_ms)); the last is the final full read. Each
    report is the observer's own, against `before` seen through the read's tier."""
    base = full(before)
    kept = []
    for tier, seen, at in reads:
        old = base if tier == "full" else poll_tier(before)
        kept.append(HoldRead(tier, observe(old, seen, acted=acted), seen, at))
    last = kept[-1]
    return HeldWatch(
        last.report,
        last.seen,
        None,
        None,
        True,
        reads=tuple(kept),
        final=len(kept) - 1,
        final_stable=stable,
        still_changing=still,
    )


def hold_on(after: Snapshot, *mid: tuple[Tier, Observed, int]) -> HeldWatch:
    return held(*mid, ("full", full(after), GUARD_MS))


def judge(
    hold: HeldWatch,
    *,
    record: CommitRecord = RECORD,
    sent: Sent | None = SENT,
    patterns: Mapping[tuple[int, ...], PatternRead | None] | None = None,
    raw: RawValueRead = EMPTIED,
    span: GoalSpan = SPAN,
    acted: tuple[int, ...] | None = SEND,
) -> SendVerdict:
    return send_verdict(
        record,
        hold,
        sent=sent,
        span=span,
        scope_document=(7, 1),
        patterns=identified(
            clear((7, 31)) if patterns is None else patterns, hold.reads[hold.final].seen.snapshot
        ),
        raw=raw,
        guard_ms=GUARD_MS,
        acted=acted,
    )


# ---- [V2.172] (7): the planned fixture shape, reachability ------------------------------------


@pytest.mark.parametrize("acted", [SEND, FIELD], ids=["click_send", "enter_send"])
def test_the_chat_fixture_proves_with_the_composer_below_the_thread(
    acted: tuple[int, ...],
) -> None:
    """A thread of earlier bubbles, the composer below it in the same landmark, in its own
    container with its send button (named by its own name, no separate label node); the send
    adds a bubble (an unnamed Group with a Text child named the span) at the end of the
    thread, above the composer, and the composer empties with its placeholder back, covered
    by the empty digest."""
    hold = held(("full", full(AFTER), GUARD_MS), acted=acted)
    assert "content_changed" in hold.report.classes
    result = judge(hold)
    assert result == SendVerdict(proven=True, tokens=(), evidence=((7, 31),))


@pytest.mark.parametrize("direct", [False, True], ids=["own_container", "in_the_landmark"])
@pytest.mark.parametrize("acted", [SEND, FIELD], ids=["click_send", "enter_send"])
def test_the_planned_fixture_with_a_visible_label_proves(
    acted: tuple[int, ...], direct: bool
) -> None:
    """[V2.183] (1): the planned fixture, a thread of earlier bubbles and the composer BELOW it
    with a visible label and a send button in one landmark, proves: the template is anchored at
    the thread container, so the label after the bubble is outside its scope."""
    before = build(page(label=True, direct=direct))
    after = build(page(BUBBLE, label=True, hint=HINT_BACK, direct=direct), taken_at=5.0)
    record = dataclasses.replace(RECORD, before=before)
    hold = held(("full", full(after), GUARD_MS), before=before, acted=acted)
    result = judge(hold, record=record, acted=acted)
    assert result == SendVerdict(proven=True, tokens=(), evidence=((7, 31),))


def test_a_flat_thread_with_a_label_after_the_bubble_ends_scope_shifted() -> None:
    """[V2.183] (1): inside the container T1's rules hold unchanged: a Text that survives after
    the bubble in the thread container itself (a flat layout) is still `scope_shifted`."""
    seen = (("seen", "Text", "Seen by all", (7, 15), "thread"),)
    before = build([*NAV, *THREAD, *seen, *page()[len(NAV) + len(THREAD) :]])
    after = build([*NAV, *THREAD, *BUBBLE, *seen, *page(hint=HINT_BACK)[len(NAV) + len(THREAD) :]])
    record = dataclasses.replace(RECORD, before=before)
    result = judge(held(("full", full(after), GUARD_MS), before=before), record=record)
    assert not result.proven
    assert "scope_shifted" in result.tokens


@pytest.mark.parametrize("label", [False, True], ids=["no_label", "label"])
@pytest.mark.parametrize("acted", [SEND, FIELD], ids=["click_send", "enter_send"])
def test_a_composer_directly_in_the_thread_landmark_proves(
    acted: tuple[int, ...], label: bool
) -> None:
    """[V2.183] (2): with the composer and its button directly in the landmark that holds the
    thread, the observer exempts the acted element's parent subtree (`effects.exemption`), so
    the final report reads nothing; the evidence lies inside that region, so the report and
    the snapshot agree and the send proves. The container is the thread List (not the
    landmark), so condition (c) holds."""
    before = build(page(direct=True, label=label))
    after = build(page(BUBBLE, direct=True, label=label), taken_at=5.0)
    record = dataclasses.replace(RECORD, before=before)
    hold = held(("full", full(after), GUARD_MS), before=before, acted=acted)
    assert hold.report.classes == frozenset({"none"})
    result = judge(hold, record=record, acted=acted)
    assert result == SendVerdict(proven=True, tokens=(), evidence=((7, 31),))


@pytest.mark.parametrize("acted", [SEND, FIELD], ids=["click_send", "enter_send"])
def test_bubbles_flat_in_the_landmark_beside_the_composer_are_not_proven(
    acted: tuple[int, ...],
) -> None:
    """[V2.183] (1) (c) with (2): bubbles directly in the landmark that holds the composer and
    its button. The report reads nothing and the evidence is inside the exempt region, so (2)
    allows it; but the container is the landmark, which holds the sent field: refused, counted,
    by rule (not worked around)."""
    thread = (("b1", "Group", "", (7, 4), "main"), ("t1", "Text", "hello there", (7, 5), "b1"))
    bubble = (("b3", "Group", "", (7, 30), "main"), BUBBLE[1])
    head = [*NAV, ("main", "Group", "Conversation", MAIN, "doc"), *thread]
    tail = page(direct=True)[len(NAV) + len(THREAD) :]
    before = build([*head, *tail])
    after = build([*head, *bubble, *tail], taken_at=5.0)
    record = dataclasses.replace(RECORD, before=before)
    hold = held(("full", full(after), GUARD_MS), before=before, acted=acted)
    assert hold.report.classes == frozenset({"none"})
    result = judge(hold, record=record, acted=acted)
    assert result == SendVerdict(
        proven=False,
        tokens=("container_holds_field",),
        evidence=((7, 31),),
        final_tokens=("container_holds_field",),
    )


def with_final_report(hold: HeldWatch, report: EffectReport) -> HeldWatch:
    final = dataclasses.replace(hold.reads[hold.final], report=report)
    reads = (*hold.reads[: hold.final], final)
    return HeldWatch(
        report,
        final.seen,
        None,
        None,
        True,
        reads=reads,
        final=hold.final,
        final_stable=True,
        still_changing=False,
    )


@pytest.mark.parametrize("weak", [(), ("focus",)], ids=["nothing", "weak_only"])
def test_evidence_outside_the_exempt_region_with_a_quiet_report_disagrees(
    weak: tuple[EffectClass, ...],
) -> None:
    """[V2.183] (2): a report of nothing or of weak changes while the evidence lies outside the
    region the observer exempted around the acted element (here the composer's own container):
    the report and the snapshot disagree, `report_disagrees`."""
    quiet = report(*weak) if weak else report("none")
    result = judge(with_final_report(hold_on(AFTER), quiet))
    assert result == SendVerdict(
        proven=False,
        tokens=("report_disagrees",),
        evidence=((7, 31),),
        final_tokens=("report_disagrees",),
    )


def test_a_quiet_report_with_no_acted_element_disagrees() -> None:
    result = judge(with_final_report(hold_on(AFTER), report("none")), acted=None)
    assert result.tokens == ("report_disagrees",)


def test_a_quiet_report_with_the_evidence_in_the_exempt_region_proves() -> None:
    before = build(page(direct=True))
    after = build(page(BUBBLE, direct=True), taken_at=5.0)
    record = dataclasses.replace(RECORD, before=before)
    hold = held(("full", full(after), GUARD_MS), before=before)
    result = judge(with_final_report(hold, report("focus")), record=record)
    assert result.proven


def scripted_hold(
    after: Snapshot, *, acted: tuple[int, ...], toast_at: int | None = None
) -> HeldWatch:
    """The real full-hold watch on a fake clock: the send lands at 0.3 s and the screen then
    holds still to the guard. `toast_at`: a toast shown from that poll for two seconds."""
    clock = [0.0]
    toast = [("toast", "Text", "Message not sent", (7, 50), "doc")]

    def read() -> Observed:
        now = clock[0]
        if now < 0.3:
            return poll_tier(BEFORE)
        if toast_at is not None and toast_at / 1000 <= now < toast_at / 1000 + 2.0:
            return poll_tier(build([*page(BUBBLE, hint=HINT_BACK), *toast], taken_at=now))
        return poll_tier(dataclasses.replace(after, taken_at=now))

    def sleep(seconds: float) -> None:
        clock[0] += seconds

    result = watch(
        read,
        full(BEFORE),
        acted=acted,
        clock=lambda: clock[0],
        sleep=sleep,
        poll_s=0.25,
        settle_s=0.5,
        deadline_s=SUBMIT_GUARD_S,
        full=lambda seen: full(seen.snapshot),
        submit=True,
        full_hold=True,
    )
    assert isinstance(result, HeldWatch)
    return result


@pytest.mark.parametrize("acted", [SEND, FIELD], ids=["click_send", "enter_send"])
def test_the_chat_fixture_proves_through_the_real_full_hold(acted: tuple[int, ...]) -> None:
    hold = scripted_hold(AFTER, acted=acted)
    assert hold.reads[hold.final].at_ms >= GUARD_MS
    assert judge(hold).proven


def test_a_toast_shown_at_1s_and_hidden_at_3s_is_not_proven() -> None:
    """[V2.171] Q-A: seen only on the hold's polls (gone by the final read), it is an extra
    effect."""
    hold = scripted_hold(AFTER, acted=SEND, toast_at=1000)
    assert not any(e.name == "Message not sent" for e in hold.after.snapshot.elements)
    result = judge(hold)
    assert not result.proven
    assert "extra_effect" in result.tokens


def scripted_late_toast(acted: tuple[int, ...]) -> HeldWatch:
    """[V2.205] (DW-03): the real full hold on a fake clock where the screen changes (an
    unnamed node) at the deadline poll, so the watch reads once more, and a named toast shows
    only on that last poll, which the hold reuses as its final read."""
    clock = [0.0]
    spinner = [("spin", "Group", "", (7, 60), "doc")]
    toast = [("toast", "Text", "Message not sent", (7, 50), "doc")]

    def read() -> Observed:
        now = clock[0]
        if now < 0.3:
            return poll_tier(BEFORE)
        rows = [*page(BUBBLE, hint=HINT_BACK)]
        if now >= SUBMIT_GUARD_S:
            rows = [*rows, *spinner]
        if now >= SUBMIT_GUARD_S + 0.2:
            rows = [*rows, *toast]
        return poll_tier(build(rows, taken_at=now))

    def sleep(seconds: float) -> None:
        clock[0] += seconds

    result = watch(
        read,
        full(BEFORE),
        acted=acted,
        clock=lambda: clock[0],
        sleep=sleep,
        poll_s=0.25,
        settle_s=0.5,
        deadline_s=SUBMIT_GUARD_S,
        full=lambda seen: full(seen.snapshot),
        submit=True,
        full_hold=True,
    )
    assert isinstance(result, HeldWatch)
    return result


def test_a_token_on_the_reused_last_poll_counts_as_final_only() -> None:
    """[V2.205] (DW-03): the last poll is stored as a mid read and its snapshot is the final
    read's; a token on that snapshot is the final read's alone."""
    hold = scripted_late_toast(SEND)
    final = hold.reads[hold.final]
    toasted = [
        r for r in hold.reads if any(e.name == "Message not sent" for e in r.seen.snapshot.elements)
    ]
    assert [r.seen.snapshot is final.seen.snapshot for r in toasted] == [True, True]
    result = judge(hold)
    assert "extra_effect" in result.final_tokens
    assert "extra_effect" not in result.mid_tokens


def test_a_span_with_no_text_is_too_short_from_the_end_only() -> None:
    """[V2.205] (DW-06): `too_short` is a property of the span, filed once, final only."""
    span = GoalSpan.of("reply \u200b\u200b to the team", 6, 8)  # format characters only
    mid = build(page(BUBBLE, hint=HINT_BACK), taken_at=1.0)
    result = judge(hold_on(AFTER, ("poll", poll_tier(mid), 1000)), span=span)
    assert "too_short" in result.final_tokens
    assert "too_short" not in result.mid_tokens


def _incomplete(case: str) -> Observed:
    rows = page(BUBBLE, hint=HINT_BACK)
    if case == "unstable":
        return poll_tier(build(rows, taken_at=1.0, stable=False))
    if case == "growing":
        return dataclasses.replace(poll_tier(build(rows, taken_at=1.0)), growing=True)
    if case == "minimized":
        return poll_tier(dataclasses.replace(build(rows, taken_at=1.0), minimized=True))
    return poll_tier(
        build([(*r[:1], "Pane", *r[2:]) if r[1] == "Document" else r for r in rows], taken_at=1.0)
    )


@pytest.mark.parametrize("case", ["unstable", "growing", "minimized", "no_document"])
def test_an_incomplete_mid_hold_read_is_not_proven(case: str) -> None:
    """[V2.205] (DW-01): a mid-hold read that is not stable, is growing, or whose report has an
    `unknown` cause the final read would refuse cannot say nothing else appeared: its own token
    `mid_read_incomplete`, from the mid read, never retried."""
    hold = hold_on(AFTER, ("poll", _incomplete(case), 1000))
    result = judge(hold)
    assert not result.proven
    assert "mid_read_incomplete" in result.mid_tokens
    assert "mid_read_incomplete" not in result.final_tokens


def test_an_unstable_mid_poll_that_leaves_out_a_transient_toast_is_not_proven() -> None:
    """[V2.205] (DW-01): the toast was on screen between two complete reads, and the one poll
    that could have seen it was incomplete, so its absence there proves nothing."""
    unstable = build(page(BUBBLE, hint=HINT_BACK), taken_at=1.0, stable=False)
    hold = hold_on(AFTER, ("poll", poll_tier(unstable), 1000))
    result = judge(hold)
    assert not result.proven
    assert result.mid_tokens == ("mid_read_incomplete",)


def test_a_mid_full_read_with_an_unread_fact_is_incomplete() -> None:
    """[V2.205] (DW-01): an unread fact the final read would refuse (here the address)."""
    mid = full(build(page(BUBBLE, hint=HINT_BACK), taken_at=1.0), url=None)
    result = judge(hold_on(AFTER, ("full", mid, 1500)))
    assert "mid_read_incomplete" in result.mid_tokens


def test_an_unstable_final_read_is_unstable_never_mid_read_incomplete() -> None:
    """[V2.205] (DW-01): the final read is judged by its own rules (`unstable`), so
    `mid_read_incomplete` comes from mid-hold reads only."""
    shaky = build(page(BUBBLE, hint=HINT_BACK), taken_at=5.0, stable=False)
    result = judge(held(("full", full(shaky), GUARD_MS)))
    assert "unstable" in result.tokens
    assert "mid_read_incomplete" not in result.tokens


def test_a_complete_mid_poll_is_not_incomplete() -> None:
    mid = build(page(BUBBLE, hint=HINT_BACK), taken_at=1.0)
    assert judge(hold_on(AFTER, ("poll", poll_tier(mid), 1000))).proven


def test_a_named_change_outside_the_scope_document_is_not_seen() -> None:
    """[V2.205] (DW-02), RECORDED LIMIT: step 4 judges named changes inside the scope Document
    and window or dialog facts only; a new named element under the window but outside the
    Document (browser chrome) does not change the verdict."""
    chrome = ("chrome", "Text", "Download finished", (7, 95), None)
    after = build([*page(BUBBLE, hint=HINT_BACK), chrome], taken_at=5.0)
    mid = build([*page(BUBBLE, hint=HINT_BACK), chrome], taken_at=1.0)
    assert judge(hold_on(after, ("poll", poll_tier(mid), 1000))).proven
    assert judge(hold_on(AFTER)) == judge(hold_on(after))


# ---- O2: the evidence rule -----------------------------------------------------------------


def test_no_qualifying_element_in_the_final_read_is_not_proven() -> None:
    result = judge(hold_on(build(page(hint=HINT_BACK), taken_at=5.0)), patterns={})
    assert not result.proven
    assert "no_match" in result.tokens


def test_an_element_present_in_the_before_is_neither_evidence_nor_an_extra_effect() -> None:
    """[V2.141] (2), O3: the before is the after-yes read; what arrived while the ask was open
    is not an effect of the send."""
    early = (("early", "Text", "ok thanks", (7, 60), "nav"),)
    before = build(page(early))
    after = build(page(early, BUBBLE, hint=HINT_BACK), taken_at=5.0)
    record = dataclasses.replace(RECORD, before=before)
    result = judge(held(("full", full(after), GUARD_MS), before=before), record=record)
    assert result == SendVerdict(proven=True, tokens=(), evidence=((7, 31),))


@pytest.mark.parametrize("role", ["Button", "Hyperlink", "Custom", "MenuItem", "Edit"])
def test_an_equal_named_element_of_a_role_off_the_allow_list_is_an_extra_effect(
    role: str,
) -> None:
    """An 'OK' or 'Undo' button named the span: not evidence, an extra effect ([V2.104]);
    Custom is off the list ([V2.171] Q-B)."""
    other = (("other", role, "OK THANKS", (7, 61), "main"),)
    after = build(page(BUBBLE, other, hint=HINT_BACK), taken_at=5.0)
    result = judge(hold_on(after), patterns=clear((7, 31), (7, 61)))
    assert not result.proven
    assert result.evidence == ((7, 31),)
    assert "extra_effect" in result.tokens


def test_equal_text_in_another_landmark_is_an_extra_effect_not_evidence() -> None:
    preview = (("preview", "Text", "ok thanks", (7, 62), "nav"),)
    after = build([*NAV, *preview, *page(BUBBLE, hint=HINT_BACK)[len(NAV) :]], taken_at=5.0)
    result = judge(hold_on(after), patterns=clear((7, 31), (7, 62)))
    assert not result.proven
    assert result.evidence == ((7, 31),)
    assert "extra_effect" in result.tokens


def test_a_plain_text_in_a_toast_outside_the_landmark_never_proves() -> None:
    toast = (("toast", "Text", "ok thanks", (7, 63), "doc"),)
    after = build([*page(hint=HINT_BACK), *toast], taken_at=5.0)
    result = judge(hold_on(after), patterns=clear((7, 63)))
    assert not result.proven
    assert result.evidence == ()
    assert set(result.tokens) >= {"no_match", "extra_effect"}


@pytest.mark.parametrize("pattern", ["invoke", "toggle", "selection", "expand", "value"])
@pytest.mark.parametrize("state", [True, None], ids=["available", "unread"])
def test_any_interactive_or_unread_pattern_excludes_the_element(
    pattern: str, state: bool | None
) -> None:
    """[V2.104] (2), [V2.172] (3): any pattern available, or any property unread, and the
    element is not evidence; named the span, it is then an extra effect."""
    facts: dict[str, bool | None] = dict.fromkeys(INTERACTIVE, False)
    facts[pattern] = state
    read = PatternRead(
        role="Text",
        name="ok thanks",
        runtime_id=(7, 31),
        invoke=facts["invoke"],
        toggle=facts["toggle"],
        selection=facts["selection"],
        expand=facts["expand"],
        value=facts["value"],
    )
    result = judge(hold_on(AFTER), patterns={(7, 31): read})
    assert result.evidence == ()
    assert not result.proven
    assert "extra_effect" in result.tokens


@pytest.mark.parametrize("patterns", [{}, {(7, 31): None}], ids=["element_not_read", "read_failed"])
def test_an_unread_element_is_not_evidence(
    patterns: Mapping[tuple[int, ...], PatternRead | None],
) -> None:
    result = judge(hold_on(AFTER), patterns=patterns)
    assert result.evidence == ()
    assert set(result.tokens) >= {"no_match", "extra_effect"}


def test_landmarks_unread_on_the_final_read_fail_closed() -> None:
    hold = held(("full", full(AFTER, landmarks=None), GUARD_MS))
    result = judge(hold)
    assert not result.proven
    assert "landmarks_unread" in result.tokens


def test_a_landmark_never_recorded_fails_closed() -> None:
    result = judge(hold_on(AFTER), sent=dataclasses.replace(SENT, landmark=None))
    assert not result.proven
    assert "landmarks_unread" in result.tokens


def test_a_candidate_missing_from_the_landmark_map_fails_closed() -> None:
    """A bubble rendered outside the landmark's subtree (a portal under the Document) whose
    landmark the map does not hold: unread, never in."""
    portal = (("b3", "Group", "", (7, 30), "doc"), BUBBLE[1])
    after = build([*page(hint=HINT_BACK), *portal], taken_at=5.0)
    marks = landmarks_of(after)
    del marks[(7, 31)]
    result = judge(held(("full", full(after, landmarks=marks), GUARD_MS)))
    assert not result.proven
    assert "landmarks_unread" in result.tokens


def test_a_candidate_the_map_places_outside_the_landmark_is_not_evidence() -> None:
    portal = (("b3", "Group", "", (7, 30), "doc"), BUBBLE[1])
    after = build([*page(hint=HINT_BACK), *portal], taken_at=5.0)
    result = judge(hold_on(after))
    assert result.evidence == ()
    assert set(result.tokens) >= {"no_match", "extra_effect"}


def test_no_landmark_recorded_keeps_the_scope_document_and_still_runs_the_test() -> None:
    """(3): no landmark at type time is the scope Document; an equal text outside the scope
    Document is never evidence."""
    sent = dataclasses.replace(SENT, landmark="no_landmark")
    assert judge(hold_on(AFTER), sent=sent).proven
    outside = (("frame", "Text", "ok thanks", (7, 64), None),)
    after = build([*page(hint=HINT_BACK), *outside], taken_at=5.0)
    result = judge(hold_on(after), sent=sent, patterns=clear((7, 64)))
    assert result.evidence == ()
    assert not result.proven


def test_the_bubble_container_and_its_text_node_prove_together() -> None:
    """[V2.171] Q-I: elements of different allowed roles all count. The composer's container
    is a Pane here: a Group after the bubble would end the Group's template `scope_shifted`
    (the next test)."""
    named = (("b3", "Group", "ok thanks", (7, 30), "thread"), BUBBLE[1])
    before = build(page(region="Pane"))
    after = build(page(named, hint=HINT_BACK, region="Pane"), taken_at=5.0)
    record = dataclasses.replace(RECORD, before=before)
    hold = held(("full", full(after), GUARD_MS), before=before)
    result = judge(hold, record=record, patterns=clear((7, 30), (7, 31)))
    assert result == SendVerdict(proven=True, tokens=(), evidence=((7, 30), (7, 31)))


def test_the_group_and_text_pair_prove_with_a_group_composer_container() -> None:
    """[V2.183] (1): the composer's own container is a Group after the bubble Group in tree
    order, outside the thread container, so the Group's template is not shifted."""
    named = (("b3", "Group", "ok thanks", (7, 30), "thread"), BUBBLE[1])
    after = build(page(named, hint=HINT_BACK), taken_at=5.0)
    result = judge(hold_on(after), patterns=clear((7, 30), (7, 31)))
    assert result == SendVerdict(proven=True, tokens=(), evidence=((7, 30), (7, 31)))


def test_two_new_equal_named_elements_of_one_role_are_a_duplicate_effect() -> None:
    """[V2.171] Q-I: one per role is kept; both qualify, so neither is an extra effect."""
    twice = (
        *BUBBLE,
        ("b4", "Group", "", (7, 32), "thread"),
        ("t4", "Text", "ok thanks", (7, 33), "b4"),
    )
    after = build(page(twice, hint=HINT_BACK), taken_at=5.0)
    result = judge(hold_on(after), patterns=clear((7, 31), (7, 33)))
    assert not result.proven
    assert result.tokens == ("duplicate_effect",)


def test_pattern_targets_lists_only_the_candidates_that_need_a_pattern_read() -> None:
    """d3 calls the pattern port only for these: new, named the span, on the allow-list, in
    the recorded landmark, outside the composer."""
    extra = (
        ("button", "Button", "ok thanks", (7, 61), "main"),
        ("navcopy", "Text", "ok thanks", (7, 62), "nav"),
        ("custom", "Custom", "ok thanks", (7, 65), "main"),
    )
    inner = (("inner", "Text", "ok thanks", (7, 66), "edit"),)
    after = build(page(BUBBLE, extra, hint=inner), taken_at=5.0)
    targets = pattern_targets(BEFORE, full(after), sent=SENT, span=SPAN, scope_document=(7, 1))
    assert [e.runtime_id for e in targets] == [(7, 31)]


@pytest.mark.parametrize(
    ("sent", "landmarks"),
    [(dataclasses.replace(SENT, landmark=None), "auto"), (SENT, None)],
    ids=["landmark_not_recorded", "map_unread"],
)
def test_pattern_targets_is_empty_when_the_landmark_test_cannot_run(
    sent: Sent, landmarks: Literal["auto"] | None
) -> None:
    final = full(AFTER, landmarks=landmarks)
    assert pattern_targets(BEFORE, final, sent=sent, span=SPAN, scope_document=(7, 1)) == ()


def test_an_earlier_equal_bubble_in_the_thread_is_not_evidence() -> None:
    """(1): new since the before by RuntimeId; an equal bubble sent earlier stays in the thread
    and is neither evidence nor an extra effect."""
    old = (("b0", "Group", "", (7, 20), "thread"), ("t0", "Text", "ok thanks", (7, 21), "b0"))
    before = build(page(old))
    after = build(page(old, BUBBLE, hint=HINT_BACK), taken_at=5.0)
    record = dataclasses.replace(RECORD, before=before)
    hold = held(("full", full(after), GUARD_MS), before=before)
    result = judge(hold, record=record, patterns=clear((7, 21), (7, 31)))
    assert result == SendVerdict(proven=True, tokens=(), evidence=((7, 31),))


def test_pick_evidence_is_the_final_reads_qualifying_elements() -> None:
    picked = pick_evidence(
        BEFORE, full(AFTER), sent=SENT, span=SPAN, scope_document=(7, 1), patterns=clear((7, 31))
    )
    assert [e.runtime_id for e in picked.elements] == [(7, 31)]
    assert picked.tokens == ()


def test_the_allow_list_is_text_group_and_list_item() -> None:
    assert frozenset({"Text", "Group", "ListItem"}) == EVIDENCE_ROLES


# ---- [V2.183] (1): the thread container -------------------------------------------------------


def judge_on(
    before: Snapshot,
    after: Snapshot,
    *,
    patterns: Mapping[tuple[int, ...], PatternRead | None] | None = None,
) -> SendVerdict:
    """The verdict on a one-read hold from `before` (the record's before too) to `after`."""
    record = dataclasses.replace(RECORD, before=before)
    hold = held(("full", full(after), GUARD_MS), before=before)
    return judge(hold, record=record, patterns=patterns)


@pytest.mark.parametrize(
    ("live", "token"),
    [("", "container_holds_field"), ("Notifications", "container_not_in_before")],
    ids=["unnamed_up_to_the_landmark", "named_new_region"],
)
def test_a_new_live_region_holding_only_an_equal_text_is_not_proven(live: str, token: str) -> None:
    """A new region (not a thread) holding only an equal-named Text: an unnamed new wrapper is
    part of the appearance, so the container is the landmark, which holds the composer; a
    named one is the container itself, and it is new."""
    region = (
        ("live", "Group", live, (7, 90), "main"),
        ("lt", "Text", "ok thanks", (7, 91), "live"),
    )
    result = judge_on(
        BEFORE, build(page(region, hint=HINT_BACK), taken_at=5.0), patterns=clear((7, 91))
    )
    assert not result.proven
    assert token in result.tokens


@pytest.mark.parametrize("kept", [False, True], ids=["empty_before", "its_rows_gone"])
def test_a_container_that_held_nothing_still_there_is_not_proven(kept: bool) -> None:
    """(b): a thread, not an empty region: the first message of an empty conversation is not
    proven (counted); nor is a container whose earlier rows are all gone."""
    row = (("r0", "Text", "older", (7, 94), "box"),) if kept else ()
    box = (("box", "List", "Replies", (7, 92), "main"), *row)
    before = build(page(box))
    after = build(page(box[:1], (("rt", "Text", "ok thanks", (7, 95), "box"),), hint=HINT_BACK))
    result = judge_on(before, after, patterns=clear((7, 95)))
    assert not result.proven
    assert "container_held_nothing" in result.tokens


def test_evidence_under_two_containers_is_not_proven() -> None:
    pinned = (("pin", "List", "Pinned", (7, 93), "main"), ("p0", "Text", "older", (7, 96), "pin"))
    before = build(page(pinned))
    named = (("b3", "Group", "ok thanks", (7, 30), "thread"),)
    copy = (("pt", "Text", "ok thanks", (7, 97), "pin"),)
    after = build(page(pinned, copy, named, hint=HINT_BACK), taken_at=5.0)
    result = judge_on(before, after, patterns=clear((7, 30), (7, 97)))
    assert not result.proven
    assert "evidence_split" in result.tokens


def test_a_container_that_holds_the_composer_is_not_proven() -> None:
    """(c): bubbles flat in the landmark beside the composer: the container is the landmark."""
    flat = (("b3", "Group", "", (7, 30), "main"), ("t3", "Text", "ok thanks", (7, 31), "b3"))
    result = judge_on(BEFORE, build(page(flat, hint=HINT_BACK), taken_at=5.0))
    assert not result.proven
    assert "container_holds_field" in result.tokens


@pytest.mark.parametrize(
    ("day", "label", "token"),
    [
        ("Today", (), "container_not_in_before"),
        ("", (("dl", "Text", "Today", (7, 99), "day"),), "extra_effect"),
    ],
    ids=["named_separator", "unnamed_separator_with_its_label"],
)
def test_a_new_day_separator_around_the_bubble_is_not_proven(
    day: str, label: tuple[Row, ...], token: str
) -> None:
    wrapped = (
        ("day", "Group", day, (7, 98), "thread"),
        *label,
        ("b3", "Group", "", (7, 30), "day"),
        ("t3", "Text", "ok thanks", (7, 31), "b3"),
    )
    result = judge_on(BEFORE, build(page(wrapped, hint=HINT_BACK), taken_at=5.0))
    assert not result.proven
    assert token in result.tokens


@pytest.mark.parametrize(
    "wrappers",
    [
        (("Group", ""), ("Group", "")),
        (("ListItem", ""),),
        (("Custom", ""),),
        (("Group", "Bubble"),),
        (("Group", ""), ("Group", ""), ("Group", "")),
    ],
    ids=["two_unnamed_groups", "unnamed_listitem", "unnamed_custom", "named_group", "three_groups"],
)
def test_the_walk_up_passes_at_most_one_new_unnamed_group(
    wrappers: tuple[tuple[str, str], ...],
) -> None:
    """[V2.186]: the container is the nearest ancestor listed in the before, passing through AT
    MOST ONE new, unnamed Group (the bubble's own wrapper); a second new ancestor, or a new one
    that is named or of another role, is `container_not_in_before`."""
    rows: list[Row] = []
    parent = "thread"
    for depth, (role, name) in enumerate(wrappers):
        key = f"w{depth}"
        rows.append((key, role, name, (7, 110 + depth), parent))
        parent = key
    rows.append(("wt", "Text", "ok thanks", (7, 120), parent))
    result = judge_on(
        BEFORE, build(page(rows, hint=HINT_BACK), taken_at=5.0), patterns=clear((7, 120))
    )
    assert not result.proven
    assert "container_not_in_before" in result.tokens


def test_an_unnamed_separator_group_around_the_bubbles_group_is_not_proven() -> None:
    wrapped = (
        ("day", "Group", "", (7, 98), "thread"),
        ("b3", "Group", "", (7, 30), "day"),
        ("t3", "Text", "ok thanks", (7, 31), "b3"),
    )
    result = judge_on(BEFORE, build(page(wrapped, hint=HINT_BACK), taken_at=5.0))
    assert result == SendVerdict(
        proven=False,
        tokens=("container_not_in_before",),
        evidence=((7, 31),),
        final_tokens=("container_not_in_before",),
    )


def test_a_thread_container_gone_on_a_mid_hold_read_is_not_proven() -> None:
    rows = [(k, r, n, (7, 100) if rid == (7, 3) else rid, p) for k, r, n, rid, p in page(BUBBLE)]
    mid = build(rows, taken_at=1.0)
    result = judge(hold_on(AFTER, ("poll", poll_tier(mid), 1000)))
    assert not result.proven
    assert "container_gone" in result.tokens
    assert "container_gone" in result.mid_tokens  # [V2.196] (3): from the mid-hold read
    assert "container_gone" not in result.final_tokens


def test_a_container_outside_the_recorded_landmark_is_not_proven() -> None:
    """(d): a bubble the landmark map places in the landmark, rendered under the Document (a
    portal): its container, the Document, is not inside the landmark."""
    portal = (("b3", "Group", "", (7, 30), "doc"), BUBBLE[1])
    after = build([*page(hint=HINT_BACK), *portal], taken_at=5.0)
    marks = landmarks_of(after)
    marks[(7, 31)] = Landmark(kind="main", runtime_id=MAIN)
    result = judge(held(("full", full(after, landmarks=marks), GUARD_MS)))
    assert result.evidence == ((7, 31),)
    assert not result.proven
    assert "container_outside_landmark" in result.tokens


# ---- [V2.172] (1): every read of the hold ---------------------------------------------------


def test_a_bubble_removed_and_mounted_again_is_not_proven() -> None:
    first = (("b3", "Group", "", (7, 30), "thread"), ("t3", "Text", "ok thanks", (7, 70), "b3"))
    mid = build(page(first, hint=HINT_BACK), taken_at=1.0)
    result = judge(hold_on(AFTER, ("poll", poll_tier(mid), 1000)))
    assert not result.proven
    assert result.tokens == ("extra_effect",)


def test_exemptions_on_earlier_reads_are_by_the_final_evidence_runtime_ids() -> None:
    """The same bubble seen on a poll and a mid-hold full read is exempt there too."""
    mid = dataclasses.replace(AFTER, taken_at=1.0)
    hold = hold_on(AFTER, ("poll", poll_tier(mid), 1000), ("full", full(mid), 1500))
    assert judge(hold).proven


def test_extra_effects_on_a_mid_hold_full_read_count() -> None:
    banner = (("banner", "Text", "Sending failed", (7, 71), "main"),)
    mid = build(page(BUBBLE, banner, hint=HINT_BACK), taken_at=1.0)
    result = judge(hold_on(AFTER, ("full", full(mid), 1500)))
    assert result.tokens == ("extra_effect",)


BANNER: tuple[Row, ...] = (("banner", "Text", "Sending failed", (7, 71), "main"),)


@pytest.mark.parametrize(
    ("on_mid", "on_final", "mid_tokens", "final_tokens"),
    [
        (True, False, ("extra_effect",), ()),
        (False, True, (), ("extra_effect",)),
        (True, True, ("extra_effect",), ("extra_effect",)),
    ],
    ids=["mid_only", "final_only", "both"],
)
def test_an_extra_effect_says_whether_a_mid_hold_read_or_the_final_read_saw_it(
    on_mid: bool, on_final: bool, mid_tokens: tuple[str, ...], final_tokens: tuple[str, ...]
) -> None:
    """[V2.196] (3): an extra effect on a mid-hold read is counted apart from one on the final
    read; the verdict returns where each token came from."""
    mid = build(page(BUBBLE, BANNER if on_mid else (), hint=HINT_BACK), taken_at=1.0)
    after = build(page(BUBBLE, BANNER if on_final else (), hint=HINT_BACK), taken_at=5.0)
    result = judge(hold_on(after, ("poll", poll_tier(mid), 1000)))
    assert result.tokens == ("extra_effect",)
    assert (result.mid_tokens, result.final_tokens) == (mid_tokens, final_tokens)


def test_each_read_tokens_come_from_their_read_and_the_holds_from_the_end() -> None:
    """A token of a check run on every read comes from the read that gave it; a token of the
    hold as a whole (`hold_short`, the composer, the evidence) comes from the end."""
    other = dataclasses.replace(AFTER, taken_at=1.0, hwnd=0x20)
    result = judge(held(("poll", poll_tier(other), 1000), ("full", full(AFTER), GUARD_MS - 1)))
    assert result.mid_tokens == ("window_changed", "mid_read_incomplete")  # [V2.205] DW-01
    assert result.final_tokens == ("hold_short",)
    assert set(result.tokens) == {"window_changed", "mid_read_incomplete", "hold_short"}


def test_a_placeholder_on_a_poll_read_is_exempt_only_when_the_final_value_is_raw_empty() -> None:
    mid = build(page(BUBBLE, hint=HINT_BACK), taken_at=1.0)
    hold = hold_on(AFTER, ("poll", poll_tier(mid), 1000))
    assert judge(hold).proven
    spaces = on_field(False, ValueFact(filled=False, digest="e"))
    assert "extra_effect" in judge(hold, raw=spaces).tokens


def test_a_placeholder_changed_on_a_poll_read_is_an_extra_effect() -> None:
    error = (("hint", "Text", "Couldn't send", (7, 41), "edit"),)
    mid = build(page(BUBBLE, hint=error), taken_at=1.0)
    result = judge(hold_on(AFTER, ("poll", poll_tier(mid), 1000)))
    assert result.tokens == ("extra_effect",)


def test_a_window_fact_on_a_mid_hold_full_read_is_not_proven() -> None:
    mid = full(dataclasses.replace(AFTER, taken_at=1.0), windows=(16, 17))
    result = judge(hold_on(AFTER, ("full", mid, 1500)))
    assert "windows_changed" in result.tokens
    assert result.mid_tokens == ("windows_changed",)  # [V2.196] (3): from the mid-hold read
    assert "windows_changed" not in result.final_tokens


def test_another_window_on_any_read_is_not_proven() -> None:
    other = dataclasses.replace(AFTER, taken_at=1.0, hwnd=0x20)
    result = judge(hold_on(AFTER, ("poll", poll_tier(other), 1000)))
    assert "window_changed" in result.tokens


def test_a_scope_document_gone_on_any_read_is_not_proven() -> None:
    gone = build([("doc2", "Document", "Other", (8, 1), None)], taken_at=1.0)
    result = judge(hold_on(AFTER, ("poll", poll_tier(gone), 1000)))
    assert "anchor_vanished" in result.tokens


# ---- the hold itself, O9 and the #556 note ----------------------------------------------------


@pytest.mark.parametrize(
    ("stable", "still"), [(False, False), (True, True)], ids=["unstable", "growing"]
)
def test_an_unstable_or_still_changing_final_read_is_not_proven(stable: bool, still: bool) -> None:
    hold = held(("full", full(AFTER), GUARD_MS), stable=stable, still=still)
    result = judge(hold)
    assert not result.proven
    assert "unstable" in result.tokens


def test_a_hold_that_did_not_reach_the_guard_is_not_proven() -> None:
    """#556 review: `timed_out` is always True on a held watch; the final read's time decides."""
    result = judge(held(("full", full(AFTER), GUARD_MS - 1)))
    assert result == SendVerdict(
        proven=False, tokens=("hold_short",), evidence=((7, 31),), final_tokens=("hold_short",)
    )


@pytest.mark.parametrize(
    "final",
    [full(AFTER, url=None), full(AFTER, windows=None)],
    ids=["url_unread", "windows_unread"],
)
def test_an_unread_fact_on_the_final_report_is_not_proven(final: Observed) -> None:
    """O9 as narrowed by [V2.183] (2): a final report that closes `unknown` (anything unread)
    is `report_unclean`, its own token ([V2.183] (4))."""
    result = judge(held(("full", final, GUARD_MS)))
    assert not result.proven
    assert "report_unclean" in result.tokens


def test_a_record_not_dispatched_is_no_record() -> None:
    result = judge(hold_on(AFTER), record=dataclasses.replace(RECORD, phase="written"))
    assert "no_record" in result.tokens


@pytest.mark.parametrize(
    "sent",
    [None, dataclasses.replace(SENT, read_back=None), dataclasses.replace(SENT, span=None)],
    ids=["missing", "unread", "generated"],
)
def test_a_pending_text_record_not_holding_the_span_is_param_not_sent(sent: Sent | None) -> None:
    result = judge(hold_on(AFTER), sent=sent)
    assert "param_not_sent" in result.tokens


# ---- [V2.172] (2), Q-G, SA-11: the composer rule; O8 as one matrix ---------------------------


def test_an_unread_composer_value_is_composer_unreadable() -> None:
    result = judge(hold_on(AFTER), raw=RawValueRead(raw_empty=None, fact=None))
    assert not result.proven
    assert "composer_unreadable" in result.tokens


@pytest.mark.parametrize(
    "identity",
    [
        {"runtime_id": (7, 80)},
        {"role": "Document"},
        {"name": "Message draft"},
        {"role": None, "name": None, "runtime_id": None},
    ],
    ids=["another_runtime_id", "another_role", "another_name", "no_identity"],
)
def test_a_value_read_on_another_identity_is_unread(identity: dict[str, object]) -> None:
    """[V2.196] (3), as SV-09 for pattern reads: a value read whose RuntimeId, role or name is
    not the sent field's on the final read (or that carries none) is judged as an unread one:
    `composer_unreadable`, and the composer's placeholder exempt on no read."""
    other = dataclasses.replace(EMPTIED, **identity)  # type: ignore[arg-type]  # the fields
    mid = build(page(BUBBLE, hint=HINT_BACK), taken_at=1.0)
    for hold in (hold_on(AFTER), hold_on(AFTER, ("poll", poll_tier(mid), 1000))):
        assert judge(hold).proven
        result = judge(hold, raw=other)
        assert result == judge(hold, raw=RawValueRead(None, None))
        assert "composer_unreadable" in result.tokens


def test_a_value_read_on_a_field_listed_twice_is_unread() -> None:
    twice = build([*page(BUBBLE, hint=HINT_BACK), ("edit3", "Edit", "Message", FIELD, "region")])
    result = judge(hold_on(dataclasses.replace(twice, taken_at=5.0)))
    assert "composer_unreadable" in result.tokens


def test_a_composer_gone_from_the_final_read_is_composer_unreadable() -> None:
    send = ("send", "Button", "Send", (7, 11), "region")
    after = build([*NAV, *THREAD, *BUBBLE, REGION, send], taken_at=5.0)
    result = judge(hold_on(after))
    assert result.tokens == ("composer_unreadable", "composer_gone")


SPACES = on_field(False, ValueFact(filled=False, digest="e"))
FILLED = on_field(False, ValueFact(filled=True, digest="f"))
ZWSP_BUBBLE: tuple[Row, ...] = (
    ("b4", "Group", "", (7, 32), "thread"),
    ("t4", "Text", "ok thanks\u200b", (7, 33), "b4"),
)
REMOUNT: Row = ("edit2", "Edit", "ok thanks", (7, 80), "region")


@pytest.mark.parametrize(
    ("after", "raw", "patterns", "wanted"),
    [
        (AFTER, FILLED, clear((7, 31)), "composer_not_cleared"),
        (AFTER, SPACES, clear((7, 31)), "composer_not_cleared"),
        (
            build(page(BUBBLE, edit=REMOUNT), taken_at=5.0),
            EMPTIED,
            clear((7, 31), (7, 80)),
            "extra_effect",
        ),
        (
            build(page(BUBBLE, ZWSP_BUBBLE, hint=HINT_BACK), taken_at=5.0),
            EMPTIED,
            clear((7, 31), (7, 33)),
            "duplicate_effect",
        ),
        (build(page(), taken_at=5.0), FILLED, {}, "composer_not_cleared"),
    ],
    ids=[
        "span_and_newline_left",
        "only_newline_or_spaces",
        "remounted_composer_named_the_span",
        "zwsp_copy_beside_the_bubble",
        "gs20_enter_inserted_a_newline",
    ],
)
def test_o8_must_not_prove(
    after: Snapshot,
    raw: RawValueRead,
    patterns: Mapping[tuple[int, ...], PatternRead | None],
    wanted: str,
) -> None:
    """Packet O8, SA-11 ([V2.141]), one matrix: a newline or spaces left in the composer read
    not filled but not raw-empty; a re-mounted composer named the span is an Edit (off the
    allow-list); a bubble named the span plus a zero-width space folds EQUAL (VF-24: format
    characters are decoration), so beside the honest bubble it is a second Text of the span
    (one per role, [V2.171] Q-I); an Enter that inserted a newline sent nothing."""
    result = judge(hold_on(after), raw=raw, patterns=patterns)
    assert not result.proven
    assert wanted in result.tokens


def test_a_zwsp_bubble_alone_folds_equal_and_is_evidence() -> None:
    """Pinned: by the existing fold a ZWSP is invisible decoration, so a lone bubble named the
    span plus a ZWSP is the span."""
    after = build(page(ZWSP_BUBBLE, hint=HINT_BACK), taken_at=5.0)
    assert judge(hold_on(after), patterns=clear((7, 33))).proven


# ---- the verdict's shape and purity -----------------------------------------------------------


def test_a_proven_verdict_has_qualifying_evidence_and_no_token() -> None:
    with pytest.raises(ValueError, match="evidence"):
        SendVerdict(proven=True, tokens=(), evidence=())
    with pytest.raises(ValueError, match="token"):
        SendVerdict(proven=False, tokens=(), evidence=())
    with pytest.raises(ValueError, match="token"):
        SendVerdict(proven=True, tokens=("no_match",), evidence=((7, 31),))


def test_the_verdict_is_pure() -> None:
    """Same inputs, same output; the module reads no clock and calls no port."""
    hold = scripted_hold(AFTER, acted=SEND)
    assert judge(hold) == judge(hold)
    tree = ast.parse(Path(inspect.getfile(verdict_module)).read_text(encoding="utf-8"))
    imported = {
        alias.name.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Import | ast.ImportFrom)
        for alias in (
            node.names if isinstance(node, ast.Import) else [ast.alias(node.module or "")]
        )
    }
    assert imported.isdisjoint({"time", "datetime", "random", "os", "threading"})
    params = inspect.signature(send_verdict).parameters.values()
    assert not [p for p in params if "Callable" in str(p.annotation)]


def test_every_token_the_verdict_returns_is_closed() -> None:
    """[V2.183] (4): the verdict's own tokens are a closed set outside `ClaimToken` (the model
    never sees a verdict token, so they have no legend line); the rest are strict-tier claim
    tokens passed through."""
    from tests.loop2.test_taught_tokens import STRICT_TIER  # noqa: PLC0415

    own = set(get_args(verdict_module.VerdictToken))
    assert own.isdisjoint(get_args(ClaimToken))
    assert own == set(verdict_module.OWN_TOKENS)
    shared = {"no_scope", "too_short", "landmarks_unread", "too_much_evidence"}
    claims = verdict_module.VERDICT_TOKENS - own
    assert STRICT_TIER | shared >= claims
    assert set(get_args(ClaimToken)) >= claims
    assert claims | own == verdict_module.VERDICT_TOKENS


def test_the_strict_marks_moved_to_the_live_builder_and_step_4_is_not_ready() -> None:
    """4c.4d3 (O15, [V2.103] Q9): the strict tier is built; the one step 4 mark left is the 4c.5
    live step 4 port builder's, which keeps `ready(4)` False. `ready` runs first: it imports every
    loop2 module, and each import registers its marks, so `PENDING` is complete when read."""
    assert ready(4) is False
    assert not {"steerai.loop2.claims.check_strict", "steerai.loop2.claims.strict_reason"} & PENDING
    assert "steerai.loop2.live_world.step4_ports" in PENDING


def _calls(path: Path, name: str) -> list[str]:
    """The functions of `path` holding a call of `name`."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [
        f.name
        for f in ast.walk(tree)
        if isinstance(f, ast.FunctionDef)
        for n in ast.walk(f)
        if isinstance(n, ast.Call)
        and (getattr(n.func, "id", None) == name or getattr(n.func, "attr", None) == name)
    ]


def test_the_verdict_is_called_from_one_place_and_the_runner_reaches_it_once() -> None:
    """4c.4d3 ([V2.186]): `send_judge.judge_send` is the verdict's one caller, and
    `_Run._judge_sent` is the one caller of that."""
    package = Path(inspect.getfile(verdict_module)).parent
    callers = {
        p.name: _calls(p, "send_verdict")
        for p in package.rglob("*.py")
        if p.name != "send_verdict.py" and _calls(p, "send_verdict")
    }
    assert callers == {"send_judge.py": ["judge_send"]}
    judges = {
        p.name: _calls(p, "judge_send") for p in package.rglob("*.py") if _calls(p, "judge_send")
    }
    assert judges == {"runner.py": ["_judge_sent"]}


# ---- [V2.188] SV-04, SV-05, SV-06: the hold's shape ------------------------------------------


def test_a_hold_with_reads_after_its_final_read_is_not_proven() -> None:
    """SV-04: the final read must be the LAST read of the hold."""
    hold = hold_on(AFTER)
    later = HoldRead("poll", hold.reads[0].report, poll_tier(AFTER), GUARD_MS + 100)
    shaped = dataclasses.replace(hold, reads=(*hold.reads, later))
    result = judge(shaped)
    assert not result.proven
    assert "final_not_last" in result.tokens


@pytest.mark.parametrize("which", ["at_ms", "taken_at"])
def test_read_times_that_go_backwards_are_not_proven(which: str) -> None:
    """SV-05: the reads' completion times and their snapshots' times rise from read to read."""
    first = dataclasses.replace(AFTER, taken_at=2.0)
    second = dataclasses.replace(AFTER, taken_at=1.0 if which == "taken_at" else 3.0)
    at = (3000, 2000) if which == "at_ms" else (2000, 3000)
    hold = hold_on(AFTER, ("poll", poll_tier(first), at[0]), ("poll", poll_tier(second), at[1]))
    result = judge(hold)
    assert not result.proven
    assert "clock_stepped_back" in result.tokens


def test_a_guard_below_the_watchs_own_guard_is_a_wiring_fault() -> None:
    """SV-06: the guard comes from `world.watch.SUBMIT_GUARD_S`; a lower one raises."""
    hold = held(("full", full(AFTER), GUARD_MS - 1000))
    with pytest.raises(ValueError, match="guard"):
        send_verdict(
            RECORD,
            hold,
            sent=SENT,
            span=SPAN,
            scope_document=(7, 1),
            patterns=clear((7, 31)),
            raw=EMPTIED,
            guard_ms=GUARD_MS - 1000,
            acted=SEND,
        )


def test_a_guard_one_below_the_watchs_own_guard_is_a_wiring_fault() -> None:
    """SV-06 at its boundary (tester A14): `MIN_GUARD_MS - 1` raises, `MIN_GUARD_MS` judges."""
    hold = hold_on(AFTER)
    kw = {"sent": SENT, "span": SPAN, "scope_document": (7, 1), "raw": EMPTIED, "acted": SEND}
    patterns = identified(clear((7, 31)), AFTER)
    with pytest.raises(ValueError, match="guard"):
        send_verdict(RECORD, hold, patterns=patterns, guard_ms=GUARD_MS - 1, **kw)  # type: ignore[arg-type]  # the verdict's own keywords
    assert send_verdict(RECORD, hold, patterns=patterns, guard_ms=GUARD_MS, **kw).proven  # type: ignore[arg-type]  # the verdict's own keywords


def test_an_unread_raw_value_never_exempts_the_composer() -> None:
    """[V2.172] (1) (tester A23): only a raw-empty value read lets the composer's placeholder
    through; unread, the placeholder back on the final read is an extra effect."""
    result = judge(hold_on(AFTER), raw=RawValueRead(None, None))
    assert "extra_effect" in result.tokens
    assert "extra_effect" not in judge(hold_on(AFTER)).tokens


def test_a_value_read_whose_name_differs_only_once_folded_is_unread() -> None:
    """[V2.196] (3) (tester A11): the identity check compares the raw name exactly, as the
    snapshot holds it; a name equal only after folding is another read."""
    folded = dataclasses.replace(EMPTIED, name="MESSAGE\u200b")
    assert "composer_unreadable" in judge(hold_on(AFTER), raw=folded).tokens


def test_a_token_seen_on_two_mid_reads_or_twice_on_the_final_is_filed_once() -> None:
    """[V2.196] (3) (tester A19, A20): each origin lists a token once."""
    banner = build(page(BUBBLE, BANNER, hint=HINT_BACK), taken_at=1.0)
    again = dataclasses.replace(banner, taken_at=2.0)
    hold = hold_on(AFTER, ("poll", poll_tier(banner), 1000), ("poll", poll_tier(again), 2000))
    assert judge(hold).mid_tokens == ("extra_effect",)
    other = dataclasses.replace(AFTER, hwnd=0x20)
    final = judge(held(("full", full(other), GUARD_MS)))
    assert final.final_tokens.count("window_changed") == 1


def test_a_verdict_with_no_scope_document_is_filed_final() -> None:
    """(tester A30): `no_scope` is the final read's."""
    paned = build([(*r[:1], "Pane", *r[2:]) if r[1] == "Document" else r for r in page(BUBBLE)])
    hold = held(("full", full(dataclasses.replace(paned, taken_at=5.0)), GUARD_MS))
    result = send_verdict(
        RECORD,
        hold,
        sent=SENT,
        span=SPAN,
        scope_document=None,
        patterns={},
        raw=EMPTIED,
        guard_ms=GUARD_MS,
        acted=SEND,
    )
    assert (result.tokens, result.final_tokens, result.mid_tokens) == (("no_scope",),) * 2 + ((),)


def _secure(final: Snapshot, how: str) -> Snapshot:
    if how == "flag":
        elements = [dataclasses.replace(e, secure=e.runtime_id == FIELD) for e in final.elements]
        return dataclasses.replace(final, elements=elements)
    field = next(e for e in final.elements if e.runtime_id == FIELD)
    return dataclasses.replace(final, unread_secure=frozenset({field.id}))


@pytest.mark.parametrize("how", ["flag", "unread_secure"])
def test_the_judge_never_reads_the_value_of_a_secure_field(how: str) -> None:
    """[V2.172] (2) (tester A12): no value read is ever made on a secure field, or on one whose
    secure flag was not read; the verdict then has the composer unread."""

    def never(_element: Element) -> RawValueRead:
        raise AssertionError("a value read on a secure field")

    hold = hold_on(_secure(AFTER, how))
    judged = judge_send(
        RECORD,
        hold,
        sent=SENT,
        span=SPAN,
        acted=SEND,
        scope_document=(7, 1),
        read_raw_value=never,
        read_pattern_facts=lambda _element: None,
        interrupted=lambda: None,
    )
    assert judged.raw == RawValueRead(None, None)
    assert "composer_unreadable" in judged.verdict.tokens


# ---- [V2.188] SV-07, SV-08: the exemption is by id, role and folded name ----------------------


@pytest.mark.parametrize(
    ("role", "name"),
    [("Text", "ok thanks - not sent"), ("Button", "ok thanks"), ("Text", "Retry")],
    ids=["other_name", "other_role", "renamed_status"],
)
def test_the_evidence_id_with_another_role_or_name_on_a_read_is_an_extra_effect(
    role: str, name: str
) -> None:
    other = (BUBBLE[0], ("t3", role, name, (7, 31), "b3"))
    mid = build(page(other, hint=HINT_BACK), taken_at=1.0)
    result = judge(hold_on(AFTER, ("poll", poll_tier(mid), 1000)))
    assert not result.proven
    assert "extra_effect" in result.tokens


def test_a_second_element_with_the_evidence_id_is_an_extra_effect() -> None:
    twin = (("twin", "Text", "Failed", (7, 31), "b3"),)
    after = build(page(BUBBLE, twin, hint=HINT_BACK), taken_at=5.0)
    result = judge(hold_on(after))
    assert not result.proven
    assert "extra_effect" in result.tokens


def test_a_case_or_space_difference_on_an_earlier_read_is_the_same_look() -> None:
    """The look is the folded name: the same bubble read as 'OK  thanks' earlier is exempt."""
    other = (BUBBLE[0], ("t3", "Text", "OK  thanks", (7, 31), "b3"))
    mid = build(page(other, hint=HINT_BACK), taken_at=1.0)
    assert judge(hold_on(AFTER, ("poll", poll_tier(mid), 1000))).proven


# ---- [V2.188] SV-09: the verdict checks the pattern read's identity again --------------------


@pytest.mark.parametrize(
    "changes",
    [{"runtime_id": (1, 1)}, {"role": "Button"}, {"name": "OK thanks"}],
    ids=["other_runtime_id", "other_role", "other_name"],
)
def test_a_pattern_read_of_another_identity_is_unread(changes: dict[str, object]) -> None:
    """A second check that can only fail closed: the port's check stays the first one."""
    read = dataclasses.replace(CLEAR, **changes)  # type: ignore[arg-type] # one field each, typed by the ids
    result = judge(hold_on(AFTER), patterns={(7, 31): read})
    assert result.evidence == ()
    assert not result.proven


# ---- [V2.188] SV-10: evidence once seen stays listed ----------------------------------------


@pytest.mark.parametrize("tier", ["poll", "full"])
def test_evidence_detached_and_attached_again_under_its_id_is_not_proven(tier: Tier) -> None:
    seen = build(page(BUBBLE, hint=HINT_BACK), taken_at=1.0)
    gone = build(page(hint=HINT_BACK), taken_at=2.0)
    read = poll_tier(gone) if tier == "poll" else full(gone)
    hold = hold_on(AFTER, ("poll", poll_tier(seen), 1000), (tier, read, 2000))
    result = judge(hold)
    assert not result.proven
    assert "evidence_gone" in result.tokens


def test_evidence_that_arrives_late_in_the_hold_proves() -> None:
    early = build(page(hint=HINT_BACK), taken_at=1.0)
    assert judge(hold_on(AFTER, ("poll", poll_tier(early), 1000))).proven


# ---- [V2.188] SV-11: one outermost evidence element ------------------------------------------


def test_two_outermost_evidence_elements_of_different_roles_are_a_duplicate() -> None:
    """Two copies of one message, a Group named the span and a separate bubble whose Text is
    named the span: a duplicate whatever their roles."""
    copies: tuple[Row, ...] = (
        ("g", "Group", "ok thanks", (7, 30), "thread"),
        ("c", "Group", "", (7, 32), "thread"),
        ("ct", "Text", "ok thanks", (7, 33), "c"),
    )
    after = build(page(copies, hint=HINT_BACK), taken_at=5.0)
    result = judge(hold_on(after), patterns=clear((7, 30), (7, 33)))
    assert result == SendVerdict(
        proven=False,
        tokens=("duplicate_effect",),
        evidence=((7, 30), (7, 33)),
        final_tokens=("duplicate_effect",),
    )


# ---- [V2.188] SV-13: an off-screen element is not evidence -----------------------------------


def test_an_off_screen_bubble_is_not_evidence() -> None:
    after = build(page(BUBBLE, hint=HINT_BACK), taken_at=5.0)
    hidden = [dataclasses.replace(e, offscreen=e.runtime_id == (7, 31)) for e in after.elements]
    result = judge(hold_on(dataclasses.replace(after, elements=hidden)))
    assert result.evidence == ()
    assert not result.proven
    assert set(result.tokens) >= {"no_match", "extra_effect"}


# ---- [V2.188] SV-31: a malformed parent chain ends, never loops ------------------------------


def cyclic(snapshot: Snapshot, a: tuple[int, ...], b: tuple[int, ...]) -> Snapshot:
    """`a` and `b` made each other's parent."""
    ids = {e.runtime_id: e.id for e in snapshot.elements}
    swap = {a: ids[b], b: ids[a]}
    elements = [
        dataclasses.replace(e, parent_id=swap.get(e.runtime_id, e.parent_id))
        for e in snapshot.elements
    ]
    return dataclasses.replace(snapshot, elements=elements)


def canned(after: Snapshot) -> HeldWatch:
    """A one-read hold with a canned report: the observer is not run on a malformed tree (its
    own loops are outside this PR, noted)."""
    seen = full(after)
    changed = report("content_changed")
    reads = (HoldRead("full", changed, seen, GUARD_MS),)
    return HeldWatch(
        changed,
        seen,
        None,
        None,
        True,
        reads=reads,
        final=0,
        final_stable=True,
        still_changing=False,
    )


@pytest.mark.parametrize(
    "pair",
    [((7, 30), (7, 31)), ((7, 12), (7, 13)), ((7, 3), (7, 30))],
    ids=["the_bubble", "elsewhere_in_the_page", "the_thread_and_bubble"],
)
def test_a_parent_cycle_on_the_final_read_ends_not_proven(
    pair: tuple[tuple[int, ...], tuple[int, ...]],
) -> None:
    result = judge(canned(cyclic(AFTER, *pair)))
    assert not result.proven


def test_a_parent_cycle_in_the_before_ends_not_proven() -> None:
    before = cyclic(BEFORE, (7, 12), (7, 13))
    record = dataclasses.replace(RECORD, before=before)
    result = judge(canned(AFTER), record=record)
    assert not result.proven
    assert "container_not_in_before" in result.tokens


# ---- [V2.188] SV-34: condition (b)'s survivor is still inside the container ------------------


def test_a_survivor_moved_out_of_the_container_does_not_count() -> None:
    """The container's earlier rows are still listed, but moved out of it by the final read."""
    head = [
        *NAV,
        ("main", "Group", "Conversation", MAIN, "doc"),
        ("thread", "List", "Messages", (7, 3), "main"),
    ]
    rows = [("b1", "Group", "", (7, 4), "thread"), ("t1", "Text", "hello there", (7, 5), "b1")]
    tail = page()[len(NAV) + len(THREAD) :]
    before = build([*head, *rows, *tail])
    moved = [(k, r, n, rid, "main" if k == "b1" else p) for k, r, n, rid, p in rows]
    after = build([*head, *BUBBLE, *moved, *page(hint=HINT_BACK)[len(NAV) + len(THREAD) :]])
    result = judge_on(before, after)
    assert not result.proven
    assert "container_held_nothing" in result.tokens


def test_a_wrapper_whose_name_folds_to_nothing_is_unnamed() -> None:
    """[V2.186] reads "unnamed" by the fold: a wrapper named only spaces or a zero-width space
    is the bubble's own unnamed wrapper (kills the tester's M02, which reads the raw name)."""
    wrapped = (("b3", "Group", " \u200b ", (7, 30), "thread"), BUBBLE[1])
    result = judge_on(BEFORE, build(page(wrapped, hint=HINT_BACK), taken_at=5.0))
    assert result == SendVerdict(proven=True, tokens=(), evidence=((7, 31),))


def test_a_twin_of_the_evidence_on_an_earlier_read_is_an_extra_effect() -> None:
    """SV-08: two elements carrying the evidence's id with its very look on one read."""
    twin = (("twin", "Text", "ok thanks", (7, 31), "b3"),)
    mid = build(page(BUBBLE, twin, hint=HINT_BACK), taken_at=1.0)
    result = judge(hold_on(AFTER, ("poll", poll_tier(mid), 1000)))
    assert not result.proven
    assert "extra_effect" in result.tokens
