"""Packet 4c.4 G1: step 3's runner is byte-identical while step 4 is wired beside it.

Pinned on main 9904cea, before any 4c.4 change: the sha256 of each fake-world runner scenario's
redacted `TaskOutcome`, its turn-trace records and the final audit's proof lines. The scenarios
are the ones `test_runner.py` runs, plus two that end done (from `test_audit_2.py`), so the
audit's proof lines are pinned too; #524 review added a step-limit refusal and a state close,
pinned on main 40b8c47. A 4c.4 change that moves a hash is a step 3 change: it is
stopped and reported, never re-pinned. A second test makes the step 4 entry points (the consent
pass, the commit refusal, the content check, the write-ahead start) raise and runs the same
scenarios: step 3 reaches none of them. `test_step3_pins.py` pins the wording; this file pins the
runner."""

from __future__ import annotations

import dataclasses
import enum
import hashlib
import json
import sys
from collections.abc import Callable, Mapping
from typing import Any

import pytest
from pydantic import BaseModel

from steerai.action.dispositions import Delivery
from steerai.loop2 import act_port, claims, consent, gate_key, gate_ledger, record, runner, wal
from steerai.loop2.decision import Claim, Decision, SubgoalDoc
from steerai.loop2.loop import TaskOutcome
from steerai.loop2.runner import run_task
from tests.loop2.test_navigated import before, page
from tests.loop2.world_fakes import (
    FIELD,
    GO,
    PAGE,
    PASSWORD,
    QUERY_PAGE,
    RESULT,
    World,
    act,
    act_result,
    decision,
    element,
    observed,
    report,
    task,
)


def _target_read() -> World:
    return World([decision(act("click", target=GO.id), first=True)])


def _secure() -> World:
    return World([decision(act("click", target=PASSWORD.id), first=True)])


def _focus_refused() -> World:
    return World(
        [decision(act("click", target=FIELD.id), act("press", key="Enter"), first=True)],
        effects=[report("focus")],
        screen=observed(QUERY_PAGE, focus=GO.runtime_id),
    )


def _not_delivered() -> World:
    return World(
        [decision(act("click", target=GO.id), first=True)],
        results=[act_result("click", Delivery.NOT_DELIVERED)],
    )


def _wall_time() -> World:
    world = World([decision(act("click", target=GO.id), first=True), decision(act("wait"))])
    world.watch_s = 2.5
    return world


def _page_done() -> World:
    subs = [SubgoalDoc(id="s1", desc="results", params={"text": "red shoes"}, closes="page")]
    world = World(
        [Decision(subgoals=subs, actions=[act("type", target=FIELD.id, param="text")])],
        effects=[report("own_value", "url_changed_in_place")],
        screen=dataclasses.replace(before(), focus=FIELD.runtime_id),
    )
    world.after = dataclasses.replace(page([RESULT]), focus=FIELD.runtime_id)
    return world


def _value_done() -> World:
    subs = [SubgoalDoc(id="s1", desc="the field holds it", params={"text": "red shoes"},
                       closes="value", field="unnamed")]  # fmt: skip
    return World(
        [
            Decision(subgoals=subs, actions=[act("type", target=FIELD.id, param="text")]),
            Decision(claims=[Claim(subgoal="s1", kind="value", evidence=[FIELD.id], param="text")]),
        ],
        effects=[report("own_value")],
    )


def _not_in_step_verb() -> World:
    """A verb step 3 does not offer: refused as a step limit on its subgoal (`_step_subgoal`)."""
    return World([decision(act("scroll", target=FIELD.id), first=True)])


BOX = element(42, "CheckBox", "Red shoes", (9, 42), 1)


def _state_done() -> World:
    """A state subgoal closed by a state claim: the audit's `state_read:on` line."""
    subs = [SubgoalDoc(id="s1", desc="ticked", params={"text": "red shoes"}, closes="state",
                       wanted="on")]  # fmt: skip
    claim = Claim(subgoal="s1", kind="state", evidence=[BOX.id], param="text")
    world = World(
        [Decision(subgoals=subs, actions=[act("wait")]), Decision(claims=[claim])],
        screen=observed([*PAGE, BOX]),
    )
    world.states[(BOX.runtime_id, "on")] = True
    return world


SCENARIOS: Mapping[str, Callable[[], World]] = {
    "target_read": _target_read,
    "secure": _secure,
    "focus_refused": _focus_refused,
    "not_delivered": _not_delivered,
    "wall_time": _wall_time,
    "page_done": _page_done,
    "value_done": _value_done,
    "not_in_step_verb": _not_in_step_verb,
    "state_done": _state_done,
}


def _canon(value: object) -> Any:  # noqa: PLR0911 - one return per kind; Any: a JSON value
    """A value as JSON with no order that depends on the hash seed: sets are sorted by their
    members' JSON, mappings by key."""
    if isinstance(value, BaseModel):
        return {"_": type(value).__name__, **_canon(value.model_dump())}
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        fields = {f.name: _canon(getattr(value, f.name)) for f in dataclasses.fields(value)}
        return {"_": type(value).__name__, **fields}
    if isinstance(value, enum.Enum):
        return _canon(value.value)
    if isinstance(value, Mapping):
        return {str(k): _canon(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, (set, frozenset)):
        return sorted((_canon(v) for v in value), key=lambda v: json.dumps(v, sort_keys=True))
    if isinstance(value, (list, tuple)):
        return [_canon(v) for v in value]
    if isinstance(value, float):
        return repr(value)
    if value is None or isinstance(value, (bool, int, str)):
        return value
    raise TypeError(type(value).__name__)


def _sha(value: object) -> str:
    text = json.dumps(_canon(value), sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _run(make: Callable[[], World]) -> tuple[TaskOutcome, list[dict[str, Any]], World]:
    world = make()
    records: list[dict[str, Any]] = []  # Any: JSON values
    ports = dataclasses.replace(world.ports(), turn_trace=lambda r: records.append(dict(r)))
    return run_task(task(), ports), records, world


def _digests(make: Callable[[], World]) -> tuple[str, str, str]:
    outcome, records, world = _run(make)
    return _sha(outcome), _sha(records), _sha([a.proofs for a in world.audits])


# Guards step 3's runner on the fake world, pinned at main 9904cea before 4c.4 (not_in_step_verb
# and state_done at main 40b8c47): (outcome, turn records, audit proof lines). A change here is
# a step 3 change; stop and report, never re-pin.
GOLDEN: Mapping[str, tuple[str, str, str]] = {
    "focus_refused": (
        "05b2b51ce1ab564f4a8802f00a7161611beaa21c0da1cbea64a99f6a541f8b16",
        "d2aa4e94757f714e6a143d5184c0dc51a0dd2ca8df4c14fcd79396d734c36f08",
        "4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945",
    ),
    "not_delivered": (
        "d4bccd119ff68322b398139c9cfb7b51fb01efef680128d490564377cdd1f724",
        "1b86957781a00ea87f01a5f6dc82dd1a9ffbb9b09e6a4493138c6f0f3f88b23e",
        "4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945",
    ),
    "page_done": (
        "84783ef13a4a543583bd0bdd597a349f6ab2057a273d732351d87faf6273c9f3",
        "35740c8df88912b4ada7bdb6c91490e864e9e36eed91fe484fb8ff5643fbef6f",
        "a1e5ac111a3b77ed45e052f9d66566a1ffe663f554ed43fca5c4f6346a5b28f7",
    ),
    "secure": (
        "c339222d51effa982ded5a32e630665e33dbb323795de85844501b28adf7efa0",
        "98f9e722113a4deda0d1028c71e70c25a0c170bd3df9e3d2706ddbcf86bfb1c7",
        "4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945",
    ),
    "target_read": (
        "1eac38a48014de5bfbc095db42fcb15eb74adf693dac0b9f3b16b0049e8c401a",
        "0f76bd73580e11f080317365810d711b51012303ae8aa473577e0a5419a2258f",
        "4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945",
    ),
    "value_done": (
        "84af10b256179544c8278f7de07c1e0658be541f66a11034948712a8869c27e1",
        "9a5d55f78ac67c182f164c9f5df457ba2aeec1cc7d2652e97ed5906b7ffd4280",
        "cd0c2c56fb455ec93c75eccce18ce108724377c16ca64b5b7628fe953f5fe803",
    ),
    "wall_time": (
        "ff0fc6cbbf55c7a763a34d1c14132e138b5cfa3167e75d931ddcf19ff93bce13",
        "b6a36db2a683607c60ae57a213a8aad4aa3c6a186a871210e2877f1bbb89d2fc",
        "4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945",
    ),
    "not_in_step_verb": (
        "9990f6205b9f3ffcbce433d97b913a2d97309ff984a6de58c8da1b783e47c9cd",
        "1d573165a34778b819b06dfeb03cc53810822cc0f019c408ade55acf4ece33a3",
        "4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945",
    ),
    "state_done": (
        "bc4c55350ee55b70b919ea349c38f503aa7f9d04a840aaa73991fb981965be32",
        "a9070e52895929405ff71a9c8a4beead5ea777e34cc630d18e12bf2a111751da",
        "188eb8be313b95ca80b758592d5ffbe242d198a9cde9504711cd6d3945e28563",
    ),
}


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_step_3_runner_scenarios_are_byte_identical(name: str) -> None:
    assert _digests(SCENARIOS[name]) == GOLDEN[name]


STEP_4_ENTRIES = (
    (consent, "gate_pass"),
    (consent, "commit_refusal"),
    (consent, "effective_commit"),
    (claims, "check_content"),
    (wal, "start"),
    (consent, "refusal_kind"),
    (gate_ledger, "GateRecordLedger"),
    (gate_ledger, "DispatchClose"),
    (record, "close_caution"),  # 4c.4c2c
    (record, "caution_state"),
    (record, "kind_admission"),
    (record, "record_unsettled"),
    (gate_key, "GateKeys"),
)
STEP_4_METHODS = (
    (runner._Run, "send_record"),
    (runner._Run, "_before_ask"),
    (runner._Run, "_own_send_type"),
    (runner._Run, "_stripped_risk"),
    (runner._Run, "_text_untracked"),
    (runner._Run, "_conflict_beside"),
    # 4c.4c2b: the declared send's gate pass (packet c2b E1)
    (runner._Run, "_step4_ports"),
    (runner._Run, "_gate_request"),
    (runner._Run, "_gate_steps"),
    (runner._Run, "_recheck"),
    (runner._Run, "_recompute"),
    (runner._Run, "_quiet"),
    (runner._Run, "_goal_check"),
    (runner._Run, "_ask"),
    (runner._Run, "_gate_error"),
    (runner._Run, "_gate_end"),
    (runner._Run, "_gate_refused"),
    (runner._Run, "_close_events"),
    (runner._Run, "_close_sent"),
    (runner._Run, "_count_pass"),
    (runner._Run, "_check_gate_budgets"),
    # 4c.4c2c: the caution asks (packet c2c E1)
    (runner._Run, "_close_caution"),
    (runner._Run, "_editable"),
    (runner._Run, "_draft_raise"),
    (runner._Run, "_foreign_in_scope"),
    (runner._Run, "_text_in_document"),
    (runner._Run, "_list_open"),
    (runner._Run, "_scope_values"),
    (runner._Run, "_own_query"),
    (runner._Run, "_caution_bound"),
    (runner._Run, "_count_close"),
    (runner._Run, "_list_left_open"),
    # 4c.4c2d: the act port's second layer (packet c2d O32, [V2.141] SA-13)
    (runner._Run, "_stopped_before_send"),
    (gate_key.GateKeys, "arm"),
    (gate_key.GateKeys, "take"),
    (gate_key.GateKeys, "returned"),
    (act_port.ActPort, "_take_key"),
    # #549 review ([V2.154], [V2.158])
    (runner._Run, "_input_checked"),
    (runner._Run, "_count_details"),
    (runner._Run, "_unbound_after_arm"),
    (gate_key.GateKeys, "input_after_check"),
    (act_port.ActPort, "_input_since_check"),
    (act_port.ActPort, "_uncertain"),
    # 4c.4d3: the strict send verdict wired in (packet 4c.4d O1)
    (runner._Run, "_judge_sent"),
    (runner._Run, "_sent_verdict"),
    (runner._Run, "_send_proven"),
    (runner._Run, "_send_claim"),
    (runner._Run, "_close_held"),
    (runner._Run, "_sent_already"),
    (runner._Run, "_text_left"),
    (runner._Run, "_send_declared"),
)
"""[V2.116] GR-28: the step 4 path's own methods; a step 3 run reaches none of them."""


def _never(*_args: object, **_kwargs: object) -> None:
    raise AssertionError("a step 4 entry point was reached on a step 3 run")


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_step_3_reaches_no_step_4_entry_point(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every binding of each entry point is replaced, in its own module and in any loaded module
    that imported it by name, so the test still holds once the runner imports them."""
    for module, attr in STEP_4_ENTRIES:
        original = getattr(module, attr)
        for loaded in list(sys.modules.values()):
            if getattr(loaded, "__name__", "").startswith("steerai.") and (
                getattr(loaded, attr, None) is original
            ):
                monkeypatch.setattr(loaded, attr, _never)
    for owner, method in STEP_4_METHODS:
        monkeypatch.setattr(owner, method, _never)
    assert _digests(SCENARIOS[name]) == GOLDEN[name]
