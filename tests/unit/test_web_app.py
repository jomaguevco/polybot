from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from polybot.config import Mode, Settings
from polybot.data.store import Store
from polybot.models import (
    Fill,
    MetricsSnapshot,
    Order,
    OrderStatus,
    OrderType,
    Outcome,
    Position,
    Side,
)


@pytest.fixture
def app_with_data(tmp_path: Path):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from polybot.web.app import create_app

    settings = Settings(
        _env_file=None,
        mode=Mode.PAPER,
        database_url=f"sqlite:///{tmp_path / 'web.db'}",
    )
    store = Store(settings.database_url)
    store.init_schema()
    # Seed data.
    now = datetime.now(tz=timezone.utc)
    store.upsert_position(
        Position(
            token_id="tok1",
            market_condition_id="cid",
            outcome=Outcome.YES,
            size=10,
            avg_price=0.5,
            realized_pnl=2.5,
        )
    )
    store.upsert_order(
        Order(
            id="o1",
            client_order_id="c1",
            token_id="tok1",
            side=Side.BUY,
            price=0.5,
            size=10,
            type=OrderType.GTC,
            status=OrderStatus.OPEN,
        ),
        paper=True,
    )
    store.insert_fill(
        Fill(
            order_id="o1",
            client_order_id="c1",
            token_id="tok1",
            side=Side.BUY,
            price=0.5,
            size=10,
            timestamp=now,
            paper=True,
        )
    )
    store.insert_metrics(
        MetricsSnapshot(
            timestamp=now,
            equity=110.0,
            exposure=5.0,
            daily_pnl=10.0,
            open_orders=1,
            open_positions=1,
            realized_pnl_today=2.5,
            unrealized_pnl=7.5,
        )
    )
    app = create_app(settings, store=store)
    return TestClient(app)


def test_root_returns_status(app_with_data):
    r = app_with_data.get("/")
    assert r.status_code == 200
    body = r.json()
    assert body["mode"] == "paper"
    assert "limits" in body
    assert "strategies_enabled" in body


def test_health(app_with_data):
    r = app_with_data.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


def test_metrics(app_with_data):
    r = app_with_data.get("/metrics")
    assert r.status_code == 200
    assert r.json()["equity"] == 110.0


def test_metrics_history(app_with_data):
    r = app_with_data.get("/metrics/history?limit=10")
    assert r.status_code == 200
    rows = r.json()
    assert len(rows) >= 1


def test_positions(app_with_data):
    r = app_with_data.get("/positions")
    assert r.status_code == 200
    pos = r.json()
    assert len(pos) == 1
    assert pos[0]["size"] == 10


def test_orders_open(app_with_data):
    r = app_with_data.get("/orders?status=open")
    assert r.status_code == 200
    orders = r.json()
    assert len(orders) == 1


def test_fills(app_with_data):
    r = app_with_data.get("/fills?limit=10")
    assert r.status_code == 200
    fills = r.json()
    assert len(fills) >= 1


def test_fills_invalid_since(app_with_data):
    r = app_with_data.get("/fills?since=not-a-date")
    assert r.status_code == 400


def test_metrics_404_when_no_data(tmp_path: Path):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from polybot.web.app import create_app

    settings = Settings(
        _env_file=None,
        mode=Mode.PAPER,
        database_url=f"sqlite:///{tmp_path / 'empty.db'}",
    )
    app = create_app(settings)
    client = TestClient(app)
    r = client.get("/metrics")
    assert r.status_code == 404
