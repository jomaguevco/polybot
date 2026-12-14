"""Metricas: P&L, hit rate, sharpe, drawdown.

Las funciones son puras: reciben listas de fills/snapshots y retornan numeros.
"""
from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timezone
from statistics import mean, stdev

from polybot.models import Fill, MetricsSnapshot, Position, Side
from polybot.utils.time import start_of_utc_day, utcnow


def _to_utc(dt: datetime) -> datetime:
    """Normaliza a tz-aware UTC. Datetimes naive se asumen UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def realized_pnl_from_fills(
    fills: Iterable[Fill],
    *,
    since: datetime | None = None,
) -> float:
    """Aproximacion: en Polymarket el P&L realizado de un fill aislado no esta
    bien definido sin matchearlo contra una posicion. Esto suma costos firmados.

    Para un BUY de N shares a P: outflow = N*P (negativo).
    Para un SELL de N shares a P: inflow = N*P (positivo).
    Suma neta = realized_pnl si la posicion vuelve a 0 al final del periodo.
    """
    total = 0.0
    since_utc = _to_utc(since) if since is not None else None
    for f in fills:
        if since_utc is not None and _to_utc(f.timestamp) < since_utc:
            continue
        sign = 1.0 if f.side == Side.SELL else -1.0
        total += sign * f.price * f.size - f.fee
    return total


def daily_pnl(fills: Iterable[Fill], positions: Iterable[Position], marks: dict[str, float]) -> float:
    """Realizado hoy + cambio en no-realizado.

    `marks` mapea token_id -> precio actual.
    Aproximado: para "cambio en no-realizado vs ayer" se necesitaria snapshot;
    aqui usamos no-realizado actual como proxy (suficiente para kill switch).
    """
    today = start_of_utc_day()
    realized = realized_pnl_from_fills(fills, since=today)
    unrealized = sum(p.unrealized_pnl(marks.get(p.token_id, p.avg_price)) for p in positions)
    return realized + unrealized


def total_exposure_usd(positions: Iterable[Position], marks: dict[str, float]) -> float:
    return sum(p.notional_usd(marks.get(p.token_id, p.avg_price)) for p in positions)


def hit_rate(fills: Iterable[Fill]) -> float:
    """Aproximado: ratio de fills que fueron 'cerrados con ganancia'.

    Sin matching exacto BUY-SELL aqui solo retornamos N/A si pocos fills.
    """
    fl = list(fills)
    if len(fl) < 2:
        return 0.0
    # Heuristica: un SELL se cierra contra el promedio de BUYs previos del mismo token.
    by_token: dict[str, list[Fill]] = {}
    for f in fl:
        by_token.setdefault(f.token_id, []).append(f)
    wins = 0
    closed = 0
    for token_fills in by_token.values():
        token_fills.sort(key=lambda x: x.timestamp)
        buys: list[Fill] = []
        for f in token_fills:
            if f.side == Side.BUY:
                buys.append(f)
            else:
                if not buys:
                    continue
                avg_buy = sum(b.price * b.size for b in buys) / sum(b.size for b in buys)
                closed += 1
                if f.price > avg_buy:
                    wins += 1
                buys.clear()
    return wins / closed if closed else 0.0


def sharpe(returns: list[float], *, risk_free: float = 0.0) -> float:
    """Sharpe sobre una lista de retornos por trade. >= 2 trades necesarios."""
    if len(returns) < 2:
        return 0.0
    excess = [r - risk_free for r in returns]
    s = stdev(excess)
    if s == 0:
        return 0.0
    return mean(excess) / s


def max_drawdown(equity_curve: list[float]) -> float:
    """Maximo drawdown porcentual sobre la curva de equity."""
    if not equity_curve:
        return 0.0
    peak = equity_curve[0]
    max_dd = 0.0
    for v in equity_curve:
        peak = max(peak, v)
        dd = (peak - v) / peak if peak > 0 else 0.0
        max_dd = max(max_dd, dd)
    return max_dd


def snapshot(
    *,
    equity: float,
    positions: Iterable[Position],
    marks: dict[str, float],
    open_orders: int,
    fills_today: Iterable[Fill],
) -> MetricsSnapshot:
    pos_list = list(positions)
    fl = list(fills_today)
    realized = realized_pnl_from_fills(fl)
    unreal = sum(p.unrealized_pnl(marks.get(p.token_id, p.avg_price)) for p in pos_list)
    exposure = total_exposure_usd(pos_list, marks)
    return MetricsSnapshot(
        timestamp=utcnow(),
        equity=equity,
        exposure=exposure,
        daily_pnl=realized + unreal,
        open_orders=open_orders,
        open_positions=sum(1 for p in pos_list if p.size != 0),
        realized_pnl_today=realized,
        unrealized_pnl=unreal,
    )
