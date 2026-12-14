"""Web UI minimal con FastAPI: endpoints REST de monitoreo solo lectura.

Uso: `polybot serve --port 8000`. No expone endpoints de mutacion (no se
puede colocar/cancelar ordenes desde aqui — solo lectura del estado).
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from polybot.config import Settings, get_settings
from polybot.data.schema import FillRow, MetricsRow, OrderRow, SignalRow
from polybot.data.store import Store


def _row_dict(r: Any, fields: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for f in fields:
        v = getattr(r, f, None)
        if isinstance(v, datetime):
            v = v.isoformat()
        out[f] = v
    return out


def create_app(settings: Settings | None = None, store: Store | None = None):
    """Crea la FastAPI app. fastapi se importa de forma diferida."""
    try:
        from fastapi import FastAPI, HTTPException, Query
    except ImportError as e:
        raise RuntimeError(
            "fastapi no esta instalado. Instala con: pip install fastapi uvicorn"
        ) from e

    s = settings or get_settings()
    if store is None:
        store = Store(s.database_url)
        store.init_schema()

    app = FastAPI(title="polybot", version="0.1.0", description="Read-only monitor")
    app.state.settings = s
    app.state.store = store

    @app.get("/")
    def root() -> dict[str, Any]:
        return {
            "name": "polybot",
            "mode": s.mode.value,
            "limits": {
                "max_daily_loss": s.max_daily_loss,
                "max_position_per_market": s.max_position_per_market,
                "max_total_exposure": s.max_total_exposure,
                "min_edge_bps": s.min_edge_bps,
            },
            "strategies_enabled": {
                "arbitrage": s.enable_arbitrage,
                "market_making": s.enable_market_making,
                "news": s.enable_news,
                "sports_model": s.enable_sports_model,
                "copy_trade": s.enable_copy_trade,
            },
        }

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "ts": datetime.now(tz=timezone.utc).isoformat()}

    @app.get("/metrics")
    def latest_metrics() -> dict[str, Any]:
        from sqlalchemy import select

        with store.session() as ses:
            row = ses.execute(
                select(MetricsRow).order_by(MetricsRow.timestamp.desc()).limit(1)
            ).scalar_one_or_none()
            if row is None:
                raise HTTPException(status_code=404, detail="no metrics yet")
            return _row_dict(
                row,
                [
                    "timestamp",
                    "equity",
                    "exposure",
                    "daily_pnl",
                    "open_orders",
                    "open_positions",
                    "realized_pnl_today",
                    "unrealized_pnl",
                ],
            )

    @app.get("/metrics/history")
    def metrics_history(limit: int = Query(100, ge=1, le=1000)) -> list[dict[str, Any]]:
        from sqlalchemy import select

        with store.session() as ses:
            rows = list(
                ses.execute(
                    select(MetricsRow).order_by(MetricsRow.timestamp.desc()).limit(limit)
                ).scalars()
            )
            return [
                _row_dict(
                    r,
                    [
                        "timestamp",
                        "equity",
                        "exposure",
                        "daily_pnl",
                        "open_orders",
                        "open_positions",
                    ],
                )
                for r in rows
            ]

    @app.get("/positions")
    def positions() -> list[dict[str, Any]]:
        return [
            {
                "token_id": p.token_id,
                "market_condition_id": p.market_condition_id,
                "outcome": p.outcome.value,
                "size": p.size,
                "avg_price": p.avg_price,
                "realized_pnl": p.realized_pnl,
            }
            for p in store.get_positions()
            if p.size != 0
        ]

    @app.get("/orders")
    def orders(
        status: str | None = Query(None, description="open | all"),
        limit: int = Query(100, ge=1, le=1000),
    ) -> list[dict[str, Any]]:
        from sqlalchemy import select

        with store.session() as ses:
            stmt = select(OrderRow).order_by(OrderRow.created_at.desc()).limit(limit)
            if status == "open":
                stmt = stmt.where(OrderRow.status.in_(("OPEN", "PENDING", "PARTIAL")))
            rows = list(ses.execute(stmt).scalars())
            return [
                _row_dict(
                    r,
                    [
                        "id",
                        "token_id",
                        "side",
                        "price",
                        "size",
                        "type",
                        "status",
                        "strategy",
                        "filled_size",
                        "avg_fill_price",
                        "created_at",
                        "updated_at",
                        "paper",
                    ],
                )
                for r in rows
            ]

    @app.get("/fills")
    def fills(
        since: str | None = Query(None, description="ISO datetime"),
        limit: int = Query(200, ge=1, le=2000),
    ) -> list[dict[str, Any]]:
        from sqlalchemy import select

        with store.session() as ses:
            stmt = select(FillRow).order_by(FillRow.timestamp.desc()).limit(limit)
            if since:
                try:
                    dt = datetime.fromisoformat(since.replace("Z", "+00:00"))
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    stmt = stmt.where(FillRow.timestamp >= dt.replace(tzinfo=None))
                except ValueError:
                    raise HTTPException(status_code=400, detail="since invalido")
            rows = list(ses.execute(stmt).scalars())
            return [
                _row_dict(
                    r,
                    [
                        "order_id",
                        "token_id",
                        "side",
                        "price",
                        "size",
                        "fee",
                        "timestamp",
                        "paper",
                    ],
                )
                for r in rows
            ]

    @app.get("/signals")
    def signals(limit: int = Query(100, ge=1, le=1000)) -> list[dict[str, Any]]:
        from sqlalchemy import select

        with store.session() as ses:
            rows = list(
                ses.execute(
                    select(SignalRow).order_by(SignalRow.timestamp.desc()).limit(limit)
                ).scalars()
            )
            return [
                _row_dict(
                    r,
                    [
                        "strategy_name",
                        "token_id",
                        "side",
                        "target_price",
                        "max_size_usd",
                        "edge_bps",
                        "reason",
                        "accepted",
                        "rejection_reason",
                        "timestamp",
                    ],
                )
                for r in rows
            ]

    return app
