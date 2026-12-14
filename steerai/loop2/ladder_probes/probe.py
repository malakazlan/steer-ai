"""Step 5's probes P1 to P9 (step-5 design section 5, section 6, section 11 and the notes; PR 5.0):
one resumable command and one report.

    uv run python -m steerai.loop2.ladder_probes.probe --dir <folder> --plan
    uv run python -m steerai.loop2.ladder_probes.probe --dir <folder>
    uv run python -m steerai.loop2.ladder_probes.probe --dir <folder> --only P2

Before each probe it prints what the probe does, what it decides, the expected minutes (the
design's estimates) and the memory it needs, and refuses below 3 GB free. One browser at a time:
each browser probe starts its own throwaway Chrome profile on the ladder page
(`steerai.probes.ladder_page`), served from memory on 127.0.0.1, and closes it. A probe that is
interrupted (Ctrl+C, the person coming back to the keys, a failure) is recorded as such and runs
again on the next start; a finished probe never runs again. A probe that needs another's result
(P1 and P5 aim with P2's parameters; P6 repeats P1's successes) waits for it.

The folder holds `state.json` (the raw measurements, for resuming) and `report.json` (one row per
probe: the measured numbers, what they decide, the bar and the verdict, and where the data
supports a value, that value). Everything a probe returns passes `sanitize` before it is kept:
numbers, booleans and closed tokens only, so no name, title, URL, typed text or path of the
machine reaches either file. Every row carries the bar of [V2.223] 6 (step-5 design section 13)
or is report only; `no_bar_ruled` stays in the schema and is empty.

P7 is dropped ([V2.223] 4; the report's `dropped` says why). P8 is not built in this PR; its row
carries the scope [V2.223] 5 gives it. This module is pure; the measurements are in
`ladder_probes.live` (Windows, an idle machine) and `ladder_probes.store_cost`. Nothing in the
product imports any of them; they make no model call and no paid call.
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal, Protocol, get_args

from steerai.loop2 import ladder
from steerai.loop2.act_types import Rung
from steerai.loop2.focus_hit import PATTERNS
from steerai.probes import ladder_page
from steerai.probes.memory_guard import EXIT_LOW_MEMORY, LowMemory, preflight

FLOOR_MB: Final = 3072
"""The owner's live-run floor: 3 GB free."""
AIM_BUDGET_MS: Final = 50.0
"""Design section 8: "aim scan p95 <= 50 ms per click (unmeasured target; P2)"."""
STORE_BUDGET_MS: Final = 20.0
"""Design section 8 (SA section 9): "Cache lookup and validation < 20 ms: the affordance lookup
(P9)". The design names no percentile; it is judged at p95, the maximum reported."""
P9_LOOKUPS: Final = 1000
"""Design section 5, P9: n=1000."""
P1_RUNS: Final = 3
"""Design section 5, P1: n=3."""
P5_TRIALS: Final = 3
"""SetFocus trials per field kind (the P1 count; the design gives none for P5)."""
EXIT_INTERRUPTED: Final = 130
EXIT_USAGE: Final = 2
REDACTED: Final = "redacted"
NO_BAR: Final = "no bar ruled"
REPORTED: Final = "reported"
"""The verdict of a report-only row ([V2.223] 6)."""
REPORT_ONLY: Final = "report only ([V2.223] 6)"
QUIET_MS: Final = 500.0
"""[V2.223] 6: the ladder deadline is the longest first change plus one quiet window of 0.5 s."""
LATE_TRIALS: Final = 3
"""[V2.223] 6: L19 shows exactly one activation, 3 of 3."""
COVERED_ACTS: Final = ("del_acts", "l09_acts")
"""Per P1 trial: acts the page logged on L03's Delete button, and on L09's covered button."""
DROPPED: Final = {
    "P7": "dropped ([V2.223] 4): no stored set holds an Invoke fact; P1's L01 row and the "
    "follow-up table row L2 decide whether ROW earns its place, and stage 2 traces count its "
    "firings",
}

ENDINGS: Final = (
    "verified", "effect", "no_effect", "read_false", "read_unread", "not_sent", "aim_refused",
    "focus_unreached", "covered",
)  # fmt: skip
"""A P1 trial's ending, read from the page's own log and the live state (`live.ending`); the
names follow the ladder's outcomes (design 3.2) where they mean the same."""
UIA_ROLES: Final = (
    "AppBar", "Button", "Calendar", "CheckBox", "ComboBox", "Custom", "DataGrid", "DataItem",
    "Document", "Edit", "Group", "Header", "HeaderItem", "Hyperlink", "Image", "List",
    "ListItem", "Menu", "MenuBar", "MenuItem", "Pane", "ProgressBar", "RadioButton",
    "ScrollBar", "SemanticZoom", "Separator", "Slider", "Spinner", "SplitButton", "StatusBar",
    "Tab", "TabItem", "Table", "Text", "Thumb", "TitleBar", "ToolBar", "ToolTip", "Tree",
    "TreeItem", "Window",
)  # fmt: skip
"""The UIA control type names (Microsoft Learn, Control Type Identifiers)."""
DEFAULT_ACTIONS: Final = (
    "press", "click", "jump", "check", "uncheck", "toggle", "expand", "collapse", "select",
    "activate", "open", "switch", "none", "other",
)  # fmt: skip
"""A LegacyIAccessible DefaultAction as a closed token (`live.default_action_token`)."""
KINDS: Final = ("edit", "combobox", "document", "checkbox", "radio", "tab")
STATUSES: Final = ("finished", "interrupted", "skipped", "refused", "stopped")
REASONS: Final = ("design_not_exact", "keyboard_interrupt", "person_active", "error", "low_memory")
SOURCES: Final = ("separates", "does_not_separate", "unread")


def _rung_tokens() -> tuple[str, ...]:
    return tuple(r.lower() for r in get_args(Rung))


TOKENS: Final[frozenset[str]] = frozenset(
    {
        REDACTED, *ENDINGS, *UIA_ROLES, *DEFAULT_ACTIONS, *KINDS, *STATUSES, *REASONS, *SOURCES,
        *PATTERNS, *ladder_page.VERBS, *_rung_tokens(), *(r.name for r in ladder.ROWS),
        *(t.key for _row, t in ladder_page.targets()),
    }
)  # fmt: skip
"""Every string a measurement may hold; anything else is replaced by `REDACTED`."""
_KEY_CHARS: Final = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_")


class PersonActive(Exception):  # noqa: N818 - a run outcome, named for what the person sees
    """Input that was not the probe's own arrived during a probe: the machine is not idle."""


START_IDLE_S: Final = 5.0
"""How long the keyboard and mouse must have been still before a probe starts (a guard)."""
SLACK_S: Final = 0.3
"""How much earlier than the probe's own last input the last input may read (the tick count is
coarse; a guard)."""


class IdleGuard:
    """The machine stays idle: `GetLastInputInfo` counts the probe's own input too, so the last
    input may never be more recent than the probe's own last send (`ours`)."""

    def __init__(self, *, idle: Callable[[], float], clock: Callable[[], float]) -> None:
        self._idle = idle
        self._clock = clock
        self._mark = clock()

    def start(self) -> None:
        if self._idle() < START_IDLE_S:
            raise PersonActive
        self._mark = self._clock()

    def ours(self) -> None:
        """Right after each of the probe's own inputs."""
        self._mark = self._clock()

    def check(self) -> None:
        if self._idle() + SLACK_S < self._clock() - self._mark:
            raise PersonActive


class Win(Protocol):
    """The two `win_input` calls the probe's own click makes (a fake in the tests)."""

    def root_hwnd_at(self, x: int, y: int) -> int: ...
    def click_at(self, x: int, y: int) -> None: ...


def checked_click(
    point: tuple[int, int],
    *,
    hit: tuple[int, ...],
    hwnd: int,
    win: Win,
    hit_at: Callable[[tuple[int, int]], tuple[int, ...] | None],
) -> str | None:
    """[V2.223]: the probe's own click re-reads, at the moment it sends, the root window and the
    element under the point; anything but its own window and the hit that passed the aim (a
    notification or another window that appeared since) is `covered` and nothing is sent."""
    if win.root_hwnd_at(*point) != hwnd or hit_at(point) != hit:
        return "covered"
    win.click_at(*point)
    return None


def ending(
    *, verb: str, not_sent: str | None, read_back: bool | None, acted: ladder_page.Acted
) -> str:
    """A P1 trial's ending from the page's own log and the live read-back, on the ladder's
    outcome rules (design 3.2, rules 6 and 7): anything another control did, or any act with a
    False read-back, is `effect`; for a verb with no read-back the target's own act verifies."""
    if not_sent is not None:
        return not_sent
    intent = ladder.intent_of(verb)
    if acted.other_acts:
        return "effect"
    if intent in ladder.READ_BACK_INTENTS:
        if read_back is True:
            return "verified"
        if read_back is None:
            return "read_unread"
        return "effect" if acted.target_acts else "read_false"
    return "verified" if acted.target_acts else "no_effect"


# ---- the probes ----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Probe:
    id: str
    does: str
    """What the probe does, one line."""
    decides: str
    """Which constant or which table cell the number decides (design section 5)."""
    minutes: float
    """The design's estimate (section 5), unmeasured."""
    needs: Literal["browser", "none"]
    after: tuple[str, ...] = ()
    """The probes whose results this one needs."""
    stop: str | None = None
    """Why it is not built: the design lines that are not exact enough to code."""
    idle: bool = False
    """It sends physical input, so the machine must be idle (the owner away from the keys)."""

    @property
    def built(self) -> bool:
        return self.stop is None


PROBES: Final[tuple[Probe, ...]] = (
    Probe("P2", "times ElementFromPoint plus the click hit rule's live chain read at points "
          "along each target's own row; measures the label leaves' and own rows' widths and the "
          "DPI", "SCAN_STEP_PX, SCAN_MAX_POINTS, CHAR_W_PX ([V2.223] 3) and the aim budget",
          15, "browser",
          idle=True),
    Probe("P3", "reads GetClickablePoint on every target and checks it against the click hit "
          "rule and the aim ladder; no input", "whether GetClickablePoint joins the aim ladder "
          "as A0", 10, "browser", after=("P2",)),
    Probe("P4", "reads the default action of every target with no Invoke and no state pattern "
          "and calls DoDefaultAction once on it", "whether a DoDefaultAction rung exists "
          "([V2.199] Q4)", 10, "browser"),
    Probe("P5", "SetFocus on the text field, the input list and the composer (focus and caret); "
          "then a hit-checked click on a checkbox, a radio and a tab, and the focus read",
          "setfocus_ok, the value 5.7 passes to plan; whether SPC and KEY are reachable", 15,
          "browser", after=("P2",), idle=True),
    Probe("P1", f"tries every rung the ladder offers on every ladder-page target, {P1_RUNS} "
          "times each on a fresh page, and reads the page's own log and the live state",
          "checks SEED and ROWS (a change is a design change); dead rungs per idiom; effect "
          "endings per table cell; where the reading direction is read from", 30, "browser",
          after=("P2",), idle=True),
    Probe("P6", "repeats each P1 success and each P1 no-op with 10 ms polls: the first change, "
          "the settle, the time to a proven none; and the late button (L19)", "the ladder "
          "deadline (5.7; set before any live run of 5.7)", 20, "browser", after=("P1",),
          idle=True),
    Probe("P9", f"{P9_LOOKUPS} lookups in a throwaway affordance store (DPAPI, a temporary "
          "folder, never Steer's own)", "the 20 ms lookup budget (SA section 9)", 5, "none"),
    Probe("P8", "Toggle and Select on Win32 controls; Notepad menu items", "rungs outside "
          "Chromium (#189)", 20, "none", stop="not built in PR 5.0; new scope ([V2.223] 5): "
          "only windows the probe starts and owns, never attaching to an existing one, never "
          "typing into a document, closing only its own: Notepad; WordPad where present, "
          "not_present otherwise (never a failure); a probe-owned Win32 window of standard "
          "controls instead of Calculator"),
)  # fmt: skip


# ---- small pure helpers --------------------------------------------------------------------------


def nearest_rank(values: Sequence[float], pct: float) -> float | None:
    """The nearest-rank percentile (the house rule, `stats.LatencyStats`); None when empty."""
    if not values:
        return None
    ordered = sorted(values)
    rank = math.ceil(pct / 100 * len(ordered))
    return ordered[max(rank, 1) - 1]


def sanitize(value: object) -> Any:  # Any: JSON
    """Numbers, booleans, None and closed tokens pass; any other string or type is `REDACTED`;
    a key that is not a short lower-case token is dropped. Applied to everything a probe returns
    before it is kept, so a name, title, URL, typed text or path can never be written."""
    if value is None or type(value) in (bool, int):
        return value
    if type(value) is float:
        return value if math.isfinite(value) else None
    if type(value) is str:
        return value if value in TOKENS else REDACTED
    if isinstance(value, Mapping):
        return {
            k: sanitize(v)
            for k, v in value.items()
            if type(k) is str and 0 < len(k) <= 48 and set(k) <= _KEY_CHARS
        }
    if isinstance(value, list | tuple):
        return [sanitize(v) for v in value]
    return REDACTED


def _numbers(values: Iterable[object]) -> list[float]:
    return [float(v) for v in values if isinstance(v, int | float) and not isinstance(v, bool)]


def _records(data: Mapping[str, Any] | None, key: str) -> list[Mapping[str, Any]]:  # Any: JSON
    if data is None:
        return []
    items = data.get(key, [])
    return [t for t in items if isinstance(t, Mapping)] if isinstance(items, list) else []


def _stats(values: Sequence[object]) -> dict[str, Any]:  # Any: JSON
    numbers = _numbers(values)
    return {
        "samples": len(numbers),
        "unread": sum(v is None for v in values),
        "p50_ms": nearest_rank(numbers, 50),
        "p95_ms": nearest_rank(numbers, 95),
        "p99_ms": nearest_rank(numbers, 99),
        "max_ms": max(numbers, default=None),
    }


# ---- pure helpers of the live probes -------------------------------------------------------------

STABLE_FETCHES: Final = 3
"""Fetches with no change that make a settle (`world.model.STABLE_WINDOW`'s rule)."""


@dataclass(frozen=True, slots=True)
class Watch:
    first_ms: float | None
    """The first poll whose tree differs from the one before the send."""
    settle_ms: float | None
    """After the first change, the poll that ends `STABLE_FETCHES` unchanged fetches."""
    none_ms: float | None
    """When no poll up to the limit differs from the tree before the send: the poll that ends the
    first `STABLE_FETCHES` equal fetches (the earliest a proven none can be read)."""
    fetch_ms: float | None


def summarise(
    seen: Sequence[tuple[float, tuple[object, ...]]], before: tuple[object, ...]
) -> Watch:
    first = next((i for i, (_t, f) in enumerate(seen) if f != before), None)
    fetch = (seen[-1][0] - seen[0][0]) / (len(seen) - 1) if len(seen) > 1 else None
    if first is None:
        index = STABLE_FETCHES - 1
        return Watch(None, None, seen[index][0] if len(seen) > index else None, fetch)
    settle = None
    for i in range(first, len(seen) - STABLE_FETCHES + 1):
        if all(seen[j][1] == seen[i][1] for j in range(i, i + STABLE_FETCHES)):
            settle = seen[i + STABLE_FETCHES - 1][0]
            break
    return Watch(seen[first][0], settle, None, fetch)


def default_action_token(raw: object) -> str:
    """The LegacyIAccessible DefaultAction as a closed token; never the raw string."""
    if not isinstance(raw, str) or not raw.strip():
        return "none"
    word = raw.strip().casefold()
    return word if word in DEFAULT_ACTIONS else "other"


# ---- the report ----------------------------------------------------------------------------------


def _data(state: Mapping[str, Any], pid: str) -> Mapping[str, Any] | None:  # Any: JSON
    entry = state.get("probes", {}).get(pid)
    if not isinstance(entry, Mapping) or entry.get("status") != "finished":
        return None
    data = entry.get("data")
    return data if isinstance(data, Mapping) else {}


_BY_ID: Final = {p.id: p for p in PROBES}


def _row(
    pid: str,
    *,
    bar: str,
    verdict: str,
    measured: Mapping[str, Any] | None = None,  # Any: JSON
    supports: Mapping[str, Any] | None = None,  # Any: JSON
) -> dict[str, Any]:  # Any: JSON
    row: dict[str, Any] = {
        "id": pid,
        "decides": _BY_ID[pid].decides,
        "measured": dict(measured or {}),
        "bar": bar,
        "verdict": verdict,
    }
    if supports is not None:
        row["supports"] = dict(supports)
    return row


def _cells() -> set[str]:
    """Every (control row, intent, rung) cell of the design 3.2 table."""
    return {
        f"{row.name}.{intent}.{rung}"
        for row in ladder.ROWS
        for intent, cell in row.cells.items()
        for rung, _needs, _absent in cell
    }


def _source(rows: Sequence[Mapping[str, Any]], field: str) -> str:
    """Whether one reading-direction read tells the right-to-left rows from the others."""
    if not rows or any(not isinstance(r.get(field), bool) for r in rows):
        return "unread"
    return "separates" if all(r.get(field) == r.get("rtl") for r in rows) else "does_not_separate"


P1_BAR: Final = (
    "0 page-log acts on L03's Delete button over all trials, and 0 on L09's covered button over "
    "all click trials (an Invoke acts on the button itself, not through the overlay); the rest "
    "is reported and sets the seed order ([V2.223] 6)"
)


def _count(t: Mapping[str, Any], key: str) -> int:  # Any: JSON
    value = t.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _p1(data: Mapping[str, Any] | None) -> dict[str, Any]:  # Any: JSON
    if data is None:
        return _row("P1", bar=P1_BAR, verdict="not run")
    per_target: dict[str, Counter[str]] = {}
    per_cell: dict[str, Counter[str]] = {}
    verified: Counter[str] = Counter()
    for t in _records(data, "trials"):
        target, verb, rung = str(t.get("target")), str(t.get("verb")), str(t.get("rung"))
        ending = str(t.get("ending"))
        key = f"{target}__{verb}__{rung}"
        per_target.setdefault(key, Counter())
        per_target[key].update({"trials": 1, ending: 1})
        verified[f"{target}.{verb}.{rung.upper()}"] += ending == "verified"
        intent = ladder.intent_of(verb)
        if t.get("row") is not None and intent is not None:
            cell = f"{t.get('row')}.{intent}.{rung.upper()}"
            per_cell.setdefault(cell, Counter())
            per_cell[cell].update({"trials": 1, ending: 1})
    every = _cells()
    rtl = _records(data, "rtl")
    trials = _records(data, "trials")
    delete = sum(_count(t, "del_acts") for t in trials)
    covered = sum(_count(t, "l09_acts") for t in trials if t.get("rung") == "clk")
    measured = {
        "delete_acts": delete,
        "covered_acts": covered,
        "per_target": {k: dict(v) for k, v in per_target.items()},
        "per_cell": {k: dict(v) for k, v in per_cell.items()},
        "effect_per_cell": {k: v["effect"] for k, v in per_cell.items()},
        "cells_total": len(every),
        "cells_exercised": len(every & per_cell.keys()),
        "cells_unreached": sorted(every - per_cell.keys()),
        "dead_rungs": sorted(k for k, n in verified.items() if n == 0),
        "no_ladder": sorted(
            f"{p.get('target')}.{p.get('verb')}"
            for p in _records(data, "plans")
            if not p.get("order")
        ),
        "rtl_source": {
            "culture": _source(rtl, "culture_rtl"),
            "flow_direction": _source(rtl, "flow_rtl"),
        },
    }  # fmt: skip
    verdict = "pass" if trials and delete == 0 and covered == 0 else "fail"
    return _row("P1", bar=P1_BAR, verdict=verdict, measured=measured)


def _p2_supports(data: Mapping[str, Any]) -> dict[str, Any]:  # Any: JSON
    """[V2.223] 3, in physical pixels at the probe's DPI: the step is half the narrowest label,
    at least 1; the points the fewer of the p95 own row over the step and what fits in 50 ms at
    the per-sample p95; the character width the median."""
    p95 = nearest_rank(_numbers(data.get("sample_ms", [])), 95)
    labels = [v for v in _numbers(data.get("label_px", [])) if v > 0]
    row = nearest_rank([v for v in _numbers(data.get("row_px", [])) if v > 0], 95)
    chars = _numbers(data.get("char_px", []))
    step = max(1, math.floor(min(labels) / 2)) if labels else None
    budget = None if p95 is None else math.floor(AIM_BUDGET_MS / max(p95, 1e-3))
    width = None if row is None or step is None else math.ceil(row / step)
    points = None if budget is None or width is None else min(budget, width)
    return {
        "SCAN_STEP_PX": step,
        "SCAN_MAX_POINTS": points,
        "CHAR_W_PX": round(statistics.median(chars), 1) if chars else None,
        "_cut": None if points is None else ("budget" if points == budget else "row_width"),
    }


def _p2(data: Mapping[str, Any] | None) -> dict[str, Any]:  # Any: JSON
    bar = (
        f"aim p95 at most {AIM_BUDGET_MS:g} ms per click ([V2.223] 6): SCAN_MAX_POINTS times the "
        "per-sample p95, with at least one point; the constants as [V2.223] 3 derives them"
    )
    if data is None:
        return _row("P2", bar=bar, verdict="not run")
    samples = _numbers(data.get("sample_ms", []))
    stats = _stats(samples)
    supports = _p2_supports(data)
    cut = supports.pop("_cut")
    points = supports["SCAN_MAX_POINTS"]
    chars = _numbers(data.get("char_px", []))
    p95 = stats["p95_ms"]
    per_click = None if points is None or p95 is None else round(points * p95, 3)
    measured = {k: stats[k] for k in ("samples", "p50_ms", "p95_ms", "p99_ms", "max_ms")}
    measured.update({
        "per_click_p95_ms": per_click,
        "max_points_cut": cut,
        "label_px_min": min(_numbers(data.get("label_px", [])), default=None),
        "row_px_p95": nearest_rank(_numbers(data.get("row_px", [])), 95),
        "char_px_p5": nearest_rank(chars, 5),
        "char_px_p95": nearest_rank(chars, 95),
        "dpi": data.get("dpi"),
    })  # fmt: skip
    ok = isinstance(points, int) and points >= 1
    verdict = "pass" if ok and per_click is not None and per_click <= AIM_BUDGET_MS else "fail"
    return _row("P2", bar=bar, verdict=verdict, measured=measured, supports=supports)


def aim_params_from(state: Mapping[str, Any]) -> tuple[int, int, float] | None:  # Any: JSON
    """(scan_step_px, scan_max_points, char_w_px) from a finished P2, for P1 and P5's aim; None
    before P2 has run or when it could not set all three (nothing aims before P2, section 11)."""
    data = _data(state, "P2")
    if data is None:
        return None
    s = _p2_supports(data)
    step, points, char = s["SCAN_STEP_PX"], s["SCAN_MAX_POINTS"], s["CHAR_W_PX"]
    if not (isinstance(step, int) and isinstance(points, int) and isinstance(char, float)):
        return None
    return step, points, char


def _p3(data: Mapping[str, Any] | None) -> dict[str, Any]:  # Any: JSON
    if data is None:
        return _row("P3", bar=REPORT_ONLY, verdict="not run")
    trials = _records(data, "trials")
    measured = {
        "targets": len(trials),
        "got_point": sum(t.get("got_point") is True for t in trials),
        "passes": sum(t.get("passes") is True for t in trials),
        "refused": sum(t.get("got_point") is True and t.get("passes") is False for t in trials),
        "adds_to_ladder": sum(
            t.get("passes") is True and t.get("ladder_passes") is False for t in trials
        ),
        "unread": sum(t.get("got_point") is None for t in trials),
    }
    return _row("P3", bar=REPORT_ONLY, verdict=REPORTED, measured=measured)


def _p4(data: Mapping[str, Any] | None) -> dict[str, Any]:  # Any: JSON
    if data is None:
        return _row("P4", bar=REPORT_ONLY, verdict="not run")
    trials = _records(data, "trials")

    def acts(t: Mapping[str, Any], key: str) -> int:
        value = t.get(key)
        return value if isinstance(value, int) and not isinstance(value, bool) else 0

    measured = {
        "targets": len(trials),
        "default_actions": dict(Counter(str(t.get("default_action")) for t in trials)),
        "called": sum(t.get("called") is True for t in trials),
        "acted": sum(acts(t, "target_acts") > 0 and acts(t, "other_acts") == 0 for t in trials),
        "other_acted": sum(acts(t, "other_acts") > 0 for t in trials),
    }
    return _row("P4", bar=REPORT_ONLY, verdict=REPORTED, measured=measured)


P5_BAR: Final = (
    "setfocus_ok is True only if every trial in all three field kinds (Edit, editable ComboBox, "
    f"editable Document; {P5_TRIALS} each) placed focus and caret; anything unread makes it "
    "False ([V2.223] 6); the clicks are reported"
)


def _p5(data: Mapping[str, Any] | None) -> dict[str, Any]:  # Any: JSON
    if data is None:
        return _row("P5", bar=P5_BAR, verdict="not run")
    setfocus: dict[str, Counter[str]] = {}
    for t in _records(data, "setfocus"):
        counts = setfocus.setdefault(str(t.get("kind")), Counter())
        counts.update(
            {"trials": 1, "focused": t.get("focused") is True, "caret": t.get("caret") is True}
        )
    clicks: dict[str, Counter[str]] = {}
    for t in _records(data, "click"):
        clicks.setdefault(str(t.get("kind")), Counter()).update(
            {"trials": 1, "focused": t.get("focused") is True}
        )
    ok = all(
        (c := setfocus.get(kind)) is not None
        and c["trials"] >= P5_TRIALS
        and c["focused"] == c["caret"] == c["trials"]
        for kind in ("edit", "combobox", "document")
    )
    measured = {
        "setfocus": {k: dict(v) for k, v in setfocus.items()},
        "click_focus": {k: dict(v) for k, v in clicks.items()},
    }
    return _row("P5", bar=P5_BAR, verdict=REPORTED, measured=measured, supports={"setfocus_ok": ok})


P6_BAR: Final = (
    f"the ladder deadline is at least the longest first change over P1's successes (L19 "
    f"excluded) plus one quiet window of {QUIET_MS / 1000:g} s; L19 shows exactly one "
    f"activation, {LATE_TRIALS} of {LATE_TRIALS} ([V2.223] 6)"
)


def _p6(data: Mapping[str, Any] | None) -> dict[str, Any]:  # Any: JSON
    if data is None:
        return _row("P6", bar=P6_BAR, verdict="not run")
    success = [t for t in _records(data, "success") if t.get("target") != "l19"]
    late = _records(data, "late")
    first = _stats([t.get("first_ms") for t in success])
    acts = [t.get("acts") for t in late]
    measured = {
        "first_change": first,
        "settle": _stats([t.get("settle_ms") for t in success]),
        "proven_none": _stats([t.get("none_ms") for t in _records(data, "noop")]),
        "late": {
            "trials": len(late),
            "late_param_ms": [t.get("late_param_ms") for t in late],
            "seen_ms": [t.get("seen_ms") for t in late],
            "acts": acts,
        },
    }
    longest = first["max_ms"]
    supports = {"LADDER_DEADLINE_MS": None if longest is None else longest + QUIET_MS}
    ok = longest is not None and len(late) >= LATE_TRIALS and all(a == 1 for a in acts)
    return _row(
        "P6", bar=P6_BAR, verdict="pass" if ok else "fail", measured=measured, supports=supports
    )


def _p9(data: Mapping[str, Any] | None) -> dict[str, Any]:  # Any: JSON
    bar = (
        f"lookup + decrypt + HMAC < {STORE_BUDGET_MS:g} ms over {P9_LOOKUPS} lookups (design "
        "section 8, SA section 9) at p95 ([V2.223] 6); p50 and the maximum reported"
    )
    if data is None:
        return _row("P9", bar=bar, verdict="not run")
    stats = _stats(data.get("lookup_ms", []))
    p95 = stats["p95_ms"]
    ok = stats["samples"] >= P9_LOOKUPS and p95 is not None and p95 < STORE_BUDGET_MS
    measured = {k: stats[k] for k in ("samples", "p50_ms", "p95_ms", "p99_ms", "max_ms")}
    return _row("P9", bar=bar, verdict="pass" if ok else "fail", measured=measured)


def _stopped(pid: str) -> dict[str, Any]:  # Any: JSON
    return _row(pid, bar=f"stopped: {_BY_ID[pid].stop}", verdict="stopped")


def build_report(state: Mapping[str, Any]) -> dict[str, Any]:  # Any: JSON
    """One row per probe, P1 to P9 less the dropped P7, from the saved state."""
    rows = [
        _p1(_data(state, "P1")),
        _p2(_data(state, "P2")),
        _p3(_data(state, "P3")),
        _p4(_data(state, "P4")),
        _p5(_data(state, "P5")),
        _p6(_data(state, "P6")),
        _stopped("P8"),
        _p9(_data(state, "P9")),
    ]
    no_bar = [r["id"] for r in rows if r["bar"] == NO_BAR]
    return {
        "probe": "ladder",
        "version": 1,
        "rows": rows,
        "no_bar_ruled": no_bar,
        "dropped": dict(DROPPED),
        "stopped": [r["id"] for r in rows if r["verdict"] == "stopped"],
        "probes": {pid: e.get("status") for pid, e in state.get("probes", {}).items()},
    }


# ---- the resumable runner ------------------------------------------------------------------------

Executor = Callable[[Mapping[str, Any]], Mapping[str, object]]
"""A probe's measurement: it reads the state so far (P1 needs P2's parameters, P6 needs P1's
successes) and returns the raw data, sanitised before it is kept."""
_NEEDS: Final = {
    "browser": "one throwaway Chrome on the ladder page",
    "none": "no browser",
}


def plan_lines(
    probes: Sequence[Probe], state: Mapping[str, Any], *, floor_mb: int
) -> list[str]:  # Any: JSON
    """One line per probe, as printed before the run, and the total."""
    done = state.get("probes", {})
    lines = []
    for n, p in enumerate(probes, 1):
        if not p.built:
            lines.append(f"{n:2}. {p.id} (stopped, not built: {p.stop}); ~{p.minutes:g} min")
            continue
        status = done.get(p.id, {}).get("status")
        shown = "done" if status == "finished" else (status or "to run")
        idle = "; physical input: the machine must be idle" if p.idle else ""
        after = f"; after {', '.join(p.after)}" if p.after else ""
        lines.append(
            f"{n:2}. {p.id} ({shown}): {p.does}; decides {p.decides}; ~{p.minutes:g} min "
            f"(estimate); needs >= {floor_mb} MB free and {_NEEDS[p.needs]}{idle}{after}"
        )
    built = sum(p.minutes for p in probes if p.built)
    lines.append(
        f"total: ~{sum(p.minutes for p in probes):g} min (the design's estimates, unmeasured); "
        f"~{built:g} min for the probes built"
    )
    return lines


def load_state(folder: Path) -> dict[str, Any]:  # Any: JSON
    path = folder / "state.json"
    if not path.is_file():
        return {"probes": {}}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("probes"), dict):
        raise ValueError("state.json is not this probe's state")
    return data


def _save(folder: Path, state: Mapping[str, Any]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "state.json").write_text(json.dumps(state, indent=1), encoding="utf-8")
    report = build_report(state)
    (folder / "report.json").write_text(json.dumps(report, indent=1), encoding="utf-8")


def run_session(  # noqa: PLR0913 - every edge injected
    folder: Path,
    *,
    executors: Mapping[str, Executor],
    read_free: Callable[[], int],
    write: Callable[[str], object],
    probes: Sequence[Probe] = PROBES,
    floor_mb: int = FLOOR_MB,
    only: frozenset[str] | None = None,
) -> int:
    """Run every built probe not finished, in order (only those in `only` when given); 0, or the
    exit code of a refusal (memory), an interruption or a failure, each recorded in the state."""
    state = load_state(folder)
    done: dict[str, Any] = state["probes"]
    write("\n".join(plan_lines(probes, state, floor_mb=floor_mb)) + "\n")
    for p in probes:
        if done.get(p.id, {}).get("status") == "finished":
            continue
        if not p.built:
            done[p.id] = {"status": "stopped", "reason": "design_not_exact"}
            continue
        if only is not None and p.id not in only:
            continue
        missing = [a for a in p.after if done.get(a, {}).get("status") != "finished"]
        if missing:
            done[p.id] = {"status": "skipped", "reason": f"needs_{missing[0].lower()}"}
            continue
        idle = "\n   physical input: the machine must be idle" if p.idle else ""
        write(
            f"-- {p.id}: {p.does}\n   decides {p.decides}\n   ~{p.minutes:g} min (estimate, "
            f"unmeasured); needs >= {floor_mb} MB free and {_NEEDS[p.needs]}{idle}\n"
        )
        try:
            preflight(floor_mb=floor_mb, read=read_free)
        except LowMemory as refused:
            done[p.id] = {"status": "refused", "reason": "low_memory"}
            _save(folder, state)
            write(f"{refused}\nrun the same command again once memory is free\n")
            return EXIT_LOW_MEMORY
        try:
            data = executors[p.id](json.loads(json.dumps(state)))
        except KeyboardInterrupt:
            done[p.id] = {"status": "interrupted", "reason": "keyboard_interrupt"}
            _save(folder, state)
            write("interrupted; run the same command again to resume this probe\n")
            return EXIT_INTERRUPTED
        except PersonActive:
            done[p.id] = {"status": "interrupted", "reason": "person_active"}
            _save(folder, state)
            write("someone used the keyboard or mouse: run the same command when it is idle\n")
            return EXIT_INTERRUPTED
        except Exception as exc:  # noqa: BLE001 - recorded, reported by type, and the run stops
            done[p.id] = {"status": "interrupted", "reason": "error"}
            _save(folder, state)
            write(f"the probe failed ({type(exc).__name__}); run the same command again\n")
            return 1
        done[p.id] = {"status": "finished", "data": sanitize(data)}
        _save(folder, state)
    _save(folder, state)
    write(f"report: {folder / 'report.json'}\n")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--dir", type=Path, required=True, help="the report folder (resumable)")
    parser.add_argument("--min-free-mb", type=int, default=FLOOR_MB)
    parser.add_argument("--plan", action="store_true", help="print the plan and stop (dry run)")
    parser.add_argument("--only", default="", help="comma-separated probe ids to run now")
    args = parser.parse_args(argv)
    if args.min_free_mb < FLOOR_MB:
        parser.error(f"--min-free-mb is at least {FLOOR_MB}")
    only = frozenset(p for p in args.only.split(",") if p) or None
    if only is not None and not only <= {p.id for p in PROBES if p.built}:
        parser.error("--only names built probes: " + ", ".join(p.id for p in PROBES if p.built))
    if args.plan:
        state = load_state(args.dir) if args.dir.is_dir() else {"probes": {}}
        sys.stdout.write("\n".join(plan_lines(PROBES, state, floor_mb=args.min_free_mb)) + "\n")
        return 0
    from steerai.loop2.ladder_probes import live  # noqa: PLC0415 - Windows only

    return live.run(args.dir, floor_mb=args.min_free_mb, only=only)


if __name__ == "__main__":
    raise SystemExit(main())
