from __future__ import annotations

from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from polybot.models import (
    Market,
    Orderbook,
    OrderbookLevel,
    Outcome,
    Side,
    Token,
)


def test_orderbook_level_price_in_range():
    OrderbookLevel(price=0.5, size=10)
    with pytest.raises(ValidationError):
        OrderbookLevel(price=1.5, size=10)
    with pytest.raises(ValidationError):
        OrderbookLevel(price=-0.1, size=10)


def test_market_requires_two_tokens():
    with pytest.raises(ValidationError):
        Market(
            condition_id="x",
            question="?",
            tokens=(Token(token_id="a", outcome=Outcome.YES),),
        )


def test_orderbook_midpoint_and_spread():
    book = Orderbook(
        token_id="t",
        timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
        bids=(OrderbookLevel(price=0.49, size=100),),
        asks=(OrderbookLevel(price=0.51, size=100),),
    )
    assert book.midpoint == pytest.approx(0.5)
    assert book.spread == pytest.approx(0.02)


def test_orderbook_liquidity_within_bps():
    book = Orderbook(
        token_id="t",
        timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
        bids=(OrderbookLevel(price=0.49, size=100),),
        asks=(
            OrderbookLevel(price=0.51, size=100),  # 100 shares * 0.51 = $51
            OrderbookLevel(price=0.52, size=200),
            OrderbookLevel(price=0.60, size=500),  # fuera del rango bps
        ),
    )
    # 0.51 -> +200bps = 0.5202, debe incluir 0.51 y 0.52.
    liq = book.liquidity_within_bps(Side.BUY, 200)
    assert liq == pytest.approx(0.51 * 100 + 0.52 * 200)


def test_market_token_lookup():
    m = Market(
        condition_id="x",
        question="?",
        tokens=(
            Token(token_id="y", outcome=Outcome.YES),
            Token(token_id="n", outcome=Outcome.NO),
        ),
    )
    assert m.yes_token().token_id == "y"
    assert m.no_token().token_id == "n"
    assert m.token_by_id("y").outcome == Outcome.YES
    with pytest.raises(ValueError):
        m.token_by_id("zzz")
