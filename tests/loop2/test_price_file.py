"""[V2.53] (2): the price file `--loop v2` reads before it starts. The model must be the run's,
all five rates finite and positive, the source an https page and the read date a real past day;
the per-task cost cap lives in the same file and is required. An old read date warns, never
refuses."""

from __future__ import annotations

import json
import math
from datetime import date
from pathlib import Path

import pytest

from steerai.errors import ErrorCode, SteerError
from steerai.loop2 import price as price_module
from steerai.loop2.cache_watch import CallRecord, Role
from steerai.loop2.loop import TokenUsage
from steerai.loop2.price import (
    MAX_PRICE_FILE_BYTES,
    STALE_DAYS,
    PriceFile,
    load_price,
    price_by_role,
    price_path,
    records_cost,
)
from steerai.loop2.task import TokenPrice
from steerai.loop2.tiers import RoleModel, Tiers

MODEL = "claude-opus-5"
TODAY = date(2026, 11, 15)
RATES = {"input": 5.0, "output": 25.0, "cache_write_5m": 6.25, "cache_write_1h": 10.0,
         "cache_read": 0.5}  # fmt: skip


def _doc(**changes: object) -> dict[str, object]:
    doc: dict[str, object] = {
        "model": MODEL,
        "source": "https://docs.example.com/pricing",
        "read_on": "2026-11-10",
        "usd_per_million_tokens": dict(RATES),
        "max_cost_usd_per_task": 0.5,
    }
    doc.update(changes)
    return doc


def _load(tmp_path: Path, doc: object) -> PriceFile:
    path = tmp_path / "price.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    return load_price(path, model=MODEL, today=TODAY)


def _refused(tmp_path: Path, doc: object) -> str:
    with pytest.raises(SteerError) as refused:
        _load(tmp_path, doc)
    assert refused.value.code is ErrorCode.GATE_BLOCKED
    return refused.value.message


def test_a_valid_file_gives_per_token_rates_and_the_cost_cap(tmp_path: Path) -> None:
    loaded = _load(tmp_path, _doc())
    price = loaded.price
    assert price.usd_per_input_token == pytest.approx(5.0e-6)
    assert price.usd_per_output_token == pytest.approx(25.0e-6)
    assert price.usd_per_cache_write_5m_token == pytest.approx(6.25e-6)
    assert price.usd_per_cache_write_1h_token == pytest.approx(10.0e-6)
    assert price.usd_per_cache_read_token == pytest.approx(0.5e-6)
    assert price.source == "https://docs.example.com/pricing"
    assert price.read_on == date(2026, 11, 10)
    assert loaded.max_cost_usd == 0.5
    assert loaded.stale is False


def test_a_missing_file_refuses(tmp_path: Path) -> None:
    with pytest.raises(SteerError) as refused:
        load_price(tmp_path / "absent.json", model=MODEL, today=TODAY)
    assert refused.value.message == "price_missing"


@pytest.mark.parametrize("text", ["{", "[]", '"x"', ""], ids=["broken", "list", "string", "empty"])
def test_a_file_that_is_not_one_json_object_refuses(tmp_path: Path, text: str) -> None:
    path = tmp_path / "price.json"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(SteerError) as refused:
        load_price(path, model=MODEL, today=TODAY)
    assert refused.value.message == "price_unreadable"


def test_a_file_over_the_size_limit_is_never_parsed(tmp_path: Path) -> None:
    path = tmp_path / "price.json"
    valid = json.dumps(_doc()).encode("utf-8")
    path.write_bytes(valid + b" " * (MAX_PRICE_FILE_BYTES + 1 - len(valid)))  # valid, too big
    with pytest.raises(SteerError) as refused:
        load_price(path, model=MODEL, today=TODAY)
    assert refused.value.message == "price_unreadable"


def test_a_price_for_another_model_is_not_a_configured_price(tmp_path: Path) -> None:
    assert _refused(tmp_path, _doc(model="claude-sonnet-5")) == "price_model"


@pytest.mark.parametrize("name", sorted(RATES))
@pytest.mark.parametrize(
    "bad",
    [None, 0, -1.0, math.inf, "5", True],
    ids=["missing", "zero", "neg", "inf", "str", "bool"],
)
def test_every_one_of_the_five_rates_must_be_finite_and_positive(
    tmp_path: Path, name: str, bad: object
) -> None:
    rates: dict[str, object] = dict(RATES)
    if bad is None:
        del rates[name]
    else:
        rates[name] = bad
    assert _refused(tmp_path, _doc(usd_per_million_tokens=rates)) == "price_rate"


def test_a_nan_rate_refuses(tmp_path: Path) -> None:
    path = tmp_path / "price.json"
    text = json.dumps(_doc()).replace('"input": 5.0', '"input": NaN')
    path.write_text(text, encoding="utf-8")
    with pytest.raises(SteerError) as refused:
        load_price(path, model=MODEL, today=TODAY)
    assert refused.value.message == "price_rate"


def test_an_unknown_rate_refuses(tmp_path: Path) -> None:
    assert _refused(tmp_path, _doc(usd_per_million_tokens={**RATES, "batch": 1.0})) == "price_rate"


@pytest.mark.parametrize("cap", [None, 0, -0.5, math.inf, "1", False])
def test_the_per_task_cost_cap_is_required_finite_and_positive(tmp_path: Path, cap: object) -> None:
    doc = _doc()
    if cap is None:
        del doc["max_cost_usd_per_task"]
    else:
        doc["max_cost_usd_per_task"] = cap
    assert _refused(tmp_path, doc) == "price_cost_cap"


@pytest.mark.parametrize("source", ["http://docs.example.com", "docs", "https://a b", 3, None])
def test_the_source_is_an_https_page(tmp_path: Path, source: object) -> None:
    assert _refused(tmp_path, _doc(source=source)) == "price_source"


@pytest.mark.parametrize("read_on", ["2026-13-01", "15/11/2026", "2026-11-16", 20261110, None])
def test_the_read_date_is_a_real_day_not_in_the_future(tmp_path: Path, read_on: object) -> None:
    assert _refused(tmp_path, _doc(read_on=read_on)) == "price_read_on"


def test_an_unknown_key_refuses(tmp_path: Path) -> None:
    assert _refused(tmp_path, _doc(note="x")) == "price_unknown_key"


def test_an_old_read_date_warns_and_still_loads(tmp_path: Path) -> None:
    old = date.fromordinal(TODAY.toordinal() - STALE_DAYS - 1).isoformat()
    edge = date.fromordinal(TODAY.toordinal() - STALE_DAYS).isoformat()
    assert _load(tmp_path, _doc(read_on=old)).stale is True
    assert _load(tmp_path, _doc(read_on=edge)).stale is False


# ---- #361 hunter rows ------------------------------------------------------------------------


def _raw(tmp_path: Path, text: str, *, bom: bool = False) -> PriceFile:
    path = tmp_path / "price.json"
    path.write_bytes((b"\xef\xbb\xbf" if bom else b"") + text.encode("utf-8"))
    return load_price(path, model=MODEL, today=TODAY)


def _raw_refused(tmp_path: Path, text: str) -> str:
    with pytest.raises(SteerError) as refused:
        _raw(tmp_path, text)
    return refused.value.message


def test_an_integer_too_large_for_a_float_is_a_bad_rate_not_a_crash(tmp_path: Path) -> None:
    """PRC-01: `math.isfinite(10**400)` raises OverflowError."""
    huge = "1" + "0" * 400
    text = json.dumps(_doc()).replace('"input": 5.0', f'"input": {huge}')
    assert _raw_refused(tmp_path, text) == "price_rate"
    capped = json.dumps(_doc()).replace(
        '"max_cost_usd_per_task": 0.5', f'"max_cost_usd_per_task": {huge}'
    )
    assert _raw_refused(tmp_path, capped) == "price_cost_cap"


def test_a_rate_that_underflows_to_zero_per_token_is_refused(tmp_path: Path) -> None:
    """PRC-02: 5e-324 per million is 0.0 per token, which would silently turn the cost off."""
    assert (
        _refused(tmp_path, _doc(usd_per_million_tokens={**RATES, "output": 5e-324})) == "price_rate"
    )


@pytest.mark.parametrize(
    "source",
    [
        "https://user:pw@docs.example.com/pricing",
        "https://docs.example.com/pricing?key=x",
        "https://docs.example.com/pricing#top",
        "https://docs.example.com/" + "a" * 300,
        "https:///pricing",
    ],
    ids=["userinfo", "query", "fragment", "long", "no-host"],
)
def test_the_source_carries_no_userinfo_query_or_fragment(tmp_path: Path, source: str) -> None:
    """PRC-09: the source goes to the header and the trace; nothing but a plain page."""
    assert _refused(tmp_path, _doc(source=source)) == "price_source"


def test_a_file_saved_with_a_bom_is_read(tmp_path: Path) -> None:
    """PRC-04: Notepad writes UTF-8 with a BOM."""
    assert _raw(tmp_path, json.dumps(_doc()), bom=True).max_cost_usd == 0.5


def test_a_duplicate_key_refuses(tmp_path: Path) -> None:
    """PRC-05: the last of two `model` keys would win silently."""
    text = json.dumps(_doc())[:-1] + ', "max_cost_usd_per_task": 99}'
    assert _raw_refused(tmp_path, text) == "price_duplicate_key"
    nested = json.dumps(_doc()).replace('"input": 5.0', '"input": 5.0, "input": 0.0')
    assert _raw_refused(tmp_path, nested) == "price_duplicate_key"


# ---- step 6 §3.3: one price file per model, each role priced at its own model's rates ----------

RATES_B = {"input": 1.0, "output": 2.0, "cache_write_5m": 3.0, "cache_write_1h": 4.0,
           "cache_read": 7.0}  # fmt: skip
"""Test rates for a second model, distinct from `RATES` in every category (not real prices), so
a token priced at the wrong model's rate changes the sum."""
OTHER = "claude-opus-5-5"


def _price_dir(tmp_path: Path, models: dict[str, dict[str, float]]) -> Path:
    for model, rates in models.items():
        doc = _doc(model=model, usd_per_million_tokens=dict(rates))
        (tmp_path / f"price-{model}.json").write_text(json.dumps(doc), encoding="utf-8")
    return tmp_path


def _tiers(controller: str, judges: str) -> Tiers:
    return Tiers(RoleModel(controller, "medium"), RoleModel(judges, "medium"),
                 RoleModel(judges, "medium"), RoleModel(judges, "low"))  # fmt: skip


def _record(role: Role, model: str, usage: TokenUsage | None) -> CallRecord:
    return CallRecord(role, model, "medium", 0.0, 1.0, usage, "read")


def test_the_price_file_of_a_model_is_named_by_its_id(tmp_path: Path) -> None:
    assert price_path(tmp_path, OTHER) == tmp_path / "price-claude-opus-5-5.json"


def test_each_role_gets_its_models_price_read_once_per_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = _price_dir(tmp_path, {MODEL: RATES, OTHER: RATES_B})
    read: list[str] = []
    real = price_module.load_price

    def counted(path: Path, *, model: str, today: date) -> PriceFile:
        read.append(path.name)
        return real(path, model=model, today=today)

    monkeypatch.setattr(price_module, "load_price", counted)
    prices = price_by_role(directory, _tiers(OTHER, MODEL), today=TODAY)
    assert sorted(read) == ["price-claude-opus-5-5.json", "price-claude-opus-5.json"]
    assert prices["controller"].usd_per_input_token == pytest.approx(1.0e-6)
    for role in ("intake", "audit", "goal_check"):
        assert prices[role].usd_per_input_token == pytest.approx(5.0e-6)
    read.clear()
    one = price_by_role(directory, _tiers(OTHER, OTHER), today=TODAY)
    assert read == ["price-claude-opus-5-5.json"]  # the design's example: one file, four roles
    assert all(p.usd_per_output_token == pytest.approx(2.0e-6) for p in one.values())


def test_a_price_file_for_another_model_never_prices_this_one(tmp_path: Path) -> None:
    doc = _doc(model=MODEL)  # claude-opus-5's rates, filed under claude-opus-5-5's name
    (tmp_path / f"price-{OTHER}.json").write_text(json.dumps(doc), encoding="utf-8")
    _price_dir(tmp_path, {MODEL: RATES})
    with pytest.raises(SteerError) as refused:
        price_by_role(tmp_path, _tiers(OTHER, MODEL), today=TODAY)
    assert refused.value.message == "price_model"
    with pytest.raises(SteerError, match="price_missing"):
        price_by_role(tmp_path / "none", _tiers(MODEL, MODEL), today=TODAY)


def test_a_mixed_task_is_priced_per_role(tmp_path: Path) -> None:
    """R22: a task's cost is each call record's usage at its own role's price."""
    prices = price_by_role(
        _price_dir(tmp_path, {MODEL: RATES, OTHER: RATES_B}), _tiers(OTHER, MODEL), today=TODAY
    )
    used = TokenUsage(input_tokens=1000, output_tokens=100, cache_write_5m=10,
                      cache_write_1h=1, cache_read=4000)  # fmt: skip
    records = [_record("controller", OTHER, used), _record("intake", MODEL, used),
               _record("audit", MODEL, used)]  # fmt: skip
    at_b = (1000 * 1.0 + 100 * 2.0 + 10 * 3.0 + 1 * 4.0 + 4000 * 7.0) / 1e6
    at_a = (1000 * 5.0 + 100 * 25.0 + 10 * 6.25 + 1 * 10.0 + 4000 * 0.5) / 1e6
    assert records_cost(records, prices) == pytest.approx(at_b + 2 * at_a)
    assert records_cost([], prices) == 0.0


def test_a_record_with_no_usage_makes_the_cost_incomplete(tmp_path: Path) -> None:
    prices = price_by_role(_price_dir(tmp_path, {MODEL: RATES}), _tiers(MODEL, MODEL), today=TODAY)
    records = [_record("controller", MODEL, TokenUsage(10, 1)), _record("audit", MODEL, None)]
    assert math.isnan(records_cost(records, prices))


def test_a_used_category_with_no_rate_is_refused_never_free() -> None:
    price = TokenPrice(usd_per_input_token=1e-6, usd_per_output_token=1e-6,
                       source="https://docs.example.com/pricing", read_on=TODAY)  # fmt: skip
    prices: dict[Role, TokenPrice] = dict.fromkeys(("controller", "intake"), price)
    assert records_cost([_record("controller", MODEL, TokenUsage(10, 1))], prices) == pytest.approx(
        1.1e-5
    )
    with pytest.raises(SteerError, match="price_rate"):
        records_cost([_record("intake", MODEL, TokenUsage(10, 1, cache_read=5))], prices)
