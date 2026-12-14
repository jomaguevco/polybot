"""Sports model strategy.

**Hipotesis de edge.** Modelo estadistico propio (Elo, Poisson, regresion)
con mejor calibracion que la probabilidad implicita del mercado para deportes
especificos.

**Cuando funciona.** Deportes con datos abundantes y bien estructurados
(NBA, NFL, futbol top). Modelos validados walk-forward out-of-sample.

**Cuando falla.**
- Sobreajuste a historico — el modelo gana en backtest y pierde en live.
- Lesiones / cambios de alineacion no incorporados.
- Movimientos de linea por informacion privada (sharps).

**Riesgo principal.** Sobreajuste. Por eso esta estrategia:
- Solo emite si `|model_prob - market_prob| > min_edge_bps`.
- Cap de tamano chico hasta acumular confianza live.
- Pluggable: tu modelo se inyecta. No hay un modelo "magico" hardcodeado.
"""
from __future__ import annotations

from typing import Any

from polybot.models import (
    Market,
    Orderbook,
    OrderType,
    Outcome,
    Side,
    Signal,
)
from polybot.observability.logger import get_logger
from polybot.sports.models import ProbModel

log = get_logger(__name__)


class SportsModelStrategy:
    name = "sports_model"

    def __init__(
        self,
        *,
        model: ProbModel,
        min_edge_bps: int = 300,
        max_size_usd: float = 5.0,
        slippage_buffer: float = 0.01,
    ) -> None:
        self.model = model
        self.min_edge_bps = min_edge_bps
        self.max_size_usd = max_size_usd
        self.slippage_buffer = slippage_buffer

    async def on_orderbook(self, market: Market, book: Orderbook) -> list[Signal]:
        try:
            model_prob = self.model.predict(market)
        except Exception as e:  # noqa: BLE001
            log.warning("sports_model.predict_failed", cid=market.condition_id, error=str(e))
            return []
        if model_prob is None:
            return []

        # Compara con midpoint del book.
        mid = book.midpoint
        if mid is None:
            return []

        diff = model_prob - mid  # > 0 → modelo cree mas alto que el mercado en YES
        edge_bps = round(abs(diff) * 10_000)
        if edge_bps < self.min_edge_bps:
            return []

        if diff > 0:
            # Comprar YES en este token (suponemos que `book` es del token YES;
            # si no, el caller debe filtrar por outcome).
            target_token = market.yes_token().token_id
            target_price = min(0.99, mid + self.slippage_buffer)
        else:
            target_token = market.no_token().token_id
            # Para comprar NO al precio (1-mid), agregamos buffer simetrico.
            target_price = min(0.99, (1 - mid) + self.slippage_buffer)

        # Solo emite si el book recibido coincide con el token donde queremos
        # operar — evita generar signals duplicadas cuando se llama una vez por
        # cada token del market.
        if book.token_id != target_token:
            return []

        log.info(
            "sports_model.signal",
            cid=market.condition_id,
            model_prob=model_prob,
            market_prob=mid,
            edge_bps=edge_bps,
        )
        return [
            Signal(
                strategy_name=self.name,
                token_id=target_token,
                market_condition_id=market.condition_id,
                side=Side.BUY,
                target_price=target_price,
                max_size_usd=self.max_size_usd,
                edge_bps=edge_bps,
                reason=(
                    f"sports_model: model={model_prob:.3f} vs market={mid:.3f}, "
                    f"diff={diff:+.3f}"
                ),
                order_type=OrderType.IOC,
                metadata={
                    "model_prob": model_prob,
                    "market_prob": mid,
                },
            )
        ]

    async def on_trade(self, market: Market, trade) -> list[Signal]:  # noqa: ARG002
        return []

    def metadata(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "edge_hypothesis": "Modelo estadistico propio mejor calibrado que el mercado",
            "primary_risk": "Sobreajuste — validar walk-forward",
            "min_edge_bps": self.min_edge_bps,
            "max_size_usd": self.max_size_usd,
        }
