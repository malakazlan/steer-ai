"""Step 5 PR 5.1: the actuation ladder's table and its pure decisions (step-5 design 3.2, 3.5,
section 4). Every function here is called with plain values: no UIA, no input, no clock."""

import ast
import itertools
import re
import typing
from collections.abc import Iterable
from pathlib import Path

from steerai.action.dispositions import ActionResult, Delivery
from steerai.errors import ErrorCode
from steerai.loop2 import focus_hit, ladder
from steerai.loop2.act_types import (
    SENT_OUTCOMES,
    ExpandState,
    Intent,
    PatternName,
    Rung,
    RungOutcome,
    RungRecord,
)
from steerai.loop2.ladder import (
    KEY_RUNGS,
    MAX_SENDS,
    QUERY_SENDS,
    READ_BACK_INTENTS,
    ROWS,
    SEED,
    STRONG,
    Plan,
    intent_of,
    next_rung,
    outcome,
    plan,
    rung_may_send,
)
from steerai.loop2.loop import ActResult, RiskVerdict
from steerai.orchestrator.contracts import Risk
from steerai.world.effects import EffectClass, EffectReport, Token, Unread

SOURCE = Path(ladder.__file__).read_text(encoding="utf-8")
ALL_PATTERNS: tuple[PatternName, ...] = typing.get_args(PatternName)
INTENTS: tuple[Intent, ...] = ("activate", "set_toggle", "select_item", "expand", "focus")
VERB_OF: dict[Intent, str] = {
    "activate": "click",
    "set_toggle": "check",
    "select_item": "select",
    "expand": "expand",
    "focus": "focus",
}


def _plan(
    *,
    verb: str = "click",
    role: str = "Button",
    patterns: Iterable[PatternName] | None = ("invoke",),
    expand_state: ExpandState | None = "collapsed",
    ladder_on: bool = True,
    gated: bool = False,
    risk: Risk = "R1",
    submit: bool = False,
    query_click: bool = False,
    setfocus_ok: bool = True,
    memory_order: tuple[Rung, ...] | None = None,
) -> Plan:
    return plan(
        verb=verb,
        role=role,
        patterns=None if patterns is None else frozenset(patterns),
        expand_state=expand_state,
        ladder_on=ladder_on,
        gated=gated,
        risk=risk,
        submit=submit,
        query_click=query_click,
        setfocus_ok=setfocus_ok,
        memory_order=memory_order,
    )


def _rec(rung: Rung, out: RungOutcome) -> RungRecord:
    sent = out in SENT_OUTCOMES
    return RungRecord(
        rung=rung,
        risk="R1",
        delivery=Delivery.DELIVERED_UNVERIFIED if sent else None,
        read_back=None,
        classes=frozenset({"none"}) if out in ("read_false", "no_effect") else frozenset(),
        tokens=frozenset(),
        unread=frozenset(),
        aim=None,
        outcome=out,
    )


def _next(
    p: Plan,
    tried: list[RungRecord],
    *,
    state_unchanged: bool | None = True,
    late_none: bool | None = True,
    focus_on_target: bool | None = True,
    interrupted: bool = False,
) -> Rung | None:
    return next_rung(
        plan=p,
        tried=tried,
        state_unchanged=state_unchanged,
        late_none=late_none,
        focus_on_target=focus_on_target,
        interrupted=interrupted,
    )


def _verdict(
    risk: Risk = "R1",
    *,
    submit: bool = False,
    why: typing.Any = None,  # Any: RiskWhy | None, kept loose to feed every literal
    refusal: typing.Any = None,  # Any: the refusal literal or None
    commit_text: typing.Any = None,  # Any: CommitText | None
    reasons: frozenset[typing.Any] = frozenset(),  # Any: AskReason members
) -> RiskVerdict:
    return RiskVerdict(
        risk=risk,
        submit=submit,
        why=why,
        refusal=refusal,
        commit_text=commit_text,
        reasons=reasons,
    )


def _report(
    classes: Iterable[EffectClass] = ("none",),
    tokens: Iterable[Token] = (),
    unread: Iterable[Unread] = (),
) -> EffectReport:
    cls = frozenset(classes)
    return EffectReport(
        classes=cls,
        tokens=frozenset(tokens),
        unread=frozenset(unread),
        primary=next(iter(cls), None),
        revealed_root=None,
        carriers=frozenset(),
        stable_after=True,
    )


def _act(delivery: Delivery, *, verb: str = "click") -> ActResult:
    code = None if delivery is Delivery.DELIVERED_VERIFIED else ErrorCode.VERIFY_TIMEOUT
    if delivery is Delivery.NOT_DELIVERED:
        code = ErrorCode.ELEMENT_NOT_ACTIONABLE
    return ActResult(action=ActionResult(verb=verb, delivery=delivery, code=code), read_back=None)


def _outcome(
    *,
    act: ActResult | None = None,
    report: EffectReport | None = None,
    intent: Intent = "activate",
    read_back: bool | None = None,
    interrupted_before_send: bool = False,
    aim_refused: bool = False,
    rating_refused: bool = False,
) -> RungOutcome:
    return outcome(
        act=act,
        report=report,
        intent=intent,
        read_back=read_back,
        interrupted_before_send=interrupted_before_send,
        aim_refused=aim_refused,
        rating_refused=rating_refused,
    )


SENT = _act(Delivery.DELIVERED_UNVERIFIED)

# --- the tables, exactly as 3.2 and 3.5 print them -------------------------------------------


def test_constants_are_the_design_values() -> None:
    assert MAX_SENDS == 3
    assert QUERY_SENDS == 2
    assert frozenset({"ENT", "SPC", "KEY"}) == KEY_RUNGS
    assert frozenset({"set_toggle", "select_item", "expand", "focus"}) == READ_BACK_INTENTS
    assert frozenset({"revealed", "content_changed", "navigated", "url_changed_in_place"}) == STRONG


def test_seed_order_per_intent() -> None:
    assert dict(SEED) == {
        "activate": ("INV", "ROW", "CLK", "ENT"),
        "set_toggle": ("TOG", "CLK", "SPC"),
        "select_item": ("SEL", "CLK", "SPC"),
        "expand": ("EXP", "CLK", "KEY"),
        "focus": ("SFO", "CLK"),
    }


def _cells(
    *items: tuple[str, str | None, str | None],
) -> tuple[tuple[str, str | None, str | None], ...]:
    return items


ROW_TABLE: dict[
    str, tuple[frozenset[str], frozenset[str], frozenset[str], dict[str, typing.Any]]
] = {
    # name: (roles, present, absent, {intent: ((rung, needs present, needs absent), ...)})
    "B1": (
        frozenset({"Button"}),
        frozenset({"toggle"}),
        frozenset(),
        {
            "activate": _cells(("INV", "invoke", None), ("CLK", None, None)),
            "set_toggle": _cells(("TOG", None, None), ("CLK", None, None), ("SPC", None, None)),
        },
    ),
    "B2": (
        frozenset({"Button"}),
        frozenset({"expand_collapse"}),
        frozenset({"toggle"}),
        {
            "activate": _cells(("INV", "invoke", None), ("CLK", None, None), ("ENT", None, None)),
            "expand": _cells(("EXP", None, None), ("CLK", None, "invoke"), ("KEY", None, "invoke")),
        },
    ),
    "B3": (
        frozenset({"Button"}),
        frozenset({"invoke"}),
        frozenset({"toggle", "expand_collapse"}),
        {"activate": _cells(("INV", None, None), ("CLK", None, None), ("ENT", None, None))},
    ),
    "B4": (
        frozenset({"Button"}),
        frozenset(),
        frozenset({"toggle", "expand_collapse", "invoke"}),
        {"activate": _cells(("CLK", None, None), ("ENT", None, None))},
    ),
    "S1": (
        frozenset({"SplitButton"}),
        frozenset({"invoke", "expand_collapse"}),
        frozenset(),
        {
            "activate": _cells(("INV", None, None), ("CLK", None, None)),
            "expand": _cells(("EXP", None, None)),
        },
    ),
    "H1": (
        frozenset({"Hyperlink"}),
        frozenset({"invoke"}),
        frozenset(),
        {"activate": _cells(("INV", None, None), ("CLK", None, None), ("ENT", None, None))},
    ),
    "M1": (
        frozenset({"MenuItem"}),
        frozenset({"expand_collapse"}),
        frozenset(),
        {
            "activate": _cells(("INV", "invoke", None), ("CLK", None, None), ("ENT", None, None)),
            "expand": _cells(("EXP", None, None), ("CLK", None, "invoke")),
        },
    ),
    "M2": (
        frozenset({"MenuItem"}),
        frozenset(),
        frozenset({"expand_collapse"}),
        {"activate": _cells(("INV", "invoke", None), ("CLK", None, None), ("ENT", None, None))},
    ),
    "C1": (
        frozenset({"CheckBox"}),
        frozenset({"toggle"}),
        frozenset(),
        {"set_toggle": _cells(("TOG", None, None), ("CLK", None, None), ("SPC", None, None))},
    ),
    "R1": (
        frozenset({"RadioButton", "TabItem"}),
        frozenset({"selection_item"}),
        frozenset(),
        {"select_item": _cells(("SEL", None, None), ("CLK", None, None), ("SPC", None, None))},
    ),
    "L1": (
        frozenset({"ListItem"}),
        frozenset({"selection_item"}),
        frozenset(),
        {
            "activate": _cells(
                ("INV", "invoke", None), ("ROW", "invoke", None), ("CLK", None, None)
            ),
            "set_toggle": _cells(("TOG", "toggle", None), ("CLK", "toggle", None)),
            "select_item": _cells(("SEL", None, None), ("CLK", None, None), ("SPC", None, None)),
            "expand": _cells(("EXP", "expand_collapse", None), ("CLK", "expand_collapse", None)),
        },
    ),
    "L2": (
        frozenset({"ListItem"}),
        frozenset({"invoke"}),
        frozenset({"selection_item"}),
        {"activate": _cells(("INV", None, None), ("ROW", None, None), ("CLK", None, None))},
    ),
    "T1": (
        frozenset({"TreeItem"}),
        frozenset({"expand_collapse"}),
        frozenset(),
        {
            "activate": _cells(("INV", "invoke", None), ("CLK", None, None)),
            "select_item": _cells(("SEL", "selection_item", None), ("CLK", "selection_item", None)),
            "expand": _cells(("EXP", None, None), ("CLK", None, "invoke"), ("KEY", None, "invoke")),
        },
    ),
    "D1": (
        frozenset({"DataItem"}),
        frozenset({"selection_item"}),
        frozenset(),
        {
            "activate": _cells(("INV", "invoke", None), ("CLK", None, None)),
            "select_item": _cells(("SEL", None, None), ("CLK", None, None)),
        },
    ),
    "F1": (
        frozenset({"Edit", "ComboBox", "Document"}),
        frozenset(),
        frozenset(),
        {"focus": _cells(("SFO", None, None), ("CLK", None, None))},
    ),
    "P1": (
        frozenset({"Text", "Image", "Group", "Custom", "Pane"}),
        frozenset(),
        frozenset({"invoke", "toggle", "selection_item", "expand_collapse", "range_value"}),
        {"activate": _cells(("CLK", None, None))},
    ),
}


def test_control_type_table_is_exactly_the_design_rows() -> None:
    got = {
        row.name: (
            row.roles,
            row.present,
            row.absent,
            {intent: tuple(cell) for intent, cell in row.cells.items()},
        )
        for row in ROWS
    }
    assert [row.name for row in ROWS] == list(ROW_TABLE)
    assert got == ROW_TABLE


def test_every_cell_is_in_seed_order() -> None:
    for row in ROWS:
        for intent, cell in row.cells.items():
            rungs = [rung for rung, _p, _a in cell]
            seed = SEED[intent]
            assert rungs == sorted(rungs, key=seed.index), (row.name, intent)


def _roles() -> set[str]:
    return set().union(*(row.roles for row in ROWS)) | {"Slider", "Spinner", "List", "Window"}


def _pattern_sets() -> Iterable[frozenset[PatternName]]:
    for n in range(len(ALL_PATTERNS) + 1):
        for combo in itertools.combinations(ALL_PATTERNS, n):
            yield frozenset(combo)


def test_control_rows_are_mutually_exclusive() -> None:
    for role in _roles():
        for patterns in _pattern_sets():
            matching = [
                row.name
                for row in ROWS
                if role in row.roles and row.present <= patterns and not row.absent & patterns
            ]
            assert len(matching) <= 1, (role, sorted(patterns), matching)


def test_button_with_invoke_and_toggle_is_b1_only() -> None:
    patterns: tuple[PatternName, ...] = ("invoke", "toggle")
    click = _plan(verb="click", patterns=patterns)
    assert (click.row, click.order) == ("B1", ("INV", "CLK"))
    check = _plan(verb="check", patterns=patterns)
    assert (check.row, check.order) == ("B1", ("TOG", "CLK", "SPC"))
    expand = _plan(verb="expand", patterns=patterns)
    assert (expand.row, expand.order, expand.max_sends) == ("B1", (), 1)


def test_button_with_invoke_and_expand_collapse_is_b2_only() -> None:
    patterns: tuple[PatternName, ...] = ("invoke", "expand_collapse")
    click = _plan(verb="click", patterns=patterns)
    assert (click.row, click.order) == ("B2", ("INV", "CLK", "ENT"))
    assert _plan(verb="expand", patterns=patterns).order == ("EXP",)
    assert _plan(verb="expand", patterns=("expand_collapse",)).order == ("EXP", "CLK", "KEY")


def test_expand_never_invokes_an_element_that_also_expands() -> None:
    """[V2.207] (2): on an element exposing Invoke and ExpandCollapse, expand offers EXP only."""
    for role in _roles():
        for patterns in _pattern_sets():
            if not {"invoke", "expand_collapse"} <= patterns:
                continue
            for verb in ("expand", "collapse"):
                order = _plan(verb=verb, role=role, patterns=patterns).order
                assert order in ((), ("EXP",)), (role, sorted(patterns), order)


def test_key_rung_only_on_tree_item_and_button() -> None:
    for role in _roles():
        for patterns in _pattern_sets():
            for intent in INTENTS:
                order = _plan(verb=VERB_OF[intent], role=role, patterns=patterns).order
                if "KEY" in order:
                    assert role in ("TreeItem", "Button"), (role, intent)
                    assert intent == "expand"
                if "ENT" in order:
                    assert intent == "activate"


def test_menu_item_has_no_key_rung() -> None:
    assert _plan(verb="expand", role="MenuItem", patterns=("expand_collapse",)).order == (
        "EXP",
        "CLK",
    )


def test_pattern_name_equals_focus_hit_patterns() -> None:
    assert frozenset(ALL_PATTERNS) == focus_hit.PATTERNS


def test_row_rung_only_on_a_list_item_exposing_invoke() -> None:
    with_invoke = _plan(role="ListItem", patterns=("selection_item", "invoke"))
    assert with_invoke.order == ("INV", "ROW", "CLK")
    assert _plan(role="ListItem", patterns=("selection_item",)).order == ("CLK",)
    for role in _roles():
        for patterns in _pattern_sets():
            if "ROW" in _plan(role=role, patterns=patterns).order:
                assert role == "ListItem"
                assert "invoke" in patterns


def test_row_kept_cells_follow_needs() -> None:
    tree: tuple[PatternName, ...] = ("expand_collapse", "selection_item")
    assert _plan(verb="click", role="TreeItem", patterns=tree).order == ("CLK",)
    assert _plan(verb="select", role="TreeItem", patterns=tree).order == ("SEL", "CLK")
    assert _plan(verb="select", role="TreeItem", patterns=("expand_collapse",)).order == ()
    assert _plan(verb="check", role="ListItem", patterns=("selection_item",)).order == ()
    assert _plan(verb="check", role="ListItem", patterns=("selection_item", "toggle")).order == (
        "TOG",
        "CLK",
    )


def test_list_item_rows_l1_and_l2_never_overlap() -> None:
    """[V2.223] (1), [V2.226]: every pattern combination of a ListItem matches exactly one row
    or none: L1 with SelectionItem, L2 with Invoke and no SelectionItem, none otherwise."""
    for patterns in _pattern_sets():
        matching = [
            row.name
            for row in ROWS
            if "ListItem" in row.roles and row.present <= patterns and not row.absent & patterns
        ]
        if "selection_item" in patterns:
            want = ["L1"]
        elif "invoke" in patterns:
            want = ["L2"]
        else:
            want = []
        assert matching == want, sorted(patterns)
        assert _plan(role="ListItem", patterns=patterns).row == (want[0] if want else None)


def test_l2_list_item_with_invoke_and_no_selection_item_activates_inv_row_clk() -> None:
    """[V2.223] (1), measured on a web page: a plain list item exposes Invoke and no
    SelectionItem; the row-link rung is now reachable on it. Every other intent gets an empty
    order."""
    for patterns in _pattern_sets():
        if "selection_item" in patterns or "invoke" not in patterns:
            continue
        click = _plan(role="ListItem", patterns=patterns)
        want = ("INV", "ROW", "CLK")
        assert (click.row, click.order, click.max_sends) == ("L2", want, MAX_SENDS), patterns
        for intent in INTENTS:
            if intent == "activate":
                continue
            other = _plan(verb=VERB_OF[intent], role="ListItem", patterns=patterns)
            assert (other.row, other.order, other.max_sends) == ("L2", (), 1), (intent, patterns)


def test_list_item_with_neither_invoke_nor_selection_item_keeps_todays_path() -> None:
    """[V2.226]: no row matches, so every intent gets an empty order and the executor's own
    route stays."""
    for patterns in _pattern_sets():
        if patterns & {"invoke", "selection_item"}:
            continue
        for intent in INTENTS:
            p = _plan(verb=VERB_OF[intent], role="ListItem", patterns=patterns)
            assert p.row is None, (intent, sorted(patterns))
            _assert_no_ladder(p)


def test_l2_keeps_the_existing_rules() -> None:
    inv: tuple[PatternName, ...] = ("invoke",)
    _assert_no_ladder(_plan(role="ListItem", patterns=inv, gated=True))
    _assert_no_ladder(_plan(role="ListItem", patterns=inv, risk="R2"))
    _assert_no_ladder(_plan(role="ListItem", patterns=inv, submit=True))
    _assert_no_ladder(_plan(role="ListItem", patterns=inv, ladder_on=False))
    query = _plan(role="ListItem", patterns=inv, submit=True, query_click=True)
    assert (query.order, query.max_sends) == (("INV", "ROW", "CLK"), QUERY_SENDS)
    memo = _plan(role="ListItem", patterns=inv, memory_order=("ROW", "ENT"))
    assert (memo.order, memo.reordered) == (("ROW", "INV", "CLK"), True)
    p = _plan(role="ListItem", patterns=inv)
    tried = [_rec("INV", "no_effect"), _rec("ROW", "no_effect"), _rec("CLK", "no_effect")]
    assert _next(p, tried[:1]) == "ROW"
    assert _next(p, tried[:2]) == "CLK"
    assert _next(p, tried) is None


def test_list_item_with_selection_item_is_still_l1() -> None:
    l1 = ROW_TABLE["L1"][3]
    for patterns in _pattern_sets():
        if "selection_item" not in patterns:
            continue
        for intent in INTENTS:
            p = _plan(verb=VERB_OF[intent], role="ListItem", patterns=patterns)
            assert p.row == "L1"
            cell = l1.get(intent, ())
            want = tuple(r for r, need, _a in cell if need is None or need in patterns)
            if intent == "expand" and {"invoke", "expand_collapse"} <= patterns:
                want = tuple(r for r in want if r == "EXP")
            assert p.order == want, (intent, sorted(patterns))


def test_text_like_role_is_click_only_and_refused_with_an_acting_pattern() -> None:
    assert _plan(role="Group", patterns=("value",)).order == ("CLK",)
    assert _plan(role="Group", patterns=()).row == "P1"
    for acting in ("invoke", "toggle", "selection_item", "expand_collapse", "range_value"):
        assert _plan(role="Group", patterns=(acting,)).order == ()


# --- the no-ladder cases: empty order, today's path -----------------------------------------


def _assert_no_ladder(p: Plan) -> None:
    assert p.order == ()
    assert p.max_sends == 1
    assert p.reordered is False


def test_empty_order_is_todays_path_in_every_no_ladder_case() -> None:
    base = _plan()
    assert base.order == ("INV", "CLK", "ENT")
    _assert_no_ladder(_plan(ladder_on=False))
    _assert_no_ladder(_plan(gated=True))
    _assert_no_ladder(_plan(risk="R2"))
    _assert_no_ladder(_plan(risk="R3"))
    _assert_no_ladder(_plan(submit=True))
    _assert_no_ladder(_plan(verb="type"))
    _assert_no_ladder(_plan(role="Slider", patterns=("range_value",)))
    _assert_no_ladder(_plan(verb="check", patterns=("invoke",)))
    _assert_no_ladder(_plan(patterns=None))
    for state in (None, "leaf", "partial"):
        _assert_no_ladder(_plan(verb="expand", patterns=("expand_collapse",), expand_state=state))
    _assert_no_ladder(_plan(verb="focus", role="Edit", patterns=("value",), setfocus_ok=False))
    _assert_no_ladder(_plan(memory_order=("CLK",), ladder_on=False))


def test_no_ladder_plan_carries_no_row_or_intent_when_nothing_was_matched() -> None:
    assert _plan(ladder_on=False).row is None
    assert _plan(verb="type").intent is None
    assert _plan(patterns=None).row is None


def test_expand_open_or_collapsed_states_keep_the_ladder() -> None:
    for state in ("collapsed", "expanded"):
        p = _plan(
            verb="collapse", role="TreeItem", patterns=("expand_collapse",), expand_state=state
        )
        assert p.order == ("EXP", "CLK", "KEY")
    assert _plan(verb="click", patterns=("invoke",), expand_state="leaf").order == (
        "INV",
        "CLK",
        "ENT",
    )


def test_ladder_never_runs_at_r2_or_r3() -> None:
    for risk in ("R2", "R3"):
        for intent in INTENTS:
            for query in (False, True):
                p = _plan(verb=VERB_OF[intent], risk=risk, query_click=query, submit=query)
                _assert_no_ladder(p)
                assert _next(p, [_rec("INV", "no_effect")]) is None


def test_gated_act_refuses_any_rung() -> None:
    p = _plan(gated=True, memory_order=("CLK", "INV"))
    _assert_no_ladder(p)
    assert _next(p, [_rec("INV", "no_effect")]) is None


def test_type_never_gets_a_rung() -> None:
    assert intent_of("type") is None
    _assert_no_ladder(_plan(verb="type", role="Edit", patterns=("value",)))


def test_choose_gets_no_second_send() -> None:
    assert intent_of("choose") is None
    p = _plan(verb="choose", role="ComboBox", patterns=("expand_collapse", "value"))
    _assert_no_ladder(p)
    assert _next(p, [_rec("CHO", "no_effect")]) is None


def test_intent_of_maps_the_listed_verbs() -> None:
    assert {verb: intent_of(verb) for verb in VERB_OF.values()} == {
        "click": "activate",
        "check": "set_toggle",
        "select": "select_item",
        "expand": "expand",
        "focus": "focus",
    }
    assert intent_of("uncheck") == "set_toggle"
    assert intent_of("collapse") == "expand"


def test_intent_of_is_none_for_unlisted_verbs() -> None:
    for verb in ("choose", "type", "press", "wait", "scroll", "open", "switch", "", "CLICK", "x"):
        assert intent_of(verb) is None, verb


def test_sfo_offered_only_with_setfocus_ok() -> None:
    for role in ("Edit", "ComboBox", "Document"):
        assert _plan(verb="focus", role=role, patterns=("value",)).order == ("SFO", "CLK")
        assert _plan(verb="focus", role=role, patterns=(), setfocus_ok=False).order == ()
    for role in _roles():
        for patterns in _pattern_sets():
            for intent in INTENTS:
                p = _plan(verb=VERB_OF[intent], role=role, patterns=patterns, setfocus_ok=False)
                assert "SFO" not in p.order


def test_wheel_is_never_a_rung() -> None:
    assert not [r for r in typing.get_args(Rung) if "wheel" in r.casefold()]
    assert intent_of("scroll") is None
    assert not [
        n for n in ast.walk(ast.parse(SOURCE)) if isinstance(n, ast.Constant) and n.value == "wheel"
    ]


def test_siv_never_in_order_and_not_counted() -> None:
    for role in _roles():
        for patterns in _pattern_sets():
            for intent in INTENTS:
                assert "SIV" not in _plan(verb=VERB_OF[intent], role=role, patterns=patterns).order
    p = _plan()
    siv = _rec("SIV", "not_sent")
    tried = [siv, _rec("INV", "no_effect"), siv, _rec("CLK", "no_effect"), siv]
    assert _next(p, tried) == "ENT"
    assert _next(p, [*tried, _rec("ENT", "no_effect"), siv]) is None


def test_toggle_calls_at_most_two_across_rungs() -> None:
    """TOG appears at most once in any order and never runs twice; v1's TOG holds its own
    two-call limit, so the rule follows from "never twice" (3.2 Counting)."""
    for role in _roles():
        for patterns in _pattern_sets():
            for intent in INTENTS:
                order = _plan(verb=VERB_OF[intent], role=role, patterns=patterns).order
                assert order.count("TOG") <= 1
    p = _plan(verb="check", role="CheckBox", patterns=("toggle",))
    assert _next(p, [_rec("TOG", "read_false")]) == "CLK"
    assert _next(p, [_rec("TOG", "read_false"), _rec("CLK", "read_false")]) == "SPC"


# --- memory ----------------------------------------------------------------------------------


def test_memory_order_unnamed_rungs_follow_in_seed_order_foreign_dropped() -> None:
    p = _plan(memory_order=("ENT", "SEL", "ENT"))
    assert p.order == ("ENT", "INV", "CLK")
    assert p.reordered is True
    same = _plan(memory_order=("INV", "CLK", "ENT"))
    assert (same.order, same.reordered) == (("INV", "CLK", "ENT"), False)
    foreign_only = _plan(memory_order=("TOG", "ROW"))
    assert (foreign_only.order, foreign_only.reordered) == (("INV", "CLK", "ENT"), False)
    empty = _plan(memory_order=())
    assert (empty.order, empty.reordered) == (("INV", "CLK", "ENT"), False)


def test_memory_may_reorder_rungs_but_never_add_one() -> None:
    every: tuple[Rung, ...] = typing.get_args(Rung)
    for role in _roles():
        for patterns in _pattern_sets():
            for intent in INTENTS:
                base = _plan(verb=VERB_OF[intent], role=role, patterns=patterns)
                memo = _plan(
                    verb=VERB_OF[intent],
                    role=role,
                    patterns=patterns,
                    memory_order=tuple(reversed(every)),
                )
                assert sorted(memo.order) == sorted(base.order)
                assert memo.max_sends == base.max_sends


# --- counting --------------------------------------------------------------------------------


def test_first_send_counts_toward_three() -> None:
    p = _plan(role="ListItem", patterns=("selection_item", "invoke"))
    assert (p.order, p.max_sends) == (("INV", "ROW", "CLK"), MAX_SENDS)
    tried = [_rec("INV", "no_effect"), _rec("ROW", "no_effect")]
    assert _next(p, tried[:1]) == "ROW"
    assert _next(p, tried) == "CLK"
    four = _plan(verb="click", role="Button", patterns=("expand_collapse", "invoke"))
    assert four.order == ("INV", "CLK", "ENT")
    tried3 = [_rec("INV", "no_effect"), _rec("CLK", "no_effect"), _rec("ENT", "no_effect")]
    assert _next(four, tried3) is None


def test_three_sends_cap_with_memory_order_of_four_candidates() -> None:
    p = _plan(role="ListItem", patterns=("selection_item", "invoke"), memory_order=("CLK",))
    assert p.order == ("CLK", "INV", "ROW")
    tried = [_rec("CLK", "no_effect"), _rec("INV", "no_effect"), _rec("ROW", "no_effect")]
    assert _next(p, tried) is None


def test_query_click_gets_exactly_one_more_rung() -> None:
    p = _plan(submit=True, query_click=True)
    assert (p.order, p.max_sends) == (("INV", "CLK", "ENT"), QUERY_SENDS)
    assert _next(p, [_rec("INV", "no_effect")]) == "CLK"
    assert _next(p, [_rec("INV", "no_effect"), _rec("CLK", "no_effect")]) is None


def test_aim_refused_rung_counts_as_tried() -> None:
    p = _plan()
    tried = [_rec("INV", "no_effect"), _rec("CLK", "aim_refused")]
    assert _next(p, tried) == "ENT"
    assert _next(p, [*tried, _rec("ENT", "no_effect")]) is None
    q = _plan(submit=True, query_click=True)
    assert _next(q, tried) is None


def test_same_rung_never_twice_in_one_action() -> None:
    p = _plan(memory_order=("CLK", "INV", "CLK"))
    assert p.order == ("CLK", "INV", "ENT")
    assert _next(p, [_rec("CLK", "aim_refused")]) == "INV"
    assert _next(p, [_rec("CLK", "aim_refused"), _rec("INV", "no_effect")]) == "ENT"
    order = _plan(role="ListItem", patterns=("selection_item", "invoke")).order
    assert len(order) == len(set(order))
    tried_off_plan = [_rec("INV", "no_effect"), _rec("CLK", "aim_refused")]
    assert _next(_plan(), tried_off_plan) == "ENT"


# --- next_rung's conditions ------------------------------------------------------------------


def test_unread_read_back_ends_the_ladder() -> None:
    p = _plan(verb="select", role="RadioButton", patterns=("selection_item",))
    assert _next(p, [_rec("SEL", "read_unread")]) is None
    assert _next(p, [_rec("SEL", "read_false")]) == "CLK"


def test_false_read_back_needs_unchanged_live_reread() -> None:
    p = _plan(verb="check", role="CheckBox", patterns=("toggle",))
    tried = [_rec("TOG", "read_false")]
    assert _next(p, tried, state_unchanged=True) == "CLK"
    assert _next(p, tried, state_unchanged=False) is None
    assert _next(p, tried, state_unchanged=None) is None


def test_state_reread_before_every_rung_already_wanted_sends_nothing() -> None:
    p = _plan(verb="check", role="CheckBox", patterns=("toggle",))
    assert _next(p, [_rec("TOG", "read_false")], state_unchanged=False) is None
    assert _next(p, [_rec("TOG", "read_false"), _rec("CLK", "already")]) is None
    assert _outcome(act=ActResult(ActionResult.already_satisfied("check"), None)) == "already"


def test_late_effect_before_a_rung_ends_the_ladder() -> None:
    p = _plan()
    tried = [_rec("INV", "no_effect")]
    assert _next(p, tried, late_none=True) == "CLK"
    assert _next(p, tried, late_none=False) is None
    assert _next(p, tried, late_none=None) is None


def test_read_back_intent_ignores_late_none_after_a_non_key_rung() -> None:
    p = _plan(verb="check", role="CheckBox", patterns=("toggle",))
    assert _next(p, [_rec("TOG", "read_false")], late_none=None) == "CLK"


def test_key_rung_in_read_back_intent_needs_read_false_and_late_none() -> None:
    p = _plan(verb="check", role="CheckBox", patterns=("toggle",), memory_order=("SPC",))
    assert p.order == ("SPC", "TOG", "CLK")
    tried = [_rec("SPC", "read_false")]
    assert _next(p, tried, late_none=True, state_unchanged=True) == "TOG"
    assert _next(p, tried, late_none=False, state_unchanged=True) is None
    assert _next(p, tried, late_none=None, state_unchanged=True) is None
    assert _next(p, tried, late_none=True, state_unchanged=False) is None
    assert _next(p, [_rec("SPC", "no_effect")]) is None


def test_activate_needs_no_effect_not_read_false() -> None:
    p = _plan()
    assert _next(p, [_rec("INV", "read_false")]) is None
    assert _next(p, [_rec("INV", "no_effect")], state_unchanged=None) == "CLK"


def test_after_aim_refused_checks_use_last_sent_or_fresh_only() -> None:
    toggle = _plan(verb="check", role="CheckBox", patterns=("toggle",), memory_order=("CLK",))
    assert toggle.order == ("CLK", "TOG", "SPC")
    first_refused = [_rec("CLK", "aim_refused")]
    assert _next(toggle, first_refused, state_unchanged=True, late_none=None) == "TOG"
    assert _next(toggle, first_refused, state_unchanged=False) is None
    assert _next(toggle, first_refused, state_unchanged=None) is None
    click = _plan(memory_order=("CLK",))
    assert _next(click, [_rec("CLK", "aim_refused")], late_none=True, state_unchanged=None) == "INV"
    assert _next(click, [_rec("CLK", "aim_refused")], late_none=False) is None
    spc_first = _plan(
        verb="check", role="CheckBox", patterns=("toggle",), memory_order=("SPC", "CLK")
    )
    after_key = [_rec("SPC", "read_false"), _rec("CLK", "aim_refused")]
    assert _next(spc_first, after_key, late_none=True) == "TOG"
    assert _next(spc_first, after_key, late_none=False) is None
    assert _next(spc_first, after_key, state_unchanged=False) is None


def test_unsent_rung_other_than_aim_refused_ends_the_ladder() -> None:
    p = _plan()
    for out in ("not_sent", "rating_refused", "stopped", "already"):
        assert _next(p, [_rec("INV", "no_effect"), _rec("CLK", out)]) is None, out
        assert _next(p, [_rec("INV", out)]) is None, out


def test_verified_actuation_is_never_retried() -> None:
    for intent in INTENTS:
        p = _plan(verb=VERB_OF[intent], role="Button", patterns=("invoke",))
        assert _next(p, [_rec("INV", "verified")]) is None
    assert (
        _next(_plan(verb="check", role="CheckBox", patterns=("toggle",)), [_rec("TOG", "verified")])
        is None
    )


def test_uncertain_delivery_gets_no_rung() -> None:
    assert _next(_plan(), [_rec("INV", "uncertain")]) is None
    assert _outcome(act=_act(Delivery.DELIVERY_UNCERTAIN), report=_report()) == "uncertain"


def test_any_class_but_none_ends_the_ladder() -> None:
    assert _next(_plan(), [_rec("INV", "effect")]) is None
    for cls in typing.get_args(EffectClass):
        if cls == "none":
            continue
        got = _outcome(act=SENT, report=_report((cls,)))
        assert got in ("effect", "verified", "uncertain"), cls
        rb = _outcome(act=SENT, report=_report((cls,)), intent="set_toggle", read_back=False)
        assert rb in ("effect", "uncertain"), cls


def test_no_rung_after_any_token_unknown_or_unread() -> None:
    for tok in typing.get_args(Token):
        if tok == "moved":
            continue
        assert _outcome(act=SENT, report=_report(tokens=(tok,))) == "effect", tok
        assert (
            _outcome(act=SENT, report=_report(tokens=(tok,)), intent="expand", read_back=False)
            == "effect"
        )
    assert _outcome(act=SENT, report=_report(tokens=("moved",))) == "no_effect"
    assert _outcome(act=SENT, report=_report(("unknown",))) == "uncertain"
    for unread in typing.get_args(Unread):
        assert _outcome(act=SENT, report=_report(unread=(unread,))) == "uncertain"
        assert (
            _outcome(act=SENT, report=_report(unread=(unread,)), intent="focus", read_back=True)
            == "uncertain"
        )


def test_key_rung_needs_live_focus_on_the_target() -> None:
    p = _plan(verb="check", role="CheckBox", patterns=("toggle",))
    tried = [_rec("TOG", "read_false"), _rec("CLK", "aim_refused")]
    assert _next(p, tried, focus_on_target=True) == "SPC"
    assert _next(p, tried, focus_on_target=False) is None
    assert _next(p, tried, focus_on_target=None) is None
    assert _next(p, tried[:1], focus_on_target=None) == "CLK"


def test_kill_between_rungs_sends_nothing_more() -> None:
    p = _plan()
    assert _next(p, [_rec("INV", "no_effect")], interrupted=True) is None
    assert (
        _outcome(interrupted_before_send=True, aim_refused=True, rating_refused=True) == "stopped"
    )
    assert _next(p, [_rec("INV", "no_effect"), _rec("CLK", "stopped")]) is None


def test_no_send_yet_gives_no_rung() -> None:
    assert _next(_plan(), []) is None
    assert _next(_plan(), [_rec("SIV", "not_sent")]) is None


# --- outcome ---------------------------------------------------------------------------------


def test_outcome_rules_in_order() -> None:
    skipped = ActResult(ActionResult.already_satisfied("check"), None)
    not_sent = _act(Delivery.NOT_DELIVERED)
    uncertain = _act(Delivery.DELIVERY_UNCERTAIN)
    # 1 stopped beats everything
    assert _outcome(act=SENT, report=_report(), interrupted_before_send=True) == "stopped"
    # 2 rating_refused, then aim_refused
    assert _outcome(rating_refused=True, aim_refused=True) == "rating_refused"
    assert _outcome(aim_refused=True) == "aim_refused"
    # 3 already, 4 not_sent (act None included)
    assert _outcome(act=skipped, intent="set_toggle") == "already"
    assert _outcome(act=not_sent, report=_report()) == "not_sent"
    assert _outcome(act=None, report=_report()) == "not_sent"
    # 5 uncertain: delivery, no report, unknown, unread
    assert _outcome(act=uncertain, report=_report(), intent="focus", read_back=True) == "uncertain"
    assert _outcome(act=SENT, report=None) == "uncertain"
    assert _outcome(act=SENT, report=None, intent="set_toggle", read_back=True) == "uncertain"
    assert _outcome(act=SENT, report=_report(("unknown", "revealed"))) == "uncertain"
    assert _outcome(act=SENT, report=_report(unread=("url",))) == "uncertain"
    # 6 read-back intents
    for intent in sorted(READ_BACK_INTENTS):
        assert (
            _outcome(act=SENT, report=_report(("revealed",)), intent=intent, read_back=True)
            == "verified"
        )
        assert (
            _outcome(act=SENT, report=_report(("own_state",)), intent=intent, read_back=False)
            == "effect"
        )
        assert (
            _outcome(act=SENT, report=_report(("own_state",)), intent=intent, read_back=None)
            == "effect"
        )
        assert _outcome(act=SENT, report=_report(), intent=intent, read_back=None) == "read_unread"
        assert _outcome(act=SENT, report=_report(), intent=intent, read_back=False) == "read_false"
        assert (
            _outcome(act=SENT, report=_report(tokens=("moved",)), intent=intent, read_back=False)
            == "read_false"
        )
    # 7 activate: strong, proven none, else effect
    for cls in sorted(STRONG):
        assert _outcome(act=SENT, report=_report((cls,))) == "verified"
    assert _outcome(act=SENT, report=_report(("revealed", "own_state"))) == "verified"
    assert _outcome(act=SENT, report=_report(("revealed",), tokens=("moved",))) == "verified"
    assert _outcome(act=SENT, report=_report(("revealed",), tokens=("rerendered",))) == "verified"
    assert _outcome(act=SENT, report=_report(("revealed",), tokens=("frame_changed",))) == "effect"
    assert (
        _outcome(act=SENT, report=_report(("navigated",), tokens=("windows_changed",))) == "effect"
    )
    for weak in ("own_state", "own_value", "focus", "dialog_opened"):
        assert _outcome(act=SENT, report=_report((weak,))) == "effect"
    assert _outcome(act=SENT, report=_report()) == "no_effect"
    assert _outcome(act=_act(Delivery.DELIVERED_VERIFIED), report=_report()) == "no_effect"
    assert _outcome(act=SENT, report=_report((), tokens=("moved",))) == "effect"
    assert _outcome(act=SENT, report=_report(("none", "focus"))) == "effect"


def test_read_back_intent_requires_proven_none_for_read_false() -> None:
    assert _outcome(act=SENT, report=_report(()), intent="expand", read_back=False) == "effect"
    assert (
        _outcome(act=SENT, report=_report(("none", "focus")), intent="expand", read_back=False)
        == "effect"
    )


def test_outcome_sent_set_matches_the_shared_constant() -> None:
    produced_sent = {
        _outcome(act=SENT, report=_report(("revealed",))),
        _outcome(act=SENT, report=_report(), intent="focus", read_back=False),
        _outcome(act=SENT, report=_report(), intent="focus", read_back=None),
        _outcome(act=SENT, report=_report()),
        _outcome(act=SENT, report=_report(("focus",))),
        _outcome(act=SENT, report=None),
    }
    assert produced_sent == SENT_OUTCOMES


# --- the per-rung rating ---------------------------------------------------------------------


def test_each_rung_is_rated_on_its_own_input_with_the_declared_floor() -> None:
    assert rung_may_send(_verdict("R0"), floor="R0", query_rung=False)
    assert rung_may_send(_verdict("R0"), floor="R1", query_rung=False)
    assert rung_may_send(_verdict("R1"), floor="R0", query_rung=False)
    assert not rung_may_send(_verdict("R0"), floor="R2", query_rung=False)
    assert not rung_may_send(_verdict("R0"), floor="R3", query_rung=False)
    assert not rung_may_send(_verdict("R2"), floor="R0", query_rung=False)
    assert not rung_may_send(_verdict("R3"), floor="R1", query_rung=False)


def test_rung_rated_submit_caution_or_above_r1_is_never_sent() -> None:
    assert not rung_may_send(_verdict("R1", submit=True), floor="R1", query_rung=False)
    for why in ("query_caution", "foreign_draft"):
        assert not rung_may_send(_verdict("R1", why=why), floor="R1", query_rung=False), why
        assert not rung_may_send(_verdict("R1", why=why, submit=True), floor="R1", query_rung=True)
    for plain in ("state_floor", "enter_field", "deny_pattern", None):
        assert rung_may_send(_verdict("R1", why=plain), floor="R1", query_rung=False), plain
    assert not rung_may_send(_verdict("R1", refusal="text_changed"), floor="R1", query_rung=False)
    assert not rung_may_send(_verdict("R1", commit_text="span"), floor="R1", query_rung=False)
    for reason in ("generated_text", "text_changed", "submit_pending_text"):
        assert not rung_may_send(
            _verdict("R1", reasons=frozenset({reason})), floor="R1", query_rung=False
        ), reason


def test_query_rung_rerated_and_refused_when_no_longer_a_query() -> None:
    query = _verdict("R1", submit=True, why="enter_field")
    assert rung_may_send(query, floor="R1", query_rung=True)
    assert rung_may_send(_verdict("R0", submit=True), floor="R0", query_rung=True)
    no_longer = _verdict("R2", submit=True, why="enter_field", reasons=frozenset({"text_changed"}))
    assert not rung_may_send(no_longer, floor="R1", query_rung=True)
    assert not rung_may_send(_verdict("R1", submit=False), floor="R1", query_rung=True)
    assert not rung_may_send(_verdict("R2", submit=True), floor="R1", query_rung=True)
    assert not rung_may_send(query, floor="R2", query_rung=True)


# --- the design's worked examples ------------------------------------------------------------


def test_worked_example_activate() -> None:
    p = _plan(role="Button", patterns=("invoke",))
    assert (p.row, p.order, p.max_sends) == ("B3", ("INV", "CLK", "ENT"), 3)
    first = _outcome(act=SENT, report=_report())
    assert first == "no_effect"
    tried = [_rec("INV", first)]
    assert _next(p, tried, late_none=True, focus_on_target=False) == "CLK"
    assert rung_may_send(_verdict("R1"), floor="R1", query_rung=False)
    second = _outcome(act=SENT, report=_report(("content_changed",)))
    assert second == "verified"
    assert _next(p, [*tried, _rec("CLK", second)]) is None


def test_worked_example_query_click() -> None:
    p = _plan(role="Button", patterns=("invoke",), submit=True, query_click=True)
    assert (p.order, p.max_sends) == (("INV", "CLK", "ENT"), 2)
    tried = [_rec("INV", "no_effect")]
    assert _next(p, tried) == "CLK"
    changed = _verdict("R2", submit=True, reasons=frozenset({"text_changed"}))
    assert not rung_may_send(changed, floor="R1", query_rung=p.max_sends == QUERY_SENDS)
    assert _outcome(rating_refused=True) == "rating_refused"
    assert _next(p, [*tried, _rec("CLK", "rating_refused")]) is None


def test_worked_example_set_toggle() -> None:
    p = _plan(verb="check", role="CheckBox", patterns=("toggle", "value"))
    assert (p.row, p.order) == ("C1", ("TOG", "CLK", "SPC"))
    first = _outcome(act=SENT, report=_report(), intent="set_toggle", read_back=False)
    assert first == "read_false"
    assert _next(p, [_rec("TOG", first)], state_unchanged=True) == "CLK"
    tried = [_rec("TOG", first), _rec("CLK", "aim_refused")]
    assert _next(p, tried, state_unchanged=True, focus_on_target=False) is None


def test_worked_example_select_item() -> None:
    p = _plan(verb="select", role="RadioButton", patterns=("selection_item",))
    assert (p.row, p.order) == ("R1", ("SEL", "CLK", "SPC"))
    first = _outcome(act=SENT, report=_report(), intent="select_item", read_back=None)
    assert first == "read_unread"
    assert _next(p, [_rec("SEL", first)]) is None


def test_worked_example_expand() -> None:
    p = _plan(verb="expand", role="TreeItem", patterns=("expand_collapse", "selection_item"))
    assert (p.row, p.order) == ("T1", ("EXP", "CLK", "KEY"))
    first = _outcome(act=SENT, report=_report(), intent="expand", read_back=False)
    assert _next(p, [_rec("EXP", first)], state_unchanged=True) == "CLK"
    second = _outcome(act=SENT, report=_report(("revealed",)), intent="expand", read_back=True)
    assert second == "verified"
    assert _next(p, [_rec("EXP", first), _rec("CLK", second)]) is None
    leaf = _plan(
        verb="expand",
        role="TreeItem",
        patterns=("expand_collapse", "selection_item"),
        expand_state="leaf",
    )
    _assert_no_ladder(leaf)


def test_worked_example_expand_key_rung() -> None:
    p = _plan(verb="expand", role="Button", patterns=("expand_collapse",))
    assert (p.row, p.order) == ("B2", ("EXP", "CLK", "KEY"))
    tried = [_rec("EXP", "read_false"), _rec("CLK", "read_false")]
    assert _next(p, tried, state_unchanged=True, focus_on_target=True) == "KEY"
    assert _next(p, [*tried, _rec("KEY", "read_false")]) is None


def test_worked_example_focus() -> None:
    p = _plan(verb="focus", role="Edit", patterns=("value",), risk="R0")
    assert (p.row, p.order) == ("F1", ("SFO", "CLK"))
    first = _outcome(act=SENT, report=_report(), intent="focus", read_back=False)
    assert _next(p, [_rec("SFO", first)], state_unchanged=True) == "CLK"
    assert _outcome(act=SENT, report=_report(), intent="focus", read_back=True) == "verified"
    _assert_no_ladder(_plan(verb="focus", role="Edit", patterns=("value",), setfocus_ok=False))


# --- purity and scope ------------------------------------------------------------------------

BANNED_WORDS = (
    "chrome",
    "chromium",
    "edge",
    "firefox",
    "msedge",
    "notepad",
    "wordpad",
    "calc",
    "calculator",
    "explorer",
    "google",
    "gmail",
    "amazon",
    "http",
    "https",
    "www",
    "com",
    "exe",
)


def test_no_app_host_or_browser_literal_in_ladder() -> None:
    words = {
        word
        for node in ast.walk(ast.parse(SOURCE))
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
        for word in re.findall(r"[a-z0-9]+", node.value.casefold())
    }
    assert words
    assert not words & set(BANNED_WORDS)


def test_ladder_is_pure() -> None:
    """No UIA, no input, no I/O, no clock: the module imports only typing, dataclasses, the
    delivery enum and the shared literals at run time."""
    tree = ast.parse(SOURCE)
    runtime_imports: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.ImportFrom):
            runtime_imports.add(node.module or "")
        elif isinstance(node, ast.Import):
            runtime_imports.update(a.name for a in node.names)
    assert runtime_imports <= {
        "__future__",
        "collections.abc",
        "dataclasses",
        "typing",
        "steerai.action.dispositions",
        "steerai.loop2.act_types",
    }
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    assert not names & {"open", "print", "time", "datetime", "os", "subprocess", "ctypes"}


def test_only_ready_imports_the_ladder() -> None:
    root = Path(ladder.__file__).parents[1]
    users = []
    for path in sorted(root.rglob("*.py")):
        if path.name == "ladder.py" or "ladder_probes" in path.parts:
            continue  # the step 5 probes (5.0) measure it; nothing imports them
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names: list[str] = []
            if isinstance(node, ast.ImportFrom):
                names = [node.module or "", *(a.name for a in node.names)]
            elif isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            if any(n.split(".")[-1] == "ladder" for n in names):
                users.append(str(path.relative_to(root)))
    # the affordance store (5.3) reads SEED, STRONG and READ_BACK_INTENTS: one source of truth
    assert users == [str(Path("loop2") / "__init__.py"), str(Path("loop2") / "affordances.py")]
