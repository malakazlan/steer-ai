"""P9, the affordance store's cost (step-5 design section 5, P9; section 8: "Cache lookup and
validation < 20 ms: the affordance lookup"): `ENTRIES` entries learned into a throwaway store in
a temporary folder, then `P9_LOOKUPS` lookups timed one by one (the HMAC file name, the read, the
DPAPI decrypt and the decode, as `Store.lookup` does them). The folder is removed afterwards;
Steer's own store folder is never touched. Only the timings leave.
"""

from __future__ import annotations

import shutil
import tempfile
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Final

from steerai.action.dispositions import Delivery
from steerai.loop2.act_types import RungRecord
from steerai.loop2.affordances import AffordanceKey, AffordanceParams, Protect, Store
from steerai.loop2.ladder_probes.probe import P9_LOOKUPS

ENTRIES: Final = 50
"""Entries in the measured store (a guard: the design's AFFORDANCE_MAX is unmeasured)."""
TTL_DAYS: Final = 30
"""The design's guard (section 3.4); no entry ages during the probe."""
_ROLES: Final = ("Button", "CheckBox", "ListItem", "TreeItem", "Hyperlink")


def _keys() -> list[AffordanceKey]:
    """`ENTRIES` distinct keys under the probe's own made-up host (`.test` is reserved)."""
    return [
        AffordanceKey("host", f"p{n}.ladder-probe.test", _ROLES[n % 5], "-", (), "set_toggle")
        for n in range(ENTRIES)
    ]


_TEACHES: Final = RungRecord(
    rung="TOG",
    risk="R1",
    delivery=Delivery.DELIVERED_VERIFIED,
    read_back=True,
    classes=frozenset(),
    tokens=frozenset(),
    unread=frozenset(),
    aim=None,
    outcome="verified",
)


def measure(  # noqa: PLR0913 - the store's edges, injected
    root: Path,
    *,
    protect: Protect,
    unprotect: Protect,
    lookups: int = P9_LOOKUPS,
    clock: Callable[[], float] = time.time,
    timer: Callable[[], float] = time.perf_counter,
) -> dict[str, Any]:  # Any: JSON
    store = Store(
        root=root,
        protect=protect,
        unprotect=unprotect,
        clock=clock,
        params=AffordanceParams(ttl_days=TTL_DAYS, max_entries=ENTRIES + 1),
    )
    keys = _keys()
    for key in keys:
        store.learn(key, [_TEACHES], risk="R1")
    samples: list[float] = []
    hits = 0
    for n in range(lookups):
        key = keys[n % len(keys)]
        start = timer()
        entry = store.lookup(key, risk="R1")
        samples.append((timer() - start) * 1000)
        hits += entry is not None
    return {"lookup_ms": samples, "hits": hits, "entries": len(keys)}


def p9(_state: Mapping[str, Any]) -> Mapping[str, object]:  # Any: JSON
    """The probe's executor: a temporary folder, DPAPI as the store uses it, then removed."""
    from steerai.platform import dpapi  # noqa: PLC0415 - Windows only

    folder = Path(tempfile.mkdtemp(prefix="steer-p9-"))
    try:
        return measure(folder / "store", protect=dpapi.protect, unprotect=dpapi.unprotect)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
