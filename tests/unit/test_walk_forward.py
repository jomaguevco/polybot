from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from polybot.backtesting.walk_forward import (
    WalkForwardReport,
    split_trades_by_folds,
    walk_forward,
)
from polybot.models import Side, Trade
from polybot.strategies.arbitrage import ArbitrageStrategy
from tests.fixtures.factories import make_market


def test_split_trades_by_folds_balanced():
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    trades = [
        Trade(
            token_id="Y",
            side=Side.BUY,
            price=0.5,
            size=1,
            timestamp=base + timedelta(minutes=i),
        )
        for i in range(10)
    ]
    folds = split_trades_by_folds(trades, n_folds=5)
    assert len(folds) == 5
    assert sum(len(f) for f in folds) == 10


def test_split_trades_uneven_remainder_in_last():
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    trades = [
        Trade(token_id="Y", side=Side.BUY, price=0.5, size=1, timestamp=base + timedelta(minutes=i))
        for i in range(11)
    ]
    folds = split_trades_by_folds(trades, n_folds=5)
    assert sum(len(f) for f in folds) == 11
    assert len(folds[-1]) >= len(folds[0])


def test_split_zero_folds_raises():
    with pytest.raises(ValueError):
        split_trades_by_folds([], 0)


def test_split_empty_trades_returns_empty_folds():
    folds = split_trades_by_folds([], 3)
    assert folds == [[], [], []]


@pytest.mark.asyncio
async def test_walk_forward_basic():
    market = make_market(yes_id="Y", no_id="N")
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    trades = [
        Trade(
            token_id="Y",
            side=Side.BUY,
            price=0.5,
            size=10,
            timestamp=base + timedelta(minutes=i),
        )
        for i in range(20)
    ]
    report = await walk_forward(
        market=market,
        trades=trades,
        strategy_factory=lambda: ArbitrageStrategy(min_edge_bps=300),
        n_folds=4,
    )
    assert isinstance(report, WalkForwardReport)
    assert report.n_folds == 4
    assert len(report.fold_reports) == 4


@pytest.mark.asyncio
async def test_walk_forward_empty_trades():
    market = make_market()
    report = await walk_forward(
        market=market,
        trades=[],
        strategy_factory=lambda: ArbitrageStrategy(),
        n_folds=3,
    )
    assert report.n_folds == 0


@pytest.mark.asyncio
async def test_walk_forward_summary_keys():
    market = make_market(yes_id="Y", no_id="N")
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    trades = [
        Trade(
            token_id="Y",
            side=Side.BUY,
            price=0.5,
            size=10,
            timestamp=base + timedelta(hours=i),
        )
        for i in range(8)
    ]
    report = await walk_forward(
        market=market,
        trades=trades,
        strategy_factory=lambda: ArbitrageStrategy(),
        n_folds=2,
    )
    summary = report.summary()
    for k in (
        "n_folds",
        "avg_sharpe",
        "avg_total_pnl",
        "avg_max_drawdown",
        "is_consistent",
        "fold_pnls",
    ):
        assert k in summary
