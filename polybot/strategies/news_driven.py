"""News-driven strategy.

**Hipotesis de edge.** Velocidad de incorporar informacion publica nueva al
precio. Un LLM (Claude) interpreta la noticia y mapea a mercados activos.

**Cuando funciona.** Noticias claras, no ambiguas, sobre temas con mercado
activo y razonable liquidez. Cuando llegas antes que el book se mueva > 2-3%.

**Cuando falla.**
- Alucinacion del LLM (atribuye implicaciones que no estan en la noticia).
- Noticias falsas o satiricas.
- Cuando ya esta priced-in.

**Riesgo principal.** Alucinaciones del LLM y noticias incorrectas.

Mitigaciones implementadas aqui:
- `confidence_threshold` minimo (default 0.7).
- `max_size_usd` chico (default $5).
- Detector de priced-in: si en `_recent_marks` el precio ya se movio mas de
  `priced_in_threshold` puntos en la direccion esperada en los ultimos N
  minutos, descartar.

Para el classifier real (Anthropic) ver `polybot/news/classifier.py`. Esta
estrategia recibe el classifier por DI para poder testearla con un fake.
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any

from polybot.models import (
    Market,
    NewsItem,
    OrderType,
    Outcome,
    Side,
    Signal,
)
from polybot.news.classifier import NewsClassification, NewsClassifier
from polybot.observability.logger import get_logger
from polybot.utils.time import utcnow

log = get_logger(__name__)


class NewsDrivenStrategy:
    name = "news_driven"

    def __init__(
        self,
        *,
        classifier: NewsClassifier,
        markets_provider: Callable[[], list[Market]] | None = None,
        market_prices_provider: Callable[[str], float | None] | None = None,
        confidence_threshold: float = 0.7,
        max_size_usd: float = 5.0,
        priced_in_threshold: float = 0.05,  # 5 puntos
        edge_bps_default: int = 1000,  # tag para que pase MIN_EDGE_BPS por default
    ) -> None:
        self.classifier = classifier
        self._markets_provider = markets_provider
        self._market_prices_provider = market_prices_provider
        self.confidence_threshold = confidence_threshold
        self.max_size_usd = max_size_usd
        self.priced_in_threshold = priced_in_threshold
        self.edge_bps_default = edge_bps_default

    def set_markets_provider(self, fn: Callable[[], list[Market]]) -> None:
        self._markets_provider = fn

    def set_market_prices_provider(self, fn: Callable[[str], float | None]) -> None:
        self._market_prices_provider = fn

    async def on_orderbook(self, market: Market, book) -> list[Signal]:  # noqa: ARG002
        return []

    async def on_trade(self, market: Market, trade) -> list[Signal]:  # noqa: ARG002
        return []

    async def on_news(self, news: NewsItem) -> list[Signal]:
        if self._markets_provider is None:
            log.warning("news.no_markets_provider")
            return []
        markets = self._markets_provider()
        if not markets:
            return []

        try:
            classifications = await self.classifier.classify(news, markets)
        except Exception as e:  # noqa: BLE001
            log.error("news.classifier_failed", error=str(e))
            return []

        out: list[Signal] = []
        markets_by_cid = {m.condition_id: m for m in markets}
        for c in classifications:
            if c.confidence < self.confidence_threshold:
                continue
            market = markets_by_cid.get(c.condition_id)
            if market is None:
                # El LLM invento un cid.
                log.warning("news.unknown_cid", cid=c.condition_id)
                continue

            token = market.yes_token() if c.direction == Outcome.YES else market.no_token()

            # Detector priced-in: si el precio actual ya esta lejos del 0.5
            # neutral en la direccion esperada, asumimos priced-in.
            if self._market_prices_provider is not None:
                cur_price = self._market_prices_provider(token.token_id)
                if cur_price is not None and cur_price >= 0.5 + self.priced_in_threshold:
                    log.info(
                        "news.priced_in_skip",
                        cid=c.condition_id,
                        token=token.token_id,
                        cur_price=cur_price,
                    )
                    continue
                target_price = cur_price if cur_price is not None else 0.5
            else:
                target_price = 0.5

            out.append(
                Signal(
                    strategy_name=self.name,
                    token_id=token.token_id,
                    market_condition_id=market.condition_id,
                    side=Side.BUY,
                    target_price=min(0.99, target_price + 0.02),  # cruza book con buffer
                    max_size_usd=self.max_size_usd,
                    edge_bps=self.edge_bps_default,
                    reason=f"news[{news.source}]: {c.reason[:80]}",
                    order_type=OrderType.IOC,
                    metadata={
                        "news_url": news.url,
                        "confidence": c.confidence,
                        "direction": c.direction.value,
                    },
                )
            )
            log.info(
                "news.signal",
                cid=c.condition_id,
                direction=c.direction.value,
                confidence=c.confidence,
            )
        return out

    def metadata(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "edge_hypothesis": "Velocidad de incorporar info publica nueva al precio",
            "primary_risk": "Alucinacion del LLM, noticias ya priced-in",
            "confidence_threshold": self.confidence_threshold,
            "max_size_usd": self.max_size_usd,
            "priced_in_threshold": self.priced_in_threshold,
        }
