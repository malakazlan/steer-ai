"""Shared fixtures for the freeze 3 launcher and checker tests: a temp git repository standing in
for the frozen worktree, with a fake stage module, and a price file. Nothing here starts a real
stage run, a browser or a model call."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

FAKE_STAGE = """\
import json, os, sys
out = sys.argv[sys.argv.index("--out") + 1]
with open(os.path.join(out, "child_ran.txt"), "a", encoding="utf-8") as marker:
    marker.write("ran" + chr(10))
sys.stdout.write(json.dumps({"cwd": os.getcwd(), "argv": sys.argv[1:]}) + "\\n")
sys.stdout.write(json.dumps({"summary": {"accepted": False}}) + "\\n")
sys.stderr.write("fake stage stderr\\n")
sys.exit(3)
"""
"""The fake stage child: one marker line per start in `<out>/MARKER`, two report lines on
stdout, one line on stderr, exit code 3."""
MARKER = "child_ran.txt"


def git(repo: Path, *args: str) -> str:
    exe = shutil.which("git")
    assert exe is not None, "the tests need git on PATH"
    done = subprocess.run(  # noqa: S603 - git's own path, a fixed argv
        [exe, "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def fake_frozen(root: Path, *, package: bool = True) -> tuple[Path, str]:
    """A committed, clean git repository with a fake stage 1 module; (path, commit)."""
    repo = root / "frozen"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / ".gitignore").write_bytes(b"__pycache__/" + bytes([10]))  # as the real repo
    loop2 = repo / "steerai" / "loop2"
    loop2.mkdir(parents=True)
    (loop2 / "stage1.py").write_bytes(FAKE_STAGE.encode("utf-8"))
    if package:  # without `__init__.py` the installed regular package wins the import
        (repo / "steerai" / "__init__.py").write_bytes(b"")
        (loop2 / "__init__.py").write_bytes(b"")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "fixture")
    return repo, git(repo, "rev-parse", "HEAD")


RATES = {"input": 3.0, "output": 15.0, "cache_write_5m": 3.75, "cache_write_1h": 6.0,
         "cache_read": 0.3}  # fmt: skip
"""Fixture rates (USD per million tokens): arbitrary test numbers, not a claim about any price."""
MODEL = "fixture-model"
SOURCE = "https://example.invalid/pricing"
READ_ON = "2026-12-01"


def price_file(root: Path, **overrides: object) -> Path:
    doc: dict[str, object] = {
        "model": MODEL,
        "source": SOURCE,
        "read_on": READ_ON,
        "usd_per_million_tokens": dict(RATES),
        "max_cost_usd_per_task": 0.5,
    }
    doc.update(overrides)
    path = root / "price.json"
    path.write_bytes(json.dumps(doc).encode("utf-8"))
    return path
