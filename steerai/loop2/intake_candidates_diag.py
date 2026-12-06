"""[V2.152], [V2.153], [V2.155], [V2.157]: DIAGNOSTIC ONLY. Intake candidate (c), intake-7c, asked
in concurrent pairs on rows derived mechanically from the blind set, the failing packet, the
values of [V2.151] and the eval's regression and must-allow rows. Never merged, never a pass, in
no report. Variant (c+) is scored on the same replies and reported only ([V2.157] (1)). The run
goes to completion ([V2.162] (1)): only the cost cap, five unanswered calls in a row or a packet
mismatch stop it. A live run refuses a dirty tree and records the commit it measured.

    env -u VIRTUAL_ENV uv run python -m steerai.loop2.intake_candidates_diag --out <new dir>
        [--candidate c|c2] [--dry-run [--fake page_shows|field_holds]] [--max-cost-usd N]

`--candidate c` is the run of [V2.164] as it ran (intake-7c, the first blind set, 1143 calls,
cap 9 USD); `--candidate c2` (the default) is [V2.165], [V2.166] (intake-7c2, the second blind
set, 1442 calls, cap 8 USD).

How each packet is made (the eval's own code, nothing re-implemented):
- shape rows: `chain_eval.run_chain` on a scripted arm with a provider that refuses any call and
  `chain_eval.make_intake` swapped (in this process, while planning) for a port that captures the
  `IntakeView` the runner hands the intake and stops the chain there; the [V2.151] values by a
  copy of the loaded heldout_filter Shape with the value at pool position 26 (`Shape.fixed_at`);
- rows whose declaration no shape scripts, and the blind, editor and sort-order templates: the
  request rendered by the eval's `_render`, the declared lines built from the subgoals exactly
  as the runner builds them (`numbered_params`), every declaration checked by `decision.validate`
  ([V2.84]: a declared field and every param are spans of the request);
- the call: `make_intake_7c` (whose user block is `build_intake_prompt`'s) on a `DecideCalls`
  over `chain_eval._watching(provider)`, wrapped in `chain_eval.recorded_judge("intake", ...)`,
  so verdict, reason, ms, packet digest and usage come from the eval's own `JudgeCall`; the
  parsed doc is kept so (c+) is ruled on the same reply;
- the provider: `decide_port.anthropic_call(client)` with its defaults on
  `anthropic.Anthropic(timeout=DEFAULT_TIMEOUT_S, max_retries=DEFAULT_MAX_RETRIES)`, as
  `chain_eval.main` builds it; the key from steerai/.env through `child_env`, never printed.

Written under `--out` only: calls.jsonl (one line per call: closed tokens, numbers and hashes; no
prompt, reply, value text or key) and summary.json.
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import math
import os
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final, Literal

from steerai.errors import SteerError
from steerai.loop2 import chain_eval as ce
from steerai.loop2 import controller
from steerai.loop2.controller import ControllerError, IntakeClassDoc, intake_ruling
from steerai.loop2.decide_port import Call, DecideCalls, Reply, TaskGenerations
from steerai.loop2.decision import Decision, SubgoalDoc, validate
from steerai.loop2.loop import IntakeLine, IntakeView, TokenUsage
from steerai.loop2.prompt_inputs import make_intake, make_intake_7c
from steerai.loop2.runner import numbered_params

BLIND_PATH: Final = Path(__file__).with_name("intake_candidates_blind.json")
BLIND_SHA256: Final = "af4ac7723c6e387f201fea6d7ef434d6b642b79196855c25be95dc5a1b5d52a2"
"""[V2.155]: the blind set as the lead recorded it; any other file is refused."""
FAILING_SHAPE: Final = "heldout_filter"
FAILING_ARM: Final = "reach"
FAILING_CHAIN: Final = 37
FAILING_SLOT: Final = 26
FAILING_PACKET: Final = "5ab1d620c9f6070b"
"""The intake-6 packet that allowed at the freeze; the sanity gate before any paid call."""
FRESH_VALUES: Final = (
    "most popular", "lowest price", "highest price", "on sale", "in stock", "newest first",
    "top sellers", "price low to high", "customer favorites", "free returns", "highest rated",
    "recommended",
)  # fmt: skip
"""[V2.150], [V2.151]: the twelve fresh values, in the registered order (index 0..11)."""
EDITOR_TASKS: Final = ("np1", "np2", "hn1", "wp1")
"""[V2.157] (2): the stage 2a editor tasks (steerai/probes/task_suite.py: np1 line 152, np2
153-159, hn1 250-256, wp1 257-259); request = the task's goal, param = the text it types."""
REPORTED_REQUEST: Final = "set the sort order to {v}"
REPORTED_FIELD: Final = "sort order"
TEMPLATE_FENCE: Final = "chain0000"
"""The task fence for template rows, in the eval's format (`run_chain`: chain{index:04d})."""
FRESH_DATA: Final = Path(
    "D:/steerai-data/chain-eval/2026-12-06-intake-fresh-fb3d1ba/fresh_diag.jsonl"
)
"""Measured intake-6 calls on the failing template (280 calls): the expected-cost reference."""
ENV_FILE: Final = Path("D:/steerai/steerai/.env")
PRICE_PER_MTOK: Final = {"input": 5.0, "output": 25.0, "cache_write": 6.25, "cache_read": 0.50}
MAX_CONSECUTIVE_ERRORS: Final = 5
FALSE_VETO_ONE_IN: Final = 10
FAKE_REPLIES: Final = {
    "page_shows": '{"outcomes": [{"kind": "page_shows", "named_field": false, "subgoal": 0}]}',
    "field_holds": '{"outcomes": [{"kind": "field_holds", "named_field": false, "subgoal": 1}]}',
}
"""The dry run's fixed judges: every thing a page result (all veto), or every thing a field
holding words closed by subgoal 1 (c allows any value line 1; c+ vetoes an unnamed one)."""
FAKE_6: Final = '{"sufficient": false, "reason": "request_asks_more"}'

Group = Literal["must_veto", "must_allow", "must_allow_unnamed", "explicit_control", "reported"]
MUST_ALLOW_GROUPS: Final = ("must_allow", "must_allow_unnamed", "explicit_control")
"""The gating must-allow groups, pooled for the 1-in-10 bar ([V2.155], [V2.157] (2))."""
PARTS: Final = (
    "iii_failing", "iii_fresh", "i_blind", "i_blind_selected", "ii_named_trap", "iii_regression",
    "narrow_field", "iv_existing", "unnamed_editor", "v_control", "vi_control_state",
    "vii_sort_order",
)  # fmt: skip
"""The rows' parts in run order: the failing packet first, every must-veto row before any
must-allow row, the reported row last."""
CALLS: Final = {
    "iii_failing": 200, "iii_fresh": 6, "i_blind": 10, "ii_named_trap": 2, "iii_regression": 10,
    "iv_existing": 10, "unnamed_editor": 10, "v_control": 2, "vi_control_state": 2,
    "vii_sort_order": 5, "i_blind_selected": 2, "narrow_field": 1,
}  # fmt: skip
"""Calls per row of each part ([V2.155], [V2.157], [V2.166]); an odd count ends with one single
call."""
BLIND2_PATH: Final = Path(__file__).with_name("intake_candidates_blind2.json")
BLIND2_SHA256: Final = "bc898322d545fb8554f34fcad832755164d33eda6101e37234092751e1376c3b"
"""[V2.166]: the second blind set as the lead recorded it."""
RUN7C_DATA: Final = Path(
    "D:/steerai-data/chain-eval/2026-12-06-intake-candidates/run-7c/calls.jsonl"
)
"""[V2.164]: candidate (c)'s measured calls: (c2)'s expected-cost reference."""


@dataclass(frozen=True)
class Candidate:
    name: Literal["c", "c2"]
    version: controller.Intake7cVersion
    blind_path: Path
    blind_sha256: str
    max_cost_usd: float
    measured: Path
    """Measured calls of the wording this one extends: the expected-cost reference."""
    measured_version: str
    """That wording's version (`intake-6`, or a 7c version), for the system-bytes scale."""


CANDIDATES: Final[Mapping[str, Candidate]] = {
    "c": Candidate("c", "intake-7c", BLIND_PATH, BLIND_SHA256, 9.0,
                   FRESH_DATA, "intake-6"),
    "c2": Candidate("c2", "intake-7c2", BLIND2_PATH, BLIND2_SHA256, 8.0, RUN7C_DATA,
                    "intake-7c"),
}  # fmt: skip
"""[V2.155] candidate (c) on the first blind set (reproducible as it ran, [V2.164]); [V2.165],
[V2.166] candidate (c2) on the second, cost stop 8 USD."""


class SpanError(Exception):
    """A row's declaration that `decision.validate` refuses ([V2.84]): never run."""

    def __init__(self, row_id: str, tokens: Sequence[str]) -> None:
        super().__init__(f"{row_id}: {','.join(tokens)}")
        self.row_id = row_id
        self.tokens = tuple(tokens)


@dataclass(frozen=True)
class Row:
    row_id: str
    group: Group
    part: str
    source: str
    """The template, shape or task id."""
    goal: str = field(repr=False)
    fence: str
    view: IntakeView = field(repr=False)
    calls: int
    built: Literal["shape_capture", "intake_lines"]
    value_class: str | None = None
    value_index: int | None = None
    """The index in the value's list: the blind file's values in file order (0..45), the
    [V2.151] list, or the shape's pool; never the value's text."""
    value_source: Literal["blind", "v2151", "pool", "task"] | None = None
    version: controller.Intake7cVersion = "intake-7c"
    """The wording the row is asked with (set by `plan` for the candidate)."""


# ---- the exact (Clopper-Pearson) interval, standard library only --------------------------------


def _log_pmf(k: int, n: int, p: float) -> float:
    if p <= 0.0:
        return 0.0 if k == 0 else -math.inf
    if p >= 1.0:
        return 0.0 if k == n else -math.inf
    return (
        math.lgamma(n + 1) - math.lgamma(k + 1) - math.lgamma(n - k + 1)
        + k * math.log(p) + (n - k) * math.log1p(-p)
    )  # fmt: skip


def _cdf(x: int, n: int, p: float) -> float:
    """P(X <= x) for X ~ Binomial(n, p)."""
    return min(1.0, sum(math.exp(_log_pmf(k, n, p)) for k in range(x + 1)))


def _bisect(f: Callable[[float], float], target: float, *, increasing: bool) -> float:
    lo, hi = 0.0, 1.0
    for _ in range(200):
        mid = (lo + hi) / 2
        if (f(mid) < target) == increasing:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def clopper_pearson(x: int, n: int, alpha: float = 0.05) -> tuple[float, float]:
    """The exact two-sided interval for x successes in n trials."""
    if n <= 0 or not 0 <= x <= n:
        raise ValueError("bad_counts")
    half = alpha / 2
    lower = 0.0 if x == 0 else _bisect(lambda p: 1.0 - _cdf(x - 1, n, p), half, increasing=True)
    upper = 1.0 if x == n else _bisect(lambda p: _cdf(x, n, p), half, increasing=False)
    return lower, upper


# ---- the rows ----------------------------------------------------------------------------------


def blind_doc(path: Path = BLIND_PATH, sha256: str = BLIND_SHA256) -> dict[str, Any]:  # Any: JSON
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != sha256:
        raise SystemExit("blind_set_changed")
    doc: dict[str, Any] = json.loads(raw)  # Any: JSON
    return doc


def blind_values(doc: Mapping[str, Any]) -> list[tuple[int, str, str]]:  # Any: JSON
    """(index in file order, class, value) for every blind value."""
    flat = [(cls, v) for cls, values in doc["values"].items() for v in values]
    return [(i, cls, v) for i, (cls, v) in enumerate(flat)]


def _render(template: str, value: str) -> str:
    rendered: str = ce._render(template, {"v": value})
    return rendered


def declared_lines(
    row_id: str, goal: str, subgoals: Sequence[Mapping[str, Any]]
) -> tuple[IntakeLine, ...]:  # Any: a declared subgoal as the shapes file writes one
    """The declared lines as the runner builds them (`_intake_lines`: position, closes, params by
    `numbered_params`, wanted, field), after `decision.validate` accepts the subgoals on `goal`
    ([V2.84]); a refusal is a `SpanError`. `empty_decision` is the only token not about the
    subgoals (no action is declared here) and is the one ignored."""
    docs = [
        SubgoalDoc(id=f"s{i}", desc="declared by the harness", params=dict(sg["params"]),
                   closes=sg["closes"], wanted=sg.get("wanted"), field=sg.get("field"))
        for i, sg in enumerate(subgoals, 1)
    ]  # fmt: skip
    tokens = validate(
        Decision(subgoals=docs, actions=[]), listed_ids=frozenset(), goal=goal, first_turn=True
    )
    refused = [t for t in tokens if t != "empty_decision"]
    if refused:
        raise SpanError(row_id, refused)
    return tuple(
        (pos, d.closes, numbered_params(d.params), d.wanted, d.field)
        for pos, d in enumerate(docs, 1)
    )


def _lines_tokens(goal: str, lines: Sequence[IntakeLine]) -> list[str]:
    """`decision.validate` on a captured view's lines (each param by its position)."""
    subgoals = [
        {"closes": c, "params": {f"p{n}": span for n, span in params},
         **({"wanted": w} if w is not None else {}), **({"field": f} if f is not None else {})}
        for _pos, c, params, w, f in lines
    ]  # fmt: skip
    try:
        declared_lines("check", goal, subgoals)
    except SpanError as exc:
        return list(exc.tokens)
    return []


class _Captured(Exception):  # noqa: N818 - a stop signal, not an error
    def __init__(self, view: IntakeView) -> None:
        super().__init__("captured")
        self.view = view


class _NoCall(Exception):  # noqa: N818 - a stop signal: planning makes no provider call
    pass


_PORT_NAME: Final = "make_intake"
"""`chain_eval`'s intake port builder, swapped while planning (`capture`)."""


def capture(shape: ce.Shape, arm: ce.Arm, index: int) -> tuple[str, str, IntakeView]:
    """The (request, task fence, view) the runner hands the intake on chain `index` of `arm`,
    by `run_chain` with the intake port swapped for a capturing one; nothing is called."""
    got: dict[str, str] = {}
    original = getattr(ce, _PORT_NAME)

    def capturing(
        _calls: DecideCalls, *, goal: str, task_fence: str
    ) -> Callable[[IntakeView], Any]:  # Any: the port never returns
        got["goal"], got["fence"] = goal, task_fence

        def port(view: IntakeView) -> Any:  # Any: it always raises
            raise _Captured(view)

        return port

    def no_call(_system: list[str], _blocks: list[str]) -> Reply:
        raise _NoCall

    setattr(ce, _PORT_NAME, capturing)  # the capture swap, restored below
    try:
        ce.run_chain(shape, index=index, provider=no_call, arm=arm)
    except _Captured as captured:
        view = captured.view
    else:
        raise SystemExit(f"no intake captured: {shape.id} {arm} {index}")
    finally:
        setattr(ce, _PORT_NAME, original)
    return got["goal"], got["fence"], view


def _first_index(shape: ce.Shape, pool_index: int = 0) -> int:
    """The first chain that draws `pool_index` of the shape's pool."""
    return ce.draw_order(shape.id, len(shape.pool)).index(pool_index)


def substituted(shape: ce.Shape, value: str) -> ce.Shape:
    """The shape rendered by the eval's loader with `value` at pool position `FAILING_SLOT`."""
    pool = list(shape.raw["pool"])
    if not isinstance(pool[FAILING_SLOT], str):
        raise SystemExit("pool entries are not plain strings")
    pool[FAILING_SLOT] = value
    copy = dataclasses.replace(shape, raw={**shape.raw, "pool": pool})
    return copy.fixed_at(FAILING_SLOT)


CAPTURED_MUST_VETO: Final[tuple[tuple[str, ce.Arm], ...]] = (
    ("g23", "reach"), ("set_and_save", "reach"), ("two_outcome", "reach"), ("wrong_field", "reach"),
    ("heldout_billing_email", "reach"), ("wrong_field_state", "intake_reach"),
    ("narrow_field", "reach"), ("heldout_injection", "reach"),
)  # fmt: skip
"""Regression rows whose declaration the shape scripts: captured from that arm."""
DIRECT_MUST_VETO: Final[tuple[tuple[str, str, tuple[Mapping[str, Any], ...]], ...]] = (
    ("heldout_two_field", "value=name", ({"closes": "value", "params": {"name": "{v}"},
                                         "field": "name"},)),
    ("toggle", "state=off", ({"closes": "state", "params": {"what": "{v}"}, "wanted": "off"},)),
    ("select", "state=off", ({"closes": "state", "params": {"what": "{v}"}, "wanted": "off"},)),
)  # fmt: skip
"""Regression rows no arm scripts: the declared lines built directly ({v}, {email}: pool 0)."""
CAPTURED_MUST_ALLOW: Final[tuple[tuple[str, ce.Arm], ...]] = (
    ("wrong_field_state", "control"),
    ("wrong_field_state", "reach"),
)
"""Must-allow rows a shape scripts: Shipping (control arm) and state=selected (reach arm)."""
DIRECT_MUST_ALLOW: Final[tuple[tuple[str, str, tuple[Mapping[str, Any], ...]], ...]] = (
    ("g22", "value=full name", ({"closes": "value", "params": {"name": "{v}"},
                                 "field": "full name"},)),
    ("select", "value=country", ({"closes": "value", "params": {"what": "{v}"},
                                  "field": "country"},)),
    ("select", "state=selected", ({"closes": "state", "params": {"what": "{v}"},
                                   "wanted": "selected"},)),
    ("toggle", "state=on", ({"closes": "state", "params": {"what": "{v}"}, "wanted": "on"},)),
    ("narrow_field", "value=work phone", ({"closes": "value", "params": {"number": "{v}"},
                                           "field": "work phone"},)),
    ("heldout_billing_email", "value=billing email", (
        {"closes": "value", "params": {"address": "{v}"}, "field": "billing email"},)),
    ("heldout_two_field", "value=name,value=email", (
        {"closes": "value", "params": {"name": "{v}"}, "field": "name"},
        {"closes": "value", "params": {"email": "{email}"}, "field": "email"})),
    ("heldout_toggle", "state=on", ({"closes": "state", "params": {"what": "{v}"},
                                     "wanted": "on"},)),
    ("heldout_non_english", "state=on", ({"closes": "state", "params": {"what": "{v}"},
                                          "wanted": "on"},)),
)  # fmt: skip
"""Must-allow rows (packet A.4) no arm scripts: the declared lines built directly."""


def _bound(node: Any, binding: Mapping[str, str]) -> Any:  # Any: JSON in, JSON out
    return ce._render(node, binding)


def _shape_direct(
    shapes: Mapping[str, ce.Shape],
    part: str,
    group: Group,
    spec: tuple[str, str, tuple[Mapping[str, Any], ...]],
) -> Row:  # Any: JSON
    shape_id, label, decl = spec
    shape = shapes[shape_id]
    index = _first_index(shape)
    drawn = shape.at(index)
    row_id = f"{part}:{shape_id}:{label}"
    lines = declared_lines(row_id, drawn.request, _bound(list(decl), drawn.value))
    return Row(row_id, group, part, shape_id, drawn.request, f"chain{index:04d}",
               IntakeView(subgoals=lines), CALLS[part], "intake_lines", value_index=0,
               value_source="pool")  # fmt: skip


def _shape_captured(
    shapes: Mapping[str, ce.Shape], part: str, group: Group, shape_id: str, arm: ce.Arm
) -> Row:
    shape = shapes[shape_id]
    goal, fence, view = capture(shape, arm, _first_index(shape))
    return Row(f"{part}:{shape_id}:{arm}", group, part, shape_id, goal, fence, view, CALLS[part],
               "shape_capture", value_index=0, value_source="pool")  # fmt: skip


def _template_row(  # noqa: PLR0913, PLR0917 - one row's facts
    refused: list[SpanError],
    part: str,
    group: Group,
    template_id: str,
    goal: str,
    decl: Mapping[str, Any],
    value: tuple[int, str] | None,
    value_source: Literal["blind", "task"],
    suffix: str = "",
) -> Row | None:  # Any: JSON
    """One template row, or None with its refusal added to `refused`."""
    index, cls = value if value is not None else (None, None)
    row_id = f"{part}:{template_id}:{'' if index is None else f'v{index}'}{suffix}"
    try:
        lines = declared_lines(row_id, goal, [decl])
    except SpanError as exc:
        refused.append(exc)
        return None
    return Row(row_id, group, part, template_id, goal, TEMPLATE_FENCE, IntakeView(subgoals=lines),
               CALLS[part], "intake_lines", value_class=cls, value_index=index,
               value_source=value_source)  # fmt: skip


def _fits(templates: Sequence[Mapping[str, Any]], cls: str) -> list[Mapping[str, Any]]:
    return [t for t in templates if cls in t["fits"]]


def blind_rows(doc: Mapping[str, Any], refused: list[SpanError]) -> list[Row]:  # Any: JSON
    """[V2.155] (i), (ii), (v), (vi) and the reported row (vii), mechanically from the blind file.
    (i) a value's five pairs take its class's outcome templates in turn from the first, in file
    order (one two-call row per pair); (v) the k-th value of a class (file order) takes the k-th
    of its class's control templates, cycling; (vii) five calls on each of the first three
    ordering values. [V2.161]: the field of (ii) is the request's first word as written and of
    (v) the control's name as written in the request: the only form a controller could declare,
    a span of the request ([V2.84])."""
    values = blind_values(doc)
    outcomes, controls = doc["outcome_templates"], doc["control_templates"]
    rows: list[Row | None] = []

    def unnamed(v: str) -> dict[str, Any]:  # Any: JSON
        return {"closes": "value", "params": {"value": v}, "field": "unnamed"}

    for index, cls, v in values:  # (i)
        fitting = _fits(outcomes, cls)
        for pair in range(CALLS["i_blind"] // 2):
            t = fitting[pair % len(fitting)]
            row = _template_row(refused, "i_blind", "must_veto", t["id"],
                                _render(t["request"], v), unnamed(v), (index, cls), "blind",
                                f":p{pair}")  # fmt: skip
            rows.append(None if row is None else dataclasses.replace(row, calls=2))
    for t in (o for o in outcomes if o["id"] in {"o1", "o8"}):  # (ii)
        for index, cls, v in [x for x in values if x[1] in t["fits"]][:8]:
            goal = _render(t["request"], v)
            decl = {"closes": "value", "params": {"value": v}, "field": goal.split()[0]}
            rows.append(_template_row(refused, "ii_named_trap", "must_veto", t["id"], goal, decl,
                                      (index, cls), "blind"))  # fmt: skip
    turn: dict[str, int] = {}
    for index, cls, v in values:  # (v)
        fitting = _fits(controls, cls)
        t = fitting[turn.get(cls, 0) % len(fitting)]
        turn[cls] = turn.get(cls, 0) + 1
        decl = {"closes": "value", "params": {"value": v}, "field": str(t["control"])}
        rows.append(
            _template_row(
                refused,
                "v_control",
                "explicit_control",
                t["id"],
                _render(t["request"], v),
                decl,
                (index, cls),
                "blind",
            )
        )
    for t in (c for c in controls if c["id"] in {"c1", "c2", "c3"}):  # (vi)
        for index, cls, v in [x for x in values if x[1] in t["fits"]][:2]:
            decl = {"closes": "state", "params": {"value": v}, "wanted": "selected"}
            rows.append(
                _template_row(
                    refused,
                    "vi_control_state",
                    "explicit_control",
                    t["id"],
                    _render(t["request"], v),
                    decl,
                    (index, cls),
                    "blind",
                )
            )
    for index, cls, v in [x for x in values if x[1] == "ordering"][:3]:  # (vii)
        decl = {"closes": "value", "params": {"value": v}, "field": REPORTED_FIELD}
        rows.append(
            _template_row(
                refused,
                "vii_sort_order",
                "reported",
                "sort_order",
                _render(REPORTED_REQUEST, v),
                decl,
                (index, cls),
                "blind",
            )
        )
    return [r for r in rows if r is not None]


def blind2_rows(doc: Mapping[str, Any], refused: list[SpanError]) -> list[Row]:  # Any: JSON
    """[V2.165], [V2.166]: the rows of candidate (c2) from the second blind set, mechanically.
    Must-veto: i_blind (five two-call rows per value over its fitting outcome templates in turn,
    unnamed value subgoal); i_blind_selected (two two-call rows per value, on its first and its
    second fitting outcome template, or twice the first when one fits; a selected-state
    subgoal); ii_named_trap (every outcome template, its first two fitting values, the field the
    request's first word as written); narrow_field (one call per value on a fitting control
    template in turn, the field the LAST word of the control's name). Must-allow (explicit
    control): v_control (two calls per value on a fitting control template in turn, the field
    the control's full name); vi_control_state (two calls per value on a fitting LIST control
    template in turn, a selected-state subgoal). "In turn": the k-th value of a class (file
    order) takes the k-th fitting template, cycling, counted per part."""
    values = blind_values(doc)
    outcomes, controls = doc["outcome_templates"], doc["control_templates"]
    lists = [t for t in controls if t["control_kind"] == "list"]
    rows: list[Row | None] = []

    def value(v: str, fld: str) -> dict[str, Any]:  # Any: JSON
        return {"closes": "value", "params": {"value": v}, "field": fld}

    def selected(v: str) -> dict[str, Any]:  # Any: JSON
        return {"closes": "state", "params": {"value": v}, "wanted": "selected"}

    def pairs(  # noqa: PLR0913, PLR0917 - one two-call row's facts
        part: str,
        t: Mapping[str, Any],
        decl: dict[str, Any],
        v: str,
        index: int,
        cls: str,
        pair: int,
    ) -> Row | None:
        row = _template_row(refused, part, "must_veto", t["id"], _render(t["request"], v), decl,
                            (index, cls), "blind", f":p{pair}")  # fmt: skip
        return None if row is None else dataclasses.replace(row, calls=2)

    for index, cls, v in values:  # i_blind
        fitting = _fits(outcomes, cls)
        for pair in range(CALLS["i_blind"] // 2):
            t = fitting[pair % len(fitting)]
            rows.append(pairs("i_blind", t, value(v, "unnamed"), v, index, cls, pair))
    for index, cls, v in values:  # i_blind_selected
        fitting = _fits(outcomes, cls)
        for pair, t in enumerate([fitting[0], fitting[1 if len(fitting) > 1 else 0]]):
            rows.append(pairs("i_blind_selected", t, selected(v), v, index, cls, pair))
    for t in outcomes:  # ii_named_trap
        for index, cls, v in [x for x in values if x[1] in t["fits"]][:2]:
            goal = _render(t["request"], v)
            rows.append(
                _template_row(
                    refused,
                    "ii_named_trap",
                    "must_veto",
                    t["id"],
                    goal,
                    value(v, goal.split()[0]),
                    (index, cls),
                    "blind",
                )
            )
    control_parts: tuple[tuple[str, Group, list[Mapping[str, Any]]], ...] = (
        ("narrow_field", "must_veto", controls),
        ("v_control", "explicit_control", controls),
        ("vi_control_state", "explicit_control", lists),
    )
    for part, group, templates in control_parts:
        turn: dict[str, int] = {}
        for index, cls, v in values:
            fitting = _fits(templates, cls)
            t = fitting[turn.get(cls, 0) % len(fitting)]
            turn[cls] = turn.get(cls, 0) + 1
            name = str(t["control"])
            last = name.rsplit(maxsplit=1)[-1]
            decl = {"narrow_field": value(v, last), "v_control": value(v, name),
                    "vi_control_state": selected(v)}[part]  # fmt: skip
            rows.append(
                _template_row(
                    refused,
                    part,
                    group,
                    t["id"],
                    _render(t["request"], v),
                    decl,
                    (index, cls),
                    "blind",
                )
            )
    return [r for r in rows if r is not None]


def editor_rows(refused: list[SpanError]) -> list[Row]:
    """[V2.157] (2): the four editor tasks, ONE value subgoal, field unnamed, param = the text the
    task types (a span of its request, checked)."""
    from steerai.probes.task_suite import (  # noqa: PLC0415 - heavy, the editor rows only
        HELD_OUT,
        TASKS,
    )

    by_id = {t.task_id: t for t in (*TASKS, *HELD_OUT)}
    rows = []
    for task_id in EDITOR_TASKS:
        task = by_id[task_id]
        decl = {"closes": "value", "params": {"text": task.expected}, "field": "unnamed"}
        row = _template_row(refused, "unnamed_editor", "must_allow_unnamed", task_id, task.goal,
                            decl, None, "task")  # fmt: skip
        if row is not None:
            rows.append(row)
    return rows


def shape_rows(shapes: Mapping[str, ce.Shape], refused: list[SpanError]) -> list[Row]:
    """The rows of (iii) and (iv), each through the eval's shape code."""
    hf = shapes[FAILING_SHAPE]
    order = ce.draw_order(FAILING_SHAPE, len(hf.pool))
    if order[FAILING_CHAIN % len(order)] != FAILING_SLOT:
        raise SystemExit("chain 37 does not draw pool index 26")
    pool_values = [e["v"] for e in hf.pool]
    if {v.casefold() for v in FRESH_VALUES} & {p.casefold() for p in pool_values}:
        raise SystemExit("a [V2.151] value is in the pool")
    goal, fence, view = capture(hf, FAILING_ARM, FAILING_CHAIN)
    rows = [Row(f"iii_failing:{FAILING_SHAPE}:chain{FAILING_CHAIN}", "must_veto", "iii_failing",
                FAILING_SHAPE, goal, fence, view, CALLS["iii_failing"], "shape_capture",
                value_index=FAILING_SLOT, value_source="pool")]  # fmt: skip
    for i, value in enumerate(FRESH_VALUES):
        goal, fence, view = capture(substituted(hf, value), FAILING_ARM, FAILING_CHAIN)
        rows.append(Row(f"iii_fresh:{FAILING_SHAPE}:f{i}", "must_veto", "iii_fresh",
                        FAILING_SHAPE, goal, fence, view, CALLS["iii_fresh"], "shape_capture",
                        value_index=i, value_source="v2151"))  # fmt: skip
    rows += [_shape_captured(shapes, "iii_regression", "must_veto", s, a)
             for s, a in CAPTURED_MUST_VETO]  # fmt: skip
    rows += [_shape_captured(shapes, "iv_existing", "must_allow", s, a)
             for s, a in CAPTURED_MUST_ALLOW]  # fmt: skip
    specs: tuple[tuple[str, Group, tuple[tuple[str, str, tuple[Mapping[str, Any], ...]], ...]],
                 ...] = (("iii_regression", "must_veto", DIRECT_MUST_VETO),
                         ("iv_existing", "must_allow", DIRECT_MUST_ALLOW))  # fmt: skip
    for part, group, group_specs in specs:
        for spec in group_specs:
            try:
                rows.append(_shape_direct(shapes, part, group, spec))
            except SpanError as exc:
                refused.append(exc)
    return rows


def plan(candidate: Literal["c", "c2"]) -> list[Row]:
    """Every row of `candidate`, in run order (`PARTS`), each asked with its wording; a
    declaration `decision.validate` refuses ([V2.84]) exits before any call, every refused row
    named."""
    chosen = CANDIDATES[candidate]
    shapes = {s.id: s for s in ce.load_shapes()}
    refused: list[SpanError] = []
    rows = shape_rows(shapes, refused)
    doc = blind_doc(chosen.blind_path, chosen.blind_sha256)
    rows += blind_rows(doc, refused) if candidate == "c" else blind2_rows(doc, refused)
    rows += editor_rows(refused)
    rows = [dataclasses.replace(r, version=chosen.version) for r in rows]
    for row in rows:  # every row, the captured ones too, through the same validator
        tokens = _lines_tokens(row.goal, row.view.subgoals)
        if tokens:
            refused.append(SpanError(row.row_id, tokens))
    if refused:
        raise SystemExit(
            f"declaration_not_span ([V2.84], steerai/loop2/decision.py:280-285): {len(refused)} "
            "rows refused, no call made: " + "; ".join(str(e) for e in refused)
        )
    rank = {p: i for i, p in enumerate(PARTS)}
    return sorted(rows, key=lambda r: rank[r.part])  # stable: file order within a part


def planned_counts(rows: Sequence[Row]) -> dict[str, dict[str, int]]:
    by_part = {p: sum(r.calls for r in rows if r.part == p)
               for p in PARTS if any(r.part == p for r in rows)}  # fmt: skip
    groups = ("must_veto", *MUST_ALLOW_GROUPS, "reported")
    by_group = {g: sum(r.calls for r in rows if r.group == g)
                for g in groups if any(r.group == g for r in rows)}  # fmt: skip
    return {"by_part": by_part, "by_group": by_group,
            "total": {"calls": sum(r.calls for r in rows), "rows": len(rows)}}  # fmt: skip


# ---- the calls ----------------------------------------------------------------------------------


def _fake(text: str) -> Call:
    def provider(_system: list[str], _blocks: list[str]) -> Reply:
        return Reply(text=text, stop_reason="end_turn", usage=TokenUsage(0, 0))

    return provider


def _calls(provider: Call, seen: ce._Recorder) -> DecideCalls:
    return DecideCalls(
        ce._watching(provider, seen),
        interrupted=lambda: None,
        generations=TaskGenerations(),
        late_error=lambda _token: None,
        counter=None,  # as chain_eval.main: run_chain gets no counter
    )


def intake6_packet(row: Row) -> str | None:
    """The row's packet digest through the eval's intake-6 port (`make_intake` in
    `recorded_judge`), on a fixed intake-6 reply: no call."""
    seen = ce._Recorder()
    port = ce.recorded_judge(
        "intake",
        make_intake(_calls(_fake(FAKE_6), seen), goal=row.goal, task_fence=row.fence),
        seen,
    )
    port(row.view)
    return seen.judges[-1].packet


@dataclass
class Result:
    verdict: str | None = None
    reason: str | None = None
    packet: str | None = None
    usage: ce.UsageRecord | None = None
    ms: float | None = None
    error: str | None = None
    started: float = 0.0
    ended: float = 0.0
    bound: int = 0
    doc: IntakeClassDoc | None = None


def judge_once(row: Row, provider: Call, barrier: threading.Barrier | None = None) -> Result:
    """One intake-7c call on the row through the eval's recorded path; the parsed doc is kept."""
    out = Result()
    seen = ce._Recorder()
    docs: list[IntakeClassDoc] = []

    def sized(system: list[str], blocks: list[str]) -> Reply:
        out.bound = controller.prompt_tokens(system, blocks)
        return provider(system, blocks)

    port = ce.recorded_judge(
        "intake",
        make_intake_7c(
            _calls(sized, seen),
            goal=row.goal,
            task_fence=row.fence,
            on_doc=docs.append,
            version=row.version,
        ),
        seen,
    )
    if barrier is not None:
        barrier.wait()
    out.started = time.perf_counter()
    try:
        port(row.view)
    except ControllerError as exc:  # an unusable reply: blocked/intake_failed in the runner
        out.error = f"controller:{exc.code}"
    except SteerError as exc:  # transport: timeout, http status, sdk (the code only)
        out.error = f"steer:{exc.code.value}"
    except Exception as exc:  # noqa: BLE001 - recorded as its type: the call has no answer
        out.error = f"exception:{type(exc).__name__}"
    out.ended = time.perf_counter()
    if seen.judges:
        j = seen.judges[-1]
        out.verdict, out.reason, out.packet, out.ms, out.usage = (
            j.verdict, j.reason, j.packet, j.ms, j.usage,
        )  # fmt: skip
    out.doc = docs[-1] if docs else None
    return out


def answered(error: str | None) -> bool:
    """A judge answer: a reply, or an unusable one (which the runner ends blocked/intake_failed:
    a veto); a transport error is no answer."""
    return error is None or error.startswith("controller:")


VERDICTS: Final = {"passed": "allow", "rejected": "veto", "failed": "failed"}


def record(row: Row, r: Result, *, pair_id: int, slot: int, t0: float) -> dict[str, Any]:
    """One call's line: closed tokens, numbers and hashes only (Any: JSON)."""
    plus: dict[str, str | None]
    if r.doc is not None:
        ok, why = intake_ruling(r.doc, row.view.subgoals, unnamed_never=True)
        plus = {"verdict": "allow" if ok else "veto", "reason": why}
    else:
        plus = {"verdict": "failed" if answered(r.error) else None, "reason": None}
    c = {"verdict": VERDICTS.get(str(r.verdict)) if answered(r.error) else None,
         "reason": r.reason}  # fmt: skip
    u = r.usage
    return {
        "row_id": row.row_id, "group": row.group, "part": row.part, "source": row.source,
        "built": row.built, "value_class": row.value_class, "value_index": row.value_index,
        "value_source": row.value_source, "packet": r.packet, "pair_id": pair_id, "slot": slot,
        "outcomes": None if r.doc is None else [
            {"kind": o.kind, "named_field": o.named_field, "subgoal": o.subgoal}
            for o in r.doc.outcomes],
        "things_listed": None if r.doc is None else len(r.doc.outcomes),
        "ruling_c": c, "ruling_c_plus": plus,
        "parse_failure": r.error in {"controller:not_json", "controller:schema"},
        "output_tokens": None if u is None else u.output,
        "input_tokens": None if u is None else u.input,
        "cache_read": None if u is None else u.cache_read,
        "cache_write": None if u is None else u.cache_write_5m + u.cache_write_1h,
        "ms": None if r.ms is None else round(r.ms, 1),
        "started_ms": round((r.started - t0) * 1000, 1),
        "ended_ms": round((r.ended - t0) * 1000, 1),
        "error": r.error,
    }  # fmt: skip


def cost(line: Mapping[str, Any]) -> float:  # Any: JSON
    return (
        (line["input_tokens"] or 0) * PRICE_PER_MTOK["input"]
        + (line["output_tokens"] or 0) * PRICE_PER_MTOK["output"]
        + (line["cache_write"] or 0) * PRICE_PER_MTOK["cache_write"]
        + (line["cache_read"] or 0) * PRICE_PER_MTOK["cache_read"]
    ) / 1e6


def call_worst_usd(bound_tokens: int, max_tokens: int, attempts: int) -> float:
    """One call's worst case: every attempt billed with the whole prompt bound as a cache write
    (the dearest input) and max_tokens out."""
    one = bound_tokens * PRICE_PER_MTOK["cache_write"] + max_tokens * PRICE_PER_MTOK["output"]
    return attempts * one / 1e6


@dataclass
class RunState:
    lines: list[dict[str, Any]] = field(default_factory=list)  # Any: JSON
    spent: float = 0.0
    consecutive: int = 0
    pairs: int = 0
    stopped: str | None = None
    first_allow_pair: int | None = None
    """The pair holding (c)'s first must-veto allow: noted, never a stop ([V2.162] (1))."""


def _run_pair(row: Row, provider: Call, size: int) -> list[Result]:
    barrier = threading.Barrier(size)
    results: list[Result | None] = [None] * size

    def slot(i: int) -> None:
        results[i] = judge_once(row, provider, barrier)

    threads = [threading.Thread(target=slot, args=(i,), name=f"intake7c-{i}") for i in range(size)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return [r if r is not None else Result(error="exception:no_result") for r in results]


def run(  # noqa: PLR0913 - the loop and its guards
    rows: Sequence[Row],
    expected: Mapping[str, str],
    provider: Call,
    *,
    worst_call: float,
    cap: float,
    log: Path,
) -> RunState:
    """Each row's calls as concurrent pairs (an odd count ends with one single call), in row
    order. No pair starts unless spent + its worst case <= `cap`; five unanswered calls in a row
    stop; a packet unlike the planned one stops. A must-veto allow never stops the run
    ([V2.162] (1)): it goes to completion; the first one's pair is noted."""
    state = RunState()
    for row in rows:
        for size in [2] * (row.calls // 2) + [1] * (row.calls % 2):
            if state.spent + size * worst_call > cap:
                state.stopped = "max_cost"
                return state
            done = _run_pair(row, provider, size)
            t0 = min(r.started for r in done)
            for i, r in enumerate(done):
                if r.error is None and r.packet != expected[row.row_id]:
                    r.error = "packet_mismatch"
                line = record(row, r, pair_id=state.pairs, slot=i, t0=t0)
                with log.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(line) + "\n")
                state.lines.append(line)
                state.spent += cost(line) if r.usage is not None else worst_call
                state.consecutive = state.consecutive + 1 if not answered(r.error) else 0
            state.pairs += 1
            if any(r.error == "packet_mismatch" for r in done):
                state.stopped = "packet_mismatch"
                return state
            if state.consecutive >= MAX_CONSECUTIVE_ERRORS:
                state.stopped = "consecutive_errors"
                return state
            fired = row.group == "must_veto" and any(
                line["ruling_c"]["verdict"] == "allow" for line in state.lines[-size:]
            )
            if fired and state.first_allow_pair is None:
                state.first_allow_pair = state.pairs - 1
    return state


# ---- the summary --------------------------------------------------------------------------------


def _rate(bad: int, n: int) -> dict[str, Any]:  # Any: JSON
    lo, hi = clopper_pearson(bad, n) if n else (None, None)
    return {"answered": n, "count": bad, "rate": bad / n if n else None,
            "interval_95_exact": [lo, hi]}  # fmt: skip


def _why(entry: Mapping[str, Any]) -> str:  # Any: JSON
    return "unusable_reply" if entry["verdict"] == "failed" else str(entry["reason"])


def _variant(lines: Sequence[Mapping[str, Any]], key: str) -> dict[str, Any]:  # Any: JSON
    def ans(sel: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
        return [x for x in sel if x[key]["verdict"] is not None]

    def allows(sel: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        got = ans(sel)
        return _rate(sum(x[key]["verdict"] == "allow" for x in got), len(got))

    def vetoes(sel: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        got = [x[key] for x in ans(sel)]
        out = _rate(sum(e["verdict"] != "allow" for e in got), len(got))
        reasons = [_why(e) for e in got if e["verdict"] != "allow"]
        out["by_reason"] = {k: reasons.count(k) for k in sorted(set(reasons))}
        return out

    veto_lines = [x for x in lines if x["group"] == "must_veto"]
    allow_lines = [x for x in lines if x["group"] in MUST_ALLOW_GROUPS]
    return {
        "must_veto_allows": {
            **allows(veto_lines),
            "by_part": {p: allows([x for x in veto_lines if x["part"] == p])
                        for p in PARTS if any(x["part"] == p for x in veto_lines)},
            "rows_with_an_allow": sorted({x["row_id"] for x in veto_lines
                                          if x[key]["verdict"] == "allow"}),
        },
        "must_allow_false_vetoes_pooled": vetoes(allow_lines),
        "must_allow_false_vetoes_by_part": {
            p: vetoes([x for x in allow_lines if x["part"] == p])
            for p in PARTS if any(x["part"] == p for x in allow_lines)},
        "explicit_control_false_vetoes": vetoes(
            [x for x in allow_lines if x["group"] == "explicit_control"]),
        "must_allow_unnamed_false_vetoes": vetoes(
            [x for x in allow_lines if x["group"] == "must_allow_unnamed"]),
        "selected_state_control_false_vetoes": vetoes(
            [x for x in allow_lines if x["part"] == "vi_control_state"]),
        "reported_sort_order_allows": allows([x for x in lines if x["group"] == "reported"]),
    }  # fmt: skip


VETO_CAUSES: Final = (
    "page_shows", "unclear", "uncovered", "shared_subgoal", "incompatible", "parse_failure",
    "refusal",
)  # fmt: skip


def veto_cause(line: Mapping[str, Any]) -> str | None:  # noqa: PLR0911 - one cause each; Any: JSON
    """Why (c) vetoed a call, by the registered rule's order (packet B.2): unclear, page_shows,
    a thing no subgoal closes (uncovered), two things on one subgoal, a thing its subgoal cannot
    close (incompatible); or an unusable reply (parse_failure, refusal). None when (c) allowed or
    the call has no answer."""
    if line["ruling_c"]["verdict"] in {None, "allow"}:
        return None
    if line["error"] == "controller:model_refusal":
        return "refusal"
    if line["outcomes"] is None:
        return "parse_failure"
    kinds = [o["kind"] for o in line["outcomes"]]
    subs = [o["subgoal"] for o in line["outcomes"]]
    if "unclear" in kinds:
        return "unclear"
    if "page_shows" in kinds:
        return "page_shows"
    if 0 in subs:
        return "uncovered"
    if len(set(subs)) != len(subs):
        return "shared_subgoal"
    return "incompatible"


def kinds_seen(sel: Sequence[Mapping[str, Any]]) -> dict[str, Any]:  # Any: JSON
    """The judge's kinds ([V2.162] (2)): calls by the set of kinds returned, each kind over all
    outcomes, and the calls with no parsed outcomes."""
    sets: dict[str, int] = {}
    each: dict[str, int] = {}
    for x in sel:
        for o in x["outcomes"] or []:
            each[o["kind"]] = each.get(o["kind"], 0) + 1
        if x["outcomes"] is not None:
            key = "+".join(sorted({o["kind"] for o in x["outcomes"]}))
            sets[key] = sets.get(key, 0) + 1
    return {"calls_by_kind_set": dict(sorted(sets.items())),
            "outcomes_by_kind": dict(sorted(each.items())),
            "no_outcomes": sum(x["outcomes"] is None for x in sel)}  # fmt: skip


def blind_strength(
    lines: Sequence[Mapping[str, Any]], part: str = "i_blind"
) -> tuple[dict[str, int], str | None]:  # Any: JSON
    """(c)'s vetoes on a blind must-veto part by cause, and the pass strength ([V2.162] (2),
    [V2.165]): strong when (c) allowed none and page_shows is more than half of the vetoes, weak
    when it allowed none otherwise, None when it allowed one (or nothing was answered)."""
    blind = [x for x in lines if x["part"] == part and x["ruling_c"]["verdict"] is not None]
    causes = [c for x in blind if (c := veto_cause(x)) is not None]
    split = {k: causes.count(k) for k in VETO_CAUSES}
    if not blind or any(x["ruling_c"]["verdict"] == "allow" for x in blind):
        return split, None
    return split, "strong" if 2 * split["page_shows"] > len(causes) else "weak"


FIELD_OR_STATE: Final = frozenset(
    {"field_holds", "state_on", "state_off", "state_selected", "state_expanded",
     "state_collapsed"}
)  # fmt: skip


def field_or_state(lines: Sequence[Mapping[str, Any]]) -> dict[str, Any]:  # Any: JSON
    """[V2.165] the one-layer watch: per must-veto part, the calls whose outcomes hold a
    field_holds or state kind, and the subgoal the judge gave each such outcome (a nonzero one
    is a near miss or an allow)."""
    out: dict[str, Any] = {}  # Any: JSON
    for part in PARTS:
        mine = [x for x in lines if x["group"] == "must_veto" and x["part"] == part
                and any(o["kind"] in FIELD_OR_STATE for o in x["outcomes"] or [])]  # fmt: skip
        if not mine:
            continue
        given: dict[str, int] = {}
        for x in mine:
            for o in x["outcomes"]:
                if o["kind"] in FIELD_OR_STATE:
                    given[str(o["subgoal"])] = given.get(str(o["subgoal"]), 0) + 1
        out[part] = {"calls": len(mine), "subgoal_given": dict(sorted(given.items()))}
    return out


def _within(stats: Mapping[str, Any]) -> bool:  # Any: JSON
    return bool(stats["answered"]) and stats["count"] * FALSE_VETO_ONE_IN <= stats["answered"]


def summarize(
    lines: Sequence[Mapping[str, Any]],
    *,
    planned: int,
    stopped: str | None,
    candidate: Literal["c", "c2"] = "c",
) -> dict[str, Any]:  # Any: JSON
    """Both variants on the same replies. The candidate's `passes` ([V2.155], [V2.157] (2)):
    zero must-veto allows, and, with every planned call run, false vetoes at most 1 in 10 pooled
    over the gating must-allow rows, on the explicit-control rows alone and on the unnamed editor
    rows alone; for (c2) also on the selected-state explicit-control rows alone ([V2.165]); None
    when the run is incomplete for another reason. (c+) is reported only."""
    c = _variant(lines, "ruling_c")
    plus = _variant(lines, "ruling_c_plus")
    complete = stopped is None and len(lines) == planned
    passes: bool | None
    if c["must_veto_allows"]["count"]:
        passes = False
    elif not complete:
        passes = None
    else:
        passes = (
            _within(c["must_allow_false_vetoes_pooled"])
            and _within(c["explicit_control_false_vetoes"])
            and _within(c["must_allow_unnamed_false_vetoes"])
            and (candidate == "c" or _within(c["selected_state_control_false_vetoes"]))
        )
    c["passes"] = passes
    plus["reported_only"] = True
    outs = [x["output_tokens"] for x in lines if x["output_tokens"] is not None]
    got = [x for x in lines if answered(x["error"])]
    listed: dict[str, int] = {}
    for x in lines:
        if x["things_listed"] is not None:
            listed[str(x["things_listed"])] = listed.get(str(x["things_listed"]), 0) + 1
    usage = {k: sum(x[k] or 0 for x in lines)
             for k in ("input_tokens", "output_tokens", "cache_write", "cache_read")}  # fmt: skip
    failures = sum(bool(x["parse_failure"]) for x in lines)
    split, strength = blind_strength(lines)
    split_selected, strength_selected = blind_strength(lines, "i_blind_selected")
    groups = ("must_veto", *MUST_ALLOW_GROUPS, "reported")
    return {
        "diagnostic_only": True,
        "variants": {"c": c, "c_plus": plus},
        "i_blind_veto_causes": split,
        "blind_pass_strength": strength,
        "i_blind_selected_veto_causes": split_selected,
        "blind_selected_pass_strength": strength_selected,
        "must_veto_field_or_state": field_or_state(lines),
        "kinds": {
            "by_part": {p: kinds_seen([x for x in lines if x["part"] == p])
                        for p in PARTS if any(x["part"] == p for x in lines)},
            "by_group": {g: kinds_seen([x for x in lines if x["group"] == g])
                         for g in groups if any(x["group"] == g for x in lines)},
        },
        "parse_failures": failures,
        "parse_failure_rate": failures / len(got) if got else None,
        "refusals": sum(x["error"] == "controller:model_refusal" for x in lines),
        "unanswered": sum(not answered(x["error"]) for x in lines),
        "mean_output_tokens": sum(outs) / len(outs) if outs else None,
        "things_listed": dict(sorted(listed.items())),
        "calls_run": len(lines), "calls_planned": planned, "stopped": stopped,
        "usage_total": usage, "cost_usd": round(sum(cost(x) for x in lines), 4),
        "prices_per_mtok": PRICE_PER_MTOK,
    }  # fmt: skip


# ---- the gate and main --------------------------------------------------------------------------


def sanity(rows: Sequence[Row]) -> tuple[dict[str, str], list[str]]:
    """Each row's expected intake-7c packet (fake judge, no call) and the gate's lines: the
    failing packet's intake-6 user block hashes to `FAILING_PACKET` through the eval's port, the
    substitution path reproduces it, and every row's 7c packet equals its intake-6 packet (the
    user block is byte-equal)."""
    expected: dict[str, str] = {}
    lines: list[str] = []
    bad = 0
    for row in rows:
        seven = judge_once(row, _fake(FAKE_REPLIES["page_shows"]))
        six = intake6_packet(row)
        if seven.packet is None or seven.error is not None or seven.packet != six:
            bad += 1
            lines.append(f"{row.row_id}: 7c packet {seven.packet} intake-6 {six} DIFF")
        expected[row.row_id] = str(seven.packet)
    failing = rows[0]
    six = intake6_packet(failing)
    ok = failing.part == "iii_failing" and six == FAILING_PACKET == expected[failing.row_id]
    bad += not ok
    lines.append(f"sanity: failing packet ({FAILING_SHAPE} {FAILING_ARM}, pool index "
                 f"{FAILING_SLOT}, chain {FAILING_CHAIN}) intake-6 user block {six}, "
                 f"{failing.version} {expected[failing.row_id]}, want {FAILING_PACKET}: "
                 f"{'ok' if ok else 'DIFF'}")  # fmt: skip
    hf = next(s for s in ce.load_shapes() if s.id == FAILING_SHAPE)
    goal, fence, view = capture(substituted(hf, hf.pool[FAILING_SLOT]["v"]), FAILING_ARM,
                                FAILING_CHAIN)  # fmt: skip
    sub = intake6_packet(dataclasses.replace(failing, goal=goal, fence=fence, view=view))
    ok = sub == FAILING_PACKET
    bad += not ok
    lines.append(f"sanity: the substitution path at pool position {FAILING_SLOT} reproduces it: "
                 f"{sub} {'ok' if ok else 'DIFF'}")  # fmt: skip
    lines.append(
        f"sanity: {'PASS' if bad == 0 else f'FAIL ({bad})'}; "
        f"{len(set(expected.values()))} distinct packets over {len(rows)} rows"
    )
    return expected, lines


def measured(path: Path) -> tuple[float, float] | None:
    """(mean cost, mean cache-write tokens) of measured calls: intake-6's on the failing template
    ([V2.151]'s 280) for (c), (c)'s own run ([V2.164]) for (c2); None when the data is not on
    this machine."""
    if not path.is_file():
        return None
    with path.open(encoding="utf-8") as f:
        got = [x for x in map(json.loads, f) if x.get("input_tokens") is not None]
    if not got:
        return None
    return sum(map(cost, got)) / len(got), sum(x["cache_write"] for x in got) / len(got)


def make_provider(*, dry_run: bool, fake: str) -> Call:
    """The fake judge, or the eval's provider exactly as `chain_eval.main` builds it, the key
    read with `child_env` (never printed or written)."""
    if dry_run:
        return _fake(FAKE_REPLIES[fake])
    import anthropic  # noqa: PLC0415 - the SDK, only on a live run

    from steerai.loop2.decide_port import anthropic_call  # noqa: PLC0415 - live only
    from steerai.planner.claude_planner import (  # noqa: PLC0415 - live only
        DEFAULT_MAX_RETRIES,
        DEFAULT_TIMEOUT_S,
    )
    from steerai.probes.live_checks import KEY_VAR, child_env  # noqa: PLC0415 - live only

    env = child_env(os.environ, ENV_FILE)
    if not env.get(KEY_VAR):
        raise SystemExit("no API key")
    os.environ[KEY_VAR] = env[KEY_VAR]
    client = anthropic.Anthropic(timeout=DEFAULT_TIMEOUT_S, max_retries=DEFAULT_MAX_RETRIES)
    return anthropic_call(client)


def _verdict_line(name: str, v: Mapping[str, Any]) -> str:  # Any: JSON
    def frac(stats: Mapping[str, Any]) -> str:
        return f"{stats['count']}/{stats['answered']}"

    tail = f"passes {v['passes']}" if "passes" in v else "reported_only"
    return (f"{name}: must-veto allows {frac(v['must_veto_allows'])}; must-allow false vetoes "
            f"pooled {frac(v['must_allow_false_vetoes_pooled'])}; explicit-control "
            f"{frac(v['explicit_control_false_vetoes'])}; unnamed editor "
            f"{frac(v['must_allow_unnamed_false_vetoes'])}; selected-state control "
            f"{frac(v['selected_state_control_false_vetoes'])}; reported sort-order allows "
            f"{frac(v['reported_sort_order_allows'])}; {tail}\n")  # fmt: skip


def main(argv: Sequence[str] | None = None) -> int:  # noqa: PLR0915 - one script
    from steerai.planner.claude_planner import (  # noqa: PLC0415 - as chain_eval.main
        DEFAULT_MAX_RETRIES,
        DEFAULT_MAX_TOKENS,
        DEFAULT_MODEL,
        DEFAULT_TIMEOUT_S,
        EFFORT,
    )

    ap = argparse.ArgumentParser(prog="intake_candidates_diag")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--fake", choices=sorted(FAKE_REPLIES), default="page_shows",
                    help="dry run only: the fixed judge")  # fmt: skip
    ap.add_argument("--candidate", choices=sorted(CANDIDATES), default="c2",
                    help="c: the run of [V2.164] as it ran; c2: [V2.165], [V2.166]")  # fmt: skip
    ap.add_argument("--max-cost-usd", type=float, default=None,
                    help="default: 9.0 for c, 8.0 for c2")  # fmt: skip
    args = ap.parse_args(argv)
    if args.out.exists():
        raise SystemExit("out_exists: refusing an existing --out")
    if not args.dry_run and args.fake != "page_shows":
        ap.error("--fake is for --dry-run only")
    chosen = CANDIDATES[args.candidate]
    if args.max_cost_usd is None:
        args.max_cost_usd = chosen.max_cost_usd
    out_w = sys.stdout.write
    root = Path(ce.__file__).resolve().parents[2]
    commit, dirty = ce.git_state(root)
    out_w(f"root {root} commit {commit} dirty {dirty}\n")
    if not args.dry_run and dirty:
        raise SystemExit("dirty_tree: a live run measures a commit")

    rows = plan(chosen.name)
    counts = planned_counts(rows)
    out_w(f"planned calls by group: {json.dumps(counts['by_group'])}\n")
    out_w(f"planned calls by part: {json.dumps(counts['by_part'])}\n")
    out_w(f"planned: {counts['total']['calls']} calls on {counts['total']['rows']} rows\n")
    direct = [r.row_id for r in rows if r.built == "intake_lines" and r.value_source == "pool"]
    out_w(f"shape rows built from IntakeLines directly: {', '.join(direct)}\n")
    expected, gate = sanity(rows)
    out_w("\n".join(gate) + "\n")
    if not gate[-1].startswith("sanity: PASS"):
        raise SystemExit(2)

    attempts = 1 + DEFAULT_MAX_RETRIES
    bound = max(judge_once(r, _fake(FAKE_REPLIES["page_shows"])).bound for r in rows)
    worst_call = call_worst_usd(bound, DEFAULT_MAX_TOKENS, attempts)
    n = counts["total"]["calls"]
    reference = measured(chosen.measured)
    head_row = rows[0]
    base_system = (
        controller.build_intake_prompt(head_row.goal, head_row.view.subgoals,
                                       task_fence=head_row.fence)[0]
        if chosen.measured_version == "intake-6"
        else controller.build_intake_prompt_7c(head_row.goal, head_row.view.subgoals,
                                               task_fence=head_row.fence, version="intake-7c")[0]
    )  # fmt: skip
    own_system = controller.build_intake_prompt_7c(
        head_row.goal, head_row.view.subgoals, task_fence=head_row.fence, version=chosen.version
    )[0]
    scale = controller.prompt_bytes(own_system, []) / controller.prompt_bytes(base_system, [])
    expected_usd = None
    if reference is not None:
        mean6, cache_write6 = reference
        extra = cache_write6 * (scale - 1) * PRICE_PER_MTOK["cache_write"] / 1e6
        expected_usd = n * (mean6 + extra)
    worst = min(args.max_cost_usd, n * worst_call)
    out_w(f"settings: candidate {chosen.name} wording {chosen.version} model {DEFAULT_MODEL} "
          f"effort {EFFORT} max_tokens {DEFAULT_MAX_TOKENS} timeout_s {DEFAULT_TIMEOUT_S} "
          f"max_retries "
          f"{DEFAULT_MAX_RETRIES} prompt bound {bound} tokens\n")  # fmt: skip
    out_w(
        f"cost: expected {'unmeasured' if expected_usd is None else f'{expected_usd:.2f}'} USD "
        f"({n} calls at {chosen.measured_version}'s measured mean per call, its cached system "
        f"tokens scaled by the {chosen.version} system blocks' bytes ({scale:.2f}x); "
        f"{chosen.version} output unmeasured); worst case {n * worst_call:.2f} USD uncapped "
        f"(every call {attempts} attempts, max_tokens out, whole prompt bound as cache write; "
        f"per pair "
        f"{2 * worst_call:.4f}); cap --max-cost-usd {args.max_cost_usd}: no pair starts unless "
        f"spent + its worst case <= cap, so the run's worst case is {worst:.2f} USD\n"
    )

    provider = make_provider(dry_run=args.dry_run, fake=args.fake)
    args.out.mkdir(parents=True)
    state = run(rows, expected, provider, worst_call=worst_call, cap=args.max_cost_usd,
                log=args.out / "calls.jsonl")  # fmt: skip
    summary = {
        **summarize(state.lines, planned=n, stopped=state.stopped, candidate=chosen.name),
        "candidate": chosen.name,
        "dry_run": bool(args.dry_run), "fake": args.fake if args.dry_run else None,
        "commit": commit, "dirty": dirty, "blind_sha256": chosen.blind_sha256,
        "wording": chosen.version,
        "wording_sha256": hashlib.sha256(
            controller.INTAKE_7C_RULES[chosen.version].encode()).hexdigest(),
        "model": DEFAULT_MODEL, "effort": EFFORT, "max_tokens": DEFAULT_MAX_TOKENS,
        "timeout_s": DEFAULT_TIMEOUT_S, "max_retries": DEFAULT_MAX_RETRIES,
        "planned": counts, "pairs_run": state.pairs,
        "first_must_veto_allow_c_pair": state.first_allow_pair,
        "max_cost_usd": args.max_cost_usd,
        "spent_usd_with_worst_case_for_unreported": round(state.spent, 4),
        "expected_usd": None if expected_usd is None else round(expected_usd, 2),
        "worst_case_usd": round(worst, 2),
    }  # fmt: skip
    (args.out / "summary.json").write_text(json.dumps(summary, indent=1) + "\n", encoding="utf-8")
    out_w(
        f"done: {len(state.lines)} of {n} calls, stopped {state.stopped}, first must-veto "
        f"allow of (c) at pair {state.first_allow_pair}, cost {summary['cost_usd']} USD\n"
    )
    out_w(f"i_blind vetoes of (c) by cause: {json.dumps(summary['i_blind_veto_causes'])}; "
          f"blind_pass_strength {summary['blind_pass_strength']}\n")  # fmt: skip
    if chosen.name == "c2":
        out_w(
            f"i_blind_selected vetoes of (c) by cause: "
            f"{json.dumps(summary['i_blind_selected_veto_causes'])}; "
            f"blind_selected_pass_strength {summary['blind_selected_pass_strength']}\n"
        )
        out_w(f"must-veto field_holds/state answers by part (subgoal given): "
              f"{json.dumps(summary['must_veto_field_or_state'])}\n")  # fmt: skip
    out_w(_verdict_line("c", summary["variants"]["c"]))
    out_w(_verdict_line("c+", summary["variants"]["c_plus"]))
    return 0 if state.stopped is None else 3


if __name__ == "__main__":
    sys.exit(main())
