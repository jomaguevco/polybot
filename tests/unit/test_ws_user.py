from __future__ import annotations

import pytest

from polybot.clients.ws_user import (
    fill_dedup_key,
    parse_user_order_update,
    parse_user_trade,
    user_subscribe_message,
)
from polybot.models import OrderStatus, Side


def test_parse_user_trade_basic():
    msg = {
        "event_type": "trade",
        "asset_id": "0xtok",
        "price": "0.45",
        "size": "10",
        "side": "BUY",
        "order_id": "0xord",
        "timestamp": "1700000000000",
    }
    fill = parse_user_trade(msg)
    assert fill is not None
    assert fill.token_id == "0xtok"
    assert fill.price == 0.45
    assert fill.size == 10
    assert fill.side == Side.BUY
    assert fill.order_id == "0xord"
    assert fill.paper is False


def test_parse_user_trade_returns_none_on_other_events():
    assert parse_user_trade({"event_type": "order"}) is None
    assert parse_user_trade({"event_type": "trade", "asset_id": ""}) is None
    assert parse_user_trade({"event_type": "trade", "asset_id": "x", "price": "abc"}) is None


def test_parse_user_order_update_basic():
    msg = {
        "event_type": "order",
        "id": "0xord",
        "status": "MATCHED",
        "size_matched": "5",
        "original_size": "10",
        "price": "0.5",
        "side": "BUY",
    }
    upd = parse_user_order_update(msg)
    assert upd is not None
    assert upd["order_id"] == "0xord"
    assert upd["status"] == OrderStatus.PARTIAL
    assert upd["filled_size"] == 5.0


def test_parse_user_order_status_unknown_falls_back():
    upd = parse_user_order_update(
        {"event_type": "order", "id": "0x1", "status": "WEIRD_STATUS"}
    )
    assert upd is not None
    assert upd["status"] == OrderStatus.PENDING


def test_parse_user_order_returns_none_for_other_event():
    assert parse_user_order_update({"event_type": "trade"}) is None


def test_fill_dedup_key_is_stable():
    from polybot.models import Fill
    from polybot.utils.time import utcnow

    ts = utcnow()
    f = Fill(
        order_id="o",
        client_order_id="c",
        token_id="t",
        side=Side.BUY,
        price=0.5,
        size=10,
        timestamp=ts,
    )
    f2 = Fill(
        order_id="o",
        client_order_id="c",
        token_id="t",
        side=Side.BUY,
        price=0.5,
        size=10,
        timestamp=ts,
    )
    assert fill_dedup_key(f) == fill_dedup_key(f2)


def test_user_subscribe_message_includes_auth():
    msg = user_subscribe_message(
        api_key="k", secret="s", passphrase="p", markets=["c1", "c2"]
    )
    assert msg["type"] == "USER"
    assert msg["auth"]["apiKey"] == "k"
    assert msg["markets"] == ["c1", "c2"]
