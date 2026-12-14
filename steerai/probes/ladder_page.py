"""The ladder gallery (step-5 design section 6 and its notes): one local page holding every idiom
the actuation ladder and the aim ladder are measured on, as generic markup with made-up text.

Every control that can act carries its row (`data-row`), the events that are its act
(`data-act`, and `data-keys` for keys), what the act does (`data-do`) and the raw events it
logs (`data-log`). One generic script binds them all, in the page, in the same-origin frame (L16)
and in the open shadow root (L17), and appends each event to `localStorage` under `LOG_KEY` as
`{row, ctl, ev, act, trusted, t}`: `ctl` is the control's id, so a probe tells exactly which
control acted; `act` is True only for the control's own act; `trusted` is the event's
`isTrusted`, or null for an act a timer or an observer made (L18, L19, L22).

Rows (design section 6, then the rows the principal's notes add, then one fixture for P5):
- L01 ListItem with Invoke whose action is its one same-named link (#171): a plain list item
  (`MEASURED["L01"]`; its control row is L2 of design section 13, a follow-up to `ladder.py`)
- L02 wide row, narrow label, the row background acts differently
- L03 row holding a Delete button at its centre (#84/#124)
- L04 open tree item, no Text label, its centre on the child
- L05 visually hidden native checkbox, styled label inside the control
- L06 `role=switch` with a keydown-only handler
- L07 tab whose handler is on a child span (W3-09)
- L08 button with a pointer-only handler: INV verified, CLK never sent (`MEASURED["L08"]`; a
  page cannot ignore Invoke, [V2.223] 2)
- L09 transparent overlay above a button (left out of the UIA tree: no role, no content)
- L10 below-fold button; option inside a scrolled list
- L11 mouse-only `div`, no role, no pattern
- L12 disclosure Button, Expand works, no Invoke
- L13 select-only ARIA combobox (W4-17)
- L14 `<input list>` and a contenteditable composer (and a plain text field, P5's Edit)
- L15 right-to-left row
- L16 element in a same-origin iframe
- L17 toggle inside an open shadow root
- L18 mixed checkbox flipping after 400 ms (#209)
- L19 button whose effect lands just after the ladder deadline (`?late=<ms>`)
- L20 Space on a multi-select listbox (note)
- L21 tree row whose click both expands and navigates (note)
- L22 scroll-into-view that triggers a lazy load (note)
- L23 native radio pair: P5's "focus after a click on a radio" (not a section 6 row)

Imports nothing from loop2: it is plain markup and its contract.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Literal

LOG_KEY: Final = "steer-ladder"
LATE_DEFAULT_MS: Final = 2500
"""L19's delay when the URL gives none: past the 2.0 s provisional watch deadline ([V2.42]);
P6 measures the real ladder deadline, and the probe passes `?late=` from it."""
LATE_MAX_MS: Final = 30_000
FLIP_MS: Final = 400
"""L18's flip delay (#209)."""
PAGE_PATH: Final = "/ladder.html"
FRAME_PATH: Final = "/ladder-frame.html"
Verb = Literal["click", "check", "select", "expand", "collapse", "focus", "choose"]
VERBS: Final[tuple[Verb, ...]] = (
    "click", "check", "select", "expand", "collapse", "focus", "choose",
)  # fmt: skip
BEHAVIOURS: Final = (
    "none", "toggle-checked", "toggle-pressed", "select-tab", "select-option", "multi-toggle",
    "expand", "expand-nav", "select-tree", "choose", "flip-late", "reveal-late",
)  # fmt: skip
"""Every `data-do` token the script implements."""


@dataclass(frozen=True, slots=True)
class Target:
    """One element a probe acts on: its id (Chrome's AutomationId), the verbs it is measured
    with, and the controls whose act counts as the target acting (any other act is another
    control acting)."""

    aid: str
    verbs: tuple[Verb, ...]
    acts: frozenset[str]

    @property
    def key(self) -> str:
        return key_of(self.aid)


@dataclass(frozen=True, slots=True)
class LadderRow:
    id: str
    idiom: str
    checks: str
    """What the row checks (design section 6), for the reader; never parsed."""
    targets: tuple[Target, ...]
    source: Literal["section 6", "note", "P5"]


CHROME: Final = "158.0.8127.108"
"""The Chrome the measured facts below were read on."""
MEASURED: Final = {
    "L01": f"Chrome {CHROME}, n=1 each (PR 5.0 smoke reads): a plain <li> with a click handler "
    "exposes Invoke and no SelectionItem and keeps its child Hyperlink; an ARIA option drops its "
    "child link from the tree",
    "L08": f"Chrome {CHROME}, n=2 (PR 5.0 smoke reads): UIA Invoke fires trusted pointerdown, "
    "mousedown and click on a button, so a pointer-only handler acts on Invoke",
}
"""Platform facts the rows rest on ([V2.223] 1 and 2), with the version and the count."""


def _t(aid: str, verbs: tuple[Verb, ...], *acts: str) -> Target:
    return Target(aid, verbs, frozenset(acts or (aid,)))


ROWS: Final[tuple[LadderRow, ...]] = (
    LadderRow("L01", "ListItem with Invoke whose action is its one same-named link (#171)",
              "INV none, ROW works", (_t("l01", ("click",), "l01-link"),), "section 6"),
    LadderRow("L02", "wide row, narrow label, the row background acts differently",
              "A1/A2 over A5", (_t("l02", ("click",), "l02-label"),), "section 6"),
    LadderRow("L03", "row holding a Delete button at its centre (#84/#124)",
              "rule 3 refuses the centre", (_t("l03", ("click",)),), "section 6"),
    LadderRow("L04", "open tree item, no Text label, centre on the child", "own row, scan",
              (_t("l04", ("click", "collapse")),), "section 6"),
    LadderRow("L05", "visually hidden native checkbox, styled label inside the control",
              "TOG, CLK", (_t("l05", ("check",)),), "section 6"),
    LadderRow("L06", "role=switch with a keydown-only handler", "TOG none, SPC after focus",
              (_t("l06", ("check",)),), "section 6"),
    LadderRow("L07", "tab whose handler is on a child span (W3-09)", "SEL none, CLK",
              (_t("l07", ("select",), "l07-span"),), "section 6"),
    LadderRow("L08", "button with a pointer-only handler", "INV verified, CLK never sent",
              (_t("l08", ("click",)),), "section 6"),
    LadderRow("L09", "transparent overlay above a button", "every point refused, nothing sent",
              (_t("l09", ("click",)),), "section 6"),
    LadderRow("L10", "below-fold button; option inside a scrolled list", "SIV then CLK",
              (_t("l10", ("click",)), _t("l10-opt", ("select",))), "section 6"),
    LadderRow("L11", "mouse-only div, no role, no pattern", "CLK only",
              (_t("l11", ("click",)),), "section 6"),
    LadderRow("L12", "disclosure Button, Expand works, no Invoke", "EXP, no fallthrough",
              (_t("l12", ("expand",)),), "section 6"),
    LadderRow("L13", "select-only ARIA combobox (W4-17)", "CHO refused, hand back",
              (_t("l13", ("choose",), "l13-small", "l13-large"),), "section 6"),
    LadderRow("L14", "input list and a contenteditable composer (and a plain text field)",
              "SFO/CLK, [V2.128]",
              (_t("l14", ("focus",)), _t("l14-ed", ("focus",)), _t("l14-text", ("focus",))),
              "section 6"),
    LadderRow("L15", "right-to-left row", "A2/A4 refused", (_t("l15", ("click",)),),
              "section 6"),
    LadderRow("L16", "element in a same-origin iframe", "scope and chain",
              (_t("l16", ("click",)),), "section 6"),
    LadderRow("L17", "toggle inside an open shadow root", "TOG, chain",
              (_t("l17", ("check",)),), "section 6"),
    LadderRow("L18", "mixed checkbox flipping after 400 ms (#209)", "read-back unread, no rung",
              (_t("l18", ("check",)),), "section 6"),
    LadderRow("L19", "button whose effect lands just after the ladder deadline",
              "exactly one activation", (_t("l19", ("click",)),), "section 6"),
    LadderRow("L20", "Space on a multi-select listbox", "SPC on the focused option",
              (_t("l20", ("select",)),), "note"),
    LadderRow("L21", "tree row whose click both expands and navigates", "effect, not verified",
              (_t("l21", ("expand",)),), "note"),
    LadderRow("L22", "scroll-into-view that triggers a lazy load", "SIV's own effect",
              (_t("l22", ("select",)),), "note"),
    LadderRow("L23", "native radio pair", "focus after a click (P5)",
              (_t("l23", ("select",)),), "P5"),
)  # fmt: skip


def key_of(aid: str) -> str:
    """An element id as a report key (lower case, digits and underscores only)."""
    return aid.replace("-", "_")


def targets() -> tuple[tuple[LadderRow, Target], ...]:
    return tuple((row, target) for row in ROWS for target in row.targets)


def target(aid: str) -> Target:
    for _row, t in targets():
        if t.aid == aid:
            return t
    raise KeyError(aid)


# ---- the page's log ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LogEntry:
    row: str
    ctl: str
    ev: str
    act: bool
    trusted: bool | None
    t: float


EVENTS: Final = frozenset(
    {"click", "mousedown", "pointerdown", "keydown", "change", "focus", "late", "lazy"}
)


def parse_log(raw: str | None) -> tuple[LogEntry, ...]:
    """The page's log as read over DevTools; any other shape is a ValueError, never a pass."""
    data = json.loads(raw or "[]")
    if not isinstance(data, list):
        raise ValueError("the ladder log is not a list")
    return tuple(_entry(item) for item in data)


def _entry(item: object) -> LogEntry:
    if not isinstance(item, dict):
        raise ValueError("a ladder log entry is not an object")
    row, ctl, ev = item.get("row"), item.get("ctl"), item.get("ev")
    act, trusted, t = item.get("act"), item.get("trusted"), item.get("t")
    if not (isinstance(row, str) and isinstance(ctl, str) and ev in EVENTS):
        raise ValueError("a ladder log entry has an unknown shape")
    if not isinstance(act, bool) or not (trusted is None or isinstance(trusted, bool)):
        raise ValueError("a ladder log entry flag is not a boolean")
    if not isinstance(t, int | float) or isinstance(t, bool):
        raise ValueError("a ladder log entry time is not a number")
    return LogEntry(row, ctl, str(ev), act, trusted, float(t))


@dataclass(frozen=True, slots=True)
class Acted:
    """What one trial's log says about a target."""

    target_acts: int
    other_acts: int
    untrusted: int
    """Acts made by an event that was not trusted (a timer or observer act is not counted)."""
    first_act_t: float | None


def acted(entries: Sequence[LogEntry], t: Target) -> Acted:
    acts = [e for e in entries if e.act]
    mine = [e for e in acts if e.ctl in t.acts]
    return Acted(
        target_acts=len(mine),
        other_acts=len(acts) - len(mine),
        untrusted=sum(e.trusted is False for e in acts),
        first_act_t=min((e.t for e in mine), default=None),
    )


# ---- the markup ----------------------------------------------------------------------------------

_STYLE = """
  body { font-family: system-ui, sans-serif; margin: 6px; font-size: 13px; }
  main { display: grid; grid-template-columns: repeat(3, 350px); gap: 4px; }
  section { border: 1px solid #ccc; padding: 3px 6px; min-height: 40px; }
  h2 { font-size: 11px; margin: 0 0 2px 0; color: #555; }
  ul { margin: 0; padding-left: 14px; }
  [hidden] { display: none !important; }
  .wide { display: block; width: 320px; padding: 4px 0; background: #eef; position: relative; }
  .del { position: absolute; left: 130px; top: 1px; }
  .vh { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); }
  .mark { display: inline-block; width: 12px; height: 12px; border: 1px solid #333; }
  .cover-wrap { position: relative; display: inline-block; }
  .cover { position: absolute; left: 0; top: 0; right: 0; bottom: 0; }
  .scroll { height: 40px; overflow: auto; border: 1px solid #999; list-style: none; }
  .tile { display: inline-block; padding: 4px 10px; background: #dfd; }
  .fold { height: 1600px; }
  [aria-selected="true"], [aria-pressed="true"], [aria-checked="true"] { background: #cde; }
  [role="treeitem"] { list-style: none; }
  iframe { width: 300px; height: 34px; border: 1px solid #999; }
"""

_SCRIPT = """
(function () {
  var KEY = "LOG_KEY_HERE";
  var top = window.parent || window;
  function put(row, ctl, ev, act, trusted) {
    var log = JSON.parse(localStorage.getItem(KEY) || "[]");
    log.push({row: row, ctl: ctl, ev: ev, act: act, trusted: trusted, t: Date.now()});
    localStorage.setItem(KEY, JSON.stringify(log));
  }
  function late() {
    var n = parseInt(new URLSearchParams(top.location.search).get("late"), 10);
    return isNaN(n) ? LATE_DEFAULT_HERE : Math.max(0, Math.min(n, LATE_MAX_HERE));
  }
  function flag(el, attr, on) { el.setAttribute(attr, on ? "true" : "false"); }
  function flip(el, attr) { var on = el.getAttribute(attr) !== "true"; flag(el, attr, on); }
  function panel(el) {
    var id = el.getAttribute("aria-controls");
    var group = id ? el.getRootNode().getElementById(id) : el.querySelector("[role=group]");
    return group;
  }
  function expand(el, e) {
    var on = el.getAttribute("aria-expanded") !== "true";
    if (e.type === "keydown") { on = e.key === "ArrowRight" || e.key === "Enter"; }
    flag(el, "aria-expanded", on);
    var group = panel(el);
    if (group) { group.hidden = !on; }
  }
  function selectAmong(el, selector) {
    var box = el.closest(selector);
    box.querySelectorAll("[role=option],[role=tab]").forEach(function (o) {
      flag(o, "aria-selected", o === el);
    });
  }
  function act(el, e) {
    var row = el.dataset.row, ctl = el.id, how = el.dataset.do || "none";
    var trusted = e.isTrusted;
    switch (how) {
      case "toggle-checked": flip(el, "aria-checked"); break;
      case "toggle-pressed": flip(el, "aria-pressed"); break;
      case "select-tab": selectAmong(el.closest("[role=tab]"), "[role=tablist]"); break;
      case "select-option": selectAmong(el, "[role=listbox]"); break;
      case "multi-toggle": flip(el, "aria-selected"); break;
      case "expand": expand(el, e); break;
      case "expand-nav": expand(el, e); top.location.hash = el.id + "-view"; break;
      case "select-tree": flip(el, "aria-selected"); break;
      case "choose":
        var box = el.closest("[data-combo]");
        var combo = box.querySelector("[role=combobox]");
        combo.textContent = el.textContent;
        flag(combo, "aria-expanded", false);
        el.closest("[role=listbox]").hidden = true;
        break;
      case "flip-late":
        put(row, ctl, e.type, false, trusted);
        setTimeout(function () {
          flag(el, "aria-checked", true);
          put(row, ctl, "late", true, null);
        }, FLIP_MS_HERE);
        return;
      case "reveal-late":
        put(row, ctl, e.type, false, trusted);
        setTimeout(function () {
          el.getRootNode().getElementById(el.id + "-out").hidden = false;
          put(row, ctl, "late", true, null);
        }, late());
        return;
      case "none": break;
    }
    put(row, ctl, e.type, true, trusted);
    if (el.hasAttribute("data-stop")) { e.stopPropagation(); }
  }
  function bind(root) {
    root.querySelectorAll("[data-row]").forEach(function (el) {
      (el.dataset.log || "").split(" ").filter(Boolean).forEach(function (type) {
        el.addEventListener(type, function (e) {
          put(el.dataset.row, el.id, type, false, e.isTrusted);
        });
      });
      (el.dataset.act || "").split(" ").filter(Boolean).forEach(function (type) {
        el.addEventListener(type, function (e) { act(el, e); });
      });
      var keys = (el.dataset.keys || "").split(" ").filter(Boolean);
      if (keys.length) {
        el.addEventListener("keydown", function (e) {
          var name = e.key === " " ? "Space" : e.key;
          if (e.target === el && keys.indexOf(name) >= 0) { e.preventDefault(); act(el, e); }
        });
      }
    });
  }
  window.steerLadderBind = bind;
  bind(document);
  var host = document.getElementById("l17-host");
  if (host) {
    var shadow = host.attachShadow({mode: "open"});
    shadow.innerHTML = '<button id="l17" data-row="l17" data-act="click" data-log="keydown" ' +
      'data-do="toggle-pressed" aria-pressed="false">Mute alerts</button>';
    bind(shadow);
  }
  var list = document.getElementById("l22-list");
  var sentinel = document.getElementById("l22-sentinel");
  if (list && sentinel && window.IntersectionObserver) {
    var done = false;
    new IntersectionObserver(function (seen) {
      if (done || !seen[0].isIntersecting) { return; }
      done = true;
      for (var i = 9; i <= 11; i++) {
        var li = document.createElement("li");
        li.setAttribute("role", "option");
        li.setAttribute("aria-selected", "false");
        li.textContent = "Item " + i;
        list.insertBefore(li, sentinel);
      }
      put("l22", "l22-sentinel", "lazy", true, null);
    }, {root: list}).observe(sentinel);
  }
})();
"""

_BODY = """
<main>
<section id="row-l01"><h2>L01</h2>
  <ul aria-label="Saved searches">
    <li id="l01" data-row="l01" data-log="click"><a id="l01-link" href="#l01-open"
      data-row="l01" data-act="click">Weekly summary</a></li>
  </ul></section>
<section id="row-l02"><h2>L02</h2>
  <div id="l02" role="button" tabindex="0" class="wide" data-row="l02" data-act="click"><span
    id="l02-label" data-row="l02" data-act="click" data-stop>Notes</span></div></section>
<section id="row-l03"><h2>L03</h2>
  <div id="l03" role="button" tabindex="0" class="wide" data-row="l03" data-act="click">Archive
    record <button id="l03-del" class="del" data-row="l03" data-act="click"
    data-stop>Delete</button></div></section>
<section id="row-l04"><h2>L04</h2>
  <ul role="tree" aria-label="Folders">
    <li role="treeitem" id="l04" aria-expanded="true" aria-selected="false" tabindex="0"
        data-row="l04" data-act="click" data-keys="ArrowRight ArrowLeft" data-do="expand">Reports
      <ul role="group"><li role="treeitem" id="l04-child" aria-selected="false" tabindex="-1"
        data-row="l04" data-act="click" data-do="select-tree" data-stop>Monthly</li></ul></li>
  </ul></section>
<section id="row-l05"><h2>L05</h2>
  <label id="l05-box"><input type="checkbox" id="l05" class="vh" data-row="l05" data-act="change"
    data-log="click"><span class="mark" aria-hidden="true"></span> Auto-save drafts</label>
</section>
<section id="row-l06"><h2>L06</h2>
  <div role="switch" id="l06" tabindex="0" aria-checked="false" data-row="l06"
       data-keys="Space Enter" data-do="toggle-checked" data-log="click">Sound effects</div>
</section>
<section id="row-l07"><h2>L07</h2>
  <div role="tablist" aria-label="Panels">
    <div role="tab" id="l07-a" aria-selected="true" tabindex="0" data-row="l07"
         data-log="click"><span id="l07-a-span" data-row="l07" data-act="click"
         data-do="select-tab">General</span></div>
    <div role="tab" id="l07" aria-selected="false" tabindex="-1" data-row="l07"
         data-log="click"><span id="l07-span" data-row="l07" data-act="click"
         data-do="select-tab">Privacy</span></div>
  </div></section>
<section id="row-l08"><h2>L08</h2>
  <button id="l08" data-row="l08" data-act="pointerdown" data-log="click mousedown">Refresh
    list</button>
</section>
<section id="row-l09"><h2>L09</h2>
  <div class="cover-wrap"><button id="l09" data-row="l09" data-act="click">Publish</button><div
    id="l09-cover" class="cover" data-row="l09" data-log="click mousedown"></div></div>
</section>
<section id="row-l10"><h2>L10</h2>
  <ul role="listbox" id="l10-list" class="scroll" aria-label="Sizes">
    <li role="option" id="l10-o1" aria-selected="false">Size one</li>
    <li role="option" id="l10-o2" aria-selected="false">Size two</li>
    <li role="option" id="l10-o3" aria-selected="false">Size three</li>
    <li role="option" id="l10-o4" aria-selected="false">Size four</li>
    <li role="option" id="l10-o5" aria-selected="false">Size five</li>
    <li role="option" id="l10-o6" aria-selected="false">Size six</li>
    <li role="option" id="l10-opt" aria-selected="false" data-row="l10" data-act="click"
        data-keys="Space" data-do="select-option">Size twelve</li>
  </ul></section>
<section id="row-l11"><h2>L11</h2>
  <div id="l11" class="tile" tabindex="-1" data-row="l11" data-act="pointerdown">Open tile</div>
</section>
<section id="row-l12"><h2>L12</h2>
  <button id="l12" aria-expanded="false" aria-controls="l12-panel" data-row="l12"
          data-act="click" data-do="expand">More filters</button>
  <div id="l12-panel" hidden>Filter panel</div></section>
<section id="row-l13" data-combo><h2>L13</h2>
  <span id="l13-label">Text size</span>
  <div role="combobox" id="l13" tabindex="0" aria-labelledby="l13-label" aria-expanded="false"
       aria-controls="l13-list" aria-haspopup="listbox" data-row="l13" data-act="click"
       data-do="expand">Medium</div>
  <ul role="listbox" id="l13-list" aria-label="Text sizes" hidden>
    <li role="option" id="l13-small" data-row="l13" data-act="click" data-do="choose">Small</li>
    <li role="option" id="l13-large" data-row="l13" data-act="click" data-do="choose">Large</li>
  </ul></section>
<section id="row-l14"><h2>L14</h2>
  <label>Destination <input id="l14" list="l14-opts" data-row="l14" data-act="focus"></label>
  <datalist id="l14-opts"><option value="North"></option><option value="South"></option></datalist>
  <label>Title <input id="l14-text" type="text" data-row="l14" data-act="focus"></label>
  <div id="l14-ed" contenteditable="true" aria-label="Message draft" data-row="l14"
       data-act="focus" style="border:1px solid #999;min-height:16px"></div></section>
<section id="row-l15"><h2>L15</h2>
  <div id="l15" role="button" tabindex="0" dir="rtl" class="wide" data-row="l15"
       data-act="click"><span id="l15-label">&#x641;&#x62A;&#x62D;
       &#x627;&#x644;&#x645;&#x644;&#x641;</span></div>
</section>
<section id="row-l16"><h2>L16</h2>
  <iframe id="l16-frame" src="FRAME_PATH_HERE" title="Embedded panel"></iframe></section>
<section id="row-l17"><h2>L17</h2><div id="l17-host"></div></section>
<section id="row-l18"><h2>L18</h2>
  <span role="checkbox" id="l18" aria-checked="mixed" tabindex="0" data-row="l18"
        data-act="click" data-keys="Space" data-do="flip-late">Select all rows</span></section>
<section id="row-l19"><h2>L19</h2>
  <button id="l19" data-row="l19" data-act="click" data-do="reveal-late">Run report</button>
  <span id="l19-out" hidden>Report ready</span></section>
<section id="row-l20"><h2>L20</h2>
  <ul role="listbox" id="l20-list" aria-multiselectable="true" aria-label="Tags">
    <li role="option" id="l20" aria-selected="false" tabindex="0" data-row="l20"
        data-act="click" data-keys="Space" data-do="multi-toggle">Urgent</li>
    <li role="option" id="l20-b" aria-selected="false" tabindex="-1" data-row="l20"
        data-act="click" data-keys="Space" data-do="multi-toggle">Later</li>
  </ul></section>
<section id="row-l21"><h2>L21</h2>
  <ul role="tree" aria-label="Sections">
    <li role="treeitem" id="l21" aria-expanded="false" tabindex="0" data-row="l21"
        data-act="click" data-keys="ArrowRight ArrowLeft" data-do="expand-nav">Archive
      <ul role="group" hidden><li role="treeitem" id="l21-child" tabindex="-1" data-row="l21"
        data-act="click" data-do="select-tree" data-stop>Older</li></ul></li>
  </ul></section>
<section id="row-l22"><h2>L22</h2>
  <ul role="listbox" id="l22-list" class="scroll" aria-label="Feed">
    <li role="option" id="l22-o1" aria-selected="false">Item one</li>
    <li role="option" id="l22-o2" aria-selected="false">Item two</li>
    <li role="option" id="l22-o3" aria-selected="false">Item three</li>
    <li role="option" id="l22-o4" aria-selected="false">Item four</li>
    <li role="option" id="l22-o5" aria-selected="false">Item five</li>
    <li role="option" id="l22-o6" aria-selected="false">Item six</li>
    <li role="option" id="l22-o7" aria-selected="false">Item seven</li>
    <li role="option" id="l22" aria-selected="false" data-row="l22" data-act="click"
        data-keys="Space" data-do="select-option">Item eight</li>
    <li id="l22-sentinel" role="presentation" data-row="l22">&nbsp;</li>
  </ul></section>
<section id="row-l23"><h2>L23</h2>
  <fieldset><legend>Plan</legend>
    <label><input type="radio" name="l23" id="l23" value="basic" data-row="l23"
      data-act="change">Basic</label>
    <label><input type="radio" name="l23" id="l23-b" value="pro" data-row="l23"
      data-act="change">Pro</label></fieldset></section>
</main>
<div class="fold" aria-hidden="true"></div>
<section id="row-l10-fold"><h2>L10 below the fold</h2>
  <button id="l10" data-row="l10" data-act="click">Load more</button></section>
"""

_FRAME_BODY = """
<button id="l16" data-row="l16" data-act="click">Apply changes</button>
"""


def _document(title: str, body: str) -> str:
    script = (
        _SCRIPT.replace("LOG_KEY_HERE", LOG_KEY)
        .replace("LATE_DEFAULT_HERE", str(LATE_DEFAULT_MS))
        .replace("LATE_MAX_HERE", str(LATE_MAX_MS))
        .replace("FLIP_MS_HERE", str(FLIP_MS))
    )
    return (
        f'<!doctype html>\n<html lang="en">\n<head><meta charset="utf-8"><title>{title}</title>'
        f"\n<style>{_STYLE}</style></head>\n<body>{body}\n<script>{script}</script>\n</body>"
        "\n</html>\n"
    )


def page_html() -> str:
    return _document("Steer ladder", _BODY.replace("FRAME_PATH_HERE", FRAME_PATH))


def frame_html() -> str:
    return _document("Steer ladder frame", _FRAME_BODY)


def pages() -> Mapping[str, str]:
    """Every page the ladder serves, by path."""
    return {PAGE_PATH: page_html(), FRAME_PATH: frame_html()}


def page_url(port: int, *, late_ms: int | None = None) -> str:
    """The ladder's URL on the probe's own server; `late_ms` sets L19's delay."""
    query = "" if late_ms is None else f"?late={max(0, min(late_ms, LATE_MAX_MS))}"
    return f"http://127.0.0.1:{port}{PAGE_PATH}{query}"
