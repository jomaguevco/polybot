"""Metricas adicionales para BacktestReport."""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from datetime import datetime, timedelta

from polybot.models import Fill, Side


def calmar_ratio(equity_curve: list[tuple[datetime, float]], max_dd: float) -> float | None:
    """CAGR / max_drawdown. Util para comparar estrategias risk-adjusted.

    Si max_dd == 0 o no hay datos suficientes, retorna None.
    """
    if len(equity_curve) < 2 or max_dd <= 0:
        return None
    start_t, start_v = equity_curve[0]
    end_t, end_v = equity_curve[-1]
    if start_v <= 0:
        return None
    days = max(1.0, (end_t - start_t).total_seconds() / 86400.0)
    years = days / 365.25
    if years <= 0:
        return None
    cagr = (end_v / start_v) ** (1.0 / years) - 1.0
    return cagr / max_dd


def win_loss_breakdown(fills: Iterable[Fill]) -> dict[str, float]:
    """Para cada token, paira BUYs (FIFO) con SELLs subsecuentes y reporta:
    n_wins, n_losses, avg_win_usd, avg_loss_usd, profit_factor.
    """
    by_token: dict[str, list[Fill]] = defaultdict(list)
    for f in fills:
        by_token[f.token_id].append(f)

    wins: list[float] = []
    losses: list[float] = []
    for token_fills in by_token.values():
        token_fills.sort(key=lambda x: x.timestamp)
        # Cola FIFO de "lots" abiertos: (size_remaining, price).
        lots: list[list[float]] = []
        for f in token_fills:
            if f.side == Side.BUY:
                lots.append([f.size, f.price])
            else:
                # SELL: cierra contra los lots mas viejos.
                remaining = f.size
                while remaining > 0 and lots:
                    lot_size, lot_price = lots[0]
                    take = min(lot_size, remaining)
                    pnl = (f.price - lot_price) * take
                    if pnl >= 0:
                        wins.append(pnl)
                    else:
                        losses.append(abs(pnl))
                    lot_size -= take
                    remaining -= take
                    if lot_size <= 1e-9:
                        lots.pop(0)
                    else:
                        lots[0][0] = lot_size

    avg_win = sum(wins) / len(wins) if wins else 0.0
    avg_loss = sum(losses) / len(losses) if losses else 0.0
    profit_factor = (
        sum(wins) / sum(losses) if losses and sum(losses) > 0 else (float("inf") if wins else 0.0)
    )
    return {
        "n_wins": len(wins),
        "n_losses": len(losses),
        "avg_win_usd": avg_win,
        "avg_loss_usd": avg_loss,
        "profit_factor": profit_factor,
    }


def equity_buckets(
    equity_curve: list[tuple[datetime, float]],
    *,
    period: str = "day",
) -> dict[str, dict[str, float]]:
    """Agrupa equity_curve por bucket (day o week). Retorna por bucket:
    {start_value, end_value, pnl, pnl_pct}.
    """
    if period not in ("day", "week"):
        raise ValueError("period debe ser 'day' o 'week'")
    if not equity_curve:
        return {}

    def bucket_key(dt: datetime) -> str:
        if period == "day":
            return dt.strftime("%Y-%m-%d")
        # ISO week.
        iso = dt.isocalendar()
        return f"{iso.year}-W{iso.week:02d}"

    by_bucket: dict[str, list[tuple[datetime, float]]] = defaultdict(list)
    for ts, v in equity_curve:
        by_bucket[bucket_key(ts)].append((ts, v))

    out: dict[str, dict[str, float]] = {}
    for k in sorted(by_bucket.keys()):
        items = sorted(by_bucket[k], key=lambda x: x[0])
        start_v = items[0][1]
        end_v = items[-1][1]
        pnl = end_v - start_v
        pnl_pct = (pnl / start_v * 100.0) if start_v > 0 else 0.0
        out[k] = {
            "start_value": round(start_v, 4),
            "end_value": round(end_v, 4),
            "pnl": round(pnl, 4),
            "pnl_pct": round(pnl_pct, 4),
        }
    return out
