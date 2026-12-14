"""Tests del Brier score en BacktestReport (via SportsModelStrategy real)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from polybot.backtesting.engine import BacktestEngine
from polybot.models import Side, Trade
from polybot.sports.models import MappingProbModel
from polybot.strategies.sports_model import SportsModelStrategy
from tests.fixtures.factories import make_market


def _trades_finishing_at(price_yes: float, n: int = 5) -> list[Trade]:
    base = datetime(2026, 3, 1, tzinfo=timezone.utc)
    return [
        Trade(
            token_id="Y",
            side=Side.BUY,
            price=price_yes,
            size=10,
            timestamp=base + timedelta(minutes=i),
        )
        for i in range(n)
    ]


@pytest.mark.asyncio
async def test_brier_score_perfect_prediction():
    market = make_market(yes_id="Y", no_id="N")
    # Modelo cree YES vale 0.95. Trades empiezan en 0.7 → diff de 25 puntos → BUY YES.
    # Y terminan en 0.95 (YES "gana" implicitamente).
    strat = SportsModelStrategy(
        model=MappingProbModel(probs={market.condition_id: 0.95}),
        min_edge_bps=100,
    )
    engine = BacktestEngine(market=market)
    trades = _trades_finishing_at(0.7, n=2) + _trades_finishing_at(0.95, n=2)
    report = await engine.run(strategy=strat, trades=trades)
    assert report.brier_score is not None
    assert report.n_brier_samples > 0
    # outcome=1 (last_price=0.95 >= 0.5), prob=0.95 → (0.95-1)^2 = 0.0025
    assert report.brier_score < 0.01


@pytest.mark.asyncio
async def test_brier_score_terrible_prediction():
    market = make_market(yes_id="Y", no_id="N")
    # Modelo cree YES vale 0.95, mercado dice 0.7 → BUY YES. YES termina en 0.4 (perdio).
    strat = SportsModelStrategy(
        model=MappingProbModel(probs={market.condition_id: 0.95}),
        min_edge_bps=100,
    )
    engine = BacktestEngine(market=market)
    # Trades empezando alto, terminando bajo (modelo se equivoca).
    trades_drop = _trades_finishing_at(0.7, n=2) + _trades_finishing_at(0.3, n=3)
    report = await engine.run(strategy=strat, trades=trades_drop)
    assert report.brier_score is not None
    # outcome=0 (last_price=0.3 < 0.5), prob=0.95 → 0.9025
    assert report.brier_score > 0.5


@pytest.mark.asyncio
async def test_brier_score_uses_explicit_resolution_when_provided():
    market = make_market(yes_id="Y", no_id="N")
    strat = SportsModelStrategy(
        model=MappingProbModel(probs={market.condition_id: 0.7}),
        min_edge_bps=100,
    )
    engine = BacktestEngine(market=market)
    # Mercado termina en 0.4 (parece NO en el book), pero le decimos que YES gano.
    # Modelo (0.7) > market (0.4) → BUY YES.
    report = await engine.run(
        strategy=strat,
        trades=_trades_finishing_at(0.4),
        resolution={"Y": 1},
    )
    assert report.brier_score is not None
    # outcome=1 (override), prob=0.7 → (0.7-1)^2 = 0.09
    assert report.brier_score == pytest.approx(0.09, abs=1e-3)


@pytest.mark.asyncio
async def test_brier_score_none_when_no_model_prob_signals():
    """Una estrategia sin model_prob (ej. arbitrage) no produce brier."""
    from polybot.strategies.arbitrage import ArbitrageStrategy

    market = make_market(yes_id="Y", no_id="N")
    engine = BacktestEngine(market=market)
    report = await engine.run(
        strategy=ArbitrageStrategy(min_edge_bps=300),
        trades=_trades_finishing_at(0.5),
    )
    assert report.brier_score is None
    assert report.n_brier_samples == 0
