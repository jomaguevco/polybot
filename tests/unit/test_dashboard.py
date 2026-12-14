from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from rich.console import Console

from polybot.data.store import Store
from polybot.models import (
    Fill,
    MetricsSnapshot,
    Outcome,
    Position,
    Side,
)
from polybot.observability.dashboard import (
    DashboardState,
    build_dashboard_panel,
    fetch_dashboard_state,
)


@pytest.fixture
def store_with_data(tmp_path: Path) -> Store:
    s = Store(f"sqlite:///{tmp_path / 'dash.db'}")
    s.init_schema()
    s.upsert_position(
        Position(
            token_id="tok-1234567890",
            market_condition_id="cid",
            outcome=Outcome.YES,
            size=10,
            avg_price=0.5,
            realized_pnl=2.5,
        )
    )
    s.insert_fill(
        Fill(
            order_id="o1",
            client_order_id="c1",
            token_id="tok-1234567890",
            side=Side.BUY,
            price=0.45,
            size=10,
            timestamp=datetime.now(tz=timezone.utc) - timedelta(minutes=5),
            paper=True,
        )
    )
    s.insert_metrics(
        MetricsSnapshot(
            timestamp=datetime.now(tz=timezone.utc),
            equity=125.0,
            exposure=5.0,
            daily_pnl=25.0,
            open_orders=2,
            open_positions=1,
            realized_pnl_today=2.5,
            unrealized_pnl=22.5,
        )
    )
    return s


def test_fetch_dashboard_state_basic(store_with_data):
    state = fetch_dashboard_state(store_with_data)
    assert state.snapshot is not None
    assert state.snapshot.equity == 125.0
    assert len(state.positions) == 1
    assert len(state.recent_fills) == 1


def test_build_panel_with_data(store_with_data):
    state = fetch_dashboard_state(store_with_data)
    panel = build_dashboard_panel(state, mode="paper")
    # Renderizamos a string para verificar contenido visible.
    console = Console(record=True, width=120)
    console.print(panel)
    out = console.export_text()
    assert "polybot dashboard" in out
    assert "$125.00" in out
    assert "Posiciones" in out
    assert "tok-1234567890" in out


def test_build_panel_without_snapshot(tmp_path: Path):
    s = Store(f"sqlite:///{tmp_path / 'empty.db'}")
    s.init_schema()
    state = fetch_dashboard_state(s)
    panel = build_dashboard_panel(state, mode="paper")
    console = Console(record=True, width=120)
    console.print(panel)
    out = console.export_text()
    assert "sin snapshots" in out


def test_build_panel_empty_positions_shows_dash(tmp_path: Path):
    s = Store(f"sqlite:///{tmp_path / 'p.db'}")
    s.init_schema()
    s.insert_metrics(
        MetricsSnapshot(
            timestamp=datetime.now(tz=timezone.utc),
            equity=100.0,
            exposure=0.0,
            daily_pnl=0.0,
            open_orders=0,
            open_positions=0,
        )
    )
    state = fetch_dashboard_state(s)
    panel = build_dashboard_panel(state, mode="paper")
    console = Console(record=True, width=120)
    console.print(panel)
    out = console.export_text()
    assert "$100.00" in out
