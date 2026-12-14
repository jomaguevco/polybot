"""Tests del path live de ExecutionEngine, con LiveBroker fakeado."""
from __future__ import annotations

from pathlib import Path

import pytest

from polybot.config import Mode, Settings
from polybot.data.store import Store
from polybot.execution.engine import ExecutionEngine
from polybot.execution.live import LiveBroker, LiveBrokerFatalError
from polybot.models import OrderStatus, OrderType, Side
from polybot.risk.kill_switch import KillSwitch
from polybot.risk.limits import RiskLimits
from tests.fixtures.factories import make_book, make_signal


class FakeSDK:
    def __init__(self, responses=None):
        self.responses = list(responses or [])

    def create_and_post_order(self, args, **kwargs):
        if not self.responses:
            return {"success": False, "errorMsg": "no resp"}
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    def cancel(self, order_id):
        return {"success": True}

    def cancel_all(self):
        return {"canceled": 0}

    def get_orders(self):
        return []


def _build_engine(tmp_path: Path, sdk: FakeSDK):
    settings = Settings(
        _env_file=None,
        mode=Mode.LIVE,
        private_key="0x" + "a" * 64,
        max_daily_loss=100,
        max_position_per_market=40,
        max_total_exposure=150,
        min_edge_bps=300,
        database_url=f"sqlite:///{tmp_path / 'l.db'}",
        audit_log_path=tmp_path / "audit.jsonl",
    )
    store = Store(settings.database_url)
    store.init_schema()
    limits = RiskLimits(
        max_daily_loss=settings.max_daily_loss,
        max_position_per_market=settings.max_position_per_market,
        max_total_exposure=settings.max_total_exposure,
        min_edge_bps=settings.min_edge_bps,
    )
    kill = KillSwitch(limits=limits, daily_pnl_fn=lambda: 0.0)
    broker = LiveBroker(settings, sdk_client=sdk)
    engine = ExecutionEngine(
        settings=settings,
        store=store,
        kill_switch=kill,
        limits=limits,
        live_broker=broker,
    )
    return engine, store, kill, settings


@pytest.mark.asyncio
async def test_live_path_full_fill_persists_order_and_fill(tmp_path: Path):
    sdk = FakeSDK(
        responses=[
            {
                "success": True,
                "orderID": "0xord",
                "fills": [{"price": 0.51, "size": 19.6, "fee": 0.0}],
            }
        ]
    )
    engine, store, kill, settings = _build_engine(tmp_path, sdk)
    sig = make_signal(target_price=0.51, edge_bps=500, max_size_usd=10.0)
    order = await engine.handle_signal(
        sig,
        book=make_book(asks=[(0.51, 1000)]),
        equity_usd=100.0,
        positions=[],
        daily_pnl=0.0,
    )
    assert order is not None
    assert order.status == OrderStatus.FILLED
    fills = store.get_fills()
    assert len(fills) == 1
    assert fills[0].paper is False


@pytest.mark.asyncio
async def test_live_fatal_triggers_kill_switch(tmp_path: Path):
    sdk = FakeSDK(
        responses=[{"success": False, "errorMsg": "Insufficient USDC balance"}]
    )
    engine, store, kill, settings = _build_engine(tmp_path, sdk)
    sig = make_signal(edge_bps=500, max_size_usd=10.0)
    out = await engine.handle_signal(
        sig,
        book=make_book(asks=[(0.51, 1000)]),
        equity_usd=100.0,
        positions=[],
        daily_pnl=0.0,
    )
    assert out is None
    assert kill.state.triggered
    assert "live_fatal" in (kill.state.reason or "")


@pytest.mark.asyncio
async def test_live_recoverable_error_returns_cancelled(tmp_path: Path):
    sdk = FakeSDK(responses=[{"success": False, "errorMsg": "tick size mismatch"}])
    engine, store, kill, settings = _build_engine(tmp_path, sdk)
    sig = make_signal(edge_bps=500, max_size_usd=10.0)
    order = await engine.handle_signal(
        sig,
        book=make_book(asks=[(0.51, 1000)]),
        equity_usd=100.0,
        positions=[],
        daily_pnl=0.0,
    )
    assert order is not None
    assert order.status == OrderStatus.CANCELLED
    assert not kill.state.triggered  # no es fatal


def test_engine_requires_live_broker_when_live(tmp_path: Path):
    settings = Settings(
        _env_file=None,
        mode=Mode.LIVE,
        private_key="0x" + "a" * 64,
        database_url=f"sqlite:///{tmp_path / 'x.db'}",
    )
    store = Store(settings.database_url)
    store.init_schema()
    limits = RiskLimits(
        max_daily_loss=10,
        max_position_per_market=10,
        max_total_exposure=10,
        min_edge_bps=100,
    )
    kill = KillSwitch(limits=limits, daily_pnl_fn=lambda: 0.0)
    with pytest.raises(RuntimeError, match="live_broker"):
        ExecutionEngine(
            settings=settings,
            store=store,
            kill_switch=kill,
            limits=limits,
        )
