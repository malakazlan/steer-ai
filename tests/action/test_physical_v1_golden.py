"""PR 5.4 (step-5 design 3.5, [V2.202] 5): `PhysicalAction.at` left None is v1's path byte for
byte. Each scenario drives the physical executor with every input-port call and every live
rectangle read recorded, and the whole trace (calls, arguments, answers, the result) must equal
the golden file captured from main before `at` existed. A new read, a moved check or a changed
point on the v1 path fails here."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest

from steerai.action.physical import PhysicalAction, PhysicalExecutor
from steerai.world.model import Snapshot
from tests.action.fakes import FakeHandle
from tests.action.test_physical import (  # noqa: F401 - fast_clock is a fixture
    CHILD_ID,
    PARENT_ID,
    TARGET_ID,
    FakeInput,
    _edit,
    _executor,
    _snapshot,
    fast_clock,
)
from tests.action.test_physical_tree import ITEM_ID, OPEN_BOX, _tree

pytestmark = pytest.mark.usefixtures("fast_clock")
GOLDEN = Path(__file__).with_name("physical_v1_golden.json")


@dataclass
class _Rects(FakeHandle):
    """A handle that records every live rectangle read and can move after a number of them."""

    moves_after: int | None = None
    moved_box: tuple[int, int, int, int] = (300, 300, 400, 340)
    reads: int = 0
    log: list[list[Any]] = field(default_factory=list)

    @property
    def CurrentBoundingRectangle(self) -> Any:  # noqa: N802 - COM naming
        self.reads += 1
        if self.moves_after is not None and self.reads > self.moves_after:
            self.box = self.moved_box
        self.log.append(["rect", list(self.box)])
        return FakeHandle.CurrentBoundingRectangle.fget(self)  # type: ignore[attr-defined]  # property on the base


class _Recorder:
    """Wraps a `FakeInput`; every port call goes into `log` with its arguments and answer."""

    def __init__(self, inner: FakeInput, log: list[list[Any]]) -> None:
        self._inner = inner
        self._log = log

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._inner, name)
        if not callable(attr):
            return attr

        def call(*args: Any) -> Any:
            answer = attr(*args)
            self._log.append([name, [_plain(a) for a in args], _plain(answer)])
            return answer

        return call


def _plain(value: Any) -> Any:
    if isinstance(value, tuple | list):
        return [_plain(v) for v in value]
    if value is None or isinstance(value, bool | int | float | str):
        return value
    return type(value).__name__


def _checker(log: list[list[Any]], refuse_on: int | None) -> Callable[..., str | None]:
    count = {"n": 0}

    def check(hit: tuple[int, ...], point: tuple[int, int]) -> str | None:
        count["n"] += 1
        log.append(["hit_check", list(hit), list(point)])
        return "click_hit_refused" if count["n"] == refuse_on else None

    return check


@dataclass(frozen=True)
class _Case:
    inputs: Callable[[], FakeInput]
    handle: Callable[[], _Rects] = _Rects
    snapshot: Callable[[_Rects], Snapshot] = _snapshot
    action: str = "click"
    refuse_on: int | None = None
    """None: no hit check; 0: a check that never refuses; n: refuses on its n-th call."""
    twice: bool = False


def _tree_snapshot(handle: _Rects) -> Snapshot:
    snapshot = _tree(OPEN_BOX)
    handle.box = OPEN_BOX
    handle.control_type = snapshot.handles[1].control_type
    handle.name = "Projects"
    handles = list(snapshot.handles)
    handles[1] = handle
    return replace(snapshot, handles=handles)


CASES: dict[str, _Case] = {
    "plain": _Case(FakeInput),
    "descendant_hit": _Case(lambda: FakeInput(hits=[CHILD_ID])),
    "hit_after_other": _Case(lambda: FakeInput(hits=[TARGET_ID, TARGET_ID, (9, 9)])),
    "covered": _Case(lambda: FakeInput(root_at=0x99)),
    "covered_in_window": _Case(lambda: FakeInput(hits=[(9, 9)])),
    "hit_test_miss": _Case(lambda: FakeInput(hits=[PARENT_ID])),
    "replaced_at_last_look": _Case(lambda: FakeInput(hits=[TARGET_ID, (9, 9)])),
    "cursor_mismatch": _Case(lambda: FakeInput(cursor_override=(63, 30))),
    "cursor_one_px": _Case(lambda: FakeInput(cursor_override=(61, 31))),
    "clipped": _Case(lambda: FakeInput(window_box=(500, 500, 900, 900))),
    "partly_visible": _Case(lambda: FakeInput(window_box=(0, 0, 60, 800))),
    "moved_at_last_look": _Case(FakeInput, handle=lambda: _Rects(moves_after=2)),
    "grew_at_last_look": _Case(
        FakeInput, handle=lambda: _Rects(moves_after=2, moved_box=(0, 10, 120, 50))
    ),
    "hit_check_passes": _Case(FakeInput, refuse_on=0),
    "hit_check_one_px": _Case(lambda: FakeInput(cursor_override=(61, 31)), refuse_on=0),
    "hit_check_refuses_at_admission": _Case(FakeInput, refuse_on=1),
    "hit_check_refuses_at_cursor": _Case(FakeInput, refuse_on=2),
    "double_click_wait": _Case(FakeInput, twice=True),
    "tree_own_row": _Case(
        lambda: FakeInput(hits=[ITEM_ID], focused=ITEM_ID, window_box=(0, 0, 1500, 900)),
        snapshot=_tree_snapshot,
    ),
    "press": _Case(FakeInput, action="press"),
    "type": _Case(FakeInput, action="type"),
}


def _action(case: _Case, log: list[list[Any]]) -> PhysicalAction:
    if case.action == "press":
        return PhysicalAction(verb="press", element_id=1, chord="ctrl+s")
    if case.action == "type":
        return PhysicalAction(verb="type", element_id=1, text="hi")
    check = None if case.refuse_on is None else _checker(log, case.refuse_on)
    return PhysicalAction(verb="click", element_id=1, hit_check=check)


def trace(name: str) -> list[list[Any]]:
    """The scenario's whole recorded run (needs `fast_clock` applied)."""
    case = CASES[name]
    log: list[list[Any]] = []
    inputs = case.inputs()
    handle = case.handle()
    handle.log = log
    if case.action == "type":
        edit = _edit()
        handle.patterns = edit.patterns
        handle.value = ""
        inputs.sink = handle
    snapshot = case.snapshot(handle)
    if case.action == "type":
        snapshot = _snapshot(handle, role="Edit")
    executor: PhysicalExecutor = _executor(_Recorder(inputs, log))  # type: ignore[arg-type]  # the recorder forwards every port call
    for _ in range(2 if case.twice else 1):
        result = executor.execute(_action(case, log), snapshot)
        log.append(["result", result.to_dict()])
    return log


@pytest.mark.parametrize("name", sorted(CASES))
def test_physical_action_without_at_is_v1_path(name: str) -> None:
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert json.loads(json.dumps(trace(name))) == golden[name]


def test_the_golden_file_covers_every_case() -> None:
    assert sorted(json.loads(GOLDEN.read_text(encoding="utf-8"))) == sorted(CASES)
