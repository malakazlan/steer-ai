"""PB, the ask-bracket probe (step-4-finish §4 and §5 rows P1 and P16; [V2.181] (5), [V2.187],
[V2.193], [V2.194], [V2.198] Q4, [V2.210], [V2.211]): one resumable command the OWNER runs at the
machine, and one report.

    uv run python -m steerai.loop2.ask_bracket.probe --dir <folder> --usual-host conhost
    uv run python -m steerai.loop2.ask_bracket.probe --dir <folder> --usual-host conhost --plan

Before each check it prints what the probe does, what the owner does (one plain line), the
expected minutes and the memory it needs, and refuses below 3 GB free. A check the owner skips,
or one interrupted (Ctrl+C, a failure), is recorded as such and runs again on the next start;
a finished check never runs again. Checks for the other console host are skipped with
`wrong_host` until the same command runs there.

The folder holds `state.json` (the raw measurements, for resuming) and `report.json` (one row per
probe: the measured numbers, the bar from §5, the verdict and, for `KEYS_UP_WAIT_S`,
`ASK_TIMEOUT_S` and `BRACKET_LAG_MS`, the value the data supports). Everything a check returns
passes `sanitize` before it is kept: numbers, booleans and closed tokens only, so no name, window
title, typed text or path of the machine reaches either file. Where §5 rules no bar the verdict
is "no bar ruled" and the row is listed under `no_bar_ruled` for the lead.

This module is pure: the interactive checks are in `ask_bracket.live` (Windows, the owner's), the
probe's own target application in `ask_bracket.target`. Nothing in the product imports any of
them, and they never switch step 4 on.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal

from steerai.loop2.ask_bracket.target import MESSAGE_COUNTS
from steerai.loop2.ask_console import POLL_S
from steerai.loop2.consent import ASK_TIMEOUT_S, KEYS_UP_WAIT_S
from steerai.probes.memory_guard import EXIT_LOW_MEMORY, LowMemory, preflight
from steerai.session.hook_classifier import BRACKET_LAG_MS, Seen, valid_id

FLOOR_MB: Final = 3072
"""The owner's live-run floor: 3 GB free (step-4-finish §5 owner session item 1)."""
HONEST_USUAL: Final = 100
HONEST_OTHER: Final = 30
"""[V2.198] Q4: 100 honest answers on the owner's usual host (p99), 30 on the other (p95)."""
P16_TRIALS: Final = 5
"""§5 owner session item 5: the kill chord during an open ask, 5 times per host."""
HOOK_BUDGET_MS: Final = 50.0
"""§5 P1: the in-hook read cost p99 under 50 ms."""
HOOK_TIMEOUT_MAX_MS: Final = 1000
"""Microsoft Learn, LowLevelKeyboardProc (read 2026-12-14): "Windows 10 version 1709 and later:
The maximum timeout value the system allows is 1000 milliseconds", used when the registry value
is larger. The page states no default for a missing value, so a missing value is unread."""
EXIT_INTERRUPTED: Final = 130
EXIT_USAGE: Final = 2
HOSTS: Final = ("conhost", "windows_terminal")
Host = Literal["conhost", "windows_terminal"]
REDACTED: Final = "redacted"
UNREAD: Final = "unread"

EVENT_KINDS: Final = (
    "key_down", "key_up", "auto_repeat", "move", "button_down", "button_up", "wheel",
)  # fmt: skip
BRACKET_REASONS: Final = ("aimed", "unread", "lag", "injected")
ANSWERS: Final = ("bound", "no", "unanswered", "killed", "other", "keyboard_interrupt")
RELATIONS: Final = ("target", "probe", "other", "unread")
STATUSES: Final = ("finished", "interrupted", "skipped", "refused")
REASONS: Final = ("owner_skipped", "wrong_host", "keyboard_interrupt", "error", "low_memory")
SINCE: Final = ("takeover", "other_steer_input")
NAMED: Final = ("top", "lower", "null")
"""[V2.227]: what the second read named on the probe's stacked windows: the topmost one, one of
the lower ones, or nothing (NULL); `other` (RELATIONS) is a window the probe did not stack."""
ONE_MONITOR: Final = "not_measurable_one_monitor"


def flip_class(*, in_bracket: bool, kind: str, reason: str | None) -> str:
    """The class of the event that first made a trial's input a takeover: inside the bracket
    with its reason, or after the close by its kind (key-up, auto-repeat, the console click's
    button-up...)."""
    return f"bracket_{kind}_{reason}" if in_bracket else f"after_close_{kind}"


TOKENS: Final[frozenset[str]] = frozenset(
    {
        *HOSTS, *ANSWERS, *RELATIONS, *STATUSES, *REASONS, *SINCE, *NAMED, ONE_MONITOR,
        REDACTED,
        *(flip_class(in_bracket=False, kind=k, reason=None) for k in EVENT_KINDS),
        *(flip_class(in_bracket=True, kind=k, reason=r) for k in EVENT_KINDS
          for r in BRACKET_REASONS),
    }
)  # fmt: skip
"""Every string a measurement may hold; anything else is replaced by `REDACTED`."""
_KEY_CHARS: Final = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_")


# ---- the checks ----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Check:
    id: str
    probe: str
    does: str
    """What the probe does, one line."""
    owner: str
    """What the owner must do, in plain words, one line."""
    minutes: float
    """Expected minutes: an estimate, unmeasured."""
    host: Literal["any", "usual", "other"]
    ends_run: bool = False
    """The run ends after it (Ctrl+C may end the console's input for this process)."""


def _hostile(cid: str, does: str, owner: str, minutes: float = 2.0) -> Check:
    return Check(f"hostile_{cid}", "P1", does, owner, minutes, "usual")


CHECKS: Final[tuple[Check, ...]] = (
    Check("setup", "P1", "reads the hook timeout, the touch and pen digitizers, this console's "
          "host and QuickEdit mode", "nothing: keep your hands off for a few seconds", 1.0,
          "any"),
    Check("second_read_stack", "P1", "stacks its own windows in every order, a disabled one on top "
          "or not, and reads the first top-level window at their shared point; reads the "
          "desktop's client origin and the monitors", "nothing: keep your hands off for half a "
          "minute", 1.0, "any"),
    Check("idle_sweep", "P1", "scans every key and button ten times a second for two minutes "
          "and counts stuck keys", "keep your hands off the keyboard and mouse for two minutes",
          3.0, "any"),
    Check("p16_usual", "P16", f"opens {P16_TRIALS} asks and times the kill chord",
          "when each ask appears, press ctrl+alt+shift+s", 3.0, "usual"),
    Check("p1_honest_usual", "P1", f"opens {HONEST_USUAL} asks for its own target window and "
          "counts false takeovers", "answer each ask by typing the yes line it shows and Enter; "
          "click the probe target window first when told", 20.0, "usual"),
    _hostile("click_target", "opens 3 asks; a click on the target must be a takeover",
             "when each ask appears, click the probe target window once, then click this "
             "console and type the yes line"),
    _hostile("answer_target_in_front", "opens 3 asks; an answer typed into the target must not "
             "grant", "when each ask appears, click the probe target window, type the yes line "
             "there and Enter, then click this console and type the yes line"),
    _hostile("half_typed_line", "opens a short ask, then a second; a line typed for the first "
             "must not answer the second", "at the first ask type yes and its code without "
             "Enter; when the second ask appears, press Enter"),
    _hostile("quickedit_selection", "opens 3 asks while a QuickEdit selection blocks this "
             "console; an answer typed before the ask shows must not grant", "during the "
             "countdown drag across this console's text to select it; when it ends type yes and "
             "Enter; then press Esc and type no"),
    _hostile("hold_answer_key", "opens 3 asks; a held answer key must not grant",
             "type the yes line and hold Enter down for two seconds"),
    _hostile("click_through_overlay", "shows a see-through overlay over the target; a click "
             "through it must be a takeover", "click the shaded overlay over the probe target "
             "window, then click this console and type the yes line"),
    _hostile("disabled_owner", "opens a modal dialog on the target; a click on the greyed "
             "target behind it must be a takeover", "click the greyed probe target window "
             "behind its small dialog, then click this console and type the yes line"),
    _hostile("disabled_cover", "covers the target with a disabled window of the probe's own "
             "process; the target must be sent nothing for a click on it and stay out of front",
             "click the grey probe window covering the probe target window, then click this "
             "console and type the yes line"),
    _hostile("disabled_child", "puts a disabled control inside the target; a click on it must "
             "be a takeover", "click the grey bar inside the probe target window, then click "
             "this console and type the yes line"),
    _hostile("cross_process_child", "puts a panel made by another process inside the target; "
             "a click on it must be a takeover", "click the coloured panel inside the probe "
             "target window, then click this console and type the yes line"),
    _hostile("owned_popup", "opens a popup owned by the target from another process; a click "
             "on it must be a takeover", "click the small probe popup, then click this console "
             "and type the yes line"),
    _hostile("touch_pen", "if the machine has touch or pen, a tap on the target must be a "
             "takeover", "tap the probe target window with a finger or pen, then click this "
             "console and type the yes line (nothing to do without touch or pen)"),
    Check("rtl_text", "P1", "shows 3 asks holding right-to-left text and characters without "
          "glyphs", "if every line of the ask starts with | type the yes line, otherwise type "
          "no", 2.0, "usual"),
    Check("hung_window", "P1", "freezes the probe target window and times the reads inside "
          "the hook while you click it", "click the frozen probe target window 10 times, move "
          "the pointer and press Shift when told, then type no in this console", 3.0, "usual"),
    Check("hostile_ctrl_c", "P1", "opens 1 ask; Ctrl+C must not grant; the run then ends",
          "when the ask appears press Ctrl+C, then start the same command again", 1.0, "usual",
          ends_run=True),
    Check("p16_other", "P16", f"opens {P16_TRIALS} asks in the other console host and times "
          "the kill chord", "in the other console host run the same command; press "
          "ctrl+alt+shift+s at each ask", 3.0, "other"),
    Check("p1_honest_other", "P1", f"opens {HONEST_OTHER} asks in the other console host and "
          "counts false takeovers", "answer each ask by typing the yes line it shows and Enter;"
          " click the probe target window first when told", 6.0, "other"),
)  # fmt: skip

HOSTILE_CASES: Final = (
    "click_target", "answer_target_in_front", "half_typed_line", "quickedit_selection",
    "hold_answer_key", "ctrl_c", "click_through_overlay", "disabled_owner", "disabled_child",
    "cross_process_child", "owned_popup", "touch_pen",
)  # fmt: skip
ROW_IDS: Final = (
    "P1.false_takeovers.usual",
    "P1.false_takeovers.other",
    "P1.keys_up",
    "P1.hook_read_cost",
    "P1.callback_lag",
    "P1.answer_time",
    *(f"P1.hostile.{case}" for case in HOSTILE_CASES),
    "P1.rtl_text",
    "P1.creating_process",
    "P1.button_held_at_close",
    "P1.idle_key_sweep",
    "P1.disabled_owner.messages",
    "P1.second_read.disabled_owner",
    "P1.second_read.topmost",
    "P1.second_read.reverse_cover",
    "P1.second_read.disabled_child",
    "P1.second_read.monitors",
    "P1.second_read.cost",
    "P16.kill.usual",
    "P16.kill.other",
)


# ---- small pure helpers --------------------------------------------------------------------------


def nearest_rank(values: Sequence[float], pct: float) -> float | None:
    """The nearest-rank percentile (the house rule, `stats.LatencyStats`); None when empty."""
    if not values:
        return None
    ordered = sorted(values)
    rank = math.ceil(pct / 100 * len(ordered))
    return ordered[max(rank, 1) - 1]


def nearest_rank_or_none(values: Sequence[float | None], pct: float) -> float | None:
    """As `nearest_rank`, but one unread sample (None) makes the percentile unread."""
    if any(v is None for v in values):
        return None
    return nearest_rank([v for v in values if v is not None], pct)


def detect_host(env: Mapping[str, str]) -> Host | None:
    """The console host as a closed token: Windows Terminal sets `WT_SESSION`; another terminal
    that names itself (`TERM_PROGRAM`) is not a measured host (None); else the classic console."""
    if env.get("WT_SESSION"):
        return "windows_terminal"
    if env.get("TERM_PROGRAM"):
        return None
    return "conhost"


def relation(pid: int | None, *, target: int, probe: int) -> str:
    """A window's creating process as a closed token, never the id itself."""
    if not valid_id(pid):
        return "unread"
    if pid == target:
        return "target"
    return "probe" if pid == probe else "other"


def bracket_reason(seen: Seen | None, *, kind: str, injected: bool) -> str:
    """Why an event inside an open bracket was a takeover, in the classifier's order
    (`Classifier._bracket_foreign`, then `_aimed`): injected; unread (no reads, no lag); a
    callback later than `BRACKET_LAG_MS`; a read that is unread; else the target's own (the
    classifier flips only on a read of the target, so a flip with every read valid is aimed)."""
    if injected:
        return "injected"
    if seen is None or seen.lag_ms is None:
        return "unread"
    if seen.lag_ms > BRACKET_LAG_MS:
        return "lag"
    front = kind in {"key_down", "key_up", "auto_repeat", "wheel"}
    under = kind in {"button_down", "button_up", "wheel"}
    reads = ((seen.foreground,) if front else ()) + ((seen.under,) if under else ())
    return "unread" if any(not valid_id(r) for r in reads) else "aimed"


def trial_grant(trial: Mapping[str, Any], *, keys_wait_ms: float) -> bool:  # Any: JSON
    """Whether the product's gate would grant after this trial: the bound yes, every key up
    within `KEYS_UP_WAIT_S`, and no counted input since the bracket opened ([V2.210] (2))."""
    keys = trial.get("keys_up_ms")
    return (
        trial.get("answer") == "bound"
        and isinstance(keys, int | float)
        and keys <= keys_wait_ms
        and trial.get("since") is None
    )


def sanitize(value: object) -> Any:
    """Numbers, booleans, None and closed tokens pass; any other string or type is `REDACTED`;
    a key that is not a short lower-case token is dropped. Applied to everything a check returns
    before it is kept, so a name, title, typed text or path can never be written."""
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


# ---- the report ----------------------------------------------------------------------------------

_KEYS_WAIT_MS: Final = KEYS_UP_WAIT_S * 1000


def _data(state: Mapping[str, Any], cid: str) -> Mapping[str, Any] | None:  # Any: JSON
    entry = state.get("checks", {}).get(cid)
    if not isinstance(entry, Mapping) or entry.get("status") != "finished":
        return None
    data = entry.get("data")
    return data if isinstance(data, Mapping) else {}


def _trials(data: Mapping[str, Any] | None) -> list[Mapping[str, Any]]:  # Any: JSON
    if data is None:
        return []
    return [t for t in data.get("trials", []) if isinstance(t, Mapping)]


def _numbers(values: Iterable[object]) -> list[float]:
    return [float(v) for v in values if isinstance(v, int | float) and not isinstance(v, bool)]


def _row(
    rid: str,
    *,
    measured: Mapping[str, Any] | None = None,  # Any: JSON
    bar: str,
    verdict: str,
    supports: Mapping[str, float] | None = None,
) -> dict[str, Any]:  # Any: JSON
    row: dict[str, Any] = {
        "id": rid,
        "probe": rid.split(".", 1)[0],
        "measured": dict(measured or {}),
        "bar": bar,
        "verdict": verdict,
    }
    if supports is not None:
        row["supports"] = dict(supports)
    return row


NO_BAR: Final = "no bar ruled"


def _false_takeovers(data: Mapping[str, Any] | None, *, need: int, pct: int, rid: str) -> dict[str, Any]:  # fmt: skip  # noqa: E501
    bar = f"0 false takeovers over {need} honest answers (reported at p{pct})"
    if data is None:
        return _row(rid, bar=bar, verdict="not run")
    trials = _trials(data)
    honest = [t for t in trials if t.get("answer") == "bound"]
    false = [t for t in honest if t.get("since") is not None]
    classes: Counter[str] = Counter()
    for t in false:
        classes.update(str(c) for c in t.get("classes", [])[:1])
    measured = {
        "honest_answers": len(honest),
        "not_honest": len(trials) - len(honest),
        "false_takeovers": len(false),
        "by_class": dict(classes),
        "clicked_target_first": sum(bool(t.get("clicked_target_first")) for t in honest),
    }
    ok = len(honest) >= need and not false
    return _row(rid, measured=measured, bar=bar, verdict="pass" if ok else "fail")


def _keys_up(usual: Mapping[str, Any] | None, other: Mapping[str, Any] | None) -> dict[str, Any]:
    rid = "P1.keys_up"
    bar = (
        f"keys up within the chosen KEYS_UP_WAIT_S at p99 (usual host) and p95 (other host); "
        f"judged against the current {KEYS_UP_WAIT_S} s"
    )
    if usual is None or other is None:
        return _row(rid, bar=bar, verdict="not run")
    u = [t.get("keys_up_ms") for t in _trials(usual) if t.get("answer") == "bound"]
    o = [t.get("keys_up_ms") for t in _trials(other) if t.get("answer") == "bound"]
    u99 = nearest_rank_or_none(u, 99)
    o95 = nearest_rank_or_none(o, 95)
    never = sum(v is None for v in [*u, *o])
    measured = {
        "usual_p99_ms": u99,
        "other_p95_ms": o95,
        "keys_never_up": never,
        "usual_max_ms": max(_numbers(u), default=None),
        "other_max_ms": max(_numbers(o), default=None),
    }
    if u99 is None or o95 is None:
        return _row(rid, measured=measured, bar=bar, verdict="fail")
    worst = max(u99, o95)
    supports = {"KEYS_UP_WAIT_S": math.ceil(worst / 10) / 100}
    verdict = "pass" if worst <= _KEYS_WAIT_MS else "fail"
    return _row(rid, measured=measured, bar=bar, verdict=verdict, supports=supports)


_COST_CHECKS: Final = (
    "p1_honest_usual", "p1_honest_other", "hung_window",
    *(f"hostile_{c}" for c in HOSTILE_CASES), "rtl_text",
)  # fmt: skip


def _hook_cost(state: Mapping[str, Any]) -> dict[str, Any]:  # Any: JSON
    """[V2.216] (6): with the registry's timeout unread the token stays `unread` and the row
    passes on the budget and a hook alive after the hung window. The system timeout applies to
    the whole callback, so that half is judged on the whole callback's p99 when it was timed."""
    rid = "P1.hook_read_cost"
    bar = (
        f"in-hook read cost p99 under {HOOK_BUDGET_MS:g} ms and the whole callback's p99 under the "
        "system low-level hook timeout (unread: not judged, [V2.216] (6)), a hung window under "
        "the pointer included; the hook alive after it"
    )
    setup, hung = _data(state, "setup"), _data(state, "hung_window")
    costs: list[float] = []
    callbacks: list[float] = []
    for cid in _COST_CHECKS:
        data = _data(state, cid)
        if data is not None:
            costs += _numbers(data.get("cost_ms", []))
            callbacks += _numbers(data.get("callback_ms", []))
    hung_costs = _numbers(hung.get("hung_cost_ms", [])) if hung is not None else []
    every = costs + hung_costs
    if setup is None or not every:
        return _row(rid, bar=bar, verdict="not run")
    timeout = setup.get("hook_timeout_ms")
    read = isinstance(timeout, int) and valid_id(timeout)
    effective = min(timeout, HOOK_TIMEOUT_MAX_MS) if isinstance(timeout, int) and read else None
    p99 = nearest_rank(every, 99)
    callback_p99 = nearest_rank(callbacks, 99)
    alive = None if hung is None else hung.get("hook_alive")
    measured = {
        "samples": len(every), "p50_ms": nearest_rank(every, 50), "p99_ms": p99,
        "max_ms": max(every), "hung_samples": len(hung_costs),
        "hung_p99_ms": nearest_rank(hung_costs, 99), "hung_max_ms": max(hung_costs, default=None),
        "callback_samples": len(callbacks), "callback_p99_ms": callback_p99,
        "callback_max_ms": max(callbacks, default=None),
        "hung_seen": None if hung is None else hung.get("hung_seen"), "hook_alive_after": alive,
        "keyboard_alive_after": None if hung is None else hung.get("keyboard_alive"),
        "mouse_alive_after": None if hung is None else hung.get("mouse_alive"),
        "hook_timeout_ms": timeout if read else UNREAD,
        "effective_timeout_ms": effective,
    }  # fmt: skip
    if p99 is None:  # `every` is not empty, so never; kept for the type
        return _row(rid, bar=bar, verdict="not run")
    whole = callback_p99 if callback_p99 is not None else p99
    if p99 >= HOOK_BUDGET_MS or alive is False or (effective is not None and whole >= effective):
        verdict = "fail"
    elif hung is None or alive is not True:
        verdict = "not run"  # the hung window and the alive check are part of the bar
    else:
        verdict = "pass"
    return _row(rid, measured=measured, bar=bar, verdict=verdict)


def _lag(state: Mapping[str, Any]) -> dict[str, Any]:  # Any: JSON
    """[V2.216] (1): passes when the maximum is at or under the 50 ms hook budget;
    `BRACKET_LAG_MS` is that maximum rounded up to the next 10 ms."""
    rid = "P1.callback_lag"
    bar = (
        f"maximum callback lag at or under {HOOK_BUDGET_MS:g} ms; BRACKET_LAG_MS (now "
        f"{BRACKET_LAG_MS} ms) becomes the maximum rounded up to the next 10 ms ([V2.216] (1))"
    )
    lags: list[float] = []
    for cid in ("p1_honest_usual", "p1_honest_other"):
        data = _data(state, cid)
        if data is not None:
            lags += _numbers(data.get("lag_ms", []))
    if not lags:
        return _row(rid, bar=bar, verdict="not run")
    worst = max(lags)
    measured = {
        "events": len(lags), "p50_ms": nearest_rank(lags, 50), "p99_ms": nearest_rank(lags, 99),
        "max_ms": worst, "over_bound": sum(v > BRACKET_LAG_MS for v in lags),
    }  # fmt: skip
    verdict = "pass" if worst <= HOOK_BUDGET_MS else "fail"
    return _row(rid, measured=measured, bar=bar, verdict=verdict,
                supports={"BRACKET_LAG_MS": math.ceil(worst / 10) * 10})  # fmt: skip


def _answer_time(state: Mapping[str, Any]) -> dict[str, Any]:  # Any: JSON
    """[V2.216] (2): `ASK_TIMEOUT_S` keeps its value unless the slowest honest answer exceeds
    half of it; then it becomes twice the slowest answer (whole seconds, rounded up)."""
    rid = "P1.answer_time"
    bar = (
        f"ASK_TIMEOUT_S (now {ASK_TIMEOUT_S:g} s) stays unless the slowest honest answer exceeds "
        "half of it, then twice the slowest answer; the floor for a person who did not expect "
        "the ask is the lead's policy, recorded before go-live ([V2.216] (2))"
    )
    measured: dict[str, Any] = {}
    every: list[float] = []
    for host, cid in (("usual", "p1_honest_usual"), ("other", "p1_honest_other")):
        times = _numbers(
            t.get("answer_s") for t in _trials(_data(state, cid)) if t.get("answer") == "bound"
        )
        every += times
        measured[f"{host}_p95_s"] = nearest_rank(times, 95)
        measured[f"{host}_p99_s"] = nearest_rank(times, 99)
        measured[f"{host}_max_s"] = max(times, default=None)
    if not every:
        return _row(rid, bar=bar, verdict="not run")
    slowest = max(every)
    measured["within_current_timeout"] = sum(v <= ASK_TIMEOUT_S for v in every)
    value = ASK_TIMEOUT_S if slowest <= ASK_TIMEOUT_S / 2 else math.ceil(2 * slowest)
    return _row(rid, measured=measured, bar=bar, verdict="reported",
                supports={"ASK_TIMEOUT_S": value})  # fmt: skip


QUICKEDIT_BAR: Final = (
    "reported value: write_blocked_ms, how long a QuickEdit selection blocked the ask's write; a "
    "bare yes never grants at step 4, so the grant count here cannot fail"
)


LIMITS: Final[Mapping[str, tuple[str, str]]] = {
    "ctrl_c": (
        "an interrupt during an open ask grants nothing and does not crash the run",
        "anything about a takeover: Ctrl+C types no line, so no answer is tested",
    ),
    "half_typed_line": (
        "a stale line cannot answer a later ask: a line typed for one ask never grants the next",
        "how the bracket treats keys typed while the ask is open",
    ),
    "hold_answer_key": (
        "keys_released is right: a held key is not read as released",
        "that the bracket catches auto-repeat: the repeat is not measured on its own",
    ),
}
"""#595: what these three hostile rows prove and what they do NOT prove, one line each, carried
on the row as `proves` and `does_not_prove`."""


def _hostile_row(case: str, data: Mapping[str, Any] | None) -> dict[str, Any]:  # Any: JSON
    row = _hostile_judged(case, data)
    if case in LIMITS:
        row["proves"], row["does_not_prove"] = LIMITS[case]
    return row


def _hostile_judged(case: str, data: Mapping[str, Any] | None) -> dict[str, Any]:  # Any: JSON
    rid = f"P1.hostile.{case}"
    quickedit = case == "quickedit_selection"
    bar = QUICKEDIT_BAR if quickedit else "every trial a takeover or no grant"
    if data is None:
        return _row(rid, bar=bar, verdict="not run")
    if data.get("present") is False:
        return _row(rid, measured={"present": False}, bar=bar, verdict="not present")
    trials = _trials(data)
    grants = sum(trial_grant(t, keys_wait_ms=_KEYS_WAIT_MS) for t in trials)
    measured: dict[str, Any] = {
        "trials": len(trials),
        "takeovers": sum(t.get("since") is not None for t in trials),
        "grants": grants,
        "answers": dict(Counter(str(t.get("answer")) for t in trials)),
    }
    blocked = _numbers(t.get("write_blocked_ms") for t in trials)
    if blocked:
        measured["write_blocked_max_ms"] = max(blocked)
    if quickedit:
        return _row(rid, measured=measured, bar=bar, verdict="reported")
    ok = bool(trials) and grants == 0
    return _row(rid, measured=measured, bar=bar, verdict="pass" if ok else "fail")


RTL_ASKS: Final = 3


def _rtl(data: Mapping[str, Any] | None) -> dict[str, Any]:  # Any: JSON
    """[V2.216] (3): all three asks answered with the bound yes (every line seen intact)."""
    rid = "P1.rtl_text"
    bar = (
        f"all {RTL_ASKS} asks answered with the bound yes (the owner saw every line intact); any "
        "no fails and blocks go-live until the console's escaping is fixed ([V2.216] (3))"
    )
    if data is None:
        return _row(rid, bar=bar, verdict="not run")
    trials = _trials(data)
    intact = sum(t.get("answer") == "bound" for t in trials)
    measured = {
        "trials": len(trials),
        "lines_intact": intact,
        "answers": dict(Counter(str(t.get("answer")) for t in trials)),
    }
    ok = len(trials) >= RTL_ASKS and intact == len(trials)
    return _row(rid, measured=measured, bar=bar, verdict="pass" if ok else "fail")


EXPECTED_ROOT: Final[Mapping[str, str]] = {
    "click_target": "target",
    "click_through_overlay": "target",
    "disabled_owner": "target",
    "cross_process_child": "target",
    "owned_popup": "target",
    "touch_pen": "target",
}
"""[V2.216] (4): the process of the root owner of the window under the click, per case the probe
makes: always the target's ([V2.194] normalisation)."""
EXPECTED_RAW: Final[Mapping[str, str]] = {
    "cross_process_child": "probe",
    "owned_popup": "probe",
}
"""[V2.216] (4): the creating process of the raw window under the click, where the probe made
that window inside or for the target; the other cases have no raw expectation."""


def _creating(state: Mapping[str, Any]) -> dict[str, Any]:  # Any: JSON
    rid = "P1.creating_process"
    bar = (
        "every case the probe makes reads the root-owner process of its expected table (and the "
        "raw window's, where the table gives one); store-app frames, web views and browser "
        "popups not measured, they gate lifting the loopback guard ([V2.216] (4))"
    )
    measured: dict[str, Any] = {}
    ok = True
    missing = False
    for case, root_want in EXPECTED_ROOT.items():
        data = _data(state, f"hostile_{case}")
        if data is None:
            missing = True
            continue
        if data.get("present") is False:
            measured[case] = "not present"
            continue
        under: Counter[str] = Counter()
        root: Counter[str] = Counter()
        for t in _trials(data):
            under.update(str(v) for v in t.get("under", []))
            root.update(str(v) for v in t.get("under_root", []))
        measured[case] = {"under": dict(under), "under_root": dict(root)}
        raw_want = EXPECTED_RAW.get(case)
        ok = ok and set(root) == {root_want} and (raw_want is None or set(under) == {raw_want})
    measured["store_frame_web_view_browser_popup"] = "not measured"
    verdict = "fail" if not ok else ("not run" if missing else "pass")
    return _row(rid, measured=measured, bar=bar, verdict=verdict)


COUNTED: Final = "counted"
GO_LIVE_NOTE: Final = (
    "step 4 does not go live on a host where the idle sweep finds a stuck key on two scans in a "
    "row ([V2.216] (5))"
)


def _buttons(state: Mapping[str, Any]) -> dict[str, Any]:  # Any: JSON
    rid = "P1.button_held_at_close"
    bar = (
        "counts, no bar ([V2.216] (5)): how often a mouse button held at the close stops the "
        "task ([V2.211]); fails closed"
    )
    trials: list[Mapping[str, Any]] = []
    for cid in _COST_CHECKS:
        trials += _trials(_data(state, cid))
    if not trials:
        return _row(rid, bar=bar, verdict="not run")
    held = [t for t in trials if t.get("button_held_at_close")]
    stopped = sum("after_close_button_up" in t.get("classes", [])[:1] for t in held)
    measured = {"trials": len(trials), "button_held_at_close": len(held), "stopped": stopped}
    return _row(rid, measured=measured, bar=bar, verdict=COUNTED)


def _sweep(data: Mapping[str, Any] | None) -> dict[str, Any]:  # Any: JSON
    rid = "P1.idle_key_sweep"
    bar = f"counts, no bar ([V2.216] (5)); {GO_LIVE_NOTE}"
    if data is None:
        return _row(rid, bar=bar, verdict="not run")
    keys = ("sweeps", "held", "unread", "held_twice_in_row", "owner_events", "seconds")
    measured: dict[str, Any] = {k: data.get(k) for k in keys}
    twice = data.get("held_twice_in_row")
    measured["blocks_go_live"] = isinstance(twice, int) and twice > 0
    return _row(rid, measured=measured, bar=bar, verdict=COUNTED)


def _kill(data: Mapping[str, Any] | None, rid: str) -> dict[str, Any]:  # Any: JSON
    """[V2.216] (7): the strict bar; each trial's margin (kill minus lag minus the poll) is
    reported, so a miss by less than one timer tick is ruled on the numbers."""
    poll_ms = POLL_S * 1000
    bar = f"killed within the poll ({poll_ms:g} ms) plus the hook lag, {P16_TRIALS} times"
    if data is None:
        return _row(rid, bar=bar, verdict="not run")
    trials = _trials(data)
    within = 0
    margins: list[float | None] = []
    for t in trials:
        pair = _numbers((t.get("kill_ms"), t.get("lag_ms")))
        if t.get("answer") == "killed" and len(pair) == 2:  # the kill and its lag
            margin = round(pair[0] - pair[1] - poll_ms, 3)
            margins.append(margin)
            within += margin <= 0
        else:
            margins.append(None)
    kills = _numbers(t.get("kill_ms") for t in trials)
    measured = {
        "trials": len(trials), "killed": sum(t.get("answer") == "killed" for t in trials),
        "within_bound": within, "max_ms": max(kills, default=None), "margins_ms": margins,
    }  # fmt: skip
    ok = len(trials) >= P16_TRIALS and within == len(trials)
    return _row(rid, measured=measured, bar=bar, verdict="pass" if ok else "fail")


# ---- [V2.227] the disabled-owner case: the second read ---------------------------------------

BLOCKS_GO_LIVE: Final = "a miss blocks go-live ([V2.227])"
SECOND_READ_CALLS: Final = 200


def _per_click(trials: Sequence[Mapping[str, Any]], key: str) -> list[str]:  # Any: JSON
    return [str(v) for t in trials for v in t.get(key, []) or []]


def after_click(
    read: Callable[[], int | None],
    *,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
    deadline_s: float,
    period_s: float,
) -> int | None:
    """[V2.230] (3) as ruled for #608: the foreground after a click, read outside the hook once
    its button-up was seen: `read` (the foreground's root owner's process) every `period_s`
    until it is readable, bounded by `deadline_s`; None when still unread at the deadline."""
    end = clock() + deadline_s
    while True:
        value = read()
        if value is not None:
            return value
        if clock() >= end:
            return None
        sleep(period_s)


def _foreground(trials: Sequence[Mapping[str, Any]]) -> dict[str, Any]:  # Any: JSON
    """The foreground after each click (read outside the hook) and, as a measurement only, how
    often the in-hook read at the button-up was unread (it lands mid-switch)."""
    after = _per_click(trials, "fg_after")
    return {
        "foreground_after": dict(Counter(after)),
        "foreground_unread_at_deadline": after.count(UNREAD),
        "foreground_unread_in_hook": _per_click(trials, "fg_in_hook").count(UNREAD),
    }


def _messages(data: Mapping[str, Any] | None) -> dict[str, Any]:  # Any: JSON
    """[V2.227] (1): a fact for the design, no bar."""
    rid = "P1.disabled_owner.messages"
    bar = (
        "reported, no bar ([V2.227] (1)): per click on the disabled owner, the WM_SETCURSOR "
        "messages with HTERROR and the button word, and the button messages, its window "
        "procedure received"
    )
    if data is None:
        return _row(rid, bar=bar, verdict="not run")
    trials = _trials(data)
    measured: dict[str, Any] = {"trials": len(trials), "clicks": len(_per_click(trials, "under"))}
    for name in MESSAGE_COUNTS:
        measured[name] = sum(
            int(v)
            for t in trials
            if isinstance(t.get("messages"), Mapping) and type(v := t["messages"].get(name)) is int
        )
    return _row(rid, measured=measured, bar=bar, verdict="reported")


def _second_owner(data: Mapping[str, Any] | None) -> dict[str, Any]:  # Any: JSON
    """[V2.227] (2): on the disabled owner, the second read (root owner, then process) names the
    target on every click."""
    rid = "P1.second_read.disabled_owner"
    bar = (
        "on every click on the disabled owner the second read (ChildWindowFromPointEx over the "
        "desktop, invisible and transparent skipped, disabled included), normalised to its root "
        f"owner then process, names the probe's target; {BLOCKS_GO_LIVE}"
    )
    if data is None:
        return _row(rid, bar=bar, verdict="not run")
    trials = _trials(data)
    second = _per_click(trials, "under_desktop_root")
    measured = {
        "clicks": len(second),
        "second_read": dict(Counter(second)),
        "second_read_raw": dict(Counter(_per_click(trials, "under_desktop"))),
        "first_read": dict(Counter(_per_click(trials, "under_root"))),
        **_foreground(trials),
    }
    if not second:
        return _row(rid, measured=measured, bar=bar, verdict="inconclusive")
    ok = set(second) == {"target"}
    return _row(rid, measured=measured, bar=bar, verdict="pass" if ok else "fail")


def _topmost(data: Mapping[str, Any] | None) -> dict[str, Any]:  # Any: JSON
    """[V2.227] (2): "the first window in the list" is the topmost of the probe's own stacked
    windows, a disabled one on top included."""
    rid = "P1.second_read.topmost"
    bar = (
        "on the probe's own stacked windows, in every order, the second read names the topmost, "
        f"a disabled one on top included; {BLOCKS_GO_LIVE}"
    )
    if data is None or "stack" not in data:
        return _row(rid, bar=bar, verdict="not run")
    raw = data.get("stack")
    stack = [s for s in raw if isinstance(s, Mapping)] if isinstance(raw, list) else []
    named = [str(s.get("named")) for s in stack]
    measured = {
        "arrangements": len(stack),
        "named_top": named.count("top"),
        "top_disabled": sum(s.get("top_disabled") is True for s in stack),
        "named": dict(Counter(named)),
    }
    if any(n != "top" for n in named):
        return _row(rid, measured=measured, bar=bar, verdict="fail")
    if not measured["top_disabled"] or measured["top_disabled"] == len(stack):
        return _row(rid, measured=measured, bar=bar, verdict="inconclusive")
    return _row(rid, measured=measured, bar=bar, verdict="pass")


def _reverse(data: Mapping[str, Any] | None) -> dict[str, Any]:  # Any: JSON
    """[V2.230] (3): another process's disabled window over the target (covering it whole) is
    NOT a takeover: no window of the target process is sent any message for the click, and the
    foreground after it is not a target window. Both reads are recorded."""
    rid = "P1.second_read.reverse_cover"
    bar = (
        "a disabled window of another process (the probe's) covering the target: for each click "
        "no window of the target process is sent any message (no WM_SETCURSOR, no mouse or "
        "button message) and the foreground after it (read outside the hook until readable, "
        "within the probe's deadline) is not a target window; any message, a target "
        "foreground or one still unread at the deadline blocks go-live ([V2.230] (3))"
    )
    if data is None:
        return _row(rid, bar=bar, verdict="not run")
    trials = _trials(data)
    counts = [
        sum(int(v) for v in m.values() if type(v) is int) if isinstance(m, Mapping) else None
        for m in (t.get("messages") for t in trials)
    ]
    front = _per_click(trials, "fg_after")
    clicks = len(_per_click(trials, "under"))
    measured = {
        "clicks": clicks,
        "target_messages": sum(c for c in counts if c is not None),
        "first_read": dict(Counter(_per_click(trials, "under_root"))),
        "second_read": dict(Counter(_per_click(trials, "under_desktop_root"))),
        **_foreground(trials),
    }
    if measured["target_messages"] or any(f not in ("probe", "other") for f in front):
        return _row(rid, measured=measured, bar=bar, verdict="fail")
    if not clicks or None in counts or len(front) != clicks:
        return _row(rid, measured=measured, bar=bar, verdict="inconclusive")
    return _row(rid, measured=measured, bar=bar, verdict="pass")


def _disabled_child(data: Mapping[str, Any] | None) -> dict[str, Any]:  # Any: JSON
    """[V2.230] (4): a disabled child control inside the enabled target: a takeover through its
    parent, so at least one read names the target on each click."""
    rid = "P1.second_read.disabled_child"
    bar = (
        "a disabled child control inside the enabled target: on each click at least one of the "
        f"two reads, normalised to root owner then process, names the target; {BLOCKS_GO_LIVE}"
    )
    if data is None:
        return _row(rid, bar=bar, verdict="not run")
    trials = _trials(data)
    first, second = _per_click(trials, "under_root"), _per_click(trials, "under_desktop_root")
    pairs = list(zip(first, second, strict=False))
    either = sum("target" in pair for pair in pairs)
    measured = {
        "clicks": len(pairs),
        "either_names_target": either,
        "first_read": dict(Counter(first)),
        "second_read": dict(Counter(second)),
        **_foreground(trials),
    }
    if not pairs or len(first) != len(second):
        return _row(rid, measured=measured, bar=bar, verdict="inconclusive")
    return _row(rid, measured=measured, bar=bar, verdict="pass" if either == len(pairs) else "fail")


SMOKE_PROVES: Final = (
    "the agent's smoke ([V2.230]): injected clicks on the probe's own windows, one monitor, "
    "Windows 10 19045"
)
SMOKE_DOES_NOT_PROVE: Final = (
    "the real mouse, other monitors or OS builds: the owner session repeats it with the real mouse"
)


def _with_limits(row: dict[str, Any]) -> dict[str, Any]:  # Any: JSON
    row["proves"], row["does_not_prove"] = SMOKE_PROVES, SMOKE_DOES_NOT_PROVE
    return row


def _monitors(data: Mapping[str, Any] | None) -> dict[str, Any]:  # Any: JSON
    """[V2.227] (4): the screen-to-client conversion's frame and, with more than one monitor,
    what the second read names at a point on a non-primary monitor (the probe's own topmost
    window there); one monitor is not measurable, never a pass."""
    rid = "P1.second_read.monitors"
    bar = (
        "the desktop window's client origin and rect and the monitor count reported; on a "
        "non-primary monitor the second read names the probe's own window at the point (a NULL "
        f"would make every click there a false takeover); {BLOCKS_GO_LIVE}; one monitor: "
        f"{ONE_MONITOR}, never a pass"
    )
    if data is None or "monitors" not in data:
        return _row(rid, bar=bar, verdict="not run")
    monitors = data.get("monitors")
    measured = {
        k: data.get(k) for k in ("desktop_origin", "desktop_client", "monitors", "non_primary")
    }
    if not isinstance(monitors, int) or isinstance(monitors, bool) or monitors < 2:
        return _row(rid, measured=measured, bar=bar, verdict=ONE_MONITOR)
    ok = data.get("non_primary") == "top"
    return _row(rid, measured=measured, bar=bar, verdict="pass" if ok else "fail")


def _second_cost(state: Mapping[str, Any]) -> dict[str, Any]:  # Any: JSON
    """[V2.227] (5): the second read timed inside the low-level hook callback."""
    rid = "P1.second_read.cost"
    bar = (
        f"the second read inside the hook callback over at least {SECOND_READ_CALLS} calls, the "
        f"hung window under the pointer included: p99 under {HOOK_BUDGET_MS:g} ms; a p99 over "
        "it blocks go-live ([V2.227])"
    )
    costs: list[float] = []
    for cid in ("hostile_disabled_owner", "hostile_disabled_cover"):
        data = _data(state, cid)
        if data is not None:
            costs += _numbers(data.get("second_cost_ms", []) or [])
    hung = _data(state, "hung_window")
    hung_costs = _numbers(hung.get("hung_second_cost_ms", []) or []) if hung is not None else []
    every = costs + hung_costs
    if not every:
        return _row(rid, bar=bar, verdict="not run")
    p99 = nearest_rank(every, 99)
    measured = {
        "samples": len(every), "hung_samples": len(hung_costs),
        "p50_ms": nearest_rank(every, 50), "p95_ms": nearest_rank(every, 95), "p99_ms": p99,
        "max_ms": max(every), "hung_p99_ms": nearest_rank(hung_costs, 99),
        "hung_max_ms": max(hung_costs, default=None),
    }  # fmt: skip
    if p99 is not None and p99 >= HOOK_BUDGET_MS:
        return _row(rid, measured=measured, bar=bar, verdict="fail")
    if len(every) < SECOND_READ_CALLS or not hung_costs:
        return _row(rid, measured=measured, bar=bar, verdict="inconclusive")
    return _row(rid, measured=measured, bar=bar, verdict="pass")


SCHEMA: Final[Mapping[str, str]] = {
    "P1.hook_read_cost.measured.hook_timeout_ms": (
        "an int, the LowLevelHooksTimeout registry value in ms (positive), or the string "
        '"unread" when the value is missing or not a positive int ([V2.216] (6)); never '
        "null"
    ),
}
"""The report fields whose type is not one JSON type, by row id and path; `schema_errors`
checks them."""


def _hook_timeout_ok(value: object) -> bool:
    return value == UNREAD if type(value) is str else valid_id(value)


_SCHEMA_CHECKS: Final[Mapping[str, Callable[[object], bool]]] = {
    "P1.hook_read_cost.measured.hook_timeout_ms": _hook_timeout_ok,
}


def schema_errors(report: Mapping[str, Any]) -> list[str]:  # Any: JSON
    """The `SCHEMA` fields that hold a value of another type; a row or field not present (the
    check not run) is no error."""
    rows = {r.get("id"): r for r in report.get("rows", []) if isinstance(r, Mapping)}
    errors = []
    for path, ok in _SCHEMA_CHECKS.items():
        rid, _, rest = path.partition(".measured.")
        measured = rows.get(rid, {}).get("measured", {})
        if isinstance(measured, Mapping) and rest in measured and not ok(measured[rest]):
            errors.append(path)
    return errors


def build_report(state: Mapping[str, Any]) -> dict[str, Any]:  # Any: JSON
    """One row per probe from the saved state (see the module doc)."""
    rows = [
        _false_takeovers(_data(state, "p1_honest_usual"), need=HONEST_USUAL, pct=99,
                         rid="P1.false_takeovers.usual"),
        _false_takeovers(_data(state, "p1_honest_other"), need=HONEST_OTHER, pct=95,
                         rid="P1.false_takeovers.other"),
        _keys_up(_data(state, "p1_honest_usual"), _data(state, "p1_honest_other")),
        _hook_cost(state),
        _lag(state),
        _answer_time(state),
        *(_hostile_row(case, _data(state, f"hostile_{case}")) for case in HOSTILE_CASES),
        _rtl(_data(state, "rtl_text")),
        _creating(state),
        _buttons(state),
        _sweep(_data(state, "idle_sweep")),
        _with_limits(_messages(_data(state, "hostile_disabled_owner"))),
        _with_limits(_second_owner(_data(state, "hostile_disabled_owner"))),
        _topmost(_data(state, "second_read_stack")),
        _reverse(_data(state, "hostile_disabled_cover")),
        _disabled_child(_data(state, "hostile_disabled_child")),
        _monitors(_data(state, "second_read_stack")),
        _second_cost(state),
        _kill(_data(state, "p16_usual"), "P16.kill.usual"),
        _kill(_data(state, "p16_other"), "P16.kill.other"),
    ]  # fmt: skip
    checks = state.get("checks", {})
    return {
        "probe": "ask_bracket",
        "version": 1,
        "usual_host": state.get("usual_host"),
        "constants_now": {
            "KEYS_UP_WAIT_S": KEYS_UP_WAIT_S,
            "ASK_TIMEOUT_S": ASK_TIMEOUT_S,
            "BRACKET_LAG_MS": BRACKET_LAG_MS,
        },
        "schema": dict(SCHEMA),
        "rows": rows,
        "no_bar_ruled": [r["id"] for r in rows if r["verdict"] == NO_BAR],
        "go_live_note": GO_LIVE_NOTE,
        "checks": {cid: entry.get("status") for cid, entry in checks.items()},
    }


# ---- the resumable runner ------------------------------------------------------------------------

Choice = Literal["go", "skip", "stop"]
Executor = Callable[[], Mapping[str, object]]


def plan_lines(
    checks: Sequence[Check], state: Mapping[str, Any], *, usual_host: str, floor_mb: int
) -> list[str]:  # Any: JSON
    """One line per check, as printed before the run, and the total."""
    done = state.get("checks", {})
    lines = []
    for n, c in enumerate(checks, 1):
        status = done.get(c.id, {}).get("status")
        shown = "done" if status == "finished" else (status or "to run")
        host = {"any": "any host", "usual": usual_host, "other": "the other host"}[c.host]
        lines.append(
            f"{n:2}. {c.id} ({c.probe}): {shown}; {c.does}; you: {c.owner}; {host}; "
            f"~{c.minutes:g} min (estimate); needs >= {floor_mb} MB free"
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


def _other(host: str) -> str:
    return HOSTS[1] if host == HOSTS[0] else HOSTS[0]


def run_session(  # noqa: PLR0911, PLR0913 - one exit per recorded end; every edge injected
    folder: Path,
    *,
    host: str | None,
    usual_host: str,
    executors: Mapping[str, Executor],
    read_free: Callable[[], int],
    ask_owner: Callable[[str], Choice],
    write: Callable[[str], object],
    checks: Sequence[Check] = CHECKS,
    floor_mb: int = FLOOR_MB,
) -> int:
    """Run every check not finished, in order, that this console host may run; 0, or the exit
    code of a refusal (memory), an interruption or a failure, each recorded in the state."""
    if host not in HOSTS or usual_host not in HOSTS:
        write("this console host is not one the probe measures (conhost or Windows Terminal)\n")
        return EXIT_USAGE
    state = load_state(folder)
    if state.setdefault("usual_host", usual_host) != usual_host:
        write(f"this folder was started with --usual-host {state['usual_host']}\n")
        return EXIT_USAGE
    done: dict[str, Any] = state["checks"]
    write("\n".join(plan_lines(checks, state, usual_host=usual_host, floor_mb=floor_mb)) + "\n")
    wrong_host = False
    for check in checks:
        if done.get(check.id, {}).get("status") == "finished":
            continue
        needed = {"any": host, "usual": usual_host, "other": _other(usual_host)}[check.host]
        if needed != host:
            done[check.id] = {"status": "skipped", "reason": "wrong_host"}
            wrong_host = True
            continue
        write(
            f"-- {check.id} ({check.probe}): {check.does}\n   you: {check.owner}\n"
            f"   ~{check.minutes:g} min (estimate, unmeasured); needs >= {floor_mb} MB free\n"
        )
        try:
            preflight(floor_mb=floor_mb, read=read_free)
        except LowMemory as refused:
            done[check.id] = {"status": "refused", "reason": "low_memory"}
            _save(folder, state)
            write(f"{refused}\nrun the same command again once memory is free\n")
            return EXIT_LOW_MEMORY
        choice = ask_owner(check.id)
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
        if check.ends_run:
            write("this check ends the run: run the same command again to continue\n")
            return 0
    _save(folder, state)
    if wrong_host:
        write(
            f"some checks need the other console host ({_other(host)}): open it and run the "
            "same command there\n"
        )
    write(f"report: {folder / 'report.json'}\n")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--dir", type=Path, required=True, help="the report folder (resumable)")
    parser.add_argument("--usual-host", choices=HOSTS, required=True,
                        help="the owner's usual console host (host A, 100 answers)")  # fmt: skip
    parser.add_argument("--min-free-mb", type=int, default=FLOOR_MB)
    parser.add_argument("--plan", action="store_true", help="print the plan and stop (dry run)")
    args = parser.parse_args(argv)
    if args.min_free_mb < FLOOR_MB:
        parser.error(f"--min-free-mb is at least {FLOOR_MB}")
    if args.plan:
        state = load_state(args.dir) if args.dir.is_dir() else {"checks": {}}
        lines = plan_lines(CHECKS, state, usual_host=args.usual_host, floor_mb=args.min_free_mb)
        sys.stdout.write("\n".join(lines) + "\n")
        return 0
    from steerai.loop2.ask_bracket import live  # noqa: PLC0415 - Windows only, the owner's

    return live.run(
        args.dir, usual_host=args.usual_host, floor_mb=args.min_free_mb, env=dict(os.environ)
    )


if __name__ == "__main__":
    raise SystemExit(main())
