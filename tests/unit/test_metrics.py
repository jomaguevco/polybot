from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from polybot.models import Fill, Outcome, Position, Side
from polybot.observability.metrics import (
    daily_pnl,
    hit_rate,
    max_drawdown,
    realized_pnl_from_fills,
    sharpe,
    snapshot,
    total_exposure_usd,
)


def _fill(side: Side, price: float, size: float, ts: datetime, fee: float = 0.0) -> Fill:
    return Fill(
        order_id="o",
        client_order_id="c",
        token_id="t",
        side=side,
        price=price,
        size=size,
        timestamp=ts,
        fee=fee,
        paper=True,
    )


def test_realized_pnl_from_fills_buy_then_sell():
    t = datetime(2026, 1, 1, tzinfo=timezone.utc)
    fills = [
        _fill(Side.BUY, 0.5, 100, t),
        _fill(Side.SELL, 0.6, 100, t + timedelta(minutes=5)),
    ]
    # buy = -50, sell = +60 => realized = +10
    assert realized_pnl_from_fills(fills) == pytest.approx(10.0)


def test_realized_pnl_respects_since():
    t = datetime(2026, 1, 1, tzinfo=timezone.utc)
    fills = [
        _fill(Side.BUY, 0.5, 100, t - timedelta(days=1)),  # ignorado
        _fill(Side.SELL, 0.6, 100, t),
    ]
    assert realized_pnl_from_fills(fills, since=t) == pytest.approx(60.0)


def test_total_exposure():
    pos = [
        Position(token_id="a", market_condition_id="x", outcome=Outcome.YES, size=10, avg_price=0.5),
        Position(token_id="b", market_condition_id="y", outcome=Outcome.NO, size=20, avg_price=0.4),
    ]
    marks = {"a": 0.6, "b": 0.4}
    # 10 * 0.6 + 20 * 0.4 = 6 + 8 = 14
    assert total_exposure_usd(pos, marks) == pytest.approx(14.0)


def test_sharpe_zero_for_constant_returns():
    assert sharpe([1.0, 1.0, 1.0]) == 0.0


def test_sharpe_positive_for_positive_returns():
    s = sharpe([0.01, 0.02, 0.015, 0.005])
    assert s > 0


def test_max_drawdown():
    # Pico 100 -> 60 = 40% drawdown.
    assert max_drawdown([100, 110, 80, 60, 90]) == pytest.approx(0.4545, abs=1e-3)


def test_max_drawdown_empty():
    assert max_drawdown([]) == 0.0


def test_hit_rate_basic():
    t = datetime(2026, 1, 1, tzinfo=timezone.utc)
    fills = [
        _fill(Side.BUY, 0.5, 10, t),
        _fill(Side.SELL, 0.6, 10, t + timedelta(seconds=1)),  # win
        _fill(Side.BUY, 0.7, 10, t + timedelta(seconds=2)),
        _fill(Side.SELL, 0.5, 10, t + timedelta(seconds=3)),  # loss
    ]
    assert hit_rate(fills) == pytest.approx(0.5)


def test_snapshot_smoke():
    pos = [Position(token_id="t", market_condition_id="x", outcome=Outcome.YES, size=10, avg_price=0.5)]
    marks = {"t": 0.6}
    snap = snapshot(
        equity=100.0,
        positions=pos,
        marks=marks,
        open_orders=2,
        fills_today=[],
    )
    assert snap.equity == 100.0
    assert snap.exposure == pytest.approx(6.0)
    assert snap.unrealized_pnl == pytest.approx(1.0)


def test_daily_pnl_combines():
    t = datetime.utcnow().replace(tzinfo=timezone.utc)
    pos = [Position(token_id="t", market_condition_id="x", outcome=Outcome.YES, size=10, avg_price=0.5)]
    marks = {"t": 0.6}  # +1 unrealized
    fills = [
        _fill(Side.SELL, 0.6, 5, t),  # +3
    ]
    pnl = daily_pnl(fills, pos, marks)
    assert pnl == pytest.approx(3.0 + 1.0)
