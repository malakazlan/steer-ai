"""[V2.181] (1), packet 4c.5 X16: at step 4 the gate itself grants only the bound answer
`yes:<decision id>` for the ask it opened. A bare `yes` is no grant: nothing is written and
nothing is dispatched, so the console is not the only thing between a bare yes and a send."""

from __future__ import annotations

import pytest

from steerai.loop2.consent import Consents, grants
from tests.loop2.test_invariants_consent import KEY, Script, run


def test_a_bare_yes_gets_no_grant_from_the_gate() -> None:
    script = Script(answer=lambda _ask: "yes")
    end = run(script)
    assert (end.kind, end.token, end.status) == ("ended", "unanswered", "paused")
    assert "write_ahead" not in script.events
    assert script.dispatched == []


def test_a_yes_bound_to_another_id_gets_no_grant() -> None:
    script = Script(answer=lambda _ask: "yes:0123456789ab")
    end = run(script)
    assert end.kind == "ended"
    assert "write_ahead" not in script.events
    assert script.dispatched == []


def test_the_yes_bound_to_this_id_is_granted() -> None:
    script = Script(answer=lambda ask: f"yes:{ask.decision_id}")
    end = run(script)
    assert end.kind == "dispatched"
    assert "write_ahead" in script.events
    assert len(script.dispatched) == 1


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ("yes:d-1", True),
        ("yes", False),
        ("yes:", False),
        ("yes:d-2", False),
        ("yes:d-1:x", False),
        ("YES:d-1", False),
        (" yes:d-1", False),
        ("no:d-1", False),
    ],
)
def test_only_the_bound_yes_grants(answer: str, expected: bool) -> None:
    assert grants(answer, "d-1") is expected


def test_consents_never_grant_a_bare_yes() -> None:
    consents = Consents()
    assert consents.grant(decision_id="d-1", action_key=KEY, answer="yes") is False
    assert consents.spend(decision_id="d-1", action_key=KEY) is False
