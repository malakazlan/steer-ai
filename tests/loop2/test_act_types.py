"""Step 5 PR 5.T: the shared literals and `RungRecord` match the design's 3.5 exactly."""

import ast
import dataclasses
import typing
from pathlib import Path

import pytest

from steerai.action.dispositions import Delivery
from steerai.loop2 import act_types
from steerai.loop2.act_types import (
    SENT_OUTCOMES,
    AimToken,
    ExpandState,
    Intent,
    PatternName,
    Rung,
    RungOutcome,
    RungRecord,
)
from steerai.orchestrator.contracts import Risk
from steerai.world.effects import EffectClass, Token, Unread

LOOP2 = Path(act_types.__file__).parent
SOURCE = Path(act_types.__file__).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("alias", "members"),
    [
        (Intent, ("activate", "set_toggle", "select_item", "expand", "pick_option", "focus")),
        (
            Rung,
            ("INV", "ROW", "CLK", "ENT", "TOG", "SPC", "SEL", "EXP", "KEY", "CHO", "SFO", "SIV"),
        ),
        (AimToken, ("label", "scan", "inset", "centre")),
        (
            RungOutcome,
            (
                "verified",
                "already",
                "read_false",
                "read_unread",
                "no_effect",
                "effect",
                "uncertain",
                "not_sent",
                "aim_refused",
                "rating_refused",
                "stopped",
            ),
        ),
        (
            PatternName,
            ("invoke", "toggle", "selection_item", "expand_collapse", "range_value", "value"),
        ),
        (ExpandState, ("collapsed", "expanded", "partial", "leaf")),
    ],
)
def test_closed_sets_hold_exactly_the_design_members(
    alias: object, members: tuple[str, ...]
) -> None:
    assert typing.get_origin(alias) is typing.Literal
    assert typing.get_args(alias) == members


def test_sent_outcomes_are_the_records_that_reached_the_screen() -> None:
    assert (
        frozenset({"verified", "read_false", "read_unread", "no_effect", "effect", "uncertain"})
        == SENT_OUTCOMES
    )
    assert set(typing.get_args(RungOutcome)) >= SENT_OUTCOMES


def test_rung_record_fields_are_exact_and_typed() -> None:
    hints = typing.get_type_hints(RungRecord)
    assert [f.name for f in dataclasses.fields(RungRecord)] == [
        "rung",
        "risk",
        "delivery",
        "read_back",
        "classes",
        "tokens",
        "unread",
        "aim",
        "outcome",
    ]
    assert hints == {
        "rung": Rung,
        "risk": Risk,
        "delivery": Delivery | None,
        "read_back": bool | None,
        "classes": frozenset[EffectClass],
        "tokens": frozenset[Token],
        "unread": frozenset[Unread],
        "aim": AimToken | None,
        "outcome": RungOutcome,
    }


def _record() -> RungRecord:
    return RungRecord(
        rung="CLK",
        risk="R0",
        delivery=None,
        read_back=None,
        classes=frozenset(),
        tokens=frozenset(),
        unread=frozenset(),
        aim=None,
        outcome="aim_refused",
    )


def test_rung_record_is_frozen_and_slotted() -> None:
    record = _record()
    with pytest.raises(dataclasses.FrozenInstanceError):
        record.rung = "INV"  # type: ignore[misc]  # the assignment must be refused at runtime
    assert not hasattr(record, "__dict__")
    assert record == _record()
    assert hash(record) == hash(_record())


def test_module_holds_types_only() -> None:
    tree = ast.parse(SOURCE)
    assert not [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)]
    classes = [n.name for n in tree.body if isinstance(n, ast.ClassDef)]
    assert classes == ["RungRecord"]


def test_no_app_host_or_browser_literal_in_act_types() -> None:
    """V2 rules: no site, app or browser names. Every string constant is checked."""
    banned = (
        "chrome",
        "chromium",
        "edge",
        "firefox",
        "msedge",
        "notepad",
        "wordpad",
        "calc",
        "explorer",
        "google",
        "gmail",
        "amazon",
        "http",
        "www",
        ".com",
        ".exe",
    )
    strings = [
        n.value.casefold()
        for n in ast.walk(ast.parse(SOURCE))
        if isinstance(n, ast.Constant) and isinstance(n.value, str)
    ]
    assert strings
    assert not [(s, b) for s in strings for b in banned if b in s]


def test_nothing_else_in_loop2_imports_act_types_yet() -> None:
    """Steps 3 and 4 cannot change: no loop2 module but the ladder (5.1), the aim (5.2) and the
    affordance store (5.3) refers to it. The
    one exception is `ready()`'s stub-registry import, which #355 requires of every module."""
    users = []
    for path in sorted(LOOP2.rglob("*.py")):
        if path.name in ("act_types.py", "ladder.py", "aim.py", "affordances.py", "__init__.py"):
            continue
        if "ladder_probes" in path.parts:  # the step 5 probes, which nothing imports (5.0)
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names: list[str] = []
            if isinstance(node, ast.ImportFrom):
                names = [node.module or "", *(a.name for a in node.names)]
            elif isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            if any(n.split(".")[-1] == "act_types" for n in names):
                users.append(path.name)
    assert users == []
