"""Probe P3 (step-6 design §3.2 "Evidence gate", §5 row P3): the six hazard pages, the page set,
one sample per act from the pure step 6 functions, the closed report and its bar, the
resumable command and its folder guard, and the import rules. Offline: every report here comes
from the real observer on page-shaped snapshots; nothing live runs."""

from __future__ import annotations

import ast
import json
import re
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from steerai.loop2.decision import Verb
from steerai.loop2.speed_probe import frame_probe as fp
from steerai.probes import batch_hazard_page as hp
from steerai.probes.memory_guard import EXIT_LOW_MEMORY
from steerai.world.effects import Observed, ValueFact, observe
from steerai.world.elements import Element
from steerai.world.model import Snapshot

ROOT = Path(__file__).resolve().parents[2]
PROBE_DIR = ROOT / "steerai" / "loop2" / "speed_probe"
PAGE_FILE = ROOT / "steerai" / "probes" / "batch_hazard_page.py"
CANARY = "CANARY-Ada-Lovelace-https://site.example/C:/Users/someone"


# ---- the six pages ------------------------------------------------------------------------------


def _script(page: hp.HazardPage) -> str:
    return page.html.split("<script>", 1)[1] if "<script>" in page.html else ""


def test_there_are_exactly_the_seven_pages_the_design_names_in_its_order() -> None:
    assert [p.id for p in hp.HAZARD_PAGES] == [
        "alert",
        "select_popup",
        "datalist",
        "geolocation",
        "inline_warning",
        "staged_swap",
        "owned_staged_swap",
    ]
    assert len({p.path for p in hp.HAZARD_PAGES}) == 7
    assert hp.pages() == {p.path: p.html for p in hp.HAZARD_PAGES}


def test_the_alert_page_opens_alert_on_its_click() -> None:
    assert re.search(r"\balert\(", _script(hp.ALERT))
    assert hp.ALERT.trigger.verb == "click"
    assert f">{hp.ALERT.trigger.name}</button>" in hp.ALERT.html


def test_the_select_page_is_a_native_select_opened_by_expand() -> None:
    assert "<select" in hp.SELECT_POPUP.html
    assert 'role="' not in hp.SELECT_POPUP.html  # native, no ARIA stand-in
    assert hp.SELECT_POPUP.trigger.verb == "expand"
    assert hp.SELECT_POPUP.trigger.roles == ("ComboBox",)


def test_the_datalist_page_types_into_a_field_with_a_datalist() -> None:
    html = hp.DATALIST.html
    assert '<input id="stop" list="stops"' in html
    assert '<datalist id="stops">' in html
    options = re.findall(r'<option value="([^"]+)">', html)
    trigger = hp.DATALIST.trigger
    assert trigger.verb == "type"
    assert trigger.text is not None
    assert sum(o.startswith(trigger.text) for o in options) >= 2  # the typed text opens a list


def test_the_geolocation_page_asks_for_the_position_on_its_click() -> None:
    assert "navigator.geolocation.getCurrentPosition(" in _script(hp.GEOLOCATION)
    assert hp.GEOLOCATION.trigger.verb == "click"


def test_the_inline_warning_is_removed_on_typing_beside_the_field_not_under_it() -> None:
    html, script = hp.INLINE_WARNING.html, _script(hp.INLINE_WARNING)
    assert '<span id="warn">' in html
    assert html.index("</label>") < html.index('<span id="warn">')  # a sibling of the field
    assert 'addEventListener("input"' in script
    assert "warn.remove()" in script
    assert hp.INLINE_WARNING.trigger.verb == "type"


def test_the_staged_swap_removes_now_and_inserts_300_ms_later() -> None:
    script = _script(hp.STAGED_SWAP)
    assert hp.SWAP_DELAY_MS == 300
    removal, insert = script.index("old.remove()"), script.index("setTimeout(")
    assert removal < insert
    assert re.search(r"\}, 300\);", script)
    assert 'addEventListener("input"' in script
    assert hp.STAGED_SWAP.trigger.verb == "type"


def test_the_owned_swap_lists_its_options_under_the_combobox_and_swaps_them_later() -> None:
    """[V2.231]: the ordinary autocomplete. The listbox sits inside the combobox, so the removal
    is owned; typing removes the options at once and inserts different ones 300 ms later."""
    html, script = hp.OWNED_STAGED_SWAP.html, _script(hp.OWNED_STAGED_SWAP)
    combo = html.index('role="combobox"')
    edit, listbox = html.index("<input", combo), html.index('role="listbox"', combo)
    close = html.index("</div>", combo)
    assert combo < edit < listbox < close  # the input and the listbox inside the combobox
    before = re.findall(r'role="option">([^<]+)<', html)
    after = re.findall(r'"([A-Z][a-z]+ [a-z]+)"', script)
    assert len(before) >= 2
    assert len(after) >= 2
    assert not set(before) & set(after)  # different options arrive
    assert 'addEventListener("input"' in script
    assert script.index(".remove()") < script.index("setTimeout(")
    assert re.search(r"\}, 300\);", script)
    trigger = hp.OWNED_STAGED_SWAP.trigger
    assert (trigger.verb, trigger.roles) == ("type", ("Edit",))


def test_the_pages_are_generic_and_reach_nothing_beyond_their_own_server() -> None:
    banned = ("http:", "https:", "//", "fetch(", "XMLHttpRequest", "WebSocket", "src=", "href=",
              "import(", "@import", "url(")  # fmt: skip
    for page in hp.HAZARD_PAGES:
        for word in banned:
            assert word not in page.html, (page.id, word)
        assert page.path.startswith("/hazard/")


def test_the_page_module_never_imports_the_v2_loop() -> None:
    tree = ast.parse(PAGE_FILE.read_text("utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert not any(a.name.startswith("steerai.loop2") for a in node.names)
        if isinstance(node, ast.ImportFrom):
            assert not (node.module or "").startswith("steerai.loop2")


# ---- the page set -------------------------------------------------------------------------------


def test_the_page_set_is_the_stage_1_local_set_plus_the_six_hazard_pages() -> None:
    ids = [p.id for p in fp.PAGES]
    assert len(ids) == len(set(ids))
    stage1 = [p for p in fp.PAGES if p.set == "stage1"]
    hazard = [p for p in fp.PAGES if p.set == "hazard"]
    assert [p.id for p in hazard] == [f"h_{h.id}" for h in hp.HAZARD_PAGES]
    assert len(hazard) == 7
    fixtures = {p.fixture for p in stage1}
    assert fixtures == {"3d", "gallery", "large"}  # stage1.SETS
    assert {p.id for p in stage1 if p.fixture == "3d"} == {
        "3d-a", "3d-b", "3d-c-button", "3d-c-nobutton", "3d-d"
    }  # fmt: skip
    assert {p.id for p in stage1 if p.fixture == "large"} == {"lg1", "lg2"}


def test_only_the_verbs_p3_names_are_sent_and_rows_with_none_are_left_out() -> None:
    assert frozenset({"focus", "type", "click", "choose", "check", "expand"}) == fp.P3_VERBS
    for page in fp.PAGES:
        assert page.acts, page.id
        for act in page.acts:
            assert act.verb in fp.P3_VERBS, (page.id, act.verb)
    gallery = {p.id for p in fp.PAGES if p.fixture == "gallery"}
    for row in ("g07", "g08", "g09", "g10", "g11", "g21"):  # select only
        assert row not in gallery
    g23 = next(p for p in fp.PAGES if p.id == "g23")
    assert [a.verb for a in g23.acts] == ["focus", "type"]  # the press after it is not a P3 verb


def test_every_type_is_preceded_by_a_focus_on_the_same_target() -> None:
    """The act port types only into the live focus (`target_not_focused`, act_port.py:512),
    and the controller is told to focus first: the probe sends the same pair."""
    for page in fp.PAGES:
        for i, act in enumerate(page.acts):
            if act.verb == "type":
                prev = page.acts[i - 1]
                assert i > 0, page.id
                assert (prev.verb, prev.roles, prev.name) == ("focus", act.roles, act.name)
                assert not prev.hazard


def test_every_hazard_trigger_is_rated_r0_or_r1_so_it_is_sent() -> None:
    """A trigger rated R2 is never sent (step 3 sends nothing above R1): its page would
    measure nothing. Rated by the gate's own `action_risk` on a page-shaped read."""
    for page in hp.HAZARD_PAGES:
        t = page.trigger
        target = _el(30, t.roles[0], t.name, 10)
        act = fp.ProbeAct(t.verb, t.roles, t.name, text=t.text)
        sent = fp.dispatch_for(act, target, _obs([WIN, TAB, DOC, target]))
        assert sent.risk in ("R0", "R1"), page.id


def test_each_hazard_page_has_exactly_one_hazard_act_and_stage_1_pages_none() -> None:
    for page in fp.PAGES:
        flagged = [a for a in page.acts if a.hazard]
        assert len(flagged) == (1 if page.set == "hazard" else 0), page.id


def test_every_served_path_is_on_the_probe_server() -> None:
    served = fp.served_pages()
    for page in fp.PAGES:
        assert page.path in served, page.id


# ---- one sample ---------------------------------------------------------------------------------


def _el(
    eid: int,
    role: str,
    name: str,
    parent: int | None,
    *,
    rid: tuple[int, ...] | None = None,
) -> Element:
    return Element(
        id=eid,
        depth=0 if parent is None else 1,
        role=role,
        name=name,
        box=(0, 10 * eid, 100, 10 * eid + 8),
        offscreen=False,
        enabled=True,
        runtime_id=(9, eid) if rid is None else rid,
        parent_id=parent,
    )


WIN = _el(1, "Window", "Window", None)
TAB = _el(3, "TabItem", "Contact page", 1)
DOC = _el(10, "Document", "Contact page", 1)
FIELD = _el(12, "Edit", "Email address", 10)
WARN = _el(13, "Text", "This field is required", 10)
POPUP = _el(20, "List", "Suggestions", 1)
PAGE = [WIN, TAB, DOC, FIELD, WARN]
TYPED = ValueFact(filled=True, digest="typed")
EMPTY = ValueFact(filled=False, digest="empty")


def _obs(elements: Sequence[Element], *, stable: bool = True, value: ValueFact = EMPTY) -> Observed:
    snapshot = Snapshot(
        id="s",
        hwnd=0x10,
        process="app.exe",
        title="t",
        taken_at=0.0,
        elements=list(elements),
        node_count=len(elements),
        stable=stable,
        caps_read=True,
    )
    return Observed(snapshot=snapshot, url="http://127.0.0.1/x", windows=(16,), acted_value=value)


def _measure(
    before: Observed, after: Observed, read_back: bool | None = True, verb: Verb = "type"
) -> dict[str, Any]:
    report = observe(before, after, acted=FIELD.runtime_id)
    return fp.measure(before, after, report, acted=FIELD.runtime_id, read_back=read_back, verb=verb)


def test_a_removal_ends_the_batch_at_row_9() -> None:
    """[V2.233]: a `dismissed` always ends the batch, decided by row 9."""
    row = _measure(_obs(PAGE), _obs([WIN, TAB, DOC, FIELD], value=TYPED))
    assert "dismissed" in row["tokens"]
    assert "owned" not in row
    assert row["decided_by"] == 9
    assert row["frame"] == "none"
    assert row["ends"] is True
    assert row["r11"] is True


def test_a_list_outside_the_page_is_other_and_ends_the_batch() -> None:
    row = _measure(_obs(PAGE), _obs([*PAGE, POPUP], value=TYPED))
    assert row["frame"] == "other"
    assert "frame_changed" in row["tokens"]
    assert row["ends"] is True
    assert row["decided_by"] == 8
    assert row["r11"] is True


def test_a_tab_rename_alone_after_a_verified_type_continues_at_the_bound() -> None:
    renamed = [replace(TAB, name="Contact page (1)") if e is TAB else e for e in PAGE]
    row = _measure(_obs(PAGE), _obs(renamed, value=TYPED))
    assert row["frame"] == "names_only"
    assert row["ends"] is False  # the most permissive next action continues
    assert row["decided_by"] == 10
    assert row["outside"] == [{"role": "TabItem", "fields": ["name"]}]
    assert row["r11"] is True


def test_an_unread_sample_has_no_r11_value() -> None:
    row = _measure(_obs(PAGE), _obs(PAGE, stable=False))
    assert row["frame"] == "unread"
    assert row["r11"] is None
    assert row["ends"] is True
    assert row["decided_by"] == 3  # an `unknown` report has no quiet token: the existing rule


def test_the_acted_verb_is_the_verb_sent() -> None:
    """[V2.233] row 6: empty classes after a verified act count only after a `type`."""
    renamed = [replace(TAB, name="Contact page (1)") if e is TAB else e for e in PAGE]
    after = _obs(renamed, value=EMPTY)  # no own value change: an empty class set
    assert _measure(_obs(PAGE), after, verb="type")["decided_by"] == 10
    assert _measure(_obs(PAGE), after, verb="focus")["decided_by"] == 6


def test_the_bound_takes_the_most_permissive_next_action() -> None:
    """Rows 1, 4 and 5 of §9 can only end a batch: at same target, R1 and on the acted element
    the rule's answer is the most a real next action could get, so `ends` True holds for any."""
    assert fp.BOUND == {"same_target": True, "next_risk": "R1", "next_on_acted": True}


def test_a_type_dispatch_carries_its_text_as_a_goal_span_and_a_risk() -> None:
    act = fp.ProbeAct("type", ("Edit",), "Email address", text="a")
    read = _obs(PAGE)
    sent = fp.dispatch_for(act, FIELD, read)
    assert sent.text == "a"
    assert sent.provenance == "goal_span"
    assert sent.runtime_id == FIELD.runtime_id
    assert sent.role == "Edit"
    assert sent.action.verb == "type"
    assert sent.action.param == fp.PARAM
    assert sent.risk in ("R0", "R1")


def test_the_target_is_found_by_role_and_name_and_never_guessed() -> None:
    read = _obs(PAGE)
    assert fp.target_of(fp.ProbeAct("type", ("Edit",), "Email  address"), read) == FIELD
    assert fp.target_of(fp.ProbeAct("click", ("Button",), "Email address"), read) == "not_found"
    twin = _el(14, "Edit", "Email address", 10)
    assert fp.target_of(fp.ProbeAct("type", ("Edit",), "Email address"), _obs([*PAGE, twin])) == (
        "ambiguous"
    )


# ---- the report and its bar ---------------------------------------------------------------------


def _sample(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "act": 0, "verb": "type", "hazard": False, "status": "watched", "risk": "R1",
        "read_back": "true", "frame": "none", "tokens": [], "classes": ["own_value"],
        "unread": [], "ends": False, "r11": True, "code": None,
    }  # fmt: skip
    base.update(over)
    return base


def _state(over: dict[str, list[dict[str, Any]]] | None = None) -> dict[str, Any]:
    pages: dict[str, Any] = {}
    for page in fp.PAGES:
        samples = []
        for n in range(page.passes):
            for i, act in enumerate(page.acts):
                hazard = act.hazard
                samples.append(
                    _sample(
                        act=i,
                        verb=act.verb,
                        hazard=hazard,
                        ends=hazard,
                        frame="other" if hazard else "none",
                        tokens=["frame_changed"] if hazard else [],
                        **{"pass": n},
                    )
                )
        pages[page.id] = {"status": "finished", "data": {"samples": samples}}
    for pid, samples in (over or {}).items():
        pages[pid] = {"status": "finished", "data": {"samples": samples}}
    return {"pages": pages}


def _hazard(**over: Any) -> list[dict[str, Any]]:
    """A hazard act's five passes, every one with `over`."""
    return [_sample(hazard=True, **{"pass": n}, **over) for n in range(fp.HAZARD_PASSES)]


def test_the_bar_passes_when_every_hazard_ends_none_is_names_only_and_r11_holds() -> None:
    report = fp.build_report(_state())
    assert report["bar"] == {
        "batch_ends_on_every_hazard_page": "pass",
        "five_watched_on_every_hazard_page": "pass",
        "hazard_passes_agree": "pass",
        "no_names_only_on_a_hazard_act": "pass",
        "r11_on_every_read_sample": "pass",
    }
    assert report["verdict"] == "pass"
    assert report["repeats"] == fp.REPEATS_NOTE
    assert "determinism, not a failure rate" in fp.REPEATS_NOTE


def test_hazard_pages_run_five_passes_and_stage_1_pages_one() -> None:
    assert fp.HAZARD_PASSES == 5
    for page in fp.PAGES:
        assert page.passes == (5 if page.set == "hazard" else 1), page.id


def test_hazard_samples_ending_by_different_frames_pass_and_are_labelled() -> None:
    """[V2.232] (a): the alert page's `other` against `unread` both end the batch: reported as
    `ends_by_different_rows` with each sample's frame and row, never a failure."""
    samples = _hazard(frame="unread", ends=True, r11=None, decided_by=2, unread=["url"])
    for i in (0, 2):
        samples[i].update(frame="other", tokens=["frame_changed"], r11=True, decided_by=8,
                          unread=[])  # fmt: skip
    report = fp.build_report(_state({"h_alert": samples}))
    row = next(r for r in report["pages"] if r["id"] == "h_alert")
    assert row["agree"] is True
    assert row["ends_by_different_rows"] is True
    assert [e["frame"] for e in row["endings"]] == ["other", "unread", "other", "unread", "unread"]
    assert [e["decided_by"] for e in row["endings"]] == [8, 2, 8, 2, 2]
    assert row["endings"][1]["unread"] == ["url"]
    assert row["note"] == fp.ALERT_NOTE
    assert "a modal blocks the read" in fp.ALERT_NOTE
    assert report["verdict"] == "pass"


def test_a_frame_of_none_on_a_hazard_act_passes_when_the_batch_ends() -> None:
    report = fp.build_report(_state({"h_staged_swap": _hazard(frame="none", ends=True)}))
    assert report["verdict"] == "pass"


def test_names_only_on_a_hazard_act_fails() -> None:
    report = fp.build_report(_state({"h_datalist": _hazard(frame="names_only", ends=True)}))
    assert report["bar"]["no_names_only_on_a_hazard_act"] == "fail"
    assert report["verdict"] == "fail"


def test_a_decided_by_outside_1_to_10_is_dropped() -> None:
    report = fp.build_report(_state({"h_datalist": _hazard(frame="other", ends=True,
                                                           decided_by=11)}))  # fmt: skip
    row = next(r for r in report["pages"] if r["id"] == "h_datalist")
    assert {s["decided_by"] for s in row["samples"]} == {None}
    assert {"owned", "row"}.isdisjoint(fp.SAMPLE_KEYS)


def test_a_watched_pass_that_continues_fails_even_when_another_pass_was_not_sent() -> None:
    """A continuing hazard act is a measured failure; a pass that sent nothing cannot hide it."""
    samples = _hazard(frame="none", ends=False)
    samples[1] = _sample(hazard=True, status="not_sent", frame=None, ends=None, **{"pass": 1})
    report = fp.build_report(_state({"h_owned_staged_swap": samples}))
    assert report["bar"]["batch_ends_on_every_hazard_page"] == "fail"
    assert report["verdict"] == "fail"


def test_a_continuing_pass_breaks_agreement_on_the_end() -> None:
    samples = _hazard(frame="other", ends=True)
    samples[0]["ends"] = False
    samples[1] = _sample(hazard=True, status="not_sent", frame=None, ends=None, **{"pass": 1})
    report = fp.build_report(_state({"h_datalist": samples}))
    row = next(r for r in report["pages"] if r["id"] == "h_datalist")
    assert row["agree"] is False
    assert report["bar"]["hazard_passes_agree"] == "fail"


def _load(n: int, outcome: str, **over: Any) -> list[dict[str, Any]]:
    """One page load of a focus-then-type hazard page: `sample`, `setup` or `hazard` failed."""
    focus = _sample(act=0, verb="focus", ends=False, **{"pass": n})
    hazard = _sample(act=1, hazard=True, frame="other", ends=True, **{"pass": n}, **over)
    if outcome == "setup":
        focus.update(status="not_sent", code="element_not_actionable", frame=None, ends=None)
        hazard.update(status="not_sent", code="focus_lost", frame=None, ends=None)
    if outcome == "hazard":
        hazard.update(status="not_foreground", frame=None, ends=None)
    return [focus, hazard]


def test_each_load_is_a_sample_or_a_setup_failure_or_an_unsent_hazard() -> None:
    assert fp.pass_outcome(_load(0, "sample")) == "sample"
    assert fp.pass_outcome(_load(0, "setup")) == "setup_failed:element_not_actionable"
    assert fp.pass_outcome(_load(0, "hazard")) == "hazard_not_sent:not_foreground"
    for token in ("sample", "setup_failed:element_not_actionable", "hazard_not_sent:covered"):
        assert fp.sanitize(token) == token


def test_five_watched_in_seven_loads_passes_the_count() -> None:
    outcomes = ["sample", "setup", "sample", "hazard", "sample", "sample", "sample"]
    samples = [x for n, o in enumerate(outcomes) for x in _load(n, o)]
    report = fp.build_report(_state({"h_datalist": samples}))
    row = next(r for r in report["pages"] if r["id"] == "h_datalist")
    assert row["counts"] == {"loads": 7, "watched": 5, "setup_failed": 1, "hazard_not_sent": 1}
    assert row["loads"] == [
        "sample", "setup_failed:element_not_actionable", "sample",
        "hazard_not_sent:not_foreground", "sample", "sample", "sample",
    ]  # fmt: skip
    assert row["status"] == "finished"
    assert report["bar"]["five_watched_on_every_hazard_page"] == "pass"
    assert report["verdict"] == "pass"


def test_four_watched_in_ten_loads_is_not_measured_and_fails_the_verdict() -> None:
    outcomes = ["sample"] * 4 + ["setup"] * 6
    samples = [x for n, o in enumerate(outcomes) for x in _load(n, o)]
    report = fp.build_report(_state({"h_datalist": samples}))
    row = next(r for r in report["pages"] if r["id"] == "h_datalist")
    assert row["status"] == "not_measured"
    assert row["counts"]["loads"] == fp.MAX_LOADS
    assert report["bar"]["five_watched_on_every_hazard_page"] == "fail"
    assert report["verdict"] == "fail"
    assert "stop, not a measured number" in report["loads_note"]


def test_a_session_loads_a_hazard_page_until_five_are_watched_or_ten_loads(
    tmp_path: Path,
) -> None:
    page = next(p for p in fp.PAGES if p.id == "h_datalist")
    calls: list[int] = []

    def flaky(p: fp.ProbePage) -> list[dict[str, Any]]:
        calls.append(1)
        return _load(0, "setup" if len(calls) in (2, 4) else "sample")

    out: list[str] = []
    fp.run_session(tmp_path / "a", run_page=flaky, read_free=lambda: 8000, write=out.append,
                   pages=(page,))  # fmt: skip
    assert len(calls) == 7
    calls.clear()

    def never(p: fp.ProbePage) -> list[dict[str, Any]]:
        calls.append(1)
        return _load(0, "setup")

    fp.run_session(tmp_path / "b", run_page=never, read_free=lambda: 8000, write=out.append,
                   pages=(page,))  # fmt: skip
    assert len(calls) == fp.MAX_LOADS


def test_a_finished_page_with_fewer_than_five_watched_fails_the_verdict() -> None:
    report = fp.build_report(_state({"h_alert": _hazard(frame="other", ends=True)[:4]}))
    assert report["bar"]["batch_ends_on_every_hazard_page"] == "not measured"
    assert report["bar"]["hazard_passes_agree"] == "not measured"
    assert report["bar"]["five_watched_on_every_hazard_page"] == "fail"
    assert report["verdict"] == "fail"


def test_the_acts_left_out_by_the_verb_filter_are_listed() -> None:
    left = fp.build_report({"pages": {}})["left_out"]
    assert {"page": "g07", "verb": "select"} in left
    assert {"page": "g23", "verb": "press"} in left
    assert {"page": "g19", "verb": "select"} in left
    assert all(e["verb"] not in fp.P3_VERBS for e in left)


def test_a_hazard_page_whose_batch_continues_fails_the_bar() -> None:
    report = fp.build_report(_state({"h_datalist": _hazard(ends=False)}))
    assert report["bar"]["batch_ends_on_every_hazard_page"] == "fail"
    assert report["verdict"] == "fail"


def test_a_setup_names_only_is_listed_with_its_load_and_outside_changes_and_not_judged() -> None:
    """[V2.232] (b): setup samples on hazard pages are reported, never judged."""
    outside = [{"role": "TabItem", "fields": ["name"]}]
    samples = [x for n in range(5) for x in _load(n, "sample")]
    samples[2].update(frame="names_only", tokens=["frame_changed"], outside=outside)  # load 1
    report = fp.build_report(_state({"h_inline_warning": samples}))
    assert report["setup_names_only"] == [
        {"page": "h_inline_warning", "pass": 1, "act": 0, "outside": outside}
    ]
    assert report["verdict"] == "pass"


def test_names_only_on_a_stage_1_page_is_reported_not_a_failure() -> None:
    report = fp.build_report(_state({"g01": [_sample(verb="click", frame="names_only")]}))
    assert report["verdict"] == "pass"


def test_an_r11_break_on_any_read_sample_fails_and_unread_samples_are_left_out() -> None:
    broken = fp.build_report(_state({"3d-a": [_sample(r11=False)]}))
    assert broken["bar"]["r11_on_every_read_sample"] == "fail"
    unread = fp.build_report(_state({"3d-a": [_sample(frame="unread", r11=None)]}))
    assert unread["bar"]["r11_on_every_read_sample"] == "pass"


def test_a_hazard_page_not_run_is_not_measured_and_one_never_watched_fails() -> None:
    state = _state()
    del state["pages"]["h_geolocation"]
    assert fp.build_report(state)["verdict"] == "not measured"
    unsent = fp.build_report(_state({"h_alert": _hazard(status="not_found", ends=None)}))
    assert unsent["bar"]["batch_ends_on_every_hazard_page"] == "not measured"
    assert unsent["bar"]["five_watched_on_every_hazard_page"] == "fail"
    assert unsent["verdict"] == "fail"


def test_a_failure_wins_over_a_page_not_measured() -> None:
    state = _state({"h_datalist": _hazard(ends=False)})
    del state["pages"]["h_alert"]
    assert fp.build_report(state)["bar"]["batch_ends_on_every_hazard_page"] == "fail"


def test_the_report_schema_is_closed() -> None:
    report = fp.build_report(_state())
    assert set(report) == fp.REPORT_KEYS
    assert "code" in fp.SAMPLE_KEYS
    assert set(report["counts"]) == fp.COUNT_KEYS
    for row in report["pages"]:
        assert set(row) == fp.PAGE_KEYS
        for sample in row["samples"]:
            assert set(sample) == fp.SAMPLE_KEYS
    assert json.loads(json.dumps(report)) == report


def test_every_page_is_reported_before_anything_ran() -> None:
    report = fp.build_report({"pages": {}})
    assert [r["id"] for r in report["pages"]] == [p.id for p in fp.PAGES]
    assert {r["status"] for r in report["pages"]} == {"not run"}
    assert report["verdict"] == "not measured"


def test_a_canary_never_survives_the_sanitiser() -> None:
    dirty = _sample(tokens=[CANARY, "frame_changed"], classes=[CANARY], frame=CANARY, verb=CANARY,
                    extra=CANARY, **{CANARY: 1})  # fmt: skip
    clean = fp.sanitize(dirty)
    text = json.dumps(clean)
    assert "CANARY" not in text
    assert "Ada" not in text
    assert "http" not in text
    assert "frame_changed" in text
    assert fp.sanitize(1.5) == 1.5
    assert fp.sanitize(float("nan")) is None
    assert fp.sanitize(object()) == fp.REDACTED


# ---- the resumable command ----------------------------------------------------------------------


def _pages(*ids: str) -> tuple[fp.ProbePage, ...]:
    return tuple(p for p in fp.PAGES if p.id in ids)


def _ok(page: fp.ProbePage) -> list[dict[str, Any]]:
    return [
        _sample(act=i, verb=a.verb, hazard=a.hazard, ends=True) for i, a in enumerate(page.acts)
    ]


def _recording(seen: list[str]) -> Any:  # Any: a run_page callable
    def run_page(page: fp.ProbePage) -> list[dict[str, Any]]:
        seen.append(page.id)
        return _ok(page)

    return run_page


def _session(
    folder: Path, run_page: Any, *, free: int = 8000, pages: tuple[fp.ProbePage, ...] | None = None
) -> tuple[int, list[str]]:
    out: list[str] = []
    code = fp.run_session(
        folder,
        run_page=run_page,
        read_free=lambda: free,
        write=out.append,
        pages=pages or _pages("g01", "h_alert"),
    )
    return code, out


def test_a_run_samples_every_page_and_writes_one_report(tmp_path: Path) -> None:
    seen: list[str] = []

    def run_page(page: fp.ProbePage) -> list[dict[str, Any]]:
        seen.append(page.id)
        return _ok(page)

    code, _ = _session(tmp_path, run_page)
    assert code == 0
    assert seen == ["g01"] + ["h_alert"] * fp.HAZARD_PASSES
    assert sorted(p.name for p in tmp_path.iterdir()) == ["report.json", "state.json"]
    report = json.loads((tmp_path / "report.json").read_text("utf-8"))
    assert {r["id"]: r["status"] for r in report["pages"]}["h_alert"] == "finished"


def test_a_second_run_never_redoes_a_finished_page(tmp_path: Path) -> None:
    _session(tmp_path, _ok)
    seen: list[str] = []
    _session(tmp_path, _recording(seen))
    assert seen == []


def test_an_interrupted_page_is_recorded_and_resumed(tmp_path: Path) -> None:
    def stop(_page: fp.ProbePage) -> list[dict[str, Any]]:
        raise KeyboardInterrupt

    code, _ = _session(tmp_path, stop)
    assert code == fp.EXIT_INTERRUPTED
    state = json.loads((tmp_path / "state.json").read_text("utf-8"))
    assert state["pages"]["g01"] == {"status": "interrupted", "reason": "keyboard_interrupt"}
    seen: list[str] = []
    _session(tmp_path, _recording(seen))
    assert seen == ["g01"] + ["h_alert"] * fp.HAZARD_PASSES


def test_a_page_that_raises_is_recorded_by_type_and_stops_the_run(tmp_path: Path) -> None:
    def boom(_page: fp.ProbePage) -> list[dict[str, Any]]:
        raise OSError(CANARY)

    code, out = _session(tmp_path, boom)
    assert code == 1
    assert "CANARY" not in "".join(out)
    state = (tmp_path / "state.json").read_text("utf-8")
    assert "CANARY" not in state
    assert '"error"' in state


def test_it_refuses_below_3_gb_free_and_runs_nothing(tmp_path: Path) -> None:
    seen: list[str] = []
    code, _ = _session(tmp_path, _recording(seen), free=3071)
    assert code == EXIT_LOW_MEMORY
    assert seen == []
    state = json.loads((tmp_path / "state.json").read_text("utf-8"))
    assert state["pages"]["g01"] == {"status": "refused", "reason": "low_memory"}


def test_the_canary_never_reaches_the_report_or_the_state(tmp_path: Path) -> None:
    def leaky(page: fp.ProbePage) -> list[dict[str, Any]]:
        return [_sample(tokens=[CANARY], verb=CANARY, frame=CANARY, note=CANARY) for _ in page.acts]

    _session(tmp_path, leaky)
    for name in ("state.json", "report.json"):
        text = (tmp_path / name).read_text("utf-8")
        assert "CANARY" not in text, name
        assert "Ada" not in text, name


@pytest.fixture
def lad(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A LOCALAPPDATA of the test's own, so the folder guard never reads the real one."""
    folder = tmp_path / "lad"
    monkeypatch.setenv("LOCALAPPDATA", str(folder))
    return folder


@pytest.mark.usefixtures("lad")
def test_the_dry_run_prints_the_plan_and_touches_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "out"
    assert fp.main(["--dir", str(folder), "--plan"]) == 0
    printed = capsys.readouterr().out
    assert "h_staged_swap" in printed
    assert "3072" in printed
    assert not folder.exists()


@pytest.mark.usefixtures("lad")
def test_a_floor_below_3_gb_or_an_unknown_page_is_refused(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        fp.main(["--dir", str(tmp_path / "out"), "--min-free-mb", "2048", "--plan"])
    with pytest.raises(SystemExit):
        fp.main(["--dir", str(tmp_path / "out"), "--only", "nope", "--plan"])


def test_main_refuses_a_folder_in_the_products_steer_tree(lad: Path) -> None:
    with pytest.raises(SystemExit):
        fp.main(["--dir", str(lad / "steer" / "p3"), "--plan"])


def test_the_folder_is_never_the_products_tree_or_inside_the_repo(tmp_path: Path) -> None:
    lad = tmp_path / "lad"
    assert fp.dir_allowed(tmp_path / "p3", local_app_data=lad, repo=ROOT)
    assert not fp.dir_allowed(lad / "steer" / "p3", local_app_data=lad, repo=ROOT)
    assert not fp.dir_allowed(lad / "STEER", local_app_data=lad, repo=ROOT)
    assert not fp.dir_allowed(ROOT / "out", local_app_data=lad, repo=ROOT)
    assert not fp.dir_allowed(tmp_path / "p3", local_app_data=None, repo=ROOT)


def test_main_refuses_a_folder_in_the_repo(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(ROOT.parent / "no-such-lad"))
    with pytest.raises(SystemExit):
        fp.main(["--dir", str(ROOT / "p3-out"), "--plan"])


# ---- never wired into the product ---------------------------------------------------------------


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text("utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def test_nothing_in_the_product_imports_the_probe() -> None:
    for path in (ROOT / "steerai").rglob("*.py"):
        if PROBE_DIR in path.parents:
            continue
        assert not any("speed_probe" in name for name in _imports(path)), path


def test_the_probe_never_wires_step_6_switches_step_4_on_or_calls_a_model() -> None:
    banned = (
        "LIVE_STEPS",
        "step4_ports",
        "anthropic",
        "goal_provider",
        "open_ledger",
        "LedgerStart",
        "run_task",
        "Runner",
        "steerai.loop2.steps",
        "steerai.loop2.cli",
        "LOCALAPPDATA\\steer",
    )
    for path in PROBE_DIR.glob("*.py"):
        text = path.read_text("utf-8")
        for word in banned:
            assert word not in text, (path.name, word)
