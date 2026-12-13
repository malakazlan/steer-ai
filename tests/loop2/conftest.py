"""Shared fixtures for the v2 loop tests."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from steerai.loop2 import form
from steerai.loop2.runner import _Run


@pytest.fixture(autouse=True)
def _cold_form_memo() -> Iterator[None]:
    """#319 review S3-19: every test starts with the risky-reading memo empty, so no test passes
    on a reading a previous one left behind."""
    form.clear_memo()
    yield
    form.clear_memo()


@pytest.fixture
def injects_fault() -> None:
    """Requested by a test that injects an internal fault on purpose (`no_internal_fault`)."""


@pytest.fixture(autouse=True)
def no_internal_fault(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    """[V2.196] (2), [V2.205] (DW-07): the catch-all after a held send's reads ends any fault
    not proven, counted as `gate_internal`; right at run time, it would let a programming error
    of our own pass a test as a not-proven ending. So every run any v2 loop test makes must
    count no internal fault, unless the test requests `injects_fault`."""
    runs: list[_Run] = []
    made = _Run.__init__

    def kept(self: _Run, *args: Any, **kw: Any) -> None:  # Any: `_Run`'s own signature
        made(self, *args, **kw)
        runs.append(self)

    monkeypatch.setattr(_Run, "__init__", kept)
    yield
    if "injects_fault" not in request.fixturenames:
        assert [run.step4.gate_internal for run in runs] == [0] * len(runs)
