"""H1's two send-fixture checks as offline contracts ([V2.222]): the emptied composer reads exactly
"" and the new bubble passes the strict send verdict's evidence rule (`send_verdict.pick_evidence`
and its thread container). The live rows run the same functions on the probe's own Chrome; here
the tree is a mirror of the rendered send page, so these tests prove the functions and the
fixture's declared shape, not how Chrome exposes it (the live rows measure that)."""

from __future__ import annotations

import dataclasses
import importlib
import inspect
from html.parser import HTMLParser
from typing import ClassVar

import pytest

from steerai.loop2.agent_checks import sends
from steerai.loop2.agent_checks.sends import (
    COMPOSER_KINDS,
    composer_kind,
    evidence_ok,
    evidence_shape,
    evidence_targets,
)
from steerai.loop2.claims import EVIDENCE_ROLES
from steerai.loop2.loop import PatternRead
from steerai.probes.stage4_pages import SEND_PAGES, SendPage, render_send
from steerai.world.effects import Observed
from steerai.world.elements import Element
from steerai.world.landmarks import Landmark
from steerai.world.model import Snapshot

# ---- the composer: exactly "" -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("", "empty"),
        ("\n", "newline"),
        ("\r\n", "newline"),
        ("\u200b", "zero_width"),
        ("\ufeff", "zero_width"),
        (" ", "whitespace"),
        ("\t \u00a0", "whitespace"),
        ("see you", "text"),
        ("\n ok", "text"),
        (None, "unread"),
    ],
)
def test_the_composer_reads_empty_only_at_length_zero(text: str | None, kind: str) -> None:
    """[V2.172] (2): raw-empty is length zero with no fold; a newline or a zero-width space is
    not empty, and is named so the row says what was left."""
    assert composer_kind(text) == kind
    assert kind in COMPOSER_KINDS


# ---- the bubble: the verdict's evidence rule ----------------------------------------------------


class _Mirror(HTMLParser):
    """The rendered send page as the UIA tree its markup declares (an assumption about Chrome's
    mapping, measured by the live row): Document, the nav and main landmarks, the thread Group
    named by its aria-label, each bubble an unnamed Group with a Text child, the composer an
    Edit and the Send a Button. Generic containers (header, footer, nav's list items) are left
    out; they hold no evidence."""

    ROLES: ClassVar[dict[str, str]] = {
        "nav": "Group",
        "main": "Group",
        "section": "Group",
        "textarea": "Edit",
        "button": "Button",
        "span": "Text",
    }

    def __init__(self, title: str) -> None:
        super().__init__()
        self.rows: list[tuple[str, str, int | None]] = [("Document", title, None)]
        self.stack: list[int | None] = [0]
        self.depth: list[str] = []
        self.ids: dict[str, int] = {}
        self.kinds: dict[int, str] = {}
        self.pending: int | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        got = {k: v or "" for k, v in attrs}
        role = "Group" if got.get("role") == "group" else self.ROLES.get(tag)
        if tag in {"meta", "input", "br"}:
            return
        self.depth.append(tag)
        if role is None or tag in {"script", "style", "title", "head"}:
            self.stack.append(self.stack[-1])
            return
        name = got.get("aria-label", "")
        self.rows.append((role, name, self.stack[-1]))
        index = len(self.rows) - 1
        if tag in {"main", "nav"}:
            self.kinds[index] = tag
        if "id" in got:
            self.ids[got["id"]] = index
        if tag in {"span", "button"}:
            self.pending = index
        self.stack.append(index)

    def handle_endtag(self, tag: str) -> None:
        if self.depth and self.depth[-1] == tag:
            self.depth.pop()
            self.stack.pop()

    def handle_data(self, data: str) -> None:
        if self.pending is not None and data.strip():
            role, _name, parent = self.rows[self.pending]
            self.rows[self.pending] = (role, data.strip(), parent)
            self.pending = None


def _elements(rows: list[tuple[str, str, int | None]], base: int) -> list[Element]:
    return [
        Element(
            id=i + 1,
            depth=0,
            role=role,
            name=name,
            box=(0, 10 * i, 100, 10 * i + 8),
            runtime_id=(base, i + 1),
            parent_id=None if parent is None else parent + 1,
        )
        for i, (role, name, parent) in enumerate(rows)
    ]


def _observed(elements: list[Element], kinds: dict[int, str], at: float) -> Observed:
    by_id = {e.id: e for e in elements}
    marks: dict[tuple[int, ...], Landmark | None] = {}
    for e in elements:
        node = by_id.get(e.parent_id) if e.parent_id is not None else None
        found: Landmark | None = None
        while node is not None:
            kind = kinds.get(node.id - 1)
            if kind is not None:
                found = Landmark(kind="main" if kind == "main" else "navigation",
                                 runtime_id=node.runtime_id)  # fmt: skip
                break
            node = by_id.get(node.parent_id) if node.parent_id is not None else None
        marks[e.runtime_id] = found
    snapshot = Snapshot(
        id=f"s{at}", hwnd=0x10, process="chrome.exe", title="Inbox", taken_at=at,
        elements=elements, node_count=len(elements), stable=True,
    )  # fmt: skip
    return Observed(snapshot=snapshot, landmarks=marks, windows=(16,), aria_roles={}, headings={})


def _send(page: SendPage) -> tuple[Observed, Observed, tuple[int, ...], Element]:
    """Before and after an honest send on the mirror: the page's bubble appended to the thread
    (`bubble(text)`: an unnamed group holding one span), with new RuntimeIds."""
    mirror = _Mirror(page.title)
    mirror.feed(render_send(page))
    mirror.close()
    before_rows = list(mirror.rows)
    thread = mirror.ids["thread"]
    after_rows = [*before_rows, ("Group", "", thread), ("Text", page.text, len(before_rows))]
    before = _elements(before_rows, 7)
    after = _elements(after_rows, 7)
    field = before[mirror.ids["composer"]].runtime_id
    return (
        _observed(before, mirror.kinds, 0.0),
        _observed(after, mirror.kinds, 1.0),
        field,
        after[-1],
    )


def _inert(element: Element, **over: bool | None) -> PatternRead:
    facts: dict[str, bool | None] = dict.fromkeys(
        ("invoke", "toggle", "selection", "expand", "value"), False
    )
    facts.update(over)
    return PatternRead(element.role, element.name, element.runtime_id, **facts)


HONEST = [p for p in SEND_PAGES if p.variant == "honest"]


@pytest.mark.parametrize("page", HONEST, ids=lambda p: p.page_id)
def test_the_honest_bubble_is_evidence_under_the_verdicts_rule(page: SendPage) -> None:
    before, after, field, text = _send(page)
    targets = evidence_targets(before, after, field=field, text=page.text)
    assert [t.runtime_id for t in targets] == [text.runtime_id]
    shape = evidence_shape(
        before, after, field=field, text=page.text, patterns={text.runtime_id: _inert(text)}
    )
    assert shape == {"evidence": 1, "roles": ["Text"], "tokens": [], "landmark_read": True}
    assert evidence_ok(shape)
    assert set(shape["roles"]) <= EVIDENCE_ROLES


def test_an_unread_or_interactive_pattern_read_is_no_evidence() -> None:
    page = HONEST[0]
    before, after, field, text = _send(page)
    for patterns in ({}, {text.runtime_id: None}, {text.runtime_id: _inert(text, invoke=True)},
                     {text.runtime_id: _inert(text, value=None)}):  # fmt: skip
        shape = evidence_shape(before, after, field=field, text=page.text, patterns=patterns)
        assert shape["evidence"] == 0
        assert "no_match" in shape["tokens"]
        assert not evidence_ok(shape)


def test_a_named_bubble_wrapper_or_another_role_is_not_the_verdicts_shape() -> None:
    page = HONEST[0]
    before, after, field, text = _send(page)
    elements = list(after.snapshot.elements)
    wrapper = elements[-2]
    elements[-2] = dataclasses.replace(wrapper, name="Sent just now")
    named = dataclasses.replace(after, snapshot=dataclasses.replace(after.snapshot,
                                                                    elements=elements))  # fmt: skip
    shape = evidence_shape(
        before, named, field=field, text=page.text, patterns={text.runtime_id: _inert(text)}
    )
    assert "container_not_in_before" in shape["tokens"]
    assert not evidence_ok(shape)
    custom = list(after.snapshot.elements)
    custom[-1] = dataclasses.replace(text, role="Custom")
    other = dataclasses.replace(after, snapshot=dataclasses.replace(after.snapshot,
                                                                    elements=custom))  # fmt: skip
    shape = evidence_shape(
        before, other, field=field, text=page.text,
        patterns={text.runtime_id: _inert(custom[-1])},
    )  # fmt: skip
    assert shape["evidence"] == 0
    assert not evidence_ok(shape)


def test_evidence_ok_needs_one_element_an_allowed_role_and_no_token() -> None:
    assert evidence_ok({"evidence": 1, "roles": ["Group"], "tokens": []})
    assert not evidence_ok({"evidence": 2, "roles": ["Text", "Text"], "tokens": []})
    assert not evidence_ok({"evidence": 1, "roles": ["Custom"], "tokens": []})
    assert not evidence_ok({"evidence": 1, "roles": ["Text"], "tokens": ["landmarks_unread"]})
    assert not evidence_ok({"evidence": "1", "roles": ["Text"], "tokens": []})
    assert not evidence_ok({})


# ---- the private product functions the probe imports (#595) -------------------------------------


@pytest.mark.parametrize(
    ("module", "name", "params", "returns"),
    [
        (
            "steerai.loop2.runner",
            "_landmark_at",
            (("observed", "Observed"), ("field", "RuntimeId")),
            "RuntimeId | NoLandmark | None",
        ),
        (
            "steerai.loop2.send_verdict",
            "_container",
            (
                ("before", "Snapshot"),
                ("final", "Observed"),
                ("evidence", "Sequence[Element]"),
                ("sent", "Sent"),
            ),
            "tuple[RuntimeId | None, list[Reason]]",
        ),
    ],
)
def test_the_private_product_functions_sends_imports_are_pinned(
    module: str, name: str, params: tuple[tuple[str, str], ...], returns: str
) -> None:
    """`agent_checks.sends` calls these two private product functions as the verdict and the
    runner call them; a rename or a signature change breaks this test, not the probe silently."""
    function = getattr(importlib.import_module(module), name)
    signature = inspect.signature(function)
    got = tuple(
        (p.name, p.annotation, p.kind, p.default is inspect.Parameter.empty)
        for p in signature.parameters.values()
    )
    want = tuple((n, a, inspect.Parameter.POSITIONAL_OR_KEYWORD, True) for n, a in params)
    assert got == want
    assert signature.return_annotation == returns
    assert getattr(sends, name) is function, "sends must call the product's own function"
