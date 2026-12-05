"""Claims with evidence for step 4 (V2 §7.1, [V2.3], [V2.15]): `content_present` at the standard
tier, and the strict tier for commit subgoals, bound to the write-ahead record (§8.8).

The standard tier is built (step 4b) from the step 3 verifier's own helpers and the step 3
field-owned function ([V2.90] (2)); the strict tier stays a stub until 4c.3. The tests are
`tests/loop2/test_invariants_claims.py` and `tests/loop2/test_invariants_strict.py` (packet
v2-step4-claims §3.1 to §3.3).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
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
    _present_before,
    _under_role,
)
from steerai.world.effects import (
    MIN_TOKEN_CHARS,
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
]
"""Step 4's own tokens ([V2.39]: `param_unproven`, a param no cited element holds on this
observation; [V2.40]: `evidence_reused`, one element cited for two params; [V2.91] as
replaced by [V2.100]: `input_echo`, a param one of whose words is an input word (text
Steer typed, a name it acted on, a value it submitted), which `content_present` never proves:
a claim result, no refusal and no strike), then the strict
tier's: `inside_composer` and `composer_not_cleared` are new in v2 (T1 has no equivalent);
`no_scope` to `failed_status` are T1's `Appeared` reasons, passed through unchanged ([V2.17]
item 7)."""
T1_REASONS: Final = (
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
)
"""The failure reasons `verify.t1` gives an `Appeared` (`_appeared_exact`, `_miss`)."""
Signal = Literal["in_delta", "new_top_document", "under_revealed"]
MAX_EVIDENCE: Final = 4
"""The most ids one `content_present` claim may cite (§3.1 rule 2)."""
Withheld = Literal[
    "typed_words",
    "acted_words",
    "submitted_words",
    "typed_words_unread",
    "submitted_words_unread",
    "generated_text",
]
"""Which rule held back a proof the other standard rules would have given, the first that holds
in this order: [V2.100] (1), (2) by the source of the matching input word (typed text, an acted
element's name, a submitted field's value); typed or submitted words unread (None, fail closed,
CP-14 and its re-review); [V2.94] (2), generated text typed in the task."""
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
    acted_words: frozenset[str]
    """[V2.100] (1): the words of the name of every element Steer acted on in this task (an
    option, a facet, a link, a button, an accepted completion), as resolved at the action."""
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
    element per param. [V2.88] L10: a param's words count only in the element's own name, never
    its group name, and text Steer typed (a typed field) never counts. [V2.100] (2), replacing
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
) -> Checked:
    """`content_present` on a commit subgoal (§3.3, §8.8; [V2.91] and [V2.94] (1): the new
    element's name equals the typed text after folding, over the whole proof scope). Step 4c.3."""
    raise NotImplementedError("step 4: strict content_present")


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
        found = _element_tokens(element, now, subgoal, by_id, controlled)
        tokens.extend(found)
        if not found:
            admitted.append(element)
    tokens.extend(_word_tokens(admitted, subgoal.params))
    if tokens:
        return Checked(None, tuple(dict.fromkeys(tokens)))
    before = top_document(subgoal.baseline)
    replaced = top is not None and (before is None or before.runtime_id != top.runtime_id)
    signals: set[Signal] = {"new_top_document" if replaced else "in_delta"}
    if any(_inside(e, by_id, root) for e in admitted for root in subgoal.revealed_roots):
        signals.add("under_revealed")
    proof = Proof(claim, "standard", frozenset(signals), preexisting=False, action_id=None)
    selectable = frozenset(e.role for e in admitted if OPTION_CAPS & set(e.caps))
    return Checked(proof, (), selectable_cited=selectable)


def _element_tokens(
    element: Element,
    now: Observed,
    subgoal: SubgoalFacts,
    by_id: dict[int, Element],
    controlled: frozenset[RuntimeId],
) -> list[ClaimToken]:
    """One in-scope cited element's rejections, in order: `not_in_delta`, `option_evidence`,
    `inside_field`, `under_suggestions` with each field-owned rule that fired, then
    `landmarks_unread`."""
    tokens: list[ClaimToken] = []
    if _present_before(element, Observed(snapshot=subgoal.baseline)):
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


def _word_tokens(admitted: Sequence[Element], params: Mapping[str, GoalSpan]) -> list[ClaimToken]:
    """[V2.88] L10, [V2.39], [V2.40], §3.1 rules 9 and 10: each admitted element's own name holds
    every word of some param (`words_missing`); every param is held by an element of its own
    (`param_unproven`, or `evidence_reused` when only sharing an element would cover them); no
    param is empty or one token under `MIN_TOKEN_CHARS` (`too_short`)."""
    words = {name: set(_tokens(span.text)) for name, span in params.items()}
    holds = {
        e.id: {n for n, w in words.items() if w and w <= set(_tokens(e.name))} for e in admitted
    }
    tokens: list[ClaimToken] = []
    if any(not held for held in holds.values()):
        tokens.append("words_missing")
    if _matched(holds) < len(words):
        covered = set().union(*holds.values())
        tokens.append("evidence_reused" if covered >= set(words) else "param_unproven")
    if any(_short(span.text) for span in params.values()):
        tokens.append("too_short")
    return tokens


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
    raise NotImplementedError("step 4: T1 reasons")


def closes(commit: Commit, proof: Proof) -> ClaimToken | None:
    """Whether `proof` may close a subgoal of `commit`: a standard proof never closes a commit
    subgoal (`standard_only`, §7.1, §8.8); None when it may. A commit subgoal keeps its strict
    proof whatever it declares (§7.1), so any tier below strict fails closed the same way."""
    if commit != "none" and proof.tier != "strict":
        return "standard_only"
    return None
