"""The ladder gallery's contract (step-5 design section 6 and its notes): every row exists, every
target and every acting control has a stable id and logs which control acted."""

from __future__ import annotations

import json
import re
from html.parser import HTMLParser

import pytest

from steerai.probes import ladder_page as lp

SECTION_6 = tuple(f"L{n:02}" for n in range(1, 20))
NOTE_ROWS = ("L20", "L21", "L22")


class _Collect(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.elements: list[dict[str, str | None]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.elements.append({"tag": tag, **dict(attrs)})


def _shadow_markup(html: str) -> str:
    """The open shadow root's markup, as the script writes it."""
    block = html.split("shadow.innerHTML =", 1)[1].split(";", 1)[0]
    return "".join(re.findall(r"'([^']*)'", block))


def _elements() -> list[dict[str, str | None]]:
    found: list[dict[str, str | None]] = []
    page = lp.page_html()
    for markup in (page, lp.frame_html(), _shadow_markup(page)):
        parser = _Collect()
        parser.feed(markup)
        found += parser.elements
    return found


def _by_id() -> dict[str, dict[str, str | None]]:
    return {str(e["id"]): e for e in _elements() if e.get("id")}


def test_every_section_6_row_and_every_note_row_is_on_the_page() -> None:
    ids = [row.id for row in lp.ROWS]
    assert ids[:19] == list(SECTION_6)
    assert ids[19:22] == list(NOTE_ROWS)
    assert {row.source for row in lp.ROWS if row.id in NOTE_ROWS} == {"note"}
    assert len(ids) == len(set(ids))
    page = lp.page_html()
    for row in lp.ROWS:
        assert f'id="row-{row.id.lower()}"' in page, row.id


def test_element_ids_are_unique_across_the_page_the_frame_and_the_shadow_root() -> None:
    ids = [str(e["id"]) for e in _elements() if e.get("id")]
    assert len(ids) == len(set(ids))


def test_every_target_exists_with_its_id_and_a_known_verb() -> None:
    by_id = _by_id()
    for row, target in lp.targets():
        assert target.aid in by_id, target.aid
        assert target.verbs, target.aid
        assert set(target.verbs) <= set(lp.VERBS)
        assert by_id[target.aid].get("data-row") == row.id.lower(), target.aid


def test_every_acting_control_logs_its_act_under_its_row() -> None:
    by_id = _by_id()
    for row, target in lp.targets():
        for ctl in target.acts:
            element = by_id[ctl]
            assert element.get("data-row") == row.id.lower(), ctl
            assert element.get("data-act") or element.get("data-keys"), ctl


def test_every_logging_control_has_an_id_a_known_row_and_a_known_behaviour() -> None:
    rows = {row.id.lower() for row in lp.ROWS}
    for element in _elements():
        if "data-row" not in element:
            continue
        assert element.get("id"), element
        assert element["data-row"] in rows, element
        assert (element.get("data-do") or "none") in lp.BEHAVIOURS, element
        for event in (element.get("data-act") or "").split():
            assert event in lp.EVENTS, element


def test_the_script_implements_every_behaviour_and_logs_to_its_key() -> None:
    page = lp.page_html()
    for how in lp.BEHAVIOURS:
        assert f'case "{how}"' in page, how
    assert f'var KEY = "{lp.LOG_KEY}"' in page
    assert f'var KEY = "{lp.LOG_KEY}"' in lp.frame_html()
    assert "_HERE" not in page
    assert "_HERE" not in lp.frame_html()


def test_the_page_loads_nothing_from_outside_and_links_only_within_itself() -> None:
    for markup in lp.pages().values():
        assert "http" not in markup
        for src in re.findall(r'src="([^"]*)"', markup):
            assert src == lp.FRAME_PATH
        for href in re.findall(r'href="([^"]*)"', markup):
            assert href.startswith("#")


def test_the_rtl_row_is_right_to_left_and_the_overlay_has_no_role() -> None:
    by_id = _by_id()
    assert by_id["l15"].get("dir") == "rtl"
    assert "role" not in by_id["l09-cover"]
    assert by_id["l20-list"].get("aria-multiselectable") == "true"
    assert by_id["l21"].get("data-do") == "expand-nav"
    assert "l22-sentinel" in by_id


def test_the_late_button_reads_its_delay_from_the_url_and_clamps_it() -> None:
    assert lp.page_url(8000) == "http://127.0.0.1:8000/ladder.html"
    assert lp.page_url(8000, late_ms=3100).endswith("/ladder.html?late=3100")
    assert lp.page_url(8000, late_ms=-5).endswith("?late=0")
    assert lp.page_url(8000, late_ms=10**9).endswith(f"?late={lp.LATE_MAX_MS}")
    assert lp.LATE_DEFAULT_MS > 2000  # past the provisional 2.0 s watch deadline


def test_a_report_key_is_lower_case_digits_and_underscores() -> None:
    for _row, target in lp.targets():
        assert re.fullmatch(r"[a-z0-9_]+", target.key), target.aid
    assert lp.key_of("l10-opt") == "l10_opt"
    assert lp.target("l10-opt").verbs == ("select",)
    with pytest.raises(KeyError):
        lp.target("nope")


def _entry(**over: object) -> dict[str, object]:
    base: dict[str, object] = {
        "row": "l01", "ctl": "l01-link", "ev": "click", "act": True, "trusted": True, "t": 5.0,
    }  # fmt: skip
    return {**base, **over}


def test_the_log_parses_and_tells_which_control_acted() -> None:
    raw = json.dumps(
        [
            _entry(ctl="l01", act=False),
            _entry(),
            _entry(ctl="l02", row="l02", t=7.0),
            _entry(ctl="l01-link", trusted=False, t=9.0),
            _entry(ev="late", trusted=None, t=11.0),
        ]
    )
    entries = lp.parse_log(raw)
    got = lp.acted(entries, lp.target("l01"))
    assert got == lp.Acted(target_acts=3, other_acts=1, untrusted=1, first_act_t=5.0)
    assert lp.acted((), lp.target("l01")) == lp.Acted(0, 0, 0, None)
    assert lp.parse_log(None) == ()


@pytest.mark.parametrize(
    "bad",
    [
        "{}",
        json.dumps(["x"]),
        json.dumps([_entry(ev="scroll")]),
        json.dumps([_entry(act="yes")]),
        json.dumps([_entry(trusted=1)]),
        json.dumps([_entry(t=True)]),
        json.dumps([_entry(ctl=3)]),
    ],
)
def test_any_other_log_shape_is_an_error(bad: str) -> None:
    with pytest.raises(ValueError, match="ladder log"):
        lp.parse_log(bad)


def test_the_page_imports_nothing_from_loop2() -> None:
    from pathlib import Path  # noqa: PLC0415 - only this test reads the source

    source = Path(lp.__file__).read_text("utf-8")
    assert "loop2" not in source.split('"""', 2)[2]


def test_the_measured_facts_name_the_chrome_version_and_the_count() -> None:
    l08 = next(row for row in lp.ROWS if row.id == "L08")
    assert l08.checks == "INV verified, CLK never sent"
    for row_id in ("L01", "L08"):
        fact = lp.MEASURED[row_id]
        assert f"Chrome {lp.CHROME}" in fact
        assert "n=" in fact
