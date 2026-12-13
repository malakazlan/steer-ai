"""Packet 4c.5 F1-F3 and G3 ([V2.135] Q17, [V2.103] Q3 and Q10, [V2.118] (12), [V2.180] Q6,
[V2.181] (4)): step 4's final line carries every `Step4Outcome` field through a closed table,
records the ledger root as `default` or `override` (never a path), and holds no name, title,
URL, path or typed text. Step 3's line is unchanged."""

from __future__ import annotations

import argparse
import ast
import dataclasses
import inspect
import json
import re
from pathlib import Path
from typing import Any, cast, get_args, get_origin, get_type_hints

import pytest

from steerai.errors import ErrorCode, SteerError
from steerai.loop2 import cli
from steerai.loop2 import runner as runner_module
from steerai.loop2.claims import ClaimToken, Withheld
from steerai.loop2.decision import Decision, SubgoalDoc
from steerai.loop2.gate_key import GATED_PORT_DETAILS
from steerai.loop2.history import UIA_CONTROL_TYPES
from steerai.loop2.live_world import LiveWorld
from steerai.loop2.loop import RiskWhy, Step4Outcome, TaskOutcome
from steerai.loop2.query import CommitText, GuardRule
from steerai.loop2.record import OUTCOMES
from steerai.loop2.runner import (
    DraftCause,
    SendConflict,
    SendOutcome,
    SendTypeWhy,
    UnboundWhy,
    run_task,
)
from steerai.loop2.send_verdict import VerdictToken
from steerai.run import EXIT_ERROR
from steerai.world.effects import Observed
from tests.loop2.step4_fakes import TASK_ID, gate_for, r2_spy
from tests.loop2.test_cli_v2 import Run
from tests.loop2.test_step4_gate_refusals import DECLARED_SEND, _screen
from tests.loop2.world_fakes import World, act, report, task

STEP4_ONLY = frozenset(
    {f.name for f in dataclasses.fields(Step4Outcome)}
    - {f.name for f in dataclasses.fields(TaskOutcome)}
)
OLD_SIX = (
    "withheld",
    "selectable_cited",
    "submitted_unread",
    "claims_ended",
    "partial_matches",
    "not_settled",
)
"""The six keys the line wrote before 4c.5 (cli.py on main c72516c)."""

VOCABULARY: dict[str, frozenset[str]] = {
    "withheld": frozenset(get_args(Withheld)),
    "selectable_cited": UIA_CONTROL_TYPES,
    "latched_high": frozenset(get_args(RiskWhy)),
    "send_types": frozenset(get_args(SendTypeWhy)) | {"allowed", "focus_allowed"},
    "send_conflicts": frozenset(get_args(SendConflict)),
    "unbound_sends": frozenset(get_args(UnboundWhy)),
    "commit_guards": frozenset(get_args(CommitText)) | frozenset(get_args(GuardRule)),
    "foreign_drafts": frozenset(get_args(DraftCause)),
    "caution_closes": OUTCOMES,
    "port_details": frozenset(GATED_PORT_DETAILS),
    "verdict_tokens": frozenset(get_args(ClaimToken)) | frozenset(get_args(VerdictToken)),
    "verdict_mid_tokens": frozenset(get_args(ClaimToken)) | frozenset(get_args(VerdictToken)),
}
"""Each tally's closed token set, from where the runner counts it (runner.py `_Step4Counts`
and the counting sites): the keys a tally can emit. `selectable_cited` is an element's role, a
UIA control type name (`probes.uia_snapshot` falls back to the numeric type id)."""

DELIVER_TOKENS_ALLOWED = {
    "caution_closes": frozenset(
        {"delivered", "delivered_verified", "delivered_unverified", "delivery_uncertain"}
        | {"not_delivered"}
    ),
}
"""[V2.184]: the deliver rule covers ending reasons, `send_outcome`'s values, field names and
the legend's send lines; `caution_closes` keeps the ledger's own closed outcome words
([V2.159] (6)). Pinned here so any other such token fails."""


def _bare(**fields: Any) -> Step4Outcome:  # Any: Step4Outcome's own field values
    return Step4Outcome(
        status="cannot",
        cause=None,
        dispatched=(),
        model_calls=0,
        strikes=(),
        **fields,
    )


def _line(outcome: TaskOutcome, **kw: Any) -> dict[str, Any]:  # Any: the final JSON
    """The line as `_Out.emit` writes it, read back."""
    result = cli._result(outcome, task().budgets, {}, **kw)
    return json.loads(json.dumps(result, sort_keys=True, allow_nan=False))  # type: ignore[no-any-return]  # a JSON object


# ---- F1: the closed table ---------------------------------------------------------------------


def test_the_table_has_a_row_for_every_step_4_only_field() -> None:
    """A field added to `Step4Outcome` fails here until it is given a row."""
    assert set(cli.STEP4_LINE) == STEP4_ONLY


def test_the_step4_block_writes_exactly_the_tables_keys() -> None:
    assert set(cli._result(_bare(), task().budgets, {})["step4"]) == STEP4_ONLY


def test_every_form_in_the_table_is_a_closed_form() -> None:
    assert set(cli.STEP4_LINE.values()) <= set(get_args(cli.Step4Form))


def test_a_form_outside_the_closed_set_raises_never_passes_through() -> None:
    """No default branch: an unknown form is a programming error, never a value written."""
    with pytest.raises(AssertionError):
        cli._step4_value(cast(Any, "verbatim"), 1)


def test_a_tally_is_an_object_with_its_keys_sorted() -> None:
    outcome = _bare(caution_closes=(("weak_only", 2), ("delivered", 1), ("unknown", 3)))
    block = cli._result(outcome, task().budgets, {})["step4"]
    assert block["caution_closes"] == {"delivered": 1, "unknown": 3, "weak_only": 2}
    assert list(block["caution_closes"]) == ["delivered", "unknown", "weak_only"]


def _two(name: str) -> tuple[str, str]:
    """The first and last token of a tally's closed set, in sorted order."""
    tokens = sorted(VOCABULARY[name])
    return tokens[0], tokens[-1]


def test_every_tally_field_is_sorted_by_key() -> None:
    tallies = [n for n, form in cli.STEP4_LINE.items() if form == "tally"]
    given = {n: ((_two(n)[1], 1), (_two(n)[0], 2)) for n in tallies}
    block = cli._result(_bare(**given), task().budgets, {})["step4"]
    for name in tallies:
        first, last = _two(name)
        assert list(block[name].items()) == [(first, 2), (last, 1)], name


def test_a_repeated_tally_key_is_summed_never_dropped() -> None:
    outcome = _bare(port_details=(("gate_unbound", 1), ("gate_unbound", 2)))
    assert _line(outcome)["step4"]["port_details"] == {"gate_unbound": 3}


SAMPLES: dict[str, tuple[Any, Any]] = {  # Any: one sample input and its JSON per form
    "count": (4, 4),
    "flag": (True, True),
    "seconds": (1.23456, 1.235),
    "tally": ((), {}),
    "send_outcome": ("dispatched_not_confirmed", "dispatched_not_confirmed"),
    "text_left": (2, 2),
}


@pytest.mark.parametrize("name", sorted(STEP4_ONLY))
def test_each_field_round_trips_through_the_line(name: str) -> None:
    form = cli.STEP4_LINE[name]
    given, written = SAMPLES[form]
    if form == "tally":
        first, last = _two(name)
        given, written = ((last, 2), (first, 1)), {first: 1, last: 2}
    assert _line(_bare(**{name: given}))["step4"][name] == written


@pytest.mark.parametrize("value", [None, *get_args(SendOutcome)])
def test_send_outcome_stays_its_closed_set(value: str | None) -> None:
    assert _line(_bare(send_outcome=value))["step4"]["send_outcome"] == value


def test_a_send_outcome_outside_the_closed_set_raises() -> None:
    with pytest.raises(ValueError, match="send_outcome"):
        cli._result(_bare(send_outcome="sent"), task().budgets, {})


@pytest.mark.parametrize(("given", "written"), [(None, None), ("unknown", "unknown"), (0, 0),
                                                (3, 3)])  # fmt: skip
def test_text_left_in_field_is_a_count_unknown_or_null(given: Any, written: Any) -> None:
    """[V2.118] (12): a count, `unknown` when unread, null when not counted; never 0 for
    not counted."""
    assert _line(_bare(text_left_in_field=given))["step4"]["text_left_in_field"] == written


@pytest.mark.parametrize("text", ["ok", "hello there", "Unknown", True, -1])
def test_text_left_in_field_never_carries_text(text: Any) -> None:
    with pytest.raises(ValueError, match="text_left"):
        cli._result(_bare(text_left_in_field=text), task().budgets, {})


@pytest.mark.parametrize("value", ["3", True, None, 1.5, -1])
def test_a_count_is_a_whole_number_never_text(value: Any) -> None:
    with pytest.raises(ValueError, match="count"):
        cli._result(_bare(asks=value), task().budgets, {})


@pytest.mark.parametrize("value", [1, "true", None])
def test_a_flag_is_a_boolean(value: Any) -> None:
    with pytest.raises(ValueError, match="flag"):
        cli._result(_bare(latch_lifted=value), task().budgets, {})


@pytest.mark.parametrize(
    "value",
    [(("typed_words", "1"),), (("typed_words", True),), ((1, 1),), (("typed_words", -1),)],
)
def test_a_tally_holds_tokens_and_whole_counts(value: Any) -> None:
    with pytest.raises(ValueError, match="tally"):
        cli._result(_bare(withheld=value), task().budgets, {})


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -1.0, "1"])
def test_seconds_are_finite_and_not_negative(value: Any) -> None:
    with pytest.raises(ValueError, match="seconds"):
        cli._result(_bare(ask_wait_s=value), task().budgets, {})


FIXTURES = [
    _bare(),
    _bare(withheld=(("typed_words", 2),), selectable_cited=(("TreeItem", 1),),
          submitted_unread=1, claims_ended=3),  # test_content_routing's
    _bare(send_outcome="appeared", verdict_tokens=(("extra_effect", 1),),
          text_left_in_field="unknown", latch_lifted=True, sends_after_send=2),  # d1's
]  # fmt: skip


@pytest.mark.parametrize("outcome", FIXTURES)
def test_the_old_six_keys_keep_their_names_and_values(outcome: Step4Outcome) -> None:
    """main c72516c wrote `dict(...)` of the two tallies and the four counts as they are."""
    old = {
        "withheld": dict(outcome.withheld),
        "selectable_cited": dict(outcome.selectable_cited),
        "submitted_unread": outcome.submitted_unread,
        "claims_ended": outcome.claims_ended,
        "partial_matches": outcome.partial_matches,
        "not_settled": outcome.not_settled,
    }
    block = _line(outcome)["step4"]
    assert {k: block[k] for k in OLD_SIX} == old


# ---- F2: the ledger root marker -----------------------------------------------------------


def test_the_marker_is_default_or_override_never_a_path(tmp_path: Path) -> None:
    assert cli.ledger_marker(None) == "default"
    assert cli.ledger_marker(tmp_path / "ledgers") == "override"
    assert set(get_args(cli.LedgerRoot)) == {"default", "override"}


def test_a_step_4_line_records_the_marker_beside_the_block() -> None:
    assert _line(_bare())["ledger_root"] == "default"
    assert _line(_bare(), ledger_root="override")["ledger_root"] == "override"


def _step4_run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Run:
    outcome = _bare(asks=1, send_outcome="dispatched_not_confirmed")
    monkeypatch.setattr(cli, "run_task", lambda _task, _ports: outcome)
    return Run(tmp_path)


def test_the_command_line_writes_default_when_nothing_was_injected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run = _step4_run(monkeypatch, tmp_path)
    run()
    assert run.result()["ledger_root"] == "default"
    assert run.result()["step4"]["asks"] == 1


def test_an_injected_root_is_written_as_override_and_its_path_never(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "qzledgerrootqz"
    run = _step4_run(monkeypatch, tmp_path)
    run.deps = dataclasses.replace(run.deps, ledger_root=root)
    run()
    assert run.result()["ledger_root"] == "override"
    assert "qzledgerrootqz" not in run.stdout.getvalue()


def test_the_v2_command_line_defines_no_ledger_option(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """[V2.181] (4): no ledger-root flag on the product command line; read from the parser
    `parse_v2` really builds. The price file is given, so no default is resolved from
    LOCALAPPDATA (unset on Linux)."""
    built: list[argparse.ArgumentParser] = []
    original = cli._Parser.parse_args

    def capture(self: argparse.ArgumentParser, *args: Any, **kw: Any) -> Any:  # Any: argparse
        built.append(self)
        return original(self, *args, **kw)

    monkeypatch.setattr(cli._Parser, "parse_args", capture)
    price = str(tmp_path / "price.json")
    cli.parse_v2(["--loop", "v2", "--goal", "g", "--hwnd", "16", "--price-file", price])
    (parser,) = built
    options = [o for a in parser._actions for o in a.option_strings]
    assert "--goal" in options
    assert not [o for o in options if "ledger" in o.lower()]
    assert not [a.dest for a in parser._actions if "ledger" in a.dest.lower()]


def test_no_add_argument_in_the_v2_command_line_names_a_ledger() -> None:
    """The same rule over the code: no `add_argument` string in cli.py mentions a ledger."""
    tree = ast.parse(inspect.getsource(cli))
    named = [
        arg.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "add_argument"
        for arg in [*node.args, *(k.value for k in node.keywords)]
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str)
    ]
    assert "--goal" in named
    assert not [n for n in named if "ledger" in n.lower()]


# ---- F3: no "deliver" --------------------------------------------------------------------


def test_the_vocabularies_cover_every_tally() -> None:
    tallies = {n for n, form in cli.STEP4_LINE.items() if form == "tally"}
    assert set(VOCABULARY) == tallies


def test_no_step_4_key_contains_deliver() -> None:
    keys = [*cli.STEP4_LINE, "step4", "ledger_root"]
    assert not [k for k in keys if "deliver" in k.lower()]


def test_no_closed_value_contains_deliver_but_the_pinned_ledger_outcomes() -> None:
    values: dict[str, frozenset[str]] = {
        **VOCABULARY,
        "send_outcome": frozenset(get_args(SendOutcome)),
        "text_left_in_field": frozenset({"unknown"}),
        "ledger_root": frozenset(get_args(cli.LedgerRoot)),
    }
    found = {
        name: frozenset(t for t in tokens if "deliver" in t.lower())
        for name, tokens in values.items()
    }
    assert {n: t for n, t in found.items() if t} == DELIVER_TOKENS_ALLOWED


# ---- G3: the canary -----------------------------------------------------------------------

CANARY_TEXT = "qzcanarytextqz"
CANARY_GOAL = "qzcanarygoalqz"
CANARY_NAME = "qzcanarynameqz"
CANARY_TITLE = "qzcanarytitleqz"
CANARY_URL = "https://qzcanaryurlqz.test/inbox"
CANARY_SUBS = [
    SubgoalDoc(id="s1", desc="reply", params={"text": CANARY_TEXT}, closes="page", commit="send"),
    SubgoalDoc(id="s2", desc="look", params={"text": CANARY_GOAL}, closes="page"),
]


def _canaried(seen: Observed) -> Observed:
    """Every control's name, the window title and the address carry a canary."""
    named = [
        dataclasses.replace(e, name=f"{e.name} {CANARY_NAME}".strip())
        for e in seen.snapshot.elements
    ]
    snap = dataclasses.replace(seen.snapshot, elements=named, title=f"Shop {CANARY_TITLE}")
    return dataclasses.replace(seen, snapshot=snap, url=CANARY_URL, document_url=CANARY_URL)


@pytest.mark.usefixtures("r2_spy")
def test_a_step_4_line_holds_no_name_title_url_path_or_typed_text(tmp_path: Path) -> None:
    _ = r2_spy  # the fixture, imported for `usefixtures`
    world = World(
        [
            Decision(subgoals=CANARY_SUBS, actions=[act("type", target=41, param="text")]),
            Decision(actions=[DECLARED_SEND]),
        ],
        effects=[report("own_value"), report("content_changed")],
        screen=_canaried(_screen()),
    )
    root = tmp_path / "qzcanaryrootqz"
    gate = gate_for(world, root)
    goal = f"reply {CANARY_TEXT} to the shop and look for {CANARY_GOAL}"
    outcome = run_task(dataclasses.replace(task(), goal=goal, step=4, id=TASK_ID), gate.full())
    assert isinstance(outcome, Step4Outcome)
    assert (outcome.asks, outcome.send_outcome) == (1, "dispatched_not_confirmed"), (
        "the canary run reaches the gated send"
    )
    line = json.dumps(
        cli._result(outcome, task().budgets, {}, ledger_root=cli.ledger_marker(root)),
        sort_keys=True,
        allow_nan=False,
    )
    assert "step4" in line
    assert "qzcanary" not in line.lower()
    assert str(tmp_path) not in line


# ---- step 3 unchanged -------------------------------------------------------------------------

STEP3_KEYS = {
    "audit", "cache_tokens", "combobox", "cost_incomplete", "counts", "dispatch_risks",
    "estimates_low", "exact_counts", "focus", "limits", "listings", "monitor_lost",
    "partial_page_calls", "paused_by", "read_cost", "reason", "refusals", "rejections",
    "stale_observations", "status", "strikes", "task_id", "tokens_incomplete",
    "unread_automation_ids", "url_reads", "used", "wall_incomplete", "watch_deadlines", "world",
}  # fmt: skip
"""A step 3 run's top-level keys on main c72516c."""


def test_a_step_3_line_has_no_step_4_key_and_the_same_keys(tmp_path: Path) -> None:
    run = Run(tmp_path)
    run()
    result = run.result()
    assert set(result) == STEP3_KEYS
    assert "step4" not in result
    assert "ledger_root" not in result


def test_a_step_3_outcome_writes_no_step_4_key_even_with_an_override() -> None:
    plain = TaskOutcome(status="cannot", cause=None, dispatched=(), model_calls=0, strikes=())
    result = cli._result(plain, task().budgets, {}, ledger_root="override")
    assert "step4" not in result
    assert "ledger_root" not in result


# ---- [V2.184] (1): a fault in writing the line still writes a line ---------------------------

LEAK = "qzcanaryvalueqz"
"""A value that must never reach stdout or stderr, whatever the fault."""


def _faulty_run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, after_task_error: bool) -> Run:
    """A run whose step 4 outcome does not fit the table (text in `text_left_in_field`); with
    `after_task_error`, the world's report then raises a SteerError (the kept-outcome path)."""
    outcome = _bare(asks=1, text_left_in_field=LEAK)
    monkeypatch.setattr(cli, "run_task", lambda _task, _ports: outcome)
    if after_task_error:

        def report(_self: object) -> dict[str, object]:
            raise SteerError(ErrorCode.PERCEPTION_DEGRADED, "wrong_thread")

        monkeypatch.setattr(LiveWorld, "report", report)
    return Run(tmp_path)


@pytest.mark.parametrize("after_task_error", [False, True], ids=["returned", "steer_error"])
def test_a_line_that_does_not_fit_ends_in_one_closed_error_line(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, after_task_error: bool
) -> None:
    run = _faulty_run(monkeypatch, tmp_path, after_task_error=after_task_error)
    run.deps = dataclasses.replace(run.deps, ledger_root=tmp_path / "qzledgerrootqz")
    assert run("--task-id", "t-fault") == EXIT_ERROR
    assert run.result() == {
        "task_id": "t-fault",
        "status": "error",
        "code": None,
        "detail": "final_line_invalid",
        "field": "text_left_in_field",
        "ledger_root": "override",
    }
    seen = run.stdout.getvalue() + run.stderr.getvalue()
    assert "Traceback" not in seen
    assert LEAK not in seen
    assert "qzledgerrootqz" not in seen


@pytest.mark.parametrize("after_task_error", [False, True], ids=["returned", "steer_error"])
def test_any_other_fault_in_building_the_line_ends_in_the_internal_error_line(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, after_task_error: bool
) -> None:
    """#563: a fault other than `FinalLineError` while building a step 3 line still writes the
    last-defence line, with no text from the exception and a non-zero exit."""

    def broken(_costs: object) -> dict[str, object]:
        raise RuntimeError(LEAK)

    monkeypatch.setattr(cli, "read_cost_summary", broken)
    if after_task_error:

        def report(_self: object) -> dict[str, object]:
            raise SteerError(ErrorCode.PERCEPTION_DEGRADED, "wrong_thread")

        monkeypatch.setattr(LiveWorld, "report", report)
    run = Run(tmp_path)
    assert run("--task-id", "t-fault") == EXIT_ERROR
    assert run.result() == {
        "task_id": "t-fault",
        "status": "error",
        "code": None,
        "detail": "internal_error",
    }
    assert "RuntimeError" in run.stderr.getvalue()
    seen = run.stdout.getvalue() + run.stderr.getvalue()
    assert "Traceback" not in seen
    assert LEAK not in seen


def test_the_fault_names_a_closed_field_never_the_value() -> None:
    with pytest.raises(cli.FinalLineError) as raised:
        cli._result(_bare(text_left_in_field=LEAK), task().budgets, {})
    assert raised.value.field == "text_left_in_field"
    assert LEAK not in str(raised.value)


# ---- [V2.184] (2): each tally's keys are a closed set in the product --------------------------


def test_the_products_vocabularies_are_the_producers_closed_sets() -> None:
    assert dict(cli.TALLY_KEYS) == VOCABULARY


@pytest.mark.parametrize("name", sorted(VOCABULARY))
def test_a_key_outside_its_tallys_set_is_a_fault_naming_the_field(name: str) -> None:
    with pytest.raises(cli.FinalLineError) as raised:
        cli._result(_bare(**{name: (("qzcanarykeyqz", 1),)}), task().budgets, {})
    assert raised.value.field == name
    assert "qzcanarykeyqz" not in str(raised.value)


@pytest.mark.parametrize("name", sorted(VOCABULARY))
def test_every_key_of_a_tallys_set_is_written(name: str) -> None:
    pairs = tuple((token, 1) for token in sorted(VOCABULARY[name]))
    assert _line(_bare(**{name: pairs}))["step4"][name] == dict.fromkeys(VOCABULARY[name], 1)


@pytest.mark.parametrize("key", ["50000", "7", "0"])
def test_a_cited_role_may_be_the_snapshots_numeric_fallback(key: str) -> None:
    assert _line(_bare(selectable_cited=((key, 1),)))["step4"]["selectable_cited"] == {key: 1}


@pytest.mark.parametrize(
    "key", ["", "-1", "1.5", " 1", "1 ", chr(0x661) + chr(0x662), "0x10", "button", "Button "]
)
def test_any_other_cited_role_is_a_fault(key: str) -> None:
    with pytest.raises(cli.FinalLineError) as raised:
        cli._result(_bare(selectable_cited=((key, 1),)), task().budgets, {})
    assert raised.value.field == "selectable_cited"


@pytest.mark.parametrize("name", sorted(set(VOCABULARY) - {"selectable_cited"}))
def test_digits_are_not_a_key_of_any_other_tally(name: str) -> None:
    with pytest.raises(cli.FinalLineError):
        cli._result(_bare(**{name: (("123", 1),)}), task().budgets, {})


def test_a_latch_refusal_whose_why_was_none_is_an_error_line() -> None:
    """#562: runner `_step4_refused` counted `str(rated.why)`, and `why` may be None, which was
    the key "None". Fixed at the producer in 4c.4d3 (no key for a rating with no rule); the line
    still refuses such a key, naming the field."""
    with pytest.raises(cli.FinalLineError) as raised:
        cli._result(_bare(latched_high=(("None", 1),)), task().budgets, {})
    assert raised.value.field == "latched_high"


def test_every_send_type_the_runner_counts_by_literal_is_in_the_set() -> None:
    """The two words beyond `SendTypeWhy` are written as literals at the runner's counting
    sites; read them from its source."""
    source = inspect.getsource(runner_module)
    literals = set(re.findall(r'self\.step4\.send_types\["([a-z_]+)"\]', source))
    assert literals == {"allowed", "focus_allowed"}
    assert literals <= cli.TALLY_KEYS["send_types"]


# ---- the form of every row, from the field's own annotation -----------------------------------


def _form_of(hint: Any) -> str:  # Any: a resolved annotation
    """The form a field's annotation calls for; an annotation with no form fails the test."""
    words = {w for arm in get_args(hint) for w in get_args(arm)}
    forms: dict[str, bool] = {
        "flag": hint is bool,
        "count": hint is int,
        "seconds": hint is float,
        "tally": get_origin(hint) is tuple,
        "send_outcome": words == set(get_args(SendOutcome)),
        "text_left": int in get_args(hint) and words == {"unknown"},
    }
    (form,) = [name for name, fits in forms.items() if fits]
    return form


@pytest.mark.parametrize("name", sorted(STEP4_ONLY))
def test_each_rows_form_is_the_one_its_annotation_calls_for(name: str) -> None:
    assert cli.STEP4_LINE[name] == _form_of(get_type_hints(Step4Outcome)[name])


def test_an_injected_root_is_override_on_the_steer_error_after_task_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def report(_self: object) -> dict[str, object]:
        raise SteerError(ErrorCode.PERCEPTION_DEGRADED, "wrong_thread")

    monkeypatch.setattr(LiveWorld, "report", report)
    run = _step4_run(monkeypatch, tmp_path)
    run.deps = dataclasses.replace(run.deps, ledger_root=tmp_path / "qzledgerrootqz")
    run()
    result = run.result()
    assert (result["status"], result["ledger_root"]) == ("stopped", "override")
    assert result["step4"]["asks"] == 1
    assert "qzledgerrootqz" not in run.stdout.getvalue()
