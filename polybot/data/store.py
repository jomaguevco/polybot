"""Persistencia: thin wrapper sobre SQLAlchemy. Dialectos: sqlite (default), postgres."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime

from sqlalchemy import create_engine, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from polybot.data.schema import (
    Base,
    FillRow,
    MetricsRow,
    OrderRow,
    PositionRow,
    SignalRow,
)
from polybot.models import (
    Fill,
    MetricsSnapshot,
    Order,
    OrderStatus,
    OrderType,
    Outcome,
    Position,
    Side,
    Signal,
)
from polybot.utils.time import utcnow


class Store:
    """Coordina la sesion + conversiones modelo<->row."""

    def __init__(self, database_url: str = "sqlite:///polybot.db") -> None:
        connect_args = {"check_same_thread": False} if database_url.startswith("sqlite") else {}
        self.engine: Engine = create_engine(database_url, future=True, connect_args=connect_args)
        self._SessionMaker = sessionmaker(self.engine, expire_on_commit=False, future=True)

    def init_schema(self) -> None:
        Base.metadata.create_all(self.engine)

    @contextmanager
    def session(self) -> Iterator[Session]:
        s = self._SessionMaker()
        try:
            yield s
            s.commit()
        except Exception:
            s.rollback()
            raise
        finally:
            s.close()

    # === Orders ===

    def upsert_order(self, order: Order, *, paper: bool = False) -> None:
        with self.session() as s:
            row = s.get(OrderRow, order.id)
            if row is None:
                row = OrderRow(id=order.id)
                s.add(row)
            row.client_order_id = order.client_order_id
            row.token_id = order.token_id
            row.side = order.side.value
            row.price = order.price
            row.size = order.size
            row.type = order.type.value
            row.status = order.status.value
            row.strategy = order.strategy
            row.paper = paper
            row.filled_size = order.filled_size
            row.avg_fill_price = order.avg_fill_price
            row.created_at = order.created_at
            row.updated_at = utcnow()

    def get_open_orders(self) -> list[Order]:
        with self.session() as s:
            stmt = select(OrderRow).where(
                OrderRow.status.in_([OrderStatus.OPEN.value, OrderStatus.PENDING.value, OrderStatus.PARTIAL.value])
            )
            return [_row_to_order(r) for r in s.execute(stmt).scalars()]

    # === Fills ===

    def insert_fill(self, fill: Fill) -> None:
        with self.session() as s:
            s.add(
                FillRow(
                    order_id=fill.order_id,
                    client_order_id=fill.client_order_id,
                    token_id=fill.token_id,
                    side=fill.side.value,
                    price=fill.price,
                    size=fill.size,
                    fee=fill.fee,
                    timestamp=fill.timestamp,
                    paper=fill.paper,
                )
            )

    def get_fills(self, *, since: datetime | None = None) -> list[Fill]:
        with self.session() as s:
            stmt = select(FillRow)
            if since is not None:
                stmt = stmt.where(FillRow.timestamp >= since)
            return [_row_to_fill(r) for r in s.execute(stmt).scalars()]

    # === Positions ===

    def upsert_position(self, pos: Position) -> None:
        with self.session() as s:
            row = s.get(PositionRow, pos.token_id)
            if row is None:
                row = PositionRow(token_id=pos.token_id)
                s.add(row)
            row.market_condition_id = pos.market_condition_id
            row.outcome = pos.outcome.value
            row.size = pos.size
            row.avg_price = pos.avg_price
            row.realized_pnl = pos.realized_pnl
            row.updated_at = utcnow()

    def get_positions(self) -> list[Position]:
        with self.session() as s:
            stmt = select(PositionRow)
            return [_row_to_position(r) for r in s.execute(stmt).scalars()]

    # === Signals (audit) ===

    def record_signal(
        self,
        signal: Signal,
        *,
        accepted: bool,
        rejection_reason: str | None = None,
    ) -> None:
        with self.session() as s:
            s.add(
                SignalRow(
                    strategy_name=signal.strategy_name,
                    token_id=signal.token_id,
                    market_condition_id=signal.market_condition_id,
                    side=signal.side.value,
                    target_price=signal.target_price,
                    max_size_usd=signal.max_size_usd,
                    edge_bps=signal.edge_bps,
                    reason=signal.reason,
                    accepted=accepted,
                    rejection_reason=rejection_reason,
                    timestamp=signal.timestamp,
                )
            )

    # === Metrics ===

    def insert_metrics(self, snap: MetricsSnapshot) -> None:
        with self.session() as s:
            s.add(
                MetricsRow(
                    timestamp=snap.timestamp,
                    equity=snap.equity,
                    exposure=snap.exposure,
                    daily_pnl=snap.daily_pnl,
                    open_orders=snap.open_orders,
                    open_positions=snap.open_positions,
                    realized_pnl_today=snap.realized_pnl_today,
                    unrealized_pnl=snap.unrealized_pnl,
                )
            )


def _row_to_order(r: OrderRow) -> Order:
    return Order(
        id=r.id,
        client_order_id=r.client_order_id,
        token_id=r.token_id,
        side=Side(r.side),
        price=r.price,
        size=r.size,
        type=OrderType(r.type),
        status=OrderStatus(r.status),
        strategy=r.strategy,
        created_at=r.created_at,
        updated_at=r.updated_at,
        filled_size=r.filled_size,
        avg_fill_price=r.avg_fill_price,
    )


def _row_to_fill(r: FillRow) -> Fill:
    return Fill(
        order_id=r.order_id,
        client_order_id=r.client_order_id,
        token_id=r.token_id,
        side=Side(r.side),
        price=r.price,
        size=r.size,
        fee=r.fee,
        timestamp=r.timestamp,
        paper=r.paper,
    )


def _row_to_position(r: PositionRow) -> Position:
    return Position(
        token_id=r.token_id,
        market_condition_id=r.market_condition_id,
        outcome=Outcome(r.outcome),
        size=r.size,
        avg_price=r.avg_price,
        realized_pnl=r.realized_pnl,
    )
