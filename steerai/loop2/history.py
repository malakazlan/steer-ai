"""The history the controller sees, as typed records (§8.6; [V2.46], [V2.47], [V2.49]).

Every history entry is a record whose fields are closed tokens, the task's own subgoal ids and
params, and task handles this task issued. `render` is the one function that turns a record into
its line; no writer assembles a line by hand (a test checks that no other module formats one).
`record_ok` checks a record against the task's vocabulary (`Vocab`) and, as a backstop, its line
against the history grammar; the runner drops and counts a record that fails, and the controller
refuses one. No page or model text can be a field: names, values, titles and URLs have no field.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Literal, TypeGuard, get_args

from steerai.action.dispositions import Delivery
from steerai.action.execution import REFUSAL_DETAILS, RefusalDetail
from steerai.loop2.claims import ClaimToken
from steerai.loop2.consent import CommitToken
from steerai.loop2.consent import RefusalToken as StrictRefusal
from steerai.loop2.decision import MAX_SUBGOALS, Closes, ValidateToken, Verb
from steerai.loop2.query import EnterToken, RowId
from steerai.loop2.verify import ClaimCheck, ProofToken
from steerai.world.effects import EffectClass, Token

UIA_CONTROL_TYPES: Final = frozenset(
    {
        "AppBar", "Button", "Calendar", "CheckBox", "ComboBox", "Custom", "DataGrid", "DataItem",
        "Document", "Edit", "Group", "Header", "HeaderItem", "Hyperlink", "Image", "List",
        "ListItem", "MenuBar", "Menu", "MenuItem", "Pane", "ProgressBar", "RadioButton",
        "ScrollBar", "SemanticZoom", "Separator", "Slider", "Spinner", "SplitButton", "StatusBar",
        "Tab", "TabItem", "Table", "Text", "Thumb", "TitleBar", "ToolBar", "ToolTip", "Tree",
        "TreeItem", "Window",
    }
)  # fmt: skip
"""[V2.46]: the UIA control types by their programmatic names (`Element.role` comes from the
`UIA_*ControlTypeId` constants via `control_type_names`): the 41 documented at
https://learn.microsoft.com/en-us/windows/win32/winauto/uiauto-controltype-ids (50000-50040;
page dated 2025-07-14, read 2026-11-15)."""
LOG_ROLES: Final = frozenset({r.lower() for r in UIA_CONTROL_TYPES} | {"unknown"})
VERBS: Final = frozenset(get_args(Verb))
EFFECT_CLASSES: Final = frozenset(get_args(EffectClass))
EFFECT_TOKENS: Final = frozenset(get_args(Token))
"""The closed effect vocabularies: `unknown:<cause>` only with a cause the observer names."""
DELIVERIES: Final = frozenset(d.value for d in Delivery)
READ_BACK: Final = frozenset({"mismatch", "unread"})
ENTER_TOKENS: Final = frozenset(get_args(EnterToken))
ROWS: Final = frozenset(get_args(RowId))
MAX_LINE: Final = 256
RunnerRefusal = Literal[
    "field_not_empty",
    "focus_needs_field",
    "id_not_listed",
    "intake_insufficient",
    "not_delivered",
    "not_own_text",
    "press_not_at_focus",
    "press_target_changed",
    "press_target_gone",
    "repeat_send",
    "type_not_at_focus",
]
"""What the runner itself refuses (it imports `history`, so its Literal lives here)."""
PolicyRefusal = Literal["secure_field", "secure_unread", "text_changed"]
"""The type and risk rules' refusals (`loop.type_refusal`, `RiskVerdict.refusal`)."""
RunnerClaim = Literal[
    "evidence_reused", "kind_mismatch", "param_missing", "standard_only", "words_missing",
    "evidence_taken", "accepted",
]  # fmt: skip
"""The runner's own claim results: `_refused`'s refusals, and a param proof held (`accepted`)."""
Step4Claim = Literal["claims_ended", "not_settled"]
"""The runner's step 4 claim results: a subgoal's claims ended by the loop guard ([V2.103] Q14);
a content_present claim not judged on an unsettled listing ([V2.105] CR-06).
Apart from `RunnerClaim`, so step 3's legend and vocabulary pins stay as they are."""
PortDetail = Literal[
    # the act port's own refusals and results
    "port_error",
    "screen_changed_during_wait",
    "target_gone",
    "expand_needs_click",
    "control_expanded",
    "not_in_step",
    "commit_not_in_step",
    "shape",
    "text_missing",
    "focus_needs_field",
    "key_not_allowed",
    "not_own_text",
    "secure_unread",
    "wall_budget",
    "press_not_at_focus",
    # the input guard and the toggle guard
    "idle_unread",
    "not_armed",
    "toggle_limit",
    "second_toggle_refused",
    "second_toggle_uncertain",
    "settled_on_reread",
    # the tap check, the takeover and the switch (`interrupted`)
    "hands_on",
    "foreground_elevated",
    "tap_unreadable",
    "takeover",
    "other_steer_input",
    "killed",
    "monitor_lost",
    "session_locked",
    "generation",
]
"""[V2.67] D: every `detail` the act port, its guards and the switch put on an act result, on
top of the executors' (`execution.RefusalDetail`). Pinned to its producers by
`tests/action/test_refusal_details.py`; the type lives here because the history shows each as a
refusal cause (`Cause`), and `loop` imports this module."""
HiddenDetail = Literal[
    "focus_would_activate",
    "gate_unbound",
    "interrupted_before_send",
    "covered_before_send",
    "error_before_send",
]
"""[V2.122] SL-02: an act port detail the turn trace records as itself but the history never shows:
step 3's wording is frozen ([V2.108]: no new model-visible token), so the model reads it as
`refused:not_delivered`. Not a `Cause`, so `controller-15`'s legend does not name it. Packet c2d
O32, [V2.141] SA-13: the gated act's refusals (`gate_key`), step 4 only."""
HIDDEN_DETAILS: Final = frozenset(get_args(HiddenDetail))
Cause = RefusalDetail | PortDetail
"""[V2.85] (iv): the specific cause of a refused act, when code knows one: an executor's or the
act port's closed detail, shown as the refusal itself (`refused:expand_needs_click:<id>`) rather
than the broader `not_delivered`."""
ACT_CAUSES: Final = REFUSAL_DETAILS | frozenset(get_args(PortDetail))


def is_cause(detail: object) -> TypeGuard[Cause]:
    """The detail is one of the closed causes (`ACT_CAUSES`)."""
    return isinstance(detail, str) and detail in ACT_CAUSES


Step4Refusal = Literal[
    "before_not_ready",
    "commit_target_unnamed",
    "done_other_content",
    "suggestions_open",
    "in_state",
]
"""Packet 4c.4 D5, D8: the runner's own refusals before a step 4 ask: the page the record's
before would hold is not ready ([V2.102] SC-10, [V2.103] Q6, world), and an R2 or R3 target with
no name ([V2.93] Q2, a limit standing on the subgoal); 4c.4c2b: a done send key asked again
with other content ([V2.93] Q6, a limit with its own token); 4c.4c2c: a focus while the focused
field's suggestion list is open ([V2.125] FH-07, world), and a state verb whose target already
reads the wanted state ([V2.160] (9), world). Apart from `RunnerRefusal`, so step 3's
legend and vocabulary pins stay as they are."""
RefusalWord = (
    ValidateToken | RunnerRefusal | PolicyRefusal | StrictRefusal | CommitToken | Step4Refusal
)
"""#349: a refusal token, by the producers' own Literals ([V2.49]: an enum)."""
ClaimWord = ClaimCheck | ClaimToken | RunnerClaim | Step4Claim
"""#349: a claim result: the step 3 checks', step 4's tiers', and the runner's (both steps)."""
ProvenHow = Literal["claim", "send_verdict"] | ProofToken
"""How a subgoal was proven: a claim, the strict send verdict (step 4, [V2.171] Q-E: code proved
it, not a claim), or the auto proof's token."""


def _words(annotation: object) -> frozenset[str]:
    """Every string a (union of) Literal type allows."""
    out: set[str] = set()
    for arg in get_args(annotation):
        out |= {arg} if isinstance(arg, str) else _words(arg)
    return frozenset(out)


REFUSAL_TOKENS: Final = _words(RefusalWord)
STEP4_REFUSALS: Final = _words(Step4Refusal)
"""[V2.116] GR-17: the runner's step-4-only refusals, kept out of stage 1's declared sets."""
"""#347 re-review, #349: every refusal token a history line may carry (`Refused.token`)."""
CLAIM_RESULTS: Final = _words(ClaimWord)
"""Every claim result a history line may carry (`ClaimResult.result`)."""
PROVEN_HOW: Final = _words(ProvenHow)
"""Every way a subgoal may be proven (`Proven.how`)."""

WorldMove = Literal["page", "target", "focus"]


def log_role(role: str) -> str:
    """[V2.46]: the role as the history shows it: the control-type enum name, lowercased;
    `unknown` for anything else (an unknown id, a localized type, an ARIA role)."""
    return role.lower() if role in UIA_CONTROL_TYPES else "unknown"


@dataclass(frozen=True)
class LogEntry:
    """[V2.46], [V2.47]: one past action, as closed tokens and the target's task handle. No
    name and no text: a name in the history is page text that would follow the model to later
    pages. No claim result either: a claim result is always its own record."""

    verb: str
    handle: int | None
    """The target's task handle; None for an action with no target."""
    role: str
    """`log_role` of the target's control type."""
    subgoal: str | None
    param: str | None
    """For a type, the name of the param typed (never its text)."""
    delivery: str
    classes: tuple[str, ...]
    tokens: tuple[str, ...]
    read_back: str | None
    """`mismatch` or `unread` for a read-back verb whose read-back did not verify."""

    def token(self) -> str:
        """This record's history line (`render`)."""
        return render(self)


@dataclass(frozen=True)
class Refused:
    """A refusal: its token, and the refused element's task handle when there is one ([V2.47]
    (a)). `id_not_listed` never has one: the model's number may never have been issued."""

    token: RefusalWord | Cause
    handle: int | None = None


@dataclass(frozen=True)
class WorldMoved:
    """[V2.43] (2): the world moved after the observation the model saw: the page (a stale
    observation), the named target, or the focus, with that element's handle ([V2.47] (a))."""

    what: WorldMove
    handle: int | None = None


@dataclass(frozen=True)
class FocusMovedAfterPress:
    """[V2.43] (1), #298: after a Space or an Enter on a state-set element, the watch's after-read
    shows the focus off the target (an arrow key is exempt: it moves focus by design). The model
    sees it, with the target's handle; the outcome counts it."""

    handle: int | None = None


@dataclass(frozen=True)
class ClaimResult:
    """[V2.47] (b): a claim's result is its own record: a refusal token, `accepted` (one param's
    proof held, the subgoal not yet closed) or `standard_only`."""

    subgoal: str
    result: ClaimWord


@dataclass(frozen=True)
class Proven:
    """A subgoal proven, and how (`claim`, or the auto proof that closed it)."""

    subgoal: str
    how: ProvenHow


@dataclass(frozen=True)
class Entered:
    """[V2.21] #24: the Enter table's outcome token and the row that matched."""

    token: str
    row: str


@dataclass(frozen=True)
class LoadGuard:
    """[V2.31]: the load guard held the page before the decision."""


CLOSES: Final = frozenset(get_args(Closes))


@dataclass(frozen=True)
class RefusedShape:
    """[V2.69] Three, intake packet rev 5 §4: the subgoals of a refused first Decision, by
    position and closing kind, so the next intake turn can see what it declared (the prompt is
    rebuilt every turn). None: the last attempt did not parse. At most `MAX_SUBGOALS` kinds;
    `more` counts the rest."""

    closes: tuple[Closes, ...] | None
    more: int = 0


def refused_shape(closes: Sequence[Closes] | None) -> RefusedShape:
    """The record for a refused first Decision's declared kinds, cut at `MAX_SUBGOALS`."""
    if closes is None:
        return RefusedShape(None)
    return RefusedShape(tuple(closes[:MAX_SUBGOALS]), max(0, len(closes) - MAX_SUBGOALS))


HistoryRecord = (
    LogEntry
    | Refused
    | WorldMoved
    | FocusMovedAfterPress
    | ClaimResult
    | Proven
    | Entered
    | LoadGuard
    | RefusedShape
)
RECORD_TYPES: Final = (
    LogEntry,
    Refused,
    WorldMoved,
    FocusMovedAfterPress,
    ClaimResult,
    Proven,
    Entered,
    LoadGuard,
    RefusedShape,
)
_MOVED: Final[Mapping[str, str]] = {
    "page": "stale_observation",
    "target": "target_changed",
    "focus": "focus_lost",
}


def render(record: HistoryRecord) -> str:  # noqa: PLR0911 - one form per record kind
    """The one function that turns a history record into its line (§8.6)."""
    if isinstance(record, LogEntry):
        parts = [
            "act",
            record.verb,
            "-" if record.handle is None else str(record.handle),
            record.role,
            record.subgoal or "-",
            record.param or "-",
            record.delivery,
            ".".join(sorted(record.classes)) or "empty",
            ".".join(sorted(record.tokens)) or "none",
        ]
        if record.read_back is not None:
            parts.append(f"read_back_{record.read_back}")
        return ":".join(parts)
    if isinstance(record, Refused):
        return f"refused:{record.token}" + _slot(record.handle)
    if isinstance(record, FocusMovedAfterPress):
        return "focus_moved_after_press" + _slot(record.handle)
    if isinstance(record, WorldMoved):
        tail = "" if record.what == "page" else _slot(record.handle)
        return _MOVED[record.what] + tail
    if isinstance(record, ClaimResult):
        return f"claim:{record.subgoal}:{record.result}"
    if isinstance(record, Proven):
        return f"proven:{record.subgoal}:{record.how}"
    if isinstance(record, Entered):
        return f"enter:{record.token}:{record.row}"
    if isinstance(record, RefusedShape):
        return _shape_line(record)
    return "load_guard"


def _shape_line(record: RefusedShape) -> str:
    # `unparsed` is format-only (#472): the runner notes a shape only for a `rejected` error,
    # which is raised after a parse and always sets one; the grammar keeps the form closed.
    if record.closes is None:
        return "refused_shape:unparsed"
    if not record.closes:
        return "refused_shape:none"
    parts = [f"{n}={kind}" for n, kind in enumerate(record.closes, 1)]
    if record.more:
        parts.append(f"more={record.more}")
    return "refused_shape:" + ",".join(parts)


def _slot(handle: int | None) -> str:
    return "" if handle is None else f":{handle}"


@dataclass(frozen=True)
class Vocab:
    """[V2.47], [V2.49]: what a history record may name: the task's frozen subgoals (id to its
    params) and the task handles this task issued."""

    known: Mapping[str, frozenset[str]]
    issued: frozenset[int]


def _alt(words: frozenset[str]) -> str:
    return "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))


_H = r"[0-9]{1,9}"
_KIND = rf"[1-{MAX_SUBGOALS}]=(?:{_alt(CLOSES)})"
_ID = r"[a-z0-9_]{1,24}"
_CLS = _alt(EFFECT_CLASSES)
_TOK = _alt(EFFECT_TOKENS)


def history_grammar(subgoal: str, param: str) -> re.Pattern[str]:
    """[V2.47], #347 review: one form per kind of line, every token from its closed set (no
    shape check is left). A handle slot is digits only; `id_not_listed` has none. The subgoal
    and param slots are given: the model's own ids for the history (`GRAMMAR`), positions for
    the redacted trace (`POSITIONAL_GRAMMAR`, [V2.67] D)."""
    return re.compile(
        "|".join(
            (
                rf"act:(?:{_alt(VERBS)}):(?:{_H}|-):(?:{_alt(LOG_ROLES)}):(?:{subgoal})"
                rf":(?:{param}|-):(?:{_alt(DELIVERIES)}):(?:empty|(?:{_CLS})(?:\.(?:{_CLS}))*)"
                rf":(?:none|(?:{_TOK})(?:\.(?:{_TOK}))*)(?::read_back_(?:mismatch|unread))?",
                r"refused:id_not_listed",
                rf"refused:(?:{_alt((REFUSAL_TOKENS | ACT_CAUSES) - {'id_not_listed'})})(?::{_H})?",
                rf"(?:target_changed|focus_lost|focus_moved_after_press)(?::{_H})?",
                r"stale_observation",
                r"load_guard",
                rf"refused_shape:(?:unparsed|none|{_KIND}(?:,{_KIND}){{0,{MAX_SUBGOALS - 1}}}"
                r"(?:,more=[0-9]{1,3})?)",
                rf"enter:(?:{_alt(ENTER_TOKENS)}):(?:{_alt(ROWS)})",
                rf"claim:(?:{subgoal}):(?:{_alt(CLAIM_RESULTS)})",
                rf"proven:(?:{subgoal}):(?:{_alt(PROVEN_HOW)})",
            )
        )
    )


GRAMMAR: Final = history_grammar(_ID, _ID)
"""The history's backstop on `render`: subgoal ids and param names as the model wrote them."""
POSITIONAL_GRAMMAR: Final = history_grammar(r"s[0-9]{1,3}", r"param:[0-9]{1,3}")
"""[V2.67] D ruling (a): the redacted trace's lines, every model-chosen name replaced by its
position (`turn_trace.positional`): a raw subgoal id or param name fails it."""


def record_ok(record: HistoryRecord, vocab: Vocab) -> bool:
    """[V2.47], [V2.49]: the record may be shown. Every field is in its closed set, every
    subgoal id and param is the task's own, every handle is one this task issued, and the line
    `render` gives matches the grammar. A record that fails is dropped and counted by the
    runner and refused by the controller, never shown."""
    if not isinstance(record, RECORD_TYPES) or not _fields_ok(record, vocab):
        return False
    line = render(record)
    return len(line) <= MAX_LINE and GRAMMAR.fullmatch(line) is not None


def _handle_ok(handle: int | None, vocab: Vocab) -> bool:
    if handle is None:
        return True
    return not isinstance(handle, bool) and isinstance(handle, int) and handle in vocab.issued


def _fields_ok(record: HistoryRecord, vocab: Vocab) -> bool:  # noqa: PLR0911 - one rule per kind
    if isinstance(record, LogEntry):
        return _entry_ok(record, vocab)
    if isinstance(record, Refused):
        no_slot = record.token != "id_not_listed" or record.handle is None  # noqa: S105 - a refusal token
        return (
            (record.token in REFUSAL_TOKENS or record.token in ACT_CAUSES)
            and no_slot
            and _handle_ok(record.handle, vocab)
        )
    if isinstance(record, FocusMovedAfterPress):
        return _handle_ok(record.handle, vocab)
    if isinstance(record, WorldMoved):
        no_slot = record.what != "page" or record.handle is None
        return record.what in _MOVED and no_slot and _handle_ok(record.handle, vocab)
    if isinstance(record, ClaimResult):
        return record.subgoal in vocab.known and record.result in CLAIM_RESULTS
    if isinstance(record, Proven):
        return record.subgoal in vocab.known and record.how in PROVEN_HOW
    if isinstance(record, Entered):
        return record.token in ENTER_TOKENS and record.row in ROWS
    if isinstance(record, RefusedShape):
        return _shape_ok(record)
    return True


def _shape_ok(record: RefusedShape) -> bool:
    if record.closes is None:
        return record.more == 0
    full = len(record.closes) == MAX_SUBGOALS
    more_ok = not isinstance(record.more, bool) and record.more >= 0 and (full or not record.more)
    return len(record.closes) <= MAX_SUBGOALS and set(record.closes) <= CLOSES and more_ok


def _entry_ok(entry: LogEntry, vocab: Vocab) -> bool:
    sid, param = entry.subgoal, entry.param
    if sid is None or sid not in vocab.known:
        return False
    return (
        (param is None or param in vocab.known[sid])
        and _handle_ok(entry.handle, vocab)
        and entry.verb in VERBS
        and entry.role in LOG_ROLES
        and entry.delivery in DELIVERIES
        and set(entry.classes) <= EFFECT_CLASSES
        and set(entry.tokens) <= EFFECT_TOKENS
        and (entry.read_back is None or entry.read_back in READ_BACK)
    )
