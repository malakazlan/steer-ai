"""The query/commit classifier and the query outcomes (V2 §7.2, [V2.1], [V2.13], [V2.17] item 4;
probe #266).

The landmark facts come from `Observed.landmarks` ([V2.13]): each element's nearest landmark
ancestor. A missing map, a missing element or another landmark kind is never a search landmark,
so the query conditions fail closed and the action is a commit.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal

from steerai.loop2.form import form_facts
from steerai.loop2.task import Commit, GoalSpan, Subgoal
from steerai.orchestrator.contracts import Risk
from steerai.world.effects import (
    EffectReport,
    Observed,
    ValueFact,
    top_document,
    words_of_text,
)
from steerai.world.model import normalise_name

QueryOutcome = Literal["expected", "back_to_controller", "unexpected_effect"]
EnterToken = Literal["unexpected_effect", "unknown", "none", "no_carrier", "weak"]
RowId = Literal["1", "2", "3", "3b", "4", "5", "6", "7", "8", "9"]
"""The table's rows; `3b` is [V2.23]/[V2.24]'s out-of-scope dialog, right after row 3."""
FieldState = Literal["not_typed", "kept", "emptied", "gone", "unread"]
"""The typed field after the Enter or click: `not_typed` when no field typed under the subgoal
applies (row 2 is skipped), `gone` when it left the snapshot, `unread` when its value could not
be read."""
STRONG = frozenset({"navigated", "url_changed_in_place", "content_changed", "revealed"})
"""[V2.21] row 6's strong classes; an in-scope dialog beside them does not change the outcome."""
NEEDS_CARRIER = frozenset({"revealed", "content_changed"})
"""[V2.21], [V2.23] row 4: these without a carrier stop, but only when the URL did not change."""
URL_MOVED = frozenset({"navigated", "url_changed_in_place"})
"""[V2.23] row 7: the URL changed, so a missing carrier is `no_carrier`, not a stop."""
WEAK_CLASSES = frozenset({"none", "focus", "own_state", "own_value"})
"""[V2.21], [V2.23] row 8: `own_value` is weak (row 2 already took an emptied or unread field)."""
WEAK_TOKENS = frozenset(
    {"frame_changed", "title_only", "dismissed", "rerendered", "moved", "scrolled"}
)
"""[V2.21] row 8: `rerendered` only at element level (row 3 takes a replaced top Document)."""


@dataclass(frozen=True)
class EnterOutcome:
    """[V2.21] #24 one row of the table: what happens next, its token and the row that matched."""

    outcome: QueryOutcome
    token: EnterToken
    row: RowId

    @property
    def releases_key(self) -> bool:
        """The caution key is released only on row 9 (proven `none`); rows 5, 7 and 8 keep it
        consumed, so a re-send needs a fresh ask."""
        return self.row == ROW_NONE


ROW_NONE: Final = "9"
_STOP: Final = "unexpected_effect"
_BACK: Final = "back_to_controller"


@dataclass(frozen=True)
class SearchFacts:
    """What the latest observation says about the field an Enter or a click acts for."""

    searchbox: bool
    """The field's AriaRole is `searchbox`."""
    in_search_landmark: bool
    """The field sits under a LandmarkType Search ancestor."""
    secure_in_form: bool
    """[V2.30] (2): an element in the form has its secure flag set or unread."""
    risky_in_form: bool
    """[V2.30] (3): an element in the form gets the billing class or is raised to R3 by
    `deny_tier_of`. It does not detect a card-number input: nothing exposes an input's purpose."""


def search_landmark_of(observed: Observed, element: tuple[int, ...]) -> tuple[int, ...] | None:
    """The RuntimeId of `element`'s nearest landmark when that landmark is a Search landmark;
    None when it is another kind, when it has none, or when the fact was not observed."""
    if observed.landmarks is None:
        return None
    landmark = observed.landmarks.get(element)
    if landmark is None or landmark.kind != "search":
        return None
    return landmark.runtime_id


def search_facts(observed: Observed, field: tuple[int, ...]) -> SearchFacts:
    """The facts `field` is typed under, read from `observed` when Steer types into it. An unread
    AriaRole map or a missing entry is never a searchbox, and an unread landmark map is never a
    search landmark (#307 review, [V2.30] (4)); the form facts read a missing fact as inside the
    form ([V2.30] (1)). The form is scanned only for a query-class field (#314, [V2.32]): for any
    other field no submit of its text can be a query, so its form facts are not read and read as
    true."""
    roles = observed.aria_roles
    searchbox = roles is not None and roles.get(field) == "searchbox"
    in_landmark = search_landmark_of(observed, field) is not None
    secure, risky = form_facts(observed, field) if searchbox or in_landmark else (True, True)
    return SearchFacts(
        searchbox=searchbox,
        in_search_landmark=in_landmark,
        secure_in_form=secure,
        risky_in_form=risky,
    )


CommitText = Literal["subgoal", "span", "span_shared"]
"""[V2.106], [V2.108]: why a submit of a field's pending text is a commit's: the submit's own
subgoal declares any commit (`subgoal`), or the text's span is a send's (`span`), and a subgoal
with no commit has a param sharing it too (`span_shared`, counted on its own)."""
GuardRule = Literal["latched", "target_name"]
CommitGuard = CommitText | GuardRule
"""[V2.106], [V2.108], [V2.116]: why a send-text guard refused an action: a submit of a
commit's text (`CommitText`), the task's send-text latch, or the target-name rule."""
TEXT_VERBS: Final = frozenset({"type"})
"""[V2.116], [V2.118] (1): the verbs that carry text or a param into the page; each sets the
send-text latch when dispatched (`runner._Run._latch`; a test pins this set equal to the verbs
the prompt's schema lets carry text or a param)."""
OPTION_VERBS: Final = frozenset({"choose"})
"""[V2.122] SL-01: the verbs that carry a model-written option into the page; the target-name
rule reads the option as it reads the target's name (a test pins this set equal to the verbs
whose schema carries an option)."""
QUARANTINE_VERBS: Final = frozenset({"type", "focus", "scroll", "wait"})
"""[V2.108] (1), [V2.116]: the only acts allowed, at R0 or R1, while the send-text latch is set;
also the acts the target-name rule never reads (they activate nothing). `scroll` is not a step 3
or step 4 verb today (`validate` refuses it as a step limit), so it is listed but unreachable
until a step offers it."""


@dataclass(frozen=True)
class CommitScope:
    """[V2.106], [V2.108]: the task's frozen subgoals and the spans a send will transmit
    (`send_spans`), for the rules that keep a send's text from leaving by another route."""

    subgoals: tuple[Subgoal, ...] = ()
    sends: tuple[GoalSpan, ...] = ()


def send_spans(subgoals: Sequence[Subgoal], *, step: int) -> tuple[GoalSpan, ...]:
    """[V2.108]: the params of every subgoal declared as a send. Step 3 cannot tell a send's
    params apart, so all count; step 4 counts only the content param, a send with exactly one
    param (any other shape is refused at its declared send, `no_strict_shape`, and errs safe
    here: all its params count). Delete and pay params name a target and never count."""
    out: list[GoalSpan] = []
    for sub in subgoals:
        if sub.commit != "send":
            continue
        params = tuple(sub.params.values())
        out.extend(params if step != 4 or len(params) != 1 else params[:1])
    return tuple(out)


def folded(text: str) -> str:
    """Words as the echo guard compares them: NFKC, collapsed whitespace, case-folded."""
    return normalise_name(text).casefold()


def spans_shared(a: GoalSpan, b: GoalSpan) -> bool:
    """[V2.72] Two, #473 review: two params share a span when their ranges of the request
    overlap (one contains the other included) or their words are the same, folded (the same
    words at another place in the request)."""
    overlap = a.start < b.end and b.start < a.end
    return overlap or folded(a.text) == folded(b.text)


def is_send_text(span: GoalSpan | None, scope: CommitScope) -> bool:
    """[V2.108] (1): a pending text is a send's when its span shares a send span; generated
    text (no span) never is."""
    return span is not None and any(spans_shared(span, s) for s in scope.sends)


def commit_text(
    *, span: GoalSpan | None, subgoal: str, scope: CommitScope
) -> tuple[Commit, CommitText] | None:
    """[V2.106] as [V2.108] narrows it, one rule for steps 3 and 4: a submit of a field whose
    pending text has `span`, by an action under `subgoal`, is a commit's text when the span is
    a send's (`is_send_text`), whichever label the type or the submit used (by span, never by
    label alone), or when `subgoal` itself declares any commit. The commit kind is returned with
    the reason; None: neither holds. Never a query, so never R1. The act's own commit
    declaration is read first (#530 principal): `span_shared` only under a subgoal declaring no
    commit, so it counts the span rule's own cost."""
    own: Commit = next((s.commit for s in scope.subgoals if s.id == subgoal), "none")
    if own != "none":
        return own, "subgoal"
    if is_send_text(span, scope) and span is not None:
        shared = any(
            s.commit == "none" and any(spans_shared(span, p) for p in s.params.values())
            for s in scope.subgoals
        )
        return "send", "span_shared" if shared else "span"
    return None


def names_send(name: str, scope: CommitScope) -> bool:
    """[V2.108] (2): a target whose name holds every word of a send param (the observer's
    folded whole tokens): activating it may send that text ("ok 👍" still sends "ok")."""
    held = set(words_of_text(name))
    return any((words := set(words_of_text(s.text))) and words <= held for s in scope.sends)


def classify(*, field: SearchFacts, goal_span: bool, commit: Commit, deny_word: bool) -> Risk:
    """One submit of the field's text, by its Enter or by a submit click beside it ([V2.28] item
    5: decided by the field). R1 (a query) only when every §7.2 condition holds: a search field
    (searchbox or search landmark), goal-span text, commit `none`, no secure or payment field in
    the form, no deny word. Otherwise R2."""
    if not goal_span or commit != "none" or deny_word:
        return "R2"
    if field.secure_in_form or field.risky_in_form:
        return "R2"
    return "R1" if field.searchbox or field.in_search_landmark else "R2"


def field_state(before: ValueFact | None, after: ValueFact | None, *, present: bool) -> FieldState:
    """The typed field's state for row 2: `gone` when it is no longer in the snapshot, `unread`
    when either value was not read, `emptied` when it went from filled to empty, else `kept`."""
    if not present:
        return "gone"
    if before is None or after is None:
        return "unread"
    return "emptied" if before.filled and not after.filled else "kept"


def top_document_replaced(before: Observed, after: Observed) -> bool | None:
    """Row 3's fact: the top Document's RuntimeId changed; None when either has no top Document."""
    old, new = top_document(before.snapshot), top_document(after.snapshot)
    if old is None or new is None:
        return None
    return old.runtime_id != new.runtime_id


def query_outcome(  # noqa: PLR0911 - one return per row of the table
    report: EffectReport,
    *,
    text_carried: bool,
    typed_field: FieldState = "not_typed",
    top_replaced: bool | None = None,
) -> EnterOutcome:
    """[V2.21] #24 and [V2.22] #25: after a query or caution Enter, or a query or submit click,
    the first matching row wins. `text_carried` is the carrier (§7.1); `typed_field` the field
    typed under the subgoal (row 2); `top_replaced` whether the top Document was replaced
    (row 3). A fact the table needs and does not have is `unknown`, never a guess."""
    classes, tokens = report.classes, report.tokens
    if "windows_changed" in tokens:
        return EnterOutcome(_STOP, "unexpected_effect", "1")
    if typed_field == "emptied":
        return EnterOutcome(_STOP, "unexpected_effect", "2")
    if typed_field == "unread":
        return EnterOutcome(_BACK, "unknown", "2")
    third = _rows_3(report, top_replaced=top_replaced)
    if third is not None:
        return third
    if _row_4(report, text_carried=text_carried):
        return EnterOutcome(_STOP, "unexpected_effect", "4")
    if "unknown" in classes or (not classes and report.unread):
        return EnterOutcome(_BACK, "unknown", "5")
    if classes & STRONG and text_carried:
        return EnterOutcome("expected", "none", "6")
    if classes & URL_MOVED:
        return EnterOutcome(_BACK, "no_carrier", "7")
    if _weak_only(report):
        return EnterOutcome(_BACK, "weak", "8")
    if classes == frozenset({"none"}) and not tokens and not report.unread:
        return EnterOutcome(_BACK, "none", ROW_NONE)
    return EnterOutcome(_BACK, "unknown", "5")


def _rows_3(report: EffectReport, *, top_replaced: bool | None) -> EnterOutcome | None:
    """Row 3, a reload of the top Document, and row 3b ([V2.23], [V2.24]): a dialog outside the
    scope beside a strong class, read only from the observer's `dialog_scope`. A missing fact is
    `unknown`."""
    if "rerendered" in report.tokens and top_replaced is not False:
        if top_replaced is None:
            return EnterOutcome(_BACK, "unknown", "3")
        return EnterOutcome(_STOP, "unexpected_effect", "3")
    if "dialog_opened" in report.classes and report.classes & STRONG:
        if report.dialog_scope == "outside":
            return EnterOutcome(_STOP, "unexpected_effect", "3b")
        if report.dialog_scope is None:
            return EnterOutcome(_BACK, "unknown", "3b")
    return None


def _row_4(report: EffectReport, *, text_carried: bool) -> bool:
    """[V2.21], [V2.23] row 4, a stop: a dialog with no strong class, whatever the carrier and
    wherever it opened; content or a reveal with no carrier, only while the URL did not change.
    An out-of-scope dialog beside a strong class is row 3b, read from the observer's
    `dialog_scope` ([V2.24]), never inferred from other tokens."""
    classes = report.classes
    if "dialog_opened" in classes and not classes & STRONG:
        return True
    return bool(classes & NEEDS_CARRIER) and not text_carried and not classes & URL_MOVED


def _weak_only(report: EffectReport) -> bool:
    """Row 8: only weak signals, and at least one; nothing unread."""
    seen = (report.classes - {"none"}) | report.tokens
    weak = report.classes <= WEAK_CLASSES and report.tokens <= WEAK_TOKENS
    return bool(seen) and weak and not report.unread
