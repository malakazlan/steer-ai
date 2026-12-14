"""PR 5.4 on a real page ([V2.202] 5): a physical click at a chosen point lands on the element
under that point, and a point whose hit fails the click hit rule sends nothing.

The page is served from a temp file in a Chrome this test starts with its own profile and stops;
no other window gets input. The target is a group holding a label at its left and a Delete
button at its right; the page names the tab after the element each click reaches, and a click
on the row's own text (a bare text node, whose click target is the row) `hit-row-label`. The
check is step 5's click hit rule (`loop2.aim.click_hit`), passed in as `hit_check` as 5.6 will
pass it. The label is a bare text node because, measured here on Chrome, a `<span>` label's
live raw-view parent is the span's node, which the snapshot does not hold, so rule 5 refuses it
(reported for 5.8)."""

from __future__ import annotations

import tempfile
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from steerai.action.dispositions import Delivery
from steerai.action.execution import UiaBindings
from steerai.action.physical import PhysicalAction, PhysicalExecutor
from steerai.errors import ErrorCode, SteerError
from steerai.loop2.aim import CLICK_HIT_REFUSED, click_hit
from steerai.loop2.live_world import UiaElements
from steerai.probes import win_input
from steerai.probes.chrome_a11y import CHROME_DEFAULT, launch_chrome, stop_chrome
from steerai.probes.uia_snapshot import UiaClient
from steerai.probes.win_input import acquire_foreground
from steerai.probes.windows import wait_window_for_pid, window_title
from steerai.world.elements import Box, Element
from steerai.world.model import Snapshot, WorldModel

pytestmark = [
    pytest.mark.windows,
    pytest.mark.skipif(not CHROME_DEFAULT.is_file(), reason="Chrome is not installed"),
    pytest.mark.usefixtures("warm_chrome"),
]
PORT = 9364
TITLE = "Aim"
PAGE = f"""<!doctype html><title>{TITLE}</title>
<div id="row" role="group" aria-label="Row"
 style="position:fixed;left:40px;top:60px;width:700px;height:120px;display:flex;
 align-items:center;justify-content:space-between;font:32px sans-serif;background:#eef">
Row label<button id="del" style="font:32px sans-serif">Delete</button>
</div>
<script>document.addEventListener("click", e => {{
 const left = e.target.id === "row" && e.offsetX < 200;
 document.title = "hit-" + e.target.id + (left ? "-label" : ""); }}, true);</script>"""
SETTLE_S = 0.5
"""Time for a click, had it gone out, to rename the tab (unmeasured; the positive case shows
the rename arrives within it)."""


@dataclass
class Page:
    hwnd: int
    model: WorldModel
    elements: UiaElements
    client: UiaClient


@pytest.fixture
def chrome(tmp_path: Path) -> Iterator[Page]:
    page = tmp_path / "aim.html"
    page.write_text(PAGE, encoding="utf-8")
    profile = Path(tempfile.mkdtemp(prefix="steer-physical-at-"))
    proc = launch_chrome(CHROME_DEFAULT, profile, PORT, page.as_uri(), window_size=(900, 600))
    try:
        window = wait_window_for_pid(
            proc.pid, title_contains="Google Chrome", image="chrome.exe", process=proc
        )
        acquire_foreground(window.hwnd)
        client = UiaClient()
        yield Page(window.hwnd, WorldModel(client), UiaElements(client, UiaBindings.load()), client)
    finally:
        stop_chrome(proc, profile)


class Reads:
    """`aim.HitReads` over the snapshot's live handles; a failed read is unread."""

    def __init__(self, page: Page, snapshot: Snapshot) -> None:
        self._page = page
        self._snapshot = snapshot

    def read_patterns(self, element: Element) -> frozenset[str] | None:
        try:
            return self._page.elements.acting_patterns(self._snapshot.handle(element.id))
        except SteerError:
            return None

    def read_editable(self, element: Element) -> bool | None:  # noqa: ARG002 - click_hit never reads it
        return None

    def read_has_text(self, element: Element) -> bool | None:  # noqa: ARG002 - click_hit never reads it
        return None

    def read_live_parent(self, element: Element) -> tuple[int, ...] | None:
        try:
            parent = self._page.elements.raw_parent(self._snapshot.handle(element.id))
        except SteerError:
            return None
        return parent or None

    def hit_at(self, point: tuple[int, int]) -> tuple[int, ...] | None:
        return self._page.client.runtime_id_at(*point) or None

    def root_at(self, point: tuple[int, int]) -> int | None:
        return win_input.root_hwnd_at(*point) or None


def _look(page: Page, max_s: float = 25.0) -> tuple[Snapshot, Element, Element, Element]:
    """The snapshot with the group, its label and its button, each exposed once."""
    deadline = time.monotonic() + max_s
    while True:
        snapshot = page.model.observe(page.hwnd, cap_s=5.0)
        found = {
            key: [e for e in snapshot.elements if (e.role, e.name) == key]
            for key in (("Group", "Row"), ("Text", "Row label"), ("Button", "Delete"))
        }
        if snapshot.stable and all(len(v) == 1 for v in found.values()):
            group, label, button = (v[0] for v in found.values())
            return snapshot, group, label, button
        if time.monotonic() >= deadline:
            raise AssertionError(f"the row never exposed once; {snapshot.node_count} nodes")
        time.sleep(0.3)


def _centre(box: Box) -> tuple[int, int]:
    return (box[0] + box[2]) // 2, (box[1] + box[3]) // 2


def _click_at(page: Page, at: tuple[int, int]) -> tuple[PhysicalAction, Snapshot]:
    snapshot, group, _label, _button = _look(page)
    check = click_hit(group, snapshot, Reads(page, snapshot))
    return PhysicalAction("click", group.id, at=at, hit_check=check), snapshot


def test_a_click_at_a_point_lands_on_the_element_under_it(chrome: Page) -> None:
    _snapshot, group, label, _button = _look(chrome)
    at = _centre(label.box)
    assert at != _centre(group.box), "the premise: the label is not at the group's centre"
    action, snapshot = _click_at(chrome, at)
    result = PhysicalExecutor().execute(action, snapshot)
    assert result.delivery is Delivery.DELIVERED_UNVERIFIED, result.to_dict()
    assert result.evidence["hit_after"] == "target"
    deadline = time.monotonic() + SETTLE_S
    while window_title(chrome.hwnd).startswith(TITLE) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert window_title(chrome.hwnd).startswith("hit-row-label")


def test_a_point_that_fails_the_hit_check_sends_nothing(chrome: Page) -> None:
    _snapshot, _group, _label, button = _look(chrome)
    action, snapshot = _click_at(chrome, _centre(button.box))
    result = PhysicalExecutor().execute(action, snapshot)
    assert result.delivery is Delivery.NOT_DELIVERED, result.to_dict()
    assert result.code is ErrorCode.GATE_BLOCKED
    assert result.evidence["detail"] == CLICK_HIT_REFUSED
    assert all(step.label != "mouse.click" for step in result.steps)
    time.sleep(SETTLE_S)
    assert window_title(chrome.hwnd).startswith(TITLE + " ")
