"""Tests de clients con respx (httpx mock)."""
from __future__ import annotations

import json

import httpx
import pytest
import respx

from polybot.clients.clob import ClobReadClient, _parse_orderbook
from polybot.clients.gamma import GammaClient
from polybot.models import Outcome, Side


@pytest.mark.asyncio
async def test_gamma_get_markets_parses_camelcase():
    payload = [
        {
            "conditionId": "0xabc",
            "question": "Will it rain?",
            "endDate": "2030-01-01T00:00:00Z",
            "clobTokenIds": '["10", "20"]',
            "outcomes": '["Yes", "No"]',
            "outcomePrices": '["0.6", "0.4"]',
            "tickSize": "0.01",
            "negRisk": False,
            "liquidity": 1000,
            "volume": 5000,
            "active": True,
            "closed": False,
        }
    ]
    async with respx.mock(base_url="https://gamma-api.polymarket.com") as r:
        r.get("/markets").mock(return_value=httpx.Response(200, json=payload))
        client = GammaClient()
        markets = await client.get_markets(limit=10)
        await client.aclose()

    assert len(markets) == 1
    m = markets[0]
    assert m.condition_id == "0xabc"
    assert m.tokens[0].outcome in (Outcome.YES, Outcome.NO)
    assert m.tokens[0].token_id == "10"
    assert m.liquidity == 1000


@pytest.mark.asyncio
async def test_gamma_get_market_raises_when_empty():
    async with respx.mock(base_url="https://gamma-api.polymarket.com") as r:
        r.get("/markets").mock(return_value=httpx.Response(200, json=[]))
        client = GammaClient()
        with pytest.raises(ValueError):
            await client.get_market("nope")
        await client.aclose()


def test_parse_orderbook_normalizes_order():
    data = {
        "bids": [{"price": "0.40", "size": "10"}, {"price": "0.49", "size": "5"}],
        "asks": [{"price": "0.52", "size": "20"}, {"price": "0.51", "size": "10"}],
        "timestamp": 1700000000000,
    }
    book = _parse_orderbook("tok", data)
    # bids deben quedar desc y asks asc.
    assert [lvl.price for lvl in book.bids] == [0.49, 0.40]
    assert [lvl.price for lvl in book.asks] == [0.51, 0.52]
    assert book.midpoint == pytest.approx(0.5)


@pytest.mark.asyncio
async def test_clob_get_orderbook_via_http():
    async with respx.mock(base_url="https://clob.polymarket.com") as r:
        r.get("/book").mock(
            return_value=httpx.Response(
                200,
                json={
                    "bids": [{"price": "0.49", "size": "100"}],
                    "asks": [{"price": "0.51", "size": "100"}],
                    "timestamp": 1700000000000,
                },
            )
        )
        client = ClobReadClient()
        book = await client.get_orderbook("tok-yes")
        await client.aclose()
    assert book.midpoint == pytest.approx(0.5)
