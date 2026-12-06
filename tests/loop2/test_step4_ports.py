"""4c.4c2a O1 ([V2.103] Q15, packet v2-step4c4c2 O1): `Step4Ports` is the final protocol and its
ledger is shaped like the v2 ledger, so a real `wal.V2Ledger` is the port (mypy and at run time)."""

from __future__ import annotations

import dataclasses
import inspect
from pathlib import Path

from steerai.loop2 import loop
from steerai.loop2.loop import Step4Ledger, Step4Ports
from steerai.loop2.wal import V2Ledger
from tests.loop2.step4_fakes import open_ledger

LEDGER_CALLS = (
    "key_for",
    "admit",
    "done_kind",
    "write_ahead",
    "mark_acting",
    "void",
    "close_record",
    "record_for",
    "settle_on_kill",
)


def test_step4_ports_are_the_final_protocol() -> None:
    assert [f.name for f in dataclasses.fields(Step4Ports)] == [
        "ask",
        "goal_check",
        "ledger",
        "raise_window",
        "ask_wait_clock",
        "keys_released",
        "input_since_answer",
        "foreground",
        "same_foreground",
        "read_editable",
        "gate_key",  # c2d O32: the arming side of the act port's key
    ]


def test_the_old_ledger_port_is_gone() -> None:
    assert not hasattr(loop, "LedgerPort")


def test_the_ledger_protocol_names_exactly_the_v2_ledger_calls() -> None:
    members = {n for n in vars(Step4Ledger) if not n.startswith("_")}
    assert members == set(LEDGER_CALLS)


def test_a_v2_ledger_satisfies_the_step4_ledger_protocol(tmp_path: Path) -> None:
    ledger = open_ledger(tmp_path)
    try:
        port: Step4Ledger = ledger  # mypy checks the structure here
        assert isinstance(port, Step4Ledger)
        for name in LEDGER_CALLS:
            wanted = inspect.signature(getattr(Step4Ledger, name))
            got = inspect.signature(getattr(V2Ledger, name))
            assert list(got.parameters.values()) == list(wanted.parameters.values()), name
            assert got.return_annotation == wanted.return_annotation, name
    finally:
        ledger.close()
