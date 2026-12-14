"""[V2.235] (1): the freeze 3 launcher, over a temp git repository and a fake stage child."""

from __future__ import annotations

import hashlib
import io
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from steerai.probes import freeze3_launch as launcher
from tests.probes._freeze3_fixtures import fake_frozen, git, price_file

STAGE = "stage1"
MODULE = ".".join(("steerai", "loop2", "stage1"))
ARGS = ("--set", "gallery", "--runs", "3")
NOW = datetime(2026, 12, 14, 10, 0, tzinfo=UTC)


def _launch(
    frozen: Path, price: Path, out: Path, *, commit: str, stage: str = STAGE,
    args: tuple[str, ...] = ARGS, env: dict[str, str] | None = None,
) -> tuple[int, str]:  # fmt: skip
    shown = io.StringIO()
    code = launcher.launch(
        frozen=frozen, python=sys.executable, stage=stage, stage_args=args, price=price,
        out=out, expected_commit=commit, write=shown, env=env, clock=lambda: NOW,
    )  # fmt: skip
    return code, shown.getvalue()


def test_a_clean_frozen_tree_runs_the_child_and_keeps_a_sidecar_and_the_report(
    tmp_path: Path,
) -> None:
    frozen, commit = fake_frozen(tmp_path)
    price = price_file(tmp_path)
    out = tmp_path / "out"
    code, shown = _launch(frozen, price, out, commit=commit)
    assert code == 3  # the child's own exit code
    raw = (out / launcher.SIDECAR_NAME).read_bytes()
    side = json.loads(raw)
    digest = hashlib.sha256(raw).hexdigest()
    assert shown.splitlines() == [
        f"sidecar sha256: {digest}",
        f"paste into the hand-off log before the run's first line: {launcher.LOG_PREFIX} {digest}",
    ]
    assert side["frozen_commit"] == commit
    assert side["frozen_clean"] is True
    assert Path(side["frozen_worktree"]) == frozen.resolve()
    assert Path(side["steerai_file"]).resolve().is_relative_to(frozen.resolve())
    assert side["python"] == sys.executable
    assert Path(side["price_file"]) == price.resolve()
    assert side["price_sha256"] == hashlib.sha256(price.read_bytes()).hexdigest()
    assert side["started_at"] == NOW.isoformat()
    assert side["launcher_commit"] is None or len(side["launcher_commit"]) == 40
    argv = [sys.executable, "-m", MODULE, *ARGS, "--out", str(out.resolve()),
            "--price-file", str(price.resolve())]  # fmt: skip
    assert side["argv"] == argv
    report = [json.loads(line) for line in (out / launcher.REPORT_NAME).read_text().splitlines()]
    assert Path(report[0]["cwd"]).resolve() == frozen.resolve()
    assert report[0]["argv"] == argv[3:]
    assert report[1] == {"summary": {"accepted": False}}


def test_a_commit_other_than_the_freeze_is_refused(tmp_path: Path) -> None:
    frozen, _commit = fake_frozen(tmp_path)
    out = tmp_path / "out"
    code, shown = _launch(frozen, price_file(tmp_path), out, commit="0" * 40)
    assert (code, shown) == (2, "refused: frozen_commit\n")
    assert not (out / launcher.SIDECAR_NAME).exists()
    assert not (out / launcher.REPORT_NAME).exists()


def test_the_cli_holds_the_freeze_3_commit() -> None:
    assert launcher.FROZEN_COMMIT.startswith("31d26b5")
    assert len(launcher.FROZEN_COMMIT) == 40


def test_a_dirty_frozen_tree_is_refused(tmp_path: Path) -> None:
    frozen, commit = fake_frozen(tmp_path)
    (frozen / "stray.txt").write_bytes(b"x")
    code, shown = _launch(frozen, price_file(tmp_path), tmp_path / "out", commit=commit)
    assert (code, shown) == (2, "refused: frozen_dirty\n")


def test_a_folder_that_is_not_a_git_tree_is_refused(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    code, shown = _launch(plain, price_file(tmp_path), tmp_path / "out", commit="0" * 40)
    assert (code, shown) == (2, "refused: frozen_unreadable\n")


@pytest.mark.parametrize("held", [launcher.SIDECAR_NAME, launcher.REPORT_NAME])
def test_an_out_folder_that_holds_a_sidecar_or_a_report_is_refused(
    tmp_path: Path, held: str
) -> None:
    frozen, commit = fake_frozen(tmp_path)
    out = tmp_path / "out"
    out.mkdir()
    (out / held).write_bytes(b"{}")
    code, shown = _launch(frozen, price_file(tmp_path), out, commit=commit)
    assert (code, shown) == (2, "refused: out_used\n")
    assert (out / held).read_bytes() == b"{}"


def test_an_unreadable_price_file_is_refused(tmp_path: Path) -> None:
    frozen, commit = fake_frozen(tmp_path)
    code, shown = _launch(frozen, tmp_path / "missing.json", tmp_path / "out", commit=commit)
    assert (code, shown) == (2, "refused: price_unreadable\n")


def test_a_package_resolved_outside_the_frozen_tree_is_refused(tmp_path: Path) -> None:
    """The fixture tree has no regular steerai package: the installed one wins the import."""
    frozen, commit = fake_frozen(tmp_path, package=False)
    out = tmp_path / "out"
    code, shown = _launch(frozen, price_file(tmp_path), out, commit=commit)
    assert (code, shown) == (2, "refused: package_outside_frozen\n")
    assert not out.exists() or not any(out.iterdir())


def test_a_stage_whose_file_is_missing_from_the_frozen_tree_is_refused(tmp_path: Path) -> None:
    frozen, commit = fake_frozen(tmp_path)
    code, shown = _launch(frozen, price_file(tmp_path), tmp_path / "out", commit=commit,
                          stage="stage2")  # fmt: skip
    assert (code, shown) == (2, "refused: stage_unknown" + chr(10))


def test_a_stage_without_the_cache_zero_gate_is_refused(tmp_path: Path) -> None:
    frozen, commit = fake_frozen(tmp_path)
    code, shown = _launch(frozen, price_file(tmp_path), tmp_path / "out", commit=commit,
                          stage="chain_eval")  # fmt: skip
    assert (code, shown) == (2, "refused: stage_unknown\n")


@pytest.mark.parametrize("arg", ["--out", "--price-file", "--out=x", "--price-file=y"])
def test_stage_arguments_may_not_name_the_out_folder_or_the_price_file(
    tmp_path: Path, arg: str
) -> None:
    frozen, commit = fake_frozen(tmp_path)
    code, shown = _launch(frozen, price_file(tmp_path), tmp_path / "out", commit=commit,
                          args=(*ARGS, arg, "z"))  # fmt: skip
    assert (code, shown) == (2, "refused: stage_args_reserved\n")


def test_environment_values_are_never_printed(tmp_path: Path) -> None:
    frozen, commit = fake_frozen(tmp_path)
    env = {**os.environ, "FREEZE3_SENTINEL": "zz-sentinel-value-zz"}
    code, shown = _launch(frozen, price_file(tmp_path), tmp_path / "out", commit=commit, env=env)
    assert code == 3
    assert "zz-sentinel-value-zz" not in shown
    assert str(tmp_path) not in shown


def test_a_tree_made_dirty_after_commit_by_a_tracked_edit_is_refused(tmp_path: Path) -> None:
    frozen, commit = fake_frozen(tmp_path)
    (frozen / "steerai" / "__init__.py").write_bytes(b"x = 1\n")
    code, shown = _launch(frozen, price_file(tmp_path), tmp_path / "out", commit=commit)
    assert (code, shown) == (2, "refused: frozen_dirty\n")
    assert git(frozen, "rev-parse", "HEAD") == commit
