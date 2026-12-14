from __future__ import annotations

import pytest

from polybot.models import Outcome, Position, Side
from polybot.risk.limits import Allow, Deny, RiskLimits, check_signal
from tests.fixtures.factories import make_book, make_signal


@pytest.fixture
def limits() -> RiskLimits:
    return RiskLimits(
        max_daily_loss=10.0,
        max_position_per_market=40.0,
        max_total_exposure=150.0,
        min_edge_bps=300,
    )


def test_allow_basic_signal(limits):
    sig = make_signal(edge_bps=500, max_size_usd=10.0)
    book = make_book(asks=[(0.51, 1000.0)])  # mucha liq
    decision = check_signal(sig, limits=limits, positions=[], daily_pnl=0.0, book=book)
    assert isinstance(decision, Allow)


def test_deny_low_edge(limits):
    sig = make_signal(edge_bps=100)  # < 300
    decision = check_signal(sig, limits=limits, positions=[], daily_pnl=0.0, book=make_book())
    assert isinstance(decision, Deny)
    assert "edge" in decision.reason


def test_deny_daily_loss_breached(limits):
    sig = make_signal()
    decision = check_signal(
        sig, limits=limits, positions=[], daily_pnl=-20.0, book=make_book()
    )
    assert isinstance(decision, Deny)
    assert "daily" in decision.reason.lower()


def test_deny_position_limit_per_market(limits):
    sig = make_signal(max_size_usd=50.0)  # > 40
    decision = check_signal(
        sig, limits=limits, positions=[], daily_pnl=0.0, book=make_book(asks=[(0.51, 9999)])
    )
    assert isinstance(decision, Deny)
    assert "mercado" in decision.reason or "market" in decision.reason.lower()


def test_deny_total_exposure(limits):
    # Tres posiciones grandes ya en el book.
    pos = [
        Position(
            token_id=f"t-{i}",
            market_condition_id=f"c-{i}",
            outcome=Outcome.YES,
            size=100,
            avg_price=0.5,
        )
        for i in range(3)
    ]  # exposicion = 3 * 100 * 0.5 = 150
    sig = make_signal(token_id="other-token", max_size_usd=20)
    decision = check_signal(
        sig, limits=limits, positions=pos, daily_pnl=0.0, book=make_book(asks=[(0.51, 9999)])
    )
    assert isinstance(decision, Deny)
    assert "exposicion" in decision.reason.lower() or "total" in decision.reason.lower()


def test_deny_insufficient_liquidity(limits):
    # Solo $5 de liquidez en el book.
    sig = make_signal(max_size_usd=20)
    book = make_book(asks=[(0.51, 9.0)])  # 9 shares * 0.51 = $4.59
    decision = check_signal(sig, limits=limits, positions=[], daily_pnl=0.0, book=book)
    assert isinstance(decision, Deny)
    assert "liquidez" in decision.reason.lower()


def test_sell_without_position_denied(limits):
    sig = make_signal(side=Side.SELL, max_size_usd=10.0)
    book = make_book(bids=[(0.49, 1000)])
    decision = check_signal(sig, limits=limits, positions=[], daily_pnl=0.0, book=book)
    assert isinstance(decision, Deny)
