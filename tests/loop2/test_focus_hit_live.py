"""[V2.122] SL-02 on a real page: a v2 focus on a Document whose centre is a link, or a clickable
span, sends nothing and the page does not navigate; plain text and a rich composer's own text are
still focused. Each test serves its own local page in a Chrome it starts and stops; nothing else
is touched."""

from __future__ import annotations

import json
import logging
import tempfile
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from steerai.action.dispositions import ActionResult, Delivery
from steerai.action.execution import UiaBindings
from steerai.action.physical import PhysicalAction, PhysicalExecutor
from steerai.loop2.focus_hit import FOCUS_WOULD_ACTIVATE, focus_hit
from steerai.loop2.live_world import UiaElements
from steerai.probes.chrome_a11y import CHROME_DEFAULT, launch_chrome, stop_chrome
from steerai.probes.uia_snapshot import UiaClient
from steerai.probes.win_input import acquire_foreground
from steerai.probes.windows import wait_window_for_pid, window_title
from steerai.world.elements import Element
from steerai.world.model import Snapshot, WorldModel

pytestmark = [
    pytest.mark.windows,
    pytest.mark.skipif(not CHROME_DEFAULT.is_file(), reason="Chrome is not installed"),
    pytest.mark.usefixtures("warm_chrome"),
]
LOG = logging.getLogger(__name__)
FILL = "position:fixed;inset:0;display:flex;align-items:center;justify-content:center;"
GONE = "<script>addEventListener('hashchange',()=>{document.title='navigated'})</script>"
LINK_PAGE = (
    f'<title>Inbox</title><a href="#gone" style="{FILL}font:40px sans-serif">Delete all</a>{GONE}'
)
SPAN_PAGE = (
    f'<title>Inbox</title><span style="{FILL}font:40px sans-serif" '
    "onclick=\"location.hash='gone'\">Delete all</span>" + GONE
)
TEXT_PAGE = f'<title>Inbox</title><p style="{FILL}margin:0;font:40px sans-serif">Welcome back</p>'
COMPOSER_PAGE = (
    f'<title>Inbox</title><div contenteditable="true" role="textbox" aria-multiline="true" '
    f'aria-label="Message body" style="{FILL}font:40px sans-serif">Hello there</div>'
)

INPUT = "font:20px sans-serif;width:320px;padding:6px"
INPUT_PAGES = {
    "value": (
        f'<title>Form</title><input aria-label="Full name" value="Ada Lovelace" style="{INPUT}">'
    ),
    "placeholder": (
        f'<title>Form</title><input aria-label="Full name" placeholder="Your name" style="{INPUT}">'
    ),
    "empty": f'<title>Form</title><input aria-label="Full name" style="{INPUT}">',
}
"""Gallery-style `<input>` fields as stage 1's g22/g23 type into, each focused before typing."""


@dataclass
class Page:
    hwnd: int
    model: WorldModel
    elements: UiaElements
    client: UiaClient


@pytest.fixture
def chrome(tmp_path: Path, request: pytest.FixtureRequest) -> Iterator[Page]:
    page = tmp_path / "page.html"
    page.write_text(request.param, encoding="utf-8")
    profile = Path(tempfile.mkdtemp(prefix="steer-focus-hit-"))
    proc = launch_chrome(CHROME_DEFAULT, profile, 9343, page.as_uri(), window_size=(900, 600))
    try:
        window = wait_window_for_pid(
            proc.pid, title_contains="Google Chrome", image="chrome.exe", process=proc
        )
        acquire_foreground(window.hwnd)
        client = UiaClient()
        elements = UiaElements(client, UiaBindings.load())
        yield Page(window.hwnd, WorldModel(client), elements, client)
    finally:
        stop_chrome(proc, profile)


def _look(page: Page, role: str, name: str, max_s: float = 25.0) -> tuple[Snapshot, Element]:
    deadline = time.monotonic() + max_s
    while True:
        snapshot = page.model.observe(page.hwnd, cap_s=5.0)
        found = [e for e in snapshot.elements if e.role == role and e.name == name]
        if len(found) == 1 and snapshot.stable:
            return snapshot, found[0]
        if time.monotonic() >= deadline:
            raise AssertionError(f"{role} {name!r} never exposed once; {snapshot.node_count} nodes")
        time.sleep(0.3)


@dataclass
class Focused:
    result: ActionResult
    target: Element
    hits: list[str]
    """What the hit check saw under the point, each time: `target` or the element's role."""
    check_ms: list[float]


def _focus(page: Page, role: str, name: str) -> Focused:
    snapshot, target = _look(page, role, name)

    def patterns(element: Element) -> frozenset[str] | None:
        return page.elements.acting_patterns(snapshot.handle(element.id))

    rule = focus_hit(target, snapshot, patterns)
    hits: list[str] = []
    check_ms: list[float] = []

    def check(hit: tuple[int, ...]) -> str | None:
        found = [e.role for e in snapshot.elements if e.runtime_id == hit]
        hits.append("target" if hit == target.runtime_id else "/".join(found) or "unlisted")
        started = time.perf_counter()
        verdict = rule(hit)
        check_ms.append(round((time.perf_counter() - started) * 1000, 2))
        return verdict

    result = PhysicalExecutor().execute(
        PhysicalAction("click", target.id, hit_check=check), snapshot
    )
    time.sleep(0.5)  # a navigation, had the click gone, renames the tab within this
    measured = {"target": role, "delivery": result.delivery.value, "hits": hits, "ms": check_ms}
    LOG.info(json.dumps(measured))
    return Focused(result, target, hits, check_ms)


def _navigated(page: Page) -> bool:
    return "navigated" in window_title(page.hwnd)


@pytest.mark.parametrize("chrome", [LINK_PAGE, SPAN_PAGE], indirect=True)
def test_a_focus_on_a_document_whose_centre_acts_sends_nothing(chrome: Page) -> None:
    result = _focus(chrome, "Document", "Inbox").result
    assert result.delivery is Delivery.NOT_DELIVERED, result.evidence
    assert result.evidence["detail"] == FOCUS_WOULD_ACTIVATE
    assert result.steps == []
    assert not _navigated(chrome)


@pytest.mark.parametrize("chrome", [TEXT_PAGE], indirect=True)
def test_a_focus_on_a_documents_plain_text_is_sent(chrome: Page) -> None:
    result = _focus(chrome, "Document", "Inbox").result
    assert result.delivery is not Delivery.NOT_DELIVERED, result.evidence
    assert not _navigated(chrome)


@pytest.mark.parametrize("chrome", [COMPOSER_PAGE], indirect=True)
def test_a_focus_on_a_rich_composer_over_its_own_text_is_sent(chrome: Page) -> None:
    result = _focus(chrome, "Edit", "Message body").result
    assert result.delivery is not Delivery.NOT_DELIVERED, result.evidence


@pytest.mark.parametrize("chrome", list(INPUT_PAGES.values()), ids=list(INPUT_PAGES), indirect=True)
def test_a_focus_on_an_input_field_is_sent_and_the_field_takes_focus(chrome: Page) -> None:
    """[V2.124]: stage 1's Edit path (g22/g23) focuses an `<input>` before typing."""
    focused = _focus(chrome, "Edit", "Full name")
    assert focused.result.delivery is not Delivery.NOT_DELIVERED, focused.result.evidence
    assert focused.hits
    assert all(h in {"target", "Text"} for h in focused.hits), focused.hits
    assert chrome.client.focused_runtime_id() == focused.target.runtime_id
