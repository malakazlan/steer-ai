"""[V2.208] (1): the command line's post-parse entry (`run_parsed`), which the Layer B probe calls
in process, and the one seam it needs (`V2Deps.wrap_ports`, set by no flag). `main` is the
parse and then that entry, so a parsed run and a command-line run are the same run."""

from __future__ import annotations

import dataclasses
import io
from pathlib import Path

import pytest

from steerai.loop2 import cli
from steerai.loop2.loop import ActResult, Dispatch, Ports
from tests.loop2.test_cli_v2 import WHERE, Run
from tests.loop2.world_fakes import GO


@pytest.fixture(autouse=True)
def _localappdata(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))


def _argv(run: Run) -> list[str]:
    return [*WHERE, "--price-file", str(run.price), "--trace", str(run.trace)]


def test_main_is_the_parse_then_the_post_parse_entry(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    by_main = Run(tmp_path / "a")
    code = by_main()
    by_entry = Run(tmp_path / "b")
    options = cli.parse_v2(_argv(by_entry))
    parsed = cli.run_parsed(
        options, deps=by_entry.deps, stdout=by_entry.stdout, stderr=by_entry.stderr
    )
    assert parsed == code
    assert by_entry.result()["status"] == by_main.result()["status"] == "cannot"


def test_the_entry_refuses_step_4_while_it_is_not_ready(tmp_path: Path) -> None:
    run = Run(tmp_path)
    run.ready = False
    options = dataclasses.replace(cli.parse_v2(_argv(run)), step=4)
    assert cli.run_parsed(options, deps=run.deps, stdout=run.stdout, stderr=run.stderr) != 0
    assert run.result()["detail"] == "loop_v2_not_ready"


def test_wrap_ports_sees_the_ports_the_task_runs_on(tmp_path: Path) -> None:
    run = Run(tmp_path)
    run.platform.click_named = GO.name
    acted: list[str] = []

    def wrap(ports: Ports) -> Ports:
        def act(dispatch: Dispatch) -> ActResult:
            acted.append(dispatch.name)
            return ports.act(dispatch)

        return dataclasses.replace(ports, act=act)

    deps = dataclasses.replace(run.deps, wrap_ports=wrap)
    options = cli.parse_v2(_argv(run))
    cli.run_parsed(options, deps=deps, stdout=run.stdout, stderr=io.StringIO())
    assert acted == [GO.name]


def test_no_flag_sets_the_seam() -> None:
    assert cli.V2Deps.__dataclass_fields__["wrap_ports"].default is None
    assert "wrap" not in cli.parse_v2.__code__.co_names
