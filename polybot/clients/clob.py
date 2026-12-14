"""CLOB API client — orderbook (publico) y ordenes (requiere auth, solo en live).

Disenado para que el modo paper NO necesite py-clob-client ni wallet.
La parte autenticada se importa de forma diferida.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, TYPE_CHECKING

from polybot.clients._http import HttpClient
from polybot.models import Order, OrderbookLevel, Orderbook, Side
from polybot.observability.logger import get_logger
from polybot.utils.time import utcnow

if TYPE_CHECKING:
    from polybot.config import Settings

log = get_logger(__name__)


class ClobReadClient:
    """Endpoints publicos del CLOB (no requieren auth): orderbook, midpoint, prices."""

    def __init__(
        self,
        host: str = "https://clob.polymarket.com",
        *,
        rate_per_sec: int = 5,
    ) -> None:
        self._http = HttpClient(host, rate_per_sec=rate_per_sec)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def get_orderbook(self, token_id: str) -> Orderbook:
        data = await self._http.get_json(f"/book?token_id={token_id}")
        return _parse_orderbook(token_id, data)

    async def get_midpoint(self, token_id: str) -> float | None:
        data = await self._http.get_json(f"/midpoint?token_id={token_id}")
        try:
            return float(data.get("mid"))
        except (TypeError, ValueError, AttributeError):
            return None

    async def get_price(self, token_id: str, side: Side) -> float | None:
        data = await self._http.get_json(
            f"/price?token_id={token_id}&side={side.value.lower()}"
        )
        try:
            return float(data.get("price"))
        except (TypeError, ValueError, AttributeError):
            return None


def _parse_orderbook(token_id: str, data: dict[str, Any]) -> Orderbook:
    def lvls(rows: Any) -> tuple[OrderbookLevel, ...]:
        if not rows:
            return ()
        out: list[OrderbookLevel] = []
        for r in rows:
            try:
                out.append(OrderbookLevel(price=float(r["price"]), size=float(r["size"])))
            except (KeyError, TypeError, ValueError):
                continue
        return tuple(out)

    bids = lvls(data.get("bids", []))
    asks = lvls(data.get("asks", []))
    # CLOB devuelve bids ascendentes y asks ascendentes; normalizar:
    bids = tuple(sorted(bids, key=lambda x: x.price, reverse=True))
    asks = tuple(sorted(asks, key=lambda x: x.price))
    ts_raw = data.get("timestamp")
    try:
        ts = datetime.fromtimestamp(float(ts_raw) / 1000) if ts_raw else utcnow()
    except (TypeError, ValueError):
        ts = utcnow()
    return Orderbook(token_id=token_id, timestamp=ts, bids=bids, asks=asks)


class ClobAuthClient:
    """Endpoints autenticados del CLOB. Solo para MODE=live.

    No se inicializa hasta que se necesita (lazy import de py-clob-client).
    """

    def __init__(self, settings: "Settings") -> None:
        if not settings.is_live:
            raise RuntimeError(
                "ClobAuthClient solo se puede instanciar en MODE=live. "
                "Para paper trading usa ClobReadClient + el simulador."
            )
        if not settings.private_key:
            raise RuntimeError("PRIVATE_KEY ausente — no se puede autenticar al CLOB.")

        # Import diferido para evitar carga en paper / tests.
        from py_clob_client.client import ClobClient as _SDK
        from py_clob_client.constants import POLYGON

        self._sdk = _SDK(
            host=settings.clob_host,
            key=settings.private_key,
            chain_id=POLYGON,
            funder=settings.funder_address or None,
            signature_type=settings.signature_type,
        )

    @property
    def sdk(self) -> Any:
        return self._sdk

    def derive_or_create_creds(self) -> Any:
        """Derive-first, create-fallback. Devuelve creds del SDK."""
        try:
            creds = self._sdk.derive_api_key()
            log.info("clob.creds.derived")
        except Exception as e:
            log.warning("clob.creds.derive_failed", error=str(e))
            creds = self._sdk.create_api_key()
            log.info("clob.creds.created")
        self._sdk.set_api_creds(creds)
        return creds

    def place_order(self, order_args: dict[str, Any]) -> dict[str, Any]:
        return self._sdk.create_and_post_order(order_args)

    def cancel_order(self, order_id: str) -> dict[str, Any]:
        return self._sdk.cancel(order_id=order_id)

    def cancel_all(self) -> dict[str, Any]:
        return self._sdk.cancel_all()

    def get_orders(self) -> list[dict[str, Any]]:
        return self._sdk.get_orders()

    def get_positions(self) -> list[dict[str, Any]]:
        # py-clob-client no expone positions directo — se usa Data API.
        # Aqui solo retornamos las ordenes abiertas como referencia.
        return self._sdk.get_orders()
