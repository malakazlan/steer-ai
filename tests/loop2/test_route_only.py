"""Packet 4c.4 C2, [V2.99] (3): the send invariant is made impossible to skip, not only tested.
The risk router `_Run._route` takes only a `_Classified`, built only by `_Run._classify` (which
runs `consent.commit_refusal` at step 4); `_route` is the only caller of the dispatch, and the
dispatch the only caller of the consent pass and of the act. A raw action cannot be routed."""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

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
    # packet c2b O12, [V2.136] Q2: the gated send's recompute classifies again; it routes
    # nothing (it rebuilds the request the gate compares)
    assert _owners("_classify") == {"_one", "_recompute"}


def test_the_consent_pass_is_called_from_dispatch_alone() -> None:
    """Packet c2b O5, E2: one runner method calls the gate pass: `_dispatch`, which `_route`
    alone calls with a classified declared send; its dispatch callable is a lambda there."""
    assert _owners("gate_pass") == {"_dispatch"}
    assert _owners("_after_act") == {"_dispatch"}


def test_route_takes_a_classified_action_only() -> None:
    params = inspect.signature(runner._Run._route).parameters
    assert params["classified"].annotation in ("_Classified", runner._Classified)
    assert runner._Classified.__dataclass_params__.frozen  # type: ignore[attr-defined]


LOOP2 = Path(runner.__file__).resolve().parent
PROBE_EXCLUSIONS = frozenset({"choose_probe.py"})
"""[V2.116] GR-24: modules that drive the act port themselves, outside the loop, by design: the
choose probe sends its own `Dispatch` through `Ports.act` (an observe-and-act probe, never a
task). Any other module that builds a `Dispatch` or calls `ports.act` fails here."""


def _package_calls() -> list[tuple[str, str, str]]:
    """Every (module, enclosing function, call) in loop2 for `Dispatch(...)` and `*.ports.act`."""
    found: list[tuple[str, str, str]] = []
    for path in sorted(LOOP2.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for fn in ast.walk(tree):
            if not isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for node in ast.walk(fn):
                if not isinstance(node, ast.Call):
                    continue
                func = node.func
                if isinstance(func, ast.Name) and func.id == "Dispatch":
                    found.append((path.name, fn.name, "Dispatch"))
                if (
                    isinstance(func, ast.Attribute)
                    and func.attr == "act"
                    and isinstance(func.value, ast.Attribute)
                    and func.value.attr == "ports"
                ):
                    found.append((path.name, fn.name, "ports.act"))
    return found


def test_across_loop2_only_route_builds_a_dispatch_and_only_act_calls_the_port() -> None:
    calls = {(m, f, c) for m, f, c in _package_calls() if m not in PROBE_EXCLUSIONS}
    assert calls == {("runner.py", "_route", "Dispatch"), ("runner.py", "_act", "ports.act")}


def test_the_act_port_is_reached_only_through_dispatch() -> None:
    assert _owners("_act") == {"_dispatch"}
    assert _owners("_dispatch") == {"_route"}


def test_the_probe_exclusions_are_still_real() -> None:
    probes = {m for m, _f, _c in _package_calls() if m in PROBE_EXCLUSIONS}
    assert probes == PROBE_EXCLUSIONS


def test_the_gated_dispatch_takes_a_classified_action_only() -> None:
    """Packet c2b O5: a raw `ActionDoc` cannot reach the gate pass: the dispatch's gate is the
    classified action `_route` was given."""
    params = inspect.signature(runner._Run._dispatch).parameters
    assert params["gate"].annotation in ("_Classified | None", runner._Classified | None)
