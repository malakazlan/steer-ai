"""Packet 4c.4d O1 (d1 plumbing): the scripted world's watch can return a full hold of several
reads, for the verdict's tests (4c.4d2, 4c.4d3); off, it returns the plain `Watched` as before."""

from __future__ import annotations

import dataclasses
from typing import Protocol, cast

from steerai.loop2.loop import Dispatch
from steerai.world.effects import Observed
from steerai.world.watch import HeldWatch, HoldRead, Watched
from tests.loop2.world_fakes import FIELD, RESULT, World, act, held, observed, report

TOAST = observed([*observed().snapshot.elements, RESULT])
SENT = Dispatch(
    action=act("press", target=FIELD.id, key="Enter"),
    runtime_id=FIELD.runtime_id,
    role=FIELD.role,
    name=FIELD.name,
    risk="R0",
    provenance=None,
    submit=True,
)


def _reads() -> list[HoldRead]:
    return [
        HoldRead("poll", report("none"), observed(), 110),
        HoldRead("poll", report("content_changed"), TOAST, 220),
        HoldRead("full", report("content_changed"), TOAST, 600),
        HoldRead("full", report("none"), observed(), 5000),
    ]


def test_a_scripted_hold_returns_every_read_and_its_final_facts() -> None:
    world = World([], holds=[held(_reads(), final_stable=False, still_changing=True)])
    result = world.ports().watch(observed(), SENT)
    assert type(result) is Watched, "the default is a plain watch, whatever is scripted"
    hold = world.watch(observed(), SENT, full_hold=True)
    assert isinstance(hold, HeldWatch)
    assert hold.reads == tuple(_reads())
    assert hold.final == 3
    assert hold.after is hold.reads[3].seen
    assert hold.report == hold.reads[3].report
    assert (hold.final_stable, hold.still_changing) == (False, True)
    assert hold.timed_out is True
    assert world.events.count("watch") == 2


def test_an_unscripted_hold_is_one_full_read_of_the_watchs_effect() -> None:
    world = World([], effects=[report("own_value")], watch_s=5.0)
    hold = world.watch(observed(), SENT, full_hold=True)
    assert isinstance(hold, HeldWatch)
    assert [(r.tier, r.report.classes) for r in hold.reads] == [("full", frozenset({"own_value"}))]
    assert hold.final == 0
    assert world.now == 5.0
    assert dataclasses.replace(hold.reads[0], at_ms=5000) == hold.reads[0]


class _HoldingWatch(Protocol):
    """The watch port's shape once 4c.4d3 widens `Ports.watch` to carry the keyword."""

    def __call__(self, before: Observed, sent: Dispatch, /, *, full_hold: bool) -> Watched: ...


def test_the_test_worlds_ports_pass_the_full_hold_to_its_watch() -> None:
    world = World([], holds=[held(_reads())])
    watch = cast(_HoldingWatch, world.ports().watch)
    hold = watch(observed(), SENT, full_hold=True)
    assert isinstance(hold, HeldWatch)
    assert hold.reads == tuple(_reads())
    assert world.holds == []
