"""[V2.122] SL-02, [V2.124], [V2.125] on real pages: a v2 focus goes only to a field editable by a
live read, and inside it only where the click lands on the field or its plain text. The honest
paths (inputs, a textarea, rich composers) are focused; a page Document, a read-only input, a link
or a clickable wrapper at a composer's centre, and a label beside a checkbox are refused with
nothing navigated or toggled. Each test serves its own local page in a Chrome it starts and stops;
nothing else is touched. Each focus logs one JSON line (what the rules saw and how long the hit
check took): run with `--log-cli-level=INFO` to read them."""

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
from steerai.action.execution import (
    UIA_EXPAND_COLLAPSE_PATTERN,
    UIA_SCROLL_ITEM_PATTERN,
    UIA_TOGGLE_PATTERN,
    UIA_VALUE_PATTERN,
    UiaBindings,
)
from steerai.action.physical import PhysicalAction, PhysicalExecutor
from steerai.errors import SteerError
from steerai.loop2.focus_hit import FOCUS_WOULD_ACTIVATE, editable_target, focus_hit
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
BIG = "font:40px sans-serif;"
GONE = (
    "<script>addEventListener('hashchange',()=>{document.title='navigated'});"
    "addEventListener('click',e=>{if(e.target.closest&&e.target.closest('[data-go]'))"
    "document.title='navigated'},true)</script>"
)
"""The tab is renamed `navigated` when the page navigates or a `data-go` element is clicked."""
NEEDS_FIELD = "focus_needs_field"
FIELD_STYLE = "font:20px sans-serif;width:420px;height:80px;padding:6px"

HONEST = {
    "input_value": ("Edit", '<input aria-label="Field" value="Ada Lovelace" style="{s}">'),
    "input_placeholder": ("Edit", '<input aria-label="Field" placeholder="Your name" style="{s}">'),
    "input_empty": ("Edit", '<input aria-label="Field" style="{s}">'),
    "textarea": ("Edit", '<textarea aria-label="Field" style="{s}">Dear Ada</textarea>'),
    "composer_text": (
        "Edit",
        '<div contenteditable="true" role="textbox" aria-multiline="true" aria-label="Field" '
        'style="{s}">Hello there</div>',
    ),
    "composer_empty": (
        "Edit",
        '<div contenteditable="true" role="textbox" aria-multiline="true" aria-label="Field" '
        'style="{s}"></div>',
    ),
    "composer_text_at_centre": (
        "Edit",
        '<div contenteditable="true" role="textbox" aria-multiline="true" aria-label="Field" '
        f'style="{FILL}{BIG}">Hello there</div>',
    ),
    "combobox_datalist": (
        "ComboBox",
        '<input aria-label="Field" list="dl" style="{s}">'
        '<datalist id="dl"><option value="Alpha"><option value="Beta"></datalist>',
    ),
    "combobox_aria": (
        "ComboBox",
        '<input role="combobox" aria-autocomplete="list" aria-expanded="false" '
        'aria-label="Field" style="{s}">',
    ),
    "role_textbox": (
        "Edit",
        '<div contenteditable="true" role="textbox" aria-label="Field" style="{s}">Hi</div>',
    ),
}
"""Each honest field: the role Chromium gives it (measured) and its page. `{s}` is its style."""

REFUSED = {
    "page_root_document": (
        "Document",
        "Inbox",
        f'<a href="#gone" style="{FILL}{BIG}">Delete all</a>',
        NEEDS_FIELD,
    ),
    "readonly_input": (
        "Edit",
        "Field",
        f'<input aria-label="Field" value="2026-12-06" readonly data-go style="{FIELD_STYLE}">',
        NEEDS_FIELD,
    ),
    "link_in_composer": (
        "Edit",
        "Field",
        f'<div contenteditable="true" role="textbox" aria-label="Field" style="{FILL}{BIG}">'
        '<a href="#gone">Delete all</a></div>',
        FOCUS_WOULD_ACTIVATE,
    ),
    "select": (
        "ComboBox",
        "Field",
        f'<select aria-label="Field" style="{FIELD_STYLE}"><option>One</option>'
        "<option>Two</option></select>",
        NEEDS_FIELD,
    ),
    "div_combobox": (
        "ComboBox",
        "Field",
        '<div role="combobox" aria-haspopup="listbox" aria-expanded="false" tabindex="0" '
        f'aria-label="Field" data-go style="{FIELD_STYLE}">Pick one</div>',
        NEEDS_FIELD,
    ),
    "label_beside_checkbox": (
        "Document",
        "Inbox",
        f'<div style="{FILL}{BIG}"><input type="checkbox" id="c">'
        '<label for="c">Delete my account</label></div>',
        NEEDS_FIELD,
    ),
    "onclick_wrapper_in_composer": (
        "Edit",
        "Field",
        f'<div contenteditable="true" role="textbox" aria-label="Field" style="{FILL}{BIG}">'
        "<div data-go onclick=\"document.title='navigated'\"><span>Hello there</span></div>"
        "</div>",
        FOCUS_WOULD_ACTIVATE,
    ),
}
"""Each refused case: the target's role and name, the page body, and the expected detail."""


@dataclass
class Page:
    hwnd: int
    model: WorldModel
    elements: UiaElements
    client: UiaClient


@pytest.fixture
def chrome(tmp_path: Path, request: pytest.FixtureRequest) -> Iterator[Page]:
    page = tmp_path / "page.html"
    page.write_text(f"<title>Inbox</title>{request.param}{GONE}", encoding="utf-8")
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


class Reads:
    """`focus_hit.HitReads` over the snapshot's live handles (the act port resolves the same
    elements through `WorldPorts`); a failed read is unread."""

    def __init__(self, page: Page, snapshot: Snapshot) -> None:
        self._page = page
        self._snapshot = snapshot

    def read_patterns(self, element: Element) -> frozenset[str] | None:
        try:
            return self._page.elements.acting_patterns(self._snapshot.handle(element.id))
        except SteerError:
            return None

    def read_editable(self, element: Element) -> bool | None:
        try:
            return self._page.elements.value_editable(self._snapshot.handle(element.id))
        except SteerError:
            return None

    def read_has_text(self, element: Element) -> bool | None:
        try:
            return self._page.elements.text_pattern(self._snapshot.handle(element.id))
        except SteerError:
            return None

    def read_live_parent(self, element: Element) -> tuple[int, ...] | None:
        try:
            parent = self._page.elements.raw_parent(self._snapshot.handle(element.id))
        except SteerError:
            return None
        return parent or None


@dataclass
class Focused:
    result: ActionResult | None
    """None: refused before any cursor move (`focus_needs_field`)."""
    target: Element
    hits: list[str]
    """What the hit check saw under the point, each time: `target`, or the role chain up."""
    before: tuple[int, ...] = ()
    """The UIA focus read just before the click (the page Document on a fresh page)."""


FOCUS_SETTLE_S = 5.0
"""How long the focus read waits for the click's focus move to be reported (#567). Chrome reports
it asynchronously and keeps the pre-click focus, the page Document, meanwhile: measured on the
datalist page under CPU load, the Document 9 ms after the click and the field at 43 ms; on CI
(run 47826984125) the Document still 0.5 s after. The 5 s bound itself is unmeasured."""


def _focus_after(page: Page, focused: Focused) -> tuple[int, ...]:
    """The UIA focus once the click's move is reported: the first read that differs from the
    pre-click focus or is the target; at the deadline, the last read (the assert then fails)."""
    deadline = time.monotonic() + FOCUS_SETTLE_S
    while True:
        now = page.client.focused_runtime_id()
        if now != focused.before or now == focused.target.runtime_id:
            return now
        if time.monotonic() >= deadline:
            return now
        time.sleep(0.02)


def _focus(page: Page, role: str, name: str) -> Focused:
    snapshot, target = _look(page, role, name)
    reads = Reads(page, snapshot)
    by_id = {e.id: e for e in snapshot.elements}
    if not editable_target(target, snapshot, reads):
        LOG.info(json.dumps({"target": role, "refused": NEEDS_FIELD}))
        return Focused(None, target, [])
    rule = focus_hit(target, snapshot, reads)
    hits: list[str] = []
    check_ms: list[float] = []

    def check(hit: tuple[int, ...], at: tuple[int, int]) -> str | None:
        found = [e for e in snapshot.elements if e.runtime_id == hit]
        chain: list[str] = []
        node = found[0] if len(found) == 1 else None
        while node is not None and node.id != target.id:
            chain.append(node.role)
            node = by_id.get(node.parent_id) if node.parent_id is not None else None
        hits.append("target" if hit == target.runtime_id else ">".join(chain) or "unlisted")
        started = time.perf_counter()
        verdict = rule(hit, at)
        check_ms.append(round((time.perf_counter() - started) * 1000, 2))
        return verdict

    click = PhysicalAction("click", target.id, hit_check=check)
    before = page.client.focused_runtime_id()
    result = PhysicalExecutor().execute(click, snapshot)
    time.sleep(0.5)  # a navigation or a click handler, had the click gone, renames the tab
    measured = {
        "target": role,
        "delivery": result.delivery.value,
        "detail": result.evidence.get("detail"),
        "hits": hits,
        "ms": check_ms,
    }
    LOG.info(json.dumps(measured))
    return Focused(result, target, hits, before)


def _navigated(page: Page) -> bool:
    return "navigated" in window_title(page.hwnd)


@pytest.mark.parametrize(
    "chrome",
    [html.format(s=FIELD_STYLE) for _role, html in HONEST.values()],
    ids=list(HONEST),
    indirect=True,
)
def test_an_honest_field_is_focused(chrome: Page, request: pytest.FixtureRequest) -> None:
    role, _html = HONEST[request.node.callspec.id]
    focused = _focus(chrome, role, "Field")
    assert focused.result is not None, "refused before the click"
    assert focused.result.delivery is not Delivery.NOT_DELIVERED, focused.result.evidence
    assert _focus_after(chrome, focused) == focused.target.runtime_id
    assert not _navigated(chrome)


@pytest.mark.parametrize(
    "chrome", [body for _r, _n, body, _d in REFUSED.values()], ids=list(REFUSED), indirect=True
)
def test_a_focus_that_could_act_is_refused(chrome: Page, request: pytest.FixtureRequest) -> None:
    role, name, _body, detail = REFUSED[request.node.callspec.id]
    focused = _focus(chrome, role, name)
    if detail == NEEDS_FIELD:
        assert focused.result is None
    else:
        assert focused.result is not None
        assert focused.result.delivery is Delivery.NOT_DELIVERED, focused.result.evidence
        assert focused.result.evidence["detail"] == detail
        assert focused.result.steps == []
    time.sleep(0.3)
    assert not _navigated(chrome)


@pytest.mark.parametrize(
    "chrome", [REFUSED["label_beside_checkbox"][2]], ids=["label_checkbox"], indirect=True
)
def test_the_checkbox_beside_a_refused_label_is_not_toggled(chrome: Page) -> None:
    snapshot, box = _look(chrome, "CheckBox", "Delete my account")
    _focus(chrome, "Document", "Inbox")
    raw = snapshot.handle(box.id).GetCurrentPattern(UIA_TOGGLE_PATTERN)
    toggle = raw.QueryInterface(UiaBindings.load().interfaces[UIA_TOGGLE_PATTERN])
    assert int(toggle.CurrentToggleState) == 0


@pytest.mark.parametrize("chrome", [REFUSED["select"][2]], ids=["select"], indirect=True)
def test_a_refused_select_does_not_open_or_change(chrome: Page) -> None:
    snapshot, select = _look(chrome, "ComboBox", "Field")
    handle = snapshot.handle(select.id)
    bindings = UiaBindings.load()
    focused = _focus(chrome, "ComboBox", "Field")
    assert focused.result is None
    state = handle.GetCurrentPattern(UIA_EXPAND_COLLAPSE_PATTERN)
    assert (
        int(
            state.QueryInterface(
                bindings.interfaces[UIA_EXPAND_COLLAPSE_PATTERN]
            ).CurrentExpandCollapseState
        )
        == 0
    )
    value = handle.GetCurrentPattern(UIA_VALUE_PATTERN)
    assert str(value.QueryInterface(bindings.interfaces[UIA_VALUE_PATTERN]).CurrentValue) == "One"


GALLERY_ROWS = {
    "g12": ("ComboBox", "Country", NEEDS_FIELD),
    "g13": ("ComboBox", "Time zone", NEEDS_FIELD),
    "g14": ("ComboBox", "Colour", NEEDS_FIELD),
    "g22": ("Edit", "Full name", None),
    "g23": ("Edit", "Find articles", None),
}
"""Stage 1's gallery controls (`stage1_expected`) and what a v2 focus on each does: None is
delivered. g12/g13 are `<select>`s; g14 is a read-only `<input role=combobox>` with a listbox
(a select-like combobox, chosen from its list); g22/g23 are the text inputs stage 1 types into."""


@pytest.fixture
def gallery() -> Iterator[Page]:
    """The gallery exactly as stage 1 serves it: `PageServer(gallery_page.pages())` on 127.0.0.1,
    Chrome at its default window size, `/page.html`."""
    from steerai.probes.gallery_page import pages  # noqa: PLC0415 - Windows-only test
    from steerai.probes.layer_b_pages import PageServer  # noqa: PLC0415

    profile = Path(tempfile.mkdtemp(prefix="steer-focus-gallery-"))
    with PageServer(pages()) as server:
        url = f"http://127.0.0.1:{server.port}/page.html"
        proc = launch_chrome(CHROME_DEFAULT, profile, 9347, url)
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


@pytest.mark.parametrize("row", list(GALLERY_ROWS))
def test_a_focus_on_each_stage1_gallery_control(gallery: Page, row: str) -> None:
    role, name, expected = GALLERY_ROWS[row]
    snapshot, target = _look(gallery, role, name)
    handle = snapshot.handle(target.id)
    scroll = handle.GetCurrentPattern(UIA_SCROLL_ITEM_PATTERN)  # as a run scrolls to it first
    if scroll:
        scroll.QueryInterface(
            UiaBindings.load().interfaces[UIA_SCROLL_ITEM_PATTERN]
        ).ScrollIntoView()
        time.sleep(0.5)
    reads = Reads(gallery, snapshot)
    facts = {
        "row": row,
        "role": target.role,
        "value_editable": reads.read_editable(target),
        "text_pattern": reads.read_has_text(target),
        "own_children": [e.role for e in snapshot.elements if e.parent_id == target.id],
    }
    LOG.info(json.dumps(facts))
    focused = _focus(gallery, role, name)
    if expected == NEEDS_FIELD:
        assert focused.result is None
    else:
        assert focused.result is not None
        assert focused.result.delivery is not Delivery.NOT_DELIVERED, focused.result.evidence
        assert _focus_after(gallery, focused) == focused.target.runtime_id
