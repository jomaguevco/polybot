from __future__ import annotations

import pytest

from polybot.models import OrderType, Side
from polybot.strategies.market_making import MarketMakingStrategy, _snap_to_tick
from tests.fixtures.factories import make_book, make_market


def test_snap_to_tick_rounds_correctly():
    assert _snap_to_tick(0.512, 0.01) == pytest.approx(0.51)
    assert _snap_to_tick(0.515, 0.01) == pytest.approx(0.52)
    assert _snap_to_tick(0.5099, 0.01) == pytest.approx(0.51)


@pytest.mark.asyncio
async def test_no_signal_when_spread_too_tight():
    mm = MarketMakingStrategy(min_spread_ticks=4, min_edge_bps=100)
    market = make_market(yes_id="Y", tick=0.01)
    # Spread de 1 tick (0.01) — debajo del minimo de 4.
    book = make_book(token_id="Y", bids=[(0.50, 100.0)], asks=[(0.51, 100.0)])
    sigs = await mm.on_orderbook(market, book)
    assert sigs == []


@pytest.mark.asyncio
async def test_emits_bid_when_no_inventory():
    mm = MarketMakingStrategy(
        min_spread_ticks=4,
        quote_size_usd=5.0,
        max_inventory_usd=40.0,
        min_edge_bps=100,
    )
    market = make_market(yes_id="Y", tick=0.01)
    # Spread de 8 ticks: 0.46 -> 0.54. Mid 0.5.
    book = make_book(token_id="Y", bids=[(0.46, 100.0)], asks=[(0.54, 100.0)])
    sigs = await mm.on_orderbook(market, book)
    # Sin inventario, solo bid (no se puede vender lo que no se tiene).
    assert len(sigs) == 1
    assert sigs[0].side == Side.BUY
    assert sigs[0].order_type == OrderType.GTC
    assert sigs[0].target_price < 0.5


@pytest.mark.asyncio
async def test_emits_both_with_long_inventory():
    mm = MarketMakingStrategy(
        min_spread_ticks=4,
        quote_size_usd=5.0,
        max_inventory_usd=40.0,
        min_edge_bps=100,
        skew_factor=0.0,  # sin skew para test puro
    )
    market = make_market(yes_id="Y", tick=0.01)
    book = make_book(token_id="Y", bids=[(0.46, 100.0)], asks=[(0.54, 100.0)])
    mm.update_inventory("Y", 10.0)  # tengo $10 long
    sigs = await mm.on_orderbook(market, book)
    sides = {s.side for s in sigs}
    assert sides == {Side.BUY, Side.SELL}


@pytest.mark.asyncio
async def test_skews_quotes_when_long():
    mm = MarketMakingStrategy(
        min_spread_ticks=4,
        quote_size_usd=5.0,
        max_inventory_usd=40.0,
        min_edge_bps=100,
        skew_factor=2.0,
    )
    market = make_market(yes_id="Y", tick=0.01)
    book = make_book(token_id="Y", bids=[(0.46, 100.0)], asks=[(0.54, 100.0)])
    # Inventario al maximo positivo (long).
    mm.update_inventory("Y", 40.0)
    sigs = await mm.on_orderbook(market, book)
    bids = [s for s in sigs if s.side == Side.BUY]
    asks = [s for s in sigs if s.side == Side.SELL]
    # Con long max y skew_factor=2: skew = 1.0 * 2 * 0.01 = 0.02 → ambos bajan.
    if bids:
        assert bids[0].target_price <= 0.49  # bid baja desde ~0.48 sin skew
    if asks:
        assert asks[0].target_price <= 0.51  # ask baja desde ~0.52 sin skew


@pytest.mark.asyncio
async def test_no_buy_when_inventory_at_max():
    mm = MarketMakingStrategy(
        min_spread_ticks=4,
        quote_size_usd=5.0,
        max_inventory_usd=20.0,
        min_edge_bps=100,
        skew_factor=0.0,
    )
    market = make_market(yes_id="Y", tick=0.01)
    book = make_book(token_id="Y", bids=[(0.46, 100.0)], asks=[(0.54, 100.0)])
    mm.update_inventory("Y", 20.0)  # ya en limite
    sigs = await mm.on_orderbook(market, book)
    # No deberiamos comprar mas si ya estamos al limite.
    assert all(s.side != Side.BUY for s in sigs)


@pytest.mark.asyncio
async def test_metadata_keys():
    mm = MarketMakingStrategy()
    meta = mm.metadata()
    for k in ("name", "edge_hypothesis", "primary_risk", "min_spread_ticks"):
        assert k in meta
