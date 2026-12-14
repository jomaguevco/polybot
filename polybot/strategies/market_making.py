"""Market making strategy.

**Hipotesis de edge.** Capturar el spread bid-ask en mercados de baja liquidez
con flow razonablemente balanceado. El MM provee liquidez (quotes pasivas) y
gana cada vez que el flow cruza ambos lados.

**Cuando funciona.** Mercados con spread ancho (>= 4 ticks) y volumen
ocasional pero estable. Sin catalizador inminente.

**Cuando falla.** Adverse selection — te ejecutan justo antes de un movimiento
adverso. Para mitigarlo:
- Spread minimo de N ticks (default 4).
- Skew de quotes segun inventario: si estas largo, bajas tu ask y subes el bid
  para reducir posicion.
- En produccion: pausar quotes cuando el ask cruza un detector de noticias.

**Riesgo principal.** Adverse selection. Tamanos chicos hasta tener data live.

**Limitacion del paper engine.** El simulador actual solo matchea inmediato
contra el book recibido — no simula que un GTC quote se quede colgado y se
llene mas tarde con un trade futuro. Eso significa que en paper:
  - Si la quote se cruza con el book contrario (rara vez, salvo cross), se
    llena inmediatamente como un take.
  - Si no se cruza (el caso normal), queda CANCELLED en el simulator.
La estrategia se sigue usando para validar la logica de generacion de signals
(skew, spread, snap a tick); el matching realista llega con el order-book
replayer de Fase 3.
"""
from __future__ import annotations

from typing import Any

from polybot.models import (
    Market,
    Orderbook,
    OrderType,
    Side,
    Signal,
)
from polybot.observability.logger import get_logger
from polybot.strategies.base import Strategy

log = get_logger(__name__)


class MarketMakingStrategy(Strategy):
    name = "market_making"

    def __init__(
        self,
        *,
        min_spread_ticks: int = 4,
        quote_size_usd: float = 5.0,
        max_inventory_usd: float = 40.0,
        skew_factor: float = 1.0,
        min_edge_bps: int = 300,
    ) -> None:
        self.min_spread_ticks = min_spread_ticks
        self.quote_size_usd = quote_size_usd
        self.max_inventory_usd = max_inventory_usd
        self.skew_factor = skew_factor
        self.min_edge_bps = min_edge_bps
        # token_id -> notional_usd long (positivo) o short (negativo).
        self._inventory_usd: dict[str, float] = {}

    def update_inventory(self, token_id: str, notional_usd: float) -> None:
        """Hook que el runner llama tras cada fill, para skew."""
        self._inventory_usd[token_id] = notional_usd

    async def on_orderbook(self, market: Market, book: Orderbook) -> list[Signal]:
        bb = book.best_bid
        ba = book.best_ask
        mid = book.midpoint
        if bb is None or ba is None or mid is None:
            return []

        tick = market.tick_size
        if tick <= 0:
            return []

        spread = ba.price - bb.price
        if spread < self.min_spread_ticks * tick:
            return []

        # Quote en el lado de adentro del spread, alejado del mid por
        # min_spread_ticks/2.
        half = (self.min_spread_ticks / 2.0) * tick
        bid_price = mid - half
        ask_price = mid + half

        # Skew por inventario.
        inv = self._inventory_usd.get(book.token_id, 0.0)
        inv_pct = max(-1.0, min(1.0, inv / max(self.max_inventory_usd, 1e-6)))
        skew = inv_pct * self.skew_factor * tick
        # Si estas long: skew > 0 -> bajamos ambos para vender mas/comprar menos.
        bid_price -= skew
        ask_price -= skew

        bid_price = _snap_to_tick(bid_price, tick)
        ask_price = _snap_to_tick(ask_price, tick)

        # Garantia: bid < ask y dentro de [tick, 1 - tick].
        if bid_price < tick or ask_price > 1.0 - tick or bid_price >= ask_price:
            return []

        # Edge en bps relativo al midpoint.
        bid_edge_bps = int(((mid - bid_price) / mid) * 10_000)
        ask_edge_bps = int(((ask_price - mid) / mid) * 10_000)

        signals: list[Signal] = []
        # Lado BUY: solo si no estoy ya saturado de inventario long.
        if inv < self.max_inventory_usd and bid_edge_bps >= self.min_edge_bps:
            signals.append(
                Signal(
                    strategy_name=self.name,
                    token_id=book.token_id,
                    market_condition_id=market.condition_id,
                    side=Side.BUY,
                    target_price=bid_price,
                    max_size_usd=self.quote_size_usd,
                    edge_bps=bid_edge_bps,
                    reason=f"mm bid: mid={mid:.3f} bid={bid_price:.3f} inv=${inv:.2f}",
                    order_type=OrderType.GTC,
                    metadata={"mm_role": "bid"},
                )
            )
        # Lado SELL: solo si tengo inventario para cerrar (size > 0).
        if inv > 0 and ask_edge_bps >= self.min_edge_bps:
            signals.append(
                Signal(
                    strategy_name=self.name,
                    token_id=book.token_id,
                    market_condition_id=market.condition_id,
                    side=Side.SELL,
                    target_price=ask_price,
                    max_size_usd=min(self.quote_size_usd, inv),
                    edge_bps=ask_edge_bps,
                    reason=f"mm ask: mid={mid:.3f} ask={ask_price:.3f} inv=${inv:.2f}",
                    order_type=OrderType.GTC,
                    metadata={"mm_role": "ask"},
                )
            )

        if signals:
            log.info(
                "mm.signal",
                token=book.token_id,
                cid=market.condition_id,
                count=len(signals),
                bid=bid_price,
                ask=ask_price,
                inv=inv,
            )
        return signals

    def metadata(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "edge_hypothesis": "Capturar spread bid-ask en mercados de baja liquidez",
            "primary_risk": "Adverse selection — pausar en eventos de noticia",
            "min_spread_ticks": self.min_spread_ticks,
            "quote_size_usd": self.quote_size_usd,
            "max_inventory_usd": self.max_inventory_usd,
            "skew_factor": self.skew_factor,
        }


def _snap_to_tick(price: float, tick: float) -> float:
    """Redondea al multiplo de tick mas cercano, conservando 4 decimales."""
    if tick <= 0:
        return price
    n = round(price / tick)
    return round(n * tick, 4)
