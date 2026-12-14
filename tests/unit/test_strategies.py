from __future__ import annotations

import pytest

from polybot.strategies.arbitrage import ArbitrageStrategy
from polybot.strategies.base import Strategy
from polybot.strategies.copy_trade import CopyTradeStrategy
from polybot.strategies.market_making import MarketMakingStrategy


def test_strategies_implement_metadata():
    for s in (
        ArbitrageStrategy(),
        MarketMakingStrategy(),
        CopyTradeStrategy(target_wallets=[]),
    ):
        meta = s.metadata()
        assert "edge_hypothesis" in meta
        assert "primary_risk" in meta
        assert meta["name"] == s.name


@pytest.mark.asyncio
async def test_strategies_no_signal_with_balanced_book():
    """Books balanceados (sin edge) no deberian emitir signals."""
    from tests.fixtures.factories import make_book, make_market

    market = make_market()
    # 0.50/0.50 - sin spread arb y sin spread MM suficiente.
    book = make_book(bids=[(0.49, 100)], asks=[(0.51, 100)])
    arb = ArbitrageStrategy()
    mm = MarketMakingStrategy()
    assert await arb.on_orderbook(market, book) == []
    assert await mm.on_orderbook(market, book) == []


def test_strategy_base_is_abstract():
    with pytest.raises(TypeError):
        Strategy()  # no se puede instanciar — metadata es abstract
