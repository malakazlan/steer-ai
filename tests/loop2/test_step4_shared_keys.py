"""[V2.167], [V2.168] (4) CB-05, (6) CB-08: caution and send records can share an action key (the
key is the verb, the target's identity and the params; never the commit), so the judgement on a
shared key is split by kind: the start refusal judges commit-kind records from commit-kind
records only, and caution records one by one; a commit act's admission reads the commit-kind
records and answers confirm while an unsettled caution record sits on the key; a caution act's
admission answers done when any commit-kind record on the key is done. The kind is a required
argument of the admission."""

from __future__ import annotations

import inspect
from pathlib import Path

from steerai.loop2.loop import Step4Ledger
from steerai.loop2.record import StartRefusal
from steerai.loop2.wal import V2Ledger, start
from tests.loop2.test_wal import FAKE, _open, _write


def _closed(ledger: V2Ledger, kind: str, outcome: str) -> str:
    record = ledger.mark_acting(_write(ledger, kind=kind))  # type: ignore[arg-type]  # a Kind
    ledger.close_record(record, outcome)
    return record.action_key


def test_a_settled_caution_record_never_hides_an_unknown_send_record(tmp_path: Path) -> None:
    ledger = _open(tmp_path)
    _closed(ledger, "caution", "delivered_verified")
    _closed(ledger, "commit", "unknown")
    ledger.close()
    assert isinstance(start(tmp_path, "t-1", codec=FAKE), StartRefusal)


def test_a_done_send_answers_done_to_a_caution_act_on_its_key(tmp_path: Path) -> None:
    ledger = _open(tmp_path)
    key = _closed(ledger, "commit", "delivered_verified")
    assert ledger.admit(key, "R2", kind="caution") == "done"
    ledger.close()


def test_a_settled_caution_record_never_makes_a_send_done(tmp_path: Path) -> None:
    ledger = _open(tmp_path)
    key = _closed(ledger, "caution", "delivered_verified")
    assert ledger.admit(key, "R2", kind="commit") == "fresh"
    ledger.close()


def test_an_unsettled_caution_record_makes_a_send_on_its_key_confirm(tmp_path: Path) -> None:
    ledger = _open(tmp_path)
    key = _closed(ledger, "caution", "nothing_seen")
    assert ledger.admit(key, "R2", kind="commit") == "confirm"
    ledger.close()


def test_a_done_send_stays_done_for_a_send(tmp_path: Path) -> None:
    ledger = _open(tmp_path)
    key = _closed(ledger, "commit", "delivered_verified")
    _closed(ledger, "caution", "nothing_seen")
    assert ledger.admit(key, "R2", kind="commit") == "done"
    ledger.close()


def test_the_kind_of_the_admission_is_required_everywhere() -> None:
    for admit in (V2Ledger.admit, Step4Ledger.admit):
        kind = inspect.signature(admit).parameters["kind"]
        assert kind.default is inspect.Parameter.empty, admit
