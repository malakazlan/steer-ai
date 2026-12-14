"""`SESSION_SET` ([V2.234] (4)): every entry names a real constant that still holds its recorded
pre-session value, and none may still hold it at G2 (#616)."""

from __future__ import annotations

import ast
import importlib
from pathlib import Path

import pytest

from steerai.loop2 import session_set
from steerai.loop2.session_set import SESSION_SET

PROBES = frozenset({"P1", "P3h", "P10", "P12", "P13", "P14"})


def _value(path: str) -> object:
    module, _, name = path.rpartition(".")
    return getattr(importlib.import_module(module), name)


@pytest.mark.parametrize("entry", SESSION_SET, ids=lambda e: e.path)
def test_every_entry_resolves_and_still_holds_its_pre_session_value(
    entry: session_set.SessionValue,
) -> None:
    assert entry.probe in PROBES
    value = _value(entry.path)
    assert type(value) is type(entry.pre_session)
    assert value == entry.pre_session


def test_the_entries_are_unique_and_the_module_imports_none_of_them() -> None:
    assert len({e.path for e in SESSION_SET}) == len(SESSION_SET)
    tree = ast.parse(Path(session_set.__file__).read_text(encoding="utf-8"))
    imported = {
        node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
    } | {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    assert imported <= {"__future__", "dataclasses", "typing"}


@pytest.mark.xfail(strict=True, reason="#616: G2 sets every session value from its probe")
def test_no_entry_still_holds_its_pre_session_value() -> None:
    left = [e.path for e in SESSION_SET if _value(e.path) == e.pre_session]
    assert not left, left
