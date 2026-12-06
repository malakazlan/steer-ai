"""The decide port's prompt inputs (adapter slice 4b; packet 2.9; §7.7; §8.6).

`controller_inputs` turns the runner's `TurnView` into what `controller.decide` takes:
- the listing through `v2_listing`, numbered by task handle ([V2.38] RT-17), and the window
  title: both inside the per-call screen fence;
- the request and the subgoal definitions, checked against the task fence; the definitions sit
  inside its subgoals block;
- the action log as the runner wrote it ([V2.46]): action entries and history events, closed
  tokens and task handles only.
`make_decide` is `Ports.decide`: the inputs through `controller.decide`, its provider calls on the
decide worker (`DecideCalls`).
"""

from __future__ import annotations

import dataclasses
import math
import re
import secrets
import time
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, get_args

from pydantic import ValidationError

from steerai import goal_match
from steerai.errors import ErrorCode, SteerError
from steerai.goal_match import Verdict
from steerai.loop2 import controller
from steerai.loop2.consent import GoalFailure, GoalRow, goal_prompt
from steerai.loop2.controller import (
    AUDIT_PROMPT_VERSION_BY_STEP,
    TOKENS_PER_BYTE,
    AskModel,
    ControllerError,
    DecideRecord,
    FocusState,
    ListingRow,
    SufficiencyDoc,
    build_audit_prompt,
    decide,
    focus_state,
    parse_audit,
    prompt_tokens,
    v2_listing,
)
from steerai.loop2.decide_port import MODEL_REFUSAL, Call, DecideCalls, anthropic_call
from steerai.loop2.history import HistoryRecord
from steerai.loop2.listing import LISTING_CAP, Listing, select_listing, words_of
from steerai.loop2.loop import (
    Audited,
    AuditView,
    Decided,
    GoalChecked,
    GoalCheckPort,
    IntakeView,
    TokenUsage,
    TurnView,
    calls_made,
)
from steerai.loop2.task import Status, Step, Subgoal, known_params
from steerai.world.effects import Observed

CALIBRATION_MARGIN: Final = 1.1
"""[V2.61]: a turn whose true input tokens beat the bound tightens the task's tokens per byte to
the turn's own ratio times this margin (the margin of `TOKENS_PER_BYTE` over the measured worst)."""


@dataclass(frozen=True)
class ControllerInputs:
    """One turn's inputs to `controller.decide`, before the fences are applied."""

    task_goal: str
    subgoal_lines: tuple[str, ...]
    action_log: tuple[HistoryRecord, ...]
    issued: frozenset[int]
    subgoal_status: tuple[tuple[str, Status], ...]
    window_title: str
    listing_rows: tuple[ListingRow, ...]
    listed_ids: frozenset[int]
    first_turn: bool
    known_subgoals: Mapping[str, frozenset[str]] | None
    unstable: bool
    growing: bool
    young: bool
    focus: FocusState | None
    """[V2.52] (b): the header line's focus state; None when a listing row carries it."""
    listing: Listing | None
    """[V2.54]: the rows selected under the cap, with the turn's counts."""
    listing_note: str | None
    """[V2.54]: the header line saying what was cut; None when nothing was."""
    changes_note: str | None
    """[V2.56]: the header line when this turn has no comparison or its states were unread."""


CHANGES_NOTE = {
    "no_comparison": "changes: no comparison this turn",
    "states_unread": "changes: states unread",
}
"""[V2.56]: the header line for a turn without a full comparison."""


def controller_inputs(view: TurnView, *, goal: str, cap: int = LISTING_CAP) -> ControllerInputs:
    observed = view.observed
    snapshot = observed.snapshot
    open_params = (
        span.text for s in view.subgoals if s.id not in view.proven for span in s.params.values()
    )
    keep = view.keep | view.new | view.changed  # [V2.56]: both feed always-keep
    listing = select_listing(
        snapshot, cap=cap, focus=observed.focus, keep=keep, goal_words=words_of(open_params)
    )
    rows = v2_listing(
        snapshot,
        handles=view.handles,
        focus=observed.focus,
        listing=listing,
        new=view.new,
        changed=view.changed,
    )
    return ControllerInputs(
        task_goal=goal,
        subgoal_lines=tuple(_subgoal_line(s) for s in view.subgoals),
        action_log=view.log,
        issued=view.issued,
        subgoal_status=tuple(
            (s.id, "done" if s.id in view.proven else s.status) for s in view.subgoals
        ),
        window_title=snapshot.title,
        listing_rows=tuple(rows),
        listed_ids=frozenset(r.handle for r in rows if r.handle is not None),
        first_turn=view.first_turn,
        known_subgoals=None if view.first_turn else known_params(view.subgoals),
        unstable=not snapshot.stable,
        growing=observed.growing,
        young=observed.young,
        focus=focus_state(snapshot, observed.focus),
        listing=listing,
        listing_note=listing.note(),
        changes_note=CHANGES_NOTE.get(view.changes),
    )


def _subgoal_line(subgoal: Subgoal) -> str:
    """`<id> closes=<kind> commit=<commit>: <desc>; <param>="<words>"`: the id and tokens are
    closed; the description (model text) and the params (the request's own words) are data,
    which `build_prompt` keeps inside the task fence."""
    head = f"{subgoal.id} closes={subgoal.closes} commit={subgoal.commit}: {subgoal.desc}"
    params = "; ".join(f'{name}="{span.text}"' for name, span in sorted(subgoal.params.items()))
    return f"{head}; {params}" if params else head


def make_decide(
    calls: DecideCalls,
    *,
    goal: str,
    task_fence: str,
    on_rejected: Callable[[dict[str, Any]], None] | None = None,
    step: Step = 3,
) -> Callable[[TurnView], Decided]:
    """`Ports.decide` for one task: each turn's inputs through `controller.decide`, with the
    turn's summed usage. `task_fence` is fixed for the task, so the stable blocks stay
    byte-identical across calls; the screen fence is fresh per call (the controller's).
    [V2.61]: the guard may spend one exact count a turn (`DecideCalls.count`); each turn's true
    input tokens are held against the bound of the bytes it sent, and a bound that was low is
    flagged and tightens the ratio for the rest of the task (`calibrated`).
    Packet 4c.4 A4: `step` is the task's; it picks the wording, the validation and the version."""
    per_byte = TOKENS_PER_BYTE
    turns = 0

    def port(view: TurnView) -> Decided:
        nonlocal per_byte, turns
        turns += 1
        inputs = controller_inputs(view, goal=goal)
        fitted: list[tuple[frozenset[int], int]] = []
        sent: list[int] = []
        spent = False

        def exact(system: list[str], user: list[str]) -> int | None:
            nonlocal spent
            spent = True
            return calls.count(system, user)

        try:
            (decision, record), usage = calls.turn(
                lambda ask: decide(
                    ask,
                    task_goal=inputs.task_goal,
                    subgoal_lines=inputs.subgoal_lines,
                    action_log=inputs.action_log,
                    subgoal_status=inputs.subgoal_status,
                    window_title=inputs.window_title,
                    listing_rows=inputs.listing_rows,
                    listed_ids=inputs.listed_ids,
                    first_turn=inputs.first_turn,
                    task_fence=task_fence,
                    known_subgoals=inputs.known_subgoals,
                    unstable=inputs.unstable,
                    growing=inputs.growing,
                    young=inputs.young,
                    issued=inputs.issued,
                    focus=inputs.focus,
                    listing_note=inputs.listing_note,
                    changes_note=inputs.changes_note,
                    on_fit=lambda shown, cut: fitted.append((shown, cut)),
                    listing_note_after=None if inputs.listing is None else inputs.listing.note,
                    keep_cap=LISTING_CAP if inputs.listing is None else inputs.listing.cap,
                    tokens_per_byte=per_byte,
                    count_exact=exact,
                    on_sent=sent.append,
                    on_rejected=on_rejected,
                    turn=turns,
                    max_calls=view.calls_left,
                    step=step,
                )
            )
        except ControllerError as failed:
            per_byte, failed.estimate_low = calibrated(per_byte, sent, failed.usage)
            failed.exact_counted = spent
            raise
        per_byte, low = calibrated(per_byte, sent, usage)
        listed, cut = fitted[-1] if fitted else (inputs.listed_ids, 0)
        tokens = None if usage is None else usage.input_tokens
        first = sent[0] if sent else None
        listing = (
            None if inputs.listing is None else inputs.listing.turn(listed, cut, tokens, first)
        )
        return Decided(
            decision,
            usage,
            listing,
            exact_counted=spent,
            estimate_low=low,
            calls=record.calls,
            rejections=record.rejections,
        )

    return port


def make_audit(
    calls: DecideCalls, *, goal: str, task_fence: str, step: Step = 3
) -> Callable[[AuditView], Audited]:
    """`Ports.audit` ([V2.64] One): the request, the proof tokens and the final listing through
    `build_audit_prompt`, one call on the decide worker (kill-aware, its usage summed). A failed
    or unparsed call raises (`ControllerError` carries its usage): the runner vetoes.
    Packet 4c.4 A4: `step` picks the rules and the record's version."""

    def port(view: AuditView) -> Audited:
        observed = masked(view.observed, view.typed)
        snapshot = observed.snapshot
        listing = select_listing(  # #404 principal 2: decide's cap and keep set
            snapshot, cap=LISTING_CAP, focus=observed.focus, keep=view.keep, goal_words=view.words
        )
        rows = v2_listing(snapshot, handles=view.handles, focus=observed.focus, listing=listing)
        system, user = build_audit_prompt(
            goal, view.proofs, snapshot.title or "", rows,
            task_fence=task_fence, screen_fence=secrets.token_hex(16), step=step,
        )  # fmt: skip
        _within_bound(calls, system, user)  # over it: refused before any call
        try:
            doc, usage = calls.turn(lambda ask: parse_audit(ask(system, user)))
        except ControllerError as failed:
            failed.record = DecideRecord(AUDIT_PROMPT_VERSION_BY_STEP[step], 1, False, True)
            raise
        return Audited(doc.sufficient, doc.reason, usage)

    return port


def _within_bound(calls: DecideCalls, system: list[str], user: list[str]) -> None:
    """#404 principal 2: the audit's prompt under decide's byte bound, with one exact count near
    the ceiling ([V2.61]); over it, or a count that failed, `prompt_too_large` with no record."""
    ceiling = controller.PROMPT_TOKEN_CEILING
    bound = prompt_tokens(system, user)
    if bound <= ceiling:
        return
    exact = calls.count(system, user) if bound <= ceiling * controller.EXACT_BAND else None
    if exact is None or exact > ceiling:
        raise ControllerError("prompt_too_large")


def calibrated(
    per_byte: float, sent: Sequence[int], usage: TokenUsage | None
) -> tuple[float, bool]:
    """[V2.61]: the tokens per byte for the next turn, and whether this turn's bound was low.
    The truth is every input category the provider reported over the turn's calls; the bound is
    each call's bytes at `per_byte`. Unknown usage, or no call, leaves the ratio as it was."""
    if usage is None or not sent:
        return per_byte, False
    truth = usage.input_tokens + usage.cache_write_5m + usage.cache_write_1h + usage.cache_read
    if truth <= sum(math.ceil(size * per_byte) for size in sent):
        return per_byte, False
    return max(per_byte, truth / sum(sent) * CALIBRATION_MARGIN), True


TYPED_TEXT: Final = "[typed_text]"
"""Packet rev 5 item 5: what a free text Steer typed reads as in the audit's view."""


def masked(observed: Observed, texts: Sequence[str]) -> Observed:
    """Packet rev 5 item 5, #452 review: every free text Steer typed in this task, replaced in
    each element's name and in the window title by `TYPED_TEXT`. Both sides are folded the same
    way (NFKC, whitespace collapsed, full casefold) and only whole words match, so "Straße"
    matches "STRASSE" and a typed "a" never garbles "Search". A name with a match is shown
    folded; a name with none is left exactly as it was. A part echo is not caught; the chain eval
    measures how often one escapes."""
    folded = sorted({_fold(t) for t in texts if t.strip()}, key=len, reverse=True)
    if not folded:
        return observed
    words = "|".join(re.escape(t) for t in folded)
    pattern = re.compile(rf"(?<!\w)(?:{words})(?!\w)")

    def mask(text: str) -> str:
        line = _fold(text)
        return pattern.sub(TYPED_TEXT, line) if pattern.search(line) else text

    snapshot = observed.snapshot
    elements = type(snapshot.elements)(
        dataclasses.replace(e, name=mask(e.name)) for e in snapshot.elements
    )
    title = None if snapshot.title is None else mask(snapshot.title)
    return dataclasses.replace(
        observed, snapshot=dataclasses.replace(snapshot, elements=elements, title=title)
    )


def _fold(text: str) -> str:
    """NFKC, whitespace collapsed, full casefold, NFKC again (casefold can denormalise)."""
    collapsed = " ".join(unicodedata.normalize("NFKC", text).split())
    return unicodedata.normalize("NFKC", collapsed.casefold())


def make_intake(
    calls: DecideCalls, *, goal: str, task_fence: str
) -> Callable[[IntakeView], Audited]:
    """`Ports.intake` ([V2.68] One): the request and the declared subgoals through
    `build_intake_prompt`, one call on the decide worker (kill-aware, its usage summed), the
    audit's strict parser. A prompt over the bound is refused with no call (`prompt_too_large`,
    no record); a failed or unparsed call raises with its record."""

    def port(view: IntakeView) -> Audited:
        system, user = controller.build_intake_prompt(goal, view.subgoals, task_fence=task_fence)
        _within_bound(calls, system, user)

        def judge(ask: AskModel) -> SufficiencyDoc:
            try:
                raw = ask(system, user)
            except SteerError as exc:  # #457 principal 3: a provider refusal is an unusable
                if exc.message != MODEL_REFUSAL:  # reply (blocked/intake_failed), not a port
                    raise  # error, which takes decide's path
                raise ControllerError("model_refusal") from None
            return parse_audit(raw)

        try:
            doc, usage = calls.turn(judge)
        except ControllerError as failed:
            failed.record = DecideRecord(controller.INTAKE_PROMPT_VERSION, 1, False, True)
            raise
        return Audited(doc.sufficient, doc.reason, usage)

    return port


def make_intake_7c(  # noqa: PLR0913 - make_intake's keywords and the candidate's
    calls: DecideCalls,
    *,
    goal: str,
    task_fence: str,
    unnamed_never: bool = False,
    on_doc: Callable[[controller.IntakeClassDoc], None] | None = None,
    version: controller.Intake7cVersion = "intake-7c",
) -> Callable[[IntakeView], Audited]:
    """[V2.152] candidate (c), for measurement only: `make_intake`'s port with intake-7c's
    blocks and parser; code decides (`intake_ruling`, variant (c+) with `unnamed_never`). The
    parsed doc goes to `on_doc` when given, so one call can be scored under both variants. An
    unusable reply raises with a record of `version` (intake-7c, or intake-7c2 for candidate
    (c2), [V2.165]), as `make_intake`'s does."""

    def port(view: IntakeView) -> Audited:
        system, user = controller.build_intake_prompt_7c(
            goal, view.subgoals, task_fence=task_fence, version=version
        )
        _within_bound(calls, system, user)

        def judge(ask: AskModel) -> controller.IntakeClassDoc:
            try:
                raw = ask(system, user)
            except SteerError as exc:
                if exc.message != MODEL_REFUSAL:
                    raise
                raise ControllerError("model_refusal") from None
            return controller.parse_intake_class(raw, len(view.subgoals))

        try:
            doc, usage = calls.turn(judge)
        except ControllerError as failed:
            failed.record = DecideRecord(version, 1, False, True)
            raise
        if on_doc is not None:
            on_doc(doc)
        sufficient, reason = controller.intake_ruling(
            doc, view.subgoals, unnamed_never=unnamed_never
        )
        return Audited(sufficient, reason, usage)

    return port


GOAL_MODEL: Final = goal_match.DEFAULT_MODEL
"""[V2.96]: the goal check runs on the step 3 model, claude-opus-5."""
GOAL_EFFORT: Final = "low"
GOAL_MAX_TOKENS: Final = 2048
"""[V2.110] (2): v1's goal matcher's effort and output cap (`goal_match._MAX_TOKENS`)."""
GOAL_TIMEOUT_S: Final = 30.0
GOAL_MAX_RETRIES: Final = 1
"""[V2.113] (d): v1's goal matcher client timeout and retries (`ClaudeGoalMatcher`'s defaults;
pinned equal by a test): a slow check becomes `goal_unknown` and the ask still happens."""
GOAL_FAILURES: Final[frozenset[GoalFailure]] = frozenset(get_args(GoalFailure))
"""The closed failure tokens of a goal check; each comes with the verdict `unknown`."""
GOAL_WORSE: Final[dict[Verdict, int]] = {"serves": 0, "unknown": 1, "unrelated": 2, "contrary": 3}
"""v1's order of verdicts, worst last (`goal_match._WORSE`; pinned equal by a test)."""
_GOAL_ROW: Final = 1
_MODEL_ID: Final = re.compile(r"[a-z0-9][a-z0-9.\-]{0,63}")


def goal_check_call(client: Any, *, model: str = GOAL_MODEL) -> Call:  # Any: the SDK's client
    """[V2.110] (2), (3): the goal check's provider call: `anthropic_call` at effort low and
    2048 output tokens, with the output format v1's `messages.parse(output_format=VerdictsDoc)`
    sends (the SDK's own transform of the model's JSON schema). The prompt is unchanged; the
    reply's text is the JSON, read by `parse_goal`."""
    import anthropic  # noqa: PLC0415 - the SDK, only when a real call is built

    schema = anthropic.transform_schema(goal_match.VerdictsDoc)
    return anthropic_call(
        client,
        model=model,
        effort=GOAL_EFFORT,
        max_tokens=GOAL_MAX_TOKENS,
        output_format={"type": "json_schema", "schema": schema},
    )


def parse_goal(text: str) -> tuple[Verdict, GoalFailure | None]:
    """The verdict for row n=1 and a failure token: other rows are not read; n=1 answered twice
    keeps its worst verdict (v1's GM-06). Strict ([V2.114] GC-05): n must be the integer 1,
    never `"1"`, `1.0` or `true`. A reply that is not v1's `VerdictsDoc` is `unknown`
    `malformed_output`, and one with no n=1 is `unknown` `no_verdict`. Never a match by default."""
    try:
        doc = goal_match.VerdictsDoc.model_validate_json(text, strict=True)
    except ValidationError:
        return "unknown", "malformed_output"
    found = [item.verdict for item in doc.verdicts if item.n == _GOAL_ROW]
    if not found:
        return "unknown", "no_verdict"
    return max(found, key=GOAL_WORSE.__getitem__), None


def make_goal_check(
    calls: DecideCalls, *, goal: str, clock: Callable[[], float] = time.perf_counter
) -> GoalCheckPort:
    """`Step4Ports.goal_check` (packet v2-step4-remaining §2): exactly `consent.goal_prompt`
    for the request and the one row, with a random per-call fence tag, as one call on `calls`
    (the decide worker: kill- and generation-aware). A kill or a late reply raises
    `PortInterrupted`, never `unknown`. A model failure (timeout, provider error, refusal) is
    `unknown` with its token and no usage; any other error propagates."""

    def check(row: GoalRow) -> GoalChecked:
        system, user = goal_prompt(goal, row, tag=secrets.token_hex(4))
        started = clock()
        try:
            text, usage = calls.turn(lambda ask: ask([system], [user]))
        except SteerError as failed:
            failure = _goal_failure(failed)
            if failure is None:
                raise
            return GoalChecked(
                "unknown",
                None,
                calls=calls_made(failed),
                latency_ms=_ms(clock, started),
                failure=failure,
            )
        verdict, failure = parse_goal(text)
        return GoalChecked(verdict, usage, calls=1, latency_ms=_ms(clock, started), failure=failure)

    return check


def _goal_failure(failed: SteerError) -> GoalFailure | None:
    """A model failure's closed token; None for any other error (not the provider's answer).
    No count runs on this path, so a `CountFailed` cannot reach here."""
    if failed.code is ErrorCode.MODEL_TIMEOUT:
        return "timeout"
    if failed.code is ErrorCode.MODEL_ERROR:
        return "refusal" if failed.message == MODEL_REFUSAL else "model_error"
    return None


def _ms(clock: Callable[[], float], started: float) -> float:
    return max(0.0, (clock() - started) * 1000.0)


def goal_check_record(checked: GoalChecked, *, model: str) -> dict[str, str | float | None]:
    """v2-step4-claims §3.5: the goal check's trace record, tokens only: the verdict, the
    model, the latency and the failure. Never the request, a name or a text; a failure or a
    model that is not an id is written as `other` (the failure is closed by `GoalChecked`)."""
    return {
        "verdict": checked.verdict,
        "model": model if _MODEL_ID.fullmatch(model) else "other",
        "latency_ms": round(checked.latency_ms, 1),
        "failure": checked.failure,
    }
