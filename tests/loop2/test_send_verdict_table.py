"""The #561 tester's table for the strict send verdict, ported ([V2.186], [V2.188]): every
proving case proves, every refusing case ends not proven with closed tokens, malformed inputs
never raise, and the four mutants the tester found alive in the builder's suite are killed here
(M20, M13, M06, M14)."""

from __future__ import annotations

import dataclasses

import pytest

from steerai.loop2.loop import RawValueRead
from steerai.loop2.send_verdict import VERDICT_TOKENS, SendVerdict
from steerai.world.effects import ValueFact
from steerai.world.watch import HeldWatch
from tests.loop2 import send_verdict_table as table


@pytest.mark.parametrize("name", sorted(table.PROVE))
def test_proves(name: str) -> None:
    verdict = table.PROVE[name]()
    assert verdict.proven, verdict
    assert verdict.tokens == ()
    assert verdict.evidence


@pytest.mark.parametrize("name", sorted(set(table.REFUSE) - table.FACTS_PROVEN))
def test_refuses(name: str) -> None:
    verdict = table.REFUSE[name]()
    assert not verdict.proven, verdict
    assert verdict.tokens
    assert set(verdict.tokens) <= VERDICT_TOKENS


@pytest.mark.parametrize("name", sorted(table.FACTS_PROVEN))
def test_recorded_fact_still_proves(name: str) -> None:
    """[V2.188] SV-03/SV-12 and the fold (NFKC, whitespace collapsed, format characters
    dropped, case folded): pinned as what the rule does, not as a judgement."""
    assert table.REFUSE[name]().proven


@pytest.mark.parametrize("name", sorted(table.MALFORMED))
def test_malformed_never_raises_and_tokens_are_closed(name: str) -> None:
    verdict = table.MALFORMED[name]()
    assert verdict.proven == (verdict.tokens == ())
    assert set(verdict.tokens) <= VERDICT_TOKENS


@pytest.mark.parametrize(
    ("changes", "token"),
    [({"offscreen": True}, "no_match"), ({"box": (0, 0, 0, 0)}, "no_match")],
    ids=["off_screen", "zero_area"],
)
def test_an_off_screen_or_zero_area_bubble_is_not_proven(
    changes: dict[str, object], token: str
) -> None:
    """[V2.188] SV-13: off-screen is not evidence; a zero-area bubble is T1's `no_match`."""
    elements = [
        dataclasses.replace(e, **changes) if e.runtime_id == (9, 28) else e  # type: ignore[arg-type] # one Element field each
        for e in table.AFTER.elements
    ]
    after = dataclasses.replace(table.AFTER, elements=elements)
    hold = table.hold(table.BEFORE, [("full", after, table.GUARD)], acted=table.SEND)
    verdict = table.judge(table.BEFORE, hold, acted=table.SEND, patterns=table.TXT)
    assert not verdict.proven
    assert token in verdict.tokens


def test_the_verdict_and_hold_shapes_are_guarded() -> None:
    with pytest.raises(ValueError, match="a verdict is proven with no token"):
        SendVerdict(True, ("extra_effect",), ((1,),))
    with pytest.raises(ValueError, match="a proven verdict holds one to four"):
        SendVerdict(True, (), ())
    with pytest.raises(ValueError, match="a proven verdict holds one to four"):
        SendVerdict(True, (), ((1,), (2,), (3,), (4,), (5,)))
    with pytest.raises(ValueError, match="a verdict is proven with no token"):
        SendVerdict(False, (), ())
    with pytest.raises(ValueError, match="where it came from"):
        SendVerdict(False, ("no_match",), ())
    with pytest.raises(ValueError, match="where it came from"):
        SendVerdict(False, ("no_match",), (), final_tokens=("no_match", "unstable"))
    assert SendVerdict(False, ("unstable",), (), mid_tokens=("unstable",)).final_tokens == ()
    with pytest.raises(ValueError, match="raw_empty and fact come from one read"):
        RawValueRead(True, None)
    with pytest.raises(ValueError, match="a raw-empty field is never filled"):
        RawValueRead(True, ValueFact(filled=True, digest="x"))
    hold = table.hold(
        table.BEFORE, [("poll", table.AFTER, 1000), ("full", table.AFTER, 5000)], acted=table.SEND
    )
    with pytest.raises(ValueError, match="the final read of a held watch is a full read"):
        dataclasses.replace(hold, final=0)
    with pytest.raises(ValueError, match="the final read of a held watch is a full read"):
        HeldWatch(
            hold.report,
            hold.after,
            None,
            None,
            True,
            reads=(),
            final=0,
            final_stable=True,
            still_changing=False,
        )


def test_a_composer_remounted_with_a_new_runtime_id_is_gone() -> None:
    """M13: the composer is found by RuntimeId, never by role."""
    remounted: table.Row = ("edit", "Edit", "Write a message", (9, 99), "form")
    rows = [r if r[0] != "edit" else remounted for r in table.page(table.OLD_GROUPS, table.BUBBLE)]
    verdict = table.simple(table.page(table.OLD_GROUPS), rows)
    assert not verdict.proven
    assert "composer_gone" in verdict.tokens


def test_container_that_held_the_composer_in_the_before_holds_field() -> None:
    """M20: the composer's form sat inside the thread in the before and moved out to the
    landmark by the final read: condition (c) reads the before too."""
    form_in = [
        (k, r, n, rid, "thread" if k == "form" else p) for k, r, n, rid, p in table.composer()
    ]
    before = [*table.HEAD, *table.OLD_GROUPS, *form_in]
    after = [*table.HEAD, *table.OLD_GROUPS, *table.BUBBLE, *table.composer()]
    verdict = table.simple(before, after)
    assert not verdict.proven
    assert "container_holds_field" in verdict.tokens


def test_a_selectable_list_item_is_not_evidence() -> None:
    """M06: a ListItem with selection True is not evidence."""
    verdict = table.REFUSE["listitem_selection_True"]()
    assert verdict.evidence == ()
    assert not verdict.proven


def test_a_hold_that_did_not_time_out_is_hold_short_even_at_the_guard() -> None:
    """M14: `timed_out` False at 5000 ms."""
    verdict = table.REFUSE["not_timed_out_at_5000"]()
    assert "hold_short" in verdict.tokens
