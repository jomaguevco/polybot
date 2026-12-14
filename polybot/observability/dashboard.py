"""Composicion del dashboard con `rich`. Funciones puras para facilitar tests."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from rich.console import Group
from rich.panel import Panel
from rich.table import Table

from polybot.data.schema import FillRow, MetricsRow
from polybot.data.store import Store
from polybot.models import Position
from polybot.utils.time import start_of_utc_day, utcnow


@dataclass(frozen=True)
class DashboardState:
    snapshot: MetricsRow | None
    positions: list[Position]
    recent_fills: list[FillRow] = field(default_factory=list)
    n_open_orders: int = 0


def fetch_dashboard_state(store: Store, *, recent_fills_limit: int = 5) -> DashboardState:
    from sqlalchemy import select

    with store.session() as s:
        snap = (
            s.execute(select(MetricsRow).order_by(MetricsRow.timestamp.desc()).limit(1))
            .scalar_one_or_none()
        )
        # Refresca el snap fuera de la sesion para que el caller pueda usarlo.
        if snap is not None:
            s.expunge(snap)
        fills = list(
            s.execute(
                select(FillRow)
                .where(FillRow.timestamp >= start_of_utc_day().replace(tzinfo=None))
                .order_by(FillRow.timestamp.desc())
                .limit(recent_fills_limit)
            ).scalars()
        )
        for f in fills:
            s.expunge(f)
    positions = store.get_positions()
    open_orders = len(store.get_open_orders())
    return DashboardState(
        snapshot=snap,
        positions=[p for p in positions if p.size != 0],
        recent_fills=fills,
        n_open_orders=open_orders,
    )


def build_dashboard_panel(state: DashboardState, *, mode: str = "paper") -> Panel:
    title = f"polybot dashboard — mode={mode}  @ {utcnow().strftime('%Y-%m-%d %H:%M:%S UTC')}"

    summary = Table.grid(padding=(0, 2))
    summary.add_column(justify="right", style="bold")
    summary.add_column(justify="right")
    summary.add_column(justify="right", style="bold")
    summary.add_column(justify="right")
    if state.snapshot is None:
        summary.add_row("(sin snapshots todavia — corre `polybot paper` primero)", "", "", "")
    else:
        snap = state.snapshot
        summary.add_row(
            "equity",
            _money(snap.equity),
            "daily_pnl",
            _money_signed(snap.daily_pnl),
        )
        summary.add_row(
            "exposure",
            _money(snap.exposure),
            "unrealized",
            _money_signed(snap.unrealized_pnl),
        )
        summary.add_row(
            "open_orders",
            str(snap.open_orders),
            "realized_today",
            _money_signed(snap.realized_pnl_today),
        )
        summary.add_row(
            "open_positions",
            str(snap.open_positions),
            "snapshot_at",
            _ts(snap.timestamp),
        )

    pos_table = Table(title=f"Posiciones ({len(state.positions)})", expand=True)
    pos_table.add_column("token_id")
    pos_table.add_column("size", justify="right")
    pos_table.add_column("avg_price", justify="right")
    pos_table.add_column("realized", justify="right")
    if not state.positions:
        pos_table.add_row("—", "—", "—", "—")
    else:
        for p in state.positions:
            pos_table.add_row(
                p.token_id[:14] + "...",
                f"{p.size:.4f}",
                f"{p.avg_price:.3f}",
                _money_signed(p.realized_pnl),
            )

    fills_table = Table(
        title=f"Fills recientes hoy ({len(state.recent_fills)})", expand=True
    )
    fills_table.add_column("timestamp")
    fills_table.add_column("token_id")
    fills_table.add_column("side")
    fills_table.add_column("price", justify="right")
    fills_table.add_column("size", justify="right")
    if not state.recent_fills:
        fills_table.add_row("—", "—", "—", "—", "—")
    else:
        for f in state.recent_fills:
            fills_table.add_row(
                _ts(f.timestamp),
                f.token_id[:14] + "...",
                f.side,
                f"{f.price:.3f}",
                f"{f.size:.4f}",
            )

    body = Group(summary, pos_table, fills_table)
    return Panel(body, title=title, border_style="cyan")


def _money(v: float) -> str:
    return f"${v:,.2f}"


def _money_signed(v: float) -> str:
    sign = "+" if v >= 0 else "-"
    return f"{sign}${abs(v):,.2f}"


def _ts(dt: datetime | None) -> str:
    if dt is None:
        return "—"
    return dt.strftime("%H:%M:%S")
