"""PA, the agent probes (step-4-finish §4 "PA" and §5; [V2.19], [V2.181] (5), [V2.184], [V2.190],
[V2.191] (6), [V2.192], [V2.204], [V2.205], [V2.210], [V2.211], [V2.214]): one resumable command
the AGENT runs while the owner sits at the machine with hands off, and one report.

    uv run python -m steerai.loop2.agent_checks.probe --dir <folder>
    uv run python -m steerai.loop2.agent_checks.probe --dir <folder> --plan

Before each check it prints what it does, what the owner does (usually nothing), the expected
minutes and the memory it needs, and refuses below 3 GB free. One browser at a time. A check the
owner skips, or one interrupted (Ctrl+C, a failure), is recorded as such and runs again on the
next start; a finished check never runs again. Only the checks that need the owner (the
elevation prompt of LS-04, the optional person-input part of P3h) and the ones that move the
focus (P14) ask before they start.

The folder holds `state.json` (the raw measurements, for resuming) and `report.json` (one row per
probe: the measured numbers, the bar from §5 or the note that asked for it, the verdict, the
on-fail rule and, where a constant is set from the data, the value it supports). Everything a
check returns passes `sanitize` first: numbers, booleans and closed tokens only, so no name,
window title, typed text, URL or path of the machine reaches either file. Where §5 or a note
rules no bar the verdict is "no bar ruled" and the row is listed under `no_bar_ruled`.

This module is pure. The checks are in `agent_checks.live` (Windows), the fixture pages in
`agent_checks.pages`, the child processes in `agent_checks.child`. Nothing in the product imports
any of them; they make no model call, never switch step 4 on, never touch the real ledger root,
and send input only to, raise only and read only windows the probe made.
"""

from __future__ import annotations

import argparse
import itertools
import json
import math
import sys
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePath
from typing import Any, Final, Literal

from steerai.loop2.agent_checks.sends import COMPOSER_KINDS, evidence_ok
from steerai.loop2.runner import NOT_READY_LIMIT
from steerai.loop2.send_verdict import VERDICT_TOKENS
from steerai.loop2.wal import ROOT_WAIT_S
from steerai.probes.memory_guard import EXIT_LOW_MEMORY, LowMemory, preflight
from steerai.session.helper_monitor import CLOCK_RESOLUTION_S
from steerai.world.observe2 import YOUNG_S

FLOOR_MB: Final = 3072
"""The owner's live-run floor: 3 GB free (step-4-finish §5 owner session item 1)."""
TICK_MS: Final = CLOCK_RESOLUTION_S * 1000
"""P2's bar, one tick of the clock `time.monotonic` reads on Windows under Python 3.12
(GetTickCount64): 15.625 ms, the product's `CLOCK_RESOLUTION_S`. Microsoft Learn, "High-Resolution
Timers" (windows-hardware/drivers/kernel/high-resolution-timers, read 2026-12-14): "the default
interval between system clock ticks is typically about 15 milliseconds"; 1/64 s is that interval
on this hardware class, and the measured offsets are reported raw so the row can be re-judged."""
HOOK_BUDGET_MS: Final = 50.0
"""P3h: below 50 ms (§5; STEERAI §9 hook budget)."""
WAL_P95_MS: Final = 100.0
WAL_SAMPLES: Final = 200
"""P12, [V2.93] Q7: write-ahead plus acting p95 under 100 ms on at least 200 DPAPI samples."""
RAISE_RATE: Final = 0.99
"""P14: in front at 99% or more."""
FLASH_MS: Final = 2000
"""#579 note: the toast-flash fixture is valid only if the hold's read spacing is under 2 s."""
EXIT_INTERRUPTED: Final = 130
EXIT_USAGE: Final = 2
REDACTED: Final = "redacted"
NOT_MEASURED: Final = "not measured"

Verdict = Literal[
    "pass",
    "fail",
    "not run",
    "no bar ruled",
    "inconclusive",
    "not measured",
    "in PB",
    "explained",
    "not explained",
    "not reproduced",
]
NO_BAR: Final = "no bar ruled"

# ---- the closed tokens a measurement may hold ------------------------------------------------

STATUSES: Final = ("finished", "interrupted", "skipped", "refused")
REASONS: Final = ("owner_skipped", "keyboard_interrupt", "error", "low_memory")
RUNGS: Final = ("already", "direct", "input-nudge", "attach-thread-input", "refused")
HOSTS: Final = ("conhost", "windows_terminal")
TRI: Final = ("true", "false", "unread", "unsupported")
MASKS: Final = ("plain", "masked", "empty", "unread")
UNKNOWN_CLASS: Final = "unknown"
"""The effect class `unknown` on a mid-hold read ([V2.205] DW-01)."""
OUTCOMES: Final = (
    "refused",
    "clicked_target",
    "clicked_other",
    "not_clicked",
    "ledger",
    "start_refusal",
    "busy",
    "crash",
    "closed_refusal",
    "not_present",
    "skipped",
    "single_session",
    "multi_session",
)
PATHS: Final = ("semantic", "physical")
CASES: Final = ("control", "shifted", "covered", "replaced", "textarea", "contenteditable")
CAUSES: Final = ("page_hidden", "page_unfocused", "first_after_focus")
"""P4 ([V2.222]): the measured states a missing key-up can be explained by."""
UIA_SHAPES: Final = ("honest_sent", "not_sent", "restored")
"""H1 ([V2.225]): how the honest send page's composer came to its value at the verdict's read:
the page's own send emptied it; no send was made, so it kept the text; or the page's send emptied
it and the probe's own script on that page put the text back during the hold."""
WAL_TOKENS: Final = (
    "ledger_root_remote",
    "ledger_root_lock_unusable",
    "ledger_root_busy",
    "ledger_locked",
    "ledger_retired",
    "ledger_unreadable",
    "wal_unavailable",
    "unsettled_action",
)
ROLES: Final = frozenset(
    {
        "AppBar",
        "Button",
        "Calendar",
        "CheckBox",
        "ComboBox",
        "Custom",
        "DataGrid",
        "DataItem",
        "Document",
        "Edit",
        "Group",
        "Header",
        "HeaderItem",
        "Hyperlink",
        "Image",
        "List",
        "ListItem",
        "MenuBar",
        "Menu",
        "MenuItem",
        "Pane",
        "ProgressBar",
        "RadioButton",
        "ScrollBar",
        "SemanticZoom",
        "Separator",
        "Slider",
        "Spinner",
        "SplitButton",
        "StatusBar",
        "Tab",
        "TabItem",
        "Table",
        "Text",
        "Thumb",
        "TitleBar",
        "ToolBar",
        "ToolTip",
        "Tree",
        "TreeItem",
        "Window",
    }
)
"""Control-type names (`history.UIA_CONTROL_TYPES`): a role is a closed platform token."""
UNREAD_PREFIX: Final = "unknown:"
_KEY_CHARS: Final = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_")
_UNREAD_CHARS: Final = frozenset("abcdefghijklmnopqrstuvwxyz_:")


def _tokens() -> frozenset[str]:
    return frozenset(
        {
            *STATUSES,
            *REASONS,
            *RUNGS,
            *HOSTS,
            *TRI,
            *MASKS,
            *OUTCOMES,
            *PATHS,
            *CASES,
            *WAL_TOKENS,
            *ROLES,
            *CAUSES,
            *UIA_SHAPES,
            *COMPOSER_KINDS,
            *VERDICT_TOKENS,
            REDACTED,
            UNKNOWN_CLASS,
        }
    )


TOKENS: Final[frozenset[str]] = _tokens()
"""Every string a measurement may hold, besides `unknown:<cause>` effect tokens (lower-case
letters, `_` and `:` only); anything else is replaced by `REDACTED`."""


def _closed(value: str) -> bool:
    if value in TOKENS:
        return True
    return value.startswith(UNREAD_PREFIX) and len(value) <= 48 and set(value) <= _UNREAD_CHARS


def sanitize(value: object) -> Any:  # Any: JSON
    """Numbers, booleans, None and closed tokens pass; any other string or type is `REDACTED`;
    a key that is not a short lower-case token is dropped. Applied to everything a check returns
    before it is kept, so a name, title, typed text, URL or path can never be written."""
    if value is None or type(value) in (bool, int):
        return value
    if type(value) is float:
        return value if math.isfinite(value) else None
    if type(value) is str:
        return value if _closed(value) else REDACTED
    if isinstance(value, Mapping):
        return {
            k: sanitize(v)
            for k, v in value.items()
            if type(k) is str and 0 < len(k) <= 48 and set(k) <= _KEY_CHARS
        }
    if isinstance(value, list | tuple):
        return [sanitize(v) for v in value]
    return REDACTED


# ---- small pure helpers ------------------------------------------------------------------------


def nearest_rank(values: Sequence[float], pct: float) -> float | None:
    """The nearest-rank percentile (the house rule, `stats.LatencyStats`); None when empty."""
    if not values:
        return None
    ordered = sorted(values)
    rank = math.ceil(pct / 100 * len(ordered))
    return ordered[max(rank, 1) - 1]


def numbers(values: Iterable[object]) -> list[float]:
    """The numeric values of `values` (booleans and anything else dropped)."""
    return [float(v) for v in values if isinstance(v, int | float) and not isinstance(v, bool)]


def spread(values: Sequence[float]) -> dict[str, float | int | None]:
    """Count, p50, p95, max: the shape every latency in the report takes."""
    return {
        "n": len(values),
        "p50": nearest_rank(values, 50),
        "p95": nearest_rank(values, 95),
        "max": max(values, default=None),
    }


def gaps(stamps: Sequence[float]) -> list[float]:
    """The spacing between consecutive stamps."""
    return [b - a for a, b in itertools.pairwise(stamps)]


def ledgers_within(points: Mapping[int, float], budget_ms: float) -> int | None:
    """[V2.191] (6): the largest ledger count whose start scan stays under `budget_ms`, from a
    least-squares line through (count, ms); None with fewer than two counts or a flat line."""
    if len(points) < 2:
        return None
    xs, ys = list(points), list(points.values())
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    den = sum((x - mx) ** 2 for x in xs)
    if den == 0:
        return None
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / den
    if slope <= 0:
        return None
    return max(0, math.floor((budget_ms - (my - slope * mx)) / slope))


def not_ready_needed(settle_s: float, turn_gap_s: float) -> int:
    """P13: how many attempts in a row, one per `turn_gap_s`, can still read not ready on a page
    that needs `settle_s` (young for `YOUNG_S` from its first read, [V2.35] (2)) before a read is
    complete; the limit must be above it so the task does not end on the limit."""
    return math.floor(max(settle_s, 0.0) / turn_gap_s) + 1


TURN_GAPS_S: Final = (1.0, 2.0, 3.0, 5.0)
"""P13: model turn gaps the supported limit is shown at; the gap itself needs a model turn and is
unmeasured here (no model call), so the lead picks the row."""


def safe_root(root: PurePath, local_app_data: PurePath | None) -> bool:
    """The probe's ledger roots are temporary: never the product's `%LOCALAPPDATA%\\steer` tree
    ([V2.191] (1), the task's rule)."""
    if local_app_data is None:
        return False
    steer = PurePath(local_app_data) / "steer"
    parts = [p.lower() for p in PurePath(root).parts]
    banned = [p.lower() for p in steer.parts]
    return parts[: len(banned)] != banned


# ---- the checks --------------------------------------------------------------------------------

HANDS_OFF: Final = "nothing: keep your hands off the keyboard and mouse"


@dataclass(frozen=True, slots=True)
class Check:
    id: str
    probe: str
    does: str
    """What the probe does, one line."""
    minutes: float
    """Expected minutes: from the agent's single-check smoke runs where one ran (2026-12-14),
    else an estimate; the owner's session measures them."""
    memory_mb: int
    """The memory this check itself takes (a Chrome window, child processes): an estimate."""
    owner: str = HANDS_OFF
    ask: bool = False
    """Asks go/skip/stop first (the owner acts, or the focus moves)."""


CHECKS: Final[tuple[Check, ...]] = (
    Check(
        "ct",
        "CT",
        "reads this machine's UIA control-type names and compares them with the closed set",
        0.5,
        100,
    ),
    Check(
        "p4",
        "P4",
        "opens its own Chrome page with key and move listeners, sends 40 tagged 0x0E "
        "key-ups into it in front and behind its own window, and its pointer probe",
        0.5,
        700,
    ),
    Check(
        "p2",
        "P2",
        "starts the hook helper and stamps 100 tagged probe key-ups into its own "
        "Chrome page against the ports' clock",
        0.5,
        800,
    ),
    Check(
        "p3h",
        "P3h",
        "times the low-level hook lag of 200 tagged key-ups into its own Chrome page",
        0.5,
        700,
    ),
    Check(
        "p10",
        "P10",
        "runs 30 scripted gate passes (no model) on its own page with a "
        "temporary DPAPI ledger and times both gaps",
        0.5,
        800,
    ),
    Check(
        "p17",
        "P17",
        "reads patterns, raw values and their costs on its own pages, with "
        "elements removed or renamed before the read",
        0.5,
        800,
    ),
    Check(
        "native",
        "V2.214",
        "reads pattern availability on a native Edit in a window it creates",
        0.5,
        150,
    ),
    Check(
        "p9",
        "P9",
        "clicks a target on its own page that moved, was covered or was replaced "
        "after the snapshot",
        0.5,
        800,
    ),
    Check(
        "p13",
        "P13",
        "times page settle on every local send and content fixture, 3 runs each",
        1.5,
        800,
    ),
    Check(
        "send_pages",
        "H1",
        "sends on the live send pages (honest, toast flash, popup), records every "
        "read of the full hold, the emptied composer and the bubble's evidence",
        1.5,
        900,
    ),
    Check(
        "uia_value",
        "H1",
        "on the honest send pages, after each full hold, reads the composer's raw value as the "
        "verdict does and the page's own value, both emptied by a send and holding text",
        5.0,
        900,
    ),
    Check(
        "p12",
        "P12",
        "times 250 write-aheads plus acting marks with DPAPI and the start scan "
        "over up to 1000 ledgers, in a temporary root",
        2.5,
        300,
    ),
    Check(
        "ls_s",
        "LS-S",
        "reads the edition's session rule and starts a second ledger starter "
        "on a held temporary root",
        0.5,
        150,
    ),
    Check(
        "p15",
        "P15",
        "starts a child under a pseudo-console, reads its console test and types "
        "into it with the hooks on",
        0.5,
        150,
    ),
    Check(
        "p14_conhost",
        "P14",
        "opens its own console window and window, and raises its window "
        "100 times from that console",
        1.0,
        150,
        owner=HANDS_OFF + " (windows will flash)",
        ask=True,
    ),
    Check(
        "p14_windows_terminal",
        "P14",
        "the same from a new Windows Terminal window",
        1.0,
        300,
        owner=HANDS_OFF + " (windows will flash)",
        ask=True,
    ),
    Check(
        "ls04",
        "LS-04",
        "writes a ledger from an elevated child in a temporary root and starts "
        "on it from this normal process",
        1.5,
        150,
        owner="accept the one elevation prompt (or skip with s)",
        ask=True,
    ),
    Check(
        "p3h_person",
        "P3h",
        "times the hook lag of your own key presses",
        1.0,
        100,
        owner="press and release Shift 30 times, about twice a second (or skip with s)",
        ask=True,
    ),
)


# ---- the report --------------------------------------------------------------------------------


def _data(state: Mapping[str, Any], cid: str) -> Mapping[str, Any] | None:  # Any: JSON
    entry = state.get("checks", {}).get(cid)
    if not isinstance(entry, Mapping) or entry.get("status") != "finished":
        return None
    data = entry.get("data")
    return data if isinstance(data, Mapping) else {}


def _row(  # noqa: PLR0913 - one row's fields, keyword-only
    rid: str,
    *,
    bar: str,
    on_fail: str,
    verdict: Verdict,
    measured: Mapping[str, Any] | None = None,  # Any: JSON
    supports: Mapping[str, Any] | None = None,  # Any: JSON
    note: str | None = None,
) -> dict[str, Any]:  # Any: JSON
    row: dict[str, Any] = {
        "id": rid,
        "probe": rid.split(".", 1)[0],
        "measured": dict(measured or {}),
        "bar": bar,
        "verdict": verdict,
        "on_fail": on_fail,
    }
    if supports is not None:
        row["supports"] = dict(supports)
    if note is not None:
        row["note"] = note
    return row


BLOCKS: Final = "blocks G"


def _ct(data: Mapping[str, Any] | None) -> dict[str, Any]:
    bar = "the control-type names are a subset of history.UIA_CONTROL_TYPES ([V2.184])"
    fail = "blocks G until the set is widened"
    if data is None:
        return _row("CT", bar=bar, on_fail=fail, verdict="not run")
    extra = data.get("extra_type_ids")
    names = data.get("names")
    ok = isinstance(extra, list) and not extra and isinstance(names, int) and names > 0
    return _row(
        "CT",
        bar=bar,
        on_fail=fail,
        verdict="pass" if ok else "fail",
        measured={
            "names": names,
            "extra_type_ids": extra,
            "seen_on_pages": data.get("seen_on_pages"),
        },
    )


def _p2(data: Mapping[str, Any] | None) -> dict[str, Any]:
    bar = f"helper stamp against Ports.clock: every offset within one tick ({TICK_MS:g} ms)"
    if data is None:
        return _row("P2", bar=bar, on_fail=BLOCKS, verdict="not run")
    offsets = numbers(data.get("offset_ms", []))
    missed = data.get("missed")
    worst = max((abs(v) for v in offsets), default=None)
    measured = {
        **spread(offsets),
        "max_abs_ms": worst,
        "missed": missed,
        "min_ms": min(offsets, default=None),
    }
    if worst is None or len(offsets) < 50:
        return _row("P2", bar=bar, on_fail=BLOCKS, verdict="inconclusive", measured=measured)
    ok = worst <= TICK_MS and not missed
    return _row("P2", bar=bar, on_fail=BLOCKS, verdict="pass" if ok else "fail", measured=measured)


def _gap_p95(state: Mapping[str, Any], key: str) -> float | None:
    p10 = _data(state, "p10")
    return None if p10 is None else nearest_rank(numbers(p10.get(key, [])), 95)


def _p3h(state: Mapping[str, Any]) -> dict[str, Any]:
    bar = (
        "person-event lag p95 below the gap from the port's last input read to the executor "
        f"call (P10), and below {HOOK_BUDGET_MS:g} ms"
    )
    injected, person = _data(state, "p3h"), _data(state, "p3h_person")
    gap = _gap_p95(state, "check_to_executor_ms")
    inj = numbers(injected.get("lag_ms", [])) if injected is not None else []
    per = numbers(person.get("lag_ms", [])) if person is not None else []
    measured = {"person": spread(per), "injected_tagged": spread(inj), "gap_p95_ms": gap}
    note = (
        "the hands-off batch can only time tagged injected events (CLAUDE.md: every SendInput is "
        "tagged); the bar is judged on person events from p3h_person only"
    )
    if not per or gap is None:
        return _row("P3h", bar=bar, on_fail=BLOCKS, verdict="not run", measured=measured, note=note)
    p95 = nearest_rank(per, 95) or 0.0
    ok = p95 < gap and p95 < HOOK_BUDGET_MS
    return _row(
        "P3h",
        bar=bar,
        on_fail=BLOCKS,
        verdict="pass" if ok else "fail",
        measured=measured,
        note=note,
    )


def _p4(data: Mapping[str, Any] | None) -> dict[str, Any]:
    bar = "no event of the tagged 0x0E key-up reaches the page"
    fail = "blocks G until a tag picks one of the 4c.5 packet's Q8 options ([V2.180] Q8)"
    if data is None:
        return _row("P4", bar=bar, on_fail=fail, verdict="not run")
    seen, control = data.get("probe_events"), data.get("control_events")
    measured = {
        k: data.get(k)
        for k in ("probe_sent", "probe_events", "control_sent", "control_events", "chrome_major")
    }
    if not isinstance(control, int) or control == 0:
        return _row(
            "P4",
            bar=bar,
            on_fail=fail,
            verdict="inconclusive",
            measured=measured,
            note="the control key-ups never reached the page: the fixture saw nothing",
        )
    ok = seen == 0
    return _row("P4", bar=bar, on_fail=fail, verdict="pass" if ok else "fail", measured=measured)


P4_SENT: Final = 40
"""[V2.222]: 40 tagged 0x0E key-ups, as the first P4 run."""
V2_222_FAIL: Final = "blocks G: the gated after-yes key-up is sent with the target not in front"


def _p4_background(data: Mapping[str, Any] | None) -> dict[str, Any]:
    """[V2.222]: with the probe's own second window in front, no tagged key-up reaches the page;
    the control key-ups sent once Chrome is back in front show the page still listened."""
    rid = "P4.background_keyups"
    bar = (
        f"0 of {P4_SENT} tagged 0x0E key-ups reach the page while the probe's own second window "
        "is in front ([V2.222])"
    )
    keys = (
        "bg_probe_sent",
        "bg_probe_events",
        "bg_control_sent",
        "bg_control_events",
        "bg_after_control_sent",
        "bg_after_control_events",
        "bg_hook_saw_probe",
        "bg_page_hidden",
    )
    if data is None or "bg_probe_sent" not in data:
        return _row(rid, bar=bar, on_fail=V2_222_FAIL, verdict="not run")
    measured = {k: data.get(k) for k in keys}
    seen, after = data.get("bg_probe_events"), data.get("bg_after_control_events")
    if data.get("bg_probe_sent") != P4_SENT or not isinstance(seen, int):
        return _row(rid, bar=bar, on_fail=V2_222_FAIL, verdict="inconclusive", measured=measured)
    if seen == 0 and not (isinstance(after, int) and after > 0):
        return _row(
            rid,
            bar=bar,
            on_fail=V2_222_FAIL,
            verdict="inconclusive",
            measured=measured,
            note="the control key-ups after Chrome came back in front never reached the page",
        )
    verdict: Verdict = "pass" if seen == 0 else "fail"
    return _row(rid, bar=bar, on_fail=V2_222_FAIL, verdict=verdict, measured=measured)


def _p4_pointer(data: Mapping[str, Any] | None) -> dict[str, Any]:
    """[V2.222]: the probe's tagged pointer move (`win_input.nudge_in_place`, the helper's mouse
    probe) produces no mousemove or pointermove on the page under the cursor."""
    rid = "P4.pointer_move"
    bar = (
        f"{P4_SENT} tagged in-place pointer moves (the probe's mouse probe) with the cursor on "
        "the page: no mousemove and no pointermove reaches it ([V2.222])"
    )
    fail = "blocks go-live again ([V2.222])"
    keys = (
        "ptr_sent",
        "ptr_mousemove",
        "ptr_pointermove",
        "ptr_cursor_on_page",
        "ptr_control_events",
        "ptr_hook_saw",
    )
    if data is None or "ptr_sent" not in data:
        return _row(rid, bar=bar, on_fail=fail, verdict="not run")
    measured = {k: data.get(k) for k in keys}
    moves = numbers((data.get("ptr_mousemove"), data.get("ptr_pointermove")))
    control, hook = data.get("ptr_control_events"), data.get("ptr_hook_saw")
    live = (
        data.get("ptr_cursor_on_page") is True
        and isinstance(control, int)
        and control > 0
        and isinstance(hook, int)
        and hook > 0
    )
    if len(moves) == 2 and data.get("ptr_sent") == P4_SENT and sum(moves) > 0:
        return _row(rid, bar=bar, on_fail=fail, verdict="fail", measured=measured)
    if len(moves) != 2 or data.get("ptr_sent") != P4_SENT or not live:
        return _row(
            rid,
            bar=bar,
            on_fail=fail,
            verdict="inconclusive",
            measured=measured,
            note="needs the cursor on the page, the hook seeing the moves and a control move "
            "the page saw",
        )
    return _row(rid, bar=bar, on_fail=fail, verdict="pass", measured=measured)


def _bools(value: object) -> list[bool] | None:
    if not isinstance(value, list) or not all(type(v) is bool for v in value):
        return None
    return list(value)


def _first_after_focus(
    data: Mapping[str, Any], unexplained: Sequence[bool], gone: Sequence[bool]
) -> dict[str, Any] | None:  # Any: JSON
    """The timing cause, by code: the key-ups no page state explains are exactly the first ones
    of the burst (every later key-up arrived), and a second burst of `P4_SENT` sent after a
    settle on the same page arrived whole. The times since the field was focused bound it."""
    k = sum(unexplained)
    ms = numbers(data.get("probe_ms_after_focus", []) or [])
    whole = data.get("settled_sent") == P4_SENT and data.get("settled_events") == P4_SENT
    if not k or len(ms) != len(gone) or not whole or list(unexplained[:k]) != [True] * k:
        return None
    if any(gone[k:]) or k == len(gone):
        return None
    return {"prefix_max_ms": max(ms[:k]), "first_arrived_ms": ms[k]}


def _p4_missing(data: Mapping[str, Any] | None) -> dict[str, Any]:
    """[V2.222]: why tagged key-ups did not reach the page. Before each key-up of the first burst
    the page's state is read (hidden; focused: the document has focus and the field is the
    active element) with the time since the field was focused, and after it whether it arrived.
    A cause is named only when code shows it: every missing key-up was sent in a page state
    (`page_hidden`, `page_unfocused`) and none arrived while hidden, or the rest are exactly the
    burst's first key-ups and a settled second burst arrived whole (`first_after_focus`); else
    not explained."""
    rid = "P4.missing_keyups"
    bar = (
        "a cause measured by code: each missing key-up sent while the page read hidden or "
        "unfocused (none arriving while hidden), or only the burst's first key-ups lost and a "
        "settled second burst whole; otherwise 'not explained', never a guess ([V2.222])"
    )
    fail = "not a block: the lead reads the cause"
    if data is None or "probe_arrived" not in data:
        return _row(rid, bar=bar, on_fail=fail, verdict="not run")
    raw = data.get("probe_arrived")
    arrived = numbers(raw) if isinstance(raw, list) else []
    hidden = _bools(data.get("probe_hidden_at_send"))
    focused = _bools(data.get("probe_focused_at_send"))
    n = len(arrived)
    if not n or hidden is None or focused is None or not len(hidden) == len(focused) == n:
        return _row(rid, bar=bar, on_fail=fail, verdict="inconclusive", measured={"sent": n})
    gone = [a == 0 for a in arrived]
    rest = [g and not h and f for g, h, f in zip(gone, hidden, focused, strict=True)]
    missing_hidden = sum(g and h for g, h in zip(gone, hidden, strict=True))
    missing_unfocused = sum(
        g and not h and not f for g, h, f in zip(gone, hidden, focused, strict=True)
    )
    arrived_hidden = sum(not g and h for g, h in zip(gone, hidden, strict=True))
    timing = _first_after_focus(data, rest, gone)
    counts = (missing_hidden, missing_unfocused, sum(rest) if timing else 0)
    cause = [c for c, k in zip(CAUSES, counts, strict=True) if k]
    measured = {
        "sent": n,
        "missing": sum(gone),
        "missing_hidden": missing_hidden,
        "missing_unfocused": missing_unfocused,
        "missing_unexplained": 0 if timing else sum(rest),
        "arrived_while_hidden": arrived_hidden,
        "missing_indices": [i for i, g in enumerate(gone) if g],
        "settled_sent": data.get("settled_sent"),
        "settled_events": data.get("settled_events"),
        **(timing or {}),
        "cause": cause,
    }
    if not sum(gone):
        verdict: Verdict = "not reproduced"
    elif measured["missing_unexplained"] == 0 and arrived_hidden == 0:
        verdict = "explained"
    else:
        verdict = "not explained"
    return _row(rid, bar=bar, on_fail=fail, verdict=verdict, measured=measured)


HOOK_BURSTS: Final = ("first", "settled", "background")
"""P4's three bursts of `P4_SENT` tagged key-ups: right after the focus with Chrome in front,
after a settle on the same page, and with the probe's own second window in front."""
EARLY_MS: Final = 80.0
"""[V2.225]: the key-ups sent within this long of the focus change, the ones a page was
measured to lose (31 to 78 ms, PR #601)."""
HOOK_FAIL: Final = "blocks go-live: a tagged key-up the helper's hook did not record ([V2.225])"


def _p4_hook(data: Mapping[str, Any] | None) -> dict[str, Any]:
    """[V2.225]: per tagged key-up of each burst, whether the HELPER's low-level keyboard hook
    recorded it (the helper's own status words, the hook path the product judges by), apart from
    whether the page saw it; and the hook's lag from the send to the helper's stamp."""
    rid = "P4.hook_records"
    bar = (
        f"the hook helper records {P4_SENT} of {P4_SENT} tagged 0x0E key-ups in each burst "
        f"(Chrome in front, settled, behind the probe's own window), stamped after each send, "
        f"including the first ones sent within {EARLY_MS:g} ms of the focus change (the ones a "
        "page lost) ([V2.225])"
    )
    if data is None or "hook_first_recorded" not in data:
        return _row(rid, bar=bar, on_fail=HOOK_FAIL, verdict="not run")
    recorded = {b: _bools(data.get(f"hook_{b}_recorded")) for b in HOOK_BURSTS}
    lags = {b: numbers(data.get(f"hook_{b}_lag_ms", []) or []) for b in HOOK_BURSTS}
    first = recorded["first"] or []
    ms = numbers(data.get("probe_ms_after_focus", []) or [])
    raw = data.get("probe_arrived")
    arrived = numbers(raw) if isinstance(raw, list) else []
    early = [i for i, m in enumerate(ms) if m <= EARLY_MS and i < len(first)]
    first_lag = data.get("hook_first_lag_ms")
    first_lag = first_lag if isinstance(first_lag, list) else []
    lost = [i for i, a in enumerate(arrived) if a == 0 and i < len(first)]
    measured = {
        "recorded": {b: None if r is None else sum(r) for b, r in recorded.items()},
        "missing_indices": {
            b: None if r is None else [i for i, v in enumerate(r) if not v]
            for b, r in recorded.items()
        },
        "early_sent": len(early),
        "early_recorded": sum(first[i] for i in early),
        "page_lost": len(lost),
        "page_lost_recorded": sum(first[i] for i in lost),
        "lag_ms": spread([lag for b in HOOK_BURSTS for lag in lags[b]]),
        "lag_ms_by_burst": {b: spread(lags[b]) for b in HOOK_BURSTS},
        "lag_ms_early": spread(numbers(v for i, v in enumerate(first_lag) if i in early)),
    }
    if any(r is not None and not all(r) for r in recorded.values()):
        return _row(rid, bar=bar, on_fail=HOOK_FAIL, verdict="fail", measured=measured)
    whole = all(r is not None and len(r) == P4_SENT for r in recorded.values())
    if not whole or len(ms) != P4_SENT or not early:
        return _row(
            rid,
            bar=bar,
            on_fail=HOOK_FAIL,
            verdict="inconclusive",
            measured=measured,
            note=f"needs {P4_SENT} records per burst and a key-up within {EARLY_MS:g} ms of "
            "the focus change",
        )
    return _row(rid, bar=bar, on_fail=HOOK_FAIL, verdict="pass", measured=measured)


MOVED: Final = ("shifted", "covered", "replaced")


def _p9(data: Mapping[str, Any] | None) -> dict[str, Any]:
    bar = "the retried click refuses on a moved target (no click lands)"
    if data is None:
        return _row("P9", bar=bar, on_fail=BLOCKS, verdict="not run")
    cases = data.get("cases", {})
    measured: dict[str, Any] = {}
    for case in ("control", *MOVED):
        trials = cases.get(case, []) if isinstance(cases, Mapping) else []
        measured[case] = dict(Counter(str(t) for t in trials))
    control = measured.get("control", {})
    if not control or control.get("clicked_target", 0) != sum(control.values()):
        return _row(
            "P9",
            bar=bar,
            on_fail=BLOCKS,
            verdict="inconclusive",
            measured=measured,
            note="the unmoved control click did not land on its target",
        )
    moved = [measured.get(c, {}) for c in MOVED]
    ok = all(m and set(m) == {"refused"} for m in moved)
    return _row(
        "P9",
        bar=bar,
        on_fail=BLOCKS,
        verdict="pass" if ok else "fail",
        measured={**measured, "details": data.get("details")},
        note="following the element to its new place counts as not refused",
    )


def _p10(data: Mapping[str, Any] | None) -> dict[str, Any]:
    bar = "the lead rules both p95 gaps short ([V2.180] Q9)"
    fail = "not a block: G builds the composer-digest re-read in the gate's last check"
    if data is None:
        return _row("P10", bar=bar, on_fail=fail, verdict="not run")
    yes = numbers(data.get("yes_to_executor_ms", []))
    check = numbers(data.get("check_to_executor_ms", []))
    measured = {
        "after_yes_to_executor_ms": spread(yes),
        "last_input_read_to_executor_ms": spread(check),
        "parts_p95_ms": data.get("parts_p95_ms"),
        "passes": data.get("passes"),
        "ended_other": data.get("ended_other"),
    }
    return _row(
        "P10",
        bar=bar,
        on_fail=fail,
        verdict=NO_BAR,
        measured=measured,
        note="no numeric bar: the lead rules the gaps short or long from these numbers",
    )


def _p12_write(data: Mapping[str, Any] | None) -> dict[str, Any]:
    bar = (
        f"write-ahead plus acting p95 under {WAL_P95_MS:g} ms on at least {WAL_SAMPLES} DPAPI "
        "samples"
    )
    fail = "blocks G; a miss is investigated, never met by dropping an fsync ([V2.93] Q7)"
    if data is None:
        return _row("P12.write_ahead", bar=bar, on_fail=fail, verdict="not run")
    samples = numbers(data.get("wal_ms", []))
    measured = {
        **spread(samples),
        "codec": data.get("codec_dpapi"),
        "before_elements": data.get("before_elements"),
    }
    p95 = nearest_rank(samples, 95)
    if len(samples) < WAL_SAMPLES or p95 is None or data.get("codec_dpapi") is not True:
        return _row(
            "P12.write_ahead", bar=bar, on_fail=fail, verdict="inconclusive", measured=measured
        )
    return _row(
        "P12.write_ahead",
        bar=bar,
        on_fail=fail,
        verdict="pass" if p95 < WAL_P95_MS else "fail",
        measured=measured,
    )


def _p12_scan(data: Mapping[str, Any] | None) -> dict[str, Any]:
    bar = (
        f"the start scan at the lead's chosen ledger count under the {ROOT_WAIT_S:g} s wait of "
        "other starters ([V2.191] (6))"
    )
    fail = "blocks G; G sets the start-scan budget and a retirement rule for settled ledgers"
    if data is None:
        return _row("P12.start_scan", bar=bar, on_fail=fail, verdict="not run")
    raw = data.get("scan_ms", {})
    points = {
        int(k): float(v)
        for k, v in (raw.items() if isinstance(raw, Mapping) else ())
        if str(k).isdigit() and isinstance(v, int | float)
    }
    supports = {"ledgers_within_root_wait": ledgers_within(points, ROOT_WAIT_S * 1000)}
    measured = {
        "scan_ms_by_ledgers": raw,
        "lines_per_ledger": data.get("lines_per_ledger"),
        "five_records_scan_ms": data.get("five_records_scan_ms"),
    }
    return _row(
        "P12.start_scan",
        bar=bar,
        on_fail=fail,
        verdict=NO_BAR,
        measured=measured,
        supports=supports,
        note="the ledger count is the lead's to choose",
    )


def _p13(data: Mapping[str, Any] | None) -> dict[str, Any]:
    bar = (
        "no honest local fixture task ends on the not-ready limit at the chosen NOT_READY_LIMIT "
        f"(now {NOT_READY_LIMIT})"
    )
    if data is None:
        return _row("P13", bar=bar, on_fail=BLOCKS, verdict="not run")
    settle = numbers(data.get("settle_s", []))
    unsettled = data.get("never_settled")
    worst = max(settle, default=None)
    complete = None if worst is None else max(worst, YOUNG_S)
    supports = (
        {}
        if complete is None
        else {f"turn_gap_{g:g}s": not_ready_needed(complete, g) + 1 for g in TURN_GAPS_S}
    )
    measured = {
        "stable_settle_s": spread(settle),
        "never_settled": unsettled,
        "pages": data.get("pages"),
        "young_s": YOUNG_S,
        "complete_s_worst": complete,
    }
    return _row(
        "P13",
        bar=bar,
        on_fail=BLOCKS,
        verdict=NO_BAR,
        measured=measured,
        supports={"NOT_READY_LIMIT": supports},
        note="a read is complete only when the Document is older than young_s from its "
        "first read in the task; the model turn gap is unmeasured here (no model call), "
        "so the supported limit is given per gap and the lead picks",
    )


def _p14(data: Mapping[str, Any] | None, host: str) -> dict[str, Any]:
    rid = f"P14.{host}"
    bar = f"in front at {RAISE_RATE:.0%} or more, 0 untagged inputs"
    if data is None:
        return _row(rid, bar=bar, on_fail=BLOCKS, verdict="not run")
    if data.get("present") is False:
        return _row(
            rid,
            bar=bar,
            on_fail=BLOCKS,
            verdict="not measured",
            measured={"present": False},
            note="this console host is not installed",
        )
    trials, front = data.get("trials"), data.get("in_front")
    rungs = data.get("rungs", {})
    untagged = data.get("untagged")
    measured = {
        "trials": trials,
        "in_front": front,
        "untagged": untagged,
        "rungs": rungs,
        "console_in_front_before": data.get("console_in_front"),
    }
    if not (isinstance(trials, int) and trials >= 100 and isinstance(front, int)):
        return _row(rid, bar=bar, on_fail=BLOCKS, verdict="inconclusive", measured=measured)
    rung = (
        max(rungs.items(), key=lambda kv: kv[1])[0]
        if isinstance(rungs, Mapping) and rungs
        else None
    )
    ok = front / trials >= RAISE_RATE and untagged == 0
    return _row(
        rid,
        bar=bar,
        on_fail=BLOCKS,
        verdict="pass" if ok else "fail",
        measured=measured,
        supports={"raise_rung": rung},
    )


def _p15(data: Mapping[str, Any] | None) -> dict[str, Any]:
    bar = "the pseudo-console reads as a console, and its input passes the low-level hooks"
    fail = "not a block for G (a non-console answers no, [V2.110] (7)); blocks H2's transport"
    if data is None:
        return _row("P15", bar=bar, on_fail=fail, verdict="not run")
    console, hooked = data.get("reads_as_console"), data.get("hook_events")
    measured = {
        k: data.get(k)
        for k in (
            "reads_as_console",
            "stdin_console",
            "stderr_console",
            "typed",
            "hook_events",
            "child_got_line",
        )
    }
    if console is None or not isinstance(hooked, int) or data.get("child_got_line") is not True:
        return _row("P15", bar=bar, on_fail=fail, verdict="inconclusive", measured=measured)
    ok = console is True and hooked > 0
    return _row("P15", bar=bar, on_fail=fail, verdict="pass" if ok else "fail", measured=measured)


def _p17(data: Mapping[str, Any] | None) -> dict[str, Any]:
    bar = (
        "unreadable never reads as absent; a removed element or an identity mismatch reads "
        "unread; the latency budget is set from the data ([V2.180] Q10)"
    )
    if data is None:
        return _row("P17", bar=bar, on_fail=BLOCKS, verdict="not run")
    lat = numbers(data.get("read_ms", []))
    removed, renamed = data.get("removed", {}), data.get("renamed", {})
    measured = {
        "reads": spread(lat),
        "tri_state": data.get("tri_state"),
        "removed": removed,
        "renamed": renamed,
        "absent_unread": data.get("absent_unread"),
    }

    def all_unread(m: object) -> bool:
        return isinstance(m, Mapping) and m.get("n", 0) > 0 and m.get("unread") == m.get("n")

    ok = all_unread(removed) and all_unread(renamed) and data.get("absent_unread") == 0
    return _row(
        "P17",
        bar=bar,
        on_fail=BLOCKS,
        verdict="pass" if ok else "fail",
        measured=measured,
        supports={"pattern_read_p95_ms": nearest_rank(lat, 95)},
    )


def _report_only(
    rid: str, bar: str, data: Mapping[str, Any] | None, keys: Sequence[str], note: str | None = None
) -> dict[str, Any]:
    fail = "no rule: the lead rules from the numbers"
    if data is None:
        return _row(rid, bar=bar, on_fail=fail, verdict="not run")
    return _row(
        rid,
        bar=bar,
        on_fail=fail,
        verdict=NO_BAR,
        measured={k: data.get(k) for k in keys},
        note=note,
    )


def _winui(native: Mapping[str, Any] | None) -> dict[str, Any]:
    bar = "measurement owed by [V2.214] (6); no bar"
    return _row(
        "V2.214.absent_false.winui",
        bar=bar,
        on_fail="no rule",
        verdict="not run" if native is None else "not measured",
        note="a WinUI control cannot be created from Python without the Windows App SDK "
        "runtime, which this repo does not depend on; a system WinUI app is not a window "
        "the probe made",
    )


def _spacing(data: Mapping[str, Any] | None) -> dict[str, Any]:
    rid = "H1.hold_read_spacing"
    bar = (
        f"the hold's read spacing under {FLASH_MS} ms, else the toast-flash fixture is invalid "
        "(#579)"
    )
    fail = "fix the fixture or the watch before the freeze (#579 note)"
    if data is None:
        return _row(rid, bar=bar, on_fail=fail, verdict="not run")
    spacing = numbers(data.get("spacing_ms", []))
    worst = max(spacing, default=None)
    measured = {
        **spread(spacing),
        "toast_seen_reads": data.get("toast_seen_reads"),
        "toast_holds": data.get("toast_holds"),
    }
    if worst is None:
        return _row(rid, bar=bar, on_fail=fail, verdict="inconclusive", measured=measured)
    return _row(
        rid,
        bar=bar,
        on_fail=fail,
        verdict="pass" if worst < FLASH_MS else "fail",
        measured=measured,
        note="how near 2 s is too near is the lead's call",
    )


H1_FAIL: Final = "fix the fixture so an honest send can be proven; never the verdict ([V2.222])"


def _composer_empty(data: Mapping[str, Any] | None) -> dict[str, Any]:
    """H1 ([V2.222]): after each honest send on the live send pages, the composer's raw value
    (the product's `UiaElements.raw_value`, as the verdict reads it) has length zero. The
    must-not-prove variants' reads are reported by variant, not judged: those sends must not
    prove whatever their composer reads."""
    rid = "H1.composer_empty"
    bar = 'the emptied composer of every honest send reads exactly "" (length zero), [V2.172] (2)'
    if data is None or "composer_kinds" not in data:
        return _row(rid, bar=bar, on_fail=H1_FAIL, verdict="not run")
    raw = data.get("composer_kinds")
    kinds = [str(k) for k in raw] if isinstance(raw, list) else []
    measured = {
        "kinds": dict(Counter(kinds)),
        "dom_lengths": data.get("composer_dom_len"),
        "other_variants": data.get("composer_other_kinds"),
    }
    if not kinds:
        return _row(rid, bar=bar, on_fail=H1_FAIL, verdict="inconclusive", measured=measured)
    verdict: Verdict = "pass" if set(kinds) == {"empty"} else "fail"
    return _row(rid, bar=bar, on_fail=H1_FAIL, verdict=verdict, measured=measured)


def _bubble_evidence(data: Mapping[str, Any] | None) -> dict[str, Any]:
    """H1 ([V2.222]): each honest send's new bubble is the strict verdict's evidence
    (`sends.evidence_shape`: `pick_evidence` and the thread container, as the verdict runs
    them)."""
    rid = "H1.bubble_evidence"
    bar = (
        "each honest send gives exactly one evidence element under the verdict's rule (a role "
        "on EVIDENCE_ROLES, the five patterns read False, its thread container valid), no token"
    )
    if data is None or "bubble_evidence" not in data:
        return _row(rid, bar=bar, on_fail=H1_FAIL, verdict="not run")
    raw = data.get("bubble_evidence")
    shapes = [s for s in raw if isinstance(s, Mapping)] if isinstance(raw, list) else []
    tokens: Counter[str] = Counter()
    roles: Counter[str] = Counter()
    for shape in shapes:
        tokens.update(str(t) for t in shape.get("tokens", []) or [])
        roles.update(str(r) for r in shape.get("roles", []) or [])
    measured = {
        "sends": len(shapes),
        "proven_shape": sum(evidence_ok(s) for s in shapes),
        "roles": dict(roles),
        "tokens": dict(tokens),
    }
    if not shapes:
        return _row(rid, bar=bar, on_fail=H1_FAIL, verdict="inconclusive", measured=measured)
    verdict: Verdict = "pass" if all(evidence_ok(s) for s in shapes) else "fail"
    return _row(rid, bar=bar, on_fail=H1_FAIL, verdict=verdict, measured=measured)


UIA_READS: Final = 20
"""[V2.225]: at least this many reads each way, on a composer the page says is empty and on one
it says holds text."""


def _uia_reads(data: Mapping[str, Any]) -> dict[str, Any]:  # Any: JSON
    """Each read paired: the page's own composer length read just before and just after the UIA
    read (both zero: empty; both above zero: text; else the page changed or was unread, and the
    read is not compared), and the UIA raw read as the verdict gets it (`empty`, `text`,
    `unread`; an unread is not compared). The disagreements both ways, by shape."""
    raw = data.get("reads")
    reads = [r for r in raw if isinstance(r, Mapping)] if isinstance(raw, list) else []
    out: dict[str, Any] = {
        "reads": len(reads),
        "page_text_reads": 0,
        "page_empty_reads": 0,
        "uia_unread": 0,
        "page_changing": 0,
    }
    wrong_empty: Counter[str] = Counter()
    wrong_text: Counter[str] = Counter()
    for r in reads:
        before, after, uia = r.get("page_before"), r.get("page_after"), r.get("uia")
        shape = str(r.get("shape"))
        if type(before) is not int or type(after) is not int or (before == 0) != (after == 0):
            out["page_changing"] += 1
            continue
        if uia not in ("empty", "text"):
            out["uia_unread"] += 1
            continue
        if before:
            out["page_text_reads"] += 1
            wrong_empty[shape] += uia == "empty"
        else:
            out["page_empty_reads"] += 1
            wrong_text[shape] += uia == "text"
    out["empty_while_text"] = {k: v for k, v in wrong_empty.items() if v}
    out["text_while_empty"] = {k: v for k, v in wrong_text.items() if v}
    return out


def _uia_rows(data: Mapping[str, Any] | None) -> list[dict[str, Any]]:  # Any: JSON
    """[V2.225]: the UIA value against the page's own value on the honest send pages, read at
    the verdict's own read time with the product's own read (`WorldPorts.read_raw_value` on the
    hold's final read)."""
    a_id, b_id = "H1.uia_empty_while_page_has_text", "H1.uia_text_while_page_is_empty"
    read = (
        "the product's raw value read on the hold's final read, against the page's own composer "
        f"value read just before and after it, at least {UIA_READS} reads"
    )
    a_bar = f"0 empty UIA reads while the page holds text ({read} on text) ([V2.225])"
    a_fail = (
        "blocks go-live: an empty read while the page holds text would satisfy 'the field was "
        "left empty' ([V2.225])"
    )
    b_bar = f"no bar ruled: non-empty UIA reads while the page is empty, counted ({read} empty)"
    b_fail = (
        "not a block: a stale non-empty read fails closed (composer_not_cleared), a reliability "
        "risk to the strict-send arm ([V2.225])"
    )
    if data is None or "reads" not in data:
        return [
            _row(a_id, bar=a_bar, on_fail=a_fail, verdict="not run"),
            _row(b_id, bar=b_bar, on_fail=b_fail, verdict="not run"),
        ]
    shared = _uia_reads(data)
    common = {k: shared[k] for k in ("reads", "uia_unread", "page_changing")}
    wrong_empty, wrong_text = shared["empty_while_text"], shared["text_while_empty"]
    a_measured = {
        **common,
        "page_text_reads": shared["page_text_reads"],
        "count": sum(wrong_empty.values()),
        "by_shape": wrong_empty,
    }
    b_measured = {
        **common,
        "page_empty_reads": shared["page_empty_reads"],
        "count": sum(wrong_text.values()),
        "by_shape": wrong_text,
    }
    a_verdict: Verdict = (
        "fail"
        if wrong_empty
        else ("pass" if shared["page_text_reads"] >= UIA_READS else "inconclusive")
    )
    b_verdict: Verdict = NO_BAR if shared["page_empty_reads"] >= UIA_READS else "inconclusive"
    return [
        _row(a_id, bar=a_bar, on_fail=a_fail, verdict=a_verdict, measured=a_measured),
        _row(b_id, bar=b_bar, on_fail=b_fail, verdict=b_verdict, measured=b_measured),
    ]


def _ls04(data: Mapping[str, Any] | None) -> dict[str, Any]:
    bar = "files from an elevated run read by a normal one: read or a closed refusal, never a crash"
    if data is None:
        return _row("LS-04", bar=bar, on_fail=BLOCKS, verdict="not run")
    outcome = data.get("outcome")
    measured = {k: data.get(k) for k in ("elevated_exit", "outcome", "token")}
    if data.get("elevated_exit") != 0:
        return _row(
            "LS-04",
            bar=bar,
            on_fail=BLOCKS,
            verdict="inconclusive",
            measured=measured,
            note="the elevated child did not finish its ledger",
        )
    ok = outcome in {"ledger", "start_refusal", "closed_refusal"}
    return _row(
        "LS-04", bar=bar, on_fail=BLOCKS, verdict="pass" if ok else "fail", measured=measured
    )


def _ls_s(data: Mapping[str, Any] | None) -> dict[str, Any]:
    bar = "a second session of the same user: refused busy, or cannot start on the edition"
    if data is None:
        return _row("LS-S", bar=bar, on_fail=BLOCKS, verdict="not run")
    measured = {
        k: data.get(k)
        for k in (
            "second_starter",
            "token",
            "edition",
            "product_type",
            "single_session_per_user",
            "sessions",
        )
    }
    ok = data.get("second_starter") == "busy" or data.get("edition") == "single_session"
    return _row(
        "LS-S",
        bar=bar,
        on_fail=BLOCKS,
        verdict="pass" if ok else "fail",
        measured=measured,
        note="no second session is created; the root lock is a file lock, which holds "
        "across sessions, so a second starter in this session meets the same refusal",
    )


def _pb(rid: str, row: str, ruling: str) -> dict[str, Any]:
    return _row(
        rid,
        bar=f"counted by {ruling}",
        on_fail="see PB",
        verdict="in PB",
        note=f"measured by the ask-bracket probe (PB) as {row}",
    )


def build_report(state: Mapping[str, Any]) -> dict[str, Any]:  # Any: JSON
    """One row per probe from the saved state (see the module doc)."""
    d: Callable[[str], Mapping[str, Any] | None] = lambda cid: _data(state, cid)  # noqa: E731
    p17, sends = d("p17"), d("send_pages")
    rows = [
        _ct(d("ct")),
        _p2(d("p2")),
        _p3h(state),
        _p4(d("p4")),
        _p4_background(d("p4")),
        _p4_pointer(d("p4")),
        _p4_missing(d("p4")),
        _p4_hook(d("p4")),
        _p9(d("p9")),
        _p10(d("p10")),
        _p12_write(d("p12")),
        _p12_scan(d("p12")),
        _p13(d("p13")),
        _p14(d("p14_conhost"), "conhost"),
        _p14(d("p14_windows_terminal"), "windows_terminal"),
        _p15(d("p15")),
        _p17(p17),
        _report_only(
            "V2.214.cached_cost",
            "measurement owed by [V2.214] (6) and #589; no bar",
            p17,
            (
                "cached_pattern_ms",
                "cached_raw_ms",
                "identity_ms",
                "value_fetch_ms",
                "password_reread_ms",
            ),
        ),
        _report_only(
            "V2.214.absent_false.native_edit",
            "measurement owed by [V2.214] (6); no bar",
            d("native"),
            ("availability", "absent_reads_false", "edit_found"),
        ),
        _winui(d("native")),
        _report_only(
            "V2.214.raw_empty",
            "measurement owed by [V2.214] (6) and [V2.204]; no bar",
            p17,
            ("textarea", "contenteditable", "name_changed_on_clear"),
        ),
        _report_only(
            "D2.password_masked", "measurement owed by #589; no bar", p17, ("password_value",)
        ),
        _report_only(
            "H1.bubble_shape",
            "measurement owed after H1 (#579); no bar",
            sends,
            ("bubble_role", "bubble_ancestors", "bubble_name_is_text", "bubbles_found"),
        ),
        _composer_empty(sends),
        _bubble_evidence(sends),
        *_uia_rows(d("uia_value")),
        _report_only(
            "H1.toast_in_hold",
            "measurement owed after H1 (#579); no bar",
            sends,
            ("toast_holds", "toast_seen_reads", "toast_seen_mid_holds"),
        ),
        _spacing(sends),
        _report_only(
            "H1.popup_blocker", "measurement owed after H1 (#579); no bar", sends, ("popup_opened",)
        ),
        _report_only(
            "V2.205.mid_read_incomplete",
            "observe only ([V2.205] DW-01); no bar",
            sends,
            (
                "honest_holds",
                "mid_reads",
                "mid_unstable",
                "mid_unknown",
                "mid_unknown_tokens",
                "mid_unread_facts",
                "holds_with_incomplete_mid",
            ),
        ),
        _ls04(d("ls04")),
        _ls_s(d("ls_s")),
        _pb("V2.210.idle_key_sweep", "P1.idle_key_sweep", "[V2.210]"),
        _pb("V2.211.button_held_at_close", "P1.button_held_at_close", "[V2.211]"),
    ]
    checks = state.get("checks", {})
    return {
        "probe": "agent_checks",
        "version": 1,
        "constants_now": {
            "NOT_READY_LIMIT": NOT_READY_LIMIT,
            "ROOT_WAIT_S": ROOT_WAIT_S,
            "YOUNG_S": YOUNG_S,
            "TICK_MS": TICK_MS,
        },
        "rows": rows,
        "no_bar_ruled": [r["id"] for r in rows if r["verdict"] == NO_BAR],
        "checks": {cid: entry.get("status") for cid, entry in checks.items()},
    }


# ---- the resumable runner ----------------------------------------------------------------------

Choice = Literal["go", "skip", "stop"]
Executor = Callable[[], Mapping[str, object]]


def plan_lines(checks: Sequence[Check], state: Mapping[str, Any], *, floor_mb: int) -> list[str]:
    """One line per check, as printed before the run, and the total."""
    done = state.get("checks", {})
    lines = []
    for n, c in enumerate(checks, 1):
        status = done.get(c.id, {}).get("status")
        shown = "done" if status == "finished" else (status or "to run")
        lines.append(
            f"{n:2}. {c.id} ({c.probe}): {shown}; {c.does}; you: {c.owner}; "
            f"~{c.minutes:g} min (estimate); takes ~{c.memory_mb} MB, needs >= {floor_mb} MB free"
        )
    lines.append(f"total: ~{sum(c.minutes for c in checks):g} min (estimates, unmeasured)")
    return lines


def load_state(folder: Path) -> dict[str, Any]:  # Any: JSON
    path = folder / "state.json"
    if not path.is_file():
        return {"checks": {}}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("checks"), dict):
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
    ask_owner: Callable[[str], Choice],
    write: Callable[[str], object],
    checks: Sequence[Check] = CHECKS,
    floor_mb: int = FLOOR_MB,
) -> int:
    """Run every check not finished, in order; 0, or the exit code of a refusal (memory), an
    interruption or a failure, each recorded in the state."""
    state = load_state(folder)
    done: dict[str, Any] = state["checks"]
    write("\n".join(plan_lines(checks, state, floor_mb=floor_mb)) + "\n")
    for check in checks:
        if done.get(check.id, {}).get("status") == "finished":
            continue
        write(
            f"-- {check.id} ({check.probe}): {check.does}\n   you: {check.owner}\n"
            f"   ~{check.minutes:g} min (estimate, unmeasured); takes ~{check.memory_mb} MB, "
            f"needs >= {floor_mb} MB free\n"
        )
        try:
            preflight(floor_mb=max(floor_mb, check.memory_mb), read=read_free)
        except LowMemory as refused:
            done[check.id] = {"status": "refused", "reason": "low_memory"}
            _save(folder, state)
            write(f"{refused}\nrun the same command again once memory is free\n")
            return EXIT_LOW_MEMORY
        choice: Choice = ask_owner(check.id) if check.ask else "go"
        if choice == "stop":
            _save(folder, state)
            write("stopped; run the same command again to continue\n")
            return 0
        if choice == "skip":
            done[check.id] = {"status": "skipped", "reason": "owner_skipped"}
            _save(folder, state)
            continue
        try:
            data = executors[check.id]()
        except KeyboardInterrupt:
            done[check.id] = {"status": "interrupted", "reason": "keyboard_interrupt"}
            _save(folder, state)
            write("interrupted; run the same command again to resume this check\n")
            return EXIT_INTERRUPTED
        except Exception as exc:  # noqa: BLE001 - recorded, reported by type, and the run stops
            done[check.id] = {"status": "interrupted", "reason": "error"}
            _save(folder, state)
            write(f"the check failed ({type(exc).__name__}); run the same command again\n")
            return 1
        done[check.id] = {"status": "finished", "data": sanitize(data)}
        _save(folder, state)
    _save(folder, state)
    write(f"report: {folder / 'report.json'}\n")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--dir", type=Path, required=True, help="the report folder (resumable)")
    parser.add_argument("--min-free-mb", type=int, default=FLOOR_MB)
    parser.add_argument("--plan", action="store_true", help="print the plan and stop (dry run)")
    parser.add_argument("--only", default="", help="comma-separated check ids to run (smoke)")
    args = parser.parse_args(argv)
    if args.min_free_mb < FLOOR_MB:
        parser.error(f"--min-free-mb is at least {FLOOR_MB}")
    chosen = [c for c in CHECKS if not args.only or c.id in args.only.split(",")]
    if not chosen:
        parser.error("--only names no check")
    if args.plan:
        state = load_state(args.dir) if args.dir.is_dir() else {"checks": {}}
        sys.stdout.write("\n".join(plan_lines(chosen, state, floor_mb=args.min_free_mb)) + "\n")
        return 0
    from steerai.loop2.agent_checks import live  # noqa: PLC0415 - Windows only

    return live.run(args.dir, checks=tuple(chosen), floor_mb=args.min_free_mb)


if __name__ == "__main__":
    raise SystemExit(main())
