"""Tests del execution engine en modo paper."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

from polybot.config import Mode, Settings
from polybot.data.store import Store
from polybot.execution.engine import ExecutionEngine
from polybot.execution.paper import PaperBroker
from polybot.models import OrderStatus, Outcome, Position, Side
from polybot.risk.kill_switch import KillSwitch
from polybot.risk.limits import RiskLimits
from tests.fixtures.factories import make_book, make_signal


@pytest.fixture
def tmp_settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        mode=Mode.PAPER,
        max_daily_loss=10.0,
        max_position_per_market=40.0,
        max_total_exposure=150.0,
        min_edge_bps=300,
        database_url=f"sqlite:///{tmp_path / 'test.db'}",
        audit_log_path=tmp_path / "audit.jsonl",
    )


@pytest.fixture
def engine(tmp_settings):
    store = Store(tmp_settings.database_url)
    store.init_schema()
    limits = RiskLimits(
        max_daily_loss=tmp_settings.max_daily_loss,
        max_position_per_market=tmp_settings.max_position_per_market,
        max_total_exposure=tmp_settings.max_total_exposure,
        min_edge_bps=tmp_settings.min_edge_bps,
    )
    ks = KillSwitch(limits=limits, daily_pnl_fn=lambda: 0.0)
    eng = ExecutionEngine(
        settings=tmp_settings,
        store=store,
        kill_switch=ks,
        limits=limits,
        paper_broker=PaperBroker(),
    )
    return eng


@pytest.mark.asyncio
async def test_handle_signal_paper_full_flow(engine):
    sig = make_signal(edge_bps=500, max_size_usd=10.0, target_price=0.51)
    book = make_book(asks=[(0.51, 1000.0)])
    order = await engine.handle_signal(
        sig, book=book, equity_usd=100.0, positions=[], daily_pnl=0.0
    )
    assert order is not None
    assert order.status == OrderStatus.FILLED


@pytest.mark.asyncio
async def test_handle_signal_rejected_by_kill_switch(engine):
    engine.kill.trigger("manual test")
    sig = make_signal()
    out = await engine.handle_signal(
        sig, book=make_book(), equity_usd=100.0, positions=[], daily_pnl=0.0
    )
    assert out is None


@pytest.mark.asyncio
async def test_handle_signal_rejected_by_low_edge(engine):
    sig = make_signal(edge_bps=50)  # debajo del minimo
    out = await engine.handle_signal(
        sig, book=make_book(), equity_usd=100.0, positions=[], daily_pnl=0.0
    )
    assert out is None


@pytest.mark.asyncio
async def test_audit_log_writes_events(engine, tmp_settings):
    sig = make_signal(edge_bps=500, max_size_usd=10.0)
    book = make_book(asks=[(0.51, 1000.0)])
    await engine.handle_signal(
        sig, book=book, equity_usd=100.0, positions=[], daily_pnl=0.0
    )
    assert tmp_settings.audit_log_path.exists()
    lines = tmp_settings.audit_log_path.read_text().splitlines()
    assert any('"signal_accepted"' in l for l in lines)
    assert any('"fill"' in l for l in lines)
