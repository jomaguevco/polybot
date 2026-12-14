from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from polybot.backtesting.metrics import (
    calmar_ratio,
    equity_buckets,
    win_loss_breakdown,
)
from polybot.models import Fill, Side


def _fill(side, price, size, ts):
    return Fill(
        order_id="o",
        client_order_id="c",
        token_id="t",
        side=side,
        price=price,
        size=size,
        timestamp=ts,
        paper=True,
    )


def test_calmar_basic():
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    curve = [(base, 100), (base + timedelta(days=365), 110)]
    cr = calmar_ratio(curve, max_dd=0.05)
    # CAGR ~ 10%, dd 5% -> calmar ~ 2
    assert cr is not None
    assert cr == pytest.approx(2.0, rel=0.1)


def test_calmar_returns_none_zero_dd():
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    curve = [(base, 100), (base + timedelta(days=30), 110)]
    assert calmar_ratio(curve, max_dd=0.0) is None


def test_calmar_returns_none_short_curve():
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert calmar_ratio([(base, 100)], max_dd=0.05) is None


def test_win_loss_breakdown_basic():
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    fills = [
        _fill(Side.BUY, 0.5, 10, base),
        _fill(Side.SELL, 0.6, 10, base + timedelta(seconds=1)),  # +$1 win
        _fill(Side.BUY, 0.7, 10, base + timedelta(seconds=2)),
        _fill(Side.SELL, 0.5, 10, base + timedelta(seconds=3)),  # -$2 loss
    ]
    wl = win_loss_breakdown(fills)
    assert wl["n_wins"] == 1
    assert wl["n_losses"] == 1
    assert wl["avg_win_usd"] == pytest.approx(1.0)
    assert wl["avg_loss_usd"] == pytest.approx(2.0)
    assert wl["profit_factor"] == pytest.approx(0.5)


def test_win_loss_partial_close():
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    fills = [
        _fill(Side.BUY, 0.5, 10, base),
        _fill(Side.SELL, 0.6, 5, base + timedelta(seconds=1)),  # +$0.5
        _fill(Side.SELL, 0.55, 5, base + timedelta(seconds=2)),  # +$0.25
    ]
    wl = win_loss_breakdown(fills)
    assert wl["n_wins"] == 2
    assert wl["n_losses"] == 0


def test_equity_buckets_daily():
    d1 = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)
    d2 = datetime(2026, 1, 2, 12, tzinfo=timezone.utc)
    curve = [(d1, 100), (d1, 105), (d2, 110)]
    buckets = equity_buckets(curve, period="day")
    assert len(buckets) == 2
    assert buckets["2026-01-01"]["pnl"] == pytest.approx(5.0)
    assert buckets["2026-01-02"]["pnl"] == pytest.approx(0.0)


def test_equity_buckets_weekly():
    d1 = datetime(2026, 1, 5, tzinfo=timezone.utc)  # week 2
    d2 = datetime(2026, 1, 13, tzinfo=timezone.utc)  # week 3
    curve = [(d1, 100), (d2, 110)]
    buckets = equity_buckets(curve, period="week")
    assert len(buckets) == 2


def test_equity_buckets_invalid_period():
    with pytest.raises(ValueError):
        equity_buckets([], period="month")


def test_equity_buckets_empty():
    assert equity_buckets([]) == {}
