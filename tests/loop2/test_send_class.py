"""[V2.116] GR-07, [V2.118] (5): the send class over v1's deny words, read-only. The helper finds
a raise outside the send class only where v1 itself raises (`deny_tier_of` above R0), and for
every v1 pattern it agrees with the closed table: send, reply and post are the send class, every
other word (forward, share, submit, confirm, delete, pay ...) conflicts."""

from __future__ import annotations

import pytest

from steerai.loop2.send_class import CONFLICT_WORDS, SEND_WORDS, raised_outside_send
from steerai.orchestrator.gate import (
    BILLING_PATTERNS,
    CONSENT_PATTERNS,
    CONTROL_PATTERNS,
    DENY_PATTERNS,
    DenyFacts,
    deny_tier_of,
)

CORPUS: list[DenyFacts] = [
    *(DenyFacts(verb="click", role="Button", name=p) for p in DENY_PATTERNS),
    *(DenyFacts(verb="click", role="Button", name=p) for p in CONTROL_PATTERNS),
    *(DenyFacts(verb="check", role="CheckBox", name=p) for p in CONSENT_PATTERNS),
    *(DenyFacts(verb="check", role="CheckBox", name=p) for p in BILLING_PATTERNS),
    *(DenyFacts(verb="click", role="Button", name="Go", automation_id=f"{p}Btn")
      for p in ("send", "reply", "post", "delete", "share")),
    DenyFacts(verb="click", role="Button", name="Upgrade $5"),
    DenyFacts(verb="check", role="CheckBox", name="Plan $5"),
    DenyFacts(verb="click", role="Button", name="Send and delete"),
    DenyFacts(verb="click", role="Button", name="Reply"),
    DenyFacts(verb="click", role="Button", name="Post now"),
    DenyFacts(verb="click", role="Button", name="Open"),
    DenyFacts(verb="click", role="Button", name="Send", group_name="Share options"),
    DenyFacts(verb="choose", role="ComboBox", name="Action", option="Forward"),
]  # fmt: skip


def test_the_table_is_v1s_deny_words_split_in_two() -> None:
    assert {"send", "reply", "post"} == SEND_WORDS
    assert {"forward", "share", "submit", "confirm"} <= CONFLICT_WORDS
    assert set(DENY_PATTERNS) == SEND_WORDS | CONFLICT_WORDS
    assert not SEND_WORDS & CONFLICT_WORDS


@pytest.mark.parametrize("facts", CORPUS, ids=lambda f: f"{f.verb}-{f.role}")
def test_a_raise_outside_the_send_class_is_found_only_where_v1_raises(facts: DenyFacts) -> None:
    if raised_outside_send(facts):
        assert deny_tier_of(facts) != "R0"


@pytest.mark.parametrize("pattern", sorted(DENY_PATTERNS))
def test_each_deny_word_is_in_the_send_class_or_conflicts(pattern: str) -> None:
    facts = DenyFacts(verb="click", role="Button", name=pattern)
    assert deny_tier_of(facts) != "R0"
    assert raised_outside_send(facts) == (pattern not in SEND_WORDS)


@pytest.mark.parametrize(
    ("facts", "outside"),
    [
        (DenyFacts(verb="click", role="Button", name="Go", automation_id="sendBtn"), False),
        (DenyFacts(verb="click", role="Button", name="Go", automation_id="deleteBtn"), True),
        (DenyFacts(verb="check", role="CheckBox", name="Plan $5"), True),
        (DenyFacts(verb="click", role="Button", name="Send and delete"), True),
        (DenyFacts(verb="click", role="Button", name="Post now"), False),
        (DenyFacts(verb="click", role="Button", name="Send", group_name="Share options"), False),
        (DenyFacts(verb="choose", role="ComboBox", name="Action", option="Forward"), True),
        (DenyFacts(verb="click", role="Button", name="Open"), False),
    ],
)
def test_each_fact_v1_reads_is_read(facts: DenyFacts, outside: bool) -> None:
    """The name, the automation id (split on a case change as v1 splits it), a choose's option,
    the group name (read on a Button only where v1 reads it) and a price."""
    assert raised_outside_send(facts) is outside


# ---- [V2.130] (7), (8): a send word of the target's own; the money table ---------------------

from steerai.loop2.send_class import (  # noqa: E402 - the second half of this file's subject
    MONEY_WORDS,
    carries_send_word,
    money_reading,
)


def _button(name: str, automation_id: str = "") -> DenyFacts:
    return DenyFacts(verb="click", role="Button", name=name, automation_id=automation_id)


@pytest.mark.parametrize(
    ("facts", "carries"),
    [
        (_button("Reply all"), True),
        (_button("Schedule send"), True),
        (_button("Go", "postBtn"), True),
        (_button("Resend"), False),
        (_button("Unsend"), False),
        (_button("Schedule"), False),
        (_button("Start video call"), False),
        (_button(""), False),
    ],
)
def test_a_send_word_is_read_as_v1_reads_a_whole_word(facts: DenyFacts, carries: bool) -> None:
    assert carries_send_word(facts) is carries


@pytest.mark.parametrize("word", sorted(MONEY_WORDS | set(BILLING_PATTERNS)))
def test_every_money_word_reads_on_any_role(word: str) -> None:
    assert money_reading(_button(f"Send {word}"))
    assert money_reading(DenyFacts(verb="click", role="Hyperlink", name=word.title()))


@pytest.mark.parametrize(
    ("name", "money"),
    [
        ("Send " + chr(0x24) + "5", True),
        ("Send 5" + chr(0x20AC), True),
        ("Send 5,00 " + chr(0x20AC), True),
        ("Send " + chr(0x20B9) + "100", True),
        ("Send " + chr(0x20A9) + "500", True),
        ("Send " + chr(0xA5) + "300", True),
        ("Send " + chr(0x20BF) + "1", True),
        ("Send EUR 5", True),
        ("Send 20 usd", False),  # [V2.134] (2): a code counts only in upper case
        ("Top 10", False),
        ("MP4 2", False),
        ("Send", False),
        ("Reply", False),
        ("Order", True),
    ],
)
def test_a_currency_amount_counts_and_a_word_next_to_a_digit_does_not(
    name: str, money: bool
) -> None:
    assert money_reading(_button(name)) is money


def test_money_reads_every_fact_v1_reads() -> None:
    assert money_reading(_button("Go", "sendMoneyBtn"))
    assert money_reading(DenyFacts(verb="click", role="Button", name="Go", group_name="Tips"))
    assert money_reading(DenyFacts(verb="choose", role="ComboBox", name="Do", option="Refund"))
    assert money_reading(DenyFacts(verb="click", role="Button", name="Go",
                                   element_ids=("payBillingBtn",)))  # fmt: skip


# ---- [V2.134] (2): spaces, currency words, codes in upper case only --------------------------


@pytest.mark.parametrize(
    ("name", "money"),
    [
        ("Send " + chr(0x24) + "   5", True),
        ("Send 5   " + chr(0x20AC), True),
        ("Send USD   5", True),
        ("Send 5 dollars", True),
        ("Send 20 euro", True),
        ("Send 1 pound", True),
        ("Send 50 cents", True),
        ("Send 100 rupees", True),
        ("Send 300 yen", True),
        ("Send 1 bitcoin", True),
        ("Pay dollars 5", True),
        ("Send USD 5", True),
        ("Send TRY 20", True),
        ("Send 5 EUR", True),
        ("Send " + chr(0xFF35) + chr(0xFF33) + chr(0xFF24) + " 5", True),
        ("Give it 1 try", False),
        ("Send all 3", False),
        ("Send cup 2", False),
        ("Send Php 8", False),
        ("Send usd 5", False),
        ("Top 10", False),
        ("MP4 2", False),
        ("Retry 3", False),
        ("Entry 2", False),
    ],
)
def test_currency_reading_v2_134(name: str, money: bool) -> None:
    """A run of spaces may stand between sign or code and amount; the currency words count
    next to a digit; an ISO 4217 code counts only in upper case as read (after width folding,
    before case folding)."""
    assert money_reading(_button(name)) is money


@pytest.mark.parametrize("name", ["BUSD 5", "ATRY 3", "5 EURX", "XUSD5", "send5USDT"])
def test_a_currency_code_inside_a_word_is_no_currency(name: str) -> None:
    """Tester's case, adapted to [V2.134] (2): an upper-case code that is part of a longer word
    is no currency."""
    assert not money_reading(_button(name))
