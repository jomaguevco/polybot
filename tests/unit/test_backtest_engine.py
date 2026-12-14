from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from polybot.backtesting.engine import BacktestEngine, BacktestReport
from polybot.models import (
    Market,
    NewsItem,
    OrderType,
    Outcome,
    Side,
    Signal,
    Token,
    Trade,
)
from polybot.strategies.base import Strategy
from tests.fixtures.factories import make_market


class _Recorder(Strategy):
    """Strategy de prueba que emite signals fijos en eventos especificos."""

    name = "recorder"

    def __init__(self) -> None:
        self.trades_seen: list[Trade] = []
        self.books_seen: list = []
        self._yielded: bool = False

    async def on_trade(self, market, trade):
        self.trades_seen.append(trade)
        return []

    async def on_orderbook(self, market, book):
        self.books_seen.append(book)
        return []

    def metadata(self):
        return {
            "name": self.name,
            "edge_hypothesis": "n/a",
            "primary_risk": "n/a",
        }


class _BuyAtFirstTrade(Strategy):
    """Compra YES la primera vez que ve un trade en YES, despues vende."""

    name = "buy_then_sell"

    def __init__(self, market: Market, *, edge_bps: int = 100) -> None:
        self.market = market
        self.edge_bps = edge_bps
        self._bought = False

    async def on_trade(self, market: Market, trade: Trade):
        yes = market.yes_token().token_id
        if trade.token_id != yes:
            return []
        if not self._bought:
            self._bought = True
            return [
                Signal(
                    strategy_name=self.name,
                    token_id=yes,
                    market_condition_id=market.condition_id,
                    side=Side.BUY,
                    target_price=trade.price + 0.05,  # cruza book
                    max_size_usd=10.0,
                    edge_bps=self.edge_bps,
                    reason="buy_first",
                    order_type=OrderType.GTC,
                )
            ]
        # Si tenemos posicion, cerramos al siguiente trade.
        return [
            Signal(
                strategy_name=self.name,
                token_id=yes,
                market_condition_id=market.condition_id,
                side=Side.SELL,
                target_price=trade.price - 0.05,  # cruza book
                max_size_usd=20.0,
                edge_bps=self.edge_bps,
                reason="close",
                order_type=OrderType.GTC,
            )
        ]

    async def on_orderbook(self, market, book):
        return []

    def metadata(self):
        return {"name": self.name, "edge_hypothesis": "test", "primary_risk": "n/a"}


def _trade_seq() -> list[Trade]:
    base = datetime(2026, 3, 1, tzinfo=timezone.utc)
    return [
        Trade(token_id="Y", side=Side.BUY, price=0.40, size=10, timestamp=base),
        Trade(
            token_id="Y",
            side=Side.BUY,
            price=0.50,
            size=10,
            timestamp=base + timedelta(minutes=1),
        ),
        Trade(
            token_id="Y",
            side=Side.SELL,
            price=0.55,
            size=10,
            timestamp=base + timedelta(minutes=2),
        ),
    ]


@pytest.mark.asyncio
async def test_engine_calls_strategy_on_each_trade():
    market = make_market(yes_id="Y", no_id="N")
    rec = _Recorder()
    engine = BacktestEngine(market=market)
    trades = _trade_seq()
    report = await engine.run(strategy=rec, trades=trades)
    assert len(rec.trades_seen) == 3
    assert len(rec.books_seen) == 3
    assert isinstance(report, BacktestReport)
    assert report.n_signals == 0


@pytest.mark.asyncio
async def test_engine_skips_trades_outside_market_tokens():
    market = make_market(yes_id="Y", no_id="N")
    rec = _Recorder()
    engine = BacktestEngine(market=market)
    base = datetime(2026, 3, 1, tzinfo=timezone.utc)
    trades = [
        Trade(token_id="other", side=Side.BUY, price=0.5, size=1, timestamp=base),
        Trade(token_id="Y", side=Side.BUY, price=0.5, size=1, timestamp=base),
    ]
    await engine.run(strategy=rec, trades=trades)
    assert len(rec.trades_seen) == 1
    assert rec.trades_seen[0].token_id == "Y"


@pytest.mark.asyncio
async def test_engine_buy_then_sell_realized_pnl():
    market = make_market(yes_id="Y", no_id="N")
    strat = _BuyAtFirstTrade(market)
    engine = BacktestEngine(market=market, starting_equity=100.0)
    report = await engine.run(strategy=strat, trades=_trade_seq())
    assert report.n_fills >= 2
    # Compramos cuando el precio era 0.40, vendemos cuando era 0.50/0.55.
    # P&L realizado debe ser positivo (no exigimos cantidad exacta — depende del
    # book sintetico, pero el signo si).
    assert report.realized_pnl > 0
    assert report.final_equity > report.starting_equity


@pytest.mark.asyncio
async def test_engine_records_equity_curve():
    market = make_market(yes_id="Y", no_id="N")
    rec = _Recorder()
    engine = BacktestEngine(market=market)
    report = await engine.run(strategy=rec, trades=_trade_seq())
    assert len(report.equity_curve) == 3
    assert report.equity_curve[0][1] == pytest.approx(engine.starting_equity)


@pytest.mark.asyncio
async def test_synthetic_book_has_correct_token_id():
    market = make_market(yes_id="Y", no_id="N")
    rec = _Recorder()
    engine = BacktestEngine(market=market)
    base = datetime(2026, 3, 1, tzinfo=timezone.utc)
    await engine.run(
        strategy=rec,
        trades=[
            Trade(token_id="Y", side=Side.BUY, price=0.42, size=1, timestamp=base),
        ],
    )
    book = rec.books_seen[0]
    assert book.token_id == "Y"
    assert book.midpoint is not None
    assert abs(book.midpoint - 0.42) < 0.05


@pytest.mark.asyncio
async def test_engine_summary_keys():
    market = make_market(yes_id="Y", no_id="N")
    rec = _Recorder()
    engine = BacktestEngine(market=market)
    report = await engine.run(strategy=rec, trades=_trade_seq())
    summary = report.summary()
    for k in (
        "strategy",
        "starting_equity",
        "final_equity",
        "total_pnl",
        "n_signals",
        "n_fills",
        "hit_rate",
        "sharpe",
        "max_drawdown",
    ):
        assert k in summary
