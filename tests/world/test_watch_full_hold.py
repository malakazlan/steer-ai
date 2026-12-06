"""[V2.171] Q-A, [V2.172] (1), packet 4c.4d O1 (d1 plumbing): the watch's full-hold mode.

Default off, the watch is the one step 3 and v1 run: the pins below were taken from main 045c93c
before the mode existed (the same reads, in the same order, at the same times, and the same
`Watched`). On, a submit watch never ends early on a conclusive report: it holds to the deadline
and returns every read of the hold, poll and full, with which read is the final full read and
whether that read was stable and whether its full read failed. Nothing judges them here (4c.4d2)
and nothing turns the mode on yet (4c.4d3)."""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from functools import partial
from typing import Any

import pytest

from steerai.errors import ErrorCode, SteerError
from steerai.world.effects import Observed, ValueFact, poll_tier
from steerai.world.watch import SUBMIT_GUARD_S, HeldWatch, Watched, watch
from tests.world.test_effects_conditions import BASE, FIELD, URL, Row, _snap
from tests.world.test_watch import Clock

ITEM2: Row = (5, "ListItem", "Red shoes", (9, 5), 3)
POLL_S, SETTLE_S = 0.1, 0.5
POLL_COST_S, FULL_COST_S = 0.01, 0.03
"""Each read takes time on the fake clock, so the pinned times are the reads' completions."""
FILLED = ValueFact(filled=True, digest="a")
EMPTY = ValueFact(filled=False, digest="b")


def _full(rows: Sequence[Row], **facts: Any) -> Observed:  # Any: Observed fields, mixed types
    return dataclasses.replace(Observed(snapshot=_snap(rows), url=URL, windows=(16,)), **facts)


class Page:
    """A page over time that logs each read: each frame is the screen from its time on, `facts`
    what the full tier adds from their own times on; `unstable` marks a frame's snapshot not
    stable; `fail_full_from` makes every full read from that time on raise."""

    def __init__(
        self,
        clock: Clock,
        frames: Sequence[tuple[float, Sequence[Row]]],
        facts: Sequence[tuple[float, dict[str, Any]]] = (),  # Any: Observed fields
        *,
        unstable_from: float | None = None,
        fail_full_from: float | None = None,
    ) -> None:
        self.clock, self.frames, self.facts = clock, frames, facts
        self.unstable_from = unstable_from
        self.fail_full_from = fail_full_from
        self.log: list[tuple[str, int]] = []

    def _at(self) -> int:
        return round(self.clock.t * 1000)

    def poll(self) -> Observed:
        self.clock.t += POLL_COST_S
        self.log.append(("poll", self._at()))
        rows = [r for t, r in self.frames if t <= self.clock.t][-1]
        stable = self.unstable_from is None or self.clock.t < self.unstable_from
        return poll_tier(_snap(rows, stable=stable))

    def full(self, seen: Observed) -> Observed:
        self.clock.t += FULL_COST_S
        self.log.append(("full", self._at()))
        if self.fail_full_from is not None and self.clock.t >= self.fail_full_from:
            raise SteerError(ErrorCode.PERCEPTION_DEGRADED, "full_read_failed")
        extra: dict[str, Any] = {}  # Any: Observed fields
        for t, facts in self.facts:
            if t <= self.clock.t:
                extra |= facts
        return dataclasses.replace(
            Observed(snapshot=seen.snapshot, url=URL, windows=(16,)), **extra
        )


def _watch(
    page: Page,
    before: Observed,
    clock: Clock,
    *,
    submit: bool = True,
    trigger: bool = False,
    deadline_s: float = SUBMIT_GUARD_S,
    full_hold: bool | None = None,
) -> Watched:
    """`full_hold` None leaves the keyword out (the default)."""
    run = partial(
        watch,
        page.poll,
        before,
        acted=FIELD[3],
        clock=clock.now,
        sleep=clock.sleep,
        poll_s=POLL_S,
        settle_s=SETTLE_S,
        deadline_s=deadline_s,
        full=page.full,
        trigger=trigger,
        submit=submit,
    )
    return run() if full_hold is None else run(full_hold=full_hold)


def _polls(first_ms: int, count: int) -> list[tuple[str, int]]:
    """`count` polls 110 ms apart (a 10 ms read, a 100 ms sleep) from `first_ms`."""
    return [("poll", first_ms + 110 * i) for i in range(count)]


# ---- the mode off: pinned from main 045c93c, before the mode existed -------------------------


def _early_submit() -> tuple[Page, Clock, Watched]:
    """A submit whose composer empties at 0.05 s: the first quiet-window full read is
    conclusive and ends the watch."""
    clock = Clock()
    page = Page(clock, [(0.0, BASE)], [(0.05, {"acted_value": EMPTY})])
    return page, clock, _watch(page, _full(BASE, acted_value=FILLED), clock)


def _timed_out_submit() -> tuple[Page, Clock, Watched]:
    """A submit that changes nothing: it holds to the guard."""
    clock = Clock()
    page = Page(clock, [(0.0, BASE)])
    return page, clock, _watch(page, _full(BASE), clock)


def _plain() -> tuple[Page, Clock, Watched]:
    """A non-submit, non-trigger watch: content appears at 0.2 s, it ends once settled."""
    clock = Clock()
    page = Page(clock, [(0.0, BASE), (0.2, [*BASE, ITEM2])])
    return page, clock, _watch(page, _full(BASE), clock, submit=False)


TIMED_OUT_LOG = [
    *_polls(10, 6), ("full", 590),
    *_polls(700, 5), ("full", 1170),
    *_polls(1280, 5), ("full", 1750),
    *_polls(1860, 5), ("full", 2330),
    *_polls(2440, 5), ("full", 2910),
    *_polls(3020, 5), ("full", 3490),
    *_polls(3600, 5), ("full", 4070),
    *_polls(4180, 5), ("full", 4650),
    *_polls(4760, 4), ("full", 5120),
]  # fmt: skip
"""The timed-out submit's reads on main 045c93c: a full read at each quiet window's end, the
last one at the guard."""


def test_off_a_submit_that_ends_early_reads_and_returns_as_before() -> None:
    page, clock, result = _early_submit()
    assert page.log == [*_polls(10, 6), ("full", 590)]
    assert round(clock.t * 1000) == 590
    assert type(result) is Watched
    assert result.after.acted_value == EMPTY
    assert result.report.classes == frozenset({"own_value"})
    assert dataclasses.astuple(result)[2:] == (590, None, False, "full", 0, 590, (6, 60, 1, 30))


def test_off_a_submit_that_times_out_reads_and_returns_as_before() -> None:
    page, clock, result = _timed_out_submit()
    assert page.log == TIMED_OUT_LOG
    assert round(clock.t * 1000) == 5120
    assert type(result) is Watched
    assert result.report.classes == frozenset({"none"})
    assert dataclasses.astuple(result)[2:] == (None, None, True, None, 8, None, (45, 450, 9, 270))


def test_off_a_plain_watch_reads_and_returns_as_before() -> None:
    page, clock, result = _plain()
    assert page.log == [*_polls(10, 8), ("full", 810)]
    assert round(clock.t * 1000) == 810
    assert type(result) is Watched
    assert result.report.classes == frozenset({"content_changed"})
    assert dataclasses.astuple(result)[2:] == (230, 230, False, "poll", 0, None, (8, 80, 1, 30))


@pytest.mark.parametrize("make", [_early_submit, _timed_out_submit, _plain])
def test_off_by_default_equals_off_by_keyword(make: Any) -> None:  # Any: one of the makers
    """The keyword's default is off: the same reads and an equal `Watched`."""
    page, _, result = make()
    clock = Clock()
    again = Page(clock, page.frames, page.facts)
    before = _full(BASE, acted_value=FILLED) if make is _early_submit else _full(BASE)
    submit = make is not _plain
    off = _watch(again, before, clock, submit=submit, full_hold=False)
    assert again.log == page.log
    assert off == result
    assert type(off) is Watched


# ---- the mode on ------------------------------------------------------------------------------


def _held(page: Page, before: Observed, clock: Clock) -> HeldWatch:
    result = _watch(page, before, clock, full_hold=True)
    assert type(result) is HeldWatch
    return result


def test_on_a_composer_that_empties_at_0_3_s_still_holds_the_full_guard() -> None:
    clock = Clock()
    page = Page(clock, [(0.0, BASE)], [(0.3, {"acted_value": EMPTY})])
    result = _held(page, _full(BASE, acted_value=FILLED), clock)
    assert clock.t >= SUBMIT_GUARD_S
    assert result.timed_out is True
    assert result.conclusive_ms == 590, "the first conclusive read is still logged"
    assert page.log == TIMED_OUT_LOG, "the same reads as a hold with nothing conclusive"


def test_on_every_read_of_the_hold_is_returned_in_order_with_its_tier_and_time() -> None:
    clock = Clock()
    page = Page(clock, [(0.0, BASE), (0.25, [*BASE, ITEM2])], [(0.3, {"acted_value": EMPTY})])
    result = _held(page, _full(BASE, acted_value=FILLED), clock)
    assert [(r.tier, r.at_ms) for r in result.reads] == page.log
    assert all(r.seen.tier == r.tier for r in result.reads)
    polls = [r for r in result.reads if r.tier == "poll"]
    assert "content_changed" not in polls[0].report.classes
    assert "content_changed" in polls[-1].report.classes
    fulls = [r for r in result.reads if r.tier == "full"]
    assert fulls[0].report.classes == frozenset({"content_changed", "own_value"})


def test_on_the_final_full_read_is_identified_and_is_the_watchs_own() -> None:
    clock = Clock()
    page = Page(clock, [(0.0, BASE)], [(0.3, {"acted_value": EMPTY})])
    result = _held(page, _full(BASE, acted_value=FILLED), clock)
    assert result.final == len(result.reads) - 1
    final = result.reads[result.final]
    assert (final.tier, final.at_ms) == ("full", 5120)
    assert final.seen is result.after
    assert final.report == result.report
    assert result.final_stable is True
    assert result.still_changing is False
    assert result.full_error is None


def test_on_a_failing_final_full_read_is_reported_failed_not_raised() -> None:
    clock = Clock()
    page = Page(clock, [(0.0, BASE)], fail_full_from=5.0)
    result = _held(page, _full(BASE), clock)
    assert result.full_error is ErrorCode.PERCEPTION_DEGRADED
    assert result.final is None
    assert page.log[-1] == ("full", 5120)
    assert [(r.tier, r.at_ms) for r in result.reads] == page.log[:-1]
    assert result.after is result.reads[-1].seen
    assert result.after.tier == "poll"
    assert result.timed_out is True


def test_on_a_full_read_failing_inside_the_hold_raises_as_today() -> None:
    """A port error during the hold is no verdict ([V2.172] invariants): only the final full
    read's failure is carried."""
    clock = Clock()
    page = Page(clock, [(0.0, BASE)], fail_full_from=2.0)
    with pytest.raises(SteerError):
        _watch(page, _full(BASE), clock, full_hold=True)


def test_on_an_unstable_final_read_is_reported_unstable() -> None:
    clock = Clock()
    page = Page(clock, [(0.0, BASE)], unstable_from=4.9)
    result = _held(page, _full(BASE), clock)
    assert result.final is not None
    assert result.reads[result.final].seen.snapshot.stable is False
    assert result.final_stable is False


def test_on_a_final_read_still_growing_is_reported_still_changing() -> None:
    clock = Clock()
    frames: list[tuple[float, Sequence[Row]]] = [(0.0, BASE)]
    frames += [(4.0 + 0.05 * i, [*BASE, (5, "ListItem", f"Red {i}", (9, 5), 3)]) for i in range(60)]
    page = Page(clock, frames)
    result = _held(page, _full(BASE), clock)
    assert result.final is not None
    assert result.still_changing is True


def test_on_a_quiet_end_is_not_still_changing() -> None:
    clock = Clock()
    page = Page(clock, [(0.0, BASE), (1.0, [*BASE, ITEM2])])
    result = _held(page, _full(BASE), clock)
    assert result.still_changing is False
    assert result.final_stable is True


def test_the_mode_needs_a_submit_watch() -> None:
    clock = Clock()
    page = Page(clock, [(0.0, BASE)])
    with pytest.raises(ValueError, match="full hold"):
        _watch(page, _full(BASE), clock, submit=False, trigger=True, full_hold=True)
    assert page.log == []


def test_a_held_watch_is_never_equal_to_a_plain_one() -> None:
    """The default path's `Watched` is untouched: a held result is another type."""
    clock = Clock()
    page = Page(clock, [(0.0, BASE)])
    held = _held(page, _full(BASE), clock)
    plain = Watched(*[getattr(held, f.name) for f in dataclasses.fields(Watched)])
    assert held != plain
    assert [f.name for f in dataclasses.fields(Watched)] == [
        "report", "after", "first_change_ms", "settled_ms", "timed_out", "seen_by",
        "weak_reads", "conclusive_ms", "read_cost",
    ]  # fmt: skip
