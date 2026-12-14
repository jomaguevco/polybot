"""Integration: NewsCollector y WalletMonitor enchufados al PaperRunner."""
from __future__ import annotations

from pathlib import Path

import pytest

from polybot.config import Mode, Settings
from polybot.copy.monitor import WalletMonitor
from polybot.data.store import Store
from polybot.execution.engine import ExecutionEngine
from polybot.execution.paper import PaperBroker
from polybot.models import NewsItem, Side, Trade
from polybot.news.classifier import NewsClassification
from polybot.risk.kill_switch import KillSwitch
from polybot.risk.limits import RiskLimits
from polybot.runner import PaperRunner
from polybot.strategies.copy_trade import CopyTradeStrategy
from polybot.strategies.news_driven import NewsDrivenStrategy
from polybot.utils.time import utcnow
from tests.fixtures.factories import make_market


class _NoopGamma:
    async def aclose(self):
        pass


class _NoopClob:
    async def get_orderbook(self, token_id):
        from polybot.models import Orderbook, OrderbookLevel

        # Book muy barato del lado ask para que cualquier BUY de la estrategia
        # se llene en el simulator.
        return Orderbook(
            token_id=token_id,
            timestamp=utcnow(),
            bids=(OrderbookLevel(price=0.29, size=100),),
            asks=(OrderbookLevel(price=0.30, size=1000),),
        )

    async def aclose(self):
        pass


class _FakeClassifier:
    def __init__(self, results):
        self.results = results

    async def classify(self, news, markets):  # noqa: ARG002
        return self.results


class _FakeApi:
    def __init__(self, response):
        self._resp = response
        self.calls = 0

    async def get_user_activity(self, wallet, *, type_="TRADE", limit=50):  # noqa: ARG002
        self.calls += 1
        return list(self._resp.get(wallet, []))

    async def aclose(self):
        pass


def _build(tmp_path: Path, market, *, news_strategy=None, wallet_monitor=None, strategies=None):
    settings = Settings(
        _env_file=None,
        mode=Mode.PAPER,
        max_daily_loss=1000,
        max_position_per_market=40,
        max_total_exposure=200,
        min_edge_bps=300,
        database_url=f"sqlite:///{tmp_path / 'i.db'}",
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
    return PaperRunner(
        settings=settings,
        store=store,
        engine=engine,
        kill_switch=kill,
        gamma=_NoopGamma(),
        clob=_NoopClob(),
        strategies=strategies or [],
        markets=[market],
        tick_seconds=10.0,
        news_strategy=news_strategy,
        wallet_monitor=wallet_monitor,
    ), store


@pytest.mark.asyncio
async def test_news_handler_persists_signal_and_fill(tmp_path: Path):
    market = make_market(cid="0xA", yes_id="Y", no_id="N")
    news_strat = NewsDrivenStrategy(
        classifier=_FakeClassifier(
            [NewsClassification(condition_id="0xA", direction=type(market.yes_token().outcome).YES, confidence=0.9, reason="x")]
        ),
        max_size_usd=5.0,
    )
    runner, store = _build(tmp_path, market, news_strategy=news_strat)
    # Pre-poblamos un mark price para evitar que el priced-in detector falle.
    runner._marks["Y"] = 0.4

    item = NewsItem(
        source="test", title="t", url="u", body="", published_at=utcnow()
    )
    await runner._handle_news_item(item)

    fills = store.get_fills()
    assert len(fills) >= 1


@pytest.mark.asyncio
async def test_external_trade_handler_dispatches_copy(tmp_path: Path):
    market = make_market(cid="0xA", yes_id="Y", no_id="N")
    copy_strat = CopyTradeStrategy(
        target_wallets=["0xWallet"], scale_factor=1.0, max_size_usd=2.0
    )
    runner, store = _build(tmp_path, market, strategies=[copy_strat])

    trade = Trade(
        token_id="Y",
        side=Side.BUY,
        price=0.4,
        size=10,
        timestamp=utcnow(),
        taker="0xWallet",
    )
    await runner._handle_external_trade("0xWallet", trade)

    fills = store.get_fills()
    assert len(fills) >= 1


@pytest.mark.asyncio
async def test_external_trade_unknown_token_ignored(tmp_path: Path):
    market = make_market(cid="0xA", yes_id="Y", no_id="N")
    copy_strat = CopyTradeStrategy(target_wallets=["0xW"], scale_factor=1.0)
    runner, store = _build(tmp_path, market, strategies=[copy_strat])
    trade = Trade(
        token_id="OTHER",
        side=Side.BUY,
        price=0.5,
        size=10,
        timestamp=utcnow(),
        taker="0xW",
    )
    await runner._handle_external_trade("0xW", trade)
    assert store.get_fills() == []


@pytest.mark.asyncio
async def test_kill_switch_blocks_news_and_copy(tmp_path: Path):
    market = make_market(cid="0xA", yes_id="Y", no_id="N")
    news_strat = NewsDrivenStrategy(
        classifier=_FakeClassifier(
            [NewsClassification(condition_id="0xA", direction=type(market.yes_token().outcome).YES, confidence=0.99, reason="x")]
        ),
    )
    copy_strat = CopyTradeStrategy(target_wallets=["0xW"], scale_factor=1.0)
    runner, store = _build(
        tmp_path, market, news_strategy=news_strat, strategies=[copy_strat]
    )
    runner.kill.trigger("test")

    await runner._handle_news_item(
        NewsItem(source="t", title="t", url="u", body="", published_at=utcnow())
    )
    await runner._handle_external_trade(
        "0xW",
        Trade(
            token_id="Y",
            side=Side.BUY,
            price=0.4,
            size=10,
            timestamp=utcnow(),
            taker="0xW",
        ),
    )
    assert store.get_fills() == []
