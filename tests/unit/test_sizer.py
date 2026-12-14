from __future__ import annotations

import pytest

from polybot.execution.sizer import kelly_fraction, size_signal
from polybot.models import Side
from tests.fixtures.factories import make_signal


def test_kelly_zero_when_no_edge():
    # prob = price -> Kelly = 0
    assert kelly_fraction(0.5, 0.5) == pytest.approx(0.0, abs=1e-9)


def test_kelly_positive_with_edge():
    f = kelly_fraction(0.6, 0.5)  # cree 60%, mercado dice 50%
    assert 0.0 < f <= 1.0


def test_kelly_clamped_to_one():
    # prob extremo no debe romper, debe quedar en (0, 1].
    f = kelly_fraction(0.99, 0.01)
    assert 0.9 < f <= 1.0


def test_kelly_invalid_inputs():
    assert kelly_fraction(0.5, 0.0) == 0.0
    assert kelly_fraction(0.5, 1.0) == 0.0
    assert kelly_fraction(-0.1, 0.5) == 0.0


def test_size_respects_signal_max():
    sig = make_signal(max_size_usd=5.0, edge_bps=2000)
    s = size_signal(sig, equity_usd=1000.0, max_position_per_market=100.0)
    assert s <= 5.0


def test_size_respects_market_limit():
    sig = make_signal(max_size_usd=999.0, edge_bps=2000, target_price=0.5)
    s = size_signal(sig, equity_usd=1000.0, max_position_per_market=20.0)
    assert s <= 20.0


def test_size_zero_equity():
    sig = make_signal()
    assert size_signal(sig, equity_usd=0.0) == 0.0


def test_size_uses_estimated_prob():
    sig = make_signal(side=Side.BUY, target_price=0.5, max_size_usd=999, edge_bps=500)
    # Con prob explicita 0.6 (10% edge real), Kelly fraccionado deberia dar > 0.
    s = size_signal(sig, equity_usd=100.0, estimated_prob=0.6)
    assert s > 0
