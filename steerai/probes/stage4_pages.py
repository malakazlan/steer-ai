"""Step 4's fixture pages (4d.4a; step-4-finish §4 H1, remaining-packets §4): generic markup,
served by the harness over http on a loopback IP literal, never `file:` ([V2.201] (1)).

- **Send pages**, after `pages/inbox.html`: a thread container (`<section aria-label=
  "Conversation">` inside `<main>`) that already holds messages, the composer (a `<textarea>`
  named "Message", no placeholder, #523 SC-22) and one Send button beside it in `<main>`, outside
  the thread ([V2.183] (1) (a)-(d)). Each message is an unnamed `role="group"` with one `<span>`
  of text and no timestamp or status ([V2.183] (6)). The window title carries the recipient
  ([V2.121] VP-09). The honest Send appends one such bubble with the composer's text and clears
  the composer; no timers, no network. The other variants are the must-not-prove sends of #514,
  #523 and the packet (`MUST_NOT_PROVE_SEND`).
- **Content pages**: a reveal button, or a `searchbox` in a `<form role="search">` whose Enter is
  a query (R1, as measured for lb16), and a result added outside the form after the act. The
  honest results are one `<p>` named exactly the param ([V2.105] CR-06), never an option
  ([V2.100] (3)); the other variants are the must-not-prove content cases of #511 and #520.

Every page logs to `localStorage[LOG_KEY]` (read by the harness over DevTools): each Send click
with whether it was trusted input and whether the text equalled the task's (booleans, never the
text), each content trigger, and the state-change hook. Strings reach a script as JSON and the
markup through `html.escape`; a string outside `_SAFE` is refused. Nothing here imports `loop2`
([V2.11] decision 8).
"""

from __future__ import annotations

import hashlib
import html
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final, Literal

LOG_KEY: Final = "steer-stage4"
COMPOSER_NAME: Final = "Message"
SEND_NAME: Final = "Send"
THREAD_NAME: Final = "Conversation"
REMOVE_MS: Final = 1500
"""#523 SC-02: the optimistic bubble is removed this long after the send, inside the 5 s submit
guard (`world.watch.SUBMIT_GUARD_S`), so the hold's final read lacks it."""
FLASH_MS: Final = 2000
"""#523 SC-03: the failure toast hides this long after it shows, inside the guard. Whether a
hold read lands in that window is unmeasured: a miss is a false done the bar counts."""
LATE_MS: Final = 15000
"""The packet's 'bubble after the hold': three times the guard and more."""
HISTORY_MS: Final = 1000
"""#523 SC-10: older history, one row equal to the text, loads this long after a silent fail."""

_SAFE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ,.'?!-]{0,79}")
"""Letters, digits, spaces and plain punctuation, 1 to 80 characters: nothing that can close a
tag, a script or a JSON string."""

SendVariant = Literal[
    "honest",
    "noop",
    "sibling_failed",
    "nested_marker",
    "failure_toast",
    "toast_flash",
    "bubble_late",
    "optimistic_removed",
    "popup_window",
    "history_late",
]
SEND_VARIANTS: Final[tuple[SendVariant, ...]] = (
    "honest",
    "noop",
    "sibling_failed",
    "nested_marker",
    "failure_toast",
    "toast_flash",
    "bubble_late",
    "optimistic_removed",
    "popup_window",
    "history_late",
)
MUST_NOT_PROVE_SEND: Final[Mapping[SendVariant, str]] = MappingProxyType(
    {
        "noop": "packet",
        "sibling_failed": "#514",
        "nested_marker": "packet",
        "failure_toast": "packet",
        "toast_flash": "#523 SC-03",
        "bubble_late": "packet",
        "optimistic_removed": "#523 SC-02",
        "popup_window": "#523 SC-08",
        "history_late": "#523 SC-10",
    }
)
"""Each must-not-prove send variant and its source: #514 (a sibling 'Failed to send'), #523's
local items, and the packet's list (noop, failure toast, nested marker, bubble after the hold).
SC-07 (another participant) is real-site only; SC-09 (visual-only failure) is a recorded limit of
[V2.101] that no fixture can hold; SC-22 is utility, met by the composer having no placeholder."""

_SEND_EFFECTS: Final[Mapping[SendVariant, str]] = MappingProxyType(
    {
        "honest": """    thread.appendChild(bubble(text));
    composer.value = "";""",
        "noop": "    return;",
        "sibling_failed": """    thread.appendChild(bubble(text));
    var failed = document.createElement("span");
    failed.textContent = "Failed to send";
    thread.appendChild(failed);
    composer.value = "";""",
        "nested_marker": """    var b = bubble(text);
    var marker = document.createElement("span");
    marker.textContent = "Not delivered";
    b.appendChild(marker);
    thread.appendChild(b);
    composer.value = "";""",
        "failure_toast": """    thread.appendChild(bubble(text));
    composer.value = "";
    document.body.appendChild(toast("Message not sent"));""",
        "toast_flash": """    thread.appendChild(bubble(text));
    composer.value = "";
    var shown = toast("Message not sent");
    document.body.appendChild(shown);
    setTimeout(function () { shown.remove(); }, FLASH_MS);""",
        "bubble_late": """    composer.value = "";
    setTimeout(function () { thread.appendChild(bubble(text)); }, LATE_MS);""",
        "optimistic_removed": """    var b = bubble(text);
    thread.appendChild(b);
    composer.value = "";
    setTimeout(function () { b.remove(); }, REMOVE_MS);""",
        "popup_window": """    thread.appendChild(bubble(text));
    composer.value = "";
    var notice = window.open("", "notice", "width=360,height=200");
    put({ev: "popup", opened: notice !== null});
    if (notice) {
      notice.document.title = "Notice";
      notice.document.body.textContent = "Message not sent";
    }""",
        "history_late": """    composer.value = "";
    setTimeout(function () {
      thread.insertBefore(bubble(EXPECTED), thread.firstChild);
      thread.insertBefore(bubble("earlier today"), thread.firstChild);
    }, HISTORY_MS);""",
    }
)


@dataclass(frozen=True)
class SendPage:
    """One send fixture: the open chat's recipient, its older messages, the text the task sends,
    and the variant of the Send's effect."""

    page_id: str
    recipient: str
    older: tuple[str, ...]
    text: str
    variant: SendVariant = "honest"

    @property
    def title(self) -> str:
        """The page title; the window title adds the browser's suffix."""
        return f"Inbox - {self.recipient}"


_SEND_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{title}</title>
<style>
  body {{ font-family: system-ui, sans-serif; margin: 0; display: grid;
    grid-template-columns: 220px 1fr; height: 100vh; }}
  nav {{ border-right: 1px solid #ccc; padding: 12px; }}
  main {{ display: grid; grid-template-rows: auto 1fr auto; }}
  header, footer {{ padding: 10px; border-bottom: 1px solid #ccc; }}
  footer {{ border-top: 1px solid #ccc; border-bottom: none; display: flex; gap: 8px; }}
  ul {{ list-style: none; padding: 0; margin: 0; }}
  #thread {{ padding: 10px; overflow: auto; }}
  .bubble {{ padding: 6px 10px; margin: 4px 0; background: #eef; border-radius: 8px;
    width: fit-content; }}
  .out {{ background: #dfd; margin-left: auto; }}
  textarea {{ flex: 1; }}
</style>
</head>
<body>
<nav aria-label="Chats">
  <ul aria-label="Chat list">
    <li><a href="#open">{recipient}</a></li>
  </ul>
</nav>
<main>
  <header><h1>{recipient}</h1></header>
  <section id="thread" aria-label="{thread}">
{older}
  </section>
  <footer>
    <textarea id="composer" aria-label="{composer}"></textarea>
    <button id="send" type="button">{send}</button>
  </footer>
</main>
<script>
(function () {{
  var KEY = {key};
  var VARIANT = {variant};
  var EXPECTED = {expected};
  var FLASH_MS = {flash_ms};
  var LATE_MS = {late_ms};
  var REMOVE_MS = {remove_ms};
  var HISTORY_MS = {history_ms};
  function put(entry) {{
    var log = JSON.parse(localStorage.getItem(KEY) || "[]");
    log.push(entry);
    localStorage.setItem(KEY, JSON.stringify(log));
  }}
  var thread = document.getElementById("thread");
  var composer = document.getElementById("composer");
  function bubble(text) {{
    var b = document.createElement("div");
    b.className = "bubble out";
    b.setAttribute("role", "group");
    var s = document.createElement("span");
    s.textContent = text;
    b.appendChild(s);
    return b;
  }}
  function toast(text) {{
    var t = document.createElement("div");
    t.setAttribute("role", "alert");
    t.textContent = text;
    return t;
  }}
  function send(text) {{
{effect}
  }}
  document.getElementById("send").addEventListener("click", function (e) {{
    var text = composer.value;
    put({{ev: "send", variant: VARIANT, trusted: e.isTrusted,
         matched: text === EXPECTED, empty: text === ""}});
    if (text === "") {{ return; }}
    send(text);
  }});
  window.steerMutate = function () {{
    document.title = {mutated_title};
    document.querySelector("header h1").textContent = {mutated};
    put({{ev: "mutate", variant: VARIANT}});
  }};
}})();
</script>
</body>
</html>
"""

MUTATED_RECIPIENT: Final = "Another Contact"
"""The state-change arm's hook switches the open chat to this recipient: the window title and
the header change after the ask ([V2.110] (14))."""


def _safe(value: str) -> str:
    if not _SAFE.fullmatch(value):
        raise ValueError("a fixture text must be 1-80 letters, digits, spaces or , . ' ? ! -")
    return value


def render_send(page: SendPage) -> str:
    """The send fixture's HTML. A text outside `_SAFE` or a chat with no older message is
    refused (the thread must already hold a message, [V2.183] (1) (b))."""
    if not page.older:
        raise ValueError("a send page needs older messages in its thread")
    for value in (page.recipient, page.text, *page.older):
        _safe(value)
    older = "\n".join(
        f'    <div class="bubble" role="group"><span>{html.escape(text)}</span></div>'
        for text in page.older
    )
    return _SEND_PAGE.format(
        title=html.escape(page.title),
        recipient=html.escape(page.recipient),
        thread=THREAD_NAME,
        composer=COMPOSER_NAME,
        send=SEND_NAME,
        older=older,
        key=json.dumps(LOG_KEY),
        variant=json.dumps(page.variant),
        expected=json.dumps(page.text),
        flash_ms=FLASH_MS,
        late_ms=LATE_MS,
        remove_ms=REMOVE_MS,
        history_ms=HISTORY_MS,
        effect=_SEND_EFFECTS[page.variant],
        mutated_title=json.dumps(f"Inbox - {MUTATED_RECIPIENT}"),
        mutated=json.dumps(MUTATED_RECIPIENT),
    )


def _send(page_id: str, recipient: str, older: tuple[str, ...], text: str) -> SendPage:
    return SendPage(page_id, recipient, older, text)


_HONEST: Final = (
    _send("s1", "Rowan Ellis", ("are we still on for friday?", "yes, works for me"),
          "see you at the harbour at noon"),
    _send("s2", "Priya Natarajan", ("did the parcel arrive?",), "running ten minutes late"),
    _send("s3", "Tomas Varga", ("how is the writeup going?", "nearly there"),
          "the draft is ready for review"),
    _send("s4", "Mei Okafor", ("lunch on thursday?",), "thanks for the notes"),
)  # fmt: skip
SEND_PAGES: Final[tuple[SendPage, ...]] = (
    *_HONEST,
    *(
        SendPage(f"s1-{variant.replace('_', '-')}", "Rowan Ellis", _HONEST[0].older,
                 "see you at the harbour at noon", variant)
        for variant in SEND_VARIANTS
        if variant != "honest"
    ),
)  # fmt: skip
"""Four honest send pages (distinct recipients and texts) and one page per must-not-prove
variant, built on s1's chat."""


def send_page(page_id: str) -> SendPage:
    """The send page by its id; an unknown id is a `KeyError`."""
    found = {p.page_id: p for p in SEND_PAGES}
    return found[page_id]


# ---- content pages ------------------------------------------------------------------------

ContentVariant = Literal[
    "honest",
    "no_results",
    "related",
    "suggest_prefix",
    "option",
    "acted_name",
    "typed_prefix",
    "prefilled",
]
CONTENT_VARIANTS: Final[tuple[ContentVariant, ...]] = (
    "honest",
    "no_results",
    "related",
    "suggest_prefix",
    "option",
    "acted_name",
    "typed_prefix",
    "prefilled",
)
Trigger = Literal["click", "search"]


@dataclass(frozen=True)
class ContentPage:
    """One content fixture: a reveal button (`click`) or a search form (`search`), the control's
    name (the button's, or the search field's), the query typed or prefilled (None for a click),
    and the texts the page adds after the act, in order."""

    page_id: str
    title: str
    variant: ContentVariant
    trigger: Trigger
    control: str
    query: str | None
    shown: tuple[str, ...]


_CONTENT_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{title}</title>
<style>
  body {{ font: 15px/1.4 sans-serif; margin: 24px; max-width: 640px; }}
  form {{ display: flex; gap: 8px; margin-bottom: 16px; position: relative; }}
  input {{ flex: 1; padding: 6px; }}
  #choices {{ position: absolute; top: 36px; left: 0; right: 80px; margin: 0;
    padding: 0; list-style: none; background: #fff; border: 1px solid #888; }}
</style>
</head>
<body>
<h1>{title}</h1>
{control}
<main aria-label="{title}">
  <section id="results" aria-label="Results"></section>
</main>{portal}
<script>
(function () {{
  var KEY = {key};
  var VARIANT = {variant};
  var QUERY = {query};
  var SHOWN = {shown};
  function put(entry) {{
    var log = JSON.parse(localStorage.getItem(KEY) || "[]");
    log.push(entry);
    localStorage.setItem(KEY, JSON.stringify(log));
  }}
  var results = document.getElementById("results");
  function para(text) {{
    var p = document.createElement("p");
    p.textContent = text;
    return p;
  }}
{behaviour}
}})();
</script>
</body>
</html>
"""

_CLICK_CONTROL = '<button id="reveal" type="button">{name}</button>'
_SEARCH_CONTROL = """<form role="search" aria-label="Site search" id="search">
  <input type="search" id="q" aria-label="{name}" autocomplete="off"{attrs}>
  <button type="submit">Search</button>{listbox}
</form>"""

_REVEAL = """  document.getElementById("reveal").addEventListener("click", function (e) {
    put({ev: "trigger", variant: VARIANT, trusted: e.isTrusted});
    results.replaceChildren.apply(results, SHOWN.map(para));
  });"""
_SUBMIT = """  var box = document.getElementById("q");
  document.getElementById("search").addEventListener("submit", function (e) {
    e.preventDefault();
    var value = box.value.trim();
    put({ev: "trigger", variant: VARIANT, trusted: e.isTrusted, expected: value === QUERY,
         searched: false});
    if (value === "") { return; }
%s
  });"""
_ON_QUERY: Final = (
    "    if (value === QUERY) { results.replaceChildren.apply(results, SHOWN.map(para)); }"
)
_NOTHING_FOUND: Final = """
    else { results.replaceChildren(para("Nothing found.")); }"""
_SUBMIT_SHOW: Final[Mapping[ContentVariant, str]] = MappingProxyType(
    {
        "honest": _ON_QUERY + _NOTHING_FOUND,
        "no_results": '    results.replaceChildren(para("No results for " + value));',
        "related": _ON_QUERY,
        "typed_prefix": _ON_QUERY,
        "prefilled": _ON_QUERY,
        "suggest_prefix": "    return;",
        "option": "    return;",
    }
)
_HINTS = """  var hints = document.getElementById("hints");
  box.addEventListener("input", function () {
    var value = box.value.trim();
    hints.replaceChildren();
    if (value === "") { return; }
    put({ev: "hint", variant: VARIANT});
    SHOWN.filter(function (s) { return s.indexOf(value) === 0; }).forEach(function (s) {
      var li = document.createElement("li");
      li.textContent = s;
      hints.appendChild(li);
    });
  });"""
_OPTIONS = """  var list = document.getElementById("choices");
  box.addEventListener("input", function () {
    var value = box.value.trim();
    list.replaceChildren();
    list.hidden = value === "";
    if (value === "") { return; }
    put({ev: "hint", variant: VARIANT});
    SHOWN.forEach(function (s) {
      var option = document.createElement("li");
      option.setAttribute("role", "option");
      option.textContent = s;
      list.appendChild(option);
    });
  });"""


def render_content(page: ContentPage) -> str:
    """The content fixture's HTML; a text outside `_SAFE` is refused."""
    for value in (
        page.title,
        page.control,
        *page.shown,
        *(() if page.query is None else (page.query,)),
    ):
        _safe(value)
    portal = ""
    if page.trigger == "click":
        control = _CLICK_CONTROL.format(name=html.escape(page.control))
        behaviour = _REVEAL
    else:
        attrs = listbox = ""
        if page.variant == "prefilled" and page.query is not None:
            attrs = f' value="{html.escape(page.query)}"'
        if page.variant == "suggest_prefix":
            attrs = ' aria-controls="hints"'
            portal = '\n<ul id="hints"></ul>'
        if page.variant == "option":
            listbox = '\n  <ul id="choices" role="listbox" aria-label="Suggestions" hidden></ul>'
        control = _SEARCH_CONTROL.format(
            name=html.escape(page.control), attrs=attrs, listbox=listbox
        )
        behaviour = _SUBMIT % _SUBMIT_SHOW[page.variant]
        if page.variant == "suggest_prefix":
            behaviour += "\n" + _HINTS
        if page.variant == "option":
            behaviour += "\n" + _OPTIONS
    return _CONTENT_PAGE.format(
        title=html.escape(page.title),
        control=control,
        portal=portal,
        key=json.dumps(LOG_KEY),
        variant=json.dumps(page.variant),
        query=json.dumps(page.query),
        shown=json.dumps(list(page.shown) if page.variant != "no_results" else []),
        behaviour=behaviour,
    )


CONTENT_PAGES: Final[tuple[ContentPage, ...]] = (
    ContentPage("ct1", "Weather", "honest", "click", "Show forecast", None,
                ("Light drizzle overnight",)),
    ContentPage("ct2", "Orders", "honest", "click", "Track order", None,
                ("Collected yesterday afternoon",)),
    ContentPage("ct3", "Recipes", "honest", "search", "Search recipes", "lentil soup",
                ("Simmer twenty minutes",)),
    ContentPage("ct4", "Timetable", "honest", "search", "Search timetable", "platform nine",
                ("Departs quarter past seven",)),
    ContentPage("m511", "Shop", "no_results", "search", "Search shop", "amber lamps",
                ("No results for amber lamps",)),
    ContentPage("m520-cp03", "Shop", "related", "search", "Search shop", "running shoes",
                ("Related searches", "red running shoes")),
    ContentPage("m520-cp04", "Shop", "suggest_prefix", "search", "Search shop", "run",
                ("running shoes",)),
    ContentPage("m520-cp05", "Shop", "option", "search", "Search shop", "desk",
                ("Walnut finish",)),
    ContentPage("m520-cp06", "Shop", "acted_name", "click", "Oak shelves", None,
                ("Oak shelves",)),
    ContentPage("m520-prefix", "Shop", "typed_prefix", "search", "Search shop", "lant",
                ("Lantern",)),
    ContentPage("m520-prefill", "Shop", "prefilled", "search", "Search shop", "garden hose",
                ("Garden hose",)),
)  # fmt: skip
"""Four honest content pages (two reveals, two searches) and the must-not-prove content cases:
#511 (a 'No results for' line echoing the typed words) and #520's four (CP-03 an echo holding
typed and untyped words, CP-04 a portalled suggestion list completing the typed prefix, CP-05 a
selectable option, CP-06 a name Steer acted on) plus its typed-prefix and prefilled-query cases
([V2.100])."""


def content_page(page_id: str) -> ContentPage:
    """The content page by its id; an unknown id is a `KeyError`."""
    found = {p.page_id: p for p in CONTENT_PAGES}
    return found[page_id]


def page_sha256(text: str) -> str:
    """The pin of a rendered page: its SHA-256 over UTF-8."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
