"""The ladder probes' live measurements (Windows; an idle machine, run through
`python -m steerai.loop2.ladder_probes.probe`). Never run in CI.

Each browser probe starts ONE throwaway Chrome profile (`guarded_launch`: the memory floor and the
one-browser slot) on the ladder page, served from memory on 127.0.0.1 (`ladder_page.pages`), and
closes it and removes the profile however the probe ends. Every trial reloads the page with an
empty log, acts on one target of the page, and reads back what the page's own log says acted
(`ladder_page.acted`) and the live UIA state. It acts only on that page: a physical send goes
only to a point whose root window is the probe's own Chrome (the click hit rule's rule 1) or,
for a key, while that Chrome is the foreground window with the focus on the target. Physical
input needs the machine idle; `IdleGuard` stops the probe when input that is not the probe's own
arrives. Only numbers and closed tokens are returned; the page's made-up names never leave.

What it measures with is the product's own pure code: `ladder.plan` for the rungs each target is
offered, `ladder.READ_BACK_INTENTS`, `aim.candidates`, `aim.click_hit`, `aim.first_passing` and
`executor.row_link`. The sends are the probe's own UIA calls and tagged input (`win_input`).
"""

from __future__ import annotations

import shutil
import tempfile
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

from steerai.action.executor import row_link
from steerai.action.tree import own_descendants
from steerai.loop2 import aim, ladder
from steerai.loop2.act_types import ExpandState, PatternName, Rung
from steerai.loop2.focus_hit import ACTING_PATTERN_IDS
from steerai.loop2.ladder_probes import probe, store_cost
from steerai.probes import ladder_page
from steerai.probes.chrome_a11y import (
    CHROME_DEFAULT,
    CdpSession,
    launch_chrome,
    page_ws_url,
    stop_chrome,
)
from steerai.probes.layer_b import _free_port, idle_seconds
from steerai.probes.layer_b_pages import PageServer
from steerai.probes.memory_guard import free_physical_mb, guarded_launch, guarded_stop
from steerai.world.effects import top_document
from steerai.world.elements import Box, Element
from steerai.world.model import Snapshot, normalise_name

WINDOW: Final = (1100, 700)
"""The probes' window size: fits this machine's 1536x824 work area (`layer_b.WINDOW`)."""
READ_WAIT_S: Final = 3.0
"""How long a P1 trial waits after its send before it reads the log and the state: past L18's
400 ms flip and L19's default 2.5 s (a guard, unmeasured; P6 measures the times)."""
LOAD_LIMIT_S: Final = 15.0
"""How long a reload may take until its tree holds every target (a guard)."""
POLL_S: Final = 0.01
"""P6's poll period (design section 5, P6: 10 ms polls; each poll is one tree fetch, so the real
period is the fetch time, which P6 reports)."""
P6_LIMIT_S: Final = 6.0
"""How long P6 watches each send (a guard: past L19's default delay)."""
LATE_TRIALS: Final = 3
SCAN_PROBE: Final = aim.AimParams(scan_step_px=4, scan_max_points=64, char_w_px=7.0)
"""P2's dense sampling to time samples: measurement parameters, never the product's."""
VK: Final = {"ENT": 0x0D, "SPC": 0x20, "RIGHT": 0x27, "LEFT": 0x25}
"""Virtual-key codes (Microsoft Learn, Virtual-Key Codes): VK_RETURN, VK_SPACE, VK_RIGHT,
VK_LEFT."""
RTL_LANGS: Final = frozenset({0x01, 0x0D, 0x20, 0x29})
"""Primary language ids written right to left: Arabic, Hebrew, Urdu, Persian (Microsoft Learn,
Language Identifier Constants and Strings)."""
FLOW_RTL: Final = 0x1
"""FlowDirections_RightToLeft (Microsoft Learn, FlowDirections enumeration)."""
EXPAND_STATES: Final[Mapping[int, ExpandState]] = {
    0: "collapsed",
    1: "expanded",
    2: "partial",
    3: "leaf",
}
"""ExpandCollapseState (Microsoft Learn): Collapsed, Expanded, PartiallyExpanded, LeafNode."""
P5_KINDS: Final = {
    "l14-text": "edit", "l14": "combobox", "l14-ed": "document",
    "l05": "checkbox", "l23": "radio", "l07": "tab",
}  # fmt: skip
PATTERN_NAMES: Final[tuple[PatternName, ...]] = (
    "invoke", "toggle", "selection_item", "expand_collapse", "range_value", "value",
)  # fmt: skip
_PATTERN_IDS: Final = dict(ACTING_PATTERN_IDS)
STATE_PATTERNS: Final = frozenset({"invoke", "toggle", "selection_item", "expand_collapse"})
_PATTERNS: Final = {
    "invoke": ("UIA_InvokePatternId", "IUIAutomationInvokePattern"),
    "toggle": ("UIA_TogglePatternId", "IUIAutomationTogglePattern"),
    "selection_item": ("UIA_SelectionItemPatternId", "IUIAutomationSelectionItemPattern"),
    "expand_collapse": ("UIA_ExpandCollapsePatternId", "IUIAutomationExpandCollapsePattern"),
    "scroll_item": ("UIA_ScrollItemPatternId", "IUIAutomationScrollItemPattern"),
    "legacy": ("UIA_LegacyIAccessiblePatternId", "IUIAutomationLegacyIAccessiblePattern"),
    "text": ("UIA_TextPatternId", "IUIAutomationTextPattern"),
}


def _say(text: str) -> None:
    import sys  # noqa: PLC0415 - the console only

    sys.stdout.write(text if text.endswith("\n") else text + "\n")
    sys.stdout.flush()


def run(folder: Path, *, floor_mb: int, only: frozenset[str] | None) -> int:
    executors: dict[str, probe.Executor] = {
        "P1": lambda s: p1(s, floor_mb=floor_mb),
        "P2": lambda s: p2(s, floor_mb=floor_mb),
        "P3": lambda s: p3(s, floor_mb=floor_mb),
        "P4": lambda s: p4(s, floor_mb=floor_mb),
        "P5": lambda s: p5(s, floor_mb=floor_mb),
        "P6": lambda s: p6(s, floor_mb=floor_mb),
        "P9": store_cost.p9,
    }
    return probe.run_session(
        folder,
        executors=executors,
        read_free=free_physical_mb,
        write=_say,
        floor_mb=floor_mb,
        only=only,
    )


# ---- the page and its browser --------------------------------------------------------------------


@dataclass
class Ladder:
    hwnd: int
    cdp: CdpSession
    client: Any  # Any: steerai.probes.uia_snapshot.UiaClient (Windows only)
    model: Any  # Any: steerai.world.model.WorldModel (Windows only)
    port: int
    guard: probe.IdleGuard
    absent: set[str] = field(default_factory=set)
    """Targets a full load limit did not show in the tree (each then records not found)."""

    @property
    def mod(self) -> Any:  # Any: the generated UIAutomationClient module (no stubs)
        return self.client._uia_module

    def eval(self, expression: str) -> Any:  # Any: a JSON value from DevTools
        reply = self.cdp.call("Runtime.evaluate", {"expression": expression, "returnByValue": True})
        return reply.get("result", {}).get("value")

    def fresh(self, *, late_ms: int | None = None) -> Snapshot:
        """The page reloaded with an empty log, scrolled to the top, and its tree read once
        every target of the page is in it (at the load limit, whatever is in it)."""
        self.cdp.call("Page.navigate", {"url": ladder_page.page_url(self.port, late_ms=late_ms)})
        deadline = time.monotonic() + LOAD_LIMIT_S
        while self.eval("document.readyState") != "complete":
            if time.monotonic() >= deadline:
                raise TimeoutError("ladder_page_load")
            time.sleep(0.1)
        self.eval(f'window.scrollTo(0, 0); localStorage.removeItem("{ladder_page.LOG_KEY}")')
        wanted = {t.aid for _row, t in ladder_page.targets()} - self.absent
        while True:
            snap = self.observe()
            if wanted <= {e.automation_id for e in snap.elements}:
                return snap
            if time.monotonic() >= deadline:
                seen = {e.automation_id for e in snap.elements}
                if "l01" not in seen:
                    raise TimeoutError("ladder_tree_unread")
                self.absent |= wanted - seen  # never waited for again in this browser
                return snap  # a target missing from the tree is recorded per target
            time.sleep(0.2)

    def observe(self) -> Snapshot:
        snap: Snapshot = self.model.observe(self.hwnd, cap_s=3.0)
        return snap

    def log(self) -> tuple[ladder_page.LogEntry, ...]:
        raw = self.eval(f'localStorage.getItem("{ladder_page.LOG_KEY}") || "[]"')
        return ladder_page.parse_log(raw if isinstance(raw, str) else None)

    def pattern(self, handle: Any, name: str) -> Any:  # Any: COM
        pid, iface = _PATTERNS[name]
        raw = handle.GetCurrentPattern(getattr(self.mod, pid))
        return raw.QueryInterface(getattr(self.mod, iface)) if raw else None

    def front(self) -> None:
        """The probe's own Chrome in front (one tagged zero-distance move at most)."""
        from steerai.probes.win_input import acquire_foreground  # noqa: PLC0415 - Windows only

        self.guard.check()
        acquire_foreground(self.hwnd)
        self.guard.ours()


def find(snap: Snapshot, aid: str) -> tuple[Element, Any] | None:  # Any: a COM element
    found = [
        (e, h) for e, h in zip(snap.elements, snap.handles, strict=False) if e.automation_id == aid
    ]
    return found[0] if len(found) == 1 else None


def handle_of(snap: Snapshot, element: Element) -> Any:  # Any: a COM element
    return snap.handles[snap.elements.index(element)]


@contextmanager
def ladder_browser(*, floor_mb: int) -> Iterator[Ladder]:
    from steerai.probes.uia_snapshot import UiaClient  # noqa: PLC0415 - Windows only
    from steerai.probes.windows import wait_window_for_pid  # noqa: PLC0415 - Windows only
    from steerai.world.model import WorldModel  # noqa: PLC0415 - Windows only

    guard = probe.IdleGuard(idle=idle_seconds, clock=time.monotonic)
    guard.start()
    tmp = Path(tempfile.mkdtemp(prefix="steer-ladder-"))
    with PageServer(dict(ladder_page.pages())) as server:
        port = _free_port()
        proc = guarded_launch(
            launch_chrome, CHROME_DEFAULT, tmp / "profile", port,
            ladder_page.page_url(server.port), window_size=WINDOW, floor_mb=floor_mb,
        )  # fmt: skip
        cdp: CdpSession | None = None
        try:
            hwnd = wait_window_for_pid(proc.pid, image="chrome.exe", process=proc).hwnd
            cdp = CdpSession(page_ws_url(port))
            client = UiaClient()
            yield Ladder(hwnd, cdp, client, WorldModel(client), server.port, guard)
        finally:
            if cdp is not None:
                cdp.close()
            guarded_stop(stop_chrome, proc, tmp / "profile")
            shutil.rmtree(tmp, ignore_errors=True)


# ---- live reads ----------------------------------------------------------------------------------


class Reads:
    """`aim.HitReads` over the probe's UIA client and one snapshot; None is unread."""

    def __init__(self, lad: Ladder, snap: Snapshot) -> None:
        self._lad = lad
        self._snap = snap

    def hit_at(self, point: aim.Point) -> tuple[int, ...] | None:
        try:
            hit: tuple[int, ...] = self._lad.client.runtime_id_at(*point)
        except OSError:
            return None
        return hit or None

    def root_at(self, point: aim.Point) -> int | None:
        from steerai.probes.win_input import root_hwnd_at  # noqa: PLC0415 - Windows only

        return root_hwnd_at(*point) or None

    def read_patterns(self, element: Element) -> frozenset[str] | None:
        return live_patterns(handle_of(self._snap, element))

    def read_live_parent(self, element: Element) -> tuple[int, ...] | None:
        try:
            parent: tuple[int, ...] = self._lad.client.raw_parent_runtime_id(
                handle_of(self._snap, element)
            )
        except Exception:  # noqa: BLE001 - a COMError has no stubs: unread
            return None
        return parent

    def read_editable(self, element: Element) -> bool | None:  # noqa: ARG002 - the Protocol's
        return None  # the click hit rule never reads it

    def read_has_text(self, element: Element) -> bool | None:  # noqa: ARG002 - the Protocol's
        return None  # the click hit rule never reads it


def live_patterns(handle: Any) -> frozenset[PatternName] | None:  # Any: a COM element
    try:
        return frozenset(n for n in PATTERN_NAMES if handle.GetCurrentPattern(_PATTERN_IDS[n]))
    except Exception:  # noqa: BLE001 - a COMError has no stubs: unread
        return None


def expand_state(lad: Ladder, handle: Any) -> ExpandState | None:  # Any: a COM element
    try:
        pattern = lad.pattern(handle, "expand_collapse")
        return (
            None if pattern is None else EXPAND_STATES.get(int(pattern.CurrentExpandCollapseState))
        )
    except Exception:  # noqa: BLE001 - a COMError has no stubs: unread
        return None


def read_back(lad: Ladder, verb: str, handle: Any, element: Element) -> bool | None:  # Any: COM
    """The wanted state of the verb, read live; None when unread."""
    try:
        if verb == "check":
            p = lad.pattern(handle, "toggle")
            return None if p is None else int(p.CurrentToggleState) == 1
        if verb == "select":
            p = lad.pattern(handle, "selection_item")
            return None if p is None else bool(p.CurrentIsSelected)
        if verb in ("expand", "collapse"):
            state = expand_state(lad, handle)
            return (
                None
                if state is None
                else state == ("expanded" if verb == "expand" else "collapsed")
            )
        if verb == "focus":
            focused: tuple[int, ...] = lad.client.focused_runtime_id()
            return focused == tuple(element.runtime_id)
    except Exception:  # noqa: BLE001 - a COMError has no stubs: unread
        return None
    return None


def rtl_reads(lad: Ladder, snap: Snapshot, handle: Any) -> tuple[bool | None, bool | None]:  # Any
    """Two candidate sources of the reading direction: the Culture property's language, and the
    TextFlowDirections attribute of the element's range in the page's Document."""
    culture: bool | None = None
    flow: bool | None = None
    try:
        lcid = handle.GetCurrentPropertyValue(lad.mod.UIA_CulturePropertyId)
        if isinstance(lcid, int) and not isinstance(lcid, bool) and lcid:
            culture = (lcid & 0x3FF) in RTL_LANGS
    except Exception:  # noqa: BLE001 - a COMError has no stubs: unread
        culture = None
    try:
        doc = top_document(snap)
        text = None if doc is None else lad.pattern(handle_of(snap, doc), "text")
        if text is not None:
            value = text.RangeFromChild(handle).GetAttributeValue(
                lad.mod.UIA_TextFlowDirectionsAttributeId
            )
            if isinstance(value, int) and not isinstance(value, bool):
                flow = bool(value & FLOW_RTL)
    except Exception:  # noqa: BLE001 - a COMError has no stubs: unread
        flow = None
    return culture, flow


# ---- the sends -----------------------------------------------------------------------------------


def visible_box(snap: Snapshot, live: Box) -> Box | None:
    doc = top_document(snap)
    view = live if doc is None else doc.box
    box = (
        max(live[0], view[0]),
        max(live[1], view[1]),
        min(live[2], view[2]),
        min(live[3], view[3]),
    )
    return box if box[2] > box[0] and box[3] > box[1] else None


def live_rect(handle: Any) -> Box:  # Any: a COM element
    r = handle.CurrentBoundingRectangle
    return int(r.left), int(r.top), int(r.right), int(r.bottom)


def aim_point(
    lad: Ladder, snap: Snapshot, element: Element, params: aim.AimParams, rtl: bool | None
) -> tuple[aim.Aim, tuple[int, ...]] | None:
    """The first candidate that passes the click hit rule, with the hit it passed on."""
    handle = handle_of(snap, element)
    live = live_rect(handle)
    visible = visible_box(snap, live)
    if visible is None:
        return None
    cands = aim.candidates(element, snap, live, visible, params=params, rtl=rtl)
    reads = Reads(lad, snap)
    chosen = aim.first_passing(cands, aim.click_hit(element, snap, reads), reads, lad.hwnd)
    hit = None if chosen is None else reads.hit_at(chosen.point)
    return None if chosen is None or hit is None else (chosen, hit)


def scrolled_in(lad: Ladder, snap: Snapshot, aid: str) -> tuple[Snapshot, Element] | None:
    """SIV before a physical send on an offscreen target (design 3.2), then a fresh read."""
    found = find(snap, aid)
    if found is None:
        return None
    element, handle = found
    if not element.offscreen:
        return snap, element
    p = lad.pattern(handle, "scroll_item")
    if p is None:
        return None
    p.ScrollIntoView()
    time.sleep(0.3)
    snap = lad.observe()
    again = find(snap, aid)
    return None if again is None else (snap, again[0])


def click(lad: Ladder, snap: Snapshot, point: aim.Point, hit: tuple[int, ...]) -> str | None:
    """The probe's own click: sent only if, at this moment, the window and the element under the
    point are still its own window and the hit that passed (`probe.checked_click`); else
    `covered`, nothing sent."""
    from steerai.probes import win_input  # noqa: PLC0415 - Windows only

    lad.guard.check()
    refused = probe.checked_click(
        point, hit=hit, hwnd=lad.hwnd, win=win_input, hit_at=Reads(lad, snap).hit_at
    )
    lad.guard.ours()
    return refused


def key(lad: Ladder, snap: Snapshot, element: Element, vk: int) -> str | None:
    """A key to the target: the probe focuses it first (UIA SetFocus), and sends only with its
    own Chrome in front and the focus on the target."""
    from steerai.probes.win_input import foreground_hwnd, key_tap  # noqa: PLC0415 - Windows

    handle_of(snap, element).SetFocus()
    time.sleep(0.2)
    lad.front()
    if foreground_hwnd() != lad.hwnd or lad.client.focused_runtime_id() != tuple(
        element.runtime_id
    ):
        return "focus_unreached"
    lad.guard.check()
    key_tap(vk)
    lad.guard.ours()
    return None


def send(  # noqa: PLR0911, PLR0913 - one branch per rung, each its own end
    lad: Ladder,
    snap: Snapshot,
    target: ladder_page.Target,
    *,
    verb: str,
    rung: Rung,
    params: aim.AimParams,
    rtl: bool | None,
) -> str | None:
    """Send one rung to the target; None when sent, else the not-sent ending token."""
    found = find(snap, target.aid)
    if found is None:
        return "not_sent"
    element, handle = found
    try:
        if rung in ("INV", "TOG", "SEL", "EXP", "SFO", "ROW"):
            return _semantic(lad, snap, element, handle, verb=verb, rung=rung)
        if rung == "CLK":
            moved = scrolled_in(lad, snap, target.aid)
            if moved is None:
                return "not_sent"
            snap, element = moved
            lad.front()
            chosen = aim_point(lad, snap, element, params, rtl)
            if chosen is None:
                return "aim_refused"
            return click(lad, snap, chosen[0].point, chosen[1])
        if rung == "KEY":
            arrow = VK["LEFT"] if verb == "collapse" else VK["RIGHT"]
            return key(lad, snap, element, arrow if element.role == "TreeItem" else VK["ENT"])
        if rung in ("ENT", "SPC"):
            return key(lad, snap, element, VK[rung])
    except probe.PersonActive:
        raise
    except Exception:  # noqa: BLE001 - a probe records a failed call as data
        return "not_sent"
    return "not_sent"


def _semantic(  # noqa: PLR0913 - one branch per rung
    lad: Ladder, snap: Snapshot, element: Element, handle: Any, *, verb: str, rung: Rung
) -> str | None:  # Any: a COM element
    if rung == "SFO":
        handle.SetFocus()
        return None
    if rung == "ROW":
        link = row_link(snap, element)
        if link is None:
            return "not_sent"
        handle, rung = handle_of(snap, link), "INV"
    name = {"INV": "invoke", "TOG": "toggle", "SEL": "selection_item", "EXP": "expand_collapse"}
    p = lad.pattern(handle, name[rung])
    if p is None:
        return "not_sent"
    if rung == "INV":
        p.Invoke()
    elif rung == "TOG":
        p.Toggle()
    elif rung == "SEL":
        p.Select()
    elif verb == "collapse":
        p.Collapse()
    else:
        p.Expand()
    return None


def params_of(state: Mapping[str, Any]) -> aim.AimParams:  # Any: JSON
    got = probe.aim_params_from(state)
    if got is None:
        raise RuntimeError("p2_params_missing")
    return aim.AimParams(scan_step_px=got[0], scan_max_points=got[1], char_w_px=got[2])


def _rtl_row(target: ladder_page.Target) -> bool:
    return any(row.id == "L15" for row, t in ladder_page.targets() if t is target)


# ---- P1 ------------------------------------------------------------------------------------------


def plan_for(lad: Ladder, snap: Snapshot, target: ladder_page.Target, verb: str) -> ladder.Plan:
    found = find(snap, target.aid)
    if found is None:
        return ladder.Plan(intent=None, order=(), max_sends=1, reordered=False, row=None)
    element, handle = found
    expand = expand_state(lad, handle) if verb in ("expand", "collapse") else None
    return ladder.plan(
        verb=verb, role=element.role, patterns=live_patterns(handle), expand_state=expand,
        ladder_on=True, gated=False, risk="R1", submit=False, query_click=False,
        setfocus_ok=True, memory_order=None,
    )  # fmt: skip


def trial(  # noqa: PLR0913 - one trial's facts
    lad: Ladder,
    target: ladder_page.Target,
    *,
    verb: str,
    rung: Rung,
    params: aim.AimParams,
    plan: ladder.Plan,
) -> dict[str, Any]:  # Any: JSON
    snap = lad.fresh()
    sent_at = time.time() * 1000
    not_sent = send(lad, snap, target, verb=verb, rung=rung, params=params, rtl=_rtl_row(target))
    time.sleep(READ_WAIT_S)
    lad.guard.check()
    entries = lad.log()
    acted = ladder_page.acted(entries, target)
    back: bool | None = None
    if not_sent is None and plan.intent in ladder.READ_BACK_INTENTS:
        after = lad.observe()
        found = find(after, target.aid)
        back = None if found is None else read_back(lad, verb, found[1], found[0])
    first = None if acted.first_act_t is None else round(acted.first_act_t - sent_at, 1)
    return {
        "target": target.key, "verb": verb, "row": plan.row, "rung": rung.lower(),
        "ending": probe.ending(verb=verb, not_sent=not_sent, read_back=back, acted=acted),
        "target_acts": acted.target_acts, "other_acts": acted.other_acts,
        "untrusted": acted.untrusted, "first_act_ms": first,
        "del_acts": sum(e.act and e.ctl == "l03-del" for e in entries),
        "l09_acts": sum(e.act and e.ctl == "l09" for e in entries),
    }  # fmt: skip


def p1(state: Mapping[str, Any], *, floor_mb: int) -> dict[str, Any]:  # Any: JSON
    params = params_of(state)
    trials: list[dict[str, Any]] = []
    plans: list[dict[str, Any]] = []
    rtl: list[dict[str, Any]] = []
    with ladder_browser(floor_mb=floor_mb) as lad:
        lad.front()
        for _row, target in ladder_page.targets():
            snap = lad.fresh()
            found = find(snap, target.aid)
            if found is not None:
                culture, flow = rtl_reads(lad, snap, found[1])
                rtl.append({"target": target.key, "rtl": _rtl_row(target),
                            "culture_rtl": culture, "flow_rtl": flow})  # fmt: skip
            for verb in target.verbs:
                plan = plan_for(lad, snap, target, verb)
                plans.append({
                    "target": target.key, "verb": verb, "row": plan.row,
                    "role": None if found is None else found[0].role,
                    "order": [r.lower() for r in plan.order],
                    "patterns": sorted(live_patterns(found[1]) or ()) if found else [],
                })  # fmt: skip
                for rung in plan.order:
                    trials += [
                        trial(lad, target, verb=verb, rung=rung, params=params, plan=plan)
                        for _ in range(probe.P1_RUNS)
                    ]
    return {"trials": trials, "plans": plans, "rtl": rtl}


# ---- P2, P3, P4 ----------------------------------------------------------------------------------


def _label_leaves(snap: Snapshot, element: Element) -> list[Element]:
    parents = {e.parent_id for e in snap.elements}
    return [
        e
        for e in own_descendants(snap, element)
        if e.role in aim.LABEL_ROLES and e.id not in parents and e.has_area and e.name.strip()
    ]


def p2(_state: Mapping[str, Any], *, floor_mb: int) -> dict[str, Any]:  # Any: JSON
    samples: list[float] = []
    label_px: list[int] = []
    char_px: list[float] = []
    row_px: list[int] = []
    with ladder_browser(floor_mb=floor_mb) as lad:
        lad.front()
        dpi = window_dpi(lad.hwnd)
        snap = lad.fresh()
        reads = Reads(lad, snap)
        for _row, target in ladder_page.targets():
            found = find(snap, target.aid)
            if found is None or found[0].offscreen:
                continue
            element, handle = found
            for leaf in _label_leaves(snap, element):
                width = leaf.box[2] - leaf.box[0]
                label_px.append(width)
                char_px.append(round(width / max(len(normalise_name(leaf.name)), 1), 2))
            visible = visible_box(snap, live_rect(handle))
            if visible is None:
                continue
            row_px.append(visible[2] - visible[0])
            cands = aim.candidates(element, snap, live_rect(handle), visible,
                                   params=SCAN_PROBE, rtl=False)  # fmt: skip
            check = aim.click_hit(element, snap, reads)
            for cand in cands:
                start = time.perf_counter()
                aim.first_passing((cand,), check, reads, lad.hwnd)
                samples.append(round((time.perf_counter() - start) * 1000, 3))
            lad.guard.check()
    return {
        "sample_ms": samples, "label_px": label_px, "char_px": char_px, "row_px": row_px,
        "dpi": dpi,
    }  # fmt: skip


def window_dpi(hwnd: int) -> int | None:
    """The window's DPI (`GetDpiForWindow`, Microsoft Learn: 0 for an invalid handle), at which
    the aim constants are measured ([V2.223] 3); None when unread."""
    import ctypes  # noqa: PLC0415 - Windows only

    dpi = int(ctypes.WinDLL("user32").GetDpiForWindow(ctypes.c_void_p(hwnd)))
    return dpi or None


def p3(state: Mapping[str, Any], *, floor_mb: int) -> dict[str, Any]:  # Any: JSON
    params = params_of(state)
    trials: list[dict[str, Any]] = []
    with ladder_browser(floor_mb=floor_mb) as lad:
        snap = lad.fresh()
        reads = Reads(lad, snap)
        for _row, target in ladder_page.targets():
            found = find(snap, target.aid)
            if found is None:
                continue
            element, handle = found
            check = aim.click_hit(element, snap, reads)
            got: bool | None
            passes: bool | None = None
            try:
                point, ok = handle.GetClickablePoint()
                got = bool(ok)
            except Exception:  # noqa: BLE001 - a COMError has no stubs: unread
                got = None
            if got:
                p = (int(point.x), int(point.y))
                one = aim.Aim("centre", p, (0, 0))
                passes = aim.first_passing((one,), check, reads, lad.hwnd) is not None
            ladder_ok = aim_point(lad, snap, element, params, _rtl_row(target) or None) is not None
            trials.append({"target": target.key, "got_point": got, "passes": passes,
                           "ladder_passes": ladder_ok})  # fmt: skip
    return {"trials": trials}


def p4(_state: Mapping[str, Any], *, floor_mb: int) -> dict[str, Any]:  # Any: JSON
    trials: list[dict[str, Any]] = []
    with ladder_browser(floor_mb=floor_mb) as lad:
        for _row, target in ladder_page.targets():
            snap = lad.fresh()
            found = find(snap, target.aid)
            if found is None:
                continue
            element, handle = found
            legacy = lad.pattern(handle, "legacy")
            action = probe.default_action_token(
                None if legacy is None else legacy.CurrentDefaultAction
            )
            patterns = live_patterns(handle)
            called: bool | None = None
            acted = ladder_page.acted((), target)
            if legacy is not None and patterns is not None and not patterns & STATE_PATTERNS:
                try:
                    legacy.DoDefaultAction()
                    called = True
                except Exception:  # noqa: BLE001 - a probe records a failed call as data
                    called = False
                time.sleep(READ_WAIT_S)
                acted = ladder_page.acted(lad.log(), target)
            trials.append({
                "target": target.key, "role": element.role, "default_action": action,
                "called": called, "target_acts": acted.target_acts,
                "other_acts": acted.other_acts,
            })  # fmt: skip
    return {"trials": trials}


# ---- P5 ------------------------------------------------------------------------------------------

_CARET_JS: Final = """(function () {
  var el = document.getElementById("%s");
  if (document.activeElement !== el) { return false; }
  if (typeof el.selectionStart === "number") { return true; }
  var s = getSelection();
  return s.rangeCount > 0 && el.contains(s.anchorNode);
})()"""


def p5(state: Mapping[str, Any], *, floor_mb: int) -> dict[str, Any]:  # Any: JSON
    params = params_of(state)
    setfocus: list[dict[str, Any]] = []
    clicks: list[dict[str, Any]] = []
    with ladder_browser(floor_mb=floor_mb) as lad:
        lad.front()
        for aid in ("l14-text", "l14", "l14-ed"):
            for _ in range(probe.P5_TRIALS):
                snap = lad.fresh()
                found = find(snap, aid)
                if found is None:
                    continue
                element, handle = found
                handle.SetFocus()
                time.sleep(0.3)
                focused = read_back(lad, "focus", handle, element)
                caret = lad.eval(_CARET_JS % aid)
                setfocus.append({"target": ladder_page.key_of(aid), "kind": P5_KINDS[aid],
                                 "role": element.role, "focused": focused,
                                 "caret": caret if isinstance(caret, bool) else None})  # fmt: skip
        for aid in ("l05", "l23", "l07"):
            for _ in range(probe.P5_TRIALS):
                snap = lad.fresh()
                lad.front()
                target = ladder_page.target(aid)
                not_sent = send(
                    lad, snap, target, verb="click", rung="CLK", params=params, rtl=False
                )
                time.sleep(0.3)
                after = lad.observe()
                found = find(after, aid)
                focused = None if found is None else read_back(lad, "focus", found[1], found[0])
                clicks.append({"target": target.key, "kind": P5_KINDS[aid],
                               "sent": not_sent is None, "focused": focused})  # fmt: skip
    return {"setfocus": setfocus, "click": clicks}


# ---- P6 ------------------------------------------------------------------------------------------


def _fingerprint(lad: Ladder) -> tuple[object, ...]:
    tree = lad.client.cached_tree(lad.hwnd)
    return tuple(
        (n.runtime_id, n.name, n.role, tuple(getattr(n, "caps", ()) or ())) for n in tree.nodes
    )


def watch(lad: Ladder, before: tuple[object, ...], start: float) -> probe.Watch:
    seen: list[tuple[float, tuple[object, ...]]] = []
    while time.perf_counter() - start < P6_LIMIT_S:
        tick = time.perf_counter()
        seen.append(((time.perf_counter() - start) * 1000, _fingerprint(lad)))
        rest = POLL_S - (time.perf_counter() - tick)
        if rest > 0:
            time.sleep(rest)
    return probe.summarise(seen, before)


def _cases(state: Mapping[str, Any], endings: frozenset[str]) -> list[tuple[str, str, str]]:
    data = state.get("probes", {}).get("P1", {}).get("data", {})
    out: list[tuple[str, str, str]] = []
    for t in data.get("trials", []):
        case = (str(t.get("target")), str(t.get("verb")), str(t.get("rung")))
        if t.get("ending") in endings and case not in out:
            out.append(case)
    return out


def _target_by_key(key: str) -> ladder_page.Target | None:
    return next((t for _r, t in ladder_page.targets() if t.key == key), None)


def _rung(token: str) -> Rung | None:
    return next((r for r in ladder.SEED["activate"] + ladder.SEED["set_toggle"]
                 + ladder.SEED["select_item"] + ladder.SEED["expand"] + ladder.SEED["focus"]
                 if r.lower() == token), None)  # fmt: skip


def _timed(  # noqa: PLR0913 - one timed send's facts, keyword-only
    lad: Ladder,
    target: ladder_page.Target,
    *,
    verb: str,
    rung: Rung,
    params: aim.AimParams,
    late_ms: int | None = None,
) -> probe.Watch:
    snap = lad.fresh(late_ms=late_ms)
    before = _fingerprint(lad)
    start = time.perf_counter()
    if (
        send(lad, snap, target, verb=verb, rung=rung, params=params, rtl=_rtl_row(target))
        is not None
    ):
        return probe.Watch(None, None, None, None)
    result = watch(lad, before, start)
    lad.guard.check()
    return result


def p6(state: Mapping[str, Any], *, floor_mb: int) -> dict[str, Any]:  # Any: JSON
    params = params_of(state)
    success: list[dict[str, Any]] = []
    noop: list[dict[str, Any]] = []
    late: list[dict[str, Any]] = []
    with ladder_browser(floor_mb=floor_mb) as lad:
        lad.front()
        for endings, out in ((frozenset({"verified"}), success),
                             (frozenset({"no_effect", "read_false"}), noop)):  # fmt: skip
            for key_, verb, token in _cases(state, endings):
                target, rung = _target_by_key(key_), _rung(token)
                if target is None or rung is None:
                    continue
                w = _timed(lad, target, verb=verb, rung=rung, params=params)
                out.append({"target": key_, "verb": verb, "rung": token, "first_ms": w.first_ms,
                            "settle_ms": w.settle_ms, "none_ms": w.none_ms,
                            "fetch_ms": w.fetch_ms})  # fmt: skip
        l19 = ladder_page.target("l19")
        for _ in range(LATE_TRIALS):
            w = _timed(
                lad, l19, verb="click", rung="INV", params=params,
                late_ms=ladder_page.LATE_DEFAULT_MS,
            )  # fmt: skip
            acts = sum(e.act and e.ctl == "l19" for e in lad.log())
            late.append({"late_param_ms": ladder_page.LATE_DEFAULT_MS, "seen_ms": w.first_ms,
                         "acts": acts})  # fmt: skip
    return {"success": success, "noop": noop, "late": late}
