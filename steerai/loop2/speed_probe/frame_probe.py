"""P3, the batch-token probe (step-6 design §3.2 "Evidence gate" and §5 row P3; [V2.218] (4),
[V2.219] (4), [V2.221], [V2.224]): one resumable command and one report.

    uv run python -m steerai.loop2.speed_probe.frame_probe --dir <folder>
    uv run python -m steerai.loop2.speed_probe.frame_probe --dir <folder> --plan

It drives the stage 1 local set (`stage1.SETS`: the 3d variants, the gallery rows, the large
page) and the seven hazard pages of `steerai.probes.batch_hazard_page` in the probe's own Chrome
(own profile, own debugging port, pages served on 127.0.0.1 only), through a `LiveWorld`, its act
port, observe and watch, with no model call (a provider that is never called). Only the verbs
P3 names are sent (`P3_VERBS`); a gallery act with another verb (`select`, `press`) is left out,
and a row with none left is not in the set. Each page is one fresh load and one sample per act.

After each act it computes what step 6's pure functions return on the act's own before, the
watch's after and the observer's report: `frame_change` (with the element the observer scoped
by) and `batch_row_s6`, the rule with the row that decided it ([V2.233]: `decided_by`). The
batch rule's next-action inputs are not computed here (that is PR 6.4's wiring); the probe
passes the most permissive ones (`BOUND`): same target, next action R1, on the acted element.
Rows 1, 4 and 5 of the rule (design §9) can only end a batch, so a batch that ends at the bound
ends for every next action; `verified_type` is the act's read-back, as the batch rule is given
it today. Step 6 stays unwired, step 4 stays off, the step stays 3.

The folder holds `state.json` (the raw samples, for resuming) and `report.json` (one row per
page, its samples, the counts, the three parts of the evidence gate and the verdict). Every
sample passes `sanitize` first: numbers, booleans and closed tokens only, so no page text, name,
title, URL or path reaches either file. A page interrupted (Ctrl+C, a failure) or refused for
memory runs again on the next start; a finished page never does. Below 3 GB free it refuses.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path, PurePath
from typing import Any, Final, Literal, get_args

from steerai.errors import ErrorCode
from steerai.loop2.batch import batch_row_s6
from steerai.loop2.decision import ActionDoc, Verb
from steerai.loop2.frame_noise import FrameChange, frame_change
from steerai.loop2.history import UIA_CONTROL_TYPES
from steerai.loop2.loop import Dispatch, action_risk
from steerai.loop2.stage1_expected import GALLERY_ROWS
from steerai.orchestrator.contracts import RISKS, Risk
from steerai.probes import batch_hazard_page, gallery_page, instant_search
from steerai.probes.memory_guard import EXIT_LOW_MEMORY, LowMemory, preflight
from steerai.world.cover import CoverToken
from steerai.world.effects import (
    EffectClass,
    EffectReport,
    Observed,
    Token,
    Unread,
    _appeared_gone,
    _changed_fields,
    _inside,
    _scopes,
)
from steerai.world.elements import Element, outermost
from steerai.world.model import normalise_name

FLOOR_MB: Final = 3072
"""The owner's live-run floor: 3 GB free (step-6 §5)."""
EXIT_INTERRUPTED: Final = 130
REDACTED: Final = "redacted"
P3_VERBS: Final[frozenset[Verb]] = frozenset(
    {"focus", "type", "click", "choose", "check", "expand"}
)
"""The verbs P3 sends (step-6 §5, row P3)."""
BOUND: Final[Mapping[str, object]] = {"same_target": True, "next_risk": "R1", "next_on_acted": True}
"""The most permissive next action `batch_row_s6` can be given (module docstring)."""
NEXT_RISK: Final[Risk] = "R1"
HAZARD_PASSES: Final = 5
"""[V2.231]: five watched samples of each hazard act, each from a fresh load; stage 1 pages
take one load."""
MAX_LOADS: Final = 10
"""The coordinator's ruling on PR #610: a hazard page is loaded until its hazard act has five
watched samples or ten loads were made. Ten is a stop, not a measured number."""
LOADS_NOTE: Final = (
    "a hazard page is loaded until five watched samples or ten loads; ten is a stop, not a "
    "measured number; a load whose setup act was not delivered or whose hazard act was not "
    "sent has no outcome of the rule and is reported, never a sample"
)
SETUP_REASONS: Final = ("not_foreground", "covered")
"""Why the probe itself did not send an act: its own window was not in front, or covered."""
REPEATS_NOTE: Final = (
    "five agreeing repeats per hazard page show determinism, not a failure rate ([V2.231])"
)
SUBGOAL: Final = "s1"
PARAM: Final = "p1"
"""A `type` sends its page's own text as a goal span (`Dispatch.provenance` `goal_span`)."""

PageSet = Literal["stage1", "hazard"]
Fixture = Literal["3d", "gallery", "large", "hazard"]
Status = Literal[
    "watched", "not_found", "ambiguous", "gated", "not_sent", "error", "not_foreground", "covered"
]
LoadKind = Literal["sample", "setup_failed", "hazard_not_sent"]
PageStatus = Literal["finished", "not_measured", "interrupted", "refused", "not run"]
Verdict = Literal["pass", "fail", "not measured"]
Front = Literal["own", "other", "unread"]
"""Whose window was in front: the probe's own Chrome process, another process, or unread."""


@dataclass(frozen=True, slots=True)
class ProbeAct:
    verb: Verb
    roles: tuple[str, ...]
    """The UIA roles the target may expose (one, except where Chrome's mapping is unmeasured)."""
    name: str
    option: str | None = None
    text: str | None = None
    """What a `type` sends; held in memory only."""
    hazard: bool = False
    """The page's one hazard act (a hazard page only): the act the evidence gate is judged on."""


@dataclass(frozen=True, slots=True)
class ProbePage:
    id: str
    set: PageSet
    fixture: Fixture
    path: str
    acts: tuple[ProbeAct, ...]
    passes: int = 1


def _focused(acts: Sequence[ProbeAct]) -> tuple[ProbeAct, ...]:
    """Each `type` after a `focus` on the same target: the act port types only into the live
    focus (`target_not_focused`, act_port.py:512) and the controller is told to focus first."""
    out: list[ProbeAct] = []
    for act in acts:
        if act.verb == "type":
            out.append(ProbeAct("focus", act.roles, act.name))
        out.append(act)
    return tuple(out)


def _gallery() -> tuple[ProbePage, ...]:
    pages = []
    for row_id, row in GALLERY_ROWS.items():
        acts = _focused(
            [
                ProbeAct(a.verb, (a.role,), a.name, option=a.option, text=a.param)
                for a in row.acts
                if a.verb in P3_VERBS
            ]
        )
        if acts:
            pages.append(ProbePage(row_id, "stage1", "gallery", "/page.html", acts))
    return tuple(pages)


def _three_d() -> tuple[ProbePage, ...]:
    act = ProbeAct("type", ("Edit",), "Search the catalog", text=instant_search.QUERY)
    return tuple(
        ProbePage(f"3d-{v}", "stage1", "3d", instant_search.path_of(v), _focused([act]))
        for v in instant_search.VARIANTS
    )


def _large() -> tuple[ProbePage, ...]:
    reserve = ProbeAct("check", ("Button",), f"Reserve item {gallery_page.LARGE_TARGET}")
    sort = ProbeAct("expand", ("Button",), "Sort")
    return (
        ProbePage("lg1", "stage1", "large", "/large.html", (reserve,)),
        ProbePage("lg2", "stage1", "large", "/large.html", (sort,)),
    )


def _hazards() -> tuple[ProbePage, ...]:
    pages = []
    for page in batch_hazard_page.HAZARD_PAGES:
        t = page.trigger
        act = ProbeAct(t.verb, t.roles, t.name, text=t.text, hazard=True)
        pages.append(
            ProbePage(f"h_{page.id}", "hazard", "hazard", page.path, _focused([act]), HAZARD_PASSES)
        )
    return tuple(pages)


PAGES: Final[tuple[ProbePage, ...]] = _three_d() + _gallery() + _large() + _hazards()
"""The stage 1 local set, then the seven hazard pages (step-6 §5, row P3; [V2.231])."""
LEFT_OUT: Final[tuple[dict[str, str], ...]] = tuple(
    {"page": row_id, "verb": a.verb}
    for row_id, row in GALLERY_ROWS.items()
    for a in row.acts
    if a.verb not in P3_VERBS
)
"""The stage 1 acts the verb filter leaves out, by gallery row and verb (closed tokens)."""


def served_pages() -> dict[str, str]:
    """Every page the probe's own server serves, by path."""
    return {**instant_search.pages(), **gallery_page.pages(), **batch_hazard_page.pages()}


# ---- one sample ---------------------------------------------------------------------------------


def target_of(act: ProbeAct, read: Observed) -> Element | Literal["not_found", "ambiguous"]:
    """The one outermost element of the act's roles and name; never a guess."""
    elements = read.snapshot.elements
    wanted = normalise_name(act.name)
    matches = [e for e in elements if e.role in act.roles and normalise_name(e.name) == wanted]
    found = outermost(matches, elements)
    if not found:
        return "not_found"
    return found[0] if len(found) == 1 else "ambiguous"


def dispatch_for(act: ProbeAct, element: Element, read: Observed) -> Dispatch:
    """The act as the loop would send it, rated by the gate's own `action_risk` on `read`."""
    doc = ActionDoc(
        verb=act.verb,
        target=element.id,
        subgoal=SUBGOAL,
        option=act.option,
        param=PARAM if act.text is not None else None,
    )
    verdict = action_risk(doc, element, goal=act.text or act.name, observed=read)
    return Dispatch(
        action=doc,
        runtime_id=element.runtime_id,
        role=element.role,
        name=element.name,
        risk=verdict.risk,
        provenance="goal_span" if act.text is not None else None,
        submit=verdict.submit,
        trigger=verdict.trigger,
        text=act.text,
    )


FIELDS: Final = ("name", "enabled", "offscreen", "caps")
"""The element fields `_changed_fields` compares, the box left out as `frame_change` does."""
ALERT_NOTE: Final = "unread expected: a modal blocks the read"
"""[V2.231]: on the alert page an `unread` end is expected (a modal blocks the read)."""


def outside_changes(
    before: Observed, after: Observed, acted: tuple[int, ...] | None, report: EffectReport
) -> list[dict[str, Any]]:  # Any: JSON
    """For a `names_only` sample ([V2.232] (b)): each element outside the scope Document kept
    by RuntimeId and role whose fields differ, as its role and the changed fields (closed
    tokens, never a name). The same comparisons `frame_change` uses."""
    b, a = before.snapshot, after.snapshot
    in_b, in_a = _scopes(b, a, acted)
    if in_b is None or in_a is None:
        return []
    b_by, a_by = _appeared_gone(b, a)[2:4]
    caps_read = "caps" not in report.unread
    out: list[dict[str, Any]] = []
    for rid in sorted(b_by.keys() & a_by.keys()):
        old, new = b_by[rid], a_by[rid]
        if old.role != new.role or rid == acted or _inside(new, in_a):
            continue
        fields = _changed_fields(old, new, caps_read=caps_read) - {"box"}
        if fields:
            out.append({"role": new.role, "fields": sorted(fields)})
    return out


def _tri(value: bool | None) -> str:
    return "unread" if value is None else ("true" if value else "false")


def measure(  # noqa: PLR0913 - the act's two reads, its report and its facts, keyword-only
    before: Observed,
    after: Observed,
    report: EffectReport,
    *,
    acted: tuple[int, ...] | None,
    read_back: bool | None,
    verb: Verb,
) -> dict[str, Any]:  # Any: JSON
    """One watched sample: what step 6's pure functions return for it (`decided_by` is the row
    that decided, [V2.233]; `verb` is the act's own verb, the rule's `acted_verb`), and rule
    R11's equality (None when the frame is `unread`, which R11 leaves out)."""
    frame: FrameChange = frame_change(before, after, acted, report)
    decided_by, continues = batch_row_s6(
        report,
        verified_type=read_back is True,
        same_target=True,
        frame=frame,
        next_risk=NEXT_RISK,
        next_on_acted=True,
        acted_verb=verb,
    )
    r11 = None if frame == "unread" else (frame == "none") == ("frame_changed" not in report.tokens)
    outside = outside_changes(before, after, acted, report) if frame == "names_only" else []
    return {
        "outside": outside,
        "status": "watched",
        "read_back": _tri(read_back),
        "frame": frame,
        "decided_by": decided_by,
        "tokens": sorted(report.tokens),
        "classes": sorted(report.classes),
        "unread": sorted(report.unread),
        "ends": not continues,
        "r11": r11,
    }


# ---- the closed report --------------------------------------------------------------------------

SAMPLE_KEYS: Final = frozenset(
    {"act", "verb", "hazard", "status", "risk", "read_back", "frame", "decided_by", "tokens",
     "classes", "unread", "ends", "r11", "code", "pass", "front", "cover", "front_after",
     "cover_after", "outside"}
)  # fmt: skip
PAGE_KEYS: Final = frozenset(
    {
        "id",
        "set",
        "status",
        "passes",
        "agree",
        "ends_by_different_rows",
        "note",
        "endings",
        "loads",
        "counts",
        "samples",
    }
)
LOAD_COUNT_KEYS: Final = frozenset({"loads", "watched", "setup_failed", "hazard_not_sent"})
COUNT_KEYS: Final = frozenset(
    {"pages", "pages_finished", "samples", "watched", "unread", "names_only", "other",
     "hazard_ends"}
)  # fmt: skip
REPORT_KEYS: Final = frozenset(
    {
        "probe",
        "bound",
        "repeats",
        "loads_note",
        "left_out",
        "setup_names_only",
        "pages",
        "counts",
        "bar",
        "verdict",
    }
)
_LISTS: Final = ("tokens", "classes", "unread")


def _load_tokens() -> frozenset[str]:
    reasons = {*(c.value for c in ErrorCode), *get_args(Status)}
    kinds = ("setup_failed", "hazard_not_sent")
    return frozenset({"sample", *(f"{k}:{r}" for k in kinds for r in reasons)})


TOKENS: Final[frozenset[str]] = frozenset(
    {
        *get_args(Verb),
        *get_args(Status),
        *get_args(PageStatus),
        *get_args(FrameChange),
        *get_args(EffectClass),
        *get_args(Token),
        *get_args(Unread),
        *RISKS,
        *(c.value for c in ErrorCode),
        *_load_tokens(),
        *get_args(Front),
        *get_args(CoverToken),
        "clear",
        *UIA_CONTROL_TYPES,
        *FIELDS,
        "true",
        "false",
        "keyboard_interrupt",
        "error",
        "low_memory",
        *(p.id for p in PAGES),
    }
)
"""Every string a sample or a page record may hold; anything else becomes `REDACTED`."""
_KEY_CHARS: Final = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_")


def sanitize(value: object) -> Any:  # Any: JSON
    """Numbers, booleans, None and closed tokens pass; any other string or type is `REDACTED`;
    a key that is not a short lower-case token is dropped."""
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


def _sample_row(raw: object) -> dict[str, Any]:  # Any: JSON
    data = raw if isinstance(raw, Mapping) else {}
    row = {k: data.get(k) for k in SAMPLE_KEYS}
    for k in _LISTS:
        value = row[k]
        row[k] = list(value) if isinstance(value, list) else []
    outside = row["outside"]
    row["outside"] = list(outside) if isinstance(outside, list) else []
    decided = row["decided_by"]
    if type(decided) is not int or not 1 <= decided <= 10:
        row["decided_by"] = None
    return row


def _record(state: Mapping[str, Any], page: ProbePage) -> Mapping[str, Any]:  # Any: JSON
    pages = state.get("pages")
    record = pages.get(page.id) if isinstance(pages, Mapping) else None
    return record if isinstance(record, Mapping) else {}


def _samples(record: Mapping[str, Any]) -> list[dict[str, Any]]:  # Any: JSON
    data = record.get("data")
    raw = data.get("samples") if isinstance(data, Mapping) else None
    return [_sample_row(s) for s in raw] if isinstance(raw, list) else []


def pass_outcome(samples: Sequence[Mapping[str, Any]]) -> str:  # Any: JSON
    """One load of a hazard page: `sample` when its hazard act was watched; else
    `setup_failed:<why>` for the first setup act not watched, or `hazard_not_sent:<why>`;
    `why` is the act's closed error code, else its status."""
    for s in samples:
        if s.get("status") == "watched":
            if s.get("hazard") is True:
                return "sample"
            continue
        kind: LoadKind = "hazard_not_sent" if s.get("hazard") is True else "setup_failed"
        return f"{kind}:{s.get('code') or s.get('status')}"
    return "hazard_not_sent:not_found"


def _loads(record: Mapping[str, Any]) -> list[str]:  # Any: JSON
    """Each load's outcome, in order (samples grouped by their `pass`)."""
    by: dict[int, list[dict[str, Any]]] = {}
    for s in _samples(record):
        n = s.get("pass")
        by.setdefault(n if isinstance(n, int) else 0, []).append(s)
    return [pass_outcome(by[n]) for n in sorted(by)]


def _load_counts(loads: Sequence[str]) -> dict[str, int]:
    return {
        "loads": len(loads),
        "watched": sum(o == "sample" for o in loads),
        "setup_failed": sum(o.startswith("setup_failed:") for o in loads),
        "hazard_not_sent": sum(o.startswith("hazard_not_sent:") for o in loads),
    }


def _finished(record: Mapping[str, Any]) -> bool:  # Any: JSON
    return record.get("status") == "finished"


def _verdict(failed: bool, complete: bool) -> Verdict:
    """A failure wins; else a pass needs every page the part reads measured."""
    if failed:
        return "fail"
    return "pass" if complete else "not measured"


def _ends_part(state: Mapping[str, Any]) -> Verdict:  # Any: JSON
    """(a) On every hazard page the batch ends: `batch_row_s6` at the bound ends it on
    every pass of the page's hazard act. A watched pass that continues fails whatever the
    other passes did; a pass needs all five watched to pass."""
    failed, complete = False, True
    for page in PAGES:
        if page.set != "hazard":
            continue
        watched, every = _hazard_samples(page, _record(state, page))
        failed = failed or any(s["ends"] is False for s in watched)
        complete = complete and every and all(s["ends"] is True for s in watched)
    return _verdict(failed, complete)


def _five_part(state: Mapping[str, Any]) -> Verdict:  # Any: JSON
    """Every hazard page reached five watched samples; a page that stopped at ten loads with
    fewer is `not_measured` and fails the verdict."""
    failed, complete = False, True
    for page in PAGES:
        if page.set != "hazard":
            continue
        record = _record(state, page)
        if not _finished(record):
            complete = False
            continue
        if _load_counts(_loads(record))["watched"] < page.passes:
            failed = True
    return _verdict(failed, complete)


def _hazard_samples(
    page: ProbePage, record: Mapping[str, Any]
) -> tuple[list[dict[str, Any]], bool]:  # Any: JSON
    """The hazard act's watched samples, and whether the page finished with every pass
    watched."""
    hazard = [s for s in _samples(record) if s["hazard"] is True]
    watched = [s for s in hazard if s["status"] == "watched"]
    return watched, _finished(record) and len(watched) == page.passes


def _agree(page: ProbePage, record: Mapping[str, Any]) -> bool | None:  # Any: JSON
    """[V2.231]: every pass of the hazard act gives the same `frame` and the same end. False
    as soon as two watched passes differ; None when they do not but a pass was not watched."""
    watched, every = _hazard_samples(page, record)
    if len({s["ends"] for s in watched}) > 1:
        return False
    return True if every else None


def _endings(page: ProbePage, record: Mapping[str, Any]) -> list[dict[str, Any]]:  # Any: JSON
    """Each watched hazard sample's load, frame and deciding row ([V2.232] (a))."""
    watched, _every = _hazard_samples(page, record)
    return [
        {
            "pass": s["pass"],
            "frame": s["frame"],
            "decided_by": s["decided_by"],
            "unread": sorted(
                [*s["unread"], *(t for t in s["tokens"] if str(t).startswith("unknown:"))]
            ),
        }
        for s in watched
    ]


def _by_different_rows(page: ProbePage, record: Mapping[str, Any]) -> bool:  # Any: JSON
    """Every watched hazard sample ends, but not all by the same frame and row: reported."""
    watched, _every = _hazard_samples(page, record)
    ends = bool(watched) and all(s["ends"] is True for s in watched)
    return ends and len({(s["frame"], s["decided_by"]) for s in watched}) > 1


def _agree_part(state: Mapping[str, Any]) -> Verdict:  # Any: JSON
    """The five passes of each hazard page agree on `frame` and on the end ([V2.231])."""
    results = [_agree(p, _record(state, p)) for p in PAGES if p.set == "hazard"]
    return _verdict(False in results, None not in results)


def _names_only_part(state: Mapping[str, Any]) -> Verdict:  # Any: JSON
    """[V2.232] (a): no hazard-act sample reads `names_only`; setup samples are not judged."""
    failed, complete = False, True
    for page in PAGES:
        if page.set != "hazard":
            continue
        record = _record(state, page)
        complete = complete and _finished(record)
        failed = failed or any(
            s["frame"] == "names_only" for s in _samples(record) if s["hazard"] is True
        )
    return _verdict(failed, complete)


def _r11_part(state: Mapping[str, Any]) -> Verdict:  # Any: JSON
    """(c) On every sample whose result is not `unread`, rule R11's equality holds."""
    failed, complete = False, True
    for page in PAGES:
        record = _record(state, page)
        complete = complete and _finished(record)
        for s in _samples(record):
            if s["status"] == "watched" and s["frame"] != "unread":
                failed = failed or s["r11"] is not True
    return _verdict(failed, complete)


def build_report(state: Mapping[str, Any]) -> dict[str, Any]:  # Any: JSON
    """One row per page in `PAGES` order (a page not run yet included), the counts, the three
    parts of the evidence gate exactly as §3.2 words them, and the verdict."""
    rows: list[dict[str, Any]] = []
    for page in PAGES:
        record = _record(state, page)
        status = record.get("status")
        loads = _loads(record) if _finished(record) else []
        counts = _load_counts(loads)
        if page.set == "hazard" and _finished(record) and counts["watched"] < page.passes:
            status = "not_measured"
        rows.append(
            {
                "id": page.id,
                "set": page.set,
                "status": status if status in get_args(PageStatus) else "not run",
                "passes": page.passes,
                "agree": _agree(page, record) if page.set == "hazard" else None,
                "ends_by_different_rows": page.set == "hazard" and _by_different_rows(page, record),
                "endings": _endings(page, record) if page.set == "hazard" else [],
                "note": ALERT_NOTE if page.id == "h_alert" else None,
                "loads": loads if page.set == "hazard" else [],
                "counts": counts,
                "samples": _samples(record) if _finished(record) else [],
            }
        )
    every = [s for r in rows for s in r["samples"]]
    bar: dict[str, Verdict] = {
        "batch_ends_on_every_hazard_page": _ends_part(state),
        "five_watched_on_every_hazard_page": _five_part(state),
        "hazard_passes_agree": _agree_part(state),
        "no_names_only_on_a_hazard_act": _names_only_part(state),
        "r11_on_every_read_sample": _r11_part(state),
    }
    parts = set(bar.values())
    verdict: Verdict = (
        "fail" if "fail" in parts else ("pass" if parts == {"pass"} else "not measured")
    )
    return {
        "probe": "P3",
        "bound": dict(BOUND),
        "repeats": REPEATS_NOTE,
        "loads_note": LOADS_NOTE,
        "left_out": [dict(e) for e in LEFT_OUT],
        "setup_names_only": [
            {"page": r["id"], "pass": s["pass"], "act": s["act"], "outside": s["outside"]}
            for r in rows
            if r["set"] == "hazard"
            for s in r["samples"]
            if s["hazard"] is not True and s["frame"] == "names_only"
        ],
        "pages": rows,
        "counts": {
            "pages": len(rows),
            "pages_finished": sum(r["status"] == "finished" for r in rows),
            "samples": len(every),
            "watched": sum(s["status"] == "watched" for s in every),
            "unread": sum(s["frame"] == "unread" for s in every),
            "names_only": sum(s["frame"] == "names_only" for s in every),
            "other": sum(s["frame"] == "other" for s in every),
            "hazard_ends": sum(s["hazard"] is True and s["ends"] is True for s in every),
        },
        "bar": bar,
        "verdict": verdict,
    }


# ---- the resumable session ----------------------------------------------------------------------


def plan_lines(pages: Sequence[ProbePage], state: Mapping[str, Any], *, floor_mb: int) -> list[str]:
    """One line per page, as printed before the run."""
    lines = []
    for n, page in enumerate(pages, 1):
        status = _record(state, page).get("status")
        shown = "done" if status == "finished" else (status or "to run")
        verbs = ",".join(a.verb for a in page.acts)
        lines.append(f"{n:2}. {page.id} ({page.set}): {shown}; acts {verbs}; x{page.passes}")
    lines.append(
        f"{len(pages)} pages, one Chrome of the probe's own; needs >= {floor_mb} MB free; "
        "you: nothing, keep your hands off the keyboard and mouse"
    )
    return lines


def load_state(folder: Path) -> dict[str, Any]:  # Any: JSON
    path = folder / "state.json"
    if not path.is_file():
        return {"pages": {}}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("pages"), dict):
        raise ValueError("state.json is not this probe's state")
    return data


def _save(folder: Path, state: Mapping[str, Any]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "state.json").write_text(json.dumps(state, indent=1), encoding="utf-8")
    report = build_report(state)
    (folder / "report.json").write_text(json.dumps(report, indent=1), encoding="utf-8")


def _loaded(
    page: ProbePage, run_page: Callable[[ProbePage], list[dict[str, Any]]]
) -> list[dict[str, Any]]:  # Any: JSON
    """Fresh loads of `page`, each tagged with its `pass`: one for a stage 1 page; for a hazard
    page until its hazard act has `passes` watched samples or `MAX_LOADS` loads. A watched
    sample is never repeated or dropped."""
    out: list[dict[str, Any]] = []
    watched = 0
    for n in range(MAX_LOADS if page.set == "hazard" else 1):
        load = [{**s, "pass": n} for s in run_page(page)]
        out.extend(load)
        watched += pass_outcome(load) == "sample"
        if page.set != "hazard" or watched >= page.passes:
            break
    return out


def run_session(  # noqa: PLR0913 - every edge injected
    folder: Path,
    *,
    run_page: Callable[[ProbePage], list[dict[str, Any]]],  # Any: JSON samples
    read_free: Callable[[], int],
    write: Callable[[str], object],
    pages: Sequence[ProbePage] = PAGES,
    floor_mb: int = FLOOR_MB,
) -> int:
    """Run every page not finished, in order; 0, or the exit code of a refusal (memory), an
    interruption or a failure, each recorded in the state."""
    state = load_state(folder)
    done: dict[str, Any] = state["pages"]
    write("\n".join(plan_lines(pages, state, floor_mb=floor_mb)) + "\n")
    for page in pages:
        if done.get(page.id, {}).get("status") == "finished":
            continue
        try:
            preflight(floor_mb=floor_mb, read=read_free)
        except LowMemory as refused:
            done[page.id] = {"status": "refused", "reason": "low_memory"}
            _save(folder, state)
            write(f"{refused}\nrun the same command again once memory is free\n")
            return EXIT_LOW_MEMORY
        try:
            samples = _loaded(page, run_page)
        except KeyboardInterrupt:
            done[page.id] = {"status": "interrupted", "reason": "keyboard_interrupt"}
            _save(folder, state)
            write("interrupted; run the same command again to resume this page\n")
            return EXIT_INTERRUPTED
        except Exception as exc:  # noqa: BLE001 - recorded, reported by type, and the run stops
            done[page.id] = {"status": "interrupted", "reason": "error"}
            _save(folder, state)
            write(f"the page failed ({type(exc).__name__}); run the same command again\n")
            return 1
        done[page.id] = {"status": "finished", "data": {"samples": sanitize(samples)}}
        _save(folder, state)
    _save(folder, state)
    write(f"report: {folder / 'report.json'}\n")
    return 0


def dir_allowed(folder: Path, *, local_app_data: Path | None, repo: Path) -> bool:
    """The report folder is never inside the product's `%LOCALAPPDATA%` steer tree nor inside
    the repository (which holds `steerai/.env` and is committed); unknown LOCALAPPDATA refuses."""
    if local_app_data is None:
        return False
    parts = [p.lower() for p in PurePath(folder.resolve()).parts]
    for banned in (PurePath(local_app_data.resolve()) / "steer", PurePath(repo.resolve())):
        prefix = [p.lower() for p in banned.parts]
        if parts[: len(prefix)] == prefix:
            return False
    return True


REPO: Final = Path(__file__).resolve().parents[3]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--dir", type=Path, required=True, help="the report folder (resumable)")
    parser.add_argument("--min-free-mb", type=int, default=FLOOR_MB)
    parser.add_argument("--plan", action="store_true", help="print the plan and stop (dry run)")
    parser.add_argument("--only", default="", help="comma-separated page ids to run (smoke)")
    args = parser.parse_args(argv)
    if args.min_free_mb < FLOOR_MB:
        parser.error(f"--min-free-mb is at least {FLOOR_MB}")
    lad = os.environ.get("LOCALAPPDATA")
    if not dir_allowed(args.dir, local_app_data=Path(lad) if lad else None, repo=REPO):
        parser.error("--dir must be outside the repository and the product's steer folder")
    chosen = tuple(p for p in PAGES if not args.only or p.id in args.only.split(","))
    if not chosen:
        parser.error("--only names no page")
    if args.plan:
        state = load_state(args.dir) if args.dir.is_dir() else {"pages": {}}
        sys.stdout.write("\n".join(plan_lines(chosen, state, floor_mb=args.min_free_mb)) + "\n")
        return 0
    return run(args.dir, pages=chosen, floor_mb=args.min_free_mb)


# ---- live (Windows, the probe's own Chrome) -----------------------------------------------------

PAGE_WAIT_S: Final = 25.0
WALL_S: Final = 300.0


def _say(text: str) -> None:  # pragma: no cover - live
    sys.stdout.write(text)
    sys.stdout.flush()


def _never_called(_system: list[str], _blocks: list[str]) -> Any:  # Any: never returns
    raise RuntimeError("probe: P3 never calls the model")


def _skipped(
    status: Status, risk: Risk | None = None, code: ErrorCode | None = None
) -> dict[str, Any]:  # Any: JSON
    """A sample with nothing watched; `code` is the actuation's closed error code."""
    return {"status": status, "risk": risk, "code": None if code is None else code.value}


def _front(hwnd: int, pid: int) -> dict[str, str]:  # pragma: no cover - live
    """Whose window is in front (`own` when its process is the probe's Chrome) and the probe
    window's cover token (`clear` when none): closed tokens, never a name or a title."""
    from steerai.probes.win_input import foreground_hwnd  # noqa: PLC0415
    from steerai.probes.windows import window_cover, window_pid  # noqa: PLC0415
    from steerai.world.cover import cover_of  # noqa: PLC0415

    try:
        front: Front = "own" if window_pid(foreground_hwnd()) == pid else "other"
    except OSError:
        front = "unread"
    try:
        cover: str = cover_of(window_cover(hwnd)) or "clear"
    except OSError:
        cover = "unread"
    return {"front": front, "cover": cover}


def _one(
    ports: Any, act: ProbeAct, where: Callable[[], dict[str, str]]
) -> dict[str, Any]:  # pragma: no cover - live; Any: Ports
    """One act on the live page: a fresh read, the target, the gate's rating, the act port, the
    watch, then `measure`. An act rated above R1 is never sent. `where` reads the front window
    and the cover just before the act, and again after an act that was not delivered. The
    precondition of each act: the probe's own window is in front (`not_foreground` otherwise,
    nothing sent); a cover the world refuses on is `covered`. Neither is a sample."""
    from steerai.loop2.loop import WindowCovered  # noqa: PLC0415

    try:
        return _one_in_front(ports, act, where)
    except WindowCovered:
        return _skipped("covered")


def _one_in_front(
    ports: Any, act: ProbeAct, where: Callable[[], dict[str, str]]
) -> dict[str, Any]:  # pragma: no cover - live; Any: Ports
    """`_one` once the world allows a read."""
    from steerai.action.dispositions import Delivery  # noqa: PLC0415
    from steerai.errors import SteerError  # noqa: PLC0415
    from steerai.loop2.loop import PortInterrupted, observer_scope  # noqa: PLC0415

    read = ports.observe()
    found = target_of(act, read)
    if isinstance(found, str):
        return _skipped(found)
    sent = dispatch_for(act, found, read)
    if sent.risk not in ("R0", "R1"):
        return _skipped("gated", sent.risk)
    before = replace(read, acted_value=ports.read_value(found))
    seen = where()
    if seen["front"] != "own":
        return {**_skipped("not_foreground", sent.risk), **seen}
    try:
        result = ports.act(sent)
    except (SteerError, PortInterrupted):
        return {**_skipped("error", sent.risk), **seen}
    if result.delivery is Delivery.NOT_DELIVERED and not result.action.skipped:
        after = {f"{k}_after": v for k, v in where().items()}
        return {**_skipped("not_sent", sent.risk, result.action.code), **seen, **after}
    watched = ports.watch(before, sent)
    acted, scope = observer_scope(before, sent, full_hold=False)
    sample = measure(
        before,
        watched.after,
        watched.report,
        acted=acted or scope,
        read_back=result.read_back,
        verb=act.verb,
    )
    return {**sample, "risk": sent.risk, **seen}


def _drive(page: ProbePage, hwnd: int, pid: int) -> list[dict[str, Any]]:  # pragma: no cover
    """Every act of `page` through one `LiveWorld` on the probe's own window (loop thread)."""
    from steerai.loop2.decide_port import TaskGenerations  # noqa: PLC0415
    from steerai.loop2.live_world import (  # noqa: PLC0415
        LiveConfig,
        LiveWorld,
        WindowsPlatform,
        run_on_loop_thread,
    )
    from steerai.loop2.task import Budgets, Envelope, Task  # noqa: PLC0415
    from steerai.orchestrator.trace import ListTrace  # noqa: PLC0415
    from steerai.session.monitor import DEFAULT_KILL_KEY  # noqa: PLC0415

    class ProbePlatform(WindowsPlatform):
        def provider(self) -> Any:  # Any: a never-called `Call`
            return _never_called

        def counter(self) -> Any:  # Any: a never-called `Counter`
            return _never_called

    config = LiveConfig(
        task_id="p3-probe",
        hwnd=hwnd,
        kill_key=DEFAULT_KILL_KEY,
        trace_level="redacted",
        trace=ListTrace(),
        generations=TaskGenerations(),
        bound_pid=pid,
        bound_image="chrome.exe",
    )
    task = Task(
        id="p3-probe",
        goal="probe",
        subgoals=(),
        envelope=Envelope(grants=(), mode="bootstrap"),
        budgets=Budgets(
            max_actions=len(page.acts) + 1,
            max_model_calls=1,
            max_tokens=1,
            max_cost_usd=0.01,
            max_wall_s=WALL_S,
        ),
        history=[],
    )
    platform = ProbePlatform()

    def where() -> dict[str, str]:
        return _front(hwnd, pid)

    def work() -> list[dict[str, Any]]:
        with LiveWorld(config, platform) as world:
            world.bring_to_front()
            ports = world.ports(task)
            return [
                {"act": i, "verb": a.verb, "hazard": a.hazard, **_one(ports, a, where)}
                for i, a in enumerate(page.acts)
            ]

    return run_on_loop_thread(work, release=platform.release_com)


class _Live:  # pragma: no cover - live, Windows only
    """The probe's page server and its one Chrome (own profile, own debugging port)."""

    def __init__(self) -> None:
        from steerai.probes.layer_b_pages import PageServer  # noqa: PLC0415

        self.server = PageServer(served_pages()).__enter__()
        self.base = f"http://127.0.0.1:{self.server.port}"
        self.proc: Any = None  # Any: a Popen
        self.profile: Path | None = None
        self.cdp: Any = None  # Any: a CdpSession
        self.hwnd = 0

    def _start(self, path: str) -> None:
        import tempfile  # noqa: PLC0415

        from steerai.probes.chrome_a11y import CHROME_DEFAULT, launch_chrome  # noqa: PLC0415
        from steerai.probes.layer_b import _free_port, _ours  # noqa: PLC0415
        from steerai.probes.memory_guard import claim_browser  # noqa: PLC0415
        from steerai.probes.windows import wait_window_for_pid  # noqa: PLC0415

        if not CHROME_DEFAULT.is_file():
            raise OSError("Chrome is not installed")
        claim_browser()
        self.profile = Path(tempfile.mkdtemp(prefix="steer-p3-chrome-"))
        port = _free_port()
        self.proc = launch_chrome(
            CHROME_DEFAULT, self.profile, port, self.base + path, window_size=(1100, 900)
        )
        window = wait_window_for_pid(self.proc.pid, timeout_s=30.0, process=self.proc)
        self.hwnd = int(window.hwnd)
        self.cdp, _ = _ours(port, self.server.port)

    def _go(self, path: str) -> None:
        import contextlib  # noqa: PLC0415
        import time  # noqa: PLC0415

        with contextlib.suppress(Exception):  # an alert left open from the page before
            self.cdp.call("Page.handleJavaScriptDialog", {"accept": True})
        self.cdp.call("Page.navigate", {"url": self.base + path})
        end = time.monotonic() + PAGE_WAIT_S
        while True:
            reply = self.cdp.call(
                "Runtime.evaluate", {"expression": "document.readyState", "returnByValue": True}
            )
            if reply.get("result", {}).get("value") == "complete":
                break
            if time.monotonic() > end:
                raise OSError("the page did not load")
            time.sleep(0.05)
        time.sleep(instant_search.SETTLE_S)

    def page(self, page: ProbePage) -> list[dict[str, Any]]:
        if self.proc is None:
            self._start(page.path)
        self._go(page.path)
        return _drive(page, self.hwnd, int(self.proc.pid))

    def close(self) -> None:
        import contextlib  # noqa: PLC0415
        import shutil  # noqa: PLC0415

        from steerai.probes.chrome_a11y import stop_chrome  # noqa: PLC0415
        from steerai.probes.memory_guard import release_browser  # noqa: PLC0415

        if self.cdp is not None:
            with contextlib.suppress(Exception):
                self.cdp.close()
        if self.proc is not None and self.profile is not None:
            stop_chrome(self.proc, self.profile)
            shutil.rmtree(self.profile, ignore_errors=True)
            release_browser()
        self.server.__exit__(None, None, None)


def run(folder: Path, *, pages: tuple[ProbePage, ...], floor_mb: int) -> int:  # pragma: no cover
    """The live session: one server, one Chrome, every page not finished."""
    from steerai.probes.memory_guard import free_physical_mb  # noqa: PLC0415

    if sys.platform != "win32":
        _say("P3 runs on Windows only\n")
        return 1
    live = _Live()
    try:
        return run_session(
            folder,
            run_page=live.page,
            read_free=free_physical_mb,
            write=_say,
            pages=pages,
            floor_mb=floor_mb,
        )
    finally:
        live.close()


if __name__ == "__main__":
    raise SystemExit(main())
