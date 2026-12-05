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

from steerai.orchestrator.gate import DENY_PATTERNS, DenyFacts, deny_tier_of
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
