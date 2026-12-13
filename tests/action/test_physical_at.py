"""PR 5.4 (step-5 design 3.5, [V2.202] 5): a physical click at a chosen point.

`PhysicalAction.at` is a point in physical screen pixels. It requires `hit_check`, because
without one the hit test accepts anything inside the target. Admission refuses a point outside
the visible part (`clipped`) and runs the check there; the click goes to the cursor's actual
position, checked again there (FH-11); the last look refuses `target_moved` when the live
rectangle is not the one admitted, and otherwise keeps the point's offset inside it."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from steerai.action.dispositions import Delivery
from steerai.action.physical import PhysicalAction
from steerai.errors import ErrorCode
from tests.action.fakes import FakeHandle
from tests.action.test_physical import (  # noqa: F401 - fast_clock is a fixture
    CHILD_ID,
    TARGET_ID,
    FakeInput,
    _executor,
    _snapshot,
    fast_clock,
)
from tests.action.test_physical_tree import ITEM_ID, OPEN_BOX, _tree

pytestmark = pytest.mark.usefixtures("fast_clock")
AT = (20, 15)
"""Inside BOX (10, 10, 110, 50), away from its centre (60, 30)."""


@dataclass
class Checker:
    """A hit check that records where it ran and refuses on a chosen call."""

    refuse_on: int | None = None
    seen: list[tuple[tuple[int, ...], tuple[int, int]]] = field(default_factory=list)

    def __call__(self, hit: tuple[int, ...], point: tuple[int, int]) -> str | None:
        self.seen.append((hit, point))
        return "click_hit_refused" if len(self.seen) == self.refuse_on else None


def _click(at: tuple[int, int] = AT, check: Checker | None = None) -> PhysicalAction:
    return PhysicalAction(verb="click", element_id=1, at=at, hit_check=check or Checker())


class _MovingHandle(FakeHandle):
    """Answers the admission's two stable reads with the first box, then the second."""

    def __init__(self, first: tuple[int, int, int, int], second: tuple[int, int, int, int]) -> None:
        super().__init__(box=first)
        self._second = second
        self._reads = 0

    @property
    def CurrentBoundingRectangle(self) -> Any:  # noqa: N802 - COM naming
        self._reads += 1
        if self._reads > 2:
            self.box = self._second
        return FakeHandle.CurrentBoundingRectangle.fget(self)  # type: ignore[attr-defined]  # property on the base


# ---- construction ------------------------------------------------------------------------------


def test_physical_at_without_hit_check_raises() -> None:
    with pytest.raises(ValueError, match="at needs hit_check"):
        PhysicalAction(verb="click", element_id=1, at=AT)


def test_physical_at_without_hit_check_raises_when_run() -> None:
    """A frozen action forced past `__post_init__` is refused by the executor too."""
    action = _click()
    object.__setattr__(action, "hit_check", None)
    inputs = FakeInput()
    with pytest.raises(ValueError, match="at needs hit_check"):
        _executor(inputs).execute(action, _snapshot(FakeHandle()))
    assert inputs.moves == []
    assert inputs.clicks == []


@pytest.mark.parametrize(
    "verb_kwargs", [{"verb": "type", "text": "x"}, {"verb": "press", "chord": "ctrl+s"}]
)
def test_at_goes_with_click_only(verb_kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="goes with click"):
        PhysicalAction(element_id=1, at=AT, **verb_kwargs)


def test_at_defaults_to_none() -> None:
    assert PhysicalAction(verb="click", element_id=1).at is None


# ---- the click ---------------------------------------------------------------------------------


def test_click_at_lands_on_the_point_not_the_centre() -> None:
    inputs = FakeInput()
    check = Checker()
    result = _executor(inputs).execute(_click(check=check), _snapshot(FakeHandle()))
    assert inputs.moves == [AT]
    assert inputs.clicks == [AT]
    assert check.seen == [(TARGET_ID, AT), (TARGET_ID, AT)]
    assert result.delivery is Delivery.DELIVERED_UNVERIFIED
    assert result.evidence["clicked_at"] == list(AT)


def test_click_at_checks_and_clicks_the_cursors_actual_position() -> None:
    inputs = FakeInput(cursor_override=(21, 16))
    check = Checker()
    _executor(inputs).execute(_click(check=check), _snapshot(FakeHandle()))
    assert check.seen == [(TARGET_ID, AT), (TARGET_ID, (21, 16))]
    assert inputs.clicks == [(21, 16)]


def test_click_at_on_a_descendant_runs_the_check_with_that_hit() -> None:
    inputs = FakeInput(hits=[CHILD_ID])
    check = Checker()
    _executor(inputs).execute(_click(check=check), _snapshot(FakeHandle()))
    assert check.seen == [(CHILD_ID, AT), (CHILD_ID, AT)]
    assert inputs.clicks == [AT]


@pytest.mark.parametrize("refuse_on", [1, 2])
def test_a_point_that_fails_the_hit_check_sends_nothing(refuse_on: int) -> None:
    inputs = FakeInput()
    result = _executor(inputs).execute(
        _click(check=Checker(refuse_on=refuse_on)), _snapshot(FakeHandle())
    )
    assert inputs.clicks == []
    assert inputs.moves == ([] if refuse_on == 1 else [AT])
    assert result.delivery is Delivery.NOT_DELIVERED
    assert result.code is ErrorCode.GATE_BLOCKED
    assert result.evidence["detail"] == "click_hit_refused"


def test_click_at_in_another_window_at_the_cursor_is_refused() -> None:
    inputs = FakeInput()

    def covered(x: int, y: int) -> None:
        inputs.moves.append((x, y))
        inputs.root_at = 0x99

    inputs.move_cursor = covered  # type: ignore[method-assign]
    result = _executor(inputs).execute(_click(), _snapshot(FakeHandle()))
    assert inputs.clicks == []
    assert result.evidence["detail"] == "target_moved"


@pytest.mark.parametrize("at", [(9, 15), (110, 15), (20, 50), (200, 200)])
def test_a_point_outside_the_visible_part_is_clipped(at: tuple[int, int]) -> None:
    inputs = FakeInput()
    check = Checker()
    result = _executor(inputs).execute(_click(at=at, check=check), _snapshot(FakeHandle()))
    assert inputs.moves == []
    assert check.seen == []
    assert result.code is ErrorCode.ELEMENT_NOT_ACTIONABLE
    assert result.evidence["detail"] == "clipped"


@pytest.mark.parametrize("at", [(10, 10), (109, 49)])
def test_a_point_on_the_visible_parts_inner_edge_is_clicked(at: tuple[int, int]) -> None:
    inputs = FakeInput()
    _executor(inputs).execute(_click(at=at), _snapshot(FakeHandle()))
    assert inputs.clicks == [at]


def test_a_point_outside_the_window_is_clipped() -> None:
    inputs = FakeInput(window_box=(0, 0, 60, 800))
    result = _executor(inputs).execute(_click(at=(80, 30)), _snapshot(FakeHandle()))
    assert inputs.moves == []
    assert result.evidence["detail"] == "clipped"


@pytest.mark.parametrize(
    "second",
    [
        (11, 10, 111, 50),  # moved one pixel: the offset would land elsewhere
        (0, 10, 120, 50),  # grew around the same centre: v1's aim would not see it
        (10, 10, 110, 49),  # shrank at the bottom
    ],
)
def test_physical_at_refuses_target_moved_when_rectangle_changed(
    second: tuple[int, int, int, int],
) -> None:
    inputs = FakeInput()
    result = _executor(inputs).execute(
        _click(), _snapshot(_MovingHandle((10, 10, 110, 50), second))
    )
    assert inputs.moves == [AT]
    assert inputs.clicks == []
    assert result.delivery is Delivery.NOT_DELIVERED
    assert result.code is ErrorCode.ELEMENT_NOT_ACTIONABLE
    assert result.evidence["detail"] == "target_moved"


def test_click_at_refuses_when_the_point_left_the_visible_part() -> None:
    """Same rectangle, but the window shrank between admission and the last look."""
    inputs = FakeInput()

    def shrink(x: int, y: int) -> None:
        inputs.moves.append((x, y))
        inputs.window_box = (0, 0, 15, 800)

    inputs.move_cursor = shrink  # type: ignore[method-assign]
    result = _executor(inputs).execute(_click(), _snapshot(FakeHandle()))
    assert inputs.clicks == []
    assert result.evidence["detail"] == "target_moved"


def test_click_at_on_a_tree_item_ignores_the_own_row_aim() -> None:
    """A chosen point replaces v1's aim; on an open tree item that point may be anywhere the
    caller's check accepts, even below the own row v1 would aim at."""
    snapshot = _tree(OPEN_BOX)
    at = (140, 760)
    inputs = FakeInput(hits=[ITEM_ID], focused=ITEM_ID, window_box=(0, 0, 1500, 900))
    _executor(inputs).execute(_click(at=at), snapshot)
    assert inputs.clicks == [at]
