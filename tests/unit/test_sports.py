from __future__ import annotations

import pytest

from polybot.models import Side
from polybot.sports.models import (
    ConstantProbModel,
    EloProbModel,
    MappingProbModel,
)
from polybot.strategies.sports_model import SportsModelStrategy
from tests.fixtures.factories import make_book, make_market


def test_constant_model_returns_clamped():
    assert ConstantProbModel(prob=2.0).predict(make_market()) == 1.0
    assert ConstantProbModel(prob=-0.5).predict(make_market()) == 0.0
    assert ConstantProbModel(prob=0.6).predict(make_market()) == 0.6


def test_mapping_model_returns_none_for_unknown():
    m = MappingProbModel(probs={"0xA": 0.7})
    assert m.predict(make_market(cid="0xA")) == 0.7
    assert m.predict(make_market(cid="0xB")) is None


def test_elo_model_basic():
    elo = EloProbModel(
        ratings={"a": 1500, "b": 1500},
        mapping={"0xA": ("a", "b")},
    )
    p = elo.predict(make_market(cid="0xA"))
    assert p == pytest.approx(0.5, abs=1e-3)


def test_elo_higher_rating_wins():
    elo = EloProbModel(
        ratings={"a": 1700, "b": 1500},
        mapping={"0xA": ("a", "b")},
    )
    assert elo.predict(make_market(cid="0xA")) > 0.5


def test_elo_returns_none_for_unknown_market():
    elo = EloProbModel(ratings={"a": 1500}, mapping={})
    assert elo.predict(make_market(cid="0xX")) is None


def test_elo_returns_none_when_rating_missing():
    elo = EloProbModel(ratings={"a": 1500}, mapping={"0xA": ("a", "b")})
    assert elo.predict(make_market(cid="0xA")) is None


# === Strategy tests ===


@pytest.mark.asyncio
async def test_sports_strategy_emits_when_edge_exceeds_threshold():
    market = make_market(cid="0xA", yes_id="Y", no_id="N")
    strat = SportsModelStrategy(
        model=MappingProbModel(probs={"0xA": 0.65}),
        min_edge_bps=300,
        max_size_usd=5.0,
    )
    book = make_book(token_id="Y", bids=[(0.49, 100)], asks=[(0.51, 100)])  # mid 0.50
    sigs = await strat.on_orderbook(market, book)
    # diff = 0.15 = 1500 bps > 300
    assert len(sigs) == 1
    assert sigs[0].token_id == "Y"
    assert sigs[0].side == Side.BUY


@pytest.mark.asyncio
async def test_sports_strategy_no_signal_below_threshold():
    market = make_market(cid="0xA", yes_id="Y", no_id="N")
    strat = SportsModelStrategy(
        model=MappingProbModel(probs={"0xA": 0.51}),
        min_edge_bps=300,
    )
    book = make_book(token_id="Y", bids=[(0.495, 100)], asks=[(0.505, 100)])
    sigs = await strat.on_orderbook(market, book)
    assert sigs == []


@pytest.mark.asyncio
async def test_sports_strategy_emits_for_no_token_when_model_under():
    market = make_market(cid="0xA", yes_id="Y", no_id="N")
    strat = SportsModelStrategy(
        model=MappingProbModel(probs={"0xA": 0.30}),  # mercado piensa 0.5, modelo 0.3
        min_edge_bps=300,
    )
    book = make_book(token_id="N", bids=[(0.49, 100)], asks=[(0.51, 100)])
    sigs = await strat.on_orderbook(market, book)
    assert len(sigs) == 1
    assert sigs[0].token_id == "N"


@pytest.mark.asyncio
async def test_sports_strategy_filters_other_token():
    market = make_market(cid="0xA", yes_id="Y", no_id="N")
    strat = SportsModelStrategy(
        model=MappingProbModel(probs={"0xA": 0.65}),
        min_edge_bps=300,
    )
    # Modelo sobre YES, pero llega book de NO — no emite duplicado.
    book = make_book(token_id="N", bids=[(0.49, 100)], asks=[(0.51, 100)])
    sigs = await strat.on_orderbook(market, book)
    assert sigs == []


@pytest.mark.asyncio
async def test_sports_strategy_no_model_prediction_returns_empty():
    market = make_market(cid="0xZ")
    strat = SportsModelStrategy(model=MappingProbModel(probs={}), min_edge_bps=100)
    sigs = await strat.on_orderbook(market, make_book(token_id="tok-yes"))
    assert sigs == []


@pytest.mark.asyncio
async def test_sports_strategy_predict_exception_does_not_break():
    class _Boom:
        def predict(self, market):
            raise RuntimeError("model crashed")

    strat = SportsModelStrategy(model=_Boom())
    sigs = await strat.on_orderbook(make_market(), make_book())
    assert sigs == []


def test_sports_strategy_metadata_keys():
    strat = SportsModelStrategy(model=ConstantProbModel(prob=0.5))
    meta = strat.metadata()
    for k in ("name", "edge_hypothesis", "primary_risk", "min_edge_bps"):
        assert k in meta
