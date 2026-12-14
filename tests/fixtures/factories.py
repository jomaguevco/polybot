"""Factories deterministicas para tests."""
from __future__ import annotations

from datetime import datetime, timezone

from polybot.models import (
    Market,
    Orderbook,
    OrderbookLevel,
    Outcome,
    Side,
    Signal,
    Token,
)
from polybot.utils.time import utcnow


def make_market(
    *,
    cid: str = "0xtest",
    yes_id: str = "tok-yes",
    no_id: str = "tok-no",
    tick: float = 0.01,
    liquidity: float = 1000.0,
) -> Market:
    return Market(
        condition_id=cid,
        question="Will X happen?",
        end_date=datetime(2030, 1, 1, tzinfo=timezone.utc),
        tokens=(
            Token(token_id=yes_id, outcome=Outcome.YES),
            Token(token_id=no_id, outcome=Outcome.NO),
        ),
        tick_size=tick,
        liquidity=liquidity,
    )


def make_book(
    token_id: str = "tok-yes",
    *,
    bids: list[tuple[float, float]] | None = None,
    asks: list[tuple[float, float]] | None = None,
    timestamp: datetime | None = None,
) -> Orderbook:
    bids = bids if bids is not None else [(0.49, 100.0), (0.48, 200.0)]
    asks = asks if asks is not None else [(0.51, 100.0), (0.52, 200.0)]
    return Orderbook(
        token_id=token_id,
        timestamp=timestamp if timestamp is not None else utcnow(),
        bids=tuple(OrderbookLevel(price=p, size=s) for p, s in bids),
        asks=tuple(OrderbookLevel(price=p, size=s) for p, s in asks),
    )


def make_signal(
    *,
    strategy: str = "arbitrage",
    token_id: str = "tok-yes",
    cid: str = "0xtest",
    side: Side = Side.BUY,
    target_price: float = 0.51,
    max_size_usd: float = 10.0,
    edge_bps: int = 500,
) -> Signal:
    return Signal(
        strategy_name=strategy,
        token_id=token_id,
        market_condition_id=cid,
        side=side,
        target_price=target_price,
        max_size_usd=max_size_usd,
        edge_bps=edge_bps,
        reason="test signal",
    )
