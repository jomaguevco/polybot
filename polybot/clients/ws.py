"""WebSocket manager — async, reconnect con backoff exponencial.

Soporta canales `market` (publico) y `user` (autenticado, futuro).
Despacha eventos a handlers registrados.
"""
from __future__ import annotations

import asyncio
import json
import random
from collections.abc import Awaitable, Callable
from typing import Any

import websockets
from websockets.exceptions import ConnectionClosed

from polybot.observability.logger import get_logger

log = get_logger(__name__)

Handler = Callable[[dict[str, Any]], Awaitable[None]]

DEFAULT_WS_BASE = "wss://ws-subscriptions-clob.polymarket.com/ws"


class WsClient:
    def __init__(
        self,
        url: str = DEFAULT_WS_BASE,
        *,
        max_backoff: float = 60.0,
    ) -> None:
        self.url = url
        self._handlers: dict[str, list[Handler]] = {}
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._subs: list[dict[str, Any]] = []
        self._max_backoff = max_backoff

    def on(self, event_type: str, handler: Handler) -> None:
        self._handlers.setdefault(event_type, []).append(handler)

    def subscribe(self, sub: dict[str, Any]) -> None:
        """Encola una suscripcion (se enviara al conectar/reconectar)."""
        self._subs.append(sub)

    def start(self) -> None:
        if self._task is not None:
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            await self._task
            self._task = None

    async def _run(self) -> None:
        attempt = 0
        while not self._stop.is_set():
            try:
                async with websockets.connect(self.url, ping_interval=20, ping_timeout=20) as ws:
                    log.info("ws.connected", url=self.url)
                    attempt = 0
                    for sub in self._subs:
                        await ws.send(json.dumps(sub))
                    while not self._stop.is_set():
                        msg = await ws.recv()
                        await self._dispatch(msg)
            except ConnectionClosed as e:
                log.warning("ws.closed", code=e.code, reason=str(e.reason))
            except Exception as e:  # noqa: BLE001
                log.warning("ws.error", error=str(e))
            if self._stop.is_set():
                break
            attempt += 1
            delay = min(self._max_backoff, (2 ** attempt) * 0.5)
            delay += random.uniform(0, delay * 0.25)
            await asyncio.sleep(delay)

    async def _dispatch(self, raw: str | bytes) -> None:
        try:
            payload = json.loads(raw)
        except (ValueError, TypeError):
            log.warning("ws.bad_payload", raw=str(raw)[:200])
            return
        if isinstance(payload, list):
            for ev in payload:
                await self._dispatch_one(ev)
        else:
            await self._dispatch_one(payload)

    async def _dispatch_one(self, ev: dict[str, Any]) -> None:
        et = ev.get("event_type") or ev.get("type") or ""
        for h in self._handlers.get(et, []):
            try:
                await h(ev)
            except Exception as e:  # noqa: BLE001
                log.error("ws.handler_failed", event_type=et, error=str(e))
        for h in self._handlers.get("*", []):
            try:
                await h(ev)
            except Exception as e:  # noqa: BLE001
                log.error("ws.handler_failed", event_type="*", error=str(e))
