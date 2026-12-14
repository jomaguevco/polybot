"""Tests del LiveBroker con un SDK fake (no carga py-clob-client real)."""
from __future__ import annotations

from typing import Any

import pytest

from polybot.config import Mode, Settings
from polybot.execution.live import LiveBroker, LiveBrokerFatalError
from polybot.models import OrderStatus, OrderType, Side
from tests.fixtures.factories import make_signal


class FakeSDK:
    """Stub minimo que registra llamadas y retorna respuestas configurables."""

    def __init__(self, responses=None) -> None:
        self.responses = list(responses or [])
        self.calls: list[Any] = []
        self.cancelled: list[str] = []
        self.cancel_all_calls = 0

    def create_and_post_order(self, args, **kwargs):
        self.calls.append({"args": args, "kwargs": kwargs})
        if not self.responses:
            return {"success": False, "errorMsg": "no response configured"}
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    def cancel(self, order_id: str):
        self.cancelled.append(order_id)
        return {"success": True}

    def cancel_all(self):
        self.cancel_all_calls += 1
        return {"canceled": 7}

    def get_orders(self):
        return [{"id": "o1"}, {"id": "o2"}]


def _live_settings() -> Settings:
    return Settings(
        _env_file=None,
        mode=Mode.LIVE,
        private_key="0x" + "a" * 64,
    )


def test_live_broker_requires_live_mode():
    s = Settings(_env_file=None, mode=Mode.PAPER)
    with pytest.raises(RuntimeError, match="MODE=live"):
        LiveBroker(s, sdk_client=FakeSDK())


def test_place_order_success_with_full_fill():
    # size_usd=10 a price=0.5 → exactamente 20 shares.
    sdk = FakeSDK(
        responses=[
            {
                "success": True,
                "orderID": "0xord-1",
                "fills": [{"price": 0.5, "size": 20.0, "fee": 0.0}],
            }
        ]
    )
    broker = LiveBroker(_live_settings(), sdk_client=sdk)
    sig = make_signal(target_price=0.5, max_size_usd=10.0, edge_bps=500)
    order, fills = broker.place_order(sig, size_usd=10.0)
    assert order.status == OrderStatus.FILLED
    assert order.id == "0xord-1"
    assert len(fills) == 1
    assert fills[0].paper is False


def test_place_order_partial_fill():
    sdk = FakeSDK(
        responses=[
            {
                "success": True,
                "orderID": "0xord-2",
                "fills": [{"price": 0.45, "size": 5.0}],
            }
        ]
    )
    broker = LiveBroker(_live_settings(), sdk_client=sdk)
    sig = make_signal(target_price=0.45, max_size_usd=20.0)
    # Pedimos 20 USD: shares_target = 20/0.45 ~= 44.4. Fill 5 → PARTIAL.
    order, fills = broker.place_order(sig, size_usd=20.0)
    assert order.status == OrderStatus.PARTIAL
    assert order.filled_size == pytest.approx(5.0)


def test_place_order_rejected_returns_cancelled():
    sdk = FakeSDK(
        responses=[{"success": False, "errorMsg": "tick size mismatch"}]
    )
    broker = LiveBroker(_live_settings(), sdk_client=sdk)
    sig = make_signal()
    order, fills = broker.place_order(sig, size_usd=10.0)
    assert order.status == OrderStatus.CANCELLED
    assert fills == []


@pytest.mark.parametrize(
    "msg",
    [
        "Insufficient balance",
        "Unauthorized API key",
        "auth signature invalid",
        "not enough USDC allowance",
    ],
)
def test_place_order_fatal_errors_raise(msg):
    sdk = FakeSDK(responses=[{"success": False, "errorMsg": msg}])
    broker = LiveBroker(_live_settings(), sdk_client=sdk)
    sig = make_signal()
    with pytest.raises(LiveBrokerFatalError):
        broker.place_order(sig, size_usd=10.0)


def test_place_order_exception_with_fatal_text_raises():
    sdk = FakeSDK(responses=[RuntimeError("Insufficient funds in wallet")])
    broker = LiveBroker(_live_settings(), sdk_client=sdk)
    sig = make_signal()
    with pytest.raises(LiveBrokerFatalError):
        broker.place_order(sig, size_usd=10.0)


def test_place_order_non_fatal_exception_returns_cancelled():
    sdk = FakeSDK(responses=[RuntimeError("connection reset by peer")])
    broker = LiveBroker(_live_settings(), sdk_client=sdk)
    sig = make_signal()
    order, fills = broker.place_order(sig, size_usd=10.0)
    assert order.status == OrderStatus.CANCELLED


def test_cancel_order():
    sdk = FakeSDK()
    broker = LiveBroker(_live_settings(), sdk_client=sdk)
    assert broker.cancel_order("0xabc") is True
    assert sdk.cancelled == ["0xabc"]


def test_cancel_all_returns_count():
    sdk = FakeSDK()
    broker = LiveBroker(_live_settings(), sdk_client=sdk)
    n = broker.cancel_all()
    assert n == 7
    assert sdk.cancel_all_calls == 1


def test_get_open_orders():
    sdk = FakeSDK()
    broker = LiveBroker(_live_settings(), sdk_client=sdk)
    orders = broker.get_open_orders()
    assert len(orders) == 2


def test_invalid_size_raises():
    broker = LiveBroker(_live_settings(), sdk_client=FakeSDK())
    sig = make_signal()
    with pytest.raises(ValueError):
        broker.place_order(sig, size_usd=0)
