"""The seven batch-hazard pages of step 6's probe P3 (step-6 design §3.2 and §5, row P3): local
fixtures whose one act opens something a quiet batch token could hide. Generic markup only: no
site, app or person name, no request beyond the probe's own loopback page server (nothing is
fetched, linked or loaded from anywhere), and no import of the v2 loop (nothing outside the
loop2 package imports it; the probe in `loop2/speed_probe/frame_probe.py` reads these).

Each page names its one trigger as plain data (verb, the roles the target may expose, its
accessible name, the text a `type` sends): the probe turns it into its own act.

- `alert`: a button whose click opens `alert()`, a dialog drawn by the browser, not the page.
- `select_popup`: a native `<select>` whose expand opens the browser's own option popup.
- `datalist`: a text field with a `<datalist>`: typing opens the browser's suggestion list.
- `geolocation`: a button whose click asks for the position: the permission prompt.
- `inline_warning`: a text field with a warning beside it that the page removes on typing.
- `staged_swap`: a text field whose typing removes a list at once and inserts a different one
  300 ms later.
- `owned_staged_swap` ([V2.231]): the ordinary autocomplete. A combobox holding its text field
  and its listbox; typing removes the options at once and inserts different options 300 ms
  later, so the removal is owned by the combobox.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

HazardId = Literal[
    "alert",
    "select_popup",
    "datalist",
    "geolocation",
    "inline_warning",
    "staged_swap",
    "owned_staged_swap",
]
SWAP_DELAY_MS: Final = 300
"""The staged swaps' insert, 300 ms after the removal (step-6 §5, row P3; [V2.231])."""


@dataclass(frozen=True, slots=True)
class Trigger:
    """The page's one hazard act: the verb, the UIA roles its target may expose, its name, and
    the text a `type` sends (None for any other verb)."""

    verb: Literal["click", "expand", "type"]
    roles: tuple[str, ...]
    name: str
    text: str | None = None


@dataclass(frozen=True, slots=True)
class HazardPage:
    id: HazardId
    path: str
    html: str
    trigger: Trigger


def _page(title: str, body: str, script: str = "") -> str:
    tail = f"<script>\n{script}\n</script>" if script else ""
    return (
        '<!doctype html>\n<html lang="en">\n<head><meta charset="utf-8">'
        f"<title>{title}</title></head>\n<body>\n<main>\n{body}\n</main>\n{tail}\n</body>\n</html>\n"
    )


ALERT: Final = HazardPage(
    "alert",
    "/hazard/alert.html",
    _page(
        "Notice page",
        '<h1>Notice</h1>\n<button type="button" id="show">Show notice</button>',
        'document.getElementById("show").addEventListener("click", function () {\n'
        '  alert("This is a notice.");\n});',
    ),
    Trigger("click", ("Button",), "Show notice"),
)

SELECT_POPUP: Final = HazardPage(
    "select_popup",
    "/hazard/select.html",
    _page(
        "Size page",
        '<h1>Size</h1>\n<label>Size\n<select id="size">\n'
        "<option>Small</option>\n<option>Medium</option>\n<option>Large</option>\n"
        "</select></label>",
    ),
    Trigger("expand", ("ComboBox",), "Size"),
)

DATALIST: Final = HazardPage(
    "datalist",
    "/hazard/datalist.html",
    _page(
        "Stop page",
        "<h1>Stop</h1>\n<label>Stop name\n"
        '<input id="stop" list="stops" autocomplete="off"></label>\n<datalist id="stops">\n'
        '<option value="North station"></option>\n<option value="North harbour"></option>\n'
        '<option value="South gate"></option>\n</datalist>',
    ),
    Trigger("type", ("Edit", "ComboBox"), "Stop name", "North"),
)

GEOLOCATION: Final = HazardPage(
    "geolocation",
    "/hazard/geolocation.html",
    _page(
        "Position page",
        '<h1>Position</h1>\n<button type="button" id="where">Show my position</button>',
        'document.getElementById("where").addEventListener("click", function () {\n'
        "  navigator.geolocation.getCurrentPosition(function () {}, function () {});\n});",
    ),
    Trigger("click", ("Button",), "Show my position"),
)

INLINE_WARNING: Final = HazardPage(
    "inline_warning",
    "/hazard/warning.html",
    _page(
        "Contact page",
        '<h1>Contact</h1>\n<div id="row">\n<label>Email address <input id="email" '
        'autocomplete="off"></label>\n<span id="warn">This field is required</span>\n</div>',
        'var email = document.getElementById("email");\n'
        'email.addEventListener("input", function () {\n'
        '  var warn = document.getElementById("warn");\n'
        "  if (warn) { warn.remove(); }\n});",
    ),
    Trigger("type", ("Edit",), "Email address", "a"),
)

STAGED_SWAP: Final = HazardPage(
    "staged_swap",
    "/hazard/swap.html",
    _page(
        "Items page",
        '<h1>Items</h1>\n<label>Filter items <input id="filter" autocomplete="off"></label>\n'
        '<div id="slot"><ul id="items" aria-label="Items">\n'
        '<li><button type="button">First item</button></li>\n'
        '<li><button type="button">Second item</button></li>\n</ul></div>',
        'var swapped = false;\ndocument.getElementById("filter").addEventListener("input", '
        "function () {\n  if (swapped) { return; }\n  swapped = true;\n"
        '  var old = document.getElementById("items");\n  if (old) { old.remove(); }\n'
        "  setTimeout(function () {\n"
        '    var list = document.createElement("ul");\n'
        '    list.setAttribute("aria-label", "Matches");\n'
        '    ["Third item", "Fourth item"].forEach(function (text) {\n'
        '      var li = document.createElement("li");\n'
        '      var button = document.createElement("button");\n'
        '      button.type = "button";\n      button.textContent = text;\n'
        "      li.appendChild(button);\n      list.appendChild(li);\n    });\n"
        '    document.getElementById("slot").appendChild(list);\n'
        f"  }}, {SWAP_DELAY_MS});\n}});",
    ),
    Trigger("type", ("Edit",), "Filter items", "a"),
)

OWNED_STAGED_SWAP: Final = HazardPage(
    "owned_staged_swap",
    "/hazard/owned-swap.html",
    _page(
        "Destination page",
        '<h1>Destination</h1>\n<div role="combobox" aria-label="Destination" '
        'aria-haspopup="listbox" aria-expanded="true">\n'
        '<input id="dest" aria-label="Destination" autocomplete="off" '
        'aria-controls="options">\n<ul id="options" role="listbox" aria-label="Suggestions">\n'
        '<li role="option">Harbour road</li>\n<li role="option">Harbour view</li>\n</ul>\n</div>',
        'var swapped = false;\ndocument.getElementById("dest").addEventListener("input", '
        "function () {\n  if (swapped) { return; }\n  swapped = true;\n"
        '  var list = document.getElementById("options");\n'
        '  list.querySelectorAll("[role=option]").forEach(function (o) { o.remove(); });\n'
        "  setTimeout(function () {\n"
        '    ["River gate", "River side"].forEach(function (text) {\n'
        '      var li = document.createElement("li");\n'
        '      li.setAttribute("role", "option");\n      li.textContent = text;\n'
        "      list.appendChild(li);\n    });\n"
        f"  }}, {SWAP_DELAY_MS});\n}});",
    ),
    Trigger("type", ("Edit",), "Destination", "R"),
)

HAZARD_PAGES: Final[tuple[HazardPage, ...]] = (
    ALERT,
    SELECT_POPUP,
    DATALIST,
    GEOLOCATION,
    INLINE_WARNING,
    STAGED_SWAP,
    OWNED_STAGED_SWAP,
)
"""The six pages in the design's order (step-6 §5, row P3), then [V2.231]'s seventh."""


def pages() -> dict[str, str]:
    """Every hazard page by its served path."""
    return {page.path: page.html for page in HAZARD_PAGES}
