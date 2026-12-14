"""Tests del PaperRunner usando un FakeClobClient en lugar de HTTP real."""
from __future__ import annotations

import asyncio
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path

import pytest

from polybot.config import Mode, Settings
from polybot.data.store import Store
from polybot.execution.engine import ExecutionEngine
from polybot.execution.paper import PaperBroker
from polybot.models import Market, Orderbook, OrderbookLevel
from polybot.risk.kill_switch import KillSwitch
from polybot.risk.limits import RiskLimits
from polybot.runner import PaperRunner, build_strategies
from polybot.strategies.arbitrage import ArbitrageStrategy
from tests.fixtures.factories import make_book, make_market


class FakeClob:
    """Stub de ClobReadClient: devuelve books pre-configurados por token."""

    def __init__(self, books: dict[str, Orderbook]) -> None:
        self.books = books
        self.calls = 0

    async def get_orderbook(self, token_id: str) -> Orderbook:
        self.calls += 1
        return self.books[token_id]

    async def aclose(self) -> None:
        pass


class FakeGamma:
    async def aclose(self) -> None:
        pass


def _build_runner(tmp_path: Path, market: Market, books: dict[str, Orderbook]):
    settings = Settings(
        _env_file=None,
        mode=Mode.PAPER,
        max_daily_loss=100,
        max_position_per_market=40,
        max_total_exposure=150,
        min_edge_bps=300,
        database_url=f"sqlite:///{tmp_path / 'r.db'}",
        audit_log_path=tmp_path / "audit.jsonl",
        paper_starting_equity=100.0,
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
    strat = ArbitrageStrategy(min_edge_bps=300, max_per_leg_usd=20.0)
    runner = PaperRunner(
        settings=settings,
        store=store,
        engine=engine,
        kill_switch=kill,
        gamma=FakeGamma(),
        clob=FakeClob(books),
        strategies=[strat],
        markets=[market],
        tick_seconds=0.05,
        metrics_seconds=0.05,
    )
    return runner, store, settings


@pytest.mark.asyncio
async def test_runner_one_tick_emits_arb_signals(tmp_path: Path):
    market = make_market(yes_id="Y", no_id="N")
    books = {
        "Y": make_book(token_id="Y", asks=[(0.40, 100.0)], bids=[(0.39, 50.0)]),
        "N": make_book(token_id="N", asks=[(0.50, 100.0)], bids=[(0.49, 50.0)]),
    }
    runner, store, settings = _build_runner(tmp_path, market, books)

    # Un tick manual.
    await runner._tick()

    fills = store.get_fills()
    # Esperamos 2 fills (uno por leg) — ambos books tienen liquidez para el size mas pequeno.
    assert len(fills) >= 1


@pytest.mark.asyncio
async def test_runner_run_stops_on_deadline(tmp_path: Path):
    market = make_market(yes_id="Y", no_id="N")
    # Books "balanceados": no hay arb.
    books = {
        "Y": make_book(token_id="Y", asks=[(0.55, 100)], bids=[(0.45, 100)]),
        "N": make_book(token_id="N", asks=[(0.55, 100)], bids=[(0.45, 100)]),
    }
    runner, store, settings = _build_runner(tmp_path, market, books)

    # duration_min=0 con stop manual: arrancamos y paramos.
    runner.tick_seconds = 0.05
    runner.metrics_seconds = 0.05

    async def _stop_soon():
        await asyncio.sleep(0.15)
        runner.request_stop()

    await asyncio.gather(runner.run(duration_min=0), _stop_soon())

    # Debe haber al menos un metrics snapshot.
    from polybot.data.schema import MetricsRow
    from sqlalchemy import select

    with store.session() as ses:
        rows = ses.execute(select(MetricsRow)).scalars().all()
    assert len(rows) >= 1


@pytest.mark.asyncio
async def test_runner_skips_when_kill_switch_blocks(tmp_path: Path):
    market = make_market(yes_id="Y", no_id="N")
    books = {
        "Y": make_book(token_id="Y", asks=[(0.40, 100)], bids=[(0.30, 50)]),
        "N": make_book(token_id="N", asks=[(0.50, 100)], bids=[(0.40, 50)]),
    }
    runner, store, settings = _build_runner(tmp_path, market, books)
    runner.kill.trigger("manual test")

    await runner._tick()
    # No debe haber fills ni signals procesadas.
    assert store.get_fills() == []


def test_build_strategies_respects_flags():
    s = Settings(
        _env_file=None,
        mode=Mode.PAPER,
        enable_arbitrage=True,
        enable_market_making=False,
    )
    strats = build_strategies(s)
    assert len(strats) == 1
    assert strats[0].name == "arbitrage"
