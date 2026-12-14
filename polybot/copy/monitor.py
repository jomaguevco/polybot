"""WalletMonitor — polea Data API para detectar trades nuevos de wallets target.

Para cada trade nuevo, dispara handlers async con un `Trade` enriquecido (el
campo `taker` lleva la wallet target para que la estrategia lo identifique).
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from datetime import datetime, timezone
from typing import Any

from polybot.clients.data_api import DataApiClient
from polybot.models import Side, Trade
from polybot.observability.logger import get_logger
from polybot.utils.time import utcnow

log = get_logger(__name__)

TradeHandler = Callable[[str, Trade], Awaitable[None]]  # (wallet, trade)


def _activity_to_trade(act: dict[str, Any]) -> Trade | None:
    """Convierte un activity item de Data API a Trade. Defensivo."""
    if str(act.get("type") or "").upper() != "TRADE":
        # Algunas variantes de la API no usan 'type'; toleramos.
        if "asset" not in act and "token_id" not in act:
            return None
    token_id = str(
        act.get("asset") or act.get("token_id") or act.get("tokenId") or ""
    )
    if not token_id:
        return None
    try:
        price = float(act.get("price") or act.get("prc") or 0.0)
        size = float(act.get("size") or act.get("amount") or 0.0)
    except (TypeError, ValueError):
        return None
    if price <= 0 or size <= 0:
        return None
    side_raw = str(act.get("side") or "BUY").upper()
    side = Side.BUY if side_raw.startswith("B") else Side.SELL

    ts_raw = act.get("timestamp") or act.get("ts") or act.get("blockTimestamp")
    ts: datetime
    if ts_raw is None:
        ts = utcnow()
    elif isinstance(ts_raw, (int, float)):
        ms = ts_raw if ts_raw > 1e12 else ts_raw * 1000
        ts = datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc)
    else:
        try:
            s = str(ts_raw)
            if s.isdigit():
                v = int(s)
                v = v if v > 1e12 else v * 1000
                ts = datetime.fromtimestamp(v / 1000.0, tz=timezone.utc)
            else:
                ts = datetime.fromisoformat(s.replace("Z", "+00:00"))
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=timezone.utc)
        except ValueError:
            ts = utcnow()

    return Trade(
        token_id=token_id,
        side=side,
        price=price,
        size=size,
        timestamp=ts,
        taker=str(act.get("user") or act.get("taker") or ""),
        maker=act.get("maker"),
    )


def _activity_id(act: dict[str, Any]) -> str:
    return str(
        act.get("transactionHash")
        or act.get("tx_hash")
        or act.get("hash")
        or act.get("id")
        or f"{act.get('asset')}-{act.get('timestamp')}-{act.get('size')}-{act.get('price')}"
    )


class WalletMonitor:
    def __init__(
        self,
        *,
        data_api: DataApiClient,
        wallets: Iterable[str],
        interval_sec: float = 30.0,
        max_age_seconds: float = 60.0,
    ) -> None:
        self.data_api = data_api
        self.wallets = [w.strip() for w in wallets if w.strip()]
        self.interval = interval_sec
        self.max_age_seconds = max_age_seconds
        self._handlers: list[TradeHandler] = []
        # wallet -> set of activity IDs ya vistos
        self._seen: dict[str, set[str]] = {w: set() for w in self.wallets}
        self._first_pass: dict[str, bool] = {w: True for w in self.wallets}
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def on_trade(self, handler: TradeHandler) -> None:
        self._handlers.append(handler)

    def start(self) -> None:
        if self._task is not None or not self.wallets:
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            await self._task
            self._task = None

    async def poll_once(self) -> list[tuple[str, Trade]]:
        out: list[tuple[str, Trade]] = []
        now = utcnow()
        for wallet in self.wallets:
            try:
                acts = await self.data_api.get_user_activity(
                    wallet, type_="TRADE", limit=50
                )
            except Exception as e:  # noqa: BLE001
                log.warning("wallet_monitor.fetch_failed", wallet=wallet, error=str(e))
                continue

            seen = self._seen[wallet]
            for act in acts:
                aid = _activity_id(act)
                if aid in seen:
                    continue
                seen.add(aid)
                if self._first_pass[wallet]:
                    continue
                trade = _activity_to_trade(act)
                if trade is None:
                    continue
                # Descartar trades demasiado viejos (latency control).
                age = (now - trade.timestamp).total_seconds()
                if age > self.max_age_seconds:
                    log.info(
                        "wallet_monitor.trade_too_old",
                        wallet=wallet,
                        age_sec=age,
                        token=trade.token_id,
                    )
                    continue
                out.append((wallet, trade))

            if self._first_pass[wallet]:
                self._first_pass[wallet] = False

        for wallet, trade in out:
            for h in self._handlers:
                try:
                    await h(wallet, trade)
                except Exception as e:  # noqa: BLE001
                    log.error("wallet_monitor.handler_failed", error=str(e))

        return out

    async def _run(self) -> None:
        while not self._stop.is_set():
            try:
                await self.poll_once()
            except Exception as e:  # noqa: BLE001
                log.error("wallet_monitor.loop_error", error=str(e))
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.interval)
            except asyncio.TimeoutError:
                continue
