from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from polybot.data.store import Store
from polybot.models import (
    Fill,
    Order,
    OrderStatus,
    OrderType,
    Outcome,
    Position,
    Side,
)
from tests.fixtures.factories import make_signal


@pytest.fixture
def store(tmp_path: Path) -> Store:
    s = Store(f"sqlite:///{tmp_path / 'test.db'}")
    s.init_schema()
    return s


def test_upsert_and_fetch_order(store):
    o = Order(
        id="oid-1",
        client_order_id="coid-1",
        token_id="tok",
        side=Side.BUY,
        price=0.5,
        size=100,
        type=OrderType.GTC,
        status=OrderStatus.OPEN,
    )
    store.upsert_order(o, paper=True)
    opens = store.get_open_orders()
    assert len(opens) == 1
    assert opens[0].id == "oid-1"


def test_insert_and_query_fills(store):
    fill = Fill(
        order_id="oid",
        client_order_id="coid",
        token_id="tok",
        side=Side.BUY,
        price=0.5,
        size=10,
        timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
        paper=True,
    )
    store.insert_fill(fill)
    fills = store.get_fills()
    assert len(fills) == 1
    assert fills[0].paper is True


def test_record_signal_accepted_and_rejected(store):
    sig = make_signal()
    store.record_signal(sig, accepted=True)
    store.record_signal(sig, accepted=False, rejection_reason="low_edge")
    # No hay getter publico — simplemente verificamos que no exploto.


def test_position_round_trip(store):
    pos = Position(
        token_id="tok",
        market_condition_id="cid",
        outcome=Outcome.YES,
        size=10,
        avg_price=0.5,
        realized_pnl=1.0,
    )
    store.upsert_position(pos)
    fetched = store.get_positions()
    assert len(fetched) == 1
    assert fetched[0].size == 10
    assert fetched[0].realized_pnl == 1.0
