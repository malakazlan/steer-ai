"""UIA cached snapshot: one cross-process round trip (CacheRequest + FindAllBuildCache), timed.

The design (section 5.6.2) mandates: MTA apartment, connection and transaction timeouts set,
one cached FindAll instead of node-by-node walking. This module is the measuring instrument.
comtypes is imported lazily so the module can be collected on non-Windows CI runners.
"""

from __future__ import annotations

import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from steerai.probes.win_input import ensure_per_monitor_v2
from steerai.world.address_bar import DocumentUrl, read_address_bar, read_document_url
from steerai.world.capabilities import Caps, tokens
from steerai.world.landmarks import PageFacts, nearest_landmarks

_COINIT_MULTITHREADED = 0x0
_BASE_PROPERTIES: tuple[str, ...] = (
    "UIA_NamePropertyId",
    "UIA_ControlTypePropertyId",
    "UIA_AutomationIdPropertyId",
    "UIA_BoundingRectanglePropertyId",
    "UIA_IsEnabledPropertyId",
    "UIA_IsOffscreenPropertyId",
    "UIA_RuntimeIdPropertyId",
    "UIA_IsPasswordPropertyId",
)
"""Identity, geometry and state flags: the fetch before the capability tokens."""
_CACHED_PROPERTIES: tuple[str, ...] = (
    *_BASE_PROPERTIES,
    # what the element can do (packet interaction-model-2026-11-12 §1): pattern availability and
    # pattern state, cached in the same fetch; never a value
    "UIA_IsTogglePatternAvailablePropertyId",
    "UIA_ToggleToggleStatePropertyId",
    "UIA_IsSelectionItemPatternAvailablePropertyId",
    "UIA_SelectionItemIsSelectedPropertyId",
    "UIA_IsExpandCollapsePatternAvailablePropertyId",
    "UIA_ExpandCollapseExpandCollapseStatePropertyId",
    "UIA_IsValuePatternAvailablePropertyId",
    "UIA_ValueIsReadOnlyPropertyId",
    "UIA_IsRangeValuePatternAvailablePropertyId",
)


HEADING_LEVEL_NONE = 80050
"""UIA's HeadingLevel_None; levels 1 to 9 are 80051 to 80059."""
HEADING_LEVEL_1 = 80051
HEADING_LEVEL_9 = 80059
LANDMARK_TYPE_PROPERTY_ID = 30157
"""UIA_LandmarkTypePropertyId (UIAutomationClient.h); probe #266 read it on Chrome 157."""


@dataclass(frozen=True, slots=True)
class Snapshot:
    scope: str
    node_count: int
    elapsed_ms: float
    by_control_type: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class RawNode:
    depth: int
    role: str
    name: str
    automation_id: str
    box: tuple[int, int, int, int]
    offscreen: bool
    enabled: bool = True
    runtime_id: tuple[int, ...] = ()
    secure: bool = False
    """Password field: its value is never read and the line is tagged `secure` (WM-23)."""
    caps: tuple[str, ...] = ()
    """What the element can do, as closed tokens (`steerai.world.capabilities`)."""
    secure_read: bool = True
    """[V2.26] (2): False when IsPassword was not read (the provider does not support it, or
    raised); `secure` then holds UIA's default False, as v1 always saw it."""
    automation_id_read: bool = True
    """[V2.26] (2): False when AutomationId was not read; `automation_id` then holds ""."""


def read_cached[T](
    element: Any,  # Any: a cached comtypes element
    prop: int,
    expected: type[T],
    not_supported: object,
) -> T | None:
    """One cached property, read once with `GetCachedPropertyValueEx(prop, TRUE)`: the value
    when it is of `expected` type, else None (unread).

    ignoreDefaultValue TRUE makes UIA return its reserved not-supported value instead of the
    property's default (Microsoft Learn, IUIAutomationElement::GetCachedPropertyValueEx;
    IUIAutomation::ReservedNotSupportedValue), so a default is never mistaken for a read. Only a
    value of the expected type is a read: the sentinel, None or anything else is not, and a
    bool is never a read int. A provider error is NOT caught: it propagates as v1's
    `CachedIsPassword` did, so `observe` fails instead of v1 seeing a possible password field
    as a plain one."""
    value = element.GetCachedPropertyValueEx(prop, True)
    if value is not_supported or not isinstance(value, expected):
        return None
    if isinstance(value, bool) and expected is not bool:
        return None
    return value


def property_read(
    element: Any, prop: int, not_supported: object, expected: type
) -> bool:  # Any: COM element
    """Whether a cached property holds a value of `expected` type ([V2.26] (2))."""
    return read_cached(element, prop, expected, not_supported) is not None


@dataclass(frozen=True, slots=True)
class TreeSnapshot:
    nodes: list[RawNode]
    fetch_ms: float
    walk_ms: float
    handles: list[Any] = field(default_factory=list)
    """Live cached COM elements, one per node (comtypes has no stubs, hence Any). Act through
    these; they support Current* properties and patterns. Never let them cross a process."""
    caps_read: bool = True
    """False when the fetch with the capability properties raised and the base fetch served:
    no token then means unread, never absent (the live check at resolve decides)."""


class UiaClient:
    """Thin, typed boundary around the COM UI Automation client."""

    def __init__(
        self, *, connection_timeout_ms: int = 5000, transaction_timeout_ms: int = 5000
    ) -> None:
        if sys.platform != "win32":
            raise OSError("UI Automation requires Windows")
        # UIA scales rectangles to the client's DPI awareness; set it before the first COM call.
        self.dpi_per_monitor_v2 = ensure_per_monitor_v2()
        self._uia_module, self._uia = _create_client()
        self._uia.ConnectionTimeout = connection_timeout_ms
        self._uia.TransactionTimeout = transaction_timeout_ms
        self._control_type_names = control_type_names(self._uia_module)
        self._not_supported = self._uia.ReservedNotSupportedValue

    @property
    def connection_timeout_ms(self) -> int:
        return int(self._uia.ConnectionTimeout)

    @property
    def transaction_timeout_ms(self) -> int:
        return int(self._uia.TransactionTimeout)

    def snapshot_desktop_children(self) -> Snapshot:
        root = self._uia.GetRootElement()
        return self._snapshot(root, self._uia_module.TreeScope_Children, "children")

    def snapshot_subtree(self, hwnd: int) -> Snapshot:
        try:
            element = self._uia.ElementFromHandle(hwnd)
        except Exception as exc:  # COMError exists only once comtypes is loaded
            raise OSError(f"no UIA element for hwnd {hwnd:#x}: {exc}") from exc
        return self._snapshot(element, self._uia_module.TreeScope_Subtree, "subtree")

    def cached_tree(self, hwnd: int, properties: Sequence[str] | None = None) -> TreeSnapshot:
        """The full fetch; when a provider raises on the capability properties, the base fetch
        once, marked `caps_read=False` (principal item 1). `properties` is for the cost probe."""
        if properties is not None:
            return self._cached_tree(hwnd, properties, caps=False)
        try:
            return self._cached_tree(hwnd, _CACHED_PROPERTIES, caps=True)
        except OSError:
            tree = self._cached_tree(hwnd, _BASE_PROPERTIES, caps=False)
            return TreeSnapshot(
                nodes=tree.nodes,
                fetch_ms=tree.fetch_ms,
                walk_ms=tree.walk_ms,
                handles=tree.handles,
                caps_read=False,
            )

    def _cached_tree(self, hwnd: int, properties: Sequence[str], *, caps: bool) -> TreeSnapshot:
        """Whole subtree with structure in one cross-process call (BuildUpdatedCache, Subtree).

        Probe 4 spike: ~36 ms for 227 nodes versus ~500 ms for the flat FindAllBuildCache.
        The walk over cached children is in-process and costs ~1 ms. `properties` is for the
        cost probe only (`capabilities_probe --section cost`); the product caches the full set.
        """
        try:
            element = self._uia.ElementFromHandle(hwnd)
        except Exception as exc:  # COMError exists only once comtypes is loaded
            raise OSError(f"no UIA element for hwnd {hwnd:#x}: {exc}") from exc
        cache_request = self._uia.CreateCacheRequest()
        for name in properties:
            cache_request.AddProperty(getattr(self._uia_module, name))
        cache_request.TreeScope = self._uia_module.TreeScope_Subtree
        started = time.perf_counter_ns()
        try:
            root = element.BuildUpdatedCache(cache_request)
        except Exception as exc:  # COMError exists only once comtypes is loaded
            raise OSError(f"uia fetch failed for hwnd {hwnd:#x}: {exc}") from exc
        fetch_ms = (time.perf_counter_ns() - started) / 1_000_000
        started = time.perf_counter_ns()
        nodes: list[RawNode] = []
        handles: list[Any] = []
        self._walk_cached(root, 0, nodes, handles, caps=caps)
        walk_ms = (time.perf_counter_ns() - started) / 1_000_000
        return TreeSnapshot(nodes=nodes, fetch_ms=fetch_ms, walk_ms=walk_ms, handles=handles)

    def _walk_cached(
        self, element: Any, depth: int, out: list[RawNode], handles: list[Any], *, caps: bool
    ) -> None:
        # `element` is a cached COM element; comtypes has no stubs, hence Any.
        rect = element.CachedBoundingRectangle
        type_id = int(element.CachedControlType)
        runtime_id = element.GetCachedPropertyValue(self._uia_module.UIA_RuntimeIdPropertyId)
        role = self._control_type_names.get(type_id, str(type_id))
        # [V2.26] (2): IsPassword and AutomationId are each read once, in place of the Cached*
        # accessors, so knowing read from unread costs no extra call per node
        mod = self._uia_module
        password = read_cached(element, mod.UIA_IsPasswordPropertyId, bool, self._not_supported)
        automation_id = read_cached(
            element, mod.UIA_AutomationIdPropertyId, str, self._not_supported
        )
        out.append(
            RawNode(
                depth=depth,
                role=role,
                name=str(element.CachedName or ""),
                automation_id=automation_id or "",
                box=(int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)),
                offscreen=bool(element.CachedIsOffscreen),
                enabled=bool(element.CachedIsEnabled),
                runtime_id=tuple(int(v) for v in runtime_id) if runtime_id else (),
                secure=bool(password),
                caps=tokens(self._caps(element), role) if caps else (),
                secure_read=password is not None,
                automation_id_read=automation_id is not None,
            )
        )
        handles.append(element)
        try:
            children = element.GetCachedChildren()
            count = int(children.Length)
        except ValueError:  # comtypes raises on a NULL pointer: leaf node
            return
        for index in range(count):
            self._walk_cached(children.GetElement(index), depth + 1, out, handles, caps=caps)

    def _caps(self, element: Any) -> Caps:  # Any: a cached comtypes element
        """The cached pattern facts; a state is read only when its pattern is available: for an
        element without the pattern, GetCachedPropertyValue returns the property's *default*
        value (ToggleState Off, IsSelected false, ExpandCollapseState Collapsed), never an error,
        so the state alone would invent a capability (Microsoft Learn,
        IUIAutomationElement::GetCachedPropertyValueEx)."""
        mod = self._uia_module

        def cached(name: str) -> Any:  # Any: a VARIANT value from comtypes
            return element.GetCachedPropertyValue(getattr(mod, name))

        def flag(name: str) -> bool:
            value = cached(name)
            return isinstance(value, bool | int) and bool(value)

        def number(name: str) -> int | None:
            value = cached(name)
            return int(value) if isinstance(value, int) and not isinstance(value, bool) else None

        def boolean(name: str) -> bool | None:
            value = cached(name)
            return bool(value) if isinstance(value, bool | int) else None

        return Caps(
            toggle=(
                number("UIA_ToggleToggleStatePropertyId")
                if flag("UIA_IsTogglePatternAvailablePropertyId")
                else None
            ),
            selected=(
                boolean("UIA_SelectionItemIsSelectedPropertyId")
                if flag("UIA_IsSelectionItemPatternAvailablePropertyId")
                else None
            ),
            expanded=(
                number("UIA_ExpandCollapseExpandCollapseStatePropertyId")
                if flag("UIA_IsExpandCollapsePatternAvailablePropertyId")
                else None
            ),
            read_only=(
                boolean("UIA_ValueIsReadOnlyPropertyId")
                if flag("UIA_IsValuePatternAvailablePropertyId")
                else None
            ),
            range_value=flag("UIA_IsRangeValuePatternAvailablePropertyId"),
        )

    def bounding_rect(self, hwnd: int) -> tuple[int, int, int, int]:
        """UIA bounding rectangle of the window element, in physical screen pixels."""
        try:
            rect = self._uia.ElementFromHandle(hwnd).CurrentBoundingRectangle
        except Exception as exc:  # COMError exists only once comtypes is loaded
            raise OSError(f"no UIA element for hwnd {hwnd:#x}: {exc}") from exc
        return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)

    def runtime_id_at(self, x: int, y: int) -> tuple[int, ...]:
        """RuntimeId of the UIA element under a screen pixel (`ElementFromPoint`). Off every
        monitor UIA answers the desktop root (measured: RuntimeId (42, <desktop hwnd>)), never
        nothing.
        Hit testing through UIA sees in-window covering (popups, overlays) that the Win32
        root-window check cannot."""
        try:
            element = self._uia.ElementFromPoint(self._uia_module.tagPOINT(x, y))
        except Exception as exc:  # COMError exists only once comtypes is loaded
            raise OSError(f"no UIA element at ({x}, {y}): {exc}") from exc
        if not element:
            return ()
        runtime_id = element.GetRuntimeId()
        return tuple(int(v) for v in runtime_id) if runtime_id else ()

    def address_bar(self, hwnd: int) -> str | None:
        """Chrome's address bar of the window (`steerai.world.address_bar`), None when there is
        no one omnibox out of focus with a value."""
        try:
            return read_address_bar(self._uia, self._uia_module, hwnd)
        except Exception as exc:  # COMError exists only once comtypes is loaded
            raise OSError(f"address bar unreadable: {exc}") from exc

    def document_url(self, hwnd: int) -> DocumentUrl | None:
        """The URL of the window's one top-level Document with its RuntimeId
        (`steerai.world.address_bar`)."""
        try:
            return read_document_url(self._uia, self._uia_module, hwnd)
        except Exception as exc:  # COMError exists only once comtypes is loaded (see #160)
            raise OSError(f"document url unreadable: {exc}") from exc

    def document_url_in(self, snapshot: Any, document_id: int) -> DocumentUrl | None:
        """[V2.7] the URL of `document_id` (the snapshot's top Document) through the snapshot's
        own live handle: one pattern call, never a second search of the tree. `snapshot` is a
        `steerai.world.model.Snapshot` (Any: probes import no world types here). None when the
        handle or its value is gone."""
        try:
            handle = snapshot.handle(document_id)
            pattern = handle.GetCurrentPattern(self._uia_module.UIA_ValuePatternId)
            if not pattern:
                return None
            value = pattern.QueryInterface(self._uia_module.IUIAutomationValuePattern).CurrentValue
            runtime_id = tuple(int(v) for v in (handle.GetRuntimeId() or ()))
        except Exception as exc:  # COMError exists only once comtypes is loaded; SteerError too
            raise OSError(f"document url unreadable through its handle: {exc}") from exc
        if not value or not runtime_id:
            return None
        return DocumentUrl(runtime_id=runtime_id, url=str(value))

    def page_facts(self, hwnd: int) -> PageFacts:
        """V2 step 3b ([V2.5], [V2.13]): the window's AriaRoles, heading levels and nearest
        landmarks by RuntimeId, in one cached subtree fetch of its own, apart from the snapshot
        fetch, which stays as v1 has it. An empty AriaRole or a HeadingLevel of none (80050) is
        left out: absent is not observed, never false (probe #266, Chrome 157)."""
        try:
            return self._facts_below(self._uia.ElementFromHandle(hwnd), f"hwnd {hwnd:#x}")
        except OSError:
            raise
        except Exception as exc:  # COMError exists only once comtypes is loaded
            raise OSError(f"page facts unreadable for hwnd {hwnd:#x}: {exc}") from exc

    def page_facts_in(self, snapshot: Any, document_id: int) -> PageFacts:
        """[V2.28] (a): `page_facts` for the subtree of `document_id` (the snapshot's top
        Document) only, through the snapshot's own handle. A probe's measurement of whether
        scoping the fetch cuts its cost; nothing reads it on a loop path yet. `snapshot` is a
        `steerai.world.model.Snapshot` (Any: probes import no world types here)."""
        try:
            return self._facts_below(snapshot.handle(document_id), f"document {document_id}")
        except OSError:
            raise
        except Exception as exc:  # COMError exists only once comtypes is loaded; SteerError too
            raise OSError(f"page facts unreadable for document {document_id}: {exc}") from exc

    def _facts_below(self, element: Any, what: str) -> PageFacts:  # Any: COM element
        try:
            cache_request = self._uia.CreateCacheRequest()
            for prop in (
                self._uia_module.UIA_RuntimeIdPropertyId,
                self._uia_module.UIA_AriaRolePropertyId,
                self._uia_module.UIA_HeadingLevelPropertyId,
                LANDMARK_TYPE_PROPERTY_ID,
            ):
                cache_request.AddProperty(prop)
            cache_request.TreeScope = self._uia_module.TreeScope_Subtree
            root = element.BuildUpdatedCache(cache_request)
        except Exception as exc:  # COMError exists only once comtypes is loaded
            raise OSError(f"page facts unreadable for {what}: {exc}") from exc
        roles: dict[tuple[int, ...], str] = {}
        headings: dict[tuple[int, ...], int] = {}
        nodes: list[tuple[tuple[int, ...], tuple[int, ...] | None, int | None]] = []
        pending: list[tuple[Any, tuple[int, ...] | None]] = [(root, None)]  # Any: COM node
        while pending:
            node, parent = pending.pop()
            runtime_id = node.GetCachedPropertyValue(self._uia_module.UIA_RuntimeIdPropertyId)
            key = tuple(int(v) for v in runtime_id) if runtime_id else ()
            if key:
                role = node.GetCachedPropertyValue(self._uia_module.UIA_AriaRolePropertyId)
                if role:
                    roles[key] = str(role)
                level = node.GetCachedPropertyValue(self._uia_module.UIA_HeadingLevelPropertyId)
                if isinstance(level, int) and HEADING_LEVEL_1 <= level <= HEADING_LEVEL_9:
                    headings[key] = level - HEADING_LEVEL_NONE
                code = node.GetCachedPropertyValue(LANDMARK_TYPE_PROPERTY_ID)
                nodes.append((key, parent, code if isinstance(code, int) else None))
            try:
                children = node.GetCachedChildren()
                count = int(children.Length)
            except ValueError:  # comtypes raises on a NULL pointer: leaf node
                continue
            above = key or parent
            pending.extend((children.GetElement(i), above) for i in range(count))
        return PageFacts(roles=roles, headings=headings, landmarks=nearest_landmarks(nodes))

    def raw_parent_runtime_id(self, element: Any) -> tuple[int, ...]:  # Any: a COM element
        """RuntimeId of the element's parent in the raw view (`RawViewWalker`, the unfiltered
        tree), empty when it has none. A COM failure is raised as it is (the caller maps it)."""
        parent = self._uia.RawViewWalker.GetParentElement(element)
        if not parent:
            return ()
        runtime_id = parent.GetRuntimeId()
        return tuple(int(v) for v in runtime_id) if runtime_id else ()

    def cached_properties(self, element: Any, property_ids: Sequence[int]) -> Any:  # Any: COM
        """`element` with `property_ids` cached in one cross-process call (`BuildUpdatedCache`,
        `TreeScope_Element`), read after with `GetCachedPropertyValue(Ex)`. A COM failure is
        raised as it is (the caller maps it)."""
        request = self._uia.CreateCacheRequest()
        for prop in property_ids:
            request.AddProperty(prop)
        request.TreeScope = self._uia_module.TreeScope_Element
        return element.BuildUpdatedCache(request)

    def focused_runtime_id(self) -> tuple[int, ...]:
        """RuntimeId of the element with keyboard focus (`GetFocusedElement`), empty when none."""
        try:
            element = self._uia.GetFocusedElement()
        except Exception as exc:  # COMError exists only once comtypes is loaded
            raise OSError(f"no focused UIA element: {exc}") from exc
        if not element:
            return ()
        runtime_id = element.GetRuntimeId()
        return tuple(int(v) for v in runtime_id) if runtime_id else ()

    def focused_facts(self) -> tuple[tuple[int, ...], bool | None]:
        """ONE read of the focused element (v2 packet rev 3.10 (a)): its RuntimeId (empty when
        none) and its IsPassword (None when that read failed), so the two can never describe two
        different elements. A failure to find the element raises OSError."""
        try:
            element = self._uia.GetFocusedElement()
        except Exception as exc:  # COMError exists only once comtypes is loaded
            raise OSError("no focused UIA element") from exc
        if not element:
            return (), None
        try:
            runtime_id = element.GetRuntimeId()
            focus = tuple(int(v) for v in runtime_id) if runtime_id else ()
        except Exception as exc:  # COMError exists only once comtypes is loaded
            raise OSError("focused element unreadable") from exc
        try:
            secure: bool | None = bool(element.CurrentIsPassword)
        except Exception:  # noqa: BLE001 - COMError has no stubs: an unread flag is None
            secure = None
        return focus, secure

    def cached_list_items(self, element: Any, properties: Sequence[int]) -> list[Any]:
        """The ListItems among `element`'s descendants with `properties` cached, in one
        FindAllBuildCache (a ComboBox's options, W4-13). `element` is a COM element (Any); a COM
        failure propagates unchanged so the executor's `classify` reads its HRESULT."""
        cache_request = self._uia.CreateCacheRequest()
        for property_id in properties:
            cache_request.AddProperty(property_id)
        condition = self._uia.CreatePropertyCondition(
            self._uia_module.UIA_ControlTypePropertyId, self._uia_module.UIA_ListItemControlTypeId
        )
        found = element.FindAllBuildCache(
            self._uia_module.TreeScope_Descendants, condition, cache_request
        )
        if not found:
            return []
        return [found.GetElement(index) for index in range(int(found.Length))]

    def _snapshot(self, element: Any, scope: int, scope_name: str) -> Snapshot:
        # `element` is a COM interface pointer; comtypes has no type stubs, hence Any.
        cache_request = self._uia.CreateCacheRequest()
        for name in _CACHED_PROPERTIES:
            cache_request.AddProperty(getattr(self._uia_module, name))
        condition = self._uia.CreateTrueCondition()
        started = time.perf_counter_ns()
        found = element.FindAllBuildCache(scope, condition, cache_request)
        elapsed_ms = (time.perf_counter_ns() - started) / 1_000_000
        count = int(found.Length)
        by_type: dict[str, int] = {}
        for index in range(count):
            type_id = int(found.GetElement(index).CachedControlType)
            name = self._control_type_names.get(type_id, str(type_id))
            by_type[name] = by_type.get(name, 0) + 1
        return Snapshot(
            scope=scope_name, node_count=count, elapsed_ms=elapsed_ms, by_control_type=by_type
        )


def load_uia_module() -> Any:
    """The comtypes-generated `UIAutomationClient` module (untyped COM, Windows only).

    Sets the MTA flag before comtypes initialises COM on this thread (design 5.6.2), so every
    user of the module, client or executor, goes through here.
    """
    if "comtypes" not in sys.modules:
        sys.coinit_flags = _COINIT_MULTITHREADED  # type: ignore[attr-defined]  # comtypes reads it
    # Lazy imports: comtypes is Windows-only and must not load at module import time.
    import comtypes.client  # noqa: PLC0415

    comtypes.client.GetModule("UIAutomationCore.dll")
    from comtypes.gen import UIAutomationClient  # noqa: PLC0415

    return UIAutomationClient


def _create_client() -> tuple[Any, Any]:
    # Returns (generated UIAutomationClient module, IUIAutomation2 instance); both untyped COM.
    import comtypes.client  # noqa: PLC0415

    UIAutomationClient = load_uia_module()  # noqa: N806 - module name
    client = comtypes.client.CreateObject(
        UIAutomationClient.CUIAutomation8, interface=UIAutomationClient.IUIAutomation2
    )
    return UIAutomationClient, client


def control_type_names(uia_module: Any) -> dict[int, str]:
    """UIA control type id -> role name (`UIA_ButtonControlTypeId` -> `Button`)."""
    # `uia_module` is the comtypes-generated module; untyped, hence Any.
    suffix = "ControlTypeId"
    return {
        int(getattr(uia_module, attr)): attr.removeprefix("UIA_").removesuffix(suffix)
        for attr in dir(uia_module)
        if attr.startswith("UIA_") and attr.endswith(suffix)
    }
