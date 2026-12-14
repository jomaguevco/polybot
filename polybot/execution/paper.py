"""Simulador de paper trading — ejecuta senales contra el orderbook actual.

Modelo de fill simple:
  - BUY consume asks de menor a mayor precio hasta agotar size o el book.
  - SELL consume bids de mayor a menor precio.
  - Si la orden es FOK y no se llena al 100%, se descarta sin fills.
  - Si es GTC/IOC y se llena parcial, se registra el partial fill.
  - Fee: 0% (Polymarket no cobra fee de taker en mercados estandar).

Limitaciones documentadas (ver STRATEGY_NOTES.md): no simula latencia ni
movimiento del book entre tu decision y tu ejecucion.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass

from polybot.models import (
    Fill,
    Order,
    OrderStatus,
    OrderType,
    Orderbook,
    Side,
)
from polybot.utils.time import utcnow


@dataclass(frozen=True)
class FillResult:
    order: Order
    fills: list[Fill]


class PaperBroker:
    """Simulador. No mantiene book propio — recibe el book real en cada place_order."""

    def __init__(self) -> None:
        self._orders: dict[str, Order] = {}

    def place_order(
        self,
        *,
        token_id: str,
        side: Side,
        price: float,
        size_usd: float,
        order_type: OrderType = OrderType.FOK,
        book: Orderbook,
        strategy: str | None = None,
        client_order_id: str | None = None,
    ) -> FillResult:
        """Coloca una orden simulada y la matchea contra `book`.

        `size_usd` se convierte a shares dividiendo por `price`. Es una
        aproximacion: el costo real depende de los niveles que toques.
        """
        oid = str(uuid.uuid4())
        coid = client_order_id or oid

        # Tamano en shares al precio limite (aproximacion para cap, el matching
        # respeta el book).
        shares_target = size_usd / max(price, 0.001)

        levels = list(book.asks if side == Side.BUY else book.bids)
        # BUY consume asks ascendentes (ya ordenados); SELL consume bids descendentes.
        if side == Side.SELL:
            levels = sorted(levels, key=lambda lvl: lvl.price, reverse=True)
        else:
            levels = sorted(levels, key=lambda lvl: lvl.price)

        fills_raw: list[tuple[float, float]] = []  # (price, size_shares)
        remaining = shares_target
        for lvl in levels:
            if remaining <= 0:
                break
            # Respetar el limite de precio.
            if side == Side.BUY and lvl.price > price:
                break
            if side == Side.SELL and lvl.price < price:
                break
            take = min(lvl.size, remaining)
            if take <= 0:
                continue
            fills_raw.append((lvl.price, take))
            remaining -= take

        filled_shares = sum(s for _, s in fills_raw)

        if order_type == OrderType.FOK and filled_shares < shares_target - 1e-9:
            # No se llena al 100% — descartar.
            order = Order(
                id=oid,
                client_order_id=coid,
                token_id=token_id,
                side=side,
                price=price,
                size=shares_target,
                type=order_type,
                status=OrderStatus.CANCELLED,
                strategy=strategy,
            )
            self._orders[oid] = order
            return FillResult(order=order, fills=[])

        avg = (
            sum(p * s for p, s in fills_raw) / filled_shares if filled_shares > 0 else None
        )

        status = (
            OrderStatus.FILLED
            if filled_shares >= shares_target - 1e-9
            else OrderStatus.PARTIAL
            if filled_shares > 0
            else OrderStatus.CANCELLED
        )

        order = Order(
            id=oid,
            client_order_id=coid,
            token_id=token_id,
            side=side,
            price=price,
            size=shares_target,
            type=order_type,
            status=status,
            strategy=strategy,
            filled_size=filled_shares,
            avg_fill_price=avg,
        )
        self._orders[oid] = order

        fills = [
            Fill(
                order_id=oid,
                client_order_id=coid,
                token_id=token_id,
                side=side,
                price=p,
                size=s,
                fee=0.0,
                timestamp=utcnow(),
                paper=True,
            )
            for p, s in fills_raw
        ]
        return FillResult(order=order, fills=fills)

    def get_order(self, order_id: str) -> Order | None:
        return self._orders.get(order_id)
