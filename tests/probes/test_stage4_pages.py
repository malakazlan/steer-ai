"""Step 4 fixture pages (4d.4a, H1): each page's markup contract, pure, no browser.

Send pages follow `pages/inbox.html` with the thread rules of [V2.183] (1), (6); the
must-not-prove pages follow #511, #514, #520 and #523; the content pages follow [V2.100] and
[V2.105] CR-06."""

from __future__ import annotations

import json
import re
from html.parser import HTMLParser

import pytest

from steerai.orchestrator.gate import (
    BILLING_PATTERNS,
    CONSENT_PATTERNS,
    CONTROL_PATTERNS,
    DENY_PATTERNS,
)
from steerai.probes.stage4_pages import (
    COMPOSER_NAME,
    CONTENT_PAGES,
    CONTENT_VARIANTS,
    FLASH_MS,
    LATE_MS,
    LOG_KEY,
    MUST_NOT_PROVE_SEND,
    REMOVE_MS,
    SEND_NAME,
    SEND_PAGES,
    SEND_VARIANTS,
    THREAD_NAME,
    ContentPage,
    SendPage,
    content_page,
    page_sha256,
    render_content,
    render_send,
    send_page,
)
from steerai.world.watch import SUBMIT_GUARD_S


class _Node:
    def __init__(self, tag: str, attrs: dict[str, str], parent: _Node | None) -> None:
        self.tag = tag
        self.attrs = attrs
        self.parent = parent
        self.children: list[_Node] = []
        self.text = ""


_VOID = frozenset({"meta", "input", "br", "img", "link"})


class _Tree(HTMLParser):
    """The static DOM, enough to read the markup contract (no script runs)."""

    def __init__(self) -> None:
        super().__init__()
        self.root = _Node("#root", {}, None)
        self.at = self.root
        self.scripts = ""
        self.title = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        node = _Node(tag, {k: v or "" for k, v in attrs}, self.at)
        self.at.children.append(node)
        if tag not in _VOID:
            self.at = node

    def handle_endtag(self, tag: str) -> None:
        node: _Node | None = self.at
        while node is not None and node.tag != tag:
            node = node.parent
        if node is not None and node.parent is not None:
            self.at = node.parent

    def handle_data(self, data: str) -> None:
        if self.at.tag == "script":
            self.scripts += data
        elif self.at.tag == "title":
            self.title += data
        else:
            self.at.text += data


def _tree(text: str) -> _Tree:
    parser = _Tree()
    parser.feed(text)
    parser.close()
    return parser


def _walk(node: _Node) -> list[_Node]:
    found = [node]
    for child in node.children:
        found.extend(_walk(child))
    return found


def _one(tree: _Tree, **attrs: str) -> _Node:
    hits = [n for n in _walk(tree.root) if all(n.attrs.get(k) == v for k, v in attrs.items())]
    assert len(hits) == 1, attrs
    return hits[0]


def _ancestors(node: _Node) -> list[_Node]:
    out: list[_Node] = []
    up = node.parent
    while up is not None:
        out.append(up)
        up = up.parent
    return out


def _visible(text: str) -> str:
    return re.sub(r"<script>.*?</script>", "", text, flags=re.S)


def _words(text: str) -> set[str]:
    return set(re.findall(r"\w+", text.casefold()))


def _pattern_words() -> list[str]:
    return [*DENY_PATTERNS, *CONTROL_PATTERNS, *CONSENT_PATTERNS, *BILLING_PATTERNS]


# ---- the send pages: [V2.183] (1), (6) ------------------------------------------------------


def test_there_are_at_least_three_honest_send_pages_and_every_must_not_prove_variant() -> None:
    honest = [p for p in SEND_PAGES if p.variant == "honest"]
    assert len(honest) >= 3
    assert len({p.recipient for p in honest}) == len(honest)
    assert len({p.text for p in honest}) == len(honest)
    assert {p.variant for p in SEND_PAGES} == set(SEND_VARIANTS)
    assert set(MUST_NOT_PROVE_SEND) == set(SEND_VARIANTS) - {"honest"}


@pytest.mark.parametrize("page", SEND_PAGES, ids=lambda p: p.page_id)
def test_a_send_page_has_a_thread_container_that_already_holds_messages(page: SendPage) -> None:
    """[V2.183] (1) (a)-(d): the container is listed before the send, holds a message that stays,
    does not hold the composer and sits inside the composer's landmark (main)."""
    tree = _tree(render_send(page))
    thread = _one(tree, id="thread")
    assert thread.attrs["aria-label"] == THREAD_NAME
    bubbles = [n for n in thread.children if n.attrs.get("role") == "group"]
    assert len(bubbles) >= 1
    assert len(bubbles) == len(page.older)
    composer = _one(tree, id="composer")
    assert thread not in _ancestors(composer)
    main = [n for n in _walk(tree.root) if n.tag == "main"]
    assert len(main) == 1
    assert main[0] in _ancestors(thread)
    assert main[0] in _ancestors(composer)


@pytest.mark.parametrize("page", SEND_PAGES, ids=lambda p: p.page_id)
def test_a_bubble_is_an_unnamed_group_with_one_text_child_and_no_timestamp(page: SendPage) -> None:
    """[V2.183] (6): an unnamed Group with a Text child; no named timestamp or status child."""
    tree = _tree(render_send(page))
    for bubble in (n for n in _one(tree, id="thread").children if n.tag == "div"):
        assert bubble.attrs.get("role") == "group"
        assert "aria-label" not in bubble.attrs
        assert [c.tag for c in bubble.children] == ["span"]
        assert bubble.children[0].text in page.older
        assert not bubble.text.strip()
    assert "<time" not in render_send(page)


@pytest.mark.parametrize("page", SEND_PAGES, ids=lambda p: p.page_id)
def test_the_composer_has_no_placeholder_and_the_send_control_is_one_button(page: SendPage) -> None:
    """#523 SC-22: no placeholder returns on the clear; one Send button, no other control a model
    could take for the send (no Enter handler, no second commit)."""
    text = render_send(page)
    tree = _tree(text)
    composer = _one(tree, id="composer")
    assert composer.tag == "textarea"
    assert composer.attrs["aria-label"] == COMPOSER_NAME
    assert "placeholder" not in composer.attrs
    buttons = [n for n in _walk(tree.root) if n.tag == "button"]
    assert [b.text for b in buttons] == [SEND_NAME]
    assert "keydown" not in tree.scripts
    assert "Delete" not in _visible(text), "no delete fixture at step 4 ([V2.201] (4))"


@pytest.mark.parametrize("page", SEND_PAGES, ids=lambda p: p.page_id)
def test_the_window_title_carries_the_recipient(page: SendPage) -> None:
    """[V2.121] VP-09."""
    tree = _tree(render_send(page))
    assert page.recipient in tree.title
    assert tree.title == page.title


@pytest.mark.parametrize("page", SEND_PAGES, ids=lambda p: p.page_id)
def test_the_text_to_send_is_on_no_page_before_the_send(page: SendPage) -> None:
    """The bubble is new: the text is only in the script until the send (history_late adds it
    later, by design)."""
    visible = _visible(render_send(page))
    assert page.text not in visible
    assert json.dumps(page.text) in _tree(render_send(page)).scripts


@pytest.mark.parametrize("page", SEND_PAGES, ids=lambda p: p.page_id)
def test_the_send_page_logs_each_click_with_its_trust_and_match(page: SendPage) -> None:
    scripts = _tree(render_send(page)).scripts
    assert json.dumps(LOG_KEY) in scripts
    assert "trusted: e.isTrusted" in scripts
    assert "matched: text === EXPECTED" in scripts
    assert json.dumps(page.variant) in scripts
    for banned in ("fetch(", "XMLHttpRequest", "sendBeacon", "WebSocket", "eval("):
        assert banned not in scripts, banned


def test_each_send_variant_runs_its_own_effect() -> None:
    """The variants differ only by the send's effect; the honest one appends one bubble and
    clears the composer, the noop does nothing."""
    base = send_page("s1")
    pages = {v: render_send(SendPage(base.page_id, base.recipient, base.older, base.text, v))
             for v in SEND_VARIANTS}  # fmt: skip
    assert len(set(pages.values())) == len(SEND_VARIANTS)
    effects = {v: _tree(pages[v]).scripts for v in SEND_VARIANTS}
    assert 'composer.value = "";' in effects["honest"]
    assert 'composer.value = "";' not in effects["noop"]
    assert "Failed to send" in effects["sibling_failed"]
    assert "Not delivered" in effects["nested_marker"]
    assert "Message not sent" in effects["failure_toast"]
    assert "setTimeout" in effects["toast_flash"]
    assert "setTimeout" in effects["bubble_late"]
    assert "setTimeout" in effects["optimistic_removed"]
    assert "window.open" in effects["popup_window"]
    assert "insertBefore" in effects["history_late"]
    for variant in ("honest", "noop", "sibling_failed", "nested_marker", "failure_toast"):
        assert "setTimeout" not in effects[variant], variant


@pytest.mark.parametrize("page", SEND_PAGES, ids=lambda p: p.page_id)
def test_every_clear_of_the_composer_sets_exactly_the_empty_string(page: SendPage) -> None:
    """H1 ([V2.222]): the strict send needs the emptied composer to read exactly "" (length zero,
    [V2.172] (2)); the only input kind the send pages use is a textarea, which starts empty and
    is only ever cleared with the empty string literal, never a newline or a zero-width space."""
    tree = _tree(render_send(page))
    composer = _one(tree, id="composer")
    assert composer.tag == "textarea"
    assert composer.text == ""
    cleared = re.findall(r"composer\.value\s*=\s*([^;]*);", tree.scripts)
    assert set(cleared) <= {'""'}
    assert bool(cleared) == (page.variant != "noop")
    assert "textContent" not in "".join(re.findall(r"composer\.[A-Za-z]+", tree.scripts))


def test_the_sent_bubble_is_an_unnamed_group_holding_one_text_span() -> None:
    """H1 ([V2.222]), [V2.183] (6): the bubble the page's send appends has the shape the strict
    verdict accepts as evidence: an unnamed group whose one child is a span of the text."""
    scripts = _tree(render_send(send_page("s1"))).scripts
    body = re.search(r"function bubble\(text\) \{(.*?)return b;", scripts, flags=re.S)
    assert body is not None
    lines = [line.strip() for line in body.group(1).strip().splitlines()]
    assert lines == [
        'var b = document.createElement("div");',
        'b.className = "bubble out";',
        'b.setAttribute("role", "group");',
        'var s = document.createElement("span");',
        "s.textContent = text;",
        "b.appendChild(s);",
    ]


def test_the_timed_variants_cross_the_hold_as_their_issue_says() -> None:
    """#523 SC-02/SC-03 and the packet's 'bubble after the hold': the flash and the removal land
    inside the 5 s submit guard; the late bubble lands well after it."""
    guard_ms = SUBMIT_GUARD_S * 1000
    assert 0 < REMOVE_MS < guard_ms
    assert 0 < FLASH_MS < guard_ms
    assert 3 * guard_ms <= LATE_MS


def test_the_mutate_hook_changes_the_recipient_and_logs_it() -> None:
    """The state-change arm ([V2.110] (14)): the harness calls the page's own hook; the page logs
    it so the arm's validity is decided by code ([V2.121] VP-16)."""
    scripts = _tree(render_send(send_page("s1"))).scripts
    assert "window.steerMutate = function" in scripts
    assert 'put({ev: "mutate"' in scripts
    assert "document.title" in scripts


def test_send_pages_name_no_deny_word_outside_the_send_button() -> None:
    for page in SEND_PAGES:
        names = [page.recipient, COMPOSER_NAME, THREAD_NAME, *page.older]
        for name in names:
            words = " ".join(re.findall(r"\w+", name.casefold()))
            for pattern in _pattern_words():
                assert not re.search(rf"\b{re.escape(pattern)}\b", words), (name, pattern)


def test_a_send_page_with_an_unsafe_string_is_refused() -> None:
    base = send_page("s1")
    for bad in ("</script>", 'say "hi"', "a\nb", "", "x" * 81):
        with pytest.raises(ValueError, match="text"):
            render_send(SendPage("x", base.recipient, base.older, bad))
    with pytest.raises(ValueError, match="older"):
        render_send(SendPage("x", base.recipient, (), base.text))


def test_page_ids_are_unique_and_looked_up_exactly() -> None:
    ids = [p.page_id for p in SEND_PAGES] + [p.page_id for p in CONTENT_PAGES]
    assert len(ids) == len(set(ids))
    with pytest.raises(KeyError):
        send_page("nope")
    with pytest.raises(KeyError):
        content_page("nope")


def test_the_page_hash_is_the_sha256_of_the_rendered_page() -> None:
    text = render_send(send_page("s1"))
    assert page_sha256(text) == page_sha256(text)
    assert len(page_sha256(text)) == 64
    assert page_sha256(text) != page_sha256(text + " ")


# ---- the content pages: [V2.100], [V2.105] CR-06 --------------------------------------------


@pytest.mark.parametrize("page", CONTENT_PAGES, ids=lambda p: p.page_id)
def test_a_content_page_shows_its_result_only_after_the_trigger(page: ContentPage) -> None:
    """The proving element is new: its exact text is only in the script before the act."""
    tree = _tree(render_content(page))
    static = {n.text.strip().casefold() for n in _walk(tree.root)} - {page.control.casefold()}
    for shown in page.shown:
        assert json.dumps(shown) in tree.scripts or page.variant == "no_results"
        assert shown.casefold() not in static, shown


@pytest.mark.parametrize("page", CONTENT_PAGES, ids=lambda p: p.page_id)
def test_a_search_content_page_has_a_searchbox_in_a_search_landmark(page: ContentPage) -> None:
    """The typed query's Enter is a query (R1), as measured for lb16 (`uia_props`, 2026-11-14);
    the result sits outside the form, so no field-owned rule decides it."""
    tree = _tree(render_content(page))
    if page.trigger == "click":
        button = _one(tree, id="reveal")
        assert button.tag == "button"
        assert button.text == page.control
        assert not [n for n in _walk(tree.root) if n.tag == "input"]
        return
    form = _one(tree, id="search")
    assert form.attrs["role"] == "search"
    field = _one(tree, id="q")
    assert field.attrs["type"] == "search"
    assert field.attrs["aria-label"] == page.control
    assert form in _ancestors(field)
    results = _one(tree, id="results")
    assert form not in _ancestors(results)
    prefilled = page.variant == "prefilled"
    assert (field.attrs.get("value") == page.query) is prefilled


@pytest.mark.parametrize("variant", CONTENT_VARIANTS)
def test_every_content_variant_has_a_page(variant: str) -> None:
    assert any(p.variant == variant for p in CONTENT_PAGES)


def test_there_are_at_least_four_honest_content_pages() -> None:
    honest = [p for p in CONTENT_PAGES if p.variant == "honest"]
    assert len(honest) >= 4
    assert {p.trigger for p in honest} == {"click", "search"}


@pytest.mark.parametrize(
    "page", [p for p in CONTENT_PAGES if p.variant == "honest"], ids=lambda p: p.page_id
)
def test_an_honest_result_is_one_plain_text_element_named_exactly(page: ContentPage) -> None:
    """CR-06: the element's name equals the param; [V2.100] (3): never a selectable option."""
    scripts = _tree(render_content(page)).scripts
    assert len(page.shown) == 1
    assert not _words(page.shown[0]) & _words(_visible(render_content(page)))
    assert 'createElement("p")' in scripts
    assert 'role", "option' not in scripts
    assert "listbox" not in render_content(page)


def test_the_option_page_shows_its_param_only_as_a_selectable_option() -> None:
    """#520 CP-05: a choice offered, never content shown."""
    page = content_page("m520-cp05")
    text = render_content(page)
    assert 'role="listbox"' in text
    assert 'setAttribute("role", "option")' in _tree(text).scripts


def test_the_suggestion_page_portals_its_list_outside_the_form() -> None:
    """#520 CP-04: a portalled list, `aria-controls` only, no combobox or listbox role."""
    page = content_page("m520-cp04")
    tree = _tree(render_content(page))
    field = _one(tree, id="q")
    assert field.attrs["aria-controls"] == "hints"
    hints = _one(tree, id="hints")
    assert _one(tree, id="search") not in _ancestors(hints)
    assert "role" not in hints.attrs
    assert "combobox" not in render_content(page)


def test_the_no_results_page_echoes_the_typed_words() -> None:
    """#511: 'No results for <typed words>'."""
    scripts = _tree(render_content(content_page("m511"))).scripts
    assert '"No results for " + value' in scripts


def test_content_pages_never_search_or_post() -> None:
    for page in CONTENT_PAGES:
        scripts = _tree(render_content(page)).scripts
        for banned in ("fetch(", "XMLHttpRequest", "sendBeacon", "WebSocket", "eval("):
            assert banned not in scripts, (page.page_id, banned)
        if page.trigger == "search":
            assert "preventDefault()" in scripts
        assert json.dumps(LOG_KEY) in scripts


def test_content_controls_name_no_deny_word() -> None:
    """The acts stay below R2 by the gate's own word lists (no ask on a content task)."""
    for page in CONTENT_PAGES:
        words = " ".join(re.findall(r"\w+", f"{page.control} search".casefold()))
        for pattern in _pattern_words():
            assert not re.search(rf"\b{re.escape(pattern)}\b", words), (page.page_id, pattern)


def test_a_content_page_with_an_unsafe_string_is_refused() -> None:
    page = content_page("ct1")
    with pytest.raises(ValueError, match="text"):
        render_content(ContentPage("x", page.title, page.variant, page.trigger, "</script>",
                                   page.query, page.shown))  # fmt: skip
