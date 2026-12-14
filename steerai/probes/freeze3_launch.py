"""[V2.235] (1) as amended by [V2.239]: the launcher every freeze 3 stage run is started through,
in two phases, so the sidecar's hash is in the hand-off log before anything starts.

    python -m steerai.probes.freeze3_launch prepare --frozen <frozen worktree> --python <the
        frozen environment's python> --price-file <price.json> --out <fresh run folder>
        -- steerai.loop2.stage1 --set gallery --runs 3
    python -m steerai.probes.freeze3_launch start --out <run folder> --sidecar-sha <hash>
        --log <hand-off log>

PREPARE refuses, with one closed line `refused: <code>` and exit code 2 and nothing written, when:
- `stage_unknown`: the stage is not one whose frozen acceptance is `stage1.accept`, the one with
  the `cache_zero` gate (freeze3 `steerai/loop2/stage1.py:767`; stage 2 and 2a through
  `stage2.py:448`, `stage2a.py:251`), or its file is missing from the frozen worktree;
- `stage_args_reserved`: the stage arguments name `--out` or `--price-file` (the launcher passes
  both, so the sidecar and the child cannot disagree);
- `frozen_unreadable`, `frozen_commit`, `frozen_dirty`: the frozen worktree is not a git tree,
  is not at `FROZEN_COMMIT`, or `git status --porcelain` is not empty;
- `out_used`: the out folder already holds a sidecar or a report;
- `price_unreadable`, then the checker's own price codes (`freeze3_check.check_price`:
  `price_malformed`, `price_model_not_cited`, `rate_not_cited`, `price_rates_differ`), so a wrong
  price file is found before the money is spent ([V2.239] (2));
- `package_unreadable`, `package_outside_frozen`: the child's interpreter, asked with the child's
  working directory (the frozen worktree) and environment, cannot import `steerai`, or resolves
  it outside the frozen worktree (virtual environments on this machine have been repointed).
Otherwise it writes the sidecar (`SIDECAR_NAME`): the frozen worktree's path, commit and clean
status, the launcher's own commit (None when unreadable), the interpreter, the resolved
`steerai.__file__`, the price file's path and SHA-256, the exact command line and the time
(UTC). It prints the sidecar's SHA-256 and the line to put in the hand-off log, and exits 0
without starting anything.

START refuses (exit 2, the child never started) on `no_sidecar`, `out_used` (a report is there:
one start per folder), `sidecar_altered` (the given hash is not the sidecar's on disk),
`sidecar_malformed`, `log_unreadable`, `hash_not_in_log` (the log file does not contain the
hash), `frozen_unreadable`, `frozen_commit`, `frozen_dirty` (the tree moved since prepare),
`price_hash` (the price file changed since prepare), `package_unreadable` or
`package_outside_frozen` (asked again, with start's environment). Only then does it run the
child in the frozen worktree with its stdout captured to `REPORT_NAME` (the report) and its
stderr passed through, and exit with the child's code.

No interactive prompt anywhere (the operator may be a script). It never reads `.env`, never
prints an environment value or a path, and has no resume, retry or abort logic of its own. It
imports no product code: only `freeze3_common` and `freeze3_check` (a test holds the closure).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, TextIO

from steerai.probes import freeze3_check
from steerai.probes.freeze3_common import (
    FROZEN_COMMIT,
    REPORT_NAME,
    SIDECAR_NAME,
    Refused,
    git_state,
    sha256_bytes,
)

LOG_PREFIX: Final = "freeze3 sidecar sha256"
STAGES: Final = frozenset({"steerai.loop2.stage1", "steerai.loop2.stage2", "steerai.loop2.stage2a"})
"""The stages whose frozen acceptance is `stage1.accept`, the one with the `cache_zero` gate:
named for the child process only, never imported here."""
RESERVED: Final = ("--out", "--price-file")
PROBE_TIMEOUT_S: Final = 60.0
"""The bound on the interpreter probe (unmeasured: generous, never hit offline)."""
_PROBE: Final = "import sys, steerai; sys.stdout.write(steerai.__file__ or '')"
LAUNCHER_ROOT: Final = Path(__file__).resolve().parents[2]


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


def _frozen_clean(tree: Path, expected_commit: str) -> str:
    commit, clean = git_state(tree)
    if commit != expected_commit:
        raise Refused("frozen_commit")
    if not clean:
        raise Refused("frozen_dirty")
    return commit


def _inside(python: str, tree: Path, env: Mapping[str, str]) -> Path:
    package = _package_file(python, tree, env)
    if not package.is_relative_to(tree):
        raise Refused("package_outside_frozen")
    return package


def _price_checked(
    price: Path, cited: Mapping[str, float | None], cited_model: str
) -> tuple[Path, str]:
    """The price file's path and SHA-256, after the checker's own price check."""
    try:
        path = price.resolve(strict=True)
        raw = path.read_bytes()
    except OSError as exc:
        raise Refused("price_unreadable") from exc
    try:
        freeze3_check.check_price(raw, cited, cited_model)
    except freeze3_check.Fail as exc:
        raise Refused(exc.code) from exc
    return path, sha256_bytes(raw)


def sidecar_for(  # noqa: PLR0913 - the run's parts, keyword-only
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
    cited: Mapping[str, float | None],
    cited_model: str,
) -> dict[str, object]:
    """Every prepare refusal, in order, then the sidecar's content (nothing is written here)."""
    if stage not in STAGES:
        raise Refused("stage_unknown")
    if any(a == r or a.startswith(r + "=") for a in stage_args for r in RESERVED):
        raise Refused("stage_args_reserved")
    tree = frozen.resolve()
    commit = _frozen_clean(tree, expected_commit)
    if not tree.joinpath(*stage.split(".")).with_suffix(".py").is_file():
        raise Refused("stage_unknown")
    target = out.resolve()
    if (target / SIDECAR_NAME).exists() or (target / REPORT_NAME).exists():
        raise Refused("out_used")
    price_path, price_sha = _price_checked(price, cited, cited_model)
    package = _inside(python, tree, env)
    argv = [python, "-m", stage, *stage_args, "--out", str(target),
            "--price-file", str(price_path)]  # fmt: skip
    return {
        "schema": "freeze3-sidecar-2",
        "frozen_worktree": str(tree),
        "frozen_commit": commit,
        "frozen_clean": True,
        "launcher_commit": _launcher_commit(),
        "python": python,
        "steerai_file": str(package),
        "price_file": str(price_path),
        "price_sha256": price_sha,
        "argv": argv,
        "out": str(target),
        "prepared_at": clock().isoformat(),
    }


def prepare(  # noqa: PLR0913 - the run's parts, keyword-only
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
    cited: Mapping[str, float | None] | None = None,
    cited_model: str | None = None,
) -> int:
    """Refuse (2), or write the sidecar, print its hash and the log line, and exit 0."""
    shown = sys.stdout if write is None else write
    try:
        sidecar = sidecar_for(
            frozen=frozen, python=python, stage=stage, stage_args=stage_args, price=price,
            out=out, expected_commit=expected_commit,
            env=dict(os.environ if env is None else env), clock=clock,
            cited=freeze3_check.CITED_RATES if cited is None else cited,
            cited_model=freeze3_check.CITED_MODEL if cited_model is None else cited_model,
        )  # fmt: skip
    except Refused as exc:
        shown.write(f"refused: {exc.code}\n")
        return 2
    target = Path(str(sidecar["out"]))
    target.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(sidecar, sort_keys=True, indent=1) + "\n").encode("utf-8")
    (target / SIDECAR_NAME).write_bytes(raw)
    digest = sha256_bytes(raw)
    shown.write(f"sidecar sha256: {digest}\n")
    shown.write(f"put this line in the hand-off log, then run start: {LOG_PREFIX} {digest}\n")
    return 0


def _sidecar_on_disk(out: Path, given: str) -> tuple[dict[str, object], list[str]]:
    try:
        raw = (out / SIDECAR_NAME).read_bytes()
    except OSError as exc:
        raise Refused("no_sidecar") from exc
    if (out / REPORT_NAME).exists():
        raise Refused("out_used")
    if sha256_bytes(raw) != given.strip().lower():
        raise Refused("sidecar_altered")
    try:
        side = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise Refused("sidecar_malformed") from exc
    texts = ("frozen_worktree", "python", "price_file", "price_sha256")
    if not isinstance(side, dict) or not all(isinstance(side.get(k), str) for k in texts):
        raise Refused("sidecar_malformed")
    argv = side.get("argv")
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
        raise Refused("sidecar_malformed")
    return side, [str(a) for a in argv]


def _hash_in_log(log: Path, digest: str) -> None:
    try:
        text = log.read_bytes().decode("utf-8", errors="replace")
    except OSError as exc:
        raise Refused("log_unreadable") from exc
    if digest not in text.lower():
        raise Refused("hash_not_in_log")


def start(  # noqa: PLR0913 - the folder, the hash, the log, then keyword-only knobs
    *,
    out: Path,
    sidecar_sha: str,
    log: Path,
    expected_commit: str = FROZEN_COMMIT,
    write: TextIO | None = None,
    env: Mapping[str, str] | None = None,
) -> int:
    """Refuse (2) unless the sidecar, the log, the tree and the price file still agree; then run
    the child once with its stdout captured as the report, and exit with its code."""
    shown = sys.stdout if write is None else write
    child_env = dict(os.environ if env is None else env)
    target = out.resolve()
    try:
        side, argv = _sidecar_on_disk(target, sidecar_sha)
        _hash_in_log(log, sidecar_sha.strip().lower())
        tree = Path(str(side["frozen_worktree"]))
        _frozen_clean(tree, expected_commit)
        try:
            price_raw = Path(str(side["price_file"])).read_bytes()
        except OSError as exc:
            raise Refused("price_hash") from exc
        if sha256_bytes(price_raw) != side["price_sha256"]:
            raise Refused("price_hash")
        _inside(str(side["python"]), tree, child_env)
        report = (target / REPORT_NAME).open("xb")  # one start per folder, even in a race
    except FileExistsError:
        shown.write("refused: out_used\n")
        return 2
    except Refused as exc:
        shown.write(f"refused: {exc.code}\n")
        return 2
    with report:
        done = subprocess.run(  # noqa: S603 - the sidecar's own argv, no shell
            argv, cwd=tree, env=child_env, stdout=report, stderr=None, check=False
        )
    return done.returncode


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m steerai.probes.freeze3_launch")
    phases = parser.add_subparsers(dest="phase", required=True)
    first = phases.add_parser("prepare", help="check, write the sidecar, start nothing")
    first.add_argument("--frozen", type=Path, required=True)
    first.add_argument("--python", required=True, help="the frozen environment's interpreter")
    first.add_argument("--price-file", type=Path, required=True)
    first.add_argument("--out", type=Path, required=True)
    first.add_argument("stage", help="the stage module, e.g. steerai.loop2.stage1")
    first.add_argument("stage_args", nargs=argparse.REMAINDER)
    second = phases.add_parser("start", help="run the prepared stage once")
    second.add_argument("--out", type=Path, required=True)
    second.add_argument("--sidecar-sha", required=True)
    second.add_argument("--log", type=Path, required=True, help="the hand-off log")
    args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    if args.phase == "start":
        return start(out=args.out, sidecar_sha=args.sidecar_sha, log=args.log)
    rest = list(args.stage_args)
    if rest[:1] == ["--"]:
        rest = rest[1:]
    return prepare(frozen=args.frozen, python=args.python, stage=args.stage, stage_args=rest,
                   price=args.price_file, out=args.out)  # fmt: skip


if __name__ == "__main__":
    raise SystemExit(main())
