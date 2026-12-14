"""Step 6 R1 ([V2.219] (5)): every argument of `messages.create` for the controller, the intake,
the audit and the goal check equals a literal golden copy recorded on main before step 6.

The requests are built through the product's own builders (`make_decide`, `make_intake`,
`make_audit`, `make_goal_check`) on the wording pins' fixed inputs (`wording_pins`), and sent
through the real provider calls (`anthropic_call`, `goal_check_call`) to a fake client that keeps
the keyword arguments. The per-call fences come from `secrets.token_hex`, patched to a fixed
value; the goal check's input is the one fixed row below. With those fixed, every argument is
compared literally: a step 6 change that moves one byte sent to a model fails here."""

from __future__ import annotations

import json
import secrets
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from steerai.loop2 import wording_pins as pins
from steerai.loop2.cache_watch import Role
from steerai.loop2.chain_pages import Page, PageWorld
from steerai.loop2.consent import GoalRow
from steerai.loop2.decide_port import Call, DecideCalls, Reply, TaskGenerations, anthropic_call
from steerai.loop2.loop import AuditView, IntakeView, TurnView
from steerai.loop2.prompt_inputs import (
    GOAL_EFFORT,
    goal_check_call,
    make_audit,
    make_decide,
    make_goal_check,
    make_intake,
)
from steerai.loop2.task import GoalSpan, Step, Subgoal
from steerai.loop2.tiers import FROZEN
from tests.loop2.test_decide_port import WRITE_5M, FakeUsage

GOLDEN = Path(__file__).parent / "golden" / "create_args.json"
GOAL_ROW = GoalRow(
    verb="type",
    commit="none",
    role="Edit",
    name="Full name",
    text="Ada Lovelace",
    text_from="request",
)
"""The goal check's one fixed input: a type of the request's words into a named field."""
_HEX = "0123456789abcdef" * 8


def _fixed_hex(nbytes: int | None = None) -> str:
    """`secrets.token_hex`, fixed: the same hex digits on every call, of the asked length."""
    return _HEX[: 2 * (32 if nbytes is None else nbytes)]


class _Client:
    """A client double whose `messages.create` keeps every call's keyword arguments."""

    def __init__(self, text: str) -> None:
        self.sent: list[dict[str, Any]] = []  # Any: the SDK's keyword arguments, as sent
        self._text = text
        self.messages = self

    def create(self, **kwargs: Any) -> object:  # Any: the SDK's keyword arguments
        self.sent.append(kwargs)
        return SimpleNamespace(
            model=kwargs["model"],  # served by the requested model (R17)
            content=[SimpleNamespace(type="text", text=self._text)],
            stop_reason="end_turn",
            usage=FakeUsage(WRITE_5M),
        )


TIERED: dict[str, bool] = {"on": False}
"""Set by the R1 re-assertion: build every call from `FROZEN`'s tiers, one provider per role
(step 6 §3.3), instead of the provider calls' own defaults."""


def _unrouted(system: list[str], blocks: list[str]) -> Reply:
    raise AssertionError("a tiered call went to the default provider")


def _calls(client: _Client, *, goal: bool = False) -> DecideCalls:
    if TIERED["on"]:
        by_role: dict[Role, Call] = {
            role: anthropic_call(client, model=FROZEN.of(role).model,
                                 effort=FROZEN.of(role).effort)
            for role in ("controller", "intake", "audit")
        }  # fmt: skip
        assert FROZEN.goal_check.effort == GOAL_EFFORT  # the goal call's effort is fixed
        by_role["goal_check"] = goal_check_call(client, model=FROZEN.goal_check.model)
        return DecideCalls(
            _unrouted,
            interrupted=lambda: None,
            generations=TaskGenerations(),
            late_error=lambda _token: None,
            by_role=by_role,
        )
    call = goal_check_call(client) if goal else anthropic_call(client)
    return DecideCalls(
        call,
        interrupted=lambda: None,
        generations=TaskGenerations(),
        late_error=lambda _token: None,
    )


def _subgoals() -> tuple[Subgoal, ...]:
    return (
        Subgoal(id="s1", desc="the name holds it",
                params={"text": GoalSpan.of(pins.GOAL, 5, 17)}, closes="value",
                field="full name"),
        Subgoal(id="s2", desc="Kenya stays selected",
                params={"what": GoalSpan.of(pins.GOAL, 44, 49)}, closes="state",
                wanted="selected"),
    )  # fmt: skip


def _decide(step: Step) -> list[dict[str, Any]]:  # Any: the SDK's keyword arguments
    """The controller's first and later turn on the pins' page, as `wording_pins` renders them."""
    seen = PageWorld(Page.from_spec(pins.PAGE)).observe()
    handles = {e.id: e.id for e in seen.snapshot.elements}
    views = (
        TurnView(observed=seen, log=(), first_turn=True, handles=handles),
        TurnView(observed=seen, log=pins._log(), first_turn=False, handles=handles,
                 subgoals=_subgoals(), proven=frozenset({"s1"}), issued=frozenset({1}),
                 changes="states_unread"),
    )  # fmt: skip
    sent: list[dict[str, Any]] = []  # Any: as above
    for view in views:
        client = _Client('{"stop": "blocked"}')
        make_decide(_calls(client), goal=pins.GOAL, task_fence=pins.TASK_FENCE, step=step)(view)
        sent.extend(client.sent)
    return sent


def _audit(step: Step) -> list[dict[str, Any]]:  # Any: the SDK's keyword arguments
    page = PageWorld(Page.from_spec(pins.PAGE)).observe()
    client = _Client('{"sufficient": true, "reason": "facts_finish_request"}')
    view = AuditView(
        observed=page,
        handles={e.id: e.id for e in page.snapshot.elements},
        proofs=pins.PROOFS,
        words=frozenset({"ada", "lovelace", "kenya"}),
        typed=("Ada Lovelace",),
    )
    make_audit(_calls(client), goal=pins.GOAL, task_fence=pins.TASK_FENCE, step=step)(view)
    return client.sent


def _intake() -> list[dict[str, Any]]:  # Any: the SDK's keyword arguments
    client = _Client('{"outcomes": [{"kind": "field_holds", "named_field": true, "subgoal": 1}]}')
    view = IntakeView(subgoals=pins.INTAKE_LINES)
    make_intake(_calls(client), goal=pins.GOAL, task_fence=pins.TASK_FENCE)(view)
    return client.sent


def _goal_check() -> list[dict[str, Any]]:  # Any: the SDK's keyword arguments
    client = _Client('{"verdicts": [{"n": 1, "verdict": "serves"}]}')
    make_goal_check(_calls(client, goal=True), goal=pins.GOAL)(GOAL_ROW)
    return client.sent


CASES: dict[str, Callable[[], list[dict[str, Any]]]] = {  # Any: the SDK's keyword arguments
    "controller_step3": lambda: _decide(3),
    "controller_step4": lambda: _decide(4),
    "intake": _intake,
    "audit_step3": lambda: _audit(3),
    "audit_step4": lambda: _audit(4),
    "goal_check": _goal_check,
}


def requests(*, tiered: bool = False) -> dict[str, list[dict[str, Any]]]:  # Any: SDK kwargs
    """Every case's `messages.create` keyword arguments, with `secrets.token_hex` fixed; with
    `tiered`, every call built from `FROZEN`'s tiers through a provider per role."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(secrets, "token_hex", _fixed_hex)
        patch.setitem(TIERED, "on", tiered)
        return {name: build() for name, build in CASES.items()}


def render(doc: object) -> bytes:
    """The golden file's exact bytes: sorted keys, LF, UTF-8."""
    return (json.dumps(doc, indent=1, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")


def test_every_messages_create_argument_equals_the_golden_copy() -> None:
    sent = requests()
    assert all(len(calls) >= 1 for calls in sent.values())
    assert sent == json.loads(GOLDEN.read_bytes())
    assert render(sent) == GOLDEN.read_bytes()


def test_the_golden_copy_holds_with_the_frozen_tiers() -> None:
    """Step 6 R1, re-asserted in 6.5: every call built from `FROZEN`, each role on its own
    provider, sends the golden copy byte for byte."""
    sent = requests(tiered=True)
    assert render(sent) == GOLDEN.read_bytes()


def test_the_fences_are_patched_so_the_copy_is_literal() -> None:
    sent = json.dumps(requests())
    assert _fixed_hex(16) in sent  # the audit's screen fence and the controller's
    assert _fixed_hex(4) in sent  # the goal check's tag
    assert requests() == requests()  # nothing left random
