"""The reads after a held declared send and its one verdict (4c.4d3; [V2.186], [V2.188], the
#561 re-review), in the ruled order: the full-hold watch (the caller's), then ONE raw value
read of the sent field through its own element on the hold's final read, then the candidates
of that read (`send_verdict.pattern_targets`), then exactly one pattern read per candidate
(none when there is none), then the switch read again, then `send_verdict` once.

A kill or a port error raises out of here with no verdict (the caller closes the record by its
close token and the task ends with the kill's or the port's own ending); a `ValueError` of the
verdict (a malformed hold, a low guard) is a wiring fault the caller counts. Nothing here
decides anything: the rules are `send_verdict`'s.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from steerai.loop2.claims import CommitRecord, RuntimeId, Sent
from steerai.loop2.loop import (
    PatternRead,
    PortInterrupted,
    RawValueRead,
    ReadPatternFactsPort,
    ReadRawValuePort,
)
from steerai.loop2.send_verdict import (
    MIN_GUARD_MS,
    RAW_UNREAD,
    SendVerdict,
    pattern_targets,
    raw_on,
    send_verdict,
)
from steerai.loop2.task import GoalSpan
from steerai.world.effects import Observed
from steerai.world.watch import HeldWatch


@dataclass(frozen=True)
class JudgedSend:
    """The verdict and the raw value read it was given (what the field held after the hold,
    counted on the outcome as text left in the field, never the text), unread when it was made
    on another identity ([V2.196] (3), `send_verdict.raw_on`)."""

    verdict: SendVerdict
    raw: RawValueRead


UNREAD = RAW_UNREAD
"""The raw value read not made: the sent field is not listed on the final read, or is secure."""


def judge_send(  # noqa: PLR0913 - the record and the hold, then the facts and the two ports
    record: CommitRecord,
    held: HeldWatch,
    *,
    sent: Sent | None,
    span: GoalSpan,
    acted: RuntimeId | None,
    scope_document: RuntimeId | None,
    read_raw_value: ReadRawValuePort,
    read_pattern_facts: ReadPatternFactsPort,
    interrupted: Callable[[], str | None],
) -> JudgedSend:
    """The verdict on one dispatched declared send, from its full hold. `acted` and
    `scope_document` are the values the watch's observer was given (`loop.observer_scope`);
    `sent` is the send's pending-text record (its `empty_digest` recorded at type time; None:
    none, so no read is made and the verdict ends `param_not_sent`). The switch is read once
    after the reads: a kill raises `PortInterrupted` before any verdict."""
    final = held.reads[held.final].seen
    raw = UNREAD
    patterns: dict[RuntimeId, PatternRead | None] = {}
    if sent is not None:
        raw = _raw(final, sent.field, read_raw_value)
        targets = pattern_targets(
            record.before, final, sent=sent, span=span, scope_document=scope_document
        )
        for target in targets:
            patterns[target.runtime_id] = read_pattern_facts(target)
    token = interrupted()
    if token is not None:
        raise PortInterrupted(token)
    verdict = send_verdict(
        record,
        held,
        sent=sent,
        span=span,
        scope_document=scope_document,
        patterns=patterns,
        raw=raw,
        guard_ms=MIN_GUARD_MS,
        acted=acted,
    )
    return JudgedSend(verdict, raw if sent is None else raw_on(raw, final.snapshot, sent.field))


def _raw(final: Observed, field: RuntimeId, read: ReadRawValuePort) -> RawValueRead:
    """[V2.172] (2), SV-33: the one value read of the sent field, through its own element as
    the final read lists it (the port re-checks its role and name); not listed, listed twice or
    secure: unread, with no call."""
    found = [e for e in final.snapshot.elements if e.runtime_id == field]
    if len(found) != 1:
        return UNREAD
    (element,) = found
    if element.secure or element.id in final.snapshot.unread_secure:
        return UNREAD
    return read(element)
