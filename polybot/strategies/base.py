"""Strategy interface. Cada estrategia retorna una lista de Signals."""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from polybot.models import Market, NewsItem, Orderbook, Signal, Trade


class Strategy(ABC):
    name: str = "base"

    async def on_orderbook(self, market: Market, book: Orderbook) -> list[Signal]:
        return []

    async def on_trade(self, market: Market, trade: Trade) -> list[Signal]:
        return []

    async def on_news(self, news: NewsItem) -> list[Signal]:
        return []

    @abstractmethod
    def metadata(self) -> dict[str, Any]:
        """Retorna info publica de la estrategia (hipotesis, riesgos, params)."""
        ...
