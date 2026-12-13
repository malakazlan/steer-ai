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
from steerai.loop2.record import StartRefusal, kind_admission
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


# ---- 4c.4d3 ([V2.171] Q-H, [V2.172] (6); packet 4c.4d O13, O14) ----------------------------


def test_an_unsettled_send_record_makes_a_caution_act_on_its_key_confirm(tmp_path: Path) -> None:
    """Q-H: a caution act admitted on a key holding an UNSETTLED send record is asked again,
    never `fresh` (this completes [V2.167] (c))."""
    ledger = _open(tmp_path)
    key = _closed(ledger, "commit", "delivered")
    assert ledger.admit(key, "R2", kind="caution") == "confirm"
    ledger.close()


def test_the_caution_admission_over_send_outcomes() -> None:
    assert kind_admission("R2", "caution", commits=["delivered"], cautions=[]) == "confirm"
    assert kind_admission("R2", "caution", commits=[None], cautions=[]) == "confirm"
    assert kind_admission("R2", "caution", commits=["not_delivered"], cautions=[]) == "fresh"
    assert kind_admission("R2", "caution", commits=["delivered_verified"], cautions=[]) == "done"
    assert kind_admission("R1", "caution", commits=["delivered"], cautions=[]) == "fresh"


def test_the_same_content_split_reads_send_records_only(tmp_path: Path) -> None:
    """O14: a settled caution record that carries the send's digest never makes a done send
    with other content `done_already`. The loop reads each record's STORED outcome, not the
    effective one an operator finding may give (`finding_outcome`); kept so."""
    ledger = _open(tmp_path)
    caution = ledger.mark_acting(_write(ledger, kind="caution", content="see you at five"))
    ledger.close_record(caution, "delivered_verified")
    send = ledger.mark_acting(_write(ledger, content="see you at six"))
    ledger.close_record(send, "delivered_verified")
    assert ledger.done_kind(send.action_key, content="see you at five") == (
        "done_other_content",
        "limit",
    )
    ledger.close()
