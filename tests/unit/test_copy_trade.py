from __future__ import annotations

from datetime import timedelta

import pytest

from polybot.copy.monitor import (
    WalletMonitor,
    _activity_id,
    _activity_to_trade,
)
from polybot.models import OrderType, Side, Trade
from polybot.strategies.copy_trade import CopyTradeStrategy
from polybot.utils.time import utcnow
from tests.fixtures.factories import make_market


# === _activity_to_trade ===


def test_activity_to_trade_basic():
    act = {
        "type": "TRADE",
        "asset": "0xtok",
        "price": "0.42",
        "size": "10",
        "side": "buy",
        "timestamp": "2026-04-01T12:00:00Z",
        "user": "0xWallet",
    }
    t = _activity_to_trade(act)
    assert t is not None
    assert t.token_id == "0xtok"
    assert t.price == 0.42
    assert t.side == Side.BUY
    assert t.taker == "0xWallet"


def test_activity_to_trade_returns_none_invalid():
    assert _activity_to_trade({}) is None
    assert _activity_to_trade({"asset": "x", "price": 0, "size": 5}) is None
    assert _activity_to_trade({"asset": "x", "price": 0.5, "size": 0}) is None


def test_activity_id_falls_back_to_synth_when_no_hash():
    aid = _activity_id({"asset": "tok", "timestamp": "t", "size": 1, "price": 0.5})
    assert "tok" in aid
    aid2 = _activity_id({"transactionHash": "0xdeadbeef"})
    assert aid2 == "0xdeadbeef"


# === WalletMonitor ===


class _FakeApi:
    def __init__(self, response_by_wallet: dict[str, list[dict]] | Exception):
        self.responses = response_by_wallet
        self.calls: list[str] = []

    async def get_user_activity(self, wallet, *, type_="TRADE", limit=50):  # noqa: ARG002
        self.calls.append(wallet)
        if isinstance(self.responses, Exception):
            raise self.responses
        return list(self.responses.get(wallet, []))

    async def aclose(self):
        pass


@pytest.mark.asyncio
async def test_wallet_monitor_first_pass_seeds():
    now = utcnow()
    api = _FakeApi(
        {"w1": [{"id": "1", "asset": "tok", "price": "0.5", "size": "1", "side": "buy", "timestamp": now.isoformat(), "user": "w1"}]}
    )
    seen: list[tuple[str, Trade]] = []

    async def h(wallet, trade):
        seen.append((wallet, trade))

    mon = WalletMonitor(data_api=api, wallets=["w1"])
    mon.on_trade(h)
    items = await mon.poll_once()
    assert items == []
    assert seen == []


@pytest.mark.asyncio
async def test_wallet_monitor_dispatches_new_trades():
    now = utcnow()
    api = _FakeApi(
        {
            "w1": [
                {
                    "id": "1",
                    "asset": "tok",
                    "price": "0.5",
                    "size": "1",
                    "side": "buy",
                    "timestamp": now.isoformat(),
                    "user": "w1",
                }
            ]
        }
    )
    seen: list[tuple[str, Trade]] = []

    async def h(wallet, trade):
        seen.append((wallet, trade))

    mon = WalletMonitor(data_api=api, wallets=["w1"])
    mon.on_trade(h)
    await mon.poll_once()  # seeds
    api.responses["w1"].append(
        {
            "id": "2",
            "asset": "tok",
            "price": "0.55",
            "size": "2",
            "side": "buy",
            "timestamp": utcnow().isoformat(),
            "user": "w1",
        }
    )
    items = await mon.poll_once()
    assert len(items) == 1
    assert seen[0][0] == "w1"


@pytest.mark.asyncio
async def test_wallet_monitor_drops_old_trades():
    api = _FakeApi(
        {
            "w1": [
                {
                    "id": "1",
                    "asset": "tok",
                    "price": "0.5",
                    "size": "1",
                    "side": "buy",
                    "timestamp": utcnow().isoformat(),
                    "user": "w1",
                }
            ]
        }
    )
    mon = WalletMonitor(data_api=api, wallets=["w1"], max_age_seconds=10.0)
    await mon.poll_once()  # seeds
    api.responses["w1"].append(
        {
            "id": "2",
            "asset": "tok",
            "price": "0.5",
            "size": "1",
            "side": "buy",
            "timestamp": (utcnow() - timedelta(minutes=5)).isoformat(),
            "user": "w1",
        }
    )
    items = await mon.poll_once()
    assert items == []  # demasiado viejo


@pytest.mark.asyncio
async def test_wallet_monitor_handles_fetch_failure():
    api = _FakeApi(RuntimeError("boom"))
    mon = WalletMonitor(data_api=api, wallets=["w1"])
    items = await mon.poll_once()
    assert items == []


# === CopyTradeStrategy ===


def _make_trade(*, taker="0xWallet", side=Side.BUY, age_sec=1.0, size=10.0, price=0.4) -> Trade:
    return Trade(
        token_id="tok",
        side=side,
        price=price,
        size=size,
        timestamp=utcnow() - timedelta(seconds=age_sec),
        taker=taker,
    )


@pytest.mark.asyncio
async def test_copy_emits_signal_for_target_buy():
    strat = CopyTradeStrategy(
        target_wallets=["0xWallet"], scale_factor=0.1, max_size_usd=5.0
    )
    sigs = await strat.on_trade(make_market(), _make_trade(price=0.4, size=10))
    assert len(sigs) == 1
    s = sigs[0]
    assert s.side == Side.BUY
    # target_notional = 4, scale 0.1 = 0.4 USD
    assert s.max_size_usd == pytest.approx(0.4)
    assert s.order_type == OrderType.IOC


@pytest.mark.asyncio
async def test_copy_ignores_non_target():
    strat = CopyTradeStrategy(target_wallets=["0xWallet"], scale_factor=0.1)
    sigs = await strat.on_trade(make_market(), _make_trade(taker="0xRandom"))
    assert sigs == []


@pytest.mark.asyncio
async def test_copy_skips_sells_by_default():
    strat = CopyTradeStrategy(target_wallets=["0xWallet"])
    sigs = await strat.on_trade(make_market(), _make_trade(side=Side.SELL))
    assert sigs == []


@pytest.mark.asyncio
async def test_copy_includes_sells_when_enabled():
    strat = CopyTradeStrategy(target_wallets=["0xWallet"], copy_sells=True)
    sigs = await strat.on_trade(make_market(), _make_trade(side=Side.SELL))
    assert len(sigs) == 1
    assert sigs[0].side == Side.SELL


@pytest.mark.asyncio
async def test_copy_drops_old_trades():
    strat = CopyTradeStrategy(target_wallets=["0xWallet"], max_latency_sec=10.0)
    sigs = await strat.on_trade(make_market(), _make_trade(age_sec=300))
    assert sigs == []


@pytest.mark.asyncio
async def test_copy_caps_at_max_size_usd():
    # target_notional = 100 * 0.5 = 50, scale 1.0 → 50, pero cap 5
    strat = CopyTradeStrategy(target_wallets=["0xWallet"], scale_factor=1.0, max_size_usd=5.0)
    sigs = await strat.on_trade(make_market(), _make_trade(price=0.5, size=100))
    assert sigs[0].max_size_usd == pytest.approx(5.0)


def test_copy_metadata_keys():
    strat = CopyTradeStrategy(target_wallets=["a", "b"])
    meta = strat.metadata()
    assert meta["target_wallets_count"] == 2
    assert "edge_hypothesis" in meta
