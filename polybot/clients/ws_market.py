"""Parser de mensajes del canal `market` de Polymarket WS.

Polymarket envia mensajes con formatos como:
  - book snapshot:
      {"event_type": "book", "asset_id": "...",
       "buys":  [{"price": "0.49", "size": "100"}, ...],
       "sells": [{"price": "0.51", "size": "200"}, ...],
       "timestamp": "1700000000000"}
  - price change (diff):
      {"event_type": "price_change", "asset_id": "...",
       "changes": [{"price": "0.49", "side": "BUY", "size": "0"}],
       "timestamp": "..."}
  - last trade price:
      {"event_type": "last_trade_price", "asset_id": "...",
       "price": "0.50", "side": "BUY", "size": "10",
       "timestamp": "..."}

El formato exacto puede variar entre versiones de la API; los parsers son
defensivos y devuelven None si no entienden el mensaje.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from polybot.models import Orderbook, OrderbookLevel, Side, Trade
from polybot.utils.time import utcnow


def _parse_ts(raw: Any) -> datetime:
    if raw is None:
        return utcnow()
    try:
        if isinstance(raw, (int, float)):
            ms = raw if raw > 1e12 else raw * 1000
            return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc)
        s = str(raw)
        # epoch ms como string
        if s.isdigit():
            ms = int(s)
            ms = ms if ms > 1e12 else ms * 1000
            return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc)
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except (ValueError, TypeError):
        return utcnow()


def _parse_levels(raw: Any) -> tuple[OrderbookLevel, ...]:
    if not raw:
        return ()
    out: list[OrderbookLevel] = []
    for r in raw:
        try:
            p = float(r.get("price"))
            s = float(r.get("size"))
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        if p < 0 or p > 1 or s < 0:
            continue
        out.append(OrderbookLevel(price=p, size=s))
    return tuple(out)


def parse_book_message(msg: dict[str, Any]) -> Orderbook | None:
    """Construye un Orderbook desde un mensaje 'book' (snapshot)."""
    if msg.get("event_type") != "book":
        return None
    token_id = str(msg.get("asset_id") or msg.get("market") or "")
    if not token_id:
        return None
    bids = _parse_levels(msg.get("buys") or msg.get("bids"))
    asks = _parse_levels(msg.get("sells") or msg.get("asks"))
    bids = tuple(sorted(bids, key=lambda x: x.price, reverse=True))
    asks = tuple(sorted(asks, key=lambda x: x.price))
    return Orderbook(
        token_id=token_id,
        timestamp=_parse_ts(msg.get("timestamp")),
        bids=bids,
        asks=asks,
    )


def apply_price_change(book: Orderbook, msg: dict[str, Any]) -> Orderbook | None:
    """Aplica un mensaje 'price_change' a un book existente.

    Cada change reemplaza el size en ese price level. size=0 elimina el nivel.
    Retorna None si el mensaje no es valido.
    """
    if msg.get("event_type") != "price_change":
        return None
    if str(msg.get("asset_id") or "") != book.token_id:
        return None

    bids_map = {lvl.price: lvl.size for lvl in book.bids}
    asks_map = {lvl.price: lvl.size for lvl in book.asks}

    for ch in msg.get("changes", []):
        try:
            p = float(ch.get("price"))
            s = float(ch.get("size", 0))
            side_raw = str(ch.get("side", "")).upper()
        except (TypeError, ValueError):
            continue
        target = bids_map if side_raw.startswith("B") else asks_map
        if s <= 0:
            target.pop(p, None)
        else:
            target[p] = s

    bids = tuple(
        OrderbookLevel(price=p, size=s)
        for p, s in sorted(bids_map.items(), key=lambda kv: kv[0], reverse=True)
        if s > 0
    )
    asks = tuple(
        OrderbookLevel(price=p, size=s)
        for p, s in sorted(asks_map.items(), key=lambda kv: kv[0])
        if s > 0
    )
    return Orderbook(
        token_id=book.token_id,
        timestamp=_parse_ts(msg.get("timestamp")),
        bids=bids,
        asks=asks,
    )


def parse_last_trade_price(msg: dict[str, Any]) -> Trade | None:
    """Construye un Trade desde un mensaje 'last_trade_price'."""
    if msg.get("event_type") not in ("last_trade_price", "trade"):
        return None
    token_id = str(msg.get("asset_id") or msg.get("market") or "")
    if not token_id:
        return None
    try:
        price = float(msg.get("price"))
        size = float(msg.get("size") or 0.0)
    except (TypeError, ValueError):
        return None
    side_raw = str(msg.get("side") or "BUY").upper()
    side = Side.BUY if side_raw.startswith("B") else Side.SELL
    return Trade(
        token_id=token_id,
        side=side,
        price=price,
        size=size,
        timestamp=_parse_ts(msg.get("timestamp")),
        taker=msg.get("taker"),
        maker=msg.get("maker"),
    )


def market_subscribe_message(asset_ids: list[str]) -> dict[str, Any]:
    """Construye el payload de suscripcion al canal market."""
    return {
        "type": "MARKET",
        "assets_ids": list(asset_ids),
    }
