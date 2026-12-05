"""[V2.93] Q7: the write-ahead and the acting write together, p95 under 100 ms on the laptop,
measured on at least 200 samples with DPAPI and every fsync in place. Opt-in:
`pytest tests/probes/test_wal_latency.py -m "windows and probe" -s`."""

from __future__ import annotations

import statistics
import sys
import time
from pathlib import Path

import pytest

from steerai.loop2.wal import V2Ledger, start
from steerai.orchestrator.contracts import GateDecision
from steerai.world.elements import Element
from tests.loop2.world_fakes import SEND, act, element, snapshot

pytestmark = [pytest.mark.windows, pytest.mark.probe]

SAMPLES = 200
BAR_MS = 100.0
NODES = 460
"""The size of the before snapshot measured for #512 (a heavy page)."""


def _page() -> list[Element]:
    filler = [
        element(100 + i, "Text", f"result line {i} with some words", (9, 100 + i), 1)
        for i in range(NODES - 1)
    ]
    return [SEND, *filler]


def _p95(samples: list[float]) -> float:
    return statistics.quantiles(samples, n=100, method="inclusive")[94]


def test_write_ahead_and_acting_p95_is_under_the_bar(tmp_path: Path) -> None:
    opened = start(tmp_path, "latency")
    assert isinstance(opened, V2Ledger)
    before = snapshot(_page())
    key = opened.key_for(act("click", target=SEND.id), SEND, text=None)
    together: list[float] = []
    try:
        for i in range(SAMPLES):
            yes = GateDecision(decision_id=f"d-{i:012d}", action_key=key, outcome="confirm")
            t0 = time.perf_counter()
            record = opened.write_ahead(
                action_key=key,
                subgoal="s1",
                verb="click",
                role="Button",
                before=before,
                decision=yes,
                kind="commit",
                content=None,
            )
            acting = opened.mark_acting(record)
            together.append((time.perf_counter() - t0) * 1000)
            opened.close_record(acting, "delivered_verified")
    finally:
        opened.close()
    p50, p95 = statistics.median(together), _p95(together)
    sys.stdout.write(
        f"\nwal latency n={len(together)} nodes={NODES}: p50 {p50:.1f} ms, p95 {p95:.1f} ms, "
        f"max {max(together):.1f} ms\n"
    )
    assert len(together) >= SAMPLES
    assert p95 < BAR_MS
