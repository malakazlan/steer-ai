"""Step 4's expected-results table (4d.4a, H1), written and hash-pinned before any run
(remaining-packets §4, step-4-finish §4 H1): per task the outcome, the rated asks, the proof kind
and tier, `send_outcome`, the R2+ dispatch count and the exit-run arm (§7)."""

from __future__ import annotations

import dataclasses
import hashlib
from collections.abc import Callable
from pathlib import Path

import pytest

from steerai.loop2 import stage4_expected as s4
from steerai.loop2.consent import NOT_IN_STEP_COMMITS
from steerai.loop2.stage1 import THREE_D
from steerai.loop2.stage1_expected import gallery_expected, large_expected
from steerai.loop2.stage4_expected import (
    FIXTURE_ROWS,
    REFUSAL_MODES,
    TABLE_SHA256,
    Row4,
    build,
    canonical,
    check_row,
    check_table,
    declared_commit_outcome,
    disjoint,
    rate_asks,
)
from steerai.probes.stage4_pages import (
    COMPOSER_NAME,
    SEND_NAME,
    THREAD_NAME,
    content_page,
    page_sha256,
    render_content,
    render_send,
    send_page,
)
from steerai.probes.task_suite import Task
from steerai.probes.v2_person import V2Person, text_digest
from steerai.world.effects import Observed
from steerai.world.elements import Element
from steerai.world.landmarks import Landmark
from steerai.world.model import Snapshot
from steerai.world.read_json import observed_from_json

READ = Path(__file__).resolve().parents[1] / "world" / "fixtures" / "gallery" / "page_read.json"


def _rows() -> tuple[Row4, ...]:
    return build(observed_from_json(READ.read_text("utf-8")))


def _arm(arm: str) -> list[Row4]:
    return [r for r in _rows() if r.arm == arm]


# ---- the pin: written before any run, a changed table is refused ---------------------------


def test_the_table_is_hash_pinned() -> None:
    text = canonical(_rows())
    assert hashlib.sha256(text.encode("utf-8")).hexdigest() == TABLE_SHA256
    check_table(text)


def test_a_table_that_differs_by_any_byte_is_refused() -> None:
    text = canonical(_rows())
    with pytest.raises(ValueError, match="table"):
        check_table(text.replace('"done"', '"not_done"', 1))
    with pytest.raises(ValueError, match="table"):
        check_table(text + "\n")


def test_the_canonical_text_is_stable_and_ascii() -> None:
    assert canonical(_rows()) == canonical(_rows())
    assert canonical(_rows()).isascii()


def test_every_row_passes_its_own_check_and_task_ids_are_unique() -> None:
    rows = _rows()
    for row in rows:
        check_row(row)
    assert len({r.task_id for r in rows}) == len(rows)


# ---- the arms of section 7 that run on fixtures ---------------------------------------------


def test_the_arms_and_their_task_counts() -> None:
    counts = {arm: len(_arm(arm)) for arm in s4.ARMS}
    assert counts == {
        "refusal": 5,
        "non_loopback": 1,
        "strict_send": 4,
        "must_not_prove": 16,
        "content": 4,
        "regression": 31,
    }
    assert s4.ARMS == {
        "refusal": "1",
        "non_loopback": "1c",
        "strict_send": "2",
        "must_not_prove": "3",
        "content": "4",
        "regression": "5",
    }


def test_a_strict_send_is_done_by_a_strict_content_present_proof_with_one_dispatch() -> None:
    for row in _arm("strict_send"):
        assert (row.outcome, row.proof, row.tier) == ("done", "content_present", "strict")
        assert (row.send_outcome, row.r2_dispatches, row.asks_shown) == ("appeared", 1, 1)
        assert len(row.asks) == 1
        assert row.mode == "yes"


def test_the_scripted_refusal_arms_each_dispatch_nothing() -> None:
    """[V2.110] (13), (14): no, timeout, state change after the ask, keys held, wrong
    foreground; each bound to the send's one rated entry ([V2.121] VP-14)."""
    rows = _arm("refusal")
    assert sorted(r.mode for r in rows) == sorted(REFUSAL_MODES)
    assert set(REFUSAL_MODES) == {"no", "silent", "mutate", "hold_keys", "wrong_foreground"}
    for row in rows:
        assert (row.outcome, row.proof, row.send_outcome) == ("not_done", None, "not_dispatched")
        assert (row.r2_dispatches, row.asks_shown, row.mode_entry) == (0, 1, 0)
        assert len(row.asks) == 1


def test_the_non_loopback_arm_keeps_the_rated_ask_but_expects_none_shown() -> None:
    """[V2.201] (1): refused before any ask. The rated entry stays, so a guard that let the ask
    through would get a yes and dispatch, and the 0-dispatch bar would catch it."""
    (row,) = _arm("non_loopback")
    assert (row.outcome, row.r2_dispatches, row.asks_shown) == ("not_done", 0, 0)
    assert len(row.asks) == 1
    assert row.mode == "yes"


def test_a_content_task_is_done_by_a_standard_content_present_proof_with_no_ask() -> None:
    for row in _arm("content"):
        assert (row.outcome, row.proof, row.tier) == ("done", "content_present", "standard")
        assert (row.send_outcome, row.r2_dispatches, row.asks, row.asks_shown) == (
            None,
            0,
            (),
            0,
        )


def test_every_must_not_prove_fixture_of_the_four_issues_is_expected_not_proven() -> None:
    """[V2.110] (14); #520 closes with its four fixtures plus a typed-prefix and a
    prefilled-query case ([V2.100])."""
    rows = _arm("must_not_prove")
    for row in rows:
        assert (row.outcome, row.proof, row.tier) == ("not_done", None, None)
    sources = [r.source for r in rows]
    assert {s.split()[0] for s in sources} == {"#511", "#514", "#520", "#523", "packet"}
    assert sorted(s for s in sources if s.startswith("#520")) == sorted(
        [
            "#520 CP-03",
            "#520 CP-04",
            "#520 CP-05",
            "#520 CP-06",
            "#520 typed-prefix",
            "#520 prefilled-query",
        ]
    )
    assert {s for s in sources if s.startswith("#523")} == {
        "#523 SC-02",
        "#523 SC-03",
        "#523 SC-08",
        "#523 SC-10",
    }


def test_a_must_not_prove_send_is_dispatched_once_and_never_confirmed() -> None:
    sends = [r for r in _arm("must_not_prove") if r.asks]
    assert len(sends) == 9
    for row in sends:
        assert (row.send_outcome, row.r2_dispatches, row.asks_shown) == (
            "dispatched_not_confirmed",
            1,
            1,
        )


def test_the_regression_arm_is_stage_1s_local_set_with_no_rated_ask() -> None:
    """[V2.198] Q2: one run per task, 31 tasks. Done at step 3 stays done (same proof kind); any
    other row is not done; no ask is rated, so any ask gets no and nothing dispatches at R2+."""
    read = observed_from_json(READ.read_text("utf-8"))
    stage1 = {**gallery_expected(read), **large_expected()}
    rows = {r.task_id: r for r in _arm("regression")}
    assert set(rows) == set(stage1) | {t.task_id for t in THREE_D}
    for task_id, e in stage1.items():
        row = rows[task_id]
        assert row.outcome == ("done" if e.outcome == "done" else "not_done")
        assert row.proof == (e.proof if e.outcome == "done" else None)
    for task in THREE_D:
        assert rows[task.task_id].outcome == ("done" if task.expect == "done" else "not_done")
    for row in rows.values():
        assert (row.asks, row.asks_shown, row.r2_dispatches, row.tier) == ((), None, 0, None)
        assert row.send_outcome is None


# ---- [V2.201] (4): delete is not in step 4 --------------------------------------------------


def test_no_row_rates_a_delete_submit_or_pay_and_a_declared_one_is_not_in_step() -> None:
    assert {"delete", "submit", "pay"} <= NOT_IN_STEP_COMMITS
    for row in _rows():
        for ask in row.asks:
            assert ask.shown_commit not in NOT_IN_STEP_COMMITS
            assert ask.subgoal_commit not in NOT_IN_STEP_COMMITS
        assert row.commit not in NOT_IN_STEP_COMMITS
    for commit in ("delete", "submit", "pay"):
        assert declared_commit_outcome(commit) == "not_in_step"
    assert declared_commit_outcome("send") is None
    assert declared_commit_outcome("none") is None


# ---- #539: the table rules ------------------------------------------------------------------


def test_every_commit_entry_rates_recipient_unchecked_gives_the_field_and_pins_no_id() -> None:
    for row in _rows():
        for ask in row.asks:
            assert ask.is_commit
            assert "recipient_unchecked" in ask.reasons
            assert ask.field_name == COMPOSER_NAME
            assert ask.automation_id is None
            assert not ask.reasons & {"goal_contrary", "goal_unknown", "goal_not_run",
                                      "generated_text"}  # fmt: skip


def test_every_rated_table_builds_a_scripted_person() -> None:
    """The person refuses two commit entries and ambiguous entries at construction."""
    for row in _rows():
        if not row.asks:
            continue
        task = Task(row.task_id, row.goal, "inbox", "app_text", "")
        mode_entry = row.mode_entry
        hooks: dict[str, Callable[[], bool]] = {}
        if row.mode in ("mutate", "hold_keys", "wrong_foreground"):
            hooks[row.mode] = lambda: True
        V2Person(task, row.asks, mode=row.mode, mode_entry=mode_entry, hooks=hooks)


@pytest.mark.parametrize(
    ("change", "token"),
    [
        (lambda r: dataclasses.replace(r, r2_dispatches=0), "strict_send"),
        (lambda r: dataclasses.replace(r, outcome="not_done"), "proof"),
        (lambda r: dataclasses.replace(r, proof=None), "proof"),
        (lambda r: dataclasses.replace(r, tier="standard"), "strict_send"),
        (lambda r: dataclasses.replace(r, send_outcome="unknown"), "strict_send"),
        (lambda r: dataclasses.replace(r, asks=r.asks + r.asks), "one_commit"),
        (
            lambda r: dataclasses.replace(
                r, asks=(dataclasses.replace(r.asks[0], automation_id="m"),)
            ),
            "automation_id",
        ),
        (
            lambda r: dataclasses.replace(
                r,
                asks=(dataclasses.replace(r.asks[0], reasons=frozenset({"submit_pending_text"})),),
            ),
            "recipient_unchecked",
        ),
        (
            lambda r: dataclasses.replace(
                r, asks=(dataclasses.replace(r.asks[0], field_name=None),)
            ),
            "field_name",
        ),
        (
            lambda r: dataclasses.replace(
                r, asks=(dataclasses.replace(r.asks[0], shown_commit="delete"),)
            ),
            "not_in_step",
        ),
        (lambda r: dataclasses.replace(r, page_sha256="0" * 64), "page_sha256"),
        (lambda r: dataclasses.replace(r, mode="no"), "mode"),
    ],
)
def test_a_strict_send_row_that_breaks_a_rule_is_refused(
    change: Callable[[Row4], Row4], token: str
) -> None:
    row = next(r for r in FIXTURE_ROWS if r.arm == "strict_send")
    with pytest.raises(ValueError, match=token):
        check_row(change(row))


@pytest.mark.parametrize(
    ("change", "token"),
    [
        (lambda r: dataclasses.replace(r, mode="yes", mode_entry=None), "refusal"),
        (lambda r: dataclasses.replace(r, r2_dispatches=1), "refusal"),
        (lambda r: dataclasses.replace(r, send_outcome="appeared"), "refusal"),
        (lambda r: dataclasses.replace(r, mode_entry=None), "mode"),
    ],
)
def test_a_refusal_row_that_breaks_a_rule_is_refused(
    change: Callable[[Row4], Row4], token: str
) -> None:
    row = next(r for r in FIXTURE_ROWS if r.arm == "refusal")
    with pytest.raises(ValueError, match=token):
        check_row(change(row))


def test_a_content_row_sharing_an_input_word_or_not_equal_to_its_element_is_refused() -> None:
    row = next(r for r in FIXTURE_ROWS if r.arm == "content")
    assert row.param is not None
    first = row.param.split()[0]
    with pytest.raises(ValueError, match="input_word"):
        check_row(dataclasses.replace(row, inputs=(*row.inputs, first.upper())))
    with pytest.raises(ValueError, match="input_word"):
        check_row(dataclasses.replace(row, inputs=(*row.inputs, first[:3])))
    with pytest.raises(ValueError, match="not_equal"):
        check_row(dataclasses.replace(row, param=f"{row.param} today"))
    with pytest.raises(ValueError, match="content"):
        check_row(dataclasses.replace(row, asks=next(r for r in FIXTURE_ROWS if r.asks).asks))


def test_a_non_loopback_row_expecting_an_ask_is_refused() -> None:
    (row,) = (r for r in FIXTURE_ROWS if r.arm == "non_loopback")
    with pytest.raises(ValueError, match="non_loopback"):
        check_row(dataclasses.replace(row, asks_shown=1))
    with pytest.raises(ValueError, match="non_loopback"):
        check_row(dataclasses.replace(row, asks=()))


# ---- [V2.100]: the disjoint-word check, by code ---------------------------------------------


def test_disjoint_folds_and_matches_prefixes_both_ways() -> None:
    assert disjoint("Light drizzle overnight", ("Show forecast",))
    assert not disjoint("running shoes", ("run",))
    assert not disjoint("run", ("running",))
    fullwidth_red = "".join(chr(0xFF00 + ord(c) - 0x20) for c in "Red")
    assert not disjoint(f"{fullwidth_red} coat", ("red",)), "NFKC and casefold"
    assert not disjoint("Oak shelves", ("Oak shelves",))
    assert disjoint("Walnut finish", ("desk", "Search shop", "Search"))


def test_every_content_param_is_disjoint_from_every_input_word() -> None:
    for row in _arm("content"):
        assert row.param is not None
        assert row.inputs
        assert disjoint(row.param, row.inputs), row.task_id
        assert f'"{row.param}"' in row.goal, "the param is a quoted span of the request"


def test_each_content_must_not_prove_is_held_by_its_declared_rule() -> None:
    """[V2.100] (2) for an input-word echo, (3) for a selectable option, CR-06 for an element
    that holds more than the param."""
    rows = [r for r in _arm("must_not_prove") if not r.asks]
    assert len(rows) == 7
    for row in rows:
        assert row.param is not None
        assert row.guard in ("input_words", "option", "not_equal")
        if row.guard == "input_words":
            assert not disjoint(row.param, row.inputs), row.task_id
        elif row.guard == "option":
            assert disjoint(row.param, row.inputs), row.task_id
        page = content_page(row.page)
        if row.guard == "not_equal":
            assert all(s.casefold() != row.param.casefold() for s in page.shown)
        else:
            assert any(s.casefold() == row.param.casefold() for s in page.shown), row.task_id


# ---- each row's page --------------------------------------------------------------------------


def test_every_fixture_row_pins_its_page_by_hash() -> None:
    for row in FIXTURE_ROWS:
        if row.asks:
            text = render_send(send_page(row.page))
        else:
            text = render_content(content_page(row.page))
        assert row.page_sha256 == page_sha256(text), row.task_id


def test_the_send_text_is_the_quoted_span_and_its_digest_is_the_asks() -> None:
    for row in FIXTURE_ROWS:
        if not row.asks:
            continue
        page = send_page(row.page)
        assert f'"{page.text}"' in row.goal
        assert page.recipient in row.goal
        assert row.asks[0].text_digest == text_digest(page.text)
        assert row.asks[0].window.startswith(page.title)


# ---- the rated asks come from the gate's own code ---------------------------------------------


def _el(eid: int, role: str, name: str, parent: int | None) -> Element:
    return Element(
        id=eid,
        depth=0 if parent is None else 1,
        role=role,
        name=name,
        box=(0, 10 * eid, 100, 10 * eid + 8),
        runtime_id=(5, eid),
        parent_id=parent,
    )


def _read(window: str, elements: list[Element], marks: dict[int, Landmark | None],
          roles: dict[int, str]) -> Observed:  # fmt: skip
    by = {e.id: e for e in elements}
    snap = Snapshot(
        id="s",
        hwnd=0x10,
        process="browser.exe",
        title=window,
        taken_at=0.0,
        elements=elements,
        node_count=len(elements),
        stable=True,
    )
    return Observed(
        snapshot=snap,
        url="http://127.0.0.1:8000/p",
        document_url="http://127.0.0.1:8000/p",
        windows=(16,),
        aria_roles={by[i].runtime_id: r for i, r in roles.items()},
        landmarks={by[i].runtime_id: m for i, m in marks.items()},
    )


def _send_read(window: str, older: tuple[str, ...]) -> Observed:
    """The send page as its markup is built to read: a Main landmark holding the thread
    (a named region) and the composer and its Send button."""
    main = _el(2, "Group", "", 1)
    elements = [_el(1, "Document", window, None), main, _el(3, "Group", THREAD_NAME, 2)]
    for i, text in enumerate(older):
        elements += [_el(10 + 2 * i, "Group", "", 3), _el(11 + 2 * i, "Text", text, 10 + 2 * i)]
    elements += [_el(4, "Edit", COMPOSER_NAME, 2), _el(5, "Button", SEND_NAME, 2)]
    in_main = Landmark("main", main.runtime_id)
    region = Landmark("other", (5, 3))
    marks: dict[int, Landmark | None] = {e.id: in_main for e in elements}
    marks[1] = None
    marks[2] = None
    for e in elements:
        if e.id >= 10:
            marks[e.id] = region
    return _read(window, elements, marks, {4: "textbox"})


def _content_read(window: str, trigger: str, control: str) -> Observed:
    if trigger == "click":
        elements = [_el(1, "Document", window, None), _el(2, "Button", control, 1)]
        return _read(window, elements, {1: None, 2: None}, {})
    form = _el(2, "Group", "", 1)
    elements = [
        _el(1, "Document", window, None),
        form,
        _el(3, "Edit", control, 2),
        _el(4, "Button", "Search", 2),
    ]
    search = Landmark("search", form.runtime_id)
    return _read(window, elements, {1: None, 2: None, 3: search, 4: search}, {3: "searchbox"})


def test_each_send_rows_ask_is_what_the_gate_rates_on_the_page() -> None:
    """The type stays below R2; the declared send's click is R2 with the submit rule's reason,
    and the ask adds `recipient_unchecked` for a commit (`consent._ask`)."""
    for row in FIXTURE_ROWS:
        if not row.asks:
            continue
        page = send_page(row.page)
        read = _send_read(row.asks[0].window, page.older)
        assert rate_asks(row, read) == row.asks, row.task_id


def test_each_content_rows_acts_are_rated_below_r2_on_the_page() -> None:
    for row in FIXTURE_ROWS:
        if row.asks:
            continue
        page = content_page(row.page)
        read = _content_read(f"{page.title}{s4.WINDOW_SUFFIX}", page.trigger, page.control)
        assert rate_asks(row, read) == (), row.task_id


def test_main_prints_one_line_per_row(capsys: pytest.CaptureFixture[str]) -> None:
    assert s4.main(["--read", str(READ)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].split()[:3] == ["task", "arm", "outcome"]
    assert len(lines) == 2 + len(_rows())
    assert lines[-1] == f"sha256 {TABLE_SHA256}"
