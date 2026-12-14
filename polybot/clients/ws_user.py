"""Parser de mensajes del canal `user` de Polymarket WS (autenticado).

Mensajes tipicos:
  - trade  (fill propio):
      {"event_type": "trade", "asset_id": "...", "price": "...", "size": "...",
       "side": "BUY"|"SELL", "id": "0x...trade_hash", "order_id": "0x...",
       "timestamp": "...", "fee_rate_bps": "0"}
  - order  (cambio de estado de una orden):
      {"event_type": "order", "id": "0x...", "asset_id": "...", "status": "...",
       "size_matched": "...", "original_size": "...", "side": "BUY"|"SELL",
       "type": "GTC"|"FOK"|"GTD", "price": "...", "timestamp": "..."}

El payload exacto puede variar; los parsers son defensivos.
"""
from __future__ import annotations

from typing import Any

from polybot.clients.ws_market import _parse_ts
from polybot.models import Fill, OrderStatus, Side


_STATUS_MAP = {
    "LIVE": OrderStatus.OPEN,
    "OPEN": OrderStatus.OPEN,
    "PLACED": OrderStatus.OPEN,
    "MATCHED": OrderStatus.PARTIAL,
    "PARTIAL": OrderStatus.PARTIAL,
    "FILLED": OrderStatus.FILLED,
    "FULL_FILLED": OrderStatus.FILLED,
    "CANCELED": OrderStatus.CANCELLED,
    "CANCELLED": OrderStatus.CANCELLED,
    "REJECTED": OrderStatus.REJECTED,
}


def parse_user_trade(msg: dict[str, Any]) -> Fill | None:
    """Construye un Fill desde un mensaje 'trade' del canal user."""
    if msg.get("event_type") != "trade":
        return None
    token_id = str(msg.get("asset_id") or msg.get("market") or "")
    if not token_id:
        return None
    try:
        price = float(msg.get("price"))
        size = float(msg.get("size"))
    except (TypeError, ValueError):
        return None
    side_raw = str(msg.get("side") or "BUY").upper()
    side = Side.BUY if side_raw.startswith("B") else Side.SELL
    order_id = str(msg.get("order_id") or msg.get("orderID") or msg.get("id") or "")
    coid = str(msg.get("client_order_id") or order_id)
    fee_bps = msg.get("fee_rate_bps") or msg.get("fee") or 0
    try:
        fee = float(fee_bps) / 10_000 * price * size if float(fee_bps) > 1 else float(fee_bps)
    except (TypeError, ValueError):
        fee = 0.0
    return Fill(
        order_id=order_id or coid,
        client_order_id=coid,
        token_id=token_id,
        side=side,
        price=price,
        size=size,
        fee=fee,
        timestamp=_parse_ts(msg.get("timestamp")),
        paper=False,
    )


def parse_user_order_update(msg: dict[str, Any]) -> dict[str, Any] | None:
    """Extrae el cambio de estado de una orden. Retorna dict con campos clave.

    {"order_id", "status", "filled_size", "size", "price"}
    """
    if msg.get("event_type") != "order":
        return None
    order_id = str(msg.get("id") or msg.get("order_id") or "")
    if not order_id:
        return None
    status_raw = str(msg.get("status") or "").upper()
    status = _STATUS_MAP.get(status_raw, OrderStatus.PENDING)
    try:
        filled_size = float(msg.get("size_matched") or msg.get("matched_size") or 0.0)
    except (TypeError, ValueError):
        filled_size = 0.0
    try:
        size = float(msg.get("original_size") or msg.get("size") or 0.0)
    except (TypeError, ValueError):
        size = 0.0
    try:
        price = float(msg.get("price") or 0.0)
    except (TypeError, ValueError):
        price = 0.0
    return {
        "order_id": order_id,
        "status": status,
        "filled_size": filled_size,
        "size": size,
        "price": price,
        "timestamp": _parse_ts(msg.get("timestamp")),
    }


def fill_dedup_key(fill: Fill) -> str:
    """Llave estable para evitar persistir el mismo fill dos veces."""
    return f"{fill.order_id}::{fill.price}::{fill.size}::{fill.timestamp.isoformat()}"


def user_subscribe_message(
    *,
    api_key: str,
    secret: str,
    passphrase: str,
    markets: list[str] | None = None,
) -> dict[str, Any]:
    """Construye el payload de suscripcion al canal user. Requiere creds derivadas."""
    payload: dict[str, Any] = {
        "type": "USER",
        "auth": {
            "apiKey": api_key,
            "secret": secret,
            "passphrase": passphrase,
        },
    }
    if markets:
        payload["markets"] = list(markets)
    return payload
