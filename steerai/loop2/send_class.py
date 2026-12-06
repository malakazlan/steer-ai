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
import unicodedata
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
    "USD", "EUR", "GBP", "JPY", "INR", "KRW", "CNY", "CHF", "CAD", "AUD", "NZD", "SEK", "NOK",
    "DKK", "PLN", "CZK", "HUF", "RUB", "BRL", "MXN", "ZAR", "TRY", "SGD", "HKD", "AED", "SAR",
    "ILS", "THB", "IDR", "MYR", "PHP", "VND", "NGN", "EGP", "PKR", "BDT", "UAH", "RON", "CLP",
    "COP", "ARS", "PEN", "KES", "TWD",
})  # fmt: skip
"""A closed ISO 4217 list. [V2.134] (2): a code counts only next to a digit and only written
in upper case in the name as read (after width folding, before case folding): many codes are
English words in lower case (try, all, cup, pen), and Give it 1 try read as money. A lower-case
code next to a digit (usd 5) is no money; the signs and the currency words cover the common
forms (a recorded limit)."""
CURRENCY_WORDS: Final = frozenset({
    "dollar", "dollars", "euro", "euros", "pound", "pounds", "cent", "cents", "rupee", "rupees",
    "yen", "bitcoin",
})  # fmt: skip
"""[V2.134] (2): currency words that count next to a digit, case-free (5 dollars, 20 euro)."""
_SIGN: Final = "[" + re.escape("".join(sorted(CURRENCY_SIGNS))) + "]"
_NUMBER: Final = r"\d(?:[.,]\d+)?"
_LETTER_BEFORE: Final = r"(?<![^\W\d_])"
_LETTER_AFTER: Final = r"(?![^\W\d_])"
_AMOUNT: Final = re.compile(rf"{_SIGN}\s*\d|{_NUMBER}\s*{_SIGN}")
"""A currency sign before or after an amount, any run of spaces between (comparable form)."""
_WORDED: Final = re.compile(
    rf"{_LETTER_BEFORE}(?:{'|'.join(sorted(CURRENCY_WORDS))}){_LETTER_AFTER}\s*\d"
    rf"|{_NUMBER}\s*(?:{'|'.join(sorted(CURRENCY_WORDS))}){_LETTER_AFTER}"
)
"""A currency word next to an amount, either side (comparable form, case-folded)."""
_CODED: Final = re.compile(
    rf"{_LETTER_BEFORE}(?:{'|'.join(sorted(CURRENCY_CODES))}){_LETTER_AFTER}\s*\d"
    rf"|{_NUMBER}\s*(?:{'|'.join(sorted(CURRENCY_CODES))}){_LETTER_AFTER}"
)
"""An upper-case ISO 4217 code next to an amount, either side, as a whole word (read on the
width-folded text, never case-folded)."""
_WORD: Final = re.compile(r"[^\W\d_]+")
"""v1's word: letters only (`gate._WORD`)."""


def _money_text(text: str) -> bool:
    folded = comparable(text)
    words = _WORD.findall(folded)
    if MONEY_WORDS & set(words) or _AMOUNT.search(folded) or _WORDED.search(folded):
        return True
    if _CODED.search(unicodedata.normalize("NFKC", text)):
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
