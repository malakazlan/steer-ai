"""[V2.228] (#602): the pre-gate scroll's quiet window starts when the first look after the
scroll returns, not at the scroll. Measured on real Chrome: a first look that itself took about
a second proved "one second unchanged" with that single look; the feed's lazy rows then landed
during the verify and the step ended `scope_churn` (the failed CI run, reproduced 3 of 3 with
the look slowed by 0.9 s). The deadline still counts from the scroll. Both quiet looks after a
scroll are covered: the pre-gate one (`_scroll_first`) and the one after a physical
`offscreen` refusal (`_scrolled_in_act`)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from steerai.action.dispositions import ActionResult
from steerai.errors import ErrorCode
from steerai.orchestrator.contracts import Step, Target
from steerai.orchestrator.loop import SCROLL_QUIET_S, SETTLE_AFTER_TYPE_CAP_S
from steerai.verify.predicates import Appeared
from steerai.world.elements import Element
from steerai.world.model import Snapshot
from tests.orchestrator.test_loop import Harness
from tests.orchestrator.test_pregate_scroll import DOC, Page, _harness, _refuse_once

LAZY_ROWS = 5


@dataclass
class TimedPage(Page):
    """The pregate `Page` on the harness clock: every look after the scroll takes `look_s`
    (the first one `first_look_s` when set), and from the second look after the scroll on the
    feed shows `LAZY_ROWS` rows it loaded lazily. The click adds a "More items" row."""

    clock: dict[str, float] = field(default_factory=lambda: {"t": 0.0})
    look_s: float = 0.0
    first_look_s: float | None = None
    lazy: bool = False
    churns_always: bool = False
    scrolled_at: float | None = None
    looks_after_scroll: int = 0
    looks: list[str] = field(default_factory=list)
    """The snapshot id of each look after the first scroll, in order."""
    returned_at: list[float] = field(default_factory=list)
    """When each of those looks returned, on the harness clock."""

    def observe(self, hwnd: int, **kwargs: Any) -> Snapshot:
        if self.scrolls == 0:
            return self._with_rows(super().observe(hwnd, **kwargs))
        self.looks_after_scroll += 1
        first = self.looks_after_scroll == 1
        spent = self.first_look_s if first and self.first_look_s is not None else self.look_s
        self.clock["t"] += spent
        snapshot = self._with_rows(super().observe(hwnd, **kwargs))
        self.looks.append(snapshot.id)
        self.returned_at.append(self.clock["t"])
        return snapshot

    def _with_rows(self, snapshot: Snapshot) -> Snapshot:
        rows: list[Element] = []
        if self.lazy and self.looks_after_scroll >= 2:
            rows += [_row(200 + n, f"Feed item {n}") for n in range(LAZY_ROWS)]
        if self.churns_always and self.scrolled:
            rows.append(_row(300 + self.observed, "loading"))
        if self.clicked:
            rows.append(_row(400, "More items"))
        elements = [e for e in snapshot.elements if e.role != "Text"] + rows
        return Snapshot(
            id=snapshot.id,
            hwnd=snapshot.hwnd,
            process=snapshot.process,
            title=snapshot.title,
            taken_at=snapshot.taken_at,
            elements=elements,
            node_count=len(elements),
            stable=True,
            handles=[e.runtime_id for e in elements],
        )


def _row(runtime: int, name: str) -> Element:
    return Element(
        id=runtime,
        depth=2,
        role="ListItem",
        name=name,
        box=(60, 10, 300, 30),
        runtime_id=(runtime,),
        parent_id=DOC.id,
    )


def _timed(page: TimedPage) -> tuple[Harness, list[str]]:
    """The pregate harness on `page`, with the snapshot id each click was given (its before)."""
    h = _harness(page)
    page.clock = h.clock
    befores: list[str] = []
    for executor in (h.semantic, h.physical):
        original = executor.execute

        def execute(action: Any, snapshot: Snapshot, _run: Any = original) -> ActionResult:
            if action.verb == "scroll_into_view":
                page.scrolled_at = page.clock["t"]
            if action.verb == "click":
                befores.append(snapshot.id)
            result: ActionResult = _run(action, snapshot)
            return result

        executor.execute = execute  # type: ignore[method-assign]  # record each click's before
    return h, befores


def _click(path: str = "semantic", risk: str = "R0") -> Step:
    return Step(
        id="c1",
        subgoal="g1",
        verb="click",
        target=Target(role="Button", name="Show more"),
        risk=risk,  # type: ignore[arg-type]  # a Risk literal from the parameter
        expect=Appeared(role="ListItem", name_pattern="More items"),
        path=path,  # type: ignore[arg-type]  # a path literal from the parameter
    )


def test_a_first_look_slower_than_the_window_is_not_quiet_by_itself() -> None:
    """The guard: the first look after the scroll takes the whole window and misses the lazy
    rows; the before of record is the second look, which has them, so the click's row is the
    only new one and the step verifies (before [V2.228]: `scope_churn`)."""
    page = TimedPage(lazy=True, first_look_s=SCROLL_QUIET_S)
    h, befores = _timed(page)
    result = h.session.run_step(_click())
    assert result.ok is True, result.to_dict()
    assert page.log == ["scroll_into_view", "click"]
    assert page.looks.index(befores[0]) >= 1, "the first look is never the before of record"


def test_the_quiet_window_starts_when_the_first_look_returns() -> None:
    """A fast first look behaves as before, apart from where the window starts: the before of
    record is a look taken at least SCROLL_QUIET_S after the first look returned."""
    page = TimedPage(look_s=0.3)
    h, befores = _timed(page)
    result = h.session.run_step(_click())
    assert result.ok is True, result.to_dict()
    assert page.log == ["scroll_into_view", "click"]
    assert result.evidence["scrolls"] == 1
    assert "settle" not in result.evidence, "never capped"
    before_returned = page.returned_at[page.looks.index(befores[0])]
    assert before_returned - page.returned_at[0] >= SCROLL_QUIET_S


def test_the_deadline_still_counts_from_the_scroll() -> None:
    """A page that never goes quiet, with one-second looks: refused `scroll_not_quiet` within
    SETTLE_AFTER_TYPE_CAP_S of the scroll plus one poll and one look, never that cap after the
    first look's return."""
    page = TimedPage(look_s=1.0, churns_always=True)
    h, _befores = _timed(page)
    result = h.session.run_step(_click())
    assert result.ok is False
    assert result.code is ErrorCode.UNSTABLE_UI
    assert result.evidence["detail"] == "scroll_not_quiet"
    assert page.scrolled_at is not None
    capped_after = page.returned_at[-1] - page.scrolled_at
    assert capped_after < SETTLE_AFTER_TYPE_CAP_S + 0.1 + 1.0
    assert capped_after < page.returned_at[0] - page.scrolled_at + SETTLE_AFTER_TYPE_CAP_S


def test_after_a_physical_offscreen_refusal_a_slow_first_look_is_not_quiet_by_itself() -> None:
    """The other quiet look after a scroll (`_scrolled_in_act`, OS-01r): the same start."""
    page = TimedPage(scrolled=True, lazy=True, first_look_s=SCROLL_QUIET_S)
    h, befores = _timed(page)
    _refuse_once(h, "offscreen")
    h.session.run_step(_click(path="physical", risk="R1"))
    assert page.log == ["scroll_into_view"]
    assert len(befores) == 2, "refused once, then clicked after the scroll"
    assert page.looks.index(befores[1]) >= 1, "the click's before is not the first look"
