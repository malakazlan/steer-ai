"""Packet 4c.4 C2, [V2.99] (3): the send invariant is made impossible to skip, not only tested.
The risk router `_Run._route` takes only a `_Classified`, built only by `_Run._classify` (which
runs `consent.commit_refusal` at step 4); `_route` is the only caller of the dispatch and of the
consent pass. A raw action cannot be routed."""

from __future__ import annotations

import ast
import inspect

from steerai.loop2 import runner


def _calls_by_function() -> dict[str, list[str]]:
    """Each call's name (a plain name or an attribute) by the `_Run` method or function it sits
    in."""
    tree = ast.parse(inspect.getsource(runner))
    found: dict[str, list[str]] = {}
    for fn in ast.walk(tree):
        if not isinstance(fn, ast.FunctionDef):
            continue
        for node in ast.walk(fn):
            if isinstance(node, ast.Call):
                func = node.func
                name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
                found.setdefault(name, []).append(fn.name)
    return found


def _owners(name: str) -> set[str]:
    return set(_calls_by_function().get(name, []))


def test_only_route_builds_a_dispatch_and_dispatches() -> None:
    assert _owners("Dispatch") == {"_route"}
    assert _owners("_dispatch") == {"_route"}


def test_only_classify_builds_a_classified_action_and_runs_the_commit_refusal() -> None:
    assert _owners("_Classified") == {"_classify"}
    assert _owners("commit_refusal") == {"_classify"}


def test_route_is_reached_only_from_one_after_classify() -> None:
    assert _owners("_route") == {"_one"}
    assert _owners("_classify") == {"_one"}


def test_the_consent_pass_is_called_from_route_alone() -> None:
    """4c.4c2 wires it; until then no function calls it."""
    assert _owners("gate_pass") <= {"_route"}


def test_route_takes_a_classified_action_only() -> None:
    params = inspect.signature(runner._Run._route).parameters
    assert params["classified"].annotation in ("_Classified", runner._Classified)
    assert runner._Classified.__dataclass_params__.frozen  # type: ignore[attr-defined]
