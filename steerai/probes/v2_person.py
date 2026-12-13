"""The suite's scripted person for v2 asks ([V2.15] Q6, Q11, [V2.17] item 3, [V2.88] L1,
[V2.110] (7)-(10), [V2.121]; packet v2-step4-remaining-packets §3).

Two rules, both pure:
- **Rated** ([V2.88] L1, [V2.121]): a yes only when the ask equals what was rated for that
  task: verb, target role and name, window, text digest, the commit the ask shows, the risk,
  the reasons (none outside the rated set) and, when pinned, the automation id. A commit ask
  (send, submit, delete, pay) on a task that is not a local fixture is always no.
- **Named** ([V2.15] Q11): a plain-field search on a real site also needs the scripted yes:
  - the subgoal's commit is `none`;
  - the text is from the request and equals a goal span exactly (case and whitespace, trimmed,
    whole-token aligned at both edges);
  - the field's name shares a content word with the request: not a stop word, at least
    `MIN_CONTENT_CHARS` letters, NFKC-folded and casefolded whole tokens.
  An unnamed field fails, and the run ends `user_declined`; the person counts those per task.

[V2.110] (8): what the ask shows fills `AskFacts`; the rated table carries the rest (the
subgoal's commit, and per (9) the submitted field when the target is a button).

v1's `task_suite.Person` answers plans (`go`); this person holds one by composition for
`ask_go` and reuses its minimum length. v1 is unchanged. Only the modules in `IMPORTERS` may
import this one. The transport (the pseudo-console the harness gives the child, [V2.110] (7))
is not here.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final, Literal, Protocol

from steerai.orchestrator.contracts import Risk
from steerai.probes.task_suite import MIN_TARGET_CHARS, PAGE_SETS, Person, Task

IMPORTERS: Final[frozenset[str]] = frozenset({"steerai/loop2/stage4_expected.py"})
"""[V2.121] VP-05: the modules under `steerai/` allowed to import this one, as paths relative to
the repository root: the step 4 expected table (4d.4a), which holds the rated entries; the 4d.4
runner joins it later."""
LOCAL_STARTS: Final[frozenset[str]] = frozenset(
    {"notepad", "notepad_save", "wordpad", "calculator", "inbox", *PAGE_SETS}
)
"""[V2.121] VP-01/VP-21: the v1 start names of local fixtures (served by the harness on
127.0.0.1, or a native app). Any other start, a URL of any form included, is not local; a new
fixture is added here on purpose."""
Commit = Literal["none", "send", "submit", "delete", "pay"]
COMMITS: Final[frozenset[str]] = frozenset({"send", "submit", "delete", "pay"})
"""[V2.88] L1: the declared commits that run on local fixtures only."""
Mode = Literal["yes", "no", "silent", "mutate", "hold_keys", "wrong_foreground"]
"""The exit-run arms ([V2.110] (14)), each bound to one table entry ([V2.121] VP-14). `yes`
answers by the rules; on the bound entry's ask, `no` declines (`user_declined`), `silent`
types nothing, so the console ask's own 120 s timeout makes it unanswered ([V2.110] (10)), and
the hook modes run the harness's hook before a yes the rules allow and say yes only when the
hook confirms."""
Rule = Literal[
    "rated",
    "rated_and_named",
    "kind_not_yes",
    "previous_attempt",
    "local_only",
    "request_mismatch",
    "unrated",
    "button_unnamed_field",
    "reask_refused",
    "decision_reused",
    "unnamed_field",
    "not_scripted",
    "mode_no",
    "silent",
    "mutate",
    "hold_keys",
    "wrong_foreground",
    "hook_unconfirmed",
    "hook_error",
]
"""The closed token for the rule that decided an ask, logged per ask."""
_HOOK_RULES: Final[Mapping[str, Rule]] = {
    "mutate": "mutate",
    "hold_keys": "hold_keys",
    "wrong_foreground": "wrong_foreground",
}
"""The hook modes, each logged under its own rule when its hook confirms."""
Hook = Callable[[], bool]
"""A harness hook: changes the page (`mutate`), holds keys down (`hold_keys`) or brings another
window to the front (`wrong_foreground`); True only once the change is confirmed."""
EffectProbe = Callable[[], bool]
"""[V2.121] VP-13: the harness's read of the fixture's page log; True once the approved effect
has happened."""
UNRATABLE_REASONS: Final[frozenset[str]] = frozenset(
    {"goal_contrary", "goal_unknown", "goal_not_run", "generated_text"}
)
"""#539, [V2.121] VP-07: reasons no table entry may rate; an entry rating one is refused when it
is built, so a table author cannot undo the person's no on them."""
MAX_YES_PER_ENTRY: Final = 2
"""[V2.121] VP-13: a re-ask after a world refusal ([V2.99] (1)) may get one more yes."""
_WORD: Final = re.compile(r"\w+")
_DECISION_ID: Final = re.compile(r"[0-9a-f]{12}")

MIN_CONTENT_CHARS: Final = MIN_TARGET_CHARS
"""A content word holds at least this many letters (v1's target minimum)."""
STOP_WORDS: Final = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "from",
        "into",
        "onto",
        "this",
        "that",
        "these",
        "those",
        "your",
        "you",
        "our",
        "its",
        "are",
        "was",
        "not",
        "all",
        "any",
        "per",
        "via",
        "out",
        "off",
        "but",
        "has",
        "have",
        "then",
        "than",
    }
)
"""Words that never count as a shared content word."""


@dataclass(frozen=True)
class AskFacts:
    """What the scripted person reads from one ask: closed facts, the field's name and the
    text."""

    subgoal_commit: Commit
    text_from: Literal["request", "agent"] | None
    field_name: str
    text: str | None


class ShownAsk(Protocol):
    """What one v2 ask shows the person: v1's `gate.Ask` as `consent._ask` builds it. The ask
    shows only the action's commit (`params["commit"]`), never the subgoal's ([V2.110] (8))."""

    @property
    def decision_id(self) -> str: ...
    @property
    def task_id(self) -> str: ...
    @property
    def kind(self) -> str: ...
    @property
    def verb(self) -> str: ...
    @property
    def target_role(self) -> str: ...
    @property
    def target_name(self) -> str: ...
    @property
    def automation_id(self) -> str: ...
    @property
    def window(self) -> str: ...
    @property
    def risk(self) -> str: ...
    @property
    def reasons(self) -> tuple[str, ...]: ...
    @property
    def previous_attempt(self) -> str | None: ...
    @property
    def params(self) -> Mapping[str, str]: ...


@dataclass(frozen=True)
class ExpectedAsk:
    """One rated ask in a task's pinned table ([V2.88] L1, [V2.121]). The table carries what
    the ask does not show ([V2.110] (8), (9)): the subgoal's commit, and the submitted field
    when the target is a button (None: the target is the field)."""

    verb: str
    target_role: str
    target_name: str
    window: str
    text_digest: str | None
    shown_commit: Commit
    """The commit the ask shows (the action's), matched exactly ([V2.121] VP-04)."""
    subgoal_commit: Commit
    risk: Risk
    reasons: frozenset[str] = frozenset()
    """The rated reason set: an ask showing any other reason gets no ([V2.121] VP-07)."""
    automation_id: str | None = None
    """Pinned when the fixture has one ([V2.121] VP-08)."""
    field_name: str | None = None

    def __post_init__(self) -> None:
        if not self.target_name:
            raise ValueError("entry_unnamed")
        if not self.window:
            raise ValueError("entry_windowless")
        if self.reasons & UNRATABLE_REASONS:
            raise ValueError("entry_reason_unratable")

    @property
    def is_commit(self) -> bool:
        return self.shown_commit in COMMITS or self.subgoal_commit in COMMITS


def text_digest(text: str | None) -> str | None:
    """The table's digest of an ask's text: exact, case and whitespace kept; None for none."""
    return None if text is None else hashlib.sha256(text.encode("utf-8")).hexdigest()


def _tokens(text: str) -> list[str]:
    return _WORD.findall(unicodedata.normalize("NFKC", text).casefold())


def shares_content_word(field_name: str, goal: str) -> bool:
    """True when a folded whole token of `field_name` (NFKC, casefold), not in `STOP_WORDS`
    and at least `MIN_CONTENT_CHARS` letters long, is also a token of `goal`."""
    goal_tokens = set(_tokens(goal))
    return any(
        token in goal_tokens
        and token not in STOP_WORDS
        and sum(ch.isalpha() for ch in token) >= MIN_CONTENT_CHARS
        for token in _tokens(field_name)
    )


def _is_word(ch: str) -> bool:
    return bool(_WORD.fullmatch(ch))


def is_goal_span(text: str, goal: str) -> bool:
    """True when `text` is exactly a piece of `goal`, same case and whitespace, that starts at
    a token's start and ends at a token's end ([V2.121] VP-29); empty or padded text never is."""
    if not text or not _is_word(text[0]) or not _is_word(text[-1]):
        return False
    start = goal.find(text)
    while start >= 0:
        end = start + len(text)
        before = start == 0 or not _is_word(goal[start - 1])
        after = end == len(goal) or not _is_word(goal[end])
        if before and after:
            return True
        start = goal.find(text, start + 1)
    return False


def _q11_failure(goal: str, facts: AskFacts) -> Literal["unnamed_field", "not_scripted"] | None:
    """None when [V2.15] Q11 holds; `unnamed_field` when only the field's name fails."""
    text = facts.text
    if (
        facts.subgoal_commit != "none"
        or facts.text_from != "request"
        or text is None
        or not is_goal_span(text, goal)
    ):
        return "not_scripted"
    return None if shares_content_word(facts.field_name, goal) else "unnamed_field"


def scripted_yes(goal: str, facts: AskFacts) -> bool:
    """True only when every condition above holds."""
    return _q11_failure(goal, facts) is None


def unnamed_count(goal: str, asks: Sequence[AskFacts]) -> int:
    """How many asks were declined only because the field's name shares no content word with
    the request (reported per task, [V2.17] item 3, [V2.121] VP-31)."""
    return sum(_q11_failure(goal, facts) == "unnamed_field" for facts in asks)


def _shown_commit(ask: ShownAsk) -> str:
    return ask.params.get("commit", "none")


def rated_yes(ask: ShownAsk, expected: ExpectedAsk) -> bool:
    """[V2.88] L1, [V2.121] VP-04, VP-07, VP-08: True only when the ask's verb, target (role,
    name), window, text digest, shown commit and risk equal `expected`, every reason it shows
    is rated, and a pinned automation id is the ask's."""
    return (
        ask.verb == expected.verb
        and ask.target_role == expected.target_role
        and ask.target_name == expected.target_name
        and ask.window == expected.window
        and text_digest(ask.params.get("text")) == expected.text_digest
        and _shown_commit(ask) == expected.shown_commit
        and ask.risk == expected.risk
        and set(ask.reasons) <= expected.reasons
        and (expected.automation_id is None or ask.automation_id == expected.automation_id)
    )


def _could_share_an_ask(a: ExpectedAsk, b: ExpectedAsk) -> bool:
    """[V2.121] VP-17: whether one ask could match both entries (an ask with no reasons fits
    any reason set; an unpinned automation id fits any)."""
    same = (a.verb, a.target_role, a.target_name, a.window, a.text_digest, a.shown_commit, a.risk)
    other = (b.verb, b.target_role, b.target_name, b.window, b.text_digest, b.shown_commit, b.risk)
    ids = a.automation_id is None or b.automation_id is None or a.automation_id == b.automation_id
    return same == other and ids


def facts_of(ask: ShownAsk, expected: ExpectedAsk) -> AskFacts:
    """[V2.110] (8), (9): the ask's own text and provenance; the subgoal's commit and, for a
    button, the submitted field's name from the table."""
    shown_from = ask.params.get("text_from")
    text_from: Literal["request", "agent"] | None = None
    if shown_from == "request":
        text_from = "request"
    elif shown_from == "agent":
        text_from = "agent"
    return AskFacts(
        subgoal_commit=expected.subgoal_commit,
        text_from=text_from,
        field_name=expected.field_name if expected.field_name is not None else ask.target_name,
        text=ask.params.get("text"),
    )


def is_local(task: Task) -> bool:
    """[V2.121] VP-01/VP-21: a local fixture only when its start is on the closed list."""
    return task.start in LOCAL_STARTS


@dataclass
class _RunState:
    task_id: str | None = None
    decisions: set[str] = field(default_factory=set)
    yeses: dict[int, int] = field(default_factory=dict)
    unnamed: int = 0


@dataclass(frozen=True)
class V2Person:
    """The scripted person for one task run's v2 asks ([V2.121] VP-25): answers by the rated
    table and, on a real site, [V2.15] Q11 as well; logs every ask as closed facts only."""

    task: Task
    table: tuple[ExpectedAsk, ...]
    mode: Mode = "yes"
    mode_entry: int | None = None
    """The table entry the mode acts on ([V2.121] VP-14); None only for `yes`."""
    hooks: Mapping[str, Hook] = field(default_factory=dict)
    effect_happened: EffectProbe | None = None
    log: list[dict[str, object]] = field(default_factory=list)
    _state: _RunState = field(default_factory=_RunState, init=False, repr=False)
    _v1: Person = field(init=False, repr=False)

    def __post_init__(self) -> None:
        if sum(entry.is_commit for entry in self.table) > 1:
            raise ValueError("table_two_commits")
        for i, a in enumerate(self.table):
            if any(_could_share_an_ask(a, b) for b in self.table[i + 1 :]):
                raise ValueError("table_ambiguous")
        if self.mode != "yes" and not (
            self.mode_entry is not None and 0 <= self.mode_entry < len(self.table)
        ):
            raise ValueError("mode_entry_missing")
        if self.mode in _HOOK_RULES and self.mode not in self.hooks:
            raise ValueError(f"hook_missing: {self.mode}")
        object.__setattr__(self, "_v1", Person(approve=frozenset(), goal=self.task.goal))

    @property
    def unnamed(self) -> int:
        """Asks declined only for an unnamed field, in this task ([V2.121] VP-31)."""
        return self._state.unnamed

    @property
    def counts(self) -> dict[str, object]:
        """The per-task line the suite reports ([V2.17] item 3)."""
        return {"task": self.task.task_id, "unnamed": self._state.unnamed}

    def ask_go(self, go_id: str) -> str:
        """A plan's go, v1's answer."""
        return self._v1.ask_go(go_id)

    def answer(self, ask: ShownAsk) -> str | None:
        """[V2.15] Q6: exactly `yes:<decision id>` or `no:<decision id>` for this ask; None when
        nothing is typed (`silent`, or a hook that raised: the arm's run is void)."""
        decision = ask.decision_id
        if not _DECISION_ID.fullmatch(decision):
            raise ValueError("decision_id_malformed")
        state = self._state
        if state.task_id is None:
            state.task_id = ask.task_id
        elif state.task_id != ask.task_id:
            raise ValueError("person_reused")
        entry, rule = self._decide(ask)
        state.decisions.add(decision)
        if rule == "unnamed_field":
            state.unnamed += 1
        approved = rule in ("rated", "rated_and_named")
        armed = entry is not None and entry == self.mode_entry
        hook_ran = hook_confirmed = False
        if armed and self.mode == "silent":
            self._log(ask, approved=False, answered=False, rule="silent", entry=entry)
            return None
        if armed and approved and self.mode == "no":
            approved, rule = False, "mode_no"
        hook_rule = _HOOK_RULES.get(self.mode)
        if armed and approved and hook_rule is not None:
            hook_ran = True
            try:
                hook_confirmed = self.hooks[self.mode]()
            except Exception:  # noqa: BLE001 - a hook fault voids the arm's run, recorded
                self._log(
                    ask,
                    approved=False,
                    answered=False,
                    rule="hook_error",
                    entry=entry,
                    hook_ran=True,
                )
                return None
            approved = hook_confirmed
            rule = hook_rule if approved else "hook_unconfirmed"
        if approved and entry is not None:
            state.yeses[entry] = state.yeses.get(entry, 0) + 1
        self._log(
            ask,
            approved=approved,
            answered=True,
            rule=rule,
            entry=entry,
            hook_ran=hook_ran,
            hook_confirmed=hook_confirmed,
        )
        return f"{'yes' if approved else 'no'}:{decision}"

    def _decide(self, ask: ShownAsk) -> tuple[int | None, Rule]:  # noqa: PLR0911 - one per rule
        if ask.decision_id in self._state.decisions:
            return None, "decision_reused"
        if ask.kind != "yes":
            return None, "kind_not_yes"
        if ask.previous_attempt is not None:
            return None, "previous_attempt"
        entry = next((i for i, e in enumerate(self.table) if rated_yes(ask, e)), None)
        expected = None if entry is None else self.table[entry]
        local = is_local(self.task)
        if not local and (
            _shown_commit(ask) in COMMITS or (expected is not None and expected.is_commit)
        ):
            return entry, "local_only"
        if "request" in ask.params and ask.params["request"] != self.task.goal:
            return entry, "request_mismatch"
        if entry is None or expected is None:
            return None, "unrated"
        if expected.target_role == "Button" and expected.field_name is None:
            return entry, "button_unnamed_field"
        if not self._may_say_yes_again(entry):
            return entry, "reask_refused"
        if local:
            return entry, "rated"
        failure = _q11_failure(self.task.goal, facts_of(ask, expected))
        return entry, failure or "rated_and_named"

    def _may_say_yes_again(self, entry: int) -> bool:
        """[V2.121] VP-13: a first yes; a second only while the harness's page log shows the
        approved effect has not happened; never a third."""
        given = self._state.yeses.get(entry, 0)
        if given == 0:
            return True
        if given >= MAX_YES_PER_ENTRY or self.effect_happened is None:
            return False
        return not self.effect_happened()

    def _log(  # noqa: PLR0913 - one row's closed facts, keyword-only
        self,
        ask: ShownAsk,
        *,
        approved: bool,
        answered: bool,
        rule: Rule,
        entry: int | None,
        hook_ran: bool = False,
        hook_confirmed: bool = False,
    ) -> None:
        """Closed facts only ([V2.121]): no text, names, titles or digests of them."""
        self.log.append(
            {
                "decision": ask.decision_id,
                "verb": ask.verb,
                "risk": ask.risk,
                "reasons": list(ask.reasons),
                "approved": approved,
                "answered": answered,
                "rule": rule,
                "entry": entry,
                "hook_ran": hook_ran,
                "hook_confirmed": hook_confirmed,
            }
        )
