"""D2 (step 4 design §4, 4c.5d part 2): the live UIA reads of a held send.

`read_pattern_facts` ([V2.172] (3), packet 4c.5 A3): role, raw name, RuntimeId and the five
pattern availabilities from the final read's element handle in one cached call. An availability
reads True or False only from a VT_BOOL; a failed read of that property, or a value of any other
type, is None (unread), never False. A property the provider does not supply is UIA's documented
default FALSE (absent), measured on Chrome in `test_live_uia_reads_live.py`.

`read_raw_value` ([V2.172] (2), [V2.196] (3), [V2.204], A4): the sent field's text, length zero
raw-empty, with the identity read in the same call; never on a secure or unread-secure field.
"""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from steerai.action.execution import UiaBindings
from steerai.errors import SteerError
from steerai.loop2.live_world import (
    AVAILABILITY_IDS,
    IS_PASSWORD_ID,
    UIA_CONTROL_TYPE_ID,
    UIA_NAME_ID,
    UIA_RUNTIME_ID,
    VALUE_AVAILABLE_ID,
    VALUE_VALUE_ID,
    UiaElements,
)
from steerai.loop2.loop import PatternRead, RawValueRead
from steerai.loop2.send_verdict import raw_on
from steerai.loop2.world_ports import RawValueFacts, WorldPorts, WorldTimes
from steerai.world.effects import Observed, value_fact
from steerai.world.elements import Element
from steerai.world.observe2 import FirstTouches
from tests.action.fakes import TYPE_IDS, UIA_E_ELEMENTNOTAVAILABLE, com_error
from tests.loop2.world_fakes import FIELD, GO, PAGE, PASSWORD, observed

KEY = bytes(range(32))
SENTINEL = object()
"""Stands in for IUIAutomation::ReservedNotSupportedValue (comtypes hands back a fresh wrapper
each time, so it is never an `is` match in the product: only the type check decides)."""
NAMES = {v: k for k, v in TYPE_IDS.items()}
BINDINGS = UiaBindings(control_types=NAMES, interfaces={})


class Cached:
    """A cached IUIAutomationElement: `values` by property id; `failing` raise a COM error;
    `unsupported` answer the reserved value when asked to ignore the default."""

    def __init__(self, values: dict[int, object]) -> None:
        self.values = values
        self.failing: set[int] = set()
        self.unsupported: set[int] = set()
        self.broken: set[int] = set()
        self.reads: list[int] = []

    def GetCachedPropertyValue(self, prop: int) -> object:  # noqa: N802 - the COM name
        return self.GetCachedPropertyValueEx(prop, False)

    def GetCachedPropertyValueEx(self, prop: int, ignore: bool) -> object:  # noqa: N802
        self.reads.append(prop)
        if prop in self.failing:
            raise com_error(UIA_E_ELEMENTNOTAVAILABLE)
        if prop in self.broken:
            raise TypeError("bug")
        if prop in self.unsupported:
            return SENTINEL if ignore else False
        return self.values[prop]


class Client:
    """The UiaClient's one cached call; `fail` makes the call itself fail."""

    def __init__(self, cached: Cached) -> None:
        self.cached = cached
        self.fail: Exception | None = None
        self.asked: list[tuple[object, tuple[int, ...]]] = []

    def cached_properties(self, handle: object, property_ids: tuple[int, ...]) -> Cached:
        self.asked.append((handle, tuple(property_ids)))
        if self.fail is not None:
            raise self.fail
        return self.cached


def _button(**flags: object) -> Cached:
    values: dict[int, object] = {
        UIA_CONTROL_TYPE_ID: TYPE_IDS["Button"],
        UIA_NAME_ID: "Go",
        UIA_RUNTIME_ID: (9, 3),
        **dict.fromkeys(AVAILABILITY_IDS, False),
    }
    for prop, value in flags.items():
        values[AVAILABILITY_IDS[_FLAGS.index(prop)]] = value
    return Cached(values)


_FLAGS = ("invoke", "toggle", "selection", "expand", "value")


class Handle:
    """The field's live handle: its current Value (30045) and IsPassword (30019) reads, each
    logged. `passwords` answers the after-fetch IsPassword reads in turn."""

    def __init__(self, text: object = "red shoes") -> None:
        self.text = text
        self.passwords: list[object] = [False]
        self.value_error: Exception | None = None
        self.password_error: Exception | None = None
        self.reads: list[int] = []

    def GetCurrentPropertyValue(self, prop: int) -> object:  # noqa: N802 - the COM name
        self.reads.append(prop)
        if prop != VALUE_VALUE_ID:
            raise AssertionError(f"only the value is read current: {prop}")
        if self.value_error is not None:
            raise self.value_error
        return self.text

    def GetCurrentPropertyValueEx(self, prop: int, ignore: bool) -> object:  # noqa: N802
        self.reads.append(prop)
        if (prop, ignore) != (IS_PASSWORD_ID, True):
            raise AssertionError(f"only IsPassword, default ignored: {prop} {ignore}")
        if self.password_error is not None:
            raise self.password_error
        return self.passwords.pop(0) if len(self.passwords) > 1 else self.passwords[0]


def _field(*, password: object = False) -> Cached:
    return Cached(
        {
            UIA_CONTROL_TYPE_ID: TYPE_IDS["Edit"],
            UIA_NAME_ID: "Search",
            UIA_RUNTIME_ID: (9, 2),
            IS_PASSWORD_ID: password,
            VALUE_AVAILABLE_ID: True,
        }
    )


# ---- UiaElements.pattern_facts: one call, tri-state ---------------------------------------------


def test_the_pattern_read_is_one_cached_call_with_identity_and_the_five_flags() -> None:
    client = Client(_button(invoke=True))
    read = UiaElements(client, BINDINGS).pattern_facts("h3")
    assert read == PatternRead("Button", "Go", (9, 3), True, False, False, False, False)
    assert len(client.asked) == 1
    handle, ids = client.asked[0]
    assert handle == "h3"
    assert set(ids) == {UIA_CONTROL_TYPE_ID, UIA_NAME_ID, UIA_RUNTIME_ID, *AVAILABILITY_IDS}


def test_the_five_availability_ids_are_uias_own() -> None:
    """UIAutomationClient.h (Microsoft Learn, Control Pattern Availability Property
    Identifiers): Invoke 30031, Toggle 30041, SelectionItem 30036, ExpandCollapse 30028,
    Value 30043; ControlType 30003, Name 30005, RuntimeId 30000, IsPassword 30019, Value's
    Value 30045 (Automation Element Property Identifiers)."""
    assert AVAILABILITY_IDS == (30031, 30041, 30036, 30028, 30043)
    assert (UIA_RUNTIME_ID, UIA_CONTROL_TYPE_ID, UIA_NAME_ID) == (30000, 30003, 30005)
    assert (IS_PASSWORD_ID, VALUE_AVAILABLE_ID, VALUE_VALUE_ID) == (30019, 30043, 30045)


@pytest.mark.parametrize("index", range(5))
def test_the_live_pattern_read_never_reports_an_unreadable_property_as_absent(index: int) -> None:
    """R16: a property whose cached read fails is None for that property only; the others
    keep their reads (False stays absent)."""
    cached = _button()
    cached.failing.add(AVAILABILITY_IDS[index])
    read = UiaElements(Client(cached), BINDINGS).pattern_facts("h3")
    flags = [read.invoke, read.toggle, read.selection, read.expand, read.value]
    assert flags[index] is None
    assert [f for i, f in enumerate(flags) if i != index] == [False] * 4


@pytest.mark.parametrize("odd", [None, 0, 1, "true", SENTINEL])
def test_an_availability_that_is_not_a_bool_is_unread(odd: object) -> None:
    read = UiaElements(Client(_button(toggle=odd)), BINDINGS).pattern_facts("h3")
    assert read.toggle is None


def test_an_unsupported_availability_reads_uias_default_false() -> None:
    """Microsoft Learn, GetCachedPropertyValueEx: a property the provider does not support
    gives UI Automation's default with ignoreDefaultValue FALSE; the availability properties'
    default is FALSE. The read takes the default (FALSE), measured as Chrome's "not available"."""
    cached = _button()
    cached.unsupported.update(AVAILABILITY_IDS)
    read = UiaElements(Client(cached), BINDINGS).pattern_facts("h3")
    assert (read.invoke, read.toggle, read.selection, read.expand, read.value) == (False,) * 5


def test_an_unmapped_control_type_reads_as_its_decimal_id_and_never_matches() -> None:
    cached = _button(invoke=True)
    cached.values[UIA_CONTROL_TYPE_ID] = 99999
    read = UiaElements(Client(cached), BINDINGS).pattern_facts("h3")
    assert read.role == "99999"
    live = Live()
    live.facts["h3"] = read
    assert _ports(live, _page()).read_pattern_facts(GO) is None


@pytest.mark.parametrize("prop", [UIA_CONTROL_TYPE_ID, UIA_NAME_ID, UIA_RUNTIME_ID])
def test_an_identity_property_that_fails_fails_the_whole_read(prop: int) -> None:
    cached = _button()
    cached.failing.add(prop)
    with pytest.raises(SteerError):
        UiaElements(Client(cached), BINDINGS).pattern_facts("h3")


@pytest.mark.parametrize(
    ("prop", "odd"),
    [(UIA_CONTROL_TYPE_ID, True), (UIA_CONTROL_TYPE_ID, None), (UIA_NAME_ID, 7)]
    + [(UIA_RUNTIME_ID, odd) for odd in [None, (), "9,3", (9, "3")]],
)
def test_a_malformed_identity_fails_the_whole_read(prop: int, odd: object) -> None:
    cached = _button()
    cached.values[prop] = odd
    with pytest.raises(SteerError, match="identity_unread"):
        UiaElements(Client(cached), BINDINGS).pattern_facts("h3")


def test_a_failed_cached_call_raises_its_taxonomy_code() -> None:
    client = Client(_button())
    client.fail = com_error(UIA_E_ELEMENTNOTAVAILABLE)
    with pytest.raises(SteerError, match="patterns_unread"):
        UiaElements(client, BINDINGS).pattern_facts("h3")


def test_a_programming_error_in_the_call_is_not_swallowed() -> None:
    client = Client(_button())
    client.fail = TypeError("bug")
    with pytest.raises(TypeError):
        UiaElements(client, BINDINGS).pattern_facts("h3")


@pytest.mark.parametrize("prop", [AVAILABILITY_IDS[0], UIA_NAME_ID])
def test_a_programming_error_in_a_property_read_is_not_swallowed(prop: int) -> None:
    cached = _button()
    cached.broken.add(prop)
    with pytest.raises(TypeError):
        UiaElements(Client(cached), BINDINGS).pattern_facts("h3")


# ---- UiaElements.raw_value ([V2.214] (1), (2)) --------------------------------------------


def _raw(cached: Cached, handle: Handle) -> RawValueFacts:
    return UiaElements(Client(cached), BINDINGS).raw_value(handle)


def test_the_cached_request_never_holds_the_value() -> None:
    """[V2.214] (1): identity, IsPassword and the availability are cached; the value is not."""
    client = Client(_field())
    handle = Handle()
    facts = UiaElements(client, BINDINGS).raw_value(handle)
    assert facts == RawValueFacts("Edit", "Search", (9, 2), False, "red shoes")
    ((asked, ids),) = client.asked
    assert asked is handle
    assert VALUE_VALUE_ID not in ids
    assert set(ids) == {
        UIA_CONTROL_TYPE_ID,
        UIA_NAME_ID,
        UIA_RUNTIME_ID,
        IS_PASSWORD_ID,
        VALUE_AVAILABLE_ID,
    }
    assert VALUE_VALUE_ID not in client.cached.reads
    assert handle.reads == [VALUE_VALUE_ID, IS_PASSWORD_ID]  # one fetch, then the re-check


@pytest.mark.parametrize("password", [True, None, 1, SENTINEL])
def test_a_secure_or_unread_secure_flag_never_fetches_the_value(password: object) -> None:
    cached = _field()
    if password is SENTINEL:
        cached.unsupported.add(IS_PASSWORD_ID)
    else:
        cached.values[IS_PASSWORD_ID] = password
    handle = Handle()
    facts = _raw(cached, handle)
    assert facts.text is None
    assert facts.secure is (True if password is True else None)
    assert handle.reads == []


def test_the_secure_flag_is_read_ignoring_the_default() -> None:
    """[V2.26] (2): IsPassword's default FALSE is never taken as read."""
    cached = _field()
    cached.unsupported.add(IS_PASSWORD_ID)
    assert _raw(cached, Handle()).secure is None


@pytest.mark.parametrize("available", [False, None, "yes"])
def test_no_value_pattern_fetches_no_value(available: object) -> None:
    cached = _field()
    cached.values[IS_PASSWORD_ID] = False
    cached.values[VALUE_AVAILABLE_ID] = available
    handle = Handle()
    assert _raw(cached, handle).text is None
    assert handle.reads == []


@pytest.mark.parametrize("after", [True, None, 0, SENTINEL])
def test_a_field_that_turns_secure_between_the_two_reads_is_unread(after: object) -> None:
    handle = Handle()
    handle.passwords = [after]
    facts = _raw(_field(), handle)
    assert facts.text is None
    assert facts.secure is (True if after is True else None)


@pytest.mark.parametrize("error", [com_error(UIA_E_ELEMENTNOTAVAILABLE), ValueError("red shoes")])
def test_a_failed_re_check_is_unread(error: Exception) -> None:
    handle = Handle()
    handle.password_error = error
    facts = _raw(_field(), handle)
    assert (facts.secure, facts.text) == (None, None)


@pytest.mark.parametrize("text", [None, 5, b"x"])
def test_a_value_that_is_not_text_is_unread(text: object) -> None:
    assert _raw(_field(), Handle(text)).text is None


def _chain(exc: BaseException) -> str:
    """Every message in the exception and anything chained to it."""
    seen: list[str] = []
    current: BaseException | None = exc
    while current is not None:
        seen.append(f"{current!s} {current!r}")
        current = current.__cause__ or current.__context__
    return " | ".join(seen)


@pytest.mark.parametrize(
    "error",
    [
        com_error(UIA_E_ELEMENTNOTAVAILABLE),
        ValueError("cannot convert 'red shoes'"),
        TypeError("bad VARIANT holding red shoes"),
    ],
)
def test_a_failed_fetch_raises_a_closed_error_with_no_field_text(error: Exception) -> None:
    """[V2.214] (2), EXC-01: whatever the fetch raised, nothing that leaves holds the text."""
    handle = Handle()
    handle.value_error = error
    with pytest.raises(SteerError) as failed:
        _raw(_field(), handle)
    assert failed.value.message == "value_unread"
    assert "red shoes" not in _chain(failed.value)
    assert failed.value.__cause__ is None
    assert failed.value.__context__ is None


# ---- WorldPorts.read_pattern_facts and read_raw_value -----------------------------------------


class Live:
    """`LiveElements` for the two step 4 reads: `facts` and `raws` by handle; the pre-check
    identity read's secure flag by handle; every call logged."""

    def __init__(self) -> None:
        self.facts: dict[object, PatternRead] = {}
        self.raws: dict[object, RawValueFacts] = {}
        self.secure: dict[object, bool | None] = {}
        self.fail: Exception | None = None
        self.identity_fail: Exception | None = None
        self.calls: list[tuple[str, object]] = []

    def _log(self, what: str, handle: object) -> None:
        self.calls.append((what, handle))
        if self.fail is not None:
            raise self.fail

    def identity(self, handle: object) -> tuple[str, str, bool | None]:
        self._log("identity", handle)
        if self.identity_fail is not None:
            raise self.identity_fail
        return "Edit", "Search", self.secure.get(handle, False)

    def pattern_facts(self, handle: object) -> PatternRead:
        self._log("patterns", handle)
        return self.facts[handle]

    def raw_value(self, handle: object) -> RawValueFacts:
        self._log("raw", handle)
        return self.raws[handle]

    def value(self, _handle: object) -> str | None:
        raise AssertionError("not this read")

    def toggle_state(self, _handle: object) -> int | None:
        raise AssertionError("not this read")

    def is_selected(self, _handle: object) -> bool | None:
        raise AssertionError("not this read")

    def expand_state(self, _handle: object) -> int | None:
        raise AssertionError("not this read")

    def acting_patterns(self, _handle: object) -> frozenset[str]:
        raise AssertionError("not this read")

    def value_editable(self, _handle: object) -> bool:
        raise AssertionError("not this read")

    def text_pattern(self, _handle: object) -> bool:
        raise AssertionError("not this read")

    def raw_parent(self, _handle: object) -> tuple[int, ...]:
        raise AssertionError("not this read")


def _page(*extra: Element, unread_secure: frozenset[int] = frozenset()) -> Observed:
    page = observed([*PAGE, *extra])
    handles = [f"h{e.id}" for e in page.snapshot.elements]
    shot = dataclasses.replace(page.snapshot, handles=handles, unread_secure=unread_secure)
    return dataclasses.replace(page, snapshot=shot)


def _ports(live: Live, page: Observed, traced: list[str] | None = None) -> WorldPorts:
    def never() -> Any:  # Any: no hold runs in these tests
        raise AssertionError("no read")

    ports = WorldPorts(
        poll_read=never,
        full_from=lambda _seen: never(),
        interrupted=lambda: None,
        clock=lambda: 0.0,
        pause=lambda _s: None,
        touches=FirstTouches(),
        times=WorldTimes(),
        live=live,
        key=KEY,
        trace=(traced if traced is not None else []).append,
    )
    ports.last = page
    ports.hold_final = page  # the read the hold handed out last ([V2.214] (3))
    return ports


GO_READ = PatternRead("Button", "Go", (9, 3), True, False, False, False, False)


def test_a_pattern_read_on_the_listed_element_is_returned() -> None:
    live = Live()
    live.facts["h3"] = GO_READ
    assert _ports(live, _page()).read_pattern_facts(GO) == GO_READ
    assert live.calls == [("patterns", "h3")]


@pytest.mark.parametrize(
    "other",
    [
        dataclasses.replace(GO_READ, role="Hyperlink"),
        dataclasses.replace(GO_READ, name="Go "),
        dataclasses.replace(GO_READ, name="go"),
        dataclasses.replace(GO_READ, runtime_id=(9, 4)),
    ],
)
def test_a_pattern_read_of_another_identity_is_unread_and_names_compare_exactly(
    other: PatternRead,
) -> None:
    """[V2.204]: the raw name is compared exactly, never folded (a trailing space differs)."""
    live = Live()
    live.facts["h3"] = other
    traced: list[str] = []
    assert _ports(live, _page(), traced).read_pattern_facts(GO) is None
    assert "read_identity_changed" in traced


@pytest.mark.parametrize("hold", ["none", "another"])
def test_the_reads_refuse_when_the_last_read_is_not_the_holds_final(hold: str) -> None:
    """[V2.214] (3), ID-01: no hold, or a read handed out after it: unread, no live call."""
    live = Live()
    live.facts["h3"] = GO_READ
    live.raws["h2"] = FIELD_RAW
    traced: list[str] = []
    ports = _ports(live, _page(), traced)
    ports.hold_final = None if hold == "none" else _page()
    assert ports.read_pattern_facts(GO) is None
    assert ports.read_raw_value(FIELD) == UNREAD
    assert live.calls == []
    assert traced == ["read_not_hold_final", "read_not_hold_final"]


def test_a_failed_pattern_read_is_unread_and_traced_by_its_code() -> None:
    live = Live()
    live.fail = com_error(UIA_E_ELEMENTNOTAVAILABLE)
    traced: list[str] = []
    assert _ports(live, _page(), traced).read_pattern_facts(GO) is None
    assert any(t.startswith("read_unread:") for t in traced)


@pytest.mark.parametrize("which", ["not_listed", "secure", "unread_secure", "twice"])
def test_a_pattern_read_that_cannot_resolve_makes_no_call(which: str) -> None:
    live = Live()
    target = GO
    page = _page()
    if which == "not_listed":
        target = dataclasses.replace(GO, runtime_id=(9, 99))
    elif which == "secure":
        target = PASSWORD
    elif which == "unread_secure":
        page = _page(unread_secure=frozenset({GO.id}))
    else:
        page = _page(dataclasses.replace(GO, id=77))
    assert _ports(live, page).read_pattern_facts(target) is None
    assert live.calls == []


FIELD_RAW = RawValueFacts("Edit", "Search", (9, 2), False, "red shoes")


def test_a_raw_value_read_carries_the_identity_it_was_read_on() -> None:
    live = Live()
    live.raws["h2"] = FIELD_RAW
    read = _ports(live, _page()).read_raw_value(FIELD)
    assert read == RawValueRead(
        raw_empty=False,
        fact=value_fact("red shoes", key=KEY),
        role="Edit",
        name="Search",
        runtime_id=(9, 2),
    )
    assert raw_on(read, _page().snapshot, FIELD.runtime_id) == read  # the verdict accepts it
    assert live.calls == [("identity", "h2"), ("raw", "h2")]


@pytest.mark.parametrize(("text", "empty"), [("", True), ("\n", False), (" ", False)])
def test_raw_empty_is_length_zero_with_no_fold(text: str, empty: bool) -> None:
    live = Live()
    live.raws["h2"] = dataclasses.replace(FIELD_RAW, text=text)
    read = _ports(live, _page()).read_raw_value(FIELD)
    assert read.raw_empty is empty
    assert read.fact == value_fact(text, key=KEY)


UNREAD = RawValueRead(raw_empty=None, fact=None)


@pytest.mark.parametrize(
    "other",
    [
        dataclasses.replace(FIELD_RAW, role="Document"),
        dataclasses.replace(FIELD_RAW, name="Search "),
        dataclasses.replace(FIELD_RAW, runtime_id=(9, 5)),
        dataclasses.replace(FIELD_RAW, secure=True),
        dataclasses.replace(FIELD_RAW, secure=None),
        dataclasses.replace(FIELD_RAW, text=None),
    ],
)
def test_a_raw_value_read_of_another_identity_or_unread_is_unread(other: RawValueFacts) -> None:
    live = Live()
    live.raws["h2"] = other
    assert _ports(live, _page()).read_raw_value(FIELD) == UNREAD


@pytest.mark.parametrize("secure", [True, None])
def test_a_field_secure_live_before_the_read_is_never_read(secure: bool | None) -> None:
    live = Live()
    live.secure["h2"] = secure
    live.raws["h2"] = FIELD_RAW
    traced: list[str] = []
    assert _ports(live, _page(), traced).read_raw_value(FIELD) == UNREAD
    assert ("raw", "h2") not in live.calls
    assert "read_secure_live" in traced


@pytest.mark.parametrize("which", ["secure", "unread_secure"])
def test_a_listed_secure_field_makes_no_live_call(which: str) -> None:
    live = Live()
    target, page = FIELD, _page()
    if which == "secure":
        target = PASSWORD
    else:
        page = _page(unread_secure=frozenset({FIELD.id}))
    assert _ports(live, page).read_raw_value(target) == UNREAD
    assert live.calls == []


def test_a_failed_secure_pre_read_fetches_no_value() -> None:
    live = Live()
    live.raws["h2"] = FIELD_RAW
    live.identity_fail = com_error(UIA_E_ELEMENTNOTAVAILABLE)
    assert _ports(live, _page()).read_raw_value(FIELD) == UNREAD
    assert ("raw", "h2") not in live.calls


def test_a_failed_raw_read_is_unread() -> None:
    live = Live()
    live.raws["h2"] = FIELD_RAW
    ports = _ports(live, _page())
    live.fail = com_error(UIA_E_ELEMENTNOTAVAILABLE)
    assert ports.read_raw_value(FIELD) == UNREAD


def test_no_text_reaches_the_trace() -> None:
    """A4 canary: the field's text stays in memory; the trace holds closed tokens only."""
    live = Live()
    live.raws["h2"] = dataclasses.replace(FIELD_RAW, name="Search", text="canary-7f3a")
    traced: list[str] = []
    ports = _ports(live, _page(), traced)
    ports.read_raw_value(FIELD)
    live.raws["h2"] = dataclasses.replace(FIELD_RAW, name="other", text="canary-7f3a")
    ports.read_raw_value(FIELD)
    assert traced
    assert not any("canary" in t for t in traced)
