"""The affordance store (step-5 design 3.4, 3.5 as amended by section 12, [V2.213]; PR 5.3)."""

from __future__ import annotations

import ast
import dataclasses
import hashlib
import hmac
import inspect
import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from steerai.action.dispositions import Delivery
from steerai.loop2 import affordances
from steerai.loop2.act_types import AimToken, Intent, Rung, RungOutcome, RungRecord
from steerai.loop2.affordances import (
    ENTRY_ENTROPY,
    SECRET_ENTROPY,
    AffordanceKey,
    AffordanceParams,
    Store,
    teaches,
)
from steerai.orchestrator.contracts import Risk
from steerai.world.effects import EffectClass, Observed, Token, Unread
from steerai.world.elements import Element
from steerai.world.model import Snapshot

SOURCE = Path(affordances.__file__).read_text(encoding="utf-8")
DAY = 86_400.0
PARAMS = AffordanceParams(ttl_days=30, max_entries=50)
BUTTON_RID = (42, 3)


class Codec:
    """A fake DPAPI: reversible, tagged by entropy, counts its calls."""

    def __init__(self) -> None:
        self.unprotect_calls = 0

    def protect(self, data: bytes, *, entropy: bytes | None = None) -> bytes:
        return (entropy or b"") + b"|" + bytes(b ^ 0x5A for b in data)

    def unprotect(self, blob: bytes, *, entropy: bytes | None = None) -> bytes:
        self.unprotect_calls += 1
        tag, _, body = blob.partition(b"|")
        if tag != (entropy or b""):
            raise OSError("CryptUnprotectData failed: wrong entropy")
        return bytes(b ^ 0x5A for b in body)


class Clock:
    def __init__(self, day: int = 100) -> None:
        self.now = day * DAY + 5.0

    def __call__(self) -> float:
        return self.now

    def advance(self, days: int) -> None:
        self.now += days * DAY


def _store(root: Path, codec: Codec | None = None, clock: Clock | None = None, **kw: Any) -> Store:
    codec = codec or Codec()
    return Store(
        root=root,
        protect=codec.protect,
        unprotect=codec.unprotect,
        clock=clock or Clock(),
        params=kw.get("params", PARAMS),
    )


def _key(intent: Intent = "activate", where: str = "app.example", **kw: Any) -> AffordanceKey:
    base: dict[str, Any] = {
        "kind": "host",
        "where": where,
        "role": "Button",
        "aria": "-",
        "caps": ("invoke",),
        "intent": intent,
    }
    base.update(kw)
    return AffordanceKey(**base)


def _rec(
    rung: Rung,
    outcome: RungOutcome,
    *,
    risk: Risk = "R1",
    read_back: bool | None = None,
    classes: frozenset[EffectClass] = frozenset(),
    tokens: frozenset[Token] = frozenset(),
    unread: frozenset[Unread] = frozenset(),
    aim: AimToken | None = None,
) -> RungRecord:
    sent = outcome in {"verified", "read_false", "read_unread", "no_effect", "effect", "uncertain"}
    return RungRecord(
        rung=rung,
        risk=risk,
        delivery=Delivery.DELIVERED_UNVERIFIED if sent else None,
        read_back=read_back,
        classes=classes,
        tokens=tokens,
        unread=unread,
        aim=aim,
        outcome=outcome,
    )


def _ok(rung: Rung = "CLK", **kw: Any) -> RungRecord:
    kw.setdefault("classes", frozenset({"content_changed"}))
    return _rec(rung, "verified", **kw)


def _miss(rung: Rung = "INV", **kw: Any) -> RungRecord:
    kw.setdefault("classes", frozenset({"none"}))
    return _rec(rung, "no_effect", **kw)


def _entries(root: Path) -> list[Path]:
    return sorted(root.glob("*.aff"))


# ---- what teaches ([V2.213] 2) ------------------------------------------------------------------


def test_affordance_written_only_after_verified_effect(tmp_path: Path) -> None:
    store = _store(tmp_path)
    for outcome in (
        "already",
        "read_unread",
        "effect",
        "uncertain",
        "not_sent",
        "aim_refused",
        "rating_refused",
        "stopped",
    ):
        store.learn(
            _key(), [_rec("INV", outcome, classes=frozenset({"content_changed"}))], risk="R1"
        )
        assert _entries(tmp_path) == [], outcome
    store.learn(_key(), [_ok()], risk="R1")
    assert len(_entries(tmp_path)) == 1
    entry = store.lookup(_key(), risk="R1")
    assert entry is not None
    assert entry.methods["CLK"].ok == 1
    assert entry.state == "probation"
    assert entry.version == affordances.FORMAT_VERSION


@pytest.mark.parametrize(
    "strong", ["revealed", "content_changed", "navigated", "url_changed_in_place"]
)
def test_activate_teaches_on_each_strong_class(strong: EffectClass) -> None:
    assert teaches(_ok(classes=frozenset({strong})), "activate")


def test_own_state_focus_and_frame_changes_never_teach() -> None:
    weak: list[frozenset[EffectClass]] = [
        frozenset({"own_state"}),
        frozenset({"focus"}),
        frozenset({"own_value"}),
        frozenset({"dialog_opened"}),
        frozenset({"none"}),
        frozenset(),
    ]
    for classes in weak:
        assert not teaches(_ok(classes=classes), "activate"), classes
    strong = frozenset({"content_changed"})
    assert not teaches(_ok(classes=strong, tokens=frozenset({"frame_changed"})), "activate")
    assert not teaches(_ok(classes=strong, tokens=frozenset({"windows_changed"})), "activate")
    assert not teaches(_ok(classes=strong | {"unknown"}), "activate")
    assert not teaches(_ok(classes=strong, unread=frozenset({"url"})), "activate")
    # a read-back intent: the read-back teaches, never a frame or window change or an unread fact
    toggled = {"read_back": True, "classes": frozenset({"own_state"})}
    assert teaches(_ok("TOG", **toggled), "set_toggle")
    assert not teaches(_ok("TOG", tokens=frozenset({"frame_changed"}), **toggled), "set_toggle")
    assert not teaches(_ok("TOG", tokens=frozenset({"windows_changed"}), **toggled), "set_toggle")
    assert not teaches(_ok("TOG", unread=frozenset({"caps"}), **toggled), "set_toggle")
    assert not teaches(
        _ok("TOG", read_back=True, classes=frozenset({"own_state", "unknown"})), "set_toggle"
    )


@pytest.mark.parametrize("intent", ["set_toggle", "select_item", "expand", "focus"])
def test_read_back_intent_teaches_only_on_a_read_true_read_back(intent: Intent) -> None:
    assert teaches(_ok("CLK", read_back=True, classes=frozenset({"focus"})), intent)
    assert not teaches(_ok("CLK", read_back=None, classes=frozenset({"revealed"})), intent)
    assert not teaches(_ok("CLK", read_back=False, classes=frozenset({"revealed"})), intent)


def test_a_record_rated_above_r1_never_teaches_or_misses(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.learn(_key(), [_ok(risk="R2")], risk="R1")
    assert _entries(tmp_path) == []
    store.learn(_key(), [_ok()], risk="R1")
    store.learn(_key(), [_miss("CLK", risk="R2"), _ok("INV", risk="R3")], risk="R1")
    entry = store.lookup(_key(), risk="R1")
    assert entry is not None
    assert dict(entry.methods) == {"CLK": entry.methods["CLK"]}
    assert entry.methods["CLK"].miss == 0


# ---- misses and state ([V2.213] 1, 3) -----------------------------------------------------------


def test_affordance_miss_never_creates_and_two_misses_evict(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.learn(_key(), [_miss("INV"), _rec("CLK", "read_false", read_back=False)], risk="R1")
    assert _entries(tmp_path) == [], "a miss never creates an entry"
    store.learn(_key(), [_ok("CLK")], risk="R1")
    store.learn(_key(), [_miss("CLK")], risk="R1")
    entry = store.lookup(_key(), risk="R1")
    assert entry is not None
    assert entry.methods["CLK"].consecutive_miss == 1
    store.learn(_key(), [_miss("CLK")], risk="R1")
    assert store.lookup(_key(), risk="R1") is None
    assert _entries(tmp_path) == [], "evicted means deleted"


def test_only_a_sent_no_effect_or_read_false_is_a_miss(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.learn(_key(), [_ok("CLK", aim="label")], risk="R1")
    for outcome in ("aim_refused", "rating_refused", "not_sent", "stopped", "already", "effect"):
        store.learn(_key(), [_rec("CLK", outcome, aim="scan")], risk="R1")
    entry = store.lookup(_key(), risk="R1")
    assert entry is not None
    assert entry.methods["CLK"].miss == 0
    assert set(entry.aims) == {"label"}
    store.learn(_key(), [_rec("CLK", "read_false", read_back=False, aim="scan")], risk="R1")
    entry = store.lookup(_key(), risk="R1")
    assert entry is not None
    assert entry.methods["CLK"].miss == 1
    assert entry.aims["scan"].miss == 1


def test_verified_creates_entry_first_then_the_actions_misses_count(tmp_path: Path) -> None:
    """The worked example (design 3.5): INV no_effect, CLK verified -> CLK ok, INV miss."""
    store = _store(tmp_path)
    store.learn(_key(), [_miss("INV"), _ok("CLK", aim="scan")], risk="R1")
    entry = store.lookup(_key(), risk="R1")
    assert entry is not None
    assert (entry.methods["INV"].ok, entry.methods["INV"].miss) == (0, 1)
    assert (entry.methods["CLK"].ok, entry.methods["CLK"].miss) == (1, 0)
    assert entry.aims["scan"].ok == 1
    assert entry.evidence == ("content_changed",)


def test_other_rung_misses_never_change_the_state(tmp_path: Path) -> None:
    store = _store(tmp_path)
    for _ in range(3):
        store.learn(_key(), [_miss("INV"), _ok("CLK")], risk="R1")
    entry = store.lookup(_key(), risk="R1")
    assert entry is not None
    assert entry.methods["INV"].consecutive_miss == 3
    assert entry.state == "trusted"


def test_trusted_needs_top_ok_three_and_no_consecutive_miss(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.learn(_key(), [_ok("CLK")], risk="R1")
    store.learn(_key(), [_ok("CLK")], risk="R1")
    entry = store.lookup(_key(), risk="R1")
    assert entry is not None
    assert entry.state == "probation"
    store.learn(_key(), [_ok("CLK")], risk="R1")
    entry = store.lookup(_key(), risk="R1")
    assert entry is not None
    assert entry.state == "trusted"


def test_top_rung_miss_sent_first_by_memory_demotes_then_second_evicts(tmp_path: Path) -> None:
    store = _store(tmp_path)
    for _ in range(4):
        store.learn(_key(), [_miss("INV"), _ok("CLK")], risk="R1")
    assert store.order(_key(), ("INV", "CLK", "ENT"), risk="R1") == ("CLK", "INV", "ENT")
    store.learn(_key(), [_miss("CLK"), _ok("INV")], risk="R1")
    entry = store.lookup(_key(), risk="R1")
    assert entry is not None
    assert entry.state == "probation", "demoted"
    assert store.order(_key(), ("INV", "CLK", "ENT"), risk="R1") is None
    store.learn(_key(), [_miss("INV"), _miss("CLK")], risk="R1")
    assert store.lookup(_key(), risk="R1") is None, "the top rung's second consecutive miss evicts"


def test_demotion_holds_even_when_another_rung_could_be_trusted(tmp_path: Path) -> None:
    store = _store(tmp_path)
    for _ in range(3):
        store.learn(_key(), [_ok("ENT"), _ok("CLK")], risk="R1")
    store.learn(_key(), [_ok("CLK")], risk="R1")
    # CLK top (ok 4), ENT ok 3; CLK sent first by memory misses -> ENT (4 - 0) is now the top
    # with ok >= 3 and no miss, yet the entry is demoted to probation
    store.learn(_key(), [_miss("CLK"), _ok("ENT")], risk="R1")
    entry = store.lookup(_key(), risk="R1")
    assert entry is not None
    assert entry.state == "probation"


def test_top_rung_success_resets_consecutive_miss(tmp_path: Path) -> None:
    store = _store(tmp_path)
    for _ in range(3):
        store.learn(_key(), [_ok("CLK")], risk="R1")
    store.learn(_key(), [_miss("CLK"), _ok("ENT")], risk="R1")
    store.learn(_key(), [_miss("INV"), _ok("CLK")], risk="R1")
    entry = store.lookup(_key(), risk="R1")
    assert entry is not None
    assert entry.methods["CLK"].consecutive_miss == 0
    assert entry.state == "trusted"
    store.learn(_key(), [_miss("CLK"), _ok("ENT")], risk="R1")
    entry = store.lookup(_key(), risk="R1")
    assert entry is not None, "one miss after a reset demotes, never evicts"
    assert entry.state == "probation"


def test_siv_records_are_ignored(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.learn(_key(), [_ok("SIV"), _miss("SIV")], risk="R1")
    assert _entries(tmp_path) == []
    store.learn(_key(), [_rec("SIV", "verified"), _ok("CLK")], risk="R1")
    entry = store.lookup(_key(), risk="R1")
    assert entry is not None
    assert set(entry.methods) == {"CLK"}


# ---- reading ------------------------------------------------------------------------------------


def test_affordance_never_read_or_written_at_r2_r3(tmp_path: Path) -> None:
    codec = Codec()
    store = _store(tmp_path, codec)
    high: tuple[Risk, ...] = ("R2", "R3")
    for risk in high:
        store.learn(_key(), [_ok()], risk=risk)
        assert _entries(tmp_path) == [], risk
    for _ in range(3):
        store.learn(_key(), [_ok()], risk="R0")
    codec.unprotect_calls = 0
    for risk in high:
        assert store.lookup(_key(), risk=risk) is None
        assert store.order(_key(), ("INV", "CLK"), risk=risk) is None
        before = [p.read_bytes() for p in _entries(tmp_path)]
        store.learn(_key(), [_miss("CLK"), _miss("CLK")], risk=risk)
        assert [p.read_bytes() for p in _entries(tmp_path)] == before
    assert codec.unprotect_calls == 0, "nothing decrypted above R1"
    assert store.order(_key(), ("INV", "CLK"), risk="R0") == ("CLK", "INV")


def test_affordance_reorders_never_adds_a_rung(tmp_path: Path) -> None:
    store = _store(tmp_path)
    for _ in range(3):
        store.learn(_key(), [_miss("INV"), _ok("CLK")], risk="R1")
    assert store.order(_key(), ("INV", "CLK", "ENT"), risk="R1") == ("CLK", "INV", "ENT")
    assert store.order(_key(), ("ENT", "INV", "CLK"), risk="R1") == ("CLK", "ENT", "INV")
    assert store.order(_key(), ("INV", "ENT"), risk="R1") is None, "the top is not allowed"
    assert store.order(_key(), (), risk="R1") is None
    assert store.order(_key(where="other.example"), ("INV", "CLK"), risk="R1") is None


def test_probation_entry_never_reorders(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.learn(_key(), [_miss("INV"), _ok("CLK")], risk="R1")
    store.learn(_key(), [_miss("INV"), _ok("CLK")], risk="R1")
    assert store.order(_key(), ("INV", "CLK"), risk="R1") is None


def test_top_rung_ties_go_in_seed_order(tmp_path: Path) -> None:
    store = _store(tmp_path)
    for _ in range(3):
        store.learn(_key(), [_ok("ENT"), _ok("CLK")], risk="R1")
    # CLK and ENT tie at ok 3; the activate seed order is INV, ROW, CLK, ENT
    assert store.order(_key(), ("ENT", "CLK", "INV"), risk="R1") == ("CLK", "ENT", "INV")
    entry = store.lookup(_key(), risk="R1")
    assert entry is not None
    assert affordances.top_rung(entry) == "CLK"


def _plant(store: Store, codec: Codec, methods: dict[str, list[int]], state: str) -> None:
    """An entry written straight to disk, for counts no sequence of real actions reaches."""
    payload = {
        "version": affordances.FORMAT_VERSION,
        "key": json.loads(_key().text()),
        "methods": methods,
        "aims": {},
        "evidence": ["content_changed"],
        "state": state,
    }
    blob = codec.protect(json.dumps(payload).encode(), entropy=ENTRY_ENTROPY)
    store._path(_key()).write_bytes(blob)


def test_top_rung_is_ranked_by_ok_minus_miss(tmp_path: Path) -> None:
    codec = Codec()
    store = _store(tmp_path, codec)
    _plant(store, codec, {"CLK": [4, 2, 0, 100], "ENT": [3, 0, 0, 100]}, "trusted")
    assert store.order(_key(), ("INV", "CLK", "ENT"), risk="R1") == ("ENT", "INV", "CLK")


def test_top_rung_tie_follows_the_seed_not_the_name(tmp_path: Path) -> None:
    codec = Codec()
    store = _store(tmp_path, codec)
    _plant(store, codec, {"CLK": [3, 0, 0, 100], "INV": [3, 0, 0, 100]}, "trusted")
    assert store.order(_key(), ("CLK", "INV"), risk="R1") == ("INV", "CLK")


def test_a_secret_of_the_wrong_length_empties_the_store(tmp_path: Path) -> None:
    codec = Codec()
    _store(tmp_path, codec).learn(_key(), [_ok()], risk="R1")
    (tmp_path / "secret.bin").write_bytes(codec.protect(b"s" * 16, entropy=SECRET_ENTROPY))
    fresh = _store(tmp_path, codec)
    assert fresh.lookup(_key(), risk="R1") is None
    assert _entries(tmp_path) == []
    secret = codec.unprotect((tmp_path / "secret.bin").read_bytes(), entropy=SECRET_ENTROPY)
    assert len(secret) == 32


# ---- the key ------------------------------------------------------------------------------------


def _snapshot(
    *, under_document: bool = True, caps_read: bool = True, process: str = "App.EXE"
) -> Snapshot:
    elements = [Element(1, 0, "Window", "Top", (0, 0, 800, 600), runtime_id=(42, 1))]
    parent = 1
    if under_document:
        elements.append(
            Element(2, 1, "Document", "Page", (0, 0, 800, 600), runtime_id=(42, 2), parent_id=1)
        )
        parent = 2
    elements.append(
        Element(
            3,
            2,
            "Button",
            "Pay Alice 40 dollars",
            (10, 10, 90, 30),
            automation_id="pay-btn",
            runtime_id=BUTTON_RID,
            parent_id=parent,
            caps=("toggle", "invoke"),
        )
    )
    return Snapshot(
        id="s1",
        hwnd=7,
        process=process,
        title="Top",
        taken_at=1.0,
        elements=elements,
        node_count=len(elements),
        stable=True,
        caps_read=caps_read,
    )


def _observed(snapshot: Snapshot, **kw: Any) -> Observed:
    base: dict[str, Any] = {
        "document_url": "https://App.Example:8443/private/path?q=secret#frag",
        "aria_roles": {BUTTON_RID: "switch"},
    }
    base.update(kw)
    return Observed(snapshot=snapshot, **base)


def _button(snapshot: Snapshot) -> Element:
    return snapshot.elements[-1]


def test_key_of_a_web_element_is_the_scope_documents_host() -> None:
    snap = _snapshot()
    key = AffordanceKey.of(_observed(snap), _button(snap), "set_toggle")
    assert key == AffordanceKey(
        kind="host",
        where="app.example",
        role="Button",
        aria="switch",
        caps=("invoke", "toggle"),
        intent="set_toggle",
    )
    no_aria = AffordanceKey.of(_observed(snap, aria_roles={}), _button(snap), "activate")
    assert no_aria is not None
    assert no_aria.aria == "-", "a read map without the element: no AriaRole"


def test_key_of_a_native_element_is_the_casefolded_process() -> None:
    snap = _snapshot(under_document=False)
    key = AffordanceKey.of(
        _observed(snap, document_url=None, aria_roles=None), _button(snap), "activate"
    )
    assert key is not None
    assert (key.kind, key.where, key.aria) == ("app", "app.exe", "-")


def test_key_is_none_on_any_unread_input() -> None:
    snap = _snapshot()
    button = _button(snap)
    unread = [
        AffordanceKey.of(_observed(snap, document_url=None), button, "activate"),
        AffordanceKey.of(_observed(snap, document_url="not a url"), button, "activate"),
        AffordanceKey.of(_observed(snap, aria_roles=None), button, "activate"),
        AffordanceKey.of(_observed(_snapshot(caps_read=False)), button, "activate"),
        AffordanceKey.of(
            _observed(_snapshot(under_document=False, process=""), document_url=None),
            button,
            "activate",
        ),
        AffordanceKey.of(
            _observed(snap),
            dataclasses.replace(button, runtime_id=()),
            "activate",
        ),
    ]
    assert unread == [None] * len(unread)
    two_tops = dataclasses.replace(
        snap,
        elements=[
            *snap.elements,
            Element(9, 1, "Document", "Other", (0, 0, 1, 1), runtime_id=(42, 9), parent_id=1),
        ],
    )
    assert AffordanceKey.of(_observed(two_tops), _button(two_tops), "activate") is None


def test_affordance_key_holds_no_name_text_box_or_path(tmp_path: Path) -> None:
    assert [f.name for f in dataclasses.fields(AffordanceKey)] == [
        "kind",
        "where",
        "role",
        "aria",
        "caps",
        "intent",
    ]
    snap = _snapshot()
    key = AffordanceKey.of(_observed(snap), _button(snap), "activate")
    assert key is not None
    assert "app.example" not in repr(key), "the host is user data: never in a repr"
    store = _store(tmp_path, Codec())
    store.learn(key, [_ok()], risk="R1")
    clear = Codec().unprotect(_entries(tmp_path)[0].read_bytes(), entropy=ENTRY_ENTROPY).decode()
    for banned in ("Pay", "Alice", "pay-btn", "private", "secret", "frag", "8443", "10, 10"):
        assert banned not in clear, banned


# ---- at rest ------------------------------------------------------------------------------------


def test_affordance_store_is_dpapi_encrypted_and_hmac_named(tmp_path: Path) -> None:
    codec = Codec()
    store = _store(tmp_path, codec)
    store.learn(_key(), [_ok()], risk="R1")
    (path,) = _entries(tmp_path)
    secret = codec.unprotect((tmp_path / "secret.bin").read_bytes(), entropy=SECRET_ENTROPY)
    assert len(secret) == 32
    text = json.dumps(
        ["host", "app.example", "Button", "-", ["invoke"], "activate"], ensure_ascii=False
    )
    assert path.stem == hmac.new(secret, text.encode(), hashlib.sha256).hexdigest()[:40]
    assert re.fullmatch(r"[0-9a-f]{40}", path.stem)
    blob = path.read_bytes()
    assert blob.startswith(ENTRY_ENTROPY + b"|"), "the body goes through protect"
    assert b"app.example" not in blob
    assert ENTRY_ENTROPY == b"steer-affordance-entry-v1"
    assert SECRET_ENTROPY == b"steer-affordance-secret-v1"
    assert [p.name for p in tmp_path.iterdir() if p.suffix not in {".aff", ".bin"}] == []


def test_secret_creation_fails_if_file_exists_never_replaces(tmp_path: Path) -> None:
    codec = Codec()
    tmp_path.mkdir(exist_ok=True)
    theirs = b"t" * 32
    secret_file = tmp_path / "secret.bin"
    secret_file.write_bytes(codec.protect(theirs, entropy=SECRET_ENTROPY))
    store = _store(tmp_path, codec)
    before = secret_file.read_bytes()
    assert store._create_secret(secret_file) == theirs, "a racing creator wins; we re-read"
    assert secret_file.read_bytes() == before
    assert [p.name for p in tmp_path.iterdir()] == ["secret.bin"], "no temp file left"
    created = inspect.getsource(Store._create_secret)
    assert "os.link(" in created
    assert "replace" not in created


def test_unreadable_or_wrong_version_entry_is_a_miss_and_deleted(tmp_path: Path) -> None:
    codec = Codec()
    store = _store(tmp_path, codec)
    store.learn(_key(), [_ok()], risk="R1")
    (path,) = _entries(tmp_path)
    good = json.loads(codec.unprotect(path.read_bytes(), entropy=ENTRY_ENTROPY))

    def forged(**change: Any) -> bytes:
        data = {**good, **change}
        return codec.protect(json.dumps(data).encode(), entropy=ENTRY_ENTROPY)

    bad_blobs = [
        b"garbage",
        codec.protect(b"{}", entropy=ENTRY_ENTROPY),
        codec.protect(b"not json", entropy=ENTRY_ENTROPY),
        codec.protect(json.dumps(good).encode(), entropy=b"another purpose"),
        forged(version=affordances.FORMAT_VERSION + 1),
        forged(state="evicted"),
        forged(state="trusted"),
        forged(state="trusted", methods={"CLK": [3, 1, 1, 100]}),
        forged(methods={"CLK": [1, 0, 1, 100]}),
        forged(methods={"CLK": [-1, 0, 0, 100]}),
        forged(methods={"CLK": [True, 0, 0, 100]}),
        forged(methods={"NOPE": [1, 0, 0, 100]}),
        forged(methods={}),
        forged(aims={"elbow": [1, 0, 0, 100]}),
        forged(evidence=["no_such_class"]),
        forged(key=["host", "other.example", "Button", "-", ["invoke"], "activate"]),
    ]
    for blob in bad_blobs:
        path.write_bytes(blob)
        assert store.lookup(_key(), risk="R1") is None, blob[:40]
        assert not path.exists(), "deleted"
        path.write_bytes(blob)
        store.learn(_key(), [_miss("CLK")], risk="R1")
        assert not path.exists(), "a miss on an unreadable entry creates nothing"


def test_unreadable_secret_empties_the_store(tmp_path: Path) -> None:
    codec = Codec()
    _store(tmp_path, codec).learn(_key(), [_ok()], risk="R1")
    (tmp_path / "secret.bin").write_bytes(b"another-purpose|garbage")
    fresh = _store(tmp_path, codec)
    assert fresh.lookup(_key(), risk="R1") is None
    assert _entries(tmp_path) == []
    fresh.learn(_key(), [_ok()], risk="R1")
    assert fresh.lookup(_key(), risk="R1") is not None


# ---- expiry ([V2.213] 5) ------------------------------------------------------------------------


def test_expired_entry_is_a_miss_and_deleted_on_lookup(tmp_path: Path) -> None:
    clock = Clock()
    store = _store(tmp_path, clock=clock)
    store.learn(_key(), [_ok()], risk="R1")
    clock.advance(30)
    assert store.lookup(_key(), risk="R1") is not None, "30 days is still within the TTL"
    clock.advance(1)
    assert store.lookup(_key(), risk="R1") is None
    assert _entries(tmp_path) == []


def test_expired_entry_is_checked_on_write(tmp_path: Path) -> None:
    clock = Clock()
    store = _store(tmp_path, clock=clock)
    for _ in range(3):
        store.learn(_key(), [_ok()], risk="R1")
    clock.advance(31)
    store.learn(_key(), [_miss("CLK")], risk="R1")
    assert _entries(tmp_path) == [], "an expired entry is gone; a miss creates nothing"
    for _ in range(3):
        store.learn(_key(), [_ok()], risk="R1")
    clock.advance(31)
    store.learn(_key(), [_ok()], risk="R1")
    entry = store.lookup(_key(), risk="R1")
    assert entry is not None
    assert entry.methods["CLK"].ok == 1, "relearned from nothing"
    assert entry.state == "probation"


def test_max_entries_drops_the_oldest_on_write(tmp_path: Path) -> None:
    clock = Clock()
    store = _store(tmp_path, clock=clock, params=AffordanceParams(ttl_days=30, max_entries=2))
    store.learn(_key(where="a.example"), [_ok()], risk="R1")
    clock.advance(1)
    store.learn(_key(where="b.example"), [_ok()], risk="R1")
    clock.advance(1)
    store.learn(_key(where="a.example"), [_ok()], risk="R1")  # a is now the newest
    clock.advance(1)
    store.learn(_key(where="c.example"), [_ok()], risk="R1")
    assert len(_entries(tmp_path)) == 2
    assert store.lookup(_key(where="b.example"), risk="R1") is None
    assert store.lookup(_key(where="a.example"), risk="R1") is not None
    assert store.lookup(_key(where="c.example"), risk="R1") is not None


@pytest.mark.parametrize(("ttl", "most"), [(0, 5), (5, 0), (-1, 5)])
def test_params_must_be_positive(ttl: int, most: int) -> None:
    with pytest.raises(ValueError, match="positive"):
        AffordanceParams(ttl_days=ttl, max_entries=most)


# ---- the module ---------------------------------------------------------------------------------

BANNED_WORDS = (
    "chrome",
    "chromium",
    "edge",
    "firefox",
    "msedge",
    "notepad",
    "wordpad",
    "calc",
    "explorer",
    "google",
    "gmail",
    "amazon",
    "applicationframehost",
    "http",
    "https",
    "www",
    "com",
    "exe",
)


def test_no_app_host_or_browser_literal_in_affordances() -> None:
    words = {
        word
        for node in ast.walk(ast.parse(SOURCE))
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
        for word in re.findall(r"[a-z0-9]+", node.value.casefold())
    }
    assert words
    assert not words & set(BANNED_WORDS)


def test_only_ready_imports_affordances() -> None:
    root = Path(affordances.__file__).parents[1]
    users: list[str] = []
    for path in sorted(root.rglob("*.py")):
        if path.name == "affordances.py" or "ladder_probes" in path.parts:
            continue  # the step 5 probes (5.0) measure it; nothing imports them
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names: Sequence[str] = []
            if isinstance(node, ast.ImportFrom):
                names = [node.module or "", *(a.name for a in node.names)]
            elif isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            if any(n.split(".")[-1] == "affordances" for n in names):
                users.append(str(path.relative_to(root)))
    assert users == [str(Path("loop2") / "__init__.py")]


def test_module_holds_no_unmeasured_number() -> None:
    """[V2.213] 5: the TTL and the maximum come from the caller; the only integers are the ruled
    SA 5.12 policy (trusted at 3, evicted at 2), the format version, sizes (the secret, the
    name, the temporary suffix) and the day length."""
    ints = {
        node.value
        for node in ast.walk(ast.parse(SOURCE))
        if isinstance(node, ast.Constant) and type(node.value) is int
    }
    assert ints <= {0, 1, 2, 3, 6, 32, 40, 86_400}


@pytest.mark.windows
def test_a_real_dpapi_round_trip(tmp_path: Path) -> None:
    from steerai.platform import dpapi  # noqa: PLC0415 - Windows only

    store = Store(
        root=tmp_path,
        protect=dpapi.protect,
        unprotect=dpapi.unprotect,
        clock=Clock(),
        params=PARAMS,
    )
    store.learn(_key(), [_ok()], risk="R1")
    entry = store.lookup(_key(), risk="R1")
    assert entry is not None
    assert entry.methods["CLK"].ok == 1
    (path,) = _entries(tmp_path)
    assert b"app.example" not in path.read_bytes()
    path.write_bytes(dpapi.protect(b"{}", entropy=b"another purpose"))
    assert store.lookup(_key(), risk="R1") is None
    assert not path.exists()
