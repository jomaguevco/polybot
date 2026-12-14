from __future__ import annotations

import pytest

from polybot.models import OrderType, Outcome, Side
from polybot.strategies.arbitrage import ArbitrageStrategy
from tests.fixtures.factories import make_book, make_market


@pytest.mark.asyncio
async def test_no_signal_until_both_books_seen():
    arb = ArbitrageStrategy(min_edge_bps=300)
    market = make_market(yes_id="Y", no_id="N")
    # Solo un book — no debe emitir nada todavia.
    yes_book = make_book(token_id="Y", asks=[(0.40, 100.0)])
    sigs = await arb.on_orderbook(market, yes_book)
    assert sigs == []


@pytest.mark.asyncio
async def test_emits_arb_signals_when_sum_under_one():
    arb = ArbitrageStrategy(min_edge_bps=300, max_per_leg_usd=20.0)
    market = make_market(yes_id="Y", no_id="N")
    yes_book = make_book(token_id="Y", asks=[(0.40, 100.0)])
    no_book = make_book(token_id="N", asks=[(0.50, 100.0)])
    # 0.40 + 0.50 = 0.90, edge = 1000 bps.
    await arb.on_orderbook(market, yes_book)
    sigs = await arb.on_orderbook(market, no_book)
    assert len(sigs) == 2
    sides = {s.side for s in sigs}
    tokens = {s.token_id for s in sigs}
    assert sides == {Side.BUY}
    assert tokens == {"Y", "N"}
    assert all(s.order_type == OrderType.FOK for s in sigs)
    assert all(s.edge_bps >= 1000 for s in sigs)
    # Tienen el mismo arb_pair_id.
    pair_ids = {s.metadata["arb_pair_id"] for s in sigs}
    assert len(pair_ids) == 1


@pytest.mark.asyncio
async def test_no_signal_when_edge_below_threshold():
    arb = ArbitrageStrategy(min_edge_bps=500)  # 5%
    market = make_market(yes_id="Y", no_id="N")
    yes_book = make_book(token_id="Y", asks=[(0.49, 100.0)])
    no_book = make_book(token_id="N", asks=[(0.50, 100.0)])
    # 0.49 + 0.50 = 0.99, edge = 100 bps < 500
    await arb.on_orderbook(market, yes_book)
    sigs = await arb.on_orderbook(market, no_book)
    assert sigs == []


@pytest.mark.asyncio
async def test_no_signal_when_sum_above_one():
    arb = ArbitrageStrategy(min_edge_bps=300)
    market = make_market(yes_id="Y", no_id="N")
    yes_book = make_book(token_id="Y", asks=[(0.55, 100.0)])
    no_book = make_book(token_id="N", asks=[(0.55, 100.0)])
    # sum = 1.10, sin edge.
    await arb.on_orderbook(market, yes_book)
    sigs = await arb.on_orderbook(market, no_book)
    assert sigs == []


@pytest.mark.asyncio
async def test_size_capped_by_min_liquidity_and_max_per_leg():
    arb = ArbitrageStrategy(min_edge_bps=300, max_per_leg_usd=100.0)
    market = make_market(yes_id="Y", no_id="N")
    # YES tiene poca liquidez: 5 shares a 0.40 = $2 disponibles.
    yes_book = make_book(token_id="Y", asks=[(0.40, 5.0)])
    no_book = make_book(token_id="N", asks=[(0.50, 1000.0)])
    await arb.on_orderbook(market, yes_book)
    sigs = await arb.on_orderbook(market, no_book)
    assert len(sigs) == 2
    # Ambos signals deben estar capeados al lado mas chico (~$2).
    assert all(s.max_size_usd <= 2.5 for s in sigs)


@pytest.mark.asyncio
async def test_metadata_includes_required_fields():
    arb = ArbitrageStrategy()
    meta = arb.metadata()
    for k in ("name", "edge_hypothesis", "primary_risk", "min_edge_bps"):
        assert k in meta
