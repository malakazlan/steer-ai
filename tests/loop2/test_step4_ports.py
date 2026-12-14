"""4c.4c2a O1 ([V2.103] Q15, packet v2-step4c4c2 O1): `Step4Ports` is the final protocol and its
ledger is shaped like the v2 ledger, so a real `wal.V2Ledger` is the port (mypy and at run time)."""

from __future__ import annotations

import dataclasses
import inspect
from pathlib import Path

import pytest

from steerai.loop2 import loop
from steerai.loop2.loop import (
    PatternRead,
    RawValueRead,
    ReadPatternFactsPort,
    ReadRawValuePort,
    Step4Ledger,
    Step4Ports,
)
from steerai.loop2.wal import V2Ledger
from steerai.world.effects import ValueFact
from tests.loop2.step4_fakes import gate_for, open_ledger
from tests.loop2.world_fakes import FIELD, GO, World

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
        "read_pattern_facts",  # [V2.171] Q-B, [V2.172] (3): 4c.4d1, nothing calls it yet
        "read_raw_value",  # [V2.172] (2): 4c.4d1, nothing calls it yet
        "prove_keyboard",  # [V2.240] (1): the after-yes keyboard proof
        "gated_act_ended",  # [V2.240] (5): the periodic probe's key-up again
    ]


# ---- [V2.171] Q-B, [V2.172] (2), (3): the two reads the verdict needs (4c.4d1) --------------


def _call_shape(port: type) -> list[tuple[str, object, object]]:
    signature = inspect.signature(port.__call__)
    params = [(p.name, p.kind, p.annotation) for p in signature.parameters.values()]
    return [*params, ("return", None, signature.return_annotation)]


def test_the_pattern_read_takes_one_element_and_may_be_unread_as_a_whole() -> None:
    assert _call_shape(ReadPatternFactsPort) == [
        ("self", inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.empty),
        ("element", inspect.Parameter.POSITIONAL_ONLY, "Element"),
        ("return", None, "PatternRead | None"),
    ]


def test_the_raw_value_read_takes_one_field() -> None:
    assert _call_shape(ReadRawValuePort) == [
        ("self", inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.empty),
        ("element", inspect.Parameter.POSITIONAL_ONLY, "Element"),
        ("return", None, "RawValueRead"),
    ]


def test_a_pattern_read_is_the_five_properties_tri_state_with_the_identity_read_with_them() -> None:
    assert [(f.name, f.type) for f in dataclasses.fields(PatternRead)] == [
        ("role", "str"),
        ("name", "str"),
        ("runtime_id", "tuple[int, ...]"),
        ("invoke", "bool | None"),
        ("toggle", "bool | None"),
        ("selection", "bool | None"),
        ("expand", "bool | None"),
        ("value", "bool | None"),
    ]
    read = PatternRead("Text", "ok", (9, 1), False, None, False, False, None)
    with pytest.raises(dataclasses.FrozenInstanceError):
        read.invoke = True  # type: ignore[misc]  # frozen: the assignment is the test


def test_a_raw_value_read_is_the_raw_empty_fact_and_the_value_fact_of_one_read() -> None:
    assert [(f.name, f.type) for f in dataclasses.fields(RawValueRead)] == [
        ("raw_empty", "bool | None"),
        ("fact", "ValueFact | None"),
        ("role", "str | None"),
        ("name", "str | None"),
        ("runtime_id", "tuple[int, ...] | None"),
    ]
    assert [f.default for f in dataclasses.fields(RawValueRead)][2:] == [None, None, None]
    empty = ValueFact(filled=False, digest="e")
    assert RawValueRead(None, None).raw_empty is None
    assert RawValueRead(False, empty).fact == empty, "a newline alone: not raw-empty, not filled"
    with pytest.raises(ValueError, match="one read"):
        RawValueRead(True, None)
    with pytest.raises(ValueError, match="one read"):
        RawValueRead(None, empty)
    with pytest.raises(ValueError, match="filled"):
        RawValueRead(True, ValueFact(filled=True, digest="x"))


def test_the_fakes_answer_unread_unless_scripted(tmp_path: Path) -> None:
    gate = gate_for(World([]), root=tmp_path)
    ports = gate.ports()
    assert ports.read_pattern_facts(GO) is None
    assert ports.read_raw_value(FIELD) == RawValueRead(None, None)
    bubble = PatternRead("Text", "ok", GO.runtime_id, False, False, False, False, False)
    gate.patterns[GO.runtime_id] = bubble
    gate.raw_values[FIELD.runtime_id] = RawValueRead(True, ValueFact(filled=False, digest="e"))
    assert ports.read_pattern_facts(GO) is bubble
    assert ports.read_raw_value(FIELD).raw_empty is True


def test_the_fake_raw_read_carries_the_elements_identity_unless_scripted(tmp_path: Path) -> None:
    """[V2.196] (3): a value read carries the identity it was read on; the fake reads the
    element it is asked for, or the identity a test scripts (a read on another element)."""
    gate = gate_for(World([]), root=tmp_path)
    empty = RawValueRead(True, ValueFact(filled=False, digest="e"))
    gate.raw_values[FIELD.runtime_id] = empty
    read = gate.ports().read_raw_value(FIELD)
    assert (read.role, read.name, read.runtime_id) == (FIELD.role, FIELD.name, FIELD.runtime_id)
    other = dataclasses.replace(empty, role="Edit", name="other", runtime_id=(9, 99))
    gate.raw_values[FIELD.runtime_id] = other
    assert gate.ports().read_raw_value(FIELD) == other
    assert gate.ports().read_raw_value(GO) == RawValueRead(None, None)


def test_only_the_send_verdict_wiring_reaches_the_two_reads() -> None:
    """4c.4d3: the runner hands the two reads to `send_judge` from `_judge_sent` alone; the
    claims reach neither."""
    from steerai.loop2 import claims, runner  # noqa: PLC0415 - read as source here

    for name in ("read_pattern_facts", "read_raw_value"):
        assert name not in inspect.getsource(claims)
        rest = inspect.getsource(runner).replace(inspect.getsource(runner._Run._judge_sent), "")
        assert name not in rest
        assert name in inspect.getsource(runner._Run._judge_sent)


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
