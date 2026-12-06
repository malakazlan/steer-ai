"""#514, [V2.137]: the observe-only send-shape probe. `record_send` is pure and is run here on
stored snapshot pairs; the live `main` is covered by a contract test on its source (it sends no
input, takes no session mutex and installs no hook) and is never run here."""

from __future__ import annotations

import ast
import dataclasses
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from steerai.loop2 import send_shape
from steerai.loop2.send_shape import (
    VERDICT_NOT_BUILT,
    After,
    ControlMark,
    SendReads,
    equal_new,
    record_send,
    scope_fields_of,
    shadow_verdict,
)
from steerai.world.effects import Observed
from steerai.world.elements import Element
from steerai.world.landmarks import Landmark, LandmarkKind
from steerai.world.model import Snapshot

RuntimeId = tuple[int, ...]
CANARY = "cnry"
"""Every name, value, automation id, title and URL below holds it; none may reach a record."""
TEXT = "cnry-text hello there"
URL_TEXT = "https://cnry-link.test/x"

DOC, MAIN, THREAD, FOOTER, COMPOSER, SEND, NAV, CHATS, PREVIEW = range(1, 10)
ROW_A, ROW_B, PLACEHOLDER, TYPED = 20, 21, 22, 23


def rid(eid: int) -> RuntimeId:
    return (42, eid)


COMPOSER_RID = rid(COMPOSER)


def el(
    eid: int,
    role: str,
    name: str,
    parent: int | None,
    *,
    offscreen: bool = False,
    secure: bool = False,
    key: RuntimeId | None = None,
) -> Element:
    return Element(
        id=eid,
        depth=0 if parent is None else 1,
        role=role,
        name=name,
        box=(0, 10 * eid, 100, 10 * eid + 8),
        offscreen=offscreen,
        automation_id=f"{CANARY}-aid-{eid}",
        runtime_id=rid(eid) if key is None else key,
        parent_id=parent,
        secure=secure,
    )


def page(*, composer_parent: int = FOOTER, send_name: str = f"Send {CANARY}-5") -> list[Element]:
    return [
        el(DOC, "Document", f"{CANARY}-title", None),
        el(MAIN, "Group", "", DOC),
        el(THREAD, "List", f"{CANARY}-thread", MAIN),
        el(ROW_A, "ListItem", f"{CANARY}-row-a", THREAD),
        el(ROW_B, "ListItem", f"{CANARY}-row-b", THREAD, offscreen=True),
        el(FOOTER, "Group", "", MAIN),
        el(COMPOSER, "Edit", f"{CANARY}-composer", composer_parent),
        el(SEND, "Button", send_name, FOOTER),
        el(NAV, "Group", "", DOC),
        el(CHATS, "List", f"{CANARY}-chats", NAV),
        el(PREVIEW, "ListItem", f"{CANARY}-preview", CHATS),
    ]


def marks(elements: Sequence[Element]) -> dict[RuntimeId, Landmark | None]:
    """Nearest landmarks: under MAIN the main landmark, under NAV the navigation one."""
    by_id = {e.id: e for e in elements}
    kinds: dict[int, LandmarkKind] = {MAIN: "main", NAV: "navigation"}
    out: dict[RuntimeId, Landmark | None] = {}
    for e in elements:
        found: Landmark | None = None
        parent = e.parent_id
        while parent is not None:
            if parent in kinds:
                found = Landmark(kinds[parent], by_id[parent].runtime_id)
                break
            parent = by_id[parent].parent_id if parent in by_id else None
        out[e.runtime_id] = found
    return out


def observed(
    elements: Sequence[Element],
    *,
    windows: tuple[int, ...] | None = (16,),
    landmarks: Mapping[RuntimeId, Landmark | None] | None = None,
    read_marks: bool = True,
    focus: RuntimeId | None = COMPOSER_RID,
) -> Observed:
    snapshot = Snapshot(
        id=f"{CANARY}-snap",
        hwnd=0x10,
        process=f"{CANARY}-proc.exe",
        title=f"{CANARY}-window-title",
        taken_at=0.0,
        elements=list(elements),
        node_count=len(elements),
        stable=True,
    )
    lm = landmarks if landmarks is not None else (marks(elements) if read_marks else None)
    return Observed(
        snapshot=snapshot,
        url=f"https://{CANARY}-url.test/",
        document_url=f"https://{CANARY}-url.test/",
        windows=windows,
        focus=focus,
        landmarks=lm,
    )


def with_typed(elements: Sequence[Element]) -> list[Element]:
    return [*elements, el(TYPED, "Text", TEXT, COMPOSER)]


def with_placeholder(elements: Sequence[Element]) -> list[Element]:
    return [*elements, el(PLACEHOLDER, "Text", f"{CANARY}-placeholder", COMPOSER)]


def after(
    elements: Sequence[Element],
    at_ms: int = 600,
    *,
    filled: bool | None = False,
    composer: str | None = None,
    patterns: Mapping[RuntimeId, frozenset[str] | None] | None = None,
    windows: tuple[int, ...] | None = (16,),
    landmarks: Mapping[RuntimeId, Landmark | None] | None = None,
) -> After:
    """`filled` stands for the composer's text read after the send: blank, the sent text, or
    unread; `composer` gives that text itself."""
    read = {False: "", True: TEXT, None: None}[filled] if composer is None else composer
    return After(
        at_ms=at_ms,
        observed=observed(elements, windows=windows, landmarks=landmarks),
        composer_text=read,
        patterns=patterns or {},
    )


def reads(
    afters: Sequence[After],
    *,
    empty: Sequence[Element] | None = None,
    before: Sequence[Element] | None = None,
    text: str | None = TEXT,
    control: ControlMark | None = None,
    editable: bool | None = True,
) -> SendReads:
    base = page()
    return SendReads(
        app="a1",
        empty=observed(base if empty is None else empty),
        composer=rid(COMPOSER),
        before=observed(with_typed(base) if before is None else before),
        text=text,
        afters=tuple(afters),
        control=control,
        composer_editable=editable,
    )


def bubble_row(*children: Element, row: int = 30, key: RuntimeId | None = None) -> list[Element]:
    return [el(row, "ListItem", TEXT, THREAD, key=key), *children]


# ---- item 10: the shadow verdict seam -----------------------------------------------------------


def test_the_shadow_verdict_seam_says_it_is_not_built() -> None:
    assert shadow_verdict() == VERDICT_NOT_BUILT == "verdict_not_built"


def test_the_record_carries_the_shadow_verdict_token_and_never_acts_on_it() -> None:
    record = record_send(reads([after([*page(), *bubble_row()])]))
    assert record["verdict"] == "verdict_not_built"
    assert record["rules"] == send_shape.RULES


# ---- the canary: nothing page-derived as text reaches the record -------------------------------


def test_no_name_value_url_title_or_automation_id_reaches_the_record() -> None:
    base = page()
    nested = [
        *bubble_row(el(31, "Text", TEXT, 30), el(32, "Text", f"{CANARY}-status", 30)),
        el(PREVIEW, "ListItem", TEXT, CHATS),
        el(40, "Hyperlink", TEXT, THREAD),
    ]
    now = [e for e in base if e.id != PREVIEW] + nested
    control = ControlMark(
        observed=observed(with_typed(base)),
        control=rid(SEND),
        values={rid(COMPOSER): True},
    )
    record = record_send(
        reads(
            [after(now, 300, patterns={rid(30): frozenset({"invoke"})}), after(now, 900)],
            control=control,
        )
    )
    line = json.dumps(record)
    assert CANARY not in line
    assert "hello" not in line


# ---- items 1-9 on stored pairs -------------------------------------------------------------------


def test_the_delta_is_counted_by_role() -> None:
    now = [*page(), *bubble_row(el(31, "Text", TEXT, 30))]
    final = record_send(reads([after(now)]))["final"]
    assert final["delta"]["new"] == {"ListItem": 1, "Text": 1}
    assert final["delta"]["gone"] == {"Text": 1}  # the typed text left the composer


def test_a_nested_status_inside_the_bubble_is_a_named_other_descendant() -> None:
    """[V2.101]: a 'Nicht zugestellt' nested in the matching bubble."""
    now = [*page(), *bubble_row(el(31, "Text", TEXT, 30), el(32, "Text", f"{CANARY}-nz", 30))]
    final = record_send(reads([after(now)]))["final"]
    row = next(b for b in final["bubbles"] if b["role"] == "ListItem")
    assert row["equal_descendants"] == 1
    assert row["named_other_descendants"] == 1
    assert row["new_named_other_descendants"] == 1
    assert row["child_roles"] == {"Text": 2}
    assert final["other"]["new_named"] == {"Text": 1}


def test_a_sibling_failed_status_beside_a_new_bubble_is_in_the_same_delta() -> None:
    """#514: a new matching bubble and a separate sibling 'Failed to send'."""
    group = el(30, "Group", "", THREAD)
    bubble = el(31, "Text", TEXT, 30)
    failed = el(32, "Text", f"{CANARY}-failed to send", 30)
    final = record_send(reads([after([*page(), group, bubble, failed])]))["final"]
    assert [b["role"] for b in final["bubbles"]] == ["Text"]
    assert final["bubbles"][0]["siblings_named_new"] == 1
    assert final["bubbles"][0]["parent_role"] == "Group"
    assert final["other"]["new_named"] == {"Text": 1}
    assert final["other"]["new_unnamed"] == {"Group": 1}


def test_a_placeholder_returning_to_the_composer_reads_back_to_empty() -> None:
    empty = with_placeholder(page())
    now = [*with_placeholder(page()), *bubble_row()]
    final = record_send(reads([after(now, filled=False)], empty=empty))["final"]
    assert final["composer"]["state"] == "empty"
    assert final["composer"]["back_to_empty"] is True
    assert final["composer"]["changed_named_inside"] == 1
    assert final["composer"]["listed"] is True
    assert "Text" not in final["other"]["new_named"]  # the composer's own subtree is apart


def test_a_composer_that_kept_its_text_is_filled_and_not_back_to_empty() -> None:
    final = record_send(reads([after(with_typed(page()), filled=True)]))["final"]
    assert final["composer"]["state"] == "filled"
    assert final["composer"]["back_to_empty"] is False


def test_an_unread_composer_value_and_a_gone_composer_are_their_own_states() -> None:
    unread = record_send(reads([after(page(), filled=None)]))["final"]
    assert unread["composer"]["state"] == "unread"
    gone = [e for e in page() if e.id != COMPOSER]
    again = el(50, "Edit", f"{CANARY}-composer", FOOTER)
    remounted = [*gone, dataclasses.replace(again, automation_id=f"{CANARY}-aid-{COMPOSER}")]
    final = record_send(reads([after(remounted, filled=None)]))["final"]
    assert final["composer"]["state"] == "gone"
    assert final["composer"]["listed"] is False
    assert final["composer"]["remount_candidates"] == 1


def test_autoscroll_visibility_changes_are_counted() -> None:
    scrolled = [
        el(e.id, e.role, e.name, e.parent_id, offscreen=e.id == ROW_A)
        if e.id in {ROW_A, ROW_B}
        else e
        for e in page()
    ]
    final = record_send(reads([after([*scrolled, *bubble_row()])]))["final"]
    assert final["visibility"] == {"shown": 1, "hidden": 1, "named": 2}
    assert final["other"]["visibility_named"] == {"ListItem": 2}


def test_a_landmark_remount_is_counted_by_kind() -> None:
    new_main = (42, 99)
    remounted = [el(MAIN, "Group", "", DOC, key=new_main) if e.id == MAIN else e for e in page()]
    now = [*remounted, *bubble_row()]
    final = record_send(reads([after(now)]))["final"]
    assert final["landmarks"]["read"] is True
    assert final["landmarks"]["gone"] == {"main": 1}
    assert final["landmarks"]["new"] == {"main": 1}
    assert final["landmarks"]["remounted"] == {"main": 1}
    assert final["landmarks"]["composer_landmark"] == "gone"


def test_a_landmark_unread_at_the_empty_read_is_unread_never_kept() -> None:
    now = [*page(), *bubble_row()]
    unread = dataclasses.replace(reads([after(now)]), empty=observed(page(), read_marks=False))
    record = record_send(unread)
    assert record["composer"]["landmark"] == "unread"
    assert record["final"]["equal"]["landmark_unread"] == 1
    assert record["final"]["bubbles"][0]["landmark"] == "unread"
    assert record["final"]["landmarks"]["composer_landmark"] == "unread"


def test_a_bubble_outside_the_composers_landmark_with_no_map_entry_is_unread() -> None:
    """The ancestor chain decides first (the claims rule); outside it, with the map silent on
    the element, its landmark is unread, never other."""
    elsewhere = el(30, "ListItem", TEXT, CHATS)
    final = record_send(reads([after([*page(), elsewhere], landmarks={})]))["final"]
    assert final["bubbles"][0]["landmark"] == "unread"


def test_a_chat_list_preview_equal_to_the_text_is_in_another_landmark() -> None:
    now = [e for e in page() if e.id != PREVIEW]
    now += [el(PREVIEW, "ListItem", TEXT, CHATS), *bubble_row()]
    final = record_send(reads([after(now)]))["final"]
    assert final["equal"]["same_landmark"] == 1
    assert final["equal"]["other_landmark"] == 1
    assert final["equal"]["renamed"] == 1
    preview = next(b for b in final["bubbles"] if b["how"] == "renamed")
    assert preview["landmark"] == "other"


def test_a_url_bubble_that_is_a_hyperlink_is_marked_and_interactive() -> None:
    link = el(31, "Hyperlink", URL_TEXT, 30)
    now = [*page(), el(30, "ListItem", "", THREAD), link]
    patterns = {link.runtime_id: frozenset({"invoke", "value"})}
    record = record_send(reads([after(now, patterns=patterns)], text=URL_TEXT))
    final = record["final"]
    assert final["equal"]["hyperlinks"] == 1
    assert final["bubbles"][0]["hyperlink"] is True
    assert final["bubbles"][0]["interactive_role"] is True
    assert final["bubbles"][0]["patterns"] == ["invoke", "value"]
    assert record["text"] == {
        "read": "value",
        "read_at_empty": "unread",
        "empty_text": "unread",
        "words": 1,
        "url": True,
    }


def test_a_bubble_whose_patterns_were_not_read_is_unread() -> None:
    final = record_send(reads([after([*page(), *bubble_row()])]))["final"]
    assert final["bubbles"][0]["patterns"] == "unread"
    assert final["bubbles"][0]["interactive_role"] is True  # a ListItem
    assert final["bubbles"][0]["landmark"] == "same"


def test_the_timing_is_the_first_read_with_an_equal_named_new_element() -> None:
    now = [*page(), *bubble_row()]
    record = record_send(
        reads([after(with_typed(page()), 300, filled=True), after(now, 600), after(now, 9900)])
    )
    assert record["timing"]["first_equal_ms"] == 600
    assert record["timing"]["first_equal_in_landmark_ms"] == 600
    assert record["timing"]["first_composer_empty_ms"] == 600
    assert record["first_match"]["at_ms"] == 600
    assert record["final"]["at_ms"] == 9900
    assert record["reads"] == {"count": 3, "failed": 0, "last_ms": 9900}


def test_no_equal_named_element_in_ten_seconds_has_no_first_match() -> None:
    record = record_send(reads([after(page(), 9900)]))
    assert record["timing"]["first_equal_ms"] is None
    assert record["first_match"] is None


def test_a_new_window_since_the_before_is_a_window_fact() -> None:
    now = [*page(), *bubble_row()]
    final = record_send(reads([after(now, windows=(16, 17))]))["final"]
    assert final["window"]["windows_changed"] is True
    unread = record_send(reads([after(now, windows=None)]))["final"]
    assert unread["window"]["windows_unread"] is True


def test_a_failed_read_is_counted_and_skipped() -> None:
    failed = After(at_ms=300, observed=None, composer_text=None, error="read_failed:OSError")
    record = record_send(reads([failed, after([*page(), *bubble_row()], 600)]))
    assert record["reads"]["failed"] == 1
    assert record["final"]["at_ms"] == 600


def test_equal_new_lists_new_and_renamed_equal_named_elements() -> None:
    before = observed(with_typed(page())).snapshot
    now = [e for e in page() if e.id != PREVIEW]
    now += [el(PREVIEW, "ListItem", TEXT, CHATS), *bubble_row()]
    found = equal_new(before, observed(now).snapshot, TEXT)
    assert sorted(e.id for e in found) == [PREVIEW, 30]


# ---- item 11: the send control ---------------------------------------------------------------


def mark(elements: Sequence[Element], values: Mapping[RuntimeId, bool | None]) -> ControlMark:
    return ControlMark(observed=observed(elements), control=rid(SEND), values=values)


def test_an_enter_send_has_no_control_facts() -> None:
    record = record_send(reads([after([*page(), *bubble_row()])]))
    assert record["kind"] == "enter"
    assert record["control"] is None
    assert record["composer"]["role"] == "Edit"
    assert record["composer"]["editable_live"] is True


def test_a_send_control_in_a_narrow_container_with_a_send_word() -> None:
    record = record_send(reads([after(page())], control=mark(with_typed(page()), {})))
    control = record["control"]
    assert record["kind"] == "control"
    assert control["role"] == "Button"
    assert control["name_empty"] is False
    assert control["send_word"] is True
    assert control["money"] is False
    assert control["in_scope"] is True
    assert control["narrow"] is True
    assert control["fields"] == {"filled": 0, "empty": 0, "unread": 0, "secure": 0}


def test_a_send_control_with_no_send_word_and_an_empty_name() -> None:
    icon = page(send_name="")
    record = record_send(reads([after(icon)], control=mark(icon, {})))
    assert record["control"]["send_word"] is False
    assert record["control"]["name_empty"] is True
    worded = page(send_name=f"{CANARY}-arrow")
    other = record_send(reads([after(worded)], control=mark(worded, {})))
    assert other["control"]["send_word"] is False
    assert other["control"]["name_empty"] is False


def test_a_money_reading_on_the_control_is_recorded() -> None:
    paid = page(send_name="Send $5")
    record = record_send(reads([after(paid)], control=mark(paid, {})))
    assert record["control"]["money"] is True


def test_a_control_sharing_only_the_top_document_is_not_narrow() -> None:
    wide = [
        e if e.id != SEND else el(SEND, "Button", f"Send {CANARY}", DOC)
        for e in page(composer_parent=DOC)
    ]
    record = record_send(
        reads([after(wide)], control=mark(wide, {}), empty=wide, before=with_typed(wide))
    )
    assert record["control"]["narrow"] is False
    assert record["control"]["in_scope"] is True


def test_other_fields_in_the_controls_scope_are_counted_by_state() -> None:
    fields = [
        el(60, "Edit", f"{CANARY}-subject", FOOTER),
        el(61, "Edit", f"{CANARY}-cc", FOOTER),
        el(62, "Edit", f"{CANARY}-pin", FOOTER, secure=True),
        el(63, "ComboBox", f"{CANARY}-to", FOOTER),
        el(64, "Document", f"{CANARY}-rich", FOOTER),
    ]
    now = [*with_typed(page()), *fields]
    values = {rid(60): True, rid(61): False, rid(COMPOSER): True}
    record = record_send(reads([after(now)], control=mark(now, values)))
    assert record["control"]["fields"] == {"filled": 1, "empty": 1, "unread": 2, "secure": 1}
    listed = scope_fields_of(observed(now), rid(COMPOSER), rid(SEND))
    assert sorted(e.id for e in listed) == [60, 61, 62, 63, 64]


def test_a_control_not_in_its_read_is_a_token() -> None:
    lost = ControlMark(observed=observed(page()), control=(42, 777), values={})
    record = record_send(reads([after(page())], control=lost))
    assert record["control"] == {"error": "control_not_listed"}


def test_the_composer_role_and_live_editability_are_recorded() -> None:
    rich = [el(e.id, "Document", e.name, e.parent_id) if e.id == COMPOSER else e for e in page()]
    record = record_send(reads([after(rich)], empty=rich, before=rich, editable=None))
    assert record["composer"]["role"] == "Document"
    assert record["composer"]["editable_live"] == "unread"


# ---- tokens, never raises ---------------------------------------------------------------------


def test_an_exception_inside_a_section_becomes_a_token(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_args: Any, **_kwargs: Any) -> Any:  # Any: replaces a private helper
        raise RuntimeError(CANARY)

    monkeypatch.setattr(send_shape, "_pair", boom)
    monkeypatch.setattr(send_shape, "_control", boom)
    record = record_send(reads([after([*page(), *bubble_row()])], control=mark(page(), {})))
    assert record["final"] == {"error": "record_failed:RuntimeError"}
    assert record["control"] == {"error": "record_failed:RuntimeError"}
    assert CANARY not in json.dumps(record)


def test_an_unread_text_is_a_token() -> None:
    record = record_send(reads([after(page())], text=None))
    assert record["final"] == {"error": "text_unread"}


def test_a_composer_missing_from_the_before_is_a_token() -> None:
    gone = [e for e in page() if e.id != COMPOSER]
    record = record_send(reads([after(page())], before=gone))
    assert record["error"] == "composer_not_in_before"


# ---- the live main: its contract, read from its source -----------------------------------------

SOURCE = Path(send_shape.__file__).read_text(encoding="utf-8")
FORBIDDEN_CALLS = frozenset(
    {
        "SendInput",
        "keybd_event",
        "mouse_event",
        "PostMessageW",
        "PostMessageA",
        "SendMessageW",
        "SendMessageA",
        "SendMessageTimeoutW",
        "PostThreadMessageW",
        "SetWindowsHookExW",
        "SetWindowsHookExA",
        "SetWinEventHook",
        "CreateMutexW",
        "OpenMutexW",
        "acquire_session",
        "start_monitor",
        "start_helper_monitor",
        "inputs",
        "use_extra_info",
        "restore_extra_info",
        "bring_to_front",
        "show_window",
        "set_window_rect",
        "set_window_placement",
        "SetForegroundWindow",
        "SetCursorPos",
        # [V2.139] (3): every UIA action verb
        "Invoke",
        "SetValue",
        "SetFocus",
        "Select",
        "AddToSelection",
        "RemoveFromSelection",
        "Toggle",
        "Expand",
        "Collapse",
        "ScrollIntoView",
        "Scroll",
        "SetScrollPercent",
        "DoDefaultAction",
        "Move",
        "Resize",
        "SetWindowVisualState",
        "Close",
    }
)
SYSTEM_FUNCTIONS = frozenset(
    {
        "RegisterHotKey",
        "UnregisterHotKey",
        "PeekMessageW",
        "GetForegroundWindow",
        "GetCursorPos",
        "GetLastInputInfo",
        "GetTickCount",
    }
)
"""[V2.139] (3): the exact user32 and kernel32 functions the probe binds."""
UIA_READS = frozenset({"GetCurrentPattern", "QueryInterface", "GetText"})
"""The UIA reads the probe's own Text-pattern read makes ([V2.139] (5)): reads, never verbs;
`GetText` returns the range's plain text and changes nothing."""
FORBIDDEN_MODULES = (
    "steerai.action.physical",
    "steerai.action.keyboard",
    "steerai.action.executor",
    "steerai.action.semantic",
    "steerai.loop2.act_port",
    "steerai.loop2.actuate",
    "steerai.probes.win_input",
    "steerai.session",
)


def _called(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name):
                names.add(func.id)
            elif isinstance(func, ast.Attribute):
                names.add(func.attr)
    return names


def _imported(tree: ast.AST) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
            found.update(f"{node.module}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
    return found


def test_the_probe_never_sends_input_takes_no_mutex_and_installs_no_hook() -> None:
    tree = ast.parse(SOURCE)
    assert sorted(_called(tree) & FORBIDDEN_CALLS) == []
    imported = _imported(tree)
    assert sorted(m for m in imported if m.startswith(FORBIDDEN_MODULES)) == []
    for name in ("SetWindowsHookEx", "SetWinEventHook", "SendInput", "CreateMutex"):
        assert name not in SOURCE


def test_the_probes_hotkeys_are_registered_hotkeys() -> None:
    called = _called(ast.parse(SOURCE))
    assert {"RegisterHotKey", "UnregisterHotKey", "GetLastInputInfo"} <= called


def test_the_contract_test_sees_a_forbidden_call() -> None:
    sample = "import ctypes\nctypes.windll.user32.SendInput(1, None, 0)\n"
    assert _called(ast.parse(sample)) & FORBIDDEN_CALLS == {"SendInput"}


def test_main_refuses_an_out_dir_that_exists(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as refused:
        send_shape.main(["--app", "a1", "--out", str(tmp_path)])
    assert refused.value.code == 2


@pytest.mark.parametrize("label", ["", "has space", "x" * 33, "a/b", f"{CANARY}.test"])
def test_main_refuses_an_app_label_that_is_not_opaque(tmp_path: Path, label: str) -> None:
    with pytest.raises(SystemExit) as refused:
        send_shape.main(["--app", label, "--out", str(tmp_path / "new")])
    assert refused.value.code == 2
    assert not (tmp_path / "new").exists()


def _bound(tree: ast.AST) -> set[str]:
    """The functions read off the user32 / kernel32 handles (`u.X`, `k.X`, `self._u.X`)."""
    found: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Attribute):
            continue
        owner = node.value
        if (isinstance(owner, ast.Name) and owner.id in {"u", "k"}) or (
            isinstance(owner, ast.Attribute) and owner.attr in {"_u", "_k"}
        ):
            found.add(node.attr)
    return found


def test_the_probe_binds_exactly_the_allowed_system_functions() -> None:
    tree = ast.parse(SOURCE)
    assert _bound(tree) == SYSTEM_FUNCTIONS
    dlls = {
        node.args[0].value
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "WinDLL"
        and isinstance(node.args[0], ast.Constant)
    }
    assert dlls == {"user32", "kernel32"}
    assert "windll" not in SOURCE


def test_the_text_pattern_read_is_allowed_and_no_verb() -> None:
    assert not UIA_READS & FORBIDDEN_CALLS
    assert {"GetText", "GetCurrentPattern"} <= _called(ast.parse(SOURCE))


# ---- [V2.139] (1): the send moment ------------------------------------------------------------


def taken(tick: int, elements: Sequence[Element] | None) -> Any:  # Any: send_shape.Taken
    seen = None if elements is None else observed(elements)
    return send_shape.Taken(tick=tick, observed=seen, composer_text="", patterns={})


def window() -> Any:  # Any: send_shape.SendWindow
    before = observed(with_typed(page())).snapshot
    return send_shape.SendWindow(before=before, text=TEXT, hold_ms=10_000)


def test_reads_before_the_send_are_dropped_and_counted() -> None:
    clock = window()
    clock.input_at(1000)  # the hotkey's own keys
    clock.add(taken(1100, with_typed(page())))
    clock.input_at(1500)  # the send
    clock.add(taken(1600, [*page(), *bubble_row()]))
    clock.add(taken(1900, [*page(), *bubble_row()]))
    assert not clock.quiet(11_000)
    assert clock.quiet(11_500)
    assert [a.at_ms for a in clock.afters()] == [100, 400]
    assert (clock.inputs_after_arm, clock.dropped_reads) == (1, 1)
    assert clock.match_before_send_moment is False


def test_a_pointer_move_after_the_bubble_appeared_makes_the_send_moment_ambiguous() -> None:
    clock = window()
    clock.input_at(1000)
    clock.input_at(1500)
    clock.add(taken(1800, [*page(), *bubble_row()]))
    clock.input_at(3500)  # the pointer moved two seconds after the send
    clock.add(taken(3600, [*page(), *bubble_row()]))
    assert (clock.inputs_after_arm, clock.dropped_reads) == (2, 1)
    assert clock.match_before_send_moment is True
    sent = dataclasses.replace(
        reads(clock.afters()),
        inputs_after_arm=clock.inputs_after_arm,
        dropped_reads=clock.dropped_reads,
        match_before_send_moment=clock.match_before_send_moment,
    )
    record = record_send(sent)
    assert record["send_moment"] == {
        "state": "ambiguous",
        "inputs_after_arm": 2,
        "dropped_reads": 1,
        "match_before_send_moment": True,
    }


def test_a_clean_send_moment_is_clear() -> None:
    record = record_send(reads([after([*page(), *bubble_row()])]))
    assert record["send_moment"]["state"] == "clear"
    assert record["hold_ms"] == 10_000


def test_the_window_keeps_only_reads_within_the_hold() -> None:
    clock = send_shape.SendWindow(before=observed(page()).snapshot, text=TEXT, hold_ms=30_000)
    clock.input_at(0)
    clock.add(taken(29_900, page()))
    clock.add(taken(30_200, page()))
    assert clock.quiet(30_000)
    assert [a.at_ms for a in clock.afters()] == [29_900]


# ---- [V2.139] (2): new named elements beside the bubble, by ancestor -------------------------


def nested_row(*extra: Element) -> list[Element]:
    """row Group (30) > cell Group (31) > bubble Text (32)."""
    return [
        el(30, "Group", "", THREAD),
        el(31, "Group", "", 30),
        el(32, "Text", TEXT, 31),
        *extra,
    ]


def test_a_status_at_the_grandparent_level_is_counted_outside_the_bubble() -> None:
    status = el(33, "Text", f"{CANARY}-failed to send", 30)
    final = record_send(reads([after([*page(), *nested_row(status)])]))["final"]
    bubble = final["bubbles"][0]
    assert [a["level"] for a in bubble["ancestors"]] == [1, 2, 3]
    assert [a["role"] for a in bubble["ancestors"]] == ["Group", "Group", "List"]
    assert [a["new_named_outside"] for a in bubble["ancestors"]] == [{}, {"Text": 1}, {"Text": 1}]
    assert bubble["ancestors_stop"] == "depth"


def test_a_status_shown_only_in_the_final_read_is_in_final_not_first_match() -> None:
    status = el(33, "Text", f"{CANARY}-failed to send", 30)
    record = record_send(
        reads([after([*page(), *nested_row()], 600), after([*page(), *nested_row(status)], 4000)])
    )
    first = record["first_match"]["bubbles"][0]["ancestors"]
    final = record["final"]["bubbles"][0]["ancestors"]
    assert first[1]["new_named_outside"] == {}
    assert final[1]["new_named_outside"] == {"Text": 1}


def test_the_ancestor_walk_stops_at_the_landmark() -> None:
    bubble = el(30, "Text", TEXT, THREAD)
    final = record_send(reads([after([*page(), bubble])]))["final"]
    walked = final["bubbles"][0]
    assert [a["role"] for a in walked["ancestors"]] == ["List"]
    assert walked["ancestors_stop"] == "landmark"


# ---- [V2.139] (4): the probe's field walk is the runner's ------------------------------------


def _runner_counts(observed_: Observed, field: Element) -> bool:
    """The runner's own walk (`_Run._other_text_in_scope`), every value read empty: True when
    it reaches `field` (an empty Edit or ComboBox is read; a Document or secure one refuses)."""
    from steerai.loop2.runner import _Run  # noqa: PLC0415 - this test only
    from steerai.world.effects import ValueFact  # noqa: PLC0415

    asked: list[Element] = []

    def read(held: Element, _seen: Observed) -> ValueFact:
        asked.append(held)
        return ValueFact(filled=False, digest="empty")

    fake = cast(Any, SimpleNamespace(_read_value=read))
    target = next(e for e in observed_.snapshot.elements if e.id == SEND)
    hit = _Run._other_text_in_scope(fake, target, COMPOSER_RID, observed_)
    return hit or field in asked


ITEM_11_FIELDS = (
    el(60, "Edit", f"{CANARY}-subject", FOOTER),
    el(62, "Edit", f"{CANARY}-pin", FOOTER, secure=True),
    el(63, "ComboBox", f"{CANARY}-to", FOOTER),
    el(64, "Document", f"{CANARY}-rich", FOOTER),
    el(65, "Edit", f"{CANARY}-search", CHATS),
    el(66, "Edit", f"{CANARY}-address", None),
    el(67, "Edit", f"{CANARY}-thread-field", THREAD),
)


@pytest.mark.parametrize("field", ITEM_11_FIELDS, ids=lambda f: f"field{f.id}")
@pytest.mark.parametrize("wide", [False, True], ids=["narrow", "wide"])
def test_scope_fields_of_is_the_runners_other_field_walk(field: Element, wide: bool) -> None:
    base = page(composer_parent=DOC) if wide else page()
    now = observed([*with_typed(base), field])
    probe = field in scope_fields_of(now, COMPOSER_RID, rid(SEND))
    assert probe == _runner_counts(now, field)


# ---- [V2.139] (5): the composer's text read ----------------------------------------------------


def test_a_text_pattern_read_is_recorded_and_its_text_never_reaches_the_record() -> None:
    sent = dataclasses.replace(
        reads([after([*page(), *bubble_row()])], text=f"{CANARY}-rich hello"),
        text_read="text_pattern",
    )
    record = record_send(sent)
    assert record["text"]["read"] == "text_pattern"
    assert CANARY not in json.dumps(record)


def test_a_composer_read_by_neither_is_text_unread() -> None:
    sent = dataclasses.replace(reads([after(page())], text=None), text_read="unread")
    record = record_send(sent)
    assert record["text"] == {
        "error": "text_unread",
        "read": "unread",
        "read_at_empty": "unread",
        "empty_text": "unread",
    }


def test_composer_text_prefers_the_value_then_the_text_pattern() -> None:
    pick = send_shape.composer_text
    assert pick("hi", "there") == ("hi", "value")
    assert pick(None, "there") == ("there", "text_pattern")
    assert pick("  ", "there") == ("there", "text_pattern")
    assert pick(None, None) == (None, "unread")
    assert pick(None, "  ") == (None, "unread")


# ---- [V2.139] (6): the hold --------------------------------------------------------------------


@pytest.mark.parametrize("hold", ["0", "31", "x"])
def test_main_refuses_a_hold_outside_1_to_30_s(tmp_path: Path, hold: str) -> None:
    with pytest.raises(SystemExit) as refused:
        send_shape.main(["--app", "a1", "--out", str(tmp_path / "new"), "--hold-s", hold])
    assert refused.value.code == 2
    assert not (tmp_path / "new").exists()


# ---- [V2.140]: the composer against its own empty state -----------------------------------------

PLACEHOLDER_TEXT = f"{CANARY}-Write a message"


def placeheld(afters: Sequence[After], **kwargs: Any) -> SendReads:  # Any: reads()'s keywords
    return dataclasses.replace(
        reads(afters, **kwargs), empty_text=PLACEHOLDER_TEXT, empty_text_read="text_pattern"
    )


def test_a_placeholder_returning_after_the_send_reads_empty_and_back_to_empty() -> None:
    now = [*with_typed(page()), *bubble_row()]
    back = after(now, composer=f"  {PLACEHOLDER_TEXT.upper()} ")
    record = record_send(placeheld([back]))
    assert record["final"]["composer"]["state"] == "empty"
    assert record["final"]["composer"]["back_to_empty"] is True
    assert record["timing"]["first_composer_empty_ms"] == 600
    assert record["text"]["empty_text"] == "nonblank"
    assert record["text"]["read_at_empty"] == "text_pattern"
    assert record["text"]["read"] == "value"
    line = json.dumps(record)
    assert CANARY not in line
    assert "write a message" not in line.casefold()


def test_the_sent_text_still_in_the_composer_reads_filled() -> None:
    record = record_send(placeheld([after(with_typed(page()), composer=TEXT)]))
    assert record["final"]["composer"]["state"] == "filled"
    assert record["final"]["composer"]["back_to_empty"] is False


def test_some_other_composer_text_reads_other() -> None:
    record = record_send(placeheld([after(with_typed(page()), composer=f"{CANARY}-draft")]))
    assert record["final"]["composer"]["state"] == "other"
    assert record["final"]["composer"]["back_to_empty"] is False
    assert record["timing"]["first_composer_empty_ms"] is None


def test_a_blank_composer_reads_empty_whatever_the_empty_state_was() -> None:
    record = record_send(placeheld([after(page(), composer=" ")]))
    assert record["final"]["composer"]["state"] == "empty"


def test_composer_read_keeps_a_blank_value_and_prefers_text() -> None:
    read = send_shape.composer_read
    assert read("hi", "there") == ("hi", "value")
    assert read("", "Write a message") == ("Write a message", "text_pattern")
    assert read("", None) == ("", "value")
    assert read(None, " ") == (" ", "text_pattern")
    assert read(None, None) == (None, "unread")
