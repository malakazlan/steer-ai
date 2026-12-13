"""The strict send verdict as pure functions (packet 4c.4d O2, O8, O9; [V2.103] Q1, [V2.104] as
amended by [V2.171] Q-A, Q-B, Q-G, Q-I and [V2.172] (1), (2), (7); [V2.176]).

After a dispatched declared send, the full hold's reads (`HeldWatch`) decide, by code and with
no model claim, whether the sent text appeared (proven) or not, and why. Code picks the evidence
on the FINAL full read; the extra-effect test runs over EVERY read of the hold. Nothing here
reads the screen, a clock or a port: the caller (4c.4d3) makes the live pattern reads of
`pattern_targets` and the one raw value read of the sent field after the final full read, and
passes them in. A sibling of `claims.py` (which passes 880 lines); it reuses that module's rules,
one definition each.

What a poll read carries (`world.effects.poll_tier`, `LiveWorld._poll_read`): the snapshot
alone: every element with its role, name, RuntimeId, parent, box and capability tokens, and the
window's handle, process id and read time; no URL, window list, focus, value, headings, AriaRoles
or landmark map. So on a poll read the verdict judges only what the snapshot holds: the whole
scope Document's named elements against the record's before (by the tree's own parent chain),
the composer's subtree digest for its exemption, the bound window by handle and process, the
clock, and that the scope Document is still listed. The window list and an outside dialog are
judged on the full reads only (a poll report always has `windows` unread); the landmark test,
the evidence and the composer rule on the final full read only.

[V2.183] (1): v1's appeared-template is anchored at the THREAD CONTAINER (the nearest
ancestor of the outermost evidence listed in the before, through at most one new unnamed Group:
[V2.186]), which must still hold something it held then, not hold the sent field, and sit in
the recorded landmark; inside it T1's rules hold unchanged, so a flat thread (a label after the
bubble in the same container) is still `scope_shifted`. The branch in which the landmark itself
is the container always ends `container_holds_field`, because the landmark holds the field.
Outside it only the extra-effect rule applies, on every read.
RECORDED LIMITS of that: outside the container an element that VANISHED, a REORDERED list, an
UNNAMED mark (an error icon with no name) and a bubble inserted into an older container that is
a reply thread are not seen. [V2.183] (2): a quiet final report is accepted only where the
observer itself looked away (`effects.exemption`).

FIXTURE RULE ([V2.183] (6)): only the evidence is exempt, by RuntimeId ([V2.101]), so a bubble's
own NAMED timestamp or sent-status child is an extra effect and the send is not proven; the
exit-bar fixtures leave those out (a thread container already holding messages; the composer
anywhere in the landmark, a label allowed; a bubble that is an unnamed Group with a Text child,
or a ListItem without selection support). The bar tests the mechanism, not real applications:
which layouts they have is unmeasured (the send-shape probe has not been run).

RECORDED LIMIT ([V2.205] (DW-02)): step 4 judges named changes inside the scope Document and
window or dialog facts only. A named element outside the Document (browser chrome, a native shell
around a web view) is not seen, and the loopback guard of [V2.201] does not exclude a native shell
that loads a loopback origin, so step 4 is limited to loopback fixtures served in a browser by the
operator. Whether browser chrome changes outside the Document on an ordinary send is unmeasured; a
check scoped by window group is designed in step 7, before the loopback guard is lifted.

RECORDED LIMITS ([V2.188]), in plain words:
- SV-02, the important one: an application that draws its bubble and clears its composer
  BEFORE the message is delivered (offline, a slow server) PROVES when its pending or failed
  mark has no name, is drawn without an element, or arrives after the hold. The template's
  pending and failed status checks never fire for the ruled bubble shape: they read names in
  the evidence's descendants, and the status sits beside the Text under the bubble's Group. A
  NAMED mark is an extra effect; a failed bubble that becomes activatable inside the hold is
  caught by the pattern read; nothing catches a failure shown only after the hold. Hence the
  outcome says the text appeared, never that it was delivered. Real-site sends stay behind the
  loopback guard of [V2.181] until the send-shape probe has measured how real applications mark
  pending and failed messages.
- SV-03, SV-12: equal text from a source that is not the send proves (the other party sending
  the same short message inside the hold; a counter showing the same digits): the verdict cannot
  tell authorship. Short spans make it likelier.
- SV-32: the verdict trusts the watch for how many reads a hold has.
- SV-35: an identical bubble already in the before does not block a proof (a double send is the
  ledger's matter).
- The fold (`name_matches`): NFKC, whitespace collapsed, format characters (a zero-width space)
  dropped, case folded; a name equal to the span only after folding proves, so some different
  visible texts are equal (it matters only together with SV-03 or SV-12).

EXPECTED FALSE NOT-PROVENS on real applications, each a question for the send-shape probe and
none a reason to loosen a rule now: a thread that drops its oldest message when a new one
arrives; a conversation list that updates its preview; a bubble given a new id when the server
acknowledges it; bubbles that expose Invoke or selection; a named timestamp or receipt; a rich
composer that rebuilds its text node; links, mentions and emoji in the message; a field whose
nearest landmark is the composer's own form; a reply that quotes equal text; a bubble nested
deeper than one new unnamed Group ([V2.186]).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Literal, get_args

from steerai.loop2.claims import (
    DISPATCHED,
    EVIDENCE_ROLES,
    MAX_EVIDENCE,
    ClaimToken,
    CommitRecord,
    NoLandmark,
    RuntimeId,
    Sent,
    _back_to_empty,
    _comparable,
    _cut,
    _in_landmark,
    _template,
    _window_facts,
    new_named,
)
from steerai.loop2.loop import PatternRead, RawValueRead
from steerai.loop2.record import close_token
from steerai.loop2.task import GoalSpan
from steerai.loop2.verify import OWNING_ROLES, _inside, _under_role
from steerai.verify.predicates import comparable, name_matches
from steerai.world.effects import Observed, exemption, top_document
from steerai.world.elements import Element
from steerai.world.model import Snapshot
from steerai.world.watch import SUBMIT_GUARD_S, HeldWatch, HoldRead

VerdictToken = Literal[
    "hold_short",
    "final_not_last",
    "report_unclean",
    "report_disagrees",
    "composer_gone",
    "evidence_gone",
    "evidence_split",
    "container_not_in_before",
    "container_gone",
    "container_held_nothing",
    "container_holds_field",
    "container_outside_landmark",
    "mid_read_incomplete",
]
"""[V2.183] (4): the verdict's own closed tokens, outside `ClaimToken` (the model never sees a
verdict token: not proven ends the task, so none has a legend line): `hold_short`, the hold's
final full read came before the guard (or the watch did not time out, [V2.176]);
`final_not_last`, the hold's final full read is not its last read (SV-04);
`report_unclean`, the final report closes `unknown` (anything unread, an `unknown` class or
cause, O9); `report_disagrees`, the final report reads nothing or only weak changes while an
evidence element lies outside the region the observer exempted around the acted element
([V2.183] (2)); `composer_gone`, the sent field is not listed on the final read (counted apart from
an unread value; it comes with `composer_unreadable`); `evidence_gone`, an evidence element
listed on one read of the hold is missing from a later one (detached and attached again under
its id, [V2.188] SV-10). [V2.183] (1), the thread container
(`_container`): `evidence_split`, the evidence sits under more than one container;
`container_not_in_before`, the container is not listed in the record's before;
`container_gone`, it is not listed on some read of the hold; `container_held_nothing`, nothing
it held in the before is still listed on the final read (an empty conversation's first message,
counted); `container_holds_field`, the sent field is inside it; `container_outside_landmark`,
it is neither the recorded landmark nor inside it. [V2.205] (DW-01): `mid_read_incomplete`, a
read of the hold other than the final one was not stable, was growing, or its report carried an
`unknown` the final read's report would also refuse (`_incomplete`), so it cannot say nothing
else appeared; never retried."""
Reason = ClaimToken | VerdictToken
OWN_TOKENS: Final[tuple[VerdictToken, ...]] = get_args(VerdictToken)
VERDICT_TOKENS: Final[frozenset[Reason]] = frozenset(
    {
        *OWN_TOKENS,
        "no_scope",
        "no_record",
        "param_not_sent",
        "evaluate_failed",
        "unstable",
        "windows_unread",
        "windows_changed",
        "window_changed",
        "dialog_outside",
        "clock_stepped_back",
        "too_short",
        "anchor_vanished",
        "landmarks_unread",
        "no_match",
        "too_much_evidence",
        "scope_churn",
        "not_new",
        "scope_shifted",
        "not_replaced",
        "duplicate_effect",
        "count_unchanged",
        "pending_status",
        "failed_status",
        "anchor_transient",
        "ambiguous_landmark",
        "extra_effect",
        "composer_not_cleared",
        "composer_unreadable",
    }
)
"""Every reason the verdict can give: its own (`OWN_TOKENS`), then strict-tier claim tokens
passed through: `unstable` is a final read that was unstable, still growing or still changing at
the guard ([V2.172] (1)), `no_match` no qualifying evidence on the final read, `evaluate_failed`
a template T1 could not build; T1's reasons come through `claims._template` unchanged."""
INTERACTIVE: Final = ("invoke", "toggle", "selection", "expand", "value")
"""[V2.104] (2), [V2.172] (3): the patterns an evidence element must not support."""
MIN_GUARD_MS: Final = round(SUBMIT_GUARD_S * 1000)
"""[V2.188] SV-06: the lowest guard the verdict accepts, the watch's own; a lower one is a wiring
fault and raises, as a malformed input does."""
RAW_UNREAD: Final = RawValueRead(raw_empty=None, fact=None)
"""The value read of the sent field as unread: not made, or made on another identity."""


@dataclass(frozen=True)
class SendVerdict:
    """The verdict on one dispatched send: proven with no token and one to `MAX_EVIDENCE`
    evidence RuntimeIds, or not proven with at least one closed token (the evidence picked on
    the final read is kept either way, record-only). [V2.196] (3): where each token came from:
    `mid_tokens`, given by a check run on every read on a read of the hold other than its final
    read; `final_tokens`, given on the final read or by the hold as a whole. A token can come
    from both; every token comes from at least one."""

    proven: bool
    tokens: tuple[Reason, ...]
    evidence: tuple[RuntimeId, ...]
    final_tokens: tuple[Reason, ...] = ()
    mid_tokens: tuple[Reason, ...] = ()

    def __post_init__(self) -> None:
        if self.proven == bool(self.tokens):
            raise ValueError("a verdict is proven with no token, or not proven with a token")
        if self.proven and not 0 < len(self.evidence) <= MAX_EVIDENCE:
            raise ValueError("a proven verdict holds one to four evidence elements")
        if set(self.tokens) != set(self.final_tokens) | set(self.mid_tokens):
            raise ValueError("each token says where it came from: the final read or a mid one")


@dataclass(frozen=True)
class Picked:
    """The final read's evidence, and the landmark tokens that fail it closed."""

    elements: tuple[Element, ...]
    tokens: tuple[ClaimToken, ...]


Place = Literal["in", "out", "unread"]


def pattern_targets(
    before: Snapshot,
    final: Observed,
    *,
    sent: Sent,
    span: GoalSpan,
    scope_document: RuntimeId | None,
) -> tuple[Element, ...]:
    """The elements of the final full read that need a pattern read (`ReadPatternFactsPort`):
    those passing evidence conditions (1) and (3) with a role on the allow-list, outside the
    composer and any Menu or ToolTip. The port is called for these only; any other element is
    not evidence whatever its patterns."""
    document = _scope(final.snapshot, scope_document)
    if document is None:
        return ()
    return tuple(_candidates(before, final, sent, span, document))


def pick_evidence(  # noqa: PLR0913 - the two reads, then keyword-only facts
    before: Snapshot,
    final: Observed,
    *,
    sent: Sent,
    span: GoalSpan,
    scope_document: RuntimeId | None,
    patterns: Mapping[RuntimeId, PatternRead | None],
) -> Picked:
    """[V2.104] as amended: the evidence on the final full read against the record's `before`
    (the after-yes read, [V2.141] (2)). An element is evidence only if ALL hold: (1) it is new
    since `before` by RuntimeId and its name equals the span after T1's fold (`name_matches`);
    (2) its role is on `EVIDENCE_ROLES` and its pattern read (from `patterns`, by RuntimeId)
    shows none of the five interactive patterns available: any True excludes it, and an
    unread read or property (None, or no entry) means it is not evidence; (3) it sits in the
    sent field's landmark as recorded at type time (`no_landmark`: the scope Document). A
    landmark not recorded, or a final read whose landmark map is unread or lacks a candidate
    outside the landmark's subtree, fails closed with `landmarks_unread`. Never inside the sent
    field or under a Menu or ToolTip. An equal-named new element that does not qualify is left
    to the extra-effect test, which counts it ([V2.104])."""
    tokens: list[ClaimToken] = []
    mark = sent.landmark
    if mark is None or (mark != "no_landmark" and final.landmarks is None):
        tokens.append("landmarks_unread")
    document = _scope(final.snapshot, scope_document)
    if document is None:
        return Picked((), tuple(tokens))
    by_id = {e.id: e for e in final.snapshot.elements}
    kept: list[Element] = []
    for element in _equal_new(before, final.snapshot, span, document, sent.field):
        place = _place(element, final, by_id, mark)
        if place == "unread":
            tokens.append("landmarks_unread")
        if place == "in" and element.role in EVIDENCE_ROLES and _inert(patterns, element):
            kept.append(element)
    return Picked(tuple(kept), tuple(dict.fromkeys(tokens)))


def send_verdict(  # noqa: PLR0913 - the record and the hold, then keyword-only facts
    record: CommitRecord,
    held: HeldWatch,
    *,
    sent: Sent | None,
    span: GoalSpan,
    scope_document: RuntimeId | None,
    patterns: Mapping[RuntimeId, PatternRead | None],
    raw: RawValueRead,
    guard_ms: int,
    acted: RuntimeId | None,
) -> SendVerdict:
    """The verdict on one dispatched declared send, from every read of its full hold ([V2.171]
    Q-A, [V2.172] (1)). `record` is the send's write-ahead record (its before is the after-yes
    read); `sent` the sent field's pending-text record, whose `empty_digest` feeds the composer
    exemption; `span` the subgoal's one content param; `scope_document` the outermost Document
    holding the acted element (None: the final read's top Document); `patterns` the pattern
    reads of `pattern_targets`; `raw` the one value read of the sent field made after the final
    full read ([V2.172] (2), never the cached one); `guard_ms` the hold's guard; `acted` the
    element the send acted on (the button, or the composer for an Enter), as the watch's
    observer was given it.

    Raises ValueError on a wiring fault, never on a page: a guard below the watch's own
    (`MIN_GUARD_MS`, SV-06); an empty hold or a malformed `SendVerdict` (the types' own checks).

    Proven needs every one of: a dispatched record (`no_record`) holding the span read back
    equal (`param_not_sent`); a hold that ran to its end, its final full read at or after the
    guard, whatever `timed_out` says (#556; `hold_short`), stable, not growing and no longer
    changing (`unstable`); a clean final report that agrees with the snapshot (`_report`;
    `report_unclean`, `report_disagrees`); no window or outside dialog on any full read and
    the bound window and a forward clock on every read (`claims._window_facts`,
    `claims._comparable`); the scope Document on every read (`anchor_vanished`); one to four
    evidence elements on the final read (`pick_evidence`; `no_match`, `too_much_evidence`)
    under one thread container meeting [V2.183] (1) on every read (`_container`; the
    `container_*` tokens, `evidence_split`), each passing v1's `Appeared` template from the
    record's before anchored at that container (one per role, [V2.171] Q-I; T1's reasons); on
    EVERY read, no named element of the scope Document new or changed
    since the before other than the final evidence by RuntimeId and the composer's subtree
    when its digest equals the recorded empty digest and `raw` is raw-empty (`extra_effect`;
    so a bubble removed and mounted again, or a toast seen only by a poll, is not proven); and
    the sent field still listed on the final read and raw-empty (`composer_unreadable` when
    unread, with `composer_gone` when not listed, `composer_not_cleared` when it holds
    anything, a newline or spaces included: SA-11). A port error or a kill in the hold raised
    before this ([V2.176]): no verdict. Evidence first seen after the hold is not an input and
    proves nothing."""
    if guard_ms < MIN_GUARD_MS:
        raise ValueError("the guard is below the watch's own guard: a wiring fault")
    final = held.reads[held.final]
    document = _scope(final.seen.snapshot, scope_document)
    if document is None:
        return SendVerdict(False, ("no_scope",), (), final_tokens=("no_scope",))
    found = _Found(held)
    if record.phase not in DISPATCHED:
        found.end(["no_record"])
    if sent is None or sent.span != span or sent.read_back is not True:
        found.end(["param_not_sent"])
    found.end(_hold(held, final, guard_ms))
    _each_read(found, record.before, span)
    if sent is None:
        return found.verdict(())
    raw = raw_on(raw, final.seen.snapshot, sent.field)
    picked = pick_evidence(
        record.before,
        final.seen,
        sent=sent,
        span=span,
        scope_document=document,
        patterns=patterns,
    )
    evidence = tuple(e.runtime_id for e in picked.elements)
    looks = {e.runtime_id: (e.role, comparable(e.name)) for e in picked.elements}
    found.end(picked.tokens)
    found.end(_report(final, picked.elements, acted))
    container, refused = _container(record.before, final.seen, picked.elements, sent)
    if _cyclic(record.before) or any(_cyclic(r.seen.snapshot) for r in held.reads):
        refused = [*refused, "container_not_in_before"]
    found.end(refused)
    if container is not None and not refused:
        found.end(
            _judged(
                record.before,
                final.seen.snapshot,
                picked.elements,
                span=span,
                anchor=container,
                document=document,
                sent=sent,
            )
        )
    cleared = raw.raw_empty is True
    for at, read in enumerate(held.reads):
        if container is not None and all(
            e.runtime_id != container for e in read.seen.snapshot.elements
        ):
            found.on(at, ["container_gone"])
        found.on(
            at,
            _extra(
                record.before,
                read,
                looks,
                document=document,
                sent=sent,
                span=span,
                cleared=cleared,
            ),
        )
    found.end(_steady(held, evidence))
    found.end(_composer(final.seen.snapshot, sent.field, raw))
    return found.verdict(evidence)


def _each_read(found: _Found, before: Snapshot, span: GoalSpan) -> None:
    """The window facts of every full read, the comparability of every read, and
    `mid_read_incomplete` ([V2.205] (DW-01)) on each mid-hold read, each filed by its read;
    `too_short`, a property of the span, once and final only ([V2.205] (DW-06))."""
    for at, read in enumerate(found.held.reads):
        if read.tier == "full":
            found.on(at, _window_facts([read.report]))
    for at, read in enumerate(found.held.reads):
        each = _comparable(before, read.seen.snapshot, span)
        found.on(at, [t for t in each if t != "too_short"])
        if found.is_mid(at) and _incomplete(read):
            found.on(at, ["mid_read_incomplete"])
    if not comparable(span.text):
        found.end(["too_short"])


class _Found:
    """[V2.196] (3): the verdict's tokens in the order found, each kept by where it came from:
    the final read or the hold as a whole (`end`), or a check run on every read (`on`), which
    files a read other than the final one as mid-hold. [V2.205] (DW-03): a read whose snapshot
    IS the final read's (the last poll the hold reuses as its final read) is the final read."""

    def __init__(self, held: HeldWatch) -> None:
        self.held = held
        self.order: list[Reason] = []
        self.final: list[Reason] = []
        self.mid: list[Reason] = []

    def end(self, tokens: Sequence[Reason]) -> None:
        """`tokens` given on the final read or by the hold as a whole."""
        self.final.extend(tokens)
        self.order.extend(tokens)

    def on(self, at: int, tokens: Sequence[Reason]) -> None:
        """`tokens` given by a check on the hold's read number `at`."""
        if not self.is_mid(at):
            self.final.extend(tokens)
        else:
            self.mid.extend(tokens)
        self.order.extend(tokens)

    def is_mid(self, at: int) -> bool:
        """The hold's read number `at` is a mid-hold read: not the final read, nor a read of
        the final read's very snapshot."""
        final = self.held.reads[self.held.final].seen.snapshot
        return at != self.held.final and self.held.reads[at].seen.snapshot is not final

    def verdict(self, evidence: tuple[RuntimeId, ...]) -> SendVerdict:
        tokens = tuple(dict.fromkeys(self.order))
        return SendVerdict(
            not tokens,
            tokens,
            evidence,
            final_tokens=tuple(dict.fromkeys(self.final)),
            mid_tokens=tuple(dict.fromkeys(self.mid)),
        )


def _incomplete(read: HoldRead) -> bool:
    """[V2.205] (DW-01): a mid-hold read that cannot say nothing else appeared: its snapshot not
    stable or growing, or its report carrying an `unknown` the final read's report would also
    refuse (`_report`: an `unknown` class or cause, or an unread fact). A poll never reads the
    window list, so that one unread fact is the tier's, judged on full reads
    (`claims._window_facts`). No `unknown` cause of the observer comes from the evidence or the
    sent field, so none is set aside here."""
    report = read.report
    unknown = "unknown" in report.classes or any(t.startswith("unknown") for t in report.tokens)
    return (
        not read.seen.snapshot.stable
        or read.seen.growing
        or unknown
        or bool(report.unread - {"windows"})
    )


def raw_on(raw: RawValueRead, final: Snapshot, field: RuntimeId) -> RawValueRead:
    """[V2.196] (3), as SV-09 for pattern reads: the value read as made when its RuntimeId, role
    and name are those of the sent field, listed once on the final read; otherwise unread
    (`RAW_UNREAD`: a read on another element, or one that carries no identity). The port's
    check is the first one; this second one can only fail closed."""
    found = [e for e in final.elements if e.runtime_id == field]
    if len(found) != 1:
        return RAW_UNREAD
    (element,) = found
    if (raw.runtime_id, raw.role, raw.name) != (element.runtime_id, element.role, element.name):
        return RAW_UNREAD
    return raw


def _scope(snapshot: Snapshot, scope_document: RuntimeId | None) -> RuntimeId | None:
    if scope_document is not None:
        return scope_document
    top = top_document(snapshot)
    return None if top is None else top.runtime_id


def _hold(held: HeldWatch, final: HoldRead, guard_ms: int) -> list[Reason]:
    """[V2.176], [V2.172] (1), [V2.188]: the hold ran to its guard (`hold_short`), its final
    full read is its last read (SV-04, `final_not_last`), the reads' completion times and their
    snapshots' times never go back (SV-05, `clock_stepped_back`), and its final read is stable
    and the screen had stopped (`unstable`)."""
    tokens: list[Reason] = []
    if not held.timed_out or final.at_ms < guard_ms:
        tokens.append("hold_short")
    if held.final != len(held.reads) - 1:
        tokens.append("final_not_last")
    pairs = zip(held.reads, held.reads[1:], strict=False)
    if any(
        b.at_ms < a.at_ms or b.seen.snapshot.taken_at < a.seen.snapshot.taken_at for a, b in pairs
    ):
        tokens.append("clock_stepped_back")
    unstable = "unknown:unstable" in final.report.tokens
    if not held.final_stable or held.still_changing or unstable:
        tokens.append("unstable")
    return tokens


def _report(final: HoldRead, evidence: Sequence[Element], acted: RuntimeId | None) -> list[Reason]:
    """O9 as narrowed by [V2.183] (2): the final report must not close `unknown` for a commit
    (`report_unclean`: anything unread, an `unknown` class or cause). A report of nothing or of
    weak changes only (`delivery_uncertain`, `weak_only`) allows a proof only when every
    evidence element lies inside the region the observer exempted around the acted element on
    the final read, computed by the observer's own rule (`effects.exemption`): the observer
    looked away there, so its quiet report and the snapshot agree; otherwise
    `report_disagrees`. Safe because the extra-effect rule reads every read's snapshot, never
    the observer's report."""
    close = close_token(final.report, kind="commit", full_hold=True)
    if close == "unknown":
        return ["report_unclean"]
    if close == "delivered":
        return []
    snapshot = final.seen.snapshot
    target = (
        None
        if acted is None
        else next((e for e in snapshot.elements if e.runtime_id == acted), None)
    )
    region = exemption(snapshot, target)
    return [] if all(e.id in region for e in evidence) else ["report_disagrees"]


def _equal_new(
    before: Snapshot,
    after: Snapshot,
    span: GoalSpan,
    document: RuntimeId,
    field: RuntimeId,
) -> list[Element]:
    """Condition (1) inside the scope Document: new since `before` by RuntimeId and named the
    span after folding; never the Document itself, nothing inside the sent field, nothing that
    is or sits under a Menu or ToolTip (§3.1 rule 7), and nothing the snapshot marks off-screen
    ([V2.188] SV-13: `Element.offscreen`, UIA's IsOffscreen, read on every snapshot, poll and
    full; judged here on the final full read, where the evidence is picked)."""
    by_id = {e.id: e for e in after.elements}
    was = {e.runtime_id for e in before.elements if e.runtime_id}
    return [
        e
        for e in after.elements
        if e.runtime_id
        and e.runtime_id not in was
        and e.role != "Document"
        and not e.offscreen
        and name_matches(e.name, span.text, scoped=True)
        and _inside(e, by_id, document)
        and not _inside(e, by_id, field)
        and e.role not in OWNING_ROLES
        and not _under_role(e, by_id, OWNING_ROLES)
    ]


def _candidates(
    before: Snapshot, final: Observed, sent: Sent, span: GoalSpan, document: RuntimeId
) -> list[Element]:
    by_id = {e.id: e for e in final.snapshot.elements}
    return [
        e
        for e in _equal_new(before, final.snapshot, span, document, sent.field)
        if e.role in EVIDENCE_ROLES and _place(e, final, by_id, sent.landmark) == "in"
    ]


def _place(
    element: Element,
    final: Observed,
    by_id: dict[int, Element],
    mark: RuntimeId | NoLandmark | None,
) -> Place:
    """Condition (3): inside the recorded landmark by its ancestors or the landmark map's chain
    (`claims._in_landmark`); not recorded, the map unread, or a candidate outside the
    landmark's subtree the map does not hold: unread."""
    if mark is None:
        return "unread"
    if mark == "no_landmark":
        return "in"
    marks = final.landmarks
    if marks is None:
        return "unread"
    if not _in_landmark(element, final.snapshot, by_id, mark, marks):
        return "in"
    return "out" if element.runtime_id in marks else "unread"


def _inert(patterns: Mapping[RuntimeId, PatternRead | None], element: Element) -> bool:
    """Condition (2)'s pattern half: read, and every one of the five patterns read False.
    [V2.188] SV-09, amending the one-place rule of [V2.176]: a read whose RuntimeId, role or
    name differ from the element's is unread here too (the port's check is the first one; this
    second one can only fail closed)."""
    read = patterns.get(element.runtime_id)
    if read is None:
        return False
    if (read.runtime_id, read.role, read.name) != (element.runtime_id, element.role, element.name):
        return False
    return all(getattr(read, name) is False for name in INTERACTIVE)


def _judged(  # noqa: PLR0913 - the two reads, the evidence and the facts it is judged on
    before: Snapshot,
    after: Snapshot,
    evidence: Sequence[Element],
    *,
    span: GoalSpan,
    anchor: RuntimeId,
    document: RuntimeId,
    sent: Sent,
) -> list[ClaimToken]:
    """The evidence count, then v1's `Appeared` template per evidence element from the record's
    before (`claims._template`, unchanged), anchored at the thread container ([V2.183] (1)):
    T1's level-2 scope is the anchor's nearest container-role element (the anchor itself when
    its role is one; otherwise wider, which only adds checks). Inside it T1's rules hold
    unchanged: last of its role, one per role (`duplicate_effect`), its status and churn
    checks."""
    if len(evidence) > MAX_EVIDENCE:
        return ["too_much_evidence"]
    if _comparable(before, after, span):
        return []  # the template cannot compare; the token is already counted
    was = _cut(before, document, sent.field)
    now = _cut(after, document, sent.field)
    return [token for element in evidence for token in _template(element, span, was, now, anchor)]


def _container(
    before: Snapshot,
    final: Observed,
    evidence: Sequence[Element],
    sent: Sent,
) -> tuple[RuntimeId | None, list[Reason]]:
    """[V2.183] (1) as read by [V2.186]: the thread container, the nearest ancestor of the
    outermost evidence elements (those not under another evidence element) that was listed in
    the before, passing through AT MOST ONE new, unnamed Group: a bubble that is an unnamed
    Group with a Text child ([V2.183] (6)) has the Text as its evidence, and that Group is the
    bubble's own wrapper. A second new ancestor, or a new one that is named or of another role
    (a named day separator, a ListItem or Custom wrapper), is `container_not_in_before`.
    RECORDED LIMIT: a new unnamed Group holding only the span inside an existing thread cannot
    be told from a bubble, and proves. [V2.188] SV-11: more than one outermost evidence element
    is `duplicate_effect` whatever their roles, with `evidence_split` when their containers
    differ; it is listed in the before by construction (the walk ends only on such an
    ancestor); something it held in the before is still listed inside it
    (`container_held_nothing`); it does not hold the sent field on the before or
    the final read (`container_holds_field`); it is the recorded landmark or inside it
    (`container_outside_landmark`; unread: `landmarks_unread`). None when there is no
    evidence (`no_match`)."""
    if not evidence:
        return None, ["no_match"]
    after = final.snapshot
    by_id = {e.id: e for e in after.elements}
    was = {e.runtime_id for e in before.elements if e.runtime_id}
    outermost = [
        element
        for element in evidence
        if not any(
            _inside(element, by_id, other.runtime_id) for other in evidence if other is not element
        )
    ]
    parents = [_thread(element, by_id, was) for element in outermost]
    if len(outermost) > 1:
        twice: list[Reason] = ["duplicate_effect"]
        if len({None if p is None else p.runtime_id for p in parents}) > 1:
            twice.append("evidence_split")
        return None, twice
    (container,) = parents
    if container is None:
        return None, ["container_not_in_before"]
    tokens: list[Reason] = []
    if not _held(before, after, container.runtime_id):
        tokens.append("container_held_nothing")
    if _holds(before, sent.field, container.runtime_id) or _holds(
        after, sent.field, container.runtime_id
    ):
        tokens.append("container_holds_field")
    place = _place(container, final, by_id, sent.landmark)
    if place == "out":
        tokens.append("container_outside_landmark")
    elif place == "unread":
        tokens.append("landmarks_unread")
    return container.runtime_id, tokens


def _thread(element: Element, by_id: dict[int, Element], was: set[RuntimeId]) -> Element | None:
    """[V2.186]: the nearest ancestor of `element` listed in the before, passing through AT MOST
    ONE new, unnamed Group (the bubble's own wrapper); None when the first new ancestor is named
    or of another role, when a second ancestor is new, or when there is no parent."""
    node = _parent(element, by_id)
    if node is not None and node.runtime_id not in was:
        if node.role != "Group" or comparable(node.name):
            return None
        node = _parent(node, by_id)
    if node is None or node.runtime_id not in was:
        return None
    return node


def _cyclic(snapshot: Snapshot) -> bool:
    """[V2.188] SV-31: a parent chain that comes back on itself (a malformed tree): the thread
    container cannot be established, `container_not_in_before`, and the template (whose own
    walks have no guard, noted) is not run."""
    by_id = {e.id: e for e in snapshot.elements}
    done: set[int] = set()
    for element in snapshot.elements:
        path: set[int] = set()
        node: Element | None = element
        while node is not None and node.id not in done:
            if node.id in path:
                return True
            path.add(node.id)
            node = _parent(node, by_id)
        done |= path
    return False


def _parent(element: Element, by_id: dict[int, Element]) -> Element | None:
    return None if element.parent_id is None else by_id.get(element.parent_id)


def _held(before: Snapshot, after: Snapshot, container: RuntimeId) -> bool:
    """(b): the container held, in the before, an element that is still listed now and still
    INSIDE it ([V2.188] SV-34)."""
    by_id = {e.id: e for e in before.elements}
    after_by_id = {e.id: e for e in after.elements}
    now = {
        e.runtime_id
        for e in after.elements
        if e.runtime_id and e.runtime_id != container and _inside(e, after_by_id, container)
    }
    return any(
        e.runtime_id in now
        for e in before.elements
        if e.runtime_id and e.runtime_id != container and _inside(e, by_id, container)
    )


def _holds(snapshot: Snapshot, field: RuntimeId, container: RuntimeId) -> bool:
    """(c): the sent field sits inside the container on `snapshot`."""
    by_id = {e.id: e for e in snapshot.elements}
    return any(e.runtime_id == field and _inside(e, by_id, container) for e in snapshot.elements)


def _extra(  # noqa: PLR0913 - one read of the hold and the facts it is judged on
    before: Snapshot,
    read: HoldRead,
    looks: Mapping[RuntimeId, tuple[str, str]],
    *,
    document: RuntimeId,
    sent: Sent,
    span: GoalSpan,
    cleared: bool,
) -> list[ClaimToken]:
    """[V2.172] (1) on one read: the scope Document still listed (`anchor_vanished`), then the
    whole-scope rule (`claims.new_named`) exempting an element only when its RuntimeId AND role
    AND folded name equal a FINAL evidence element's and no other element on this read carries
    that RuntimeId ([V2.188] SV-07, SV-08: the evidence's id under another name or role, or
    twice, is an extra effect), and the composer's subtree only when its digest on this read
    equals the recorded empty digest and the final value read is raw-empty."""
    snapshot = read.seen.snapshot
    if all(e.runtime_id != document for e in snapshot.elements):
        return ["anchor_vanished"]
    if {"window_changed", "clock_stepped_back"} & set(_comparable(before, snapshot, span)):
        return []  # another window or an earlier clock: counted by `_comparable` already
    by_id = {e.id: e for e in snapshot.elements}
    back = cleared and _back_to_empty(snapshot, sent.field, sent.empty_digest)
    seen = Counter(e.runtime_id for e in snapshot.elements if e.runtime_id in looks)

    def exempt(element: Element) -> bool:
        look = (element.role, comparable(element.name))
        if looks.get(element.runtime_id) == look and seen[element.runtime_id] == 1:
            return True
        return back and _inside(element, by_id, sent.field)

    return new_named(snapshot, before, document, exempt)


def _steady(held: HeldWatch, evidence: Sequence[RuntimeId]) -> list[Reason]:
    """[V2.188] SV-10: once an evidence element is listed on a read of the hold, it is listed on
    every later read (`evidence_gone` otherwise)."""
    for rid in evidence:
        listed = [any(e.runtime_id == rid for e in r.seen.snapshot.elements) for r in held.reads]
        first = listed.index(True) if True in listed else len(listed)
        if not all(listed[first:]):
            return ["evidence_gone"]
    return []


def _composer(after: Snapshot, field: RuntimeId, raw: RawValueRead) -> list[Reason]:
    """[V2.172] (2), Q-G, SA-11: the sent field listed on the final read and raw-empty (its
    text of length zero, no fold): unread is `composer_unreadable`, gone is that and
    `composer_gone` ([V2.183] (3), counted apart); anything left in it, a newline or spaces
    included, is `composer_not_cleared`."""
    if all(e.runtime_id != field for e in after.elements):
        return ["composer_unreadable", "composer_gone"]
    if raw.raw_empty is None:
        return ["composer_unreadable"]
    return [] if raw.raw_empty else ["composer_not_cleared"]
