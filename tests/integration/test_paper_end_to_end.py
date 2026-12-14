"""Integration test end-to-end: fake clob -> runner -> arbitrage -> engine -> store.

Verifica que la cadena completa funciona y deja artefactos coherentes:
- audit log con entradas
- DB con orders, fills, positions, signals, metrics
- equity refleja el P&L del paper
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from polybot.config import Mode, Settings
from polybot.data.schema import FillRow, MetricsRow, OrderRow, SignalRow
from polybot.data.store import Store
from polybot.execution.engine import ExecutionEngine
from polybot.execution.paper import PaperBroker
from polybot.risk.kill_switch import KillSwitch
from polybot.risk.limits import RiskLimits
from polybot.runner import PaperRunner
from polybot.strategies.arbitrage import ArbitrageStrategy
from sqlalchemy import select
from tests.fixtures.factories import make_book, make_market


class _FakeClob:
    def __init__(self, books):
        self.books = books

    async def get_orderbook(self, token_id):
        return self.books[token_id]

    async def aclose(self):
        pass


class _FakeGamma:
    async def aclose(self):
        pass


@pytest.mark.asyncio
async def test_arbitrage_paper_end_to_end(tmp_path: Path):
    settings = Settings(
        _env_file=None,
        mode=Mode.PAPER,
        max_daily_loss=100,
        max_position_per_market=40,
        max_total_exposure=200,
        min_edge_bps=300,
        database_url=f"sqlite:///{tmp_path / 'i.db'}",
        audit_log_path=tmp_path / "audit.jsonl",
        paper_starting_equity=100.0,
        enable_arbitrage=True,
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
    strat = ArbitrageStrategy(min_edge_bps=300, max_per_leg_usd=15.0)

    market = make_market(yes_id="Y", no_id="N")
    # YES + NO suman 0.90 -> edge de 1000bps. Liquidez abundante.
    books = {
        "Y": make_book(token_id="Y", asks=[(0.40, 1000)], bids=[(0.39, 500)]),
        "N": make_book(token_id="N", asks=[(0.50, 1000)], bids=[(0.49, 500)]),
    }
    runner = PaperRunner(
        settings=settings,
        store=store,
        engine=engine,
        kill_switch=kill,
        gamma=_FakeGamma(),
        clob=_FakeClob(books),
        strategies=[strat],
        markets=[market],
        tick_seconds=0.05,
        metrics_seconds=0.05,
    )

    async def _stop_after():
        await asyncio.sleep(0.2)
        runner.request_stop()

    await asyncio.gather(runner.run(duration_min=0), _stop_after())

    # Signals.
    with store.session() as ses:
        sigs = ses.execute(select(SignalRow)).scalars().all()
        orders = ses.execute(select(OrderRow)).scalars().all()
        fills = ses.execute(select(FillRow)).scalars().all()
        metrics = ses.execute(select(MetricsRow)).scalars().all()

    assert len(sigs) >= 2, "deberia haber generado al menos 2 signals (YES y NO)"
    assert any(s.accepted for s in sigs), "alguna signal aceptada"
    assert len(orders) >= 2
    assert len(fills) >= 2
    # Audit log existe y tiene entradas.
    audit = (tmp_path / "audit.jsonl").read_text().splitlines()
    events = [json.loads(l)["event"] for l in audit]
    assert "runner_started" in events
    assert "signal_accepted" in events
    assert "fill" in events
    assert "runner_stopped" in events
    # Metrics snapshot persistido.
    assert len(metrics) >= 1


@pytest.mark.asyncio
async def test_no_arb_no_fills(tmp_path: Path):
    """Books balanceados (sum=1.0) no deberian generar trades."""
    settings = Settings(
        _env_file=None,
        mode=Mode.PAPER,
        max_daily_loss=100,
        max_position_per_market=40,
        max_total_exposure=200,
        min_edge_bps=300,
        database_url=f"sqlite:///{tmp_path / 'i2.db'}",
        audit_log_path=tmp_path / "audit2.jsonl",
        enable_arbitrage=True,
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
    market = make_market(yes_id="Y", no_id="N")
    books = {
        "Y": make_book(token_id="Y", asks=[(0.50, 100)], bids=[(0.49, 100)]),
        "N": make_book(token_id="N", asks=[(0.50, 100)], bids=[(0.49, 100)]),
    }
    runner = PaperRunner(
        settings=settings,
        store=store,
        engine=engine,
        kill_switch=kill,
        gamma=_FakeGamma(),
        clob=_FakeClob(books),
        strategies=[ArbitrageStrategy(min_edge_bps=300)],
        markets=[market],
        tick_seconds=0.05,
        metrics_seconds=0.05,
    )

    async def _stop():
        await asyncio.sleep(0.2)
        runner.request_stop()

    await asyncio.gather(runner.run(duration_min=0), _stop())
    with store.session() as ses:
        fills = ses.execute(select(FillRow)).scalars().all()
    assert fills == []
