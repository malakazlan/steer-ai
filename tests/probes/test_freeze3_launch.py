"""[V2.235] (1) as amended by [V2.239]: the two-phase freeze 3 launcher, over a temp git
repository and a fake stage child that leaves one marker line per start."""

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from steerai.probes import freeze3_launch as launcher
from steerai.probes.freeze3_common import FROZEN_COMMIT, REPORT_NAME, SIDECAR_NAME
from tests.probes._freeze3_fixtures import MARKER, MODEL, RATES, fake_frozen, git, price_file

STAGE = "steerai.loop2.stage1"
ARGS = ("--set", "gallery", "--runs", "3")
NOW = datetime(2026, 12, 14, 10, 0, tzinfo=UTC)
REPO = Path(__file__).resolve().parents[2]


class Run:
    """A frozen fixture tree, a price file, an out folder and a hand-off log."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.frozen, self.commit = fake_frozen(root)
        self.price = price_file(root)
        self.out = root / "out"
        self.log = root / "handoff.log"
        self.sha = ""

    def prepare(
        self, *, stage: str = STAGE, args: tuple[str, ...] = ARGS, commit: str | None = None,
        env: dict[str, str] | None = None, frozen: Path | None = None,
    ) -> tuple[int, str]:  # fmt: skip
        shown = io.StringIO()
        code = launcher.prepare(
            frozen=self.frozen if frozen is None else frozen, python=sys.executable, stage=stage,
            stage_args=args, price=self.price, out=self.out,
            expected_commit=self.commit if commit is None else commit, write=shown, env=env,
            clock=lambda: NOW, cited=RATES, cited_model=MODEL,
        )  # fmt: skip
        if code == 0:
            self.sha = shown.getvalue().split()[2]
        return code, shown.getvalue()

    def logged(self, text: str | None = None) -> None:
        line = f"{launcher.LOG_PREFIX} {self.sha}" if text is None else text
        self.log.write_bytes(f"handoff notes\n{line}\n".encode())

    def start(
        self, *, sha: str | None = None, env: dict[str, str] | None = None
    ) -> tuple[int, str]:
        shown = io.StringIO()
        code = launcher.start(
            out=self.out, sidecar_sha=self.sha if sha is None else sha, log=self.log,
            expected_commit=self.commit, write=shown, env=env,
        )  # fmt: skip
        return code, shown.getvalue()

    def starts(self) -> int:
        """How many times the fake child ran (its marker lines)."""
        marker = self.out / MARKER
        return len(marker.read_text().splitlines()) if marker.exists() else 0


@pytest.fixture
def run(tmp_path: Path) -> Run:
    return Run(tmp_path)


# ---- prepare ------------------------------------------------------------------------------------


def test_prepare_writes_the_sidecar_prints_its_hash_and_starts_nothing(run: Run) -> None:
    code, shown = run.prepare()
    assert code == 0
    raw = (run.out / SIDECAR_NAME).read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    assert shown.splitlines() == [
        f"sidecar sha256: {digest}",
        f"put this line in the hand-off log, then run start: {launcher.LOG_PREFIX} {digest}",
    ]
    assert run.starts() == 0
    assert not (run.out / REPORT_NAME).exists()
    side = json.loads(raw)
    assert side["frozen_commit"] == run.commit
    assert side["frozen_clean"] is True
    assert Path(side["frozen_worktree"]) == run.frozen.resolve()
    assert Path(side["steerai_file"]).resolve().is_relative_to(run.frozen.resolve())
    assert side["python"] == sys.executable
    assert Path(side["price_file"]) == run.price.resolve()
    assert side["price_sha256"] == hashlib.sha256(run.price.read_bytes()).hexdigest()
    assert side["prepared_at"] == NOW.isoformat()
    assert side["launcher_commit"] is None or len(side["launcher_commit"]) == 40
    assert side["argv"] == [sys.executable, "-m", STAGE, *ARGS, "--out", str(run.out.resolve()),
                            "--price-file", str(run.price.resolve())]  # fmt: skip


def _refused_in_prepare(run: Run, code: int, shown: str, why: str) -> None:
    assert (code, shown) == (2, f"refused: {why}\n")
    assert not run.out.exists() or not any(run.out.iterdir())


def test_prepare_refuses_a_commit_other_than_the_freeze(run: Run) -> None:
    _refused_in_prepare(run, *run.prepare(commit="0" * 40), "frozen_commit")


def test_the_cli_holds_the_freeze_3_commit_and_plain_stage_module_names() -> None:
    assert FROZEN_COMMIT.startswith("31d26b5")
    assert len(FROZEN_COMMIT) == 40
    assert {"steerai.loop2.stage1", "steerai.loop2.stage2", "steerai.loop2.stage2a"} == set(
        launcher.STAGES
    )


def test_prepare_refuses_a_dirty_frozen_tree(run: Run) -> None:
    (run.frozen / "stray.txt").write_bytes(b"x")
    _refused_in_prepare(run, *run.prepare(), "frozen_dirty")


def test_prepare_refuses_a_tracked_edit(run: Run) -> None:
    (run.frozen / "steerai" / "__init__.py").write_bytes(b"x = 1\n")
    _refused_in_prepare(run, *run.prepare(), "frozen_dirty")


def test_prepare_refuses_a_folder_that_is_not_a_git_tree(run: Run) -> None:
    plain = run.root / "plain"
    plain.mkdir()
    _refused_in_prepare(run, *run.prepare(frozen=plain), "frozen_unreadable")


@pytest.mark.parametrize("held", [SIDECAR_NAME, REPORT_NAME])
def test_prepare_refuses_an_out_folder_that_holds_a_sidecar_or_a_report(
    run: Run, held: str
) -> None:
    run.out.mkdir()
    (run.out / held).write_bytes(b"{}")
    assert run.prepare() == (2, "refused: out_used\n")
    assert sorted(p.name for p in run.out.iterdir()) == [held]


def test_prepare_refuses_an_unreadable_price_file(run: Run) -> None:
    run.price.unlink()
    _refused_in_prepare(run, *run.prepare(), "price_unreadable")


@pytest.mark.parametrize("name", sorted(RATES))
def test_prepare_refuses_each_rate_that_differs_from_the_cited_one(run: Run, name: str) -> None:
    price_file(run.root, usd_per_million_tokens={**RATES, name: RATES[name] + 1})
    _refused_in_prepare(run, *run.prepare(), "price_rates_differ")


def test_prepare_refuses_an_uncited_model(run: Run) -> None:
    price_file(run.root, model="another-model")
    _refused_in_prepare(run, *run.prepare(), "price_model_not_cited")


@pytest.mark.parametrize(
    "bad", [{"usd_per_million_tokens": {"input": 3.0}}, {"model": 5}, {"read_on": None}]
)
def test_prepare_refuses_a_malformed_price_file(run: Run, bad: dict[str, object]) -> None:
    price_file(run.root, **bad)
    _refused_in_prepare(run, *run.prepare(), "price_malformed")


def test_prepare_refuses_a_price_file_that_is_not_json(run: Run) -> None:
    run.price.write_bytes(b"{")
    _refused_in_prepare(run, *run.prepare(), "price_malformed")


def test_prepare_refuses_a_package_resolved_outside_the_frozen_tree(tmp_path: Path) -> None:
    """The fixture tree has no regular steerai package: the installed one wins the import."""
    run = Run.__new__(Run)
    run.root = tmp_path
    run.frozen, run.commit = fake_frozen(tmp_path, package=False)
    run.price, run.out, run.log, run.sha = price_file(tmp_path), tmp_path / "out", tmp_path, ""
    _refused_in_prepare(run, *run.prepare(), "package_outside_frozen")


@pytest.mark.parametrize("stage", ["steerai.loop2.chain_eval", "steerai.loop2.stage2"])
def test_prepare_refuses_a_stage_without_the_gate_or_missing_from_the_tree(
    run: Run, stage: str
) -> None:
    _refused_in_prepare(run, *run.prepare(stage=stage), "stage_unknown")


@pytest.mark.parametrize("arg", ["--out", "--price-file", "--out=x", "--price-file=y"])
def test_prepare_refuses_stage_arguments_that_name_the_out_folder_or_the_price_file(
    run: Run, arg: str
) -> None:
    _refused_in_prepare(run, *run.prepare(args=(*ARGS, arg, "z")), "stage_args_reserved")


# ---- start --------------------------------------------------------------------------------------


def test_start_after_prepare_and_the_log_runs_the_child_exactly_once(run: Run) -> None:
    assert run.prepare()[0] == 0
    run.logged()
    assert run.start() == (3, "")  # the child's own exit code, nothing printed
    assert run.starts() == 1
    side = json.loads((run.out / SIDECAR_NAME).read_bytes())
    report = [json.loads(line) for line in (run.out / REPORT_NAME).read_text().splitlines()]
    assert Path(report[0]["cwd"]).resolve() == run.frozen.resolve()
    assert report[0]["argv"] == side["argv"][3:]
    assert report[1] == {"summary": {"accepted": False}}


def test_a_second_start_on_the_same_folder_is_refused(run: Run) -> None:
    run.prepare()
    run.logged()
    assert run.start()[0] == 3
    assert run.start() == (2, "refused: out_used\n")
    assert run.starts() == 1


def test_start_without_a_prepare_is_refused(run: Run) -> None:
    run.out.mkdir()
    run.logged(f"{launcher.LOG_PREFIX} {'a' * 64}")
    assert run.start(sha="a" * 64) == (2, "refused: no_sidecar\n")
    assert run.starts() == 0


def test_start_with_a_wrong_hash_is_refused_even_when_the_log_holds_it(run: Run) -> None:
    run.prepare()
    wrong = "b" * 64
    run.logged(f"{launcher.LOG_PREFIX} {wrong}")
    assert run.start(sha=wrong) == (2, "refused: sidecar_altered\n")
    assert run.starts() == 0


def test_start_with_a_log_that_lacks_the_hash_is_refused(run: Run) -> None:
    run.prepare()
    run.logged("nothing here")
    assert run.start() == (2, "refused: hash_not_in_log\n")
    assert run.starts() == 0
    assert not (run.out / REPORT_NAME).exists()


def test_start_with_no_log_file_is_refused(run: Run) -> None:
    run.prepare()
    assert run.start() == (2, "refused: log_unreadable\n")
    assert run.starts() == 0


def test_start_refuses_a_sidecar_altered_after_prepare(run: Run) -> None:
    run.prepare()
    run.logged()
    side = run.out / SIDECAR_NAME
    side.write_bytes(side.read_bytes().replace(b'"frozen_clean": true', b'"frozen_clean":  true'))
    assert run.start() == (2, "refused: sidecar_altered\n")
    assert run.starts() == 0


def test_start_refuses_a_tree_made_dirty_after_prepare(run: Run) -> None:
    run.prepare()
    run.logged()
    (run.frozen / "stray.txt").write_bytes(b"x")
    assert run.start() == (2, "refused: frozen_dirty\n")
    assert run.starts() == 0


def test_start_refuses_a_tree_moved_after_prepare(run: Run) -> None:
    run.prepare()
    run.logged()
    (run.frozen / "more.txt").write_bytes(b"x")
    git(run.frozen, "add", "-A")
    git(run.frozen, "commit", "-q", "-m", "moved")
    assert run.start() == (2, "refused: frozen_commit\n")
    assert run.starts() == 0


def test_start_refuses_a_price_file_changed_after_prepare(run: Run) -> None:
    run.prepare()
    run.logged()
    price_file(run.root, max_cost_usd_per_task=0.6)
    assert run.start() == (2, "refused: price_hash\n")
    assert run.starts() == 0


def test_environment_values_and_paths_are_never_printed(run: Run) -> None:
    env = {**os.environ, "FREEZE3_SENTINEL": "zz-sentinel-value-zz"}
    _code, first = run.prepare(env=env)
    run.logged()
    code, second = run.start(env=env)
    assert code == 3
    for shown in (first, second):
        assert "zz-sentinel-value-zz" not in shown
        assert str(run.root) not in shown


# ---- what the launcher imports ------------------------------------------------------------------


def test_the_launcher_and_checker_import_no_product_code() -> None:
    """By import closure, in a fresh interpreter: only the package roots and the freeze 3 tools."""
    probe = (
        "import sys, steerai.probes.freeze3_launch, steerai.probes.freeze3_check; "
        "sys.stdout.write(','.join(sorted(m for m in sys.modules if m.startswith('steerai'))))"
    )
    done = subprocess.run(  # noqa: S603 - this interpreter, a fixed probe
        [sys.executable, "-c", probe], cwd=REPO, capture_output=True, text=True, check=True
    )
    assert done.stdout.split(",") == [
        "steerai", "steerai.probes", "steerai.probes.freeze3_check",
        "steerai.probes.freeze3_common", "steerai.probes.freeze3_launch",
    ]  # fmt: skip
