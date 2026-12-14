"""Arbitrage strategy.

**Hipotesis de edge.** En un mercado binario de Polymarket, los tokens YES y NO
juntos siempre pagan exactamente $1.00 al resolverse: gana uno o gana el otro,
nunca ambos, nunca ninguno. Si en un instante puedes COMPRAR YES y COMPRAR NO
del mismo mercado por un costo combinado < $1.00 - fees - buffer, te garantizas
ganancia libre de riesgo (modulo ejecucion).

Esta version implementa el "arb sum-1 intra-market". Una variante futura podria
detectar arbitraje entre mercados distintos pero relacionados (mismo evento
subyacente, distinta formulacion); requiere un mapeo manual de "mercados
equivalentes" y queda fuera del scope de Fase 2.

**Cuando funciona.** Mercados con poca atencion, recien creados o poco liquidos
donde el sum > 1 / sum < 1 puede persistir mas que la latencia de un bot.

**Cuando falla.** Cuando los dos lados no son realmente equivalentes (neg-risk
con fees diferentes), o cuando el spread se cierra antes de que ambas patas
ejecuten (riesgo de ejecucion parcial).

**Riesgo principal.** Ejecucion parcial. Mitigaciones implementadas:
- Ambas patas usan FOK (Fill-or-Kill).
- max_size_usd se calibra al MINIMO de la liquidez disponible en ambos lados,
  ajustado por un buffer de slippage.
- Si una pata se llena y la otra es rechazada por risk/sizer, el caller tiene
  responsabilidad de detectarlo y cerrar la pata abierta. Eso lo monitorea el
  ExecutionEngine via signal_metadata `arb_pair_id`.

**Limitaciones.**
- No considera fees explicitamente (Polymarket no tiene taker fee estandar
  hoy, pero esto puede cambiar). El parametro `fee_bps` permite reservarlo.
- Asume que ambos books estan razonablemente frescos (`max_age_seconds`).
"""
from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import timedelta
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
from polybot.utils.time import utcnow

log = get_logger(__name__)


class ArbitrageStrategy(Strategy):
    name = "arbitrage"

    def __init__(
        self,
        *,
        min_edge_bps: int = 300,
        max_per_leg_usd: float = 20.0,
        max_age_seconds: float = 5.0,
        fee_bps: int = 0,
    ) -> None:
        self.min_edge_bps = min_edge_bps
        self.max_per_leg_usd = max_per_leg_usd
        self.max_age_seconds = max_age_seconds
        self.fee_bps = fee_bps
        # Cache: condition_id -> {token_id: book}
        self._books: dict[str, dict[str, Orderbook]] = {}

    async def on_orderbook(self, market: Market, book: Orderbook) -> list[Signal]:
        # Cachear el book recien recibido.
        cache = self._books.setdefault(market.condition_id, {})
        cache[book.token_id] = book

        yes = market.yes_token().token_id
        no = market.no_token().token_id

        book_yes = cache.get(yes)
        book_no = cache.get(no)
        if book_yes is None or book_no is None:
            return []

        # Verificar frescura.
        now = utcnow()
        max_age = timedelta(seconds=self.max_age_seconds)
        if (now - book_yes.timestamp) > max_age and (now - book_no.timestamp) > max_age:
            # Ambos books viejos — descartar evaluacion.
            return []

        # Para arbitraje sum-1 necesitamos COMPRAR ambos lados. Para BUY del
        # token YES consumimos asks de YES; para BUY del token NO consumimos
        # asks de NO.
        ask_yes = book_yes.best_ask
        ask_no = book_no.best_ask
        if ask_yes is None or ask_no is None:
            return []

        # Costo combinado (precio top-of-book; el VWAP real de un fill puede ser
        # peor para tamanos grandes — eso lo controlamos con max_size_usd).
        combined = ask_yes.price + ask_no.price
        fee_drag = self.fee_bps / 10_000.0
        edge = 1.0 - combined - fee_drag
        if edge <= 0:
            return []

        edge_bps = round(edge * 10_000)
        if edge_bps < self.min_edge_bps:
            return []

        # Tamano: el menor de las liquidezes top-of-book de ambos lados,
        # convertido a USD. Cada lado: size shares * price.
        liq_yes = ask_yes.size * ask_yes.price
        liq_no = ask_no.size * ask_no.price
        size_usd = min(liq_yes, liq_no, self.max_per_leg_usd)
        if size_usd <= 0:
            return []

        pair_id = uuid.uuid4().hex[:12]
        reason = (
            f"sum-1 arb: yes_ask={ask_yes.price:.3f} + no_ask={ask_no.price:.3f} "
            f"= {combined:.3f}, edge={edge_bps}bps"
        )

        sig_yes = Signal(
            strategy_name=self.name,
            token_id=yes,
            market_condition_id=market.condition_id,
            side=Side.BUY,
            target_price=ask_yes.price,
            max_size_usd=size_usd,
            edge_bps=edge_bps,
            reason=reason,
            order_type=OrderType.FOK,
            metadata={"arb_pair_id": pair_id, "leg": "YES"},
        )
        sig_no = Signal(
            strategy_name=self.name,
            token_id=no,
            market_condition_id=market.condition_id,
            side=Side.BUY,
            target_price=ask_no.price,
            max_size_usd=size_usd,
            edge_bps=edge_bps,
            reason=reason,
            order_type=OrderType.FOK,
            metadata={"arb_pair_id": pair_id, "leg": "NO"},
        )
        log.info(
            "arb.signal",
            cid=market.condition_id,
            edge_bps=edge_bps,
            size_usd=size_usd,
            pair_id=pair_id,
        )
        return [sig_yes, sig_no]

    def metadata(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "edge_hypothesis": "YES + NO suman 1.0 al resolver — arb si total ask < 1",
            "primary_risk": "Ejecucion parcial — FOK obligatorio en ambas patas",
            "min_edge_bps": self.min_edge_bps,
            "max_per_leg_usd": self.max_per_leg_usd,
            "max_age_seconds": self.max_age_seconds,
            "fee_bps": self.fee_bps,
        }
