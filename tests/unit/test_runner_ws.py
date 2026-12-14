"""Tests del integration WS dentro del PaperRunner."""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from polybot.config import Mode, Settings
from polybot.data.store import Store
from polybot.execution.engine import ExecutionEngine
from polybot.execution.paper import PaperBroker
from polybot.risk.kill_switch import KillSwitch
from polybot.risk.limits import RiskLimits
from polybot.runner import PaperRunner
from polybot.strategies.arbitrage import ArbitrageStrategy
from tests.fixtures.factories import make_market


class _NoopGamma:
    async def aclose(self):
        pass


class _NoopClob:
    async def get_orderbook(self, token_id):
        # No deberia llamarse cuando WS esta activo y el book ya viene por WS.
        # Pero por si llega un tick periodico, retornamos un book vacio valido.
        from polybot.models import Orderbook

        from polybot.utils.time import utcnow
        return Orderbook(token_id=token_id, timestamp=utcnow(), bids=(), asks=())

    async def aclose(self):
        pass


def _build_runner(tmp_path: Path):
    market = make_market(yes_id="Y", no_id="N")
    settings = Settings(
        _env_file=None,
        mode=Mode.PAPER,
        max_daily_loss=100,
        max_position_per_market=40,
        max_total_exposure=150,
        min_edge_bps=300,
        database_url=f"sqlite:///{tmp_path / 'r.db'}",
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
    engine = ExecutionEngine(
        settings=settings,
        store=store,
        kill_switch=kill,
        limits=limits,
        paper_broker=PaperBroker(),
    )
    runner = PaperRunner(
        settings=settings,
        store=store,
        engine=engine,
        kill_switch=kill,
        gamma=_NoopGamma(),
        clob=_NoopClob(),
        strategies=[ArbitrageStrategy(min_edge_bps=300, max_per_leg_usd=15.0)],
        markets=[market],
        tick_seconds=10.0,
    )
    return runner, store


@pytest.mark.asyncio
async def test_ws_book_handler_dispatches_to_strategy(tmp_path: Path):
    runner, store = _build_runner(tmp_path)

    msg_yes = {
        "event_type": "book",
        "asset_id": "Y",
        "buys": [{"price": "0.39", "size": "100"}],
        "sells": [{"price": "0.40", "size": "100"}],
    }
    msg_no = {
        "event_type": "book",
        "asset_id": "N",
        "buys": [{"price": "0.49", "size": "100"}],
        "sells": [{"price": "0.50", "size": "100"}],
    }
    # 0.40 + 0.50 = 0.90 → arb edge 1000bps.
    await runner._handle_ws_book(msg_yes)
    await runner._handle_ws_book(msg_no)

    fills = store.get_fills()
    # Esperamos que el arb haya emitido y se haya llenado.
    assert len(fills) >= 1


@pytest.mark.asyncio
async def test_ws_price_change_skipped_without_snapshot(tmp_path: Path):
    runner, store = _build_runner(tmp_path)
    # price_change sin book previo → no debe romper.
    msg = {"event_type": "price_change", "asset_id": "Y", "changes": []}
    await runner._handle_ws_price_change(msg)
    assert store.get_fills() == []


@pytest.mark.asyncio
async def test_ws_last_trade_price_updates_marks(tmp_path: Path):
    runner, store = _build_runner(tmp_path)
    msg = {
        "event_type": "last_trade_price",
        "asset_id": "Y",
        "price": "0.42",
        "size": "10",
        "side": "BUY",
    }
    await runner._handle_ws_last_trade_price(msg)
    assert runner._marks.get("Y") == pytest.approx(0.42)


@pytest.mark.asyncio
async def test_ws_book_unknown_token_ignored(tmp_path: Path):
    runner, store = _build_runner(tmp_path)
    msg = {
        "event_type": "book",
        "asset_id": "OTHER",
        "buys": [{"price": "0.39", "size": "100"}],
        "sells": [{"price": "0.40", "size": "100"}],
    }
    await runner._handle_ws_book(msg)
    # No debe romper ni hacer nada porque el token no esta en los mercados.
    assert store.get_fills() == []
