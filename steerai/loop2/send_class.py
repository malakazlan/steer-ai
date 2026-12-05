"""[V2.116] GR-07, [V2.118] (5): which of v1's deny words are the send class.

A declared send's target may carry a deny raise only from the send class (send, reply, post);
any other raise on it (forward, share, submit, confirm, a delete or pay word, a control, consent
or billing word, a price) conflicts with the send. Read-only over v1's own tables: the helper
removes the send-class words from exactly the facts `gate.deny_tier_of` reads (the name, the
automation id, a choose's option, the bound name, the element ids, the group name) and asks
`deny_tier_of` again, so v1's matching and v1's results are unchanged. Removing words can only
join neighbours into a new match (a false conflict, a refusal), never hide one: no pattern
outside the send class contains a send-class word.
"""

from __future__ import annotations

import dataclasses
import re
from typing import Final

from steerai.orchestrator.gate import BILLING_PATTERNS, DENY_PATTERNS, DenyFacts, deny_tier_of
from steerai.verify.predicates import comparable

SEND_WORDS: Final = frozenset({"send", "reply", "post"})
"""The deny words a declared send's own target may carry."""
CONFLICT_WORDS: Final = frozenset(DENY_PATTERNS) - SEND_WORDS
"""Every other deny word conflicts with a send (forward, share, submit and confirm among them,
[V2.118] (5)); the control, consent and billing classes and a price conflict too."""
_SEND: Final = re.compile(r"(?<![^\W\d_])(?:send|reply|post)(?![^\W\d_])")
"""A send-class word as v1's matcher sees a word: letters only, on the comparable form."""
_CAMEL: Final = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
"""v1's automation id split on a case change (`gate._CAMEL`): `sendButton` reads `send`."""


def _strip(text: str) -> str:
    return _SEND.sub(" ", comparable(text))


def _strip_id(automation_id: str) -> str:
    return _strip(_CAMEL.sub(" ", automation_id))


def strip_send_words(name: str) -> str:
    """A name with its send-class words gone (the comparable form), for a re-rating ([V2.130]
    (2) (b)); read-only."""
    return _strip(name)


def strip_send_id(automation_id: str) -> str:
    """An automation id with its send-class words gone, split as v1 splits it."""
    return _strip_id(automation_id)


def raised_outside_send(facts: DenyFacts) -> bool:
    """Whether a pattern outside the send class raises `facts` (`deny_tier_of` above R0 once
    the send-class words are gone)."""
    stripped = dataclasses.replace(
        facts,
        name=_strip(facts.name),
        automation_id=_strip_id(facts.automation_id),
        option=None if facts.option is None else _strip(facts.option),
        bound_name=None if facts.bound_name is None else _strip(facts.bound_name),
        element_ids=tuple(_strip_id(i) for i in facts.element_ids),
        group_name=None if facts.group_name is None else _strip(facts.group_name),
    )
    return deny_tier_of(stripped) != "R0"


def carries_send_word(facts: DenyFacts) -> bool:
    """[V2.130] (7): the target itself raises in the send class by v1's whole-word reading of
    its name or automation id (Reply all, Schedule send: yes; Resend, Unsend, Schedule, an
    icon with no name: no)."""
    name = comparable(facts.name)
    ident = comparable(_CAMEL.sub(" ", facts.automation_id))
    return bool(_SEND.search(name) or _SEND.search(ident))


MONEY_WORDS: Final = frozenset({
    "payment", "payments", "money", "transfer", "donate", "donation", "purchase", "checkout",
    "invoice", "tip", "tips", "gift", "fund", "funds", "wire", "remit", "deposit", "withdraw",
    "cash", "charge", "refund", "wallet", "order", "bid", "subscription",
})  # fmt: skip
"""[V2.129] (8), [V2.130] (8): the closed money words, read as whole words on any role, beside
v1's billing words (`BILLING_PATTERNS`, read here on any role too). English only: a recorded
limit."""
CURRENCY_SIGNS: Final = frozenset(chr(c) for c in (
    0x24, 0xA2, 0xA3, 0xA5, 0x20AC, 0x20B9, 0x20A9, 0x20BF, 0x20BD, 0x20BA, 0x20B1, 0x20AA,
))  # fmt: skip
"""A currency sign before or after an amount: dollar, cent, pound, yen, euro, rupee, won,
bitcoin, rouble, lira, peso, shekel."""
CURRENCY_CODES: Final = frozenset({
    "usd", "eur", "gbp", "jpy", "inr", "krw", "cny", "chf", "cad", "aud", "nzd", "sek", "nok",
    "dkk", "pln", "czk", "huf", "rub", "brl", "mxn", "zar", "try", "sgd", "hkd", "aed", "sar",
    "ils", "thb", "idr", "myr", "php", "vnd", "ngn", "egp", "pkr", "bdt", "uah", "ron", "clp",
    "cop", "ars", "pen", "kes", "twd",
})  # fmt: skip
"""A closed ISO 4217 list: a code counts only next to a digit (Top 10 and MP4 2 are no
currency)."""
_SIGN: Final = "[" + re.escape("".join(sorted(CURRENCY_SIGNS))) + "]"
_CODE: Final = "(?:" + "|".join(sorted(CURRENCY_CODES)) + ")"
_AMOUNT: Final = re.compile(
    rf"{_SIGN}\s?\d|\d(?:[.,]\d+)?\s?{_SIGN}"
    rf"|(?<![^\W\d_]){_CODE}\s?\d|\d(?:[.,]\d+)?\s?{_CODE}(?![^\W\d_])"
)
"""A currency amount on the comparable form (case-folded): a sign or a listed code next to a
digit, either side, with a decimal part."""
_WORD: Final = re.compile(r"[^\W\d_]+")
"""v1's word: letters only (`gate._WORD`)."""


def _money_text(text: str) -> bool:
    folded = comparable(text)
    words = _WORD.findall(folded)
    if MONEY_WORDS & set(words) or _AMOUNT.search(folded):
        return True
    return any(_phrase(words, pattern) for pattern in BILLING_PATTERNS)


def _phrase(words: list[str], pattern: str) -> bool:
    wanted = pattern.split()
    n = len(wanted)
    return any(words[i : i + n] == wanted for i in range(len(words) - n + 1))


def money_reading(facts: DenyFacts) -> bool:
    """[V2.129] (8), [V2.130] (8): a money reading on any role, over the facts v1 reads (the
    name, the automation id split on a case change, a choose's option, the bound name, the
    element ids, the group name): send money is pay, never a send ([V2.102])."""
    texts = [
        facts.name,
        _CAMEL.sub(" ", facts.automation_id),
        *(t for t in (facts.option, facts.bound_name, facts.group_name) if t),
        *(_CAMEL.sub(" ", i) for i in facts.element_ids),
    ]
    return any(_money_text(t) for t in texts)
