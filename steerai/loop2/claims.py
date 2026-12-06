"""Claims with evidence for step 4 (V2 §7.1, [V2.3], [V2.15]): `content_present` at the standard
tier, and the strict tier for commit subgoals, bound to the write-ahead record (§8.8).

The standard tier is built (step 4b) from the step 3 verifier's own helpers and the step 3
field-owned function ([V2.90] (2)); the strict tier (4c.3) is v1's `Appeared` template evaluated
by `verify.t1`, unchanged, through an adapter. Its two interfaces keep their `@stub(4)` marks
although built: lifting them makes `ready(4)` True, which the step 4 plan holds back until the
step 3 paths it lists are keyed by step (4c.4). The tests are
`tests/loop2/test_invariants_claims.py` and `tests/loop2/test_invariants_strict.py` (packet
v2-step4-claims §3.1 to §3.3).
"""

from __future__ import annotations

import dataclasses
import hashlib
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import KW_ONLY, dataclass
from typing import Final, Literal

from steerai.errors import ErrorCode, SteerError
from steerai.loop2._stub import stub
from steerai.loop2.decision import Claim
from steerai.loop2.owned import OwnedToken, field_owned
from steerai.loop2.task import Commit, GoalSpan
from steerai.loop2.verify import (  # the step 3 verifier's rules, one definition each
    OPTION_CAPS,
    OWNING_ROLES,
    _inside,
    _under_role,
)
from steerai.verify import t1
from steerai.verify.predicates import Appeared, Within, comparable, name_matches
from steerai.verify.scope import resolve_scope
from steerai.world.effects import (
    MIN_TOKEN_CHARS,
    EffectReport,
    Observed,
    _tokens,  # the observer's own token rule: one definition of a word (#334 review)
    top_document,
)
from steerai.world.elements import Element
from steerai.world.landmarks import Landmark
from steerai.world.model import Snapshot

RuntimeId = tuple[int, ...]
Tier = Literal["exact", "standard", "strict"]
Phase = Literal["written", "acting", "verified"]
ClaimToken = Literal[
    "param_missing",
    "param_unproven",
    "input_echo",
    "evidence_missing",
    "evidence_reused",
    "too_much_evidence",
    "id_not_listed",
    "outside_scope",
    "not_in_delta",
    "inside_field",
    "under_suggestions",
    "owned_by_combobox",
    "owned_by_controller_for",
    "owned_by_search_landmark",
    "owned_by_parent",
    "landmarks_unread",
    "option_evidence",
    "words_missing",
    "too_short",
    "standard_only",
    "no_record",
    "param_not_sent",
    "inside_composer",
    "composer_not_cleared",
    "composer_unreadable",
    "no_scope",
    "anchor_vanished",
    "scope_churn",
    "not_new",
    "no_match",
    "scope_shifted",
    "not_replaced",
    "duplicate_effect",
    "count_unchanged",
    "pending_status",
    "failed_status",
    "unstable",
    "anchor_transient",
    "ambiguous_landmark",
    "extra_effect",
    "window_changed",
    "clock_stepped_back",
    "evaluate_failed",
    "windows_changed",
    "windows_unread",
    "dialog_outside",
]
"""Step 4's own tokens ([V2.39]: `param_unproven`, a param no cited element holds on this
observation; [V2.40]: `evidence_reused`, one element cited for two params; [V2.91] as
replaced by [V2.100]: `input_echo`, a param one of whose words is an input word (text
Steer typed, a name it acted on, a value it submitted), which `content_present` never proves:
a claim result, no refusal and no strike), then the strict
tier's: `inside_composer` and `composer_not_cleared` are new in v2 (T1 has no equivalent);
`no_scope` to `failed_status` are T1's `Appeared` reasons, passed through unchanged ([V2.17]
item 7), as are `unstable` to `ambiguous_landmark` ([V2.101]: never a raise); `extra_effect` is
[V2.94] (1)'s own result (#514, [V2.101] (1)): something else named is new or changed in the
proof scope, so a dispatched commit is not confirmed. [V2.101], a page or environment condition
the template cannot compare: `window_changed` (another window or process), `clock_stepped_back`,
`evaluate_failed` (T1 could not build or evaluate it). [V2.102] SC-08, from the watch reports
since the dispatch: `windows_changed`, `dialog_outside`, `windows_unread`."""
T1_REASONS: Final[tuple[ClaimToken, ...]] = (
    "no_scope",
    "anchor_vanished",
    "scope_churn",
    "not_new",
    "no_match",
    "scope_shifted",
    "not_replaced",
    "duplicate_effect",
    "count_unchanged",
    "pending_status",
    "failed_status",
    "unstable",
    "anchor_transient",
    "ambiguous_landmark",
)
"""The failure reasons `verify.t1` gives an `Appeared` (`_evaluate`, `_appeared_exact`, `_miss`,
and the scope ladder's `Scope.reason`); a test reads them from T1's source."""
DISPATCHED: Final[frozenset[Phase]] = frozenset({"acting", "verified"})
"""§3.3 rule 2: the record phases of a commit that was dispatched."""
NoLandmark = Literal["no_landmark"]
"""A field recorded with no landmark ancestor (§7.1): the strict scope is the scope Document."""
Signal = Literal["in_delta", "new_top_document", "under_revealed"]
MAX_EVIDENCE: Final = 4
"""The most ids one `content_present` claim may cite (§3.1 rule 2)."""
EVIDENCE_ROLES: Final = frozenset({"Text", "Group", "ListItem"})
"""[V2.104] (2), [V2.171] Q-B: the closed allow-list of roles a strict send's evidence may have;
any other role (Custom included, until probe data) is not evidence."""
Withheld = Literal[
    "typed_words",
    "acted_words",
    "submitted_words",
    "typed_words_unread",
    "acted_words_unread",
    "submitted_words_unread",
    "generated_text",
]
"""Which rule held back a proof the other standard rules would have given, the first that holds
in this order: [V2.100] (1), (2) by the source of the matching input word (typed text, an acted
element's name, a submitted field's value); typed, acted or submitted words unread (None, fail
closed, CP-14 and its re-review, #525 CR-02); [V2.94] (2), generated text typed in the task."""
OWNED_ORDER: Final[tuple[OwnedToken, ...]] = (
    "owned_by_combobox",
    "owned_by_controller_for",
    "owned_by_search_landmark",
    "owned_by_parent",
)
"""[V2.23] C: the field-owned rules in their stable order, over every typed field."""


@dataclass(frozen=True)
class Proof:
    """V2 §6.5: a claim that code accepted, with the tier it was checked at."""

    claim: Claim
    tier: Tier
    signals: frozenset[Signal]
    preexisting: bool
    action_id: str | None
    """The write-ahead record's action key; always set at the strict tier (§8.8)."""


@dataclass(frozen=True)
class SubgoalFacts:
    """What the checker knows about one subgoal. Every field is written by code. [V2.72]: the
    subgoal label on an action never decides what counts as evidence; only the strict tier's
    binding to its write-ahead record uses it."""

    params: Mapping[str, GoalSpan]
    commit: Commit
    """The effective commit (§3.3): declared, raised by the dispatched actions' commits."""
    baseline: Snapshot
    """[V2.72], [V2.73]: the task's first full observation, for every subgoal; it never moves
    later, except that a close of another subgoal of the same closing kind sharing a param span
    rebases it to the observation that close was made on. `content_present` closes a page
    subgoal, so it shares `navigated`'s baseline and rebase."""
    _: KW_ONLY
    typed_fields: tuple[RuntimeId, ...]
    """[V2.38]: every field Steer typed into in the task, whatever subgoal the `type` was
    labelled with (the echo guards are task-wide). Required, no default (CP-14): the echo-guard
    facts never default to 'nothing typed'."""
    typed_words: frozenset[str] | None
    """[V2.100] (1): the words of every text Steer typed in this task, from the pending-text
    records, never the subgoal label. None when any typed text's words are unread (one field
    unknown makes the whole set unknown): fails closed, never inferred from an empty set."""
    acted_words: frozenset[str] | None
    """[V2.100] (1): the words of the name of every element Steer acted on in this task (an
    option, a facet, a link, a button, an accepted completion), as resolved at the action. None
    when an accepted name was not read (#525 CR-02: a key that may accept a highlighted option):
    fails closed."""
    submitted_words: frozenset[str] | None
    """[V2.100] (1): the words of each field's value at the moment Steer submitted it (a
    prefilled query), read in memory only, never persisted. None when any such value was not
    read: fails closed (an unread value is never 'nothing submitted', CP-06)."""
    generated_typed: bool
    """[V2.94] (2): generated text was typed in this task (one boolean in the task record, never
    the words). Then every param is unprovable."""
    revealed_roots: tuple[RuntimeId, ...] = ()
    """Revealed roots of the task's effect reports since the baseline (§3.2)."""
    controlled: tuple[RuntimeId, ...] = ()
    """Elements named by a typed field's ControllerFor, as read (§3.2; probe P1)."""


@dataclass(frozen=True)
class CommitRecord:
    """A write-ahead record as the claim checker sees it ([V2.15] Q1): the subgoal id is in the
    record, never in the key."""

    action_key: str
    subgoal: str
    phase: Phase
    before: Snapshot


@dataclass(frozen=True)
class Sent:
    """[V2.88] L3: the pending-text record of the field the content was typed into, as the
    checker sees it. It binds by provenance and digest; the subgoal label on the `type` is not
    in it ([V2.72]: a label never decides evidence)."""

    field: RuntimeId
    span: GoalSpan | None
    """The request span the text was typed from (its provenance); None for generated text."""
    read_back: bool | None
    """Whether the keyed digest read right after the verified type equals the span's (True),
    differs (False), or was unread (None)."""
    landmark: RuntimeId | NoLandmark | None
    """§7.1 ([V2.20]): the field's nearest landmark when the content was typed, by RuntimeId;
    `no_landmark` when it had none; None when it was not read. The strict scope uses it whether
    or not the field is still listed (#522 re-review)."""
    empty_digest: str | None = None
    """[V2.102] SC-22, packet 4c.4d O7 (D11), [V2.176]: the composer's digest
    (`composer_digest`) when its value read just before the type was NOT FILLED, which includes a
    composer holding only whitespace (only the raw-empty read tells it from a true empty, and
    the exemption needs the final value read raw-empty, [V2.172] (1), (2)); None when unread or
    filled. Carried, not yet read."""


@dataclass(frozen=True)
class Checked:
    """A proof, or the closed reject tokens; never both."""

    proof: Proof | None
    tokens: tuple[ClaimToken, ...]
    withheld: Withheld | None = None
    """Record-only ([V2.100], [V2.94] (2)): with `input_echo`, the rule that held back a
    proof the other standard rules gave; None when they gave none. It never closes anything."""
    selectable_cited: frozenset[str] = frozenset()
    """Record-only ([V2.101] (3)): the roles of selection-capable elements (not ListItem, which
    never proves) cited in this proof, so the ListItem-only option rule is revisited from the
    count."""
    partial_match: bool = False
    """Record-only ([V2.105] CR-06): the claim failed only because a cited name holds a param's
    words without equalling it; the honest partial matches the equality rule costs."""


def check_content(  # noqa: PLR0913 - the claim, its screens, and keyword-only facts
    claim: Claim,
    after: Snapshot,
    subgoal: SubgoalFacts,
    *,
    scope_document: RuntimeId | None,
    records: Sequence[CommitRecord] = (),
    sent: Sent | None = None,
    field_filled: bool | None = None,
    landmarks: Mapping[RuntimeId, Landmark | None] | None = None,
    reports: Sequence[EffectReport] | None = None,
    empty_digest: str | None = None,
) -> Checked:
    """`content_present` on `after`: the standard rules (§3.1, §3.2) when the subgoal's commit is
    `none`, the strict rules (§3.3) otherwise. `records` are this task's write-ahead records;
    `sent` the content field's pending-text record ([V2.88] L3; None: missing, fails closed);
    `field_filled` is the live read of `sent.field` (None: unread); `landmarks` each element's
    nearest landmark ancestor on `after` ([V2.13]).

    [V2.73] (1): `scope_document` is the outermost Document holding the most recently acted
    element in the task, whatever its subgoal label (the [V2.3] observer rule); None when
    nothing was acted on, and then the top Document of `after` (none or several: `no_scope`).
    [V2.39], [V2.40]: every param of the subgoal is held by a cited element on `after`, one
    element per param; [V2.105] CR-06: held means the element's own name equals the param after
    folding (never merely holding its words), and CR-07: the element is new by (role, folded
    name) as a multiset against the baseline. [V2.88] L10: the own name, never its group name,
    and text Steer typed (a typed field) never counts. [V2.100] (2), replacing
    [V2.91] points 1 and 2: at the standard tier a param any word of which matches an input
    word (equal after folding, or either a prefix of the other) is never proven
    (`input_echo`; a page can echo Steer's input: "No results for ...", a related search,
    a facet echo). [V2.100] (3): a selectable option never proves it. At the strict tier the new
    element's name must equal the typed text after folding (T1's full-string `name_matches`),
    never merely hold its words.

    [V2.21] #9 field-owned: after the option rule ([V2.100] (3), on top), a cited element is
    field-owned (`under_suggestions`) when any holds, each adding the token of the rule that
    fired: under a typed field's ComboBox ancestor (`owned_by_combobox`); named by its
    ControllerFor when read (`owned_by_controller_for`); sharing its nearest Search landmark
    (`owned_by_search_landmark`); under its parent container unless that parent is the scope
    Document or a Main landmark (`owned_by_parent`). Anything merely below the Document is not.

    [V2.23] B, C: every rule that fires is emitted, in that order; the false-stop count on the
    pooled set reports per rule both "fired" and "fired alone" (rule 4's real cost is where it
    is the only reason). With no landmark map while a field was typed under the subgoal, the
    check fails closed with `landmarks_unread` (never "owned": it was not read); with no typed
    field there is nothing to own. A ControllerFor that was not read is not observed by design
    (it is not in the fetch yet) and never fails closed.

    [V2.90] (2): `inside_field` is the field and its container as the step 3 function reads
    them, for every field typed in the task: the field itself, anything under it, or what its
    parent-container rule (`owned_by_parent`) owns. [V2.100] is decided right after
    `param_missing` and is the claim's one result; [V2.94] (2): once generated text was typed
    every param is unprovable.

    Review of #519: a cited Document (its name is the page or tab title, a window fact, §7.1) is
    `outside_scope`; a cited Menu or ToolTip itself is `under_suggestions`; a landmark map that
    lacks the cited element or a typed field on `after` is `landmarks_unread` ([V2.13])."""
    if claim.kind != "content_present":  # a caller's bug: an internal error, never a proof
        raise SteerError(ErrorCode.VERIFY_FAILED, "not_content_present")
    if subgoal.commit != "none":
        return check_strict(
            claim,
            after,
            subgoal,
            scope_document=scope_document,
            records=records,
            sent=sent,
            field_filled=field_filled,
            landmarks=landmarks,
            reports=reports,
            empty_digest=empty_digest,
        )
    if claim.param is None or claim.param not in subgoal.params:
        return Checked(None, ("param_missing",))
    checked = _standard(claim, after, subgoal, scope_document=scope_document, landmarks=landmarks)
    held = _held_back(subgoal)
    if held is None:
        return checked
    return Checked(None, ("input_echo",), held if checked.proof is not None else None)


@stub(4)
def check_strict(  # noqa: PLR0913 - as `check_content`
    claim: Claim,
    after: Snapshot,
    subgoal: SubgoalFacts,
    *,
    scope_document: RuntimeId | None,
    records: Sequence[CommitRecord],
    sent: Sent | None,
    field_filled: bool | None,
    landmarks: Mapping[RuntimeId, Landmark | None] | None,
    reports: Sequence[EffectReport] | None,
    empty_digest: str | None,
) -> Checked:
    """`content_present` on a commit subgoal (packet §3.3 "the strict check", §7.1, §8.8), on one
    observation `after` against the record's before; `reports` are every watch report since the
    dispatch (None: unread). 4c.4 calls it per observation of the hold.

    §3.1 rules 1 to 4 and 7 (`param_missing`, the evidence count, `id_not_listed`,
    `outside_scope`, `under_suggestions` by a Menu or ToolTip ancestor); a cited Document is
    `outside_scope` ([V2.100]); §7.1 ([V2.20]): inside the sent field's nearest landmark as
    recorded at type time (`outside_scope`; `landmarks_unread` when it was not recorded);
    `inside_composer` for a cited element in the sent field; `no_record` without this subgoal's
    earliest write-ahead record in phase `acting` or `verified`; `param_not_sent` unless the
    field's pending-text record holds the claim's param span with its digest read back equal
    ([V2.88] L3). [V2.102] SC-08: a window or an outside dialog since the dispatch
    (`_window_facts`). Then, on two comparable reads (`_comparable`), v1's template per cited
    element (`_template`, [V2.90] (2), [V2.91]) and the whole proof scope (`_extra_effect`,
    [V2.101] (1), [V2.102] SC-22). Last, the field reads empty or is gone
    (`composer_not_cleared`, `composer_unreadable`). [V2.101]: a page or environment condition
    is a token, never a raise."""
    early = _strict_shape(claim, after, subgoal, scope_document)
    if isinstance(early, Checked):
        return early
    scope_document, span = early
    field = None if sent is None else sent.field
    tokens, cited = _cited(claim, after, scope_document, sent, landmarks)
    record = _earliest_record(records, claim.subgoal)
    if record is None:
        tokens.append("no_record")
    if sent is None or sent.span != span or sent.read_back is not True:
        tokens.append("param_not_sent")
    tokens.extend(_window_facts(reports))
    if record is not None and cited:
        unfit = _comparable(record.before, after, span)
        tokens.extend(unfit)
        if not unfit:
            before = _cut(record.before, scope_document, field)
            now = _cut(after, scope_document, field)
            for element in cited:
                tokens.extend(_template(element, span, before, now, scope_document))
            back = field_filled is False and _back_to_empty(after, field, empty_digest)
            scope = _Proved(scope_document, span, cited, field if back else None)
            tokens.extend(_extra_effect(after, record.before, scope))
    tokens.extend(_composer(after, field, field_filled))
    if tokens or record is None:
        return Checked(None, tuple(dict.fromkeys(tokens)))
    proof = Proof(claim, "strict", frozenset(), preexisting=False, action_id=record.action_key)
    return Checked(proof, ())


def composer_digest(snapshot: Snapshot, field: RuntimeId) -> str | None:
    """[V2.102] SC-22: the field's own subtree as roles and folded names, in tree order, found by
    the field's RuntimeId (a re-mounted field is another field); None when it is not listed. In
    memory only, never logged; recorded when the field is seen empty before Steer types."""
    by_id = {e.id: e for e in snapshot.elements}
    if all(e.runtime_id != field for e in snapshot.elements):
        return None
    rows = [(e.role, comparable(e.name)) for e in snapshot.elements if _inside(e, by_id, field)]
    return hashlib.sha256(repr(rows).encode()).hexdigest()


def _back_to_empty(after: Snapshot, field: RuntimeId | None, recorded: str | None) -> bool:
    """[V2.102] SC-22: the field's names match what was recorded when it was last seen empty
    before Steer typed; never seen empty, or not matched, is no exemption."""
    if field is None or recorded is None:
        return False
    return composer_digest(after, field) == recorded


def _strict_shape(
    claim: Claim, after: Snapshot, subgoal: SubgoalFacts, scope_document: RuntimeId | None
) -> Checked | tuple[RuntimeId, GoalSpan]:
    """§3.1 rules 1 and 2 and the scope Document, as at the standard tier: the reject, or the
    scope Document and the claim's param span."""
    if claim.param is None or claim.param not in subgoal.params:
        return Checked(None, ("param_missing",))
    if not claim.evidence:
        return Checked(None, ("evidence_missing",))
    if len(claim.evidence) > MAX_EVIDENCE:
        return Checked(None, ("too_much_evidence",))
    if scope_document is None:
        top = top_document(after)
        if top is None:
            return Checked(None, ("no_scope",))
        scope_document = top.runtime_id
    return scope_document, subgoal.params[claim.param]


def _cited(
    claim: Claim,
    after: Snapshot,
    scope_document: RuntimeId,
    sent: Sent | None,
    landmarks: Mapping[RuntimeId, Landmark | None] | None,
) -> tuple[list[ClaimToken], list[Element]]:
    """§3.1 rules 3, 4 and 7, §7.1's landmark and §3.3 rule 5 per cited id: the tokens, and the
    in-scope cited elements the template is run for."""
    by_id = {e.id: e for e in after.elements}
    field = None if sent is None else sent.field
    mark = None if sent is None else sent.landmark
    tokens: list[ClaimToken] = []
    cited: list[Element] = []
    for eid in dict.fromkeys(claim.evidence):
        element = by_id.get(eid)
        if element is None:
            tokens.append("id_not_listed")
            continue
        if element.role == "Document" or not _inside(element, by_id, scope_document):
            tokens.append("outside_scope")  # a Document's name is the title, a window fact
            continue
        tokens.extend(_in_landmark(element, after, by_id, mark, landmarks))
        if element.role in OWNING_ROLES or _under_role(element, by_id, OWNING_ROLES):
            tokens.append("under_suggestions")
        if field is not None and _inside(element, by_id, field):
            tokens.append("inside_composer")
        cited.append(element)
    return tokens, cited


def _in_landmark(
    element: Element,
    after: Snapshot,
    by_id: dict[int, Element],
    mark: RuntimeId | NoLandmark | None,
    landmarks: Mapping[RuntimeId, Landmark | None] | None,
) -> list[ClaimToken]:
    """§7.1 ([V2.20]), #522 re-review: the sent field's nearest landmark as recorded when the
    content was typed, whether or not the field is still listed. Not recorded is
    `landmarks_unread`; `no_landmark` keeps the scope Document; otherwise the cited element must
    sit inside that landmark on `after`, by its ancestors or by the landmark map's chain, and a
    landmark that is gone is `outside_scope`."""
    if mark is None:
        return ["landmarks_unread"]
    if mark == "no_landmark":
        return []
    if all(e.runtime_id != mark for e in after.elements):
        return ["outside_scope"]
    if _inside(element, by_id, mark):
        return []
    seen: set[RuntimeId] = set()
    found = None if landmarks is None else landmarks.get(element.runtime_id)
    while found is not None and landmarks is not None and found.runtime_id not in seen:
        if found.runtime_id == mark:
            return []
        seen.add(found.runtime_id)
        found = landmarks.get(found.runtime_id)
    return ["outside_scope"]


def _window_facts(reports: Sequence[EffectReport] | None) -> list[ClaimToken]:
    """[V2.102] SC-08: a new window of the target process (`windows_changed`), a dialog outside
    the scope (`dialog_outside`) or another window read (`window_changed`) in any watch report
    since the dispatch means not proven; unread windows or no reports are `windows_unread`."""
    if reports is None:
        return ["windows_unread"]
    tokens: list[ClaimToken] = []
    for report in reports:
        if "windows" in report.unread:
            tokens.append("windows_unread")
        if "windows_changed" in report.tokens:
            tokens.append("windows_changed")
        if "unknown:window_changed" in report.tokens:
            tokens.append("window_changed")
        if report.dialog_scope == "outside":
            tokens.append("dialog_outside")
    return tokens


def _comparable(before: Snapshot, after: Snapshot, span: GoalSpan) -> list[ClaimToken]:
    """[V2.101]: what keeps the template from comparing the two reads is a token, never T1's
    raise: another window or process (`window_changed`), a clock stepped back
    (`clock_stepped_back`), a span with no text once folded (`too_short`)."""
    tokens: list[ClaimToken] = []
    other_pid = bool(before.pid and after.pid and before.pid != after.pid)
    if before.hwnd != after.hwnd or other_pid:
        tokens.append("window_changed")
    if after.taken_at < before.taken_at:
        tokens.append("clock_stepped_back")
    if not comparable(span.text):
        tokens.append("too_short")
    return tokens


def _composer(after: Snapshot, field: RuntimeId | None, filled: bool | None) -> list[ClaimToken]:
    """§3.3 rule 6: the sent field reads empty or is gone."""
    if field is None or all(e.runtime_id != field for e in after.elements):
        return []
    if filled is None:
        return ["composer_unreadable"]
    return ["composer_not_cleared"] if filled else []


def _earliest_record(records: Sequence[CommitRecord], subgoal: str) -> CommitRecord | None:
    """§3.3: the subgoal's first record that was dispatched (`acting` or `verified`), in the
    order written; several (an unknown outcome, then a second yes) never hide a duplicate."""
    dispatched = [r for r in records if r.subgoal == subgoal and r.phase in DISPATCHED]
    return dispatched[0] if dispatched else None


def _cut(snapshot: Snapshot, scope_document: RuntimeId, field: RuntimeId | None) -> Snapshot:
    """The snapshot cut to the scope Document, less the typed field's own subtree (the
    template's composer exclusion; T1's `excluding_anchor` widens it to the field's nearest
    container, which is the whole Document when the field sits directly in it)."""
    by_id = {e.id: e for e in snapshot.elements}
    kept = [
        e
        for e in snapshot.elements
        if _inside(e, by_id, scope_document) and not (field and _inside(e, by_id, field))
    ]
    return dataclasses.replace(snapshot, elements=kept, node_count=len(kept), handles=[])


def _template(
    element: Element, span: GoalSpan, before: Snapshot, now: Snapshot, scope_document: RuntimeId
) -> list[ClaimToken]:
    """§3.3 rules 4 and 5 for one cited element: v1's `Appeared(role = its role, name_pattern =
    the whole span, expected = 1)` within the scope Document (T1's folded full-string match,
    `name_matches`), evaluated by `t1.evaluate` unchanged from the record's before; its failure
    reason passes through. On a pass the cited element must be the one it matched: in T1's
    scope, new after the dispatch (`not_new`) and named the content (`no_match`). A template T1
    cannot build or evaluate, or a reason it never gave before, is `evaluate_failed`."""
    document = next((e for e in before.elements if e.runtime_id == scope_document), None)
    after_document = next((e for e in now.elements if e.runtime_id == scope_document), None)
    if document is None or after_document is None:  # not the Document the dispatch was made on
        return ["anchor_vanished"]
    try:
        within = Within(anchor_id=document.id)
        predicate = Appeared(role=element.role, name_pattern=span.text, within=within)
        verdict = t1.evaluate(predicate, before, now)
        if not verdict.holds:
            reason = str(verdict.evidence.get("reason"))
            return [strict_reason(reason)]
    except (ValueError, SteerError):
        return ["evaluate_failed"]
    was = {e.runtime_id for e in before.elements if e.runtime_id}
    if not element.runtime_id or element.runtime_id in was:
        return ["not_new"]
    scope = resolve_scope(now, Within(anchor_id=after_document.id))
    if element.id not in scope.ids or not name_matches(element.name, span.text, scoped=True):
        return ["no_match"]
    return []


@dataclass(frozen=True)
class _Proved:
    """What the whole-scope rule exempts: the scope Document, the typed text, the cited
    elements, and the sent field when it is back in its earlier empty state (SC-22)."""

    scope_document: RuntimeId
    span: GoalSpan
    cited: Sequence[Element]
    empty_field: RuntimeId | None


def _extra_effect(after: Snapshot, before: Snapshot, proved: _Proved) -> list[ClaimToken]:
    """[V2.94] (1), [V2.101] (1), #514: every named element of the scope Document that is new or
    changed since the record's before, wherever it sits, except the cited elements and their
    descendants named the typed text after folding whose role is on `EVIDENCE_ROLES` (the
    bubble's own text node; [V2.104]: any other equal-named role is an extra effect), and the sent
    field's subtree when it is back to its recorded empty state ([V2.102] SC-22). Changed counts
    a role, name or visibility change (SC-04); elements with no RuntimeId are counted by role,
    folded name and visibility on both sides of the scope Document, so an equal line before
    never hides a new one (SC-05). No word list."""
    by_id = {e.id: e for e in after.elements}
    own = {e.id for e in proved.cited}

    def exempt(element: Element) -> bool:
        return _exempt(element, by_id, own, proved)

    return new_named(after, before, proved.scope_document, exempt)


def new_named(
    after: Snapshot, before: Snapshot, scope_document: RuntimeId, exempt: Callable[[Element], bool]
) -> list[ClaimToken]:
    """The whole-scope rule's one definition (`_extra_effect`, and the send verdict per read of
    the hold): `extra_effect` when a named element of the scope Document on `after` that
    `exempt` does not cover is new or changed since `before` (see `_extra_effect`)."""
    now = _scoped(after, scope_document)
    was = _scoped(before, scope_document)
    old = {(e.runtime_id, _look(e)) for e in was if e.runtime_id}
    unkeyed = Counter(_look(e) for e in was if not e.runtime_id)
    for element in now:
        if not comparable(element.name) or exempt(element):
            continue
        if element.runtime_id:
            if (element.runtime_id, _look(element)) not in old:
                return ["extra_effect"]
            continue
        unkeyed[_look(element)] -= 1
        if unkeyed[_look(element)] < 0:
            return ["extra_effect"]
    return []


def _scoped(snapshot: Snapshot, scope_document: RuntimeId) -> list[Element]:
    by_id = {e.id: e for e in snapshot.elements}
    return [e for e in snapshot.elements if _inside(e, by_id, scope_document)]


def _look(element: Element) -> tuple[str, str, bool, bool]:
    """What a viewer sees of an element: role, folded name and whether it shows (SC-04)."""
    return (element.role, comparable(element.name), element.offscreen, element.has_area)


def _exempt(element: Element, by_id: Mapping[int, Element], own: set[int], proved: _Proved) -> bool:
    """A cited element, the empty composer's subtree (SC-22), and a descendant of a cited element
    named the typed text whose role is on the evidence allow-list ([V2.104], [V2.171] Q-B): an
    equal-named element of any other role does not qualify and is an extra effect."""
    if element.id in own:
        return True
    if proved.empty_field is not None and _inside(element, dict(by_id), proved.empty_field):
        return True
    if element.role not in EVIDENCE_ROLES:
        return False
    if not name_matches(element.name, proved.span.text, scoped=True):
        return False
    seen: set[int] = set()
    parent = element.parent_id
    while parent is not None and parent not in seen:
        if parent in own:
            return True
        seen.add(parent)
        found = by_id.get(parent)
        parent = None if found is None else found.parent_id
    return False


def _held_back(subgoal: SubgoalFacts) -> Withheld | None:
    """[V2.100] (2): a param one of whose words matches an input word, named by the input's
    source; typed or submitted words unread (None); [V2.94] (2): generated text typed."""
    words = {word for span in subgoal.params.values() for word in _tokens(span.text)}
    sources: tuple[tuple[Withheld, frozenset[str] | None], ...] = (
        ("typed_words", subgoal.typed_words),
        ("acted_words", subgoal.acted_words),
        ("submitted_words", subgoal.submitted_words),
    )
    for source, given in sources:
        inputs = {word for text in given or () for word in _tokens(text)}
        if any(_echoes(word, seen) for word in words for seen in inputs):
            return source
    if subgoal.typed_words is None:
        return "typed_words_unread"
    if subgoal.acted_words is None:
        return "acted_words_unread"
    if subgoal.submitted_words is None:
        return "submitted_words_unread"
    return "generated_text" if subgoal.generated_typed else None


def _echoes(word: str, seen: str) -> bool:
    """[V2.100] (2): equal after folding, or one word a prefix of the other ('run' typed,
    'running' shown). Both are folded by `_tokens`."""
    return word.startswith(seen) or seen.startswith(word)


def _standard(
    claim: Claim,
    after: Snapshot,
    subgoal: SubgoalFacts,
    *,
    scope_document: RuntimeId | None,
    landmarks: Mapping[RuntimeId, Landmark | None] | None,
) -> Checked:
    """§3.1, §3.2 without [V2.100]'s input words: the evidence count, the scope, each cited
    element's rules, then every param held by its own element in its own name, then the params'
    length."""
    if not claim.evidence:
        return Checked(None, ("evidence_missing",))
    if len(claim.evidence) > MAX_EVIDENCE:
        return Checked(None, ("too_much_evidence",))
    top = top_document(after)
    if scope_document is None:
        if top is None:
            return Checked(None, ("no_scope",))
        scope_document = top.runtime_id
    by_id = {e.id: e for e in after.elements}
    now = Observed(snapshot=after, landmarks=landmarks)
    controlled = _subtrees(after.elements, by_id, subgoal.controlled)
    fresh = _new_looks(subgoal.baseline, after)
    tokens: list[ClaimToken] = []
    admitted: list[Element] = []
    for eid in dict.fromkeys(claim.evidence):
        element = by_id.get(eid)
        if element is None:
            tokens.append("id_not_listed")
            continue
        if element.role == "Document" or not _inside(element, by_id, scope_document):
            tokens.append("outside_scope")  # a Document's name is the title, a window fact
            continue
        found = _element_tokens(element, now, subgoal, by_id, controlled, new=fresh)
        tokens.extend(found)
        if not found:
            admitted.append(element)
    words, partial = _word_tokens(admitted, subgoal.params)
    if tokens or words:
        partial = partial and not tokens
        return Checked(None, tuple(dict.fromkeys([*tokens, *words])), partial_match=partial)
    before = top_document(subgoal.baseline)
    replaced = top is not None and (before is None or before.runtime_id != top.runtime_id)
    signals: set[Signal] = {"new_top_document" if replaced else "in_delta"}
    if any(_inside(e, by_id, root) for e in admitted for root in subgoal.revealed_roots):
        signals.add("under_revealed")
    proof = Proof(claim, "standard", frozenset(signals), preexisting=False, action_id=None)
    selectable = frozenset(e.role for e in admitted if OPTION_CAPS & set(e.caps))
    return Checked(proof, (), selectable_cited=selectable)


def _element_tokens(  # noqa: PLR0913 - the element, its read and facts; keyword-only newness
    element: Element,
    now: Observed,
    subgoal: SubgoalFacts,
    by_id: dict[int, Element],
    controlled: frozenset[RuntimeId],
    *,
    new: frozenset[tuple[str, str]],
) -> list[ClaimToken]:
    """One in-scope cited element's rejections, in order: `not_in_delta` (`_new_looks`),
    `option_evidence`, `inside_field`, `under_suggestions` with each field-owned rule that fired,
    then `landmarks_unread`."""
    tokens: list[ClaimToken] = []
    if (element.role, comparable(element.name)) not in new:
        tokens.append("not_in_delta")
    if element.role == "ListItem" and (
        not now.snapshot.caps_read or OPTION_CAPS & set(element.caps)
    ):  # [V2.100] (3), [V2.101] (3): a choice offered, not content shown; unread caps fail closed
        tokens.append("option_evidence")
    owned: set[OwnedToken] = set()
    inside = False
    for field in subgoal.typed_fields:
        fired = field_owned(element, now, field, controlled=controlled)
        owned.update(fired)
        inside = inside or _inside(element, by_id, field) or "owned_by_parent" in fired
    if inside:
        tokens.append("inside_field")
    rules = [rule for rule in OWNED_ORDER if rule in owned]
    if rules or element.role in OWNING_ROLES or _under_role(element, by_id, OWNING_ROLES):
        tokens.append("under_suggestions")
    tokens.extend(rules)
    if "landmarks_unread" in owned or _unmapped(element, now, subgoal.typed_fields):
        tokens.append("landmarks_unread")
    return tokens


def _unmapped(element: Element, now: Observed, typed_fields: Sequence[RuntimeId]) -> bool:
    """CP-02, [V2.13], [V2.23]: a landmark map that lacks the cited element or a typed field
    shown on `now` was not read for them. Only with a typed field on `now` (none: nothing to
    own); a typed field gone from the page owns nothing and needs no landmark."""
    marks = now.landmarks
    shown = {e.runtime_id for e in now.snapshot.elements}
    fields = [f for f in typed_fields if f in shown]
    if marks is None or not fields:
        return False
    return element.runtime_id not in marks or any(f not in marks for f in fields)


def _new_looks(baseline: Snapshot, after: Snapshot) -> frozenset[tuple[str, str]]:
    """[V2.105] CR-07: newness by (role, folded name) as a multiset against the baseline: a look
    is new when `after` holds more copies of it than the baseline did (a second copy of a name
    that was there once is new), whatever the RuntimeIds; one that was there is never new."""
    was = Counter((e.role, comparable(e.name)) for e in baseline.elements)
    now = Counter((e.role, comparable(e.name)) for e in after.elements)
    return frozenset(look for look, count in now.items() if count > was[look])


def _word_tokens(
    admitted: Sequence[Element], params: Mapping[str, GoalSpan]
) -> tuple[list[ClaimToken], bool]:
    """[V2.88] L10, [V2.39], [V2.40], §3.1 rules 9 and 10, [V2.105] CR-06: each admitted
    element's own name equals some param after folding (the strict send's full-string match,
    `name_matches`; holding its words is not enough: 'No deals', 'Results for red shoes')
    (`words_missing`); every param is equalled by an element of its own (`param_unproven`, or
    `evidence_reused` when only sharing an element would cover them); no param is empty or one
    token under `MIN_TOKEN_CHARS` (`too_short`). Also whether the old words-held rule would have
    passed where equality failed (`Checked.partial_match`, record-only)."""
    holds = {
        e.id: {n for n, span in params.items() if name_matches(e.name, span.text, scoped=True)}
        for e in admitted
    }
    tokens: list[ClaimToken] = []
    if any(not held for held in holds.values()):
        tokens.append("words_missing")
    if _matched(holds) < len(params):
        covered = set().union(*holds.values())
        tokens.append("evidence_reused" if covered >= set(params) else "param_unproven")
    if any(_short(span.text) for span in params.values()):
        tokens.append("too_short")
    partial = bool(tokens) and not {"too_short"} & set(tokens) and _words_held(admitted, params)
    return tokens, partial


def _words_held(admitted: Sequence[Element], params: Mapping[str, GoalSpan]) -> bool:
    """The rule before [V2.105]: each param held, by words in one element's own name, by an
    element of its own."""
    words = {name: set(_tokens(span.text)) for name, span in params.items()}
    holds = {
        e.id: {n for n, w in words.items() if w and w <= set(_tokens(e.name))} for e in admitted
    }
    return all(holds.values()) and _matched(holds) == len(words)


def _short(text: str) -> bool:
    words = _tokens(text)
    return not words or (len(words) == 1 and len(words[0]) < MIN_TOKEN_CHARS)


def _matched(holds: Mapping[int, set[str]]) -> int:
    """The most params proven with one element each (a bipartite matching, augmenting paths;
    at most `MAX_EVIDENCE` elements)."""
    owner: dict[str, int] = {}

    def place(element: int, seen: set[str]) -> bool:
        for name in sorted(holds[element]):
            if name in seen:
                continue
            seen.add(name)
            if name not in owner or place(owner[name], seen):
                owner[name] = element
                return True
        return False

    return sum(place(element, set()) for element in holds)


def _subtrees(
    elements: Iterable[Element], by_id: dict[int, Element], roots: Sequence[RuntimeId]
) -> frozenset[RuntimeId]:
    """[V2.21] #9 rule 2: what a ControllerFor names (a list) owns its rows, its whole subtree."""
    return frozenset(
        e.runtime_id for e in elements if any(_inside(e, by_id, root) for root in roots)
    )


@stub(4)
def strict_reason(t1_reason: str) -> ClaimToken:
    """A T1 `Appeared` failure reason as the strict tier's reject token: passed through
    unchanged ([V2.17] item 7). A reason outside `T1_REASONS` raises ValueError."""
    for token in T1_REASONS:
        if token == t1_reason:
            return token
    raise ValueError("not a T1 Appeared failure reason")


def closes(commit: Commit, proof: Proof) -> ClaimToken | None:
    """Whether `proof` may close a subgoal of `commit`: a standard proof never closes a commit
    subgoal (`standard_only`, §7.1, §8.8); None when it may. A commit subgoal keeps its strict
    proof whatever it declares (§7.1), so any tier below strict fails closed the same way."""
    if commit != "none" and proof.tier != "strict":
        return "standard_only"
    return None
