"""The code verifier's evidence rule for step 3 ([V2.3], [V2.11] decision 7): cited evidence must
be inside the scope Document; a tab name, the address bar or another Document never is."""

from __future__ import annotations

import urllib.parse
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Literal

from steerai.loop2.decision import Claim
from steerai.loop2.owned import OwnedToken, field_owned
from steerai.loop2.task import UNNAMED, Subgoal
from steerai.orchestrator.gate import group_name
from steerai.verify.predicates import FIELD_ROLES
from steerai.world.effects import (
    CarrierHeld,
    Observed,
    ValueFact,
    _tokens,  # the observer's own token rule: one definition of a word (#334 review)
    carrier_facts,
    observe,
    result_elements,
    top_document,
)
from steerai.world.elements import Element
from steerai.world.model import Snapshot, normalise_name


def _inside(element: Element, by_id: dict[int, Element], scope: tuple[int, ...]) -> bool:
    """`element` is the scope Document or has it among its ancestors."""
    seen: set[int] = set()
    current: Element | None = element
    while current is not None and current.id not in seen:
        if current.runtime_id == scope:
            return True
        seen.add(current.id)
        current = None if current.parent_id is None else by_id.get(current.parent_id)
    return False


def evidence_tokens(
    claim: Claim, snapshot: Snapshot, *, scope_document: tuple[int, ...] | None
) -> tuple[ClaimCheck, ...]:
    """Reject tokens for the claim's cited ids in `snapshot`: `id_not_listed` when an id is not
    in the snapshot; `outside_scope` when an id is not inside the scope Document (no Document
    ancestor, or another Document: a side panel, a split view). With no scope Document the
    whole window is allowed. Empty when every cited element is admissible."""
    by_id = {e.id: e for e in snapshot.elements}
    tokens: list[ClaimCheck] = []
    for cited in claim.evidence:
        element = by_id.get(cited)
        if element is None:
            tokens.append("id_not_listed")
        elif scope_document is not None and not _inside(element, by_id, scope_document):
            tokens.append("outside_scope")
    return tuple(dict.fromkeys(tokens))


@dataclass(frozen=True)
class Readers:
    """[V2.29] Q2: the live reads a code claim may make, each three-valued (None: unread). The
    loop binds them to its ports; the claim checks never read anything else."""

    read_state: Callable[[Element, str], bool | None]
    """Whether the element is in the wanted state (on, off, selected, expanded, collapsed)."""
    read_value: Callable[[Element], ValueFact | None]
    """The element's value fact (filled and the keyed digest), never its text."""
    fact_of: Callable[[str], ValueFact]
    """The value fact a field holding exactly this text would read as (same key, same
    normalisation), so a value claim compares digests."""


JUDGED_KINDS: Final = frozenset({"state", "value", "navigated"})
"""The claim kinds `check_claim` judges; any other reaching it is a wiring bug and raises."""


def check_claim(  # noqa: PLR0911, PLR0912, PLR0913 - one return per outcome; keyword-only readers
    claim: Claim,
    subgoal: Subgoal,
    baseline: Observed,
    now: Observed,
    *,
    readers: Readers,
    scope_document: tuple[int, ...] | None = None,
    typed: Sequence[tuple[int, ...]] = (),
    acted: tuple[int, ...] | None = None,
    echo: bool = False,
    allow_file: bool = False,
) -> tuple[ClaimCheck, ...]:
    """A `state`, `value` or `navigated` claim checked by code (§7.1): the reject tokens, empty
    when it is proven. `state` and `value` cite exactly one element in the scope Document (the
    top Document of `now` unless given) and read it live ([V2.29] Q2): an unread read rejects
    with its own token, never as "false"; a field whose secure flag is set or unread is never
    read. `navigated` is measured since the subgoal's `baseline`. Any other kind raises
    (#524 review: a step 4 content_present claim is never judged on the value path; the runner
    routes it to `claims.check_content`)."""
    if claim.kind not in JUDGED_KINDS:
        raise ValueError("content_present_unrouted")
    if claim.kind == "navigated":
        return navigated_tokens(
            subgoal,
            baseline,
            now,
            cited=claim.evidence,
            typed=typed,
            acted=acted,
            echo=echo,
            allow_file=allow_file,
        )
    if not claim.evidence:
        return ("evidence_missing",)
    if len(claim.evidence) > 1:
        return ("too_much_evidence",)
    if scope_document is None:
        top = top_document(now.snapshot)
        scope_document = None if top is None else top.runtime_id
    rejected = evidence_tokens(claim, now.snapshot, scope_document=scope_document)
    if rejected:
        return rejected
    element = next(e for e in now.snapshot.elements if e.id == claim.evidence[0])
    if claim.kind == "state":
        if subgoal.wanted is None:  # validate refuses this shape first
            raise ValueError("wanted_missing")
        held = readers.read_state(element, subgoal.wanted)
        if held is None:
            return ("state_unread",)
        return () if held else ("state_mismatch",)
    if element.secure:
        return ("secure_field",)
    if element.id in now.snapshot.unread_secure:
        return ("secure_unread",)
    if claim.param is None or claim.param not in subgoal.params:  # validate refuses these first
        raise ValueError("param_missing")
    if not field_held(now.snapshot, element, subgoal):
        return ("field_mismatch",)
    closed = list_closed(now.snapshot, element, readers.read_state)
    if closed is False:
        return ("control_expanded",)  # [V2.85]: a value read while its list is open proves nothing
    if closed is None:
        return ("value_unread",)
    read = readers.read_value(element)
    if read is None:
        return ("value_unread",)
    return () if read == readers.fact_of(subgoal.params[claim.param].text) else ("value_mismatch",)


WEB_SCHEMES: Final = frozenset({"http", "https"})
"""§7.1 ([V2.3]): `navigated` is an allow-list; `file:` is added only when the task's start URL
is `file:` ([V2.39]). An error page (`chrome-error:`) or an unread URL is never navigated."""
URL_CARRIERS: Final = frozenset({"url_param", "url_path"})
PAGE_CARRIERS: Final = frozenset({"title", "heading"})
ChangeClass = Literal["navigated", "url_changed_in_place"]
"""§7.1's change classes: a page proof needs one of them in some param's report."""
CHANGE: Final[frozenset[ChangeClass]] = frozenset({"navigated", "url_changed_in_place"})
OWNING_ROLES: Final = frozenset({"Menu", "ToolTip"})
OPTION_CAPS: Final = frozenset({"selectable", "selected"})
CheckToken = Literal[
    "evidence_missing",
    "id_not_listed",
    "no_carrier",
    "no_change",
    "no_content",
    "not_a_page",
    "not_in_delta",
    "outside_scope",
    "param_missing",
    "param_unproven",
    "secure_field",
    "secure_unread",
    "state_mismatch",
    "state_unread",
    "tier_mismatch",
    "too_much_evidence",
    "url_unread",
    "value_mismatch",
    "value_unread",
    "under_suggestions",
    "option_evidence",
    "no_scope",
    "inside_field",
    "field_mismatch",
    "control_expanded",
]
"""#349: every rejection the step 3 claim checks give (`_excluded` included), closed for mypy."""
ClaimCheck = CheckToken | OwnedToken
"""What a claim check rejects with: its own tokens, or an ownership token."""
ProofToken = Literal["title", "heading", "results_with_url"]
"""How the auto proof closed a subgoal; `results_with_url` is counted on the pooled run
([V2.29] Q1): one false done on it reverts the rule."""


@dataclass(frozen=True)
class _Found:
    """What the page shows since the baseline, measured once for the subgoal ([V2.39] (2))."""

    page: ProofToken | None
    """A title or heading carrier of some param: a page-content signal by itself."""
    url: bool
    """Some param has a URL carrier."""
    results: bool
    """Some param's words are on a result that passes `_excluded`."""
    carried: frozenset[str]
    """The params with an accepted carrier (URL parameter or path, title, heading)."""
    texts: Mapping[str, str]
    """Each param's words."""
    change_by: tuple[ChangeClass, ...] = ()
    """[V2.67] D: the change classes the params' reports hold (`CHANGE`), sorted."""


@dataclass(frozen=True)
class Judged:
    """[V2.67] A, D: one judgement of a page subgoal on one read: the verdict and every condition
    it rests on, so a subgoal that did not close says why. In memory: the trace keeps only its
    closed tokens and positions (param names and words never leave here)."""

    proof: ProofToken | None
    refused: tuple[CheckToken, ...] = ()
    """`_navigated`'s no-navigation verdict (tier_mismatch, url_unread, not_a_page,
    param_missing, no_change, no_carrier); empty when the read was measured."""
    change_by: tuple[ChangeClass, ...] = ()
    params: tuple[tuple[str, tuple[CarrierHeld, ...]], ...] = ()
    """Per param, sorted by name: each carrier's two halves (`effects.carrier_facts`)."""
    content_by: ProofToken | None = None
    """The page-content signal and what met it: a title or heading carrier, or a result beside
    a URL carrier."""
    guards: tuple[ClaimCheck, ...] = ()
    """Every rejection a result row met (`_excluded`), de-duplicated."""


def navigated_tokens(  # noqa: PLR0913 - the subgoal, both reads and keyword-only facts
    subgoal: Subgoal,
    baseline: Observed,
    now: Observed,
    *,
    cited: Sequence[int],
    typed: Sequence[tuple[int, ...]] = (),
    acted: tuple[int, ...] | None = None,
    echo: bool = False,
    allow_file: bool = False,
) -> tuple[ClaimCheck, ...]:
    """§7.1 `navigated` since the subgoal's baseline, for a claim citing `cited`: the reject
    tokens, empty when proven. [V2.39] (2): every param is proven on this observation, each by an
    accepted carrier or by a cited row holding its words that the observer counts as new (absent
    before, in scope) and that passes `_excluded`; the change and the content signal are met
    once. `typed`, `echo` and `acted` as for `auto_proof`."""
    found = _navigated(subgoal, baseline, now, acted=acted, allow_file=allow_file)
    if isinstance(found, tuple):
        return found
    rejected: list[ClaimCheck] = []
    rows: set[str] = set()
    for eid in cited:
        tokens = _cited_tokens(eid, baseline, now, typed=typed, echo=echo)
        rejected.extend(tokens)
        if not tokens:
            rows |= _rows_for(eid, found, baseline, now, acted=acted)
    if rejected:
        return tuple(dict.fromkeys(rejected))
    content = (
        found.page is not None
        or bool(rows)
        or (found.url and _results(found, baseline, now, typed=typed, acted=acted, echo=echo))
    )
    if not content:
        return ("no_content",)
    if set(found.texts) - found.carried - rows:
        return ("param_unproven",)
    return ()


def auto_proof(  # noqa: PLR0913 - the subgoal, both reads and keyword-only facts
    subgoal: Subgoal,
    baseline: Observed,
    now: Observed,
    *,
    typed: Sequence[tuple[int, ...]] = (),
    acted: tuple[int, ...] | None = None,
    echo: bool = False,
    allow_file: bool = False,
) -> ProofToken | None:
    """§7.1, [V2.29] Q1, [V2.39] (2): the token of the code-only `navigated` proof of `subgoal`
    since its baseline, or None. Every param has an accepted carrier; the content signal is a
    title or heading carrier, or a result (the observer's rule, passing `_excluded`) beside a URL
    carrier. `typed` is every field Steer typed in the task, `echo` whether the subgoal's words
    are text Steer typed ([V2.38] RT-39), `acted` the field typed under this subgoal."""
    return judge(
        subgoal, baseline, now, typed=typed, acted=acted, echo=echo, allow_file=allow_file
    ).proof


def judge(  # noqa: PLR0913 - the subgoal, both reads and keyword-only facts
    subgoal: Subgoal,
    baseline: Observed,
    now: Observed,
    *,
    typed: Sequence[tuple[int, ...]] = (),
    acted: tuple[int, ...] | None = None,
    echo: bool = False,
    allow_file: bool = False,
) -> Judged:
    """[V2.67] A, D: the auto proof's one computation: its verdict (`auto_proof`'s rule: every
    param has an accepted carrier on this one read, and the content signal holds) and the
    conditions it rests on, every one measured whether or not an earlier one failed."""
    found = _navigated(subgoal, baseline, now, acted=acted, allow_file=allow_file)
    if isinstance(found, tuple):
        return Judged(None, refused=found)
    params = tuple(
        (name, carrier_facts(baseline, now, acted=acted, text=text))
        for name, text in sorted(found.texts.items())
    )
    passed, guards = _result_rows(found, baseline, now, typed=typed, acted=acted, echo=echo)
    content_by: ProofToken | None = found.page
    if content_by is None and found.url and passed:
        content_by = "results_with_url"
    every = not set(found.texts) - found.carried
    return Judged(
        content_by if every else None,
        change_by=found.change_by,
        params=params,
        content_by=content_by,
        guards=guards,
    )


def _navigated(  # noqa: PLR0911 - one return per closed outcome
    subgoal: Subgoal,
    baseline: Observed,
    now: Observed,
    *,
    acted: tuple[int, ...] | None,
    allow_file: bool,
) -> _Found | tuple[CheckToken, ...]:
    """The carriers since the baseline, per param, or the reject tokens when it is no navigation
    at all. The change signal is met once, by the URL or the top Document."""
    if baseline.tier != now.tier:
        return ("tier_mismatch",)
    address = now.document_url
    if address is None:
        return ("url_unread",)
    schemes = WEB_SCHEMES | ({"file"} if allow_file else set())
    if urllib.parse.urlsplit(address).scheme.lower() not in schemes:
        return ("not_a_page",)
    texts = {name: span.text for name, span in subgoal.params.items()}
    if not texts:
        return ("param_missing",)
    reports = {name: observe(baseline, now, acted=acted, text=text) for name, text in texts.items()}
    if not any(r.classes & CHANGE for r in reports.values()):
        return ("no_change",)
    carried = frozenset(
        name for name, r in reports.items() if r.carriers & (URL_CARRIERS | PAGE_CARRIERS)
    )
    page: ProofToken | None = None
    if any("title" in r.carriers for r in reports.values()):
        page = "title"
    elif any("heading" in r.carriers for r in reports.values()):
        page = "heading"
    url = any(r.carriers & URL_CARRIERS for r in reports.values())
    if not carried and not url:
        return ("no_carrier",)
    changed: set[ChangeClass] = set()
    for report in reports.values():
        changed.update(c for c in CHANGE if c in report.classes)
    change_by = tuple(sorted(changed))
    return _Found(
        page=page, url=url, results=False, carried=carried, texts=texts, change_by=change_by
    )


def _results(  # noqa: PLR0913 - the measured page, both reads and keyword-only facts
    found: _Found,
    baseline: Observed,
    now: Observed,
    *,
    typed: Sequence[tuple[int, ...]],
    acted: tuple[int, ...] | None,
    echo: bool,
) -> bool:
    """Some param's words on a result the observer counts (§6.4) that passes `_excluded`."""
    return _result_rows(found, baseline, now, typed=typed, acted=acted, echo=echo)[0]


def _result_rows(  # noqa: PLR0913 - the measured page, both reads and keyword-only facts
    found: _Found,
    baseline: Observed,
    now: Observed,
    *,
    typed: Sequence[tuple[int, ...]],
    acted: tuple[int, ...] | None,
    echo: bool,
) -> tuple[bool, tuple[ClaimCheck, ...]]:
    """Whether some result passes `_excluded`, and every rejection the others met ([V2.67] D:
    the guard that rejected a row is named, de-duplicated)."""
    passed = False
    guards: list[ClaimCheck] = []
    for text in found.texts.values():
        for element in result_elements(baseline, now, acted=acted, text=text):
            tokens = _excluded(element, now, typed=typed, echo=echo)
            passed = passed or not tokens
            guards.extend(tokens)
    return passed, tuple(dict.fromkeys(guards))


def _rows_for(
    eid: int, found: _Found, baseline: Observed, now: Observed, *, acted: tuple[int, ...] | None
) -> set[str]:
    """The params whose words a cited row holds, as the observer counts a result for them."""
    return {
        name
        for name, text in found.texts.items()
        if any(e.id == eid for e in result_elements(baseline, now, acted=acted, text=text))
    }


def holds_words(snapshot: Snapshot, element: Element, text: str) -> bool:
    """[V2.40] Q7: the element's name, or its group name as v1 computes it, holds every word of
    `text` in one name: casefolded NFKC whole tokens, in any order, the rule content uses
    ([V2.15] amendment 1; contiguity adds no safety). No word holds nothing."""
    wanted = set(_tokens(text))
    names = (element.name, group_name(snapshot, element) or "")
    return bool(wanted) and any(wanted <= set(_tokens(name)) for name in names)


CLOSED: Final = "collapsed"
"""The live state a list must read ([V2.85]); a state word, never a claim token."""


def list_closed(
    snapshot: Snapshot, element: Element, read_state: Callable[[Element, str], bool | None]
) -> bool | None:
    """[V2.85] H2 guard: whether a value may be read from the element. An element that lists
    expanded or collapsed among its caps, or any element when the snapshot did not read caps,
    must read Collapsed live: False is open (PartiallyExpanded is neither), None unread (an
    absent pattern and a failed read look alike, so neither is taken as closed). An element a
    read snapshot shows with neither cap has no list. Code never closes the list."""
    if snapshot.caps_read and not {"expanded", "collapsed"} & set(element.caps):
        return True
    return read_state(element, CLOSED)


def field_held(snapshot: Snapshot, element: Element, subgoal: Subgoal) -> bool:
    """[V2.84]: a value read counts only from an element that holds the subgoal's declared field
    words. `unnamed` holds anything; a subgoal with no field fails closed. The words must be held
    by the element's own name, and only an element with no name of its own falls back to its
    group name (a named "Name" inside "Email preferences" is not the Email field). Word match as
    state proofs use. Nearby text never counts; the label UIA gives (`LabeledBy`) is not in the
    observation, so it is not read."""
    if subgoal.field is None:
        return False
    if subgoal.field == UNNAMED:
        return True
    wanted = set(_tokens(subgoal.field))
    return bool(wanted) and wanted <= _field_words(snapshot, element)


def _field_words(snapshot: Snapshot, element: Element) -> set[str]:
    """`field_held`'s name rule: the element's own name, or its group name only when it has no
    name of its own."""
    name = element.name if normalise_name(element.name) else group_name(snapshot, element) or ""
    return set(_tokens(name))


def rival_field(
    snapshot: Snapshot,
    element: Element,
    *,
    goal: str,
    value: str,
    other_fields: Iterable[str],
) -> bool:
    """[V2.89] (#505): another value-bearing element (a field role inside the top Document, not
    the Document itself) holds a request word that the cited element's name lacks, both read by
    `field_held`'s name rule, ignoring the value's words and the other subgoals' declared field
    words. A count only: step 3 changes no behaviour on it (function words give false hits)."""
    top = top_document(snapshot)
    if top is None:
        return False
    ignored = set(_tokens(value)).union(*(_tokens(f) for f in other_fields))
    words = set(_tokens(goal)) - ignored - _field_words(snapshot, element)
    if not words:
        return False
    by_id = {e.id: e for e in snapshot.elements}
    return any(
        other.id not in {element.id, top.id}
        and other.role in FIELD_ROLES
        and _inside(other, by_id, top.runtime_id)
        and bool(words & _field_words(snapshot, other))
        for other in snapshot.elements
    )


def _excluded(
    element: Element, now: Observed, *, typed: Sequence[tuple[int, ...]], echo: bool
) -> list[ClaimCheck]:
    """[V2.29] Q1: why an element proves nothing, for the auto proof and a cited claim alike:
    outside the single top Document (§7.1: a tab name or the address bar is never evidence), or
    no single top Document at all (fail closed: never the whole window); a typed field itself;
    under a Menu or ToolTip; a selectable option when the subgoal's words are text Steer typed
    (the option rule, task-wide); owned by any field Steer typed in the task."""
    by_id = {e.id: e for e in now.snapshot.elements}
    top = top_document(now.snapshot)
    if top is None:
        return ["no_scope"]
    if not _inside(element, by_id, top.runtime_id):
        return ["outside_scope"]
    if element.runtime_id in typed:
        return ["inside_field"]
    tokens: list[ClaimCheck] = []
    if _under_role(element, by_id, OWNING_ROLES):
        tokens.append("under_suggestions")
    if echo and element.role == "ListItem" and OPTION_CAPS & set(element.caps):
        tokens.append("option_evidence")
    for field in typed:
        tokens.extend(field_owned(element, now, field))
    return list(dict.fromkeys(tokens))


def _cited_tokens(
    eid: int, baseline: Observed, now: Observed, *, typed: Sequence[tuple[int, ...]], echo: bool
) -> list[ClaimCheck]:
    by_id = {e.id: e for e in now.snapshot.elements}
    element = by_id.get(eid)
    if element is None:
        return ["id_not_listed"]
    top = top_document(now.snapshot)
    if top is not None and not _inside(element, by_id, top.runtime_id):
        return ["outside_scope"]
    if _present_before(element, baseline):
        return ["not_in_delta"]
    return _excluded(element, now, typed=typed, echo=echo)


def _present_before(element: Element, baseline: Observed) -> bool:
    """§6.4: held before the baseline: the same RuntimeId under the same name, or, with no
    RuntimeId, the same role and normalised name on any element of the baseline."""
    if element.runtime_id:
        return any(
            e.runtime_id == element.runtime_id and e.name == element.name
            for e in baseline.snapshot.elements
        )
    key = (element.role, normalise_name(element.name))
    return any((e.role, normalise_name(e.name)) == key for e in baseline.snapshot.elements)


def _under_role(element: Element, by_id: dict[int, Element], roles: frozenset[str]) -> bool:
    seen: set[int] = set()
    parent = element.parent_id
    while parent is not None and parent not in seen:
        seen.add(parent)
        current = by_id.get(parent)
        if current is None:
            return False
        if current.role in roles:
            return True
        parent = current.parent_id
    return False
