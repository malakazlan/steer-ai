"""[V2.235] (1): the launcher every freeze 3 stage run is started through.

Run: `python -m steerai.probes.freeze3_launch --frozen <frozen worktree> --python <the
frozen environment's python> --price-file <price.json> --out <fresh run folder> --
stage1 --set gallery --runs 3` (a stage name, then the stage's own arguments).

It imports no product code: it reads git, hashes files and starts one child. Before the child
starts it refuses, with one closed line `refused: <code>` and exit code 2, when:

- `stage_unknown`: the stage is not one whose frozen code has the `cache_zero` gate, or its file
  is missing from the frozen worktree (stage 1 at
  freeze3 `steerai/loop2/stage1.py:767`; stage 2 and 2a reach it through `stage1.accept`,
  `stage2.py:448`, `stage2a.py:251`);
- `stage_args_reserved`: the stage arguments name `--out` or `--price-file` (the launcher passes
  both, so the sidecar and the child cannot disagree);
- `frozen_unreadable`, `frozen_commit`, `frozen_dirty`: the frozen worktree is not a git tree,
  is not at `FROZEN_COMMIT`, or `git status --porcelain` is not empty;
- `out_used`: the out folder already holds a sidecar or a report;
- `price_unreadable`: the price file cannot be read;
- `package_unreadable`, `package_outside_frozen`: the child's interpreter, asked with the child's
  working directory (the frozen worktree) and environment, cannot import `steerai`, or resolves
  it outside the frozen worktree (virtual environments on this machine have been repointed).

Then it writes the sidecar (`SIDECAR_NAME`) into the out folder: the frozen worktree's path,
commit and clean status, the launcher's own commit (None when unreadable), the interpreter, the
resolved `steerai.__file__`, the price file's path and SHA-256, the exact command line and the
start time (UTC). It prints the sidecar's SHA-256 and the one line to paste into the hand-off log
before the run's first line, runs the child in the frozen worktree with its stdout captured to
`REPORT_NAME` in the out folder (the report) and its stderr passed through, and exits with the
child's code. It never reads `.env`, never prints an environment value or a path, and has no
resume, retry or abort logic of its own.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, TextIO

FROZEN_COMMIT: Final = "31d26b585bcbf208c6d27ffb8e981e927539fc6e"
"""Freeze 3 ([V2.185]): `git rev-parse HEAD` of D:/steerai-freeze3, read 2026-12-14."""
SIDECAR_NAME: Final = "freeze3_sidecar.json"
REPORT_NAME: Final = "report.jsonl"
LOG_PREFIX: Final = "freeze3 sidecar sha256"
STAGES: Final = {
    "stage1": ("steerai", "loop2", "stage1.py"),
    "stage2": ("steerai", "loop2", "stage2.py"),
    "stage2a": ("steerai", "loop2", "stage2a.py"),
}
"""The stages whose frozen acceptance is `stage1.accept`, the one with the `cache_zero` gate, by
their file in the frozen worktree; the child runs the module that file is (`stage_module`)."""
RESERVED: Final = ("--out", "--price-file")
GIT_TIMEOUT_S: Final = 30.0
PROBE_TIMEOUT_S: Final = 60.0
"""Bounds on a git call and on the interpreter probe (unmeasured: generous, never hit offline)."""
_PROBE: Final = "import sys, steerai; sys.stdout.write(steerai.__file__ or '')"
LAUNCHER_ROOT: Final = Path(__file__).resolve().parents[2]


class Refused(Exception):  # noqa: N818 - a refusal, not a fault
    """A closed refusal code; the launcher prints it and starts nothing."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def git_state(tree: Path) -> tuple[str, bool]:
    """The commit and whether `git status --porcelain` is empty; `frozen_unreadable` otherwise."""
    exe = shutil.which("git")
    if exe is None:
        raise Refused("frozen_unreadable")
    try:
        head = subprocess.run(  # noqa: S603 - git's own path, a fixed argv
            [exe, "-C", str(tree), "rev-parse", "HEAD"],
            capture_output=True, text=True, check=True, timeout=GIT_TIMEOUT_S,
        ).stdout.strip()  # fmt: skip
        status = subprocess.run(  # noqa: S603 - git's own path, a fixed argv
            [exe, "-C", str(tree), "status", "--porcelain"],
            capture_output=True, text=True, check=True, timeout=GIT_TIMEOUT_S,
        ).stdout  # fmt: skip
    except (OSError, subprocess.SubprocessError) as exc:
        raise Refused("frozen_unreadable") from exc
    if len(head) != len(FROZEN_COMMIT) or not all(c in "0123456789abcdef" for c in head):
        raise Refused("frozen_unreadable")
    return head, not status.strip()


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _launcher_commit() -> str | None:
    try:
        return git_state(LAUNCHER_ROOT)[0]
    except Refused:
        return None


def _package_file(python: str, cwd: Path, env: Mapping[str, str]) -> Path:
    """`steerai.__file__` as the child's interpreter resolves it, asked the child's way."""
    try:
        done = subprocess.run(  # noqa: S603 - the operator's interpreter, a fixed probe
            [python, "-c", _PROBE], cwd=cwd, env=dict(env), capture_output=True, text=True,
            timeout=PROBE_TIMEOUT_S, check=False,
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError) as exc:
        raise Refused("package_unreadable") from exc
    if done.returncode != 0 or not done.stdout.strip():
        raise Refused("package_unreadable")
    return Path(done.stdout.strip()).resolve()


def stage_module(stage: str) -> str:
    """The dotted module of a stage's file (`python -m` needs the dotted name)."""
    *package, name = STAGES[stage]
    return ".".join([*package, name.removesuffix(".py")])


def _check_args(stage: str, stage_args: Sequence[str]) -> None:
    if stage not in STAGES:
        raise Refused("stage_unknown")
    if any(a == r or a.startswith(r + "=") for a in stage_args for r in RESERVED):
        raise Refused("stage_args_reserved")


def prepare(  # noqa: PLR0913 - the run's parts, keyword-only
    *,
    frozen: Path,
    python: str,
    stage: str,
    stage_args: Sequence[str],
    price: Path,
    out: Path,
    expected_commit: str,
    env: Mapping[str, str],
    clock: Callable[[], datetime],
) -> dict[str, object]:
    """Every refusal, in order, then the sidecar's content (nothing is written here)."""
    _check_args(stage, stage_args)
    tree = frozen.resolve()
    commit, clean = git_state(tree)
    if commit != expected_commit:
        raise Refused("frozen_commit")
    if not clean:
        raise Refused("frozen_dirty")
    if not tree.joinpath(*STAGES[stage]).is_file():
        raise Refused("stage_unknown")
    target = out.resolve()
    if (target / SIDECAR_NAME).exists() or (target / REPORT_NAME).exists():
        raise Refused("out_used")
    try:
        price_path = price.resolve(strict=True)
        price_sha = sha256_file(price_path)
    except OSError as exc:
        raise Refused("price_unreadable") from exc
    package = _package_file(python, tree, env)
    if not package.is_relative_to(tree):
        raise Refused("package_outside_frozen")
    argv = [python, "-m", stage_module(stage), *stage_args, "--out", str(target),
            "--price-file", str(price_path)]  # fmt: skip
    return {
        "schema": "freeze3-sidecar-1",
        "frozen_worktree": str(tree),
        "frozen_commit": commit,
        "frozen_clean": clean,
        "launcher_commit": _launcher_commit(),
        "python": python,
        "steerai_file": str(package),
        "price_file": str(price_path),
        "price_sha256": price_sha,
        "argv": argv,
        "out": str(target),
        "started_at": clock().isoformat(),
    }


def launch(  # noqa: PLR0913 - the run's parts, keyword-only
    *,
    frozen: Path,
    python: str,
    stage: str,
    stage_args: Sequence[str],
    price: Path,
    out: Path,
    expected_commit: str = FROZEN_COMMIT,
    write: TextIO | None = None,
    env: Mapping[str, str] | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> int:
    """Refuse (2), or write the sidecar, print its hash and the log line, and run the child."""
    shown = sys.stdout if write is None else write
    child_env = dict(os.environ if env is None else env)
    try:
        sidecar = prepare(
            frozen=frozen, python=python, stage=stage, stage_args=stage_args, price=price,
            out=out, expected_commit=expected_commit, env=child_env, clock=clock,
        )  # fmt: skip
    except Refused as exc:
        shown.write(f"refused: {exc.code}\n")
        return 2
    target = Path(str(sidecar["out"]))
    target.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(sidecar, sort_keys=True, indent=1) + "\n").encode("utf-8")
    (target / SIDECAR_NAME).write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    shown.write(f"sidecar sha256: {digest}\n")
    shown.write(f"paste into the hand-off log before the run's first line: {LOG_PREFIX} {digest}\n")
    shown.flush()
    argv = sidecar["argv"]
    if not isinstance(argv, list):  # built by `prepare` as a list of str
        raise TypeError("the sidecar's argv is not a list")
    with (target / REPORT_NAME).open("wb") as report:
        done = subprocess.run(  # noqa: S603 - the sidecar's own argv, no shell
            [str(a) for a in argv], cwd=str(sidecar["frozen_worktree"]), env=child_env,
            stdout=report, stderr=None, check=False,
        )  # fmt: skip
    return done.returncode


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m steerai.probes.freeze3_launch")
    parser.add_argument("--frozen", type=Path, required=True)
    parser.add_argument("--python", required=True, help="the frozen environment's interpreter")
    parser.add_argument("--price-file", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("stage", choices=sorted(STAGES), help="the stage to run")
    parser.add_argument("stage_args", nargs=argparse.REMAINDER)
    args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    rest = list(args.stage_args)
    if rest[:1] == ["--"]:
        rest = rest[1:]
    return launch(frozen=args.frozen, python=args.python, stage=args.stage, stage_args=rest,
                  price=args.price_file, out=args.out)  # fmt: skip


if __name__ == "__main__":
    raise SystemExit(main())
