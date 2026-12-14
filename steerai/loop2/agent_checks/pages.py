"""PA's fixture pages and their server: the probe's own pages, served over http on 127.0.0.1 only
(never `file:`, R10), each logging what it saw into `window.steerLog` for the probe to read
through DevTools. No page holds a name or text of the owner's."""

from __future__ import annotations

import http.server
import threading
from collections.abc import Mapping
from typing import Final

from steerai.probes.stage4_pages import CONTENT_PAGES, SEND_PAGES, render_content, render_send

_LOG: Final = """<script>
window.steerLog = [];
function steerPut(entry) { window.steerLog.push(entry); }
</script>"""

P4_PAGE: Final = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>Key probe page</title>{_LOG}</head>
<body><p>Key listeners</p><input id="field" aria-label="Field">
<script>
["keydown", "keyup", "keypress"].forEach(function (type) {{
  window.addEventListener(type, function (e) {{
    steerPut({{type: type, code: e.keyCode, trusted: e.isTrusted}});
  }}, true);
}});
["mousemove", "pointermove"].forEach(function (type) {{
  window.addEventListener(type, function (e) {{
    steerPut({{type: type, trusted: e.isTrusted}});
  }}, true);
}});
document.getElementById("field").focus();
</script></body></html>"""
"""P4: every key event the page sees, by type and key code, and every mousemove and pointermove
([V2.222]: the probe's own pointer move must produce none)."""

P9_PAGE: Final = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>Click probe page</title>{_LOG}
<style>
  body {{ margin: 0; }}
  #decoy {{ position: absolute; left: 0; top: 0; width: 900px; height: 500px;
    background: #eee; }}
  #target, #twin {{ position: absolute; left: 120px; top: 120px; width: 160px; height: 60px; }}
  #cover {{ position: absolute; left: 100px; top: 100px; width: 220px; height: 120px;
    background: rgba(200, 0, 0, 0.3); display: none; }}
</style></head>
<body>
<div id="decoy" aria-label="Backdrop" role="group"></div>
<button id="target" type="button">Target</button>
<div id="cover" role="group" aria-label="Cover"></div>
<script>
["decoy", "target", "cover"].forEach(function (id) {{
  document.getElementById(id).addEventListener("click", function (e) {{
    e.stopPropagation(); steerPut({{clicked: id}});
  }});
}});
window.steerShift = function () {{ document.getElementById("target").style.left = "520px"; }};
window.steerCover = function () {{ document.getElementById("cover").style.display = "block"; }};
window.steerReplace = function () {{
  var old = document.getElementById("target");
  var twin = document.createElement("button");
  twin.id = "twin"; twin.type = "button"; twin.textContent = "Target";
  twin.addEventListener("click", function (e) {{
    e.stopPropagation(); steerPut({{clicked: "twin"}});
  }});
  old.replaceWith(twin);
}};
</script></body></html>"""
"""P9: a target that moves, gets covered or is replaced after the snapshot; the log names what
each click landed on."""

P17_PAGE: Final = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>Read probe page</title>{_LOG}</head>
<body>
<p>plain paragraph text</p>
<button type="button">Press me</button>
<label><input type="checkbox"> Box</label>
<input type="text" aria-label="Field" value="abc">
<select aria-label="Pick"><option>a</option><option>b</option></select>
<button id="removable" type="button">Removable</button>
<button id="renamable" type="button">Renamable</button>
<textarea id="notes" aria-label="Notes"></textarea>
<div id="composer" role="textbox" aria-multiline="true" contenteditable="true"
  aria-label="Composer"></div>
<input id="secret" type="password" aria-label="Secret">
<script>
window.steerRemove = function () {{ document.getElementById("removable").remove(); }};
window.steerRename = function () {{
  document.getElementById("renamable").textContent = "Renamed";
}};
window.steerRestore = function () {{ location.reload(); }};
window.steerFill = function (id, value) {{
  var el = document.getElementById(id);
  if (el.isContentEditable) {{ el.textContent = value; }} else {{ el.value = value; }}
}};
</script></body></html>"""
"""P17 and the [V2.214] reads: the tri-state roles of D2's live test, a removable and a renamable
button, a textarea, a contenteditable composer and a password field, all filled through
DevTools (no OS input)."""


def probe_pages() -> dict[str, str]:
    """Every page the probe serves, by path: its own three and the stage 4 fixtures."""
    pages = {"p4": P4_PAGE, "p9": P9_PAGE, "p17": P17_PAGE}
    pages.update({p.page_id: render_send(p) for p in SEND_PAGES})
    pages.update({p.page_id: render_content(p) for p in CONTENT_PAGES})
    return pages


class Fixtures:
    """A loopback http server for `pages`, on a free port, until `close`."""

    def __init__(self, pages: Mapping[str, str]) -> None:
        body = {f"/{name}": html.encode("utf-8") for name, html in pages.items()}

        class _Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                page = body.get(self.path)
                if page is None:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(page)))
                self.end_headers()
                self.wfile.write(page)

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002, ARG002 - stdlib
                return

        class _Server(http.server.ThreadingHTTPServer):
            def handle_error(self, request: object, client_address: object) -> None:
                """A browser that drops a connection (it closes a page, or Chrome is stopped) is
                not the probe's error: nothing is written to the console for it."""
                del request, client_address

        self._names = frozenset(pages)
        self._server = _Server(("127.0.0.1", 0), _Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    @property
    def port(self) -> int:
        return int(self._server.server_address[1])

    def url(self, name: str) -> str:
        if name not in self._names:
            raise KeyError(name)
        return f"http://127.0.0.1:{self.port}/{name}"

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(5.0)
