from __future__ import annotations

import pytest

from polybot.execution.paper import PaperBroker
from polybot.models import OrderStatus, OrderType, Side
from tests.fixtures.factories import make_book


def test_fok_full_fill():
    broker = PaperBroker()
    book = make_book(asks=[(0.51, 1000.0)])
    res = broker.place_order(
        token_id="tok-yes",
        side=Side.BUY,
        price=0.51,
        size_usd=10.0,
        order_type=OrderType.FOK,
        book=book,
    )
    assert res.order.status == OrderStatus.FILLED
    assert len(res.fills) == 1
    assert res.fills[0].price == 0.51
    assert res.fills[0].paper is True


def test_fok_no_fill_cancels():
    broker = PaperBroker()
    # Solo $4 de liquidez (8 shares * 0.5)
    book = make_book(asks=[(0.51, 8.0)])
    res = broker.place_order(
        token_id="tok-yes",
        side=Side.BUY,
        price=0.51,
        size_usd=20.0,  # quiere $20
        order_type=OrderType.FOK,
        book=book,
    )
    assert res.order.status == OrderStatus.CANCELLED
    assert res.fills == []


def test_gtc_partial_fill():
    broker = PaperBroker()
    # 8 shares disponibles a 0.51 (~$4.08), pero quiere $10 (~19.6 shares).
    book = make_book(asks=[(0.51, 8.0)])
    res = broker.place_order(
        token_id="tok-yes",
        side=Side.BUY,
        price=0.51,
        size_usd=10.0,
        order_type=OrderType.GTC,
        book=book,
    )
    assert res.order.status == OrderStatus.PARTIAL
    assert res.fills
    assert sum(f.size for f in res.fills) == pytest.approx(8.0)


def test_buy_respects_price_limit():
    broker = PaperBroker()
    # Solo asks > 0.55, la orden a 0.51 no toca nada.
    book = make_book(asks=[(0.56, 1000.0), (0.57, 500.0)])
    res = broker.place_order(
        token_id="tok-yes",
        side=Side.BUY,
        price=0.51,
        size_usd=10.0,
        order_type=OrderType.GTC,
        book=book,
    )
    assert res.order.status == OrderStatus.CANCELLED
    assert res.fills == []


def test_sell_consumes_bids_descending():
    broker = PaperBroker()
    book = make_book(bids=[(0.49, 100.0), (0.48, 200.0)])
    res = broker.place_order(
        token_id="tok-yes",
        side=Side.SELL,
        price=0.48,
        size_usd=5.0,  # < 100 * 0.49 = 49 disponibles
        order_type=OrderType.FOK,
        book=book,
    )
    assert res.order.status == OrderStatus.FILLED
    # Debe haber tocado el bid de 0.49 primero.
    assert res.fills[0].price == 0.49
