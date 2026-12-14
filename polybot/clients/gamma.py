"""Gamma API client — metadata de mercados/eventos. No requiere auth."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from polybot.clients._http import HttpClient
from polybot.models import Market, Outcome, Token
from polybot.observability.logger import get_logger

log = get_logger(__name__)


class GammaClient:
    def __init__(
        self,
        host: str = "https://gamma-api.polymarket.com",
        *,
        rate_per_sec: int = 5,
    ) -> None:
        self._http = HttpClient(host, rate_per_sec=rate_per_sec)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def get_markets(
        self,
        *,
        active: bool | None = True,
        closed: bool | None = False,
        limit: int = 100,
        offset: int = 0,
        order: str | None = None,
    ) -> list[Market]:
        params: dict[str, Any] = {"limit": limit, "offset": offset}
        if active is not None:
            params["active"] = str(active).lower()
        if closed is not None:
            params["closed"] = str(closed).lower()
        if order:
            params["order"] = order
        data = await self._http.get_json("/markets", params=params)
        return [_parse_market(m) for m in data if _looks_like_market(m)]

    async def get_market(self, condition_id: str) -> Market:
        data = await self._http.get_json("/markets", params={"condition_ids": condition_id})
        if not data:
            raise ValueError(f"market {condition_id} no encontrado")
        return _parse_market(data[0])

    async def get_events(
        self,
        *,
        active: bool | None = True,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"limit": limit, "offset": offset}
        if active is not None:
            params["active"] = str(active).lower()
        return await self._http.get_json("/events", params=params)


def _looks_like_market(m: dict[str, Any]) -> bool:
    return bool(m.get("conditionId") or m.get("condition_id"))


def _parse_market(m: dict[str, Any]) -> Market:
    """Tolera el variado schema de Gamma (camelCase, snake_case, JSON-stringified)."""
    import json

    cid = m.get("conditionId") or m.get("condition_id") or ""
    question = m.get("question") or m.get("title") or ""

    end = m.get("endDate") or m.get("end_date_iso") or m.get("end_date")
    end_dt: datetime | None = None
    if end:
        try:
            end_dt = datetime.fromisoformat(str(end).replace("Z", "+00:00"))
        except ValueError:
            end_dt = None

    raw_token_ids = m.get("clobTokenIds") or m.get("clob_token_ids") or []
    raw_outcomes = m.get("outcomes") or ["Yes", "No"]
    raw_prices = m.get("outcomePrices") or m.get("outcome_prices") or []
    if isinstance(raw_token_ids, str):
        try:
            raw_token_ids = json.loads(raw_token_ids)
        except (ValueError, TypeError):
            raw_token_ids = []
    if isinstance(raw_outcomes, str):
        try:
            raw_outcomes = json.loads(raw_outcomes)
        except (ValueError, TypeError):
            raw_outcomes = ["Yes", "No"]
    if isinstance(raw_prices, str):
        try:
            raw_prices = json.loads(raw_prices)
        except (ValueError, TypeError):
            raw_prices = []

    tokens: list[Token] = []
    for i, tid in enumerate(raw_token_ids[:2]):
        outcome_str = (raw_outcomes[i] if i < len(raw_outcomes) else f"#{i}").upper()
        outcome = Outcome.YES if outcome_str.startswith("Y") else Outcome.NO
        price = None
        if i < len(raw_prices):
            try:
                price = float(raw_prices[i])
            except (TypeError, ValueError):
                price = None
        tokens.append(Token(token_id=str(tid), outcome=outcome, price=price))

    if len(tokens) < 2:
        # Fallback para markets sin token ids (no tradeables, pero metadata existe)
        tokens = [
            Token(token_id=f"{cid}-yes", outcome=Outcome.YES),
            Token(token_id=f"{cid}-no", outcome=Outcome.NO),
        ]

    return Market(
        condition_id=cid,
        question=question,
        end_date=end_dt,
        tokens=tuple(tokens[:2]),
        tick_size=float(m.get("orderPriceMinTickSize") or m.get("tickSize") or 0.01),
        neg_risk=bool(m.get("negRisk") or m.get("neg_risk") or False),
        liquidity=float(m.get("liquidity") or m.get("liquidityNum") or 0.0),
        volume=float(m.get("volume") or m.get("volumeNum") or 0.0),
        closed=bool(m.get("closed") or False),
        active=bool(m.get("active", True)),
    )
