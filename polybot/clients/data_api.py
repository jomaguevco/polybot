"""Data API client — actividad publica de wallets, trades, posiciones."""
from __future__ import annotations

from typing import Any

from polybot.clients._http import HttpClient


class DataApiClient:
    def __init__(
        self,
        host: str = "https://data-api.polymarket.com",
        *,
        rate_per_sec: int = 5,
    ) -> None:
        self._http = HttpClient(host, rate_per_sec=rate_per_sec)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def get_user_activity(
        self,
        wallet: str,
        *,
        type_: str = "TRADE",
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        params = {"user": wallet, "type": type_, "limit": limit, "offset": offset}
        return await self._http.get_json("/activity", params=params)

    async def get_user_positions(self, wallet: str) -> list[dict[str, Any]]:
        return await self._http.get_json("/positions", params={"user": wallet})

    async def get_market_trades(
        self,
        condition_id: str,
        *,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        return await self._http.get_json(
            "/trades", params={"market": condition_id, "limit": limit}
        )
