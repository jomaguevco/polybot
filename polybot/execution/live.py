"""Live broker — wrapper sobre py-clob-client.

Encapsula:
  - Inicializacion del SDK con creds derivadas (auth.py).
  - Conversion Signal -> OrderArgs del SDK.
  - Mapeo de respuestas/errores a nuestros modelos Order/Fill.
  - Distincion entre errores **fatales** (auth, saldo) que disparan kill_switch
    y errores **recuperables** (red, validacion del exchange) que retornan
    una Order CANCELLED para que el engine siga.

py-clob-client se importa de forma diferida — no se carga en paper trading.
"""
from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from polybot.config import Settings
from polybot.models import (
    Fill,
    Order,
    OrderStatus,
    OrderType,
    Side,
    Signal,
)
from polybot.observability.logger import get_logger
from polybot.utils.time import utcnow

if TYPE_CHECKING:
    from polybot.clients.clob import ClobAuthClient

log = get_logger(__name__)


class LiveBrokerFatalError(RuntimeError):
    """Error que debe detener el bot inmediatamente (auth, saldo)."""


# Cadenas que, si aparecen en mensajes de error, son fatales.
_FATAL_ERROR_HINTS = (
    "unauthorized",
    "auth",
    "invalid api",
    "signature",
    "insufficient",
    "not enough",
    "balance",
    "allowance",
    "forbidden",
)


class LiveBroker:
    """Adaptador entre nuestros modelos y py-clob-client.

    Es **sincrono**: el SDK oficial es sync. El engine puede llamarlo desde
    `asyncio.to_thread()` si quiere no bloquear el event loop.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        sdk_client: Any | None = None,
    ) -> None:
        if not settings.is_live:
            raise RuntimeError(
                "LiveBroker requiere MODE=live. En paper usa PaperBroker."
            )
        self.settings = settings
        if sdk_client is not None:
            self._sdk = sdk_client
        else:
            from polybot.clients.clob import ClobAuthClient

            self._auth_client = ClobAuthClient(settings)
            self._auth_client.derive_or_create_creds()
            self._sdk = self._auth_client.sdk

    def place_order(
        self,
        signal: Signal,
        *,
        size_usd: float,
    ) -> tuple[Order, list[Fill]]:
        """Envia la orden al CLOB. Devuelve Order + fills (si los hubo en respuesta)."""
        if size_usd <= 0:
            raise ValueError("size_usd debe ser > 0")
        # Convertimos USD -> shares dividiendo por target_price.
        size_shares = round(size_usd / max(signal.target_price, 1e-6), 4)
        coid = uuid.uuid4().hex
        args = self._build_args(signal, price=signal.target_price, size_shares=size_shares)

        log.info(
            "live.place_order.start",
            strategy=signal.strategy_name,
            token=signal.token_id,
            side=signal.side.value,
            price=signal.target_price,
            size=size_shares,
            type=signal.order_type.value,
        )
        try:
            resp = _call_sdk_create(self._sdk, args, signal.order_type)
        except Exception as e:  # noqa: BLE001
            self._raise_if_fatal(str(e))
            log.error("live.place_order.exception", error=str(e))
            return self._cancelled_order(signal, coid, size_shares), []

        success = bool(resp.get("success"))
        err_msg = str(resp.get("errorMsg") or "")
        if not success:
            self._raise_if_fatal(err_msg)
            log.warning("live.place_order.rejected", error=err_msg)
            return self._cancelled_order(signal, coid, size_shares), []

        order_id = str(resp.get("orderID") or resp.get("order_id") or coid)
        # Algunos endpoints retornan fills inmediatos para FOK/IOC.
        raw_fills = resp.get("fills") or resp.get("transactionsHashes") or []
        fills: list[Fill] = []
        filled_size = 0.0
        for rf in raw_fills:
            try:
                p = float(rf.get("price"))
                s = float(rf.get("size"))
            except (TypeError, ValueError, AttributeError):
                continue
            fills.append(
                Fill(
                    order_id=order_id,
                    client_order_id=coid,
                    token_id=signal.token_id,
                    side=signal.side,
                    price=p,
                    size=s,
                    fee=float(rf.get("fee", 0.0)),
                    timestamp=utcnow(),
                    paper=False,
                )
            )
            filled_size += s

        if filled_size >= size_shares - 1e-9:
            status = OrderStatus.FILLED
        elif filled_size > 0:
            status = OrderStatus.PARTIAL
        elif signal.order_type == OrderType.FOK:
            status = OrderStatus.CANCELLED
        else:
            status = OrderStatus.OPEN

        avg = (
            sum(f.price * f.size for f in fills) / filled_size if filled_size > 0 else None
        )
        order = Order(
            id=order_id,
            client_order_id=coid,
            token_id=signal.token_id,
            side=signal.side,
            price=signal.target_price,
            size=size_shares,
            type=signal.order_type,
            status=status,
            strategy=signal.strategy_name,
            filled_size=filled_size,
            avg_fill_price=avg,
        )
        log.info(
            "live.place_order.ok",
            order_id=order_id,
            status=status.value,
            filled=filled_size,
        )
        return order, fills

    def cancel_order(self, order_id: str) -> bool:
        try:
            resp = self._sdk.cancel(order_id=order_id)
        except Exception as e:  # noqa: BLE001
            log.warning("live.cancel.exception", error=str(e), order_id=order_id)
            return False
        return _is_success(resp)

    def cancel_all(self) -> int:
        try:
            resp = self._sdk.cancel_all()
        except Exception as e:  # noqa: BLE001
            log.error("live.cancel_all.exception", error=str(e))
            return 0
        if isinstance(resp, dict):
            n = resp.get("canceled") or resp.get("count") or 0
            try:
                return int(n)
            except (TypeError, ValueError):
                return 0
        if isinstance(resp, list):
            return len(resp)
        return 0

    def get_open_orders(self) -> list[dict[str, Any]]:
        try:
            return list(self._sdk.get_orders())
        except Exception as e:  # noqa: BLE001
            log.warning("live.get_open_orders.exception", error=str(e))
            return []

    # ===== internals =====

    def _build_args(
        self,
        signal: Signal,
        *,
        price: float,
        size_shares: float,
    ) -> dict[str, Any]:
        # Diccionario neutral; _call_sdk_create lo traduce a OrderArgs si el SDK
        # esta presente, o a un dict para los fakes de tests.
        return {
            "price": price,
            "size": size_shares,
            "side": signal.side.value,
            "token_id": signal.token_id,
            "fee_rate_bps": 0,
        }

    def _cancelled_order(self, signal: Signal, coid: str, size_shares: float) -> Order:
        return Order(
            id=coid,
            client_order_id=coid,
            token_id=signal.token_id,
            side=signal.side,
            price=signal.target_price,
            size=size_shares,
            type=signal.order_type,
            status=OrderStatus.CANCELLED,
            strategy=signal.strategy_name,
        )

    @staticmethod
    def _raise_if_fatal(msg: str) -> None:
        m = msg.lower()
        for hint in _FATAL_ERROR_HINTS:
            if hint in m:
                raise LiveBrokerFatalError(msg)


def _call_sdk_create(sdk: Any, args: dict[str, Any], order_type: OrderType) -> dict[str, Any]:
    """Llama al metodo create_and_post_order del SDK con la senal de tipo correcto.

    Para SDKs reales: convierte `args` dict a OrderArgs y pasa OrderType.
    Para fakes (tests): si el SDK acepta dicts, los pasa tal cual.
    """
    create = sdk.create_and_post_order
    # Heuristica: si el SDK tiene OrderArgs accesible, lo usamos.
    try:
        from py_clob_client.clob_types import (
            OrderArgs as _OrderArgs,
            OrderType as _SDKOrderType,
        )
    except ImportError:
        return create(args)

    sdk_args = _OrderArgs(**args)
    sdk_type = getattr(_SDKOrderType, order_type.value, None) or _SDKOrderType.GTC
    try:
        return create(sdk_args, order_type=sdk_type)
    except TypeError:
        # SDK no acepta order_type kwarg; pasa solo args.
        return create(sdk_args)


def _is_success(resp: Any) -> bool:
    if isinstance(resp, dict):
        return bool(resp.get("success", False))
    return bool(resp)
