"""Carga datos historicos para backtesting.

Dos fuentes:
  - JSONL local (preferido para iterar offline rapido).
  - Data API (`get_market_trades`).

Formato JSONL esperado (uno por linea, todas las llaves opcionales menos
timestamp + price + size):
{
  "timestamp": "2026-01-01T12:00:00Z",  # ISO 8601 o epoch ms (numerico)
  "token_id": "12345...",
  "side": "BUY" | "SELL" | "buy" | "sell",
  "price": 0.42,
  "size": 100.0,
  "taker": "0x...",                       # opcional
  "maker": "0x..."                        # opcional
}
"""
from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from polybot.clients.data_api import DataApiClient
from polybot.models import Side, Trade
from polybot.observability.logger import get_logger

log = get_logger(__name__)


def parse_trade(raw: dict[str, Any]) -> Trade | None:
    """Convierte un dict crudo a Trade. Devuelve None si invalido."""
    ts_raw = raw.get("timestamp") or raw.get("ts")
    if ts_raw is None:
        return None

    if isinstance(ts_raw, (int, float)):
        # Epoch en segundos o ms — heuristica: > 10^12 es ms.
        ms = ts_raw if ts_raw > 1e12 else ts_raw * 1000
        ts = datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc)
    else:
        try:
            ts = datetime.fromisoformat(str(ts_raw).replace("Z", "+00:00"))
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
        except ValueError:
            return None

    try:
        price = float(raw["price"])
        size = float(raw["size"])
    except (KeyError, TypeError, ValueError):
        return None

    side_raw = str(raw.get("side", "BUY")).upper()
    side = Side.BUY if side_raw.startswith("B") else Side.SELL

    token_id = str(raw.get("token_id") or raw.get("asset_id") or "")
    if not token_id:
        return None

    return Trade(
        token_id=token_id,
        side=side,
        price=price,
        size=size,
        timestamp=ts,
        taker=raw.get("taker"),
        maker=raw.get("maker"),
    )


def load_trades_from_jsonl(path: Path) -> list[Trade]:
    """Lee el archivo entero, filtra invalidos, ordena por timestamp asc."""
    if not path.exists():
        raise FileNotFoundError(path)
    trades: list[Trade] = []
    bad = 0
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                raw = json.loads(line)
            except json.JSONDecodeError:
                bad += 1
                continue
            t = parse_trade(raw)
            if t is None:
                bad += 1
                continue
            trades.append(t)
    if bad:
        log.warning("backtest.loader.bad_lines", count=bad, path=str(path))
    trades.sort(key=lambda x: x.timestamp)
    return trades


def filter_trades(
    trades: Iterable[Trade],
    *,
    token_ids: Iterable[str] | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
) -> list[Trade]:
    """Filtra por tokens y rango de fechas."""
    tids = set(token_ids) if token_ids else None
    out: list[Trade] = []
    for t in trades:
        if tids is not None and t.token_id not in tids:
            continue
        if since is not None and t.timestamp < since:
            continue
        if until is not None and t.timestamp > until:
            continue
        out.append(t)
    return out


async def fetch_trades_from_api(
    client: DataApiClient,
    *,
    condition_id: str,
    limit: int = 1000,
) -> list[Trade]:
    """Trae trades desde Data API y normaliza a Trade. Limit por endpoint."""
    raw = await client.get_market_trades(condition_id, limit=limit)
    out: list[Trade] = []
    for r in raw:
        t = parse_trade(r)
        if t is not None:
            out.append(t)
    out.sort(key=lambda x: x.timestamp)
    return out


def write_trades_jsonl(path: Path, trades: Iterable[Trade]) -> int:
    """Helper para guardar trades a JSONL (util para preparar datasets de backtest)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with path.open("w", encoding="utf-8") as f:
        for t in trades:
            f.write(
                json.dumps(
                    {
                        "timestamp": t.timestamp.isoformat(),
                        "token_id": t.token_id,
                        "side": t.side.value,
                        "price": t.price,
                        "size": t.size,
                        "taker": t.taker,
                        "maker": t.maker,
                    }
                )
                + "\n"
            )
            n += 1
    return n
