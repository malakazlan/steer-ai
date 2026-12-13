"""[V2.86] (4), [V2.88] L6: step 4's wording, pinned beside step 3's (`test_step3_pins.py`).

Step 4's rules are step 3's with the listed substitutions (`test_step_flag.py` holds that diff
pin); this file pins what they render, so a wording change needs a new version. Values computed
in step 4b (controller-s4-1, audit-s4-1), re-pinned for [V2.100] and the [V2.101] token name,
and in 4c.4b for the strict legend, `claims_ended`, and [V2.105] CR-06's equal names and
`not_settled` ([V2.103] Q8: the version stays, nothing ran on it).
"""

from __future__ import annotations

import hashlib
import json

from steerai.loop2 import controller


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# Guards the step 4 decide rules (controller-s4-1); a change needs a new version. Re-pinned in
# #530 under [V2.108] (one line) and in 4c.4c1 (the commit refusal legend, [V2.115] (4),
# [V2.118] (4)), and in 4c.4c2b (the ask and the gate's refusals, packet c2b O18, less
# [V2.141] SA-21), and in 4c.4c2c (the other asks, the unnamed control with text on the page,
# `suggestions_open`, packet c2c; [V2.160] CA-19: the gate lines not about sends only), and in
# 4c.4d3 (what a send subgoal declares, [V2.173], and that code checks a send); still
# s4-1: nothing ran on it.
SYSTEM_RULES_S4 = "88ca8ed106f6586703c1502cc7215d76e88cebcebd70d86ef435d6683e701c78"
# Guards the step 4 audit rules (audit-s4-1); a change needs a new version. Re-pinned in 4c.4d3
# for the strict send verdict's line ([V2.172] (5)), and for its wording under [V2.196] (1) and
# [V2.205] (DW-02); still s4-1: nothing ran on it.
AUDIT_RULES_S4 = "0a7a252f719b19a65faa0ef15c7af7064b7029771292a1ad36d3c2bcd4100748"
# Guards the step 4 Decision schema of the first and of a later turn as the prompt shows it.
SCHEMA_FIRST_S4 = "e2d05d9a386cfe63363265f9069d5d4cad85fbc15569500f291e64cef6a60ffe"
SCHEMA_LATER_S4 = "f686abd0698f272274be23a00f875c92fc9bcc7dbd9b71385243cb1c73b1541b"


def test_the_step_4_decide_rules_are_pinned_under_controller_s4_1() -> None:
    assert controller.PROMPT_VERSION_BY_STEP[4] == "controller-s4-1"
    assert _sha(controller.SYSTEM_RULES_S4) == SYSTEM_RULES_S4


def test_the_step_4_audit_rules_are_pinned_under_audit_s4_1() -> None:
    assert controller.AUDIT_PROMPT_VERSION_BY_STEP[4] == "audit-s4-1"
    assert _sha(controller.AUDIT_RULES_S4) == AUDIT_RULES_S4


def test_the_step_4_decide_schema_of_the_first_and_of_a_later_turn_are_pinned() -> None:
    first = json.dumps(controller._prompt_schema(first_turn=True, step=4), sort_keys=True)
    later = json.dumps(controller._prompt_schema(first_turn=False, step=4), sort_keys=True)
    assert (_sha(first), _sha(later)) == (SCHEMA_FIRST_S4, SCHEMA_LATER_S4)


SEND_VERDICT_LINE = (
    "- sent_text:appeared (proven=send_verdict): after the person said yes and the text was "
    "sent, code watched the page until the end of its hold and saw the text appear as new plain "
    "text where earlier messages were, no other named element inside the page's document appear "
    "or change, and the field left empty; it shows the text appeared on the page, not that anyone "
    "received it.\n"
)
"""[V2.196] (1): the legend line of a send proven by the verdict, in the ruling's words: no
number (the hold's length is provisional) and no promise beyond what the rule sees (unnamed and
vanished elements are not seen); [V2.205] (DW-02): named changes are judged inside the page's
document only (the recorded limit)."""


def test_the_send_verdict_legend_line_is_the_ruled_wording_and_step_4s_alone() -> None:
    assert controller.AUDIT_RULES_S4.count(SEND_VERDICT_LINE) == 1
    for overclaim in ("five seconds", "nothing else on the page"):
        assert overclaim not in controller.AUDIT_RULES_S4
    assert "sent_text:appeared" not in controller.AUDIT_RULES


def test_the_step_4_rules_state_the_search_line_once() -> None:
    """[V2.91]: one line says a search closes by the page or address kind, not by its own typed
    words appearing; step 3's rules never say it."""
    line = "A search closes by the page or the address showing it, never by the words you typed"
    assert controller.SYSTEM_RULES_S4.count(line) == 1
    assert line not in controller.SYSTEM_RULES
