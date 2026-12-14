"""News collector — polea feeds RSS y dispara handlers.

Usa `feedparser` (lazy import). Mantiene un set de URLs ya vistas para evitar
disparar el mismo item dos veces.
"""
from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Awaitable, Callable, Iterable
from typing import Any

from polybot.models import NewsItem
from polybot.observability.logger import get_logger
from polybot.utils.time import utcnow

log = get_logger(__name__)

NewsHandler = Callable[[NewsItem], Awaitable[None]]


def _entry_id(entry: Any) -> str:
    """Hash estable para deduplicar entries de un feed."""
    raw = (
        getattr(entry, "id", None)
        or getattr(entry, "link", None)
        or getattr(entry, "title", None)
        or ""
    )
    return hashlib.sha256(str(raw).encode("utf-8")).hexdigest()


def _entry_to_news(entry: Any, source: str) -> NewsItem | None:
    title = getattr(entry, "title", None)
    if not title:
        return None
    link = getattr(entry, "link", "") or ""
    body = (
        getattr(entry, "summary", None)
        or getattr(entry, "description", None)
        or ""
    )
    published = (
        getattr(entry, "published_parsed", None)
        or getattr(entry, "updated_parsed", None)
    )
    if published is not None:
        from datetime import datetime, timezone
        from time import struct_time
        if isinstance(published, struct_time):
            ts = datetime(
                *published[:6], tzinfo=timezone.utc
            )
        else:
            ts = utcnow()
    else:
        ts = utcnow()
    return NewsItem(
        source=source,
        title=str(title),
        url=str(link),
        body=str(body),
        published_at=ts,
    )


class NewsCollector:
    """Polea N feeds cada `interval_sec` segundos, dispara handlers async."""

    def __init__(
        self,
        *,
        feeds: Iterable[str],
        interval_sec: float = 60.0,
    ) -> None:
        self.feeds = list(feeds)
        self.interval = interval_sec
        self._handlers: list[NewsHandler] = []
        self._seen: set[str] = set()
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._first_pass = True

    def on_news(self, handler: NewsHandler) -> None:
        self._handlers.append(handler)

    def start(self) -> None:
        if self._task is not None:
            return
        if not self.feeds:
            log.warning("news_collector.no_feeds_configured")
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            await self._task
            self._task = None

    async def poll_once(self) -> list[NewsItem]:
        """Una pasada: poll todos los feeds, retorna los items nuevos."""
        try:
            import feedparser
        except ImportError:
            log.error("news_collector.feedparser_missing — pip install feedparser")
            return []

        new_items: list[NewsItem] = []

        def _fetch_one(url: str) -> list[NewsItem]:
            out: list[NewsItem] = []
            try:
                parsed = feedparser.parse(url)
            except Exception as e:  # noqa: BLE001
                log.warning("news_collector.parse_failed", url=url, error=str(e))
                return out
            for entry in getattr(parsed, "entries", []):
                eid = _entry_id(entry)
                if eid in self._seen:
                    continue
                self._seen.add(eid)
                # En la primera pasada NO disparamos: solo poblamos el set
                # para evitar inundar al strategist con todo el historico.
                if self._first_pass:
                    continue
                item = _entry_to_news(entry, source=url)
                if item is not None:
                    out.append(item)
            return out

        for url in self.feeds:
            new_items.extend(await asyncio.to_thread(_fetch_one, url))

        if self._first_pass:
            self._first_pass = False
            log.info("news_collector.first_pass_seeded", n_seen=len(self._seen))
            return []

        for item in new_items:
            for h in self._handlers:
                try:
                    await h(item)
                except Exception as e:  # noqa: BLE001
                    log.error("news_collector.handler_failed", error=str(e))

        return new_items

    async def _run(self) -> None:
        while not self._stop.is_set():
            try:
                await self.poll_once()
            except Exception as e:  # noqa: BLE001
                log.error("news_collector.loop_error", error=str(e))
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.interval)
            except asyncio.TimeoutError:
                continue
