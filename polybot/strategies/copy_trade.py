"""Copy trade strategy.

**Hipotesis de edge.** Algunas wallets tienen track record demostrado de
profitabilidad — replicar sus trades captura su skill/informacion.

**Cuando funciona.** La wallet target opera en mercados de liquidez suficiente
para que llegues a tiempo y su track record es validable con metricas robustas
(Sharpe, no solo ROI).

**Cuando falla.**
- Sesgo de supervivencia: elegiste la wallet *porque* le fue bien en el pasado.
- Front-running por otros copy bots — para cuando ejecutas, el precio ya se
  movio.
- La wallet hace plays direccionales que no son edge sino suerte.

**Riesgo principal.** Sesgo de seleccion + latencia.

Mitigaciones implementadas:
- Solo BUY copies por default. SELLs requieren posicion existente y se ignoran.
- Tamano escalado a `scale_factor` (default 10%) del tamano del target.
- Latency: el WalletMonitor ya descarta trades viejos; aqui ademas validamos.

La estrategia recibe trades del WalletMonitor via `on_trade(market, trade)`.
El campo `trade.taker` lleva la wallet target — la estrategia la valida
contra `target_wallets` para evitar copiarse a si misma o a wallets random.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from polybot.models import (
    Market,
    OrderType,
    Side,
    Signal,
    Trade,
)
from polybot.observability.logger import get_logger
from polybot.utils.time import utcnow

log = get_logger(__name__)


class CopyTradeStrategy:
    name = "copy_trade"

    def __init__(
        self,
        *,
        target_wallets: list[str],
        scale_factor: float = 0.1,
        max_size_usd: float = 5.0,
        max_latency_sec: float = 30.0,
        copy_sells: bool = False,
        edge_bps_default: int = 1000,
    ) -> None:
        self.target_wallets = {w.lower() for w in target_wallets if w}
        self.scale_factor = scale_factor
        self.max_size_usd = max_size_usd
        self.max_latency_sec = max_latency_sec
        self.copy_sells = copy_sells
        self.edge_bps_default = edge_bps_default

    async def on_orderbook(self, market: Market, book) -> list[Signal]:  # noqa: ARG002
        return []

    async def on_trade(self, market: Market, trade: Trade) -> list[Signal]:
        taker = (trade.taker or "").lower()
        if taker not in self.target_wallets:
            return []

        if trade.side != Side.BUY and not self.copy_sells:
            log.info("copy.sell_skipped", taker=taker, token=trade.token_id)
            return []

        # Latency check (segundo nivel — el monitor ya filtro pero re-validamos).
        age = (utcnow() - trade.timestamp).total_seconds()
        if age > self.max_latency_sec:
            log.info("copy.too_old", taker=taker, age_sec=age)
            return []

        target_notional = trade.price * trade.size
        scaled_usd = min(self.max_size_usd, target_notional * self.scale_factor)
        if scaled_usd <= 0:
            return []

        log.info(
            "copy.signal",
            taker=taker,
            token=trade.token_id,
            target_notional=target_notional,
            scaled_usd=scaled_usd,
        )
        return [
            Signal(
                strategy_name=self.name,
                token_id=trade.token_id,
                market_condition_id=market.condition_id,
                side=trade.side,
                target_price=min(0.99, trade.price + 0.01),  # buffer para cruzar book
                max_size_usd=scaled_usd,
                edge_bps=self.edge_bps_default,
                reason=f"copy[{taker[:10]}...]: {trade.side.value} @ {trade.price:.3f}",
                order_type=OrderType.IOC,
                metadata={
                    "target_wallet": taker,
                    "target_size": trade.size,
                    "target_price": trade.price,
                },
            )
        ]

    async def on_news(self, news) -> list[Signal]:  # noqa: ARG002
        return []

    def metadata(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "edge_hypothesis": "Wallets con track record demostrado replican senales",
            "primary_risk": "Sesgo de seleccion + latencia",
            "target_wallets_count": len(self.target_wallets),
            "scale_factor": self.scale_factor,
            "max_latency_sec": self.max_latency_sec,
        }
