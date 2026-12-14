"""HTTP base con rate limiting + backoff exponencial + jitter."""
from __future__ import annotations

import asyncio
import random
from collections.abc import Mapping
from typing import Any

import httpx

from polybot.observability.logger import get_logger

log = get_logger(__name__)


class RateLimiter:
    """Token bucket simple por instancia. `rate` = req/seg permitidas."""

    def __init__(self, rate: int) -> None:
        if rate <= 0:
            raise ValueError("rate debe ser > 0")
        self.rate = rate
        self._tokens = float(rate)
        self._last = asyncio.get_event_loop().time() if _has_loop() else 0.0
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            now = asyncio.get_event_loop().time()
            elapsed = now - self._last
            self._tokens = min(self.rate, self._tokens + elapsed * self.rate)
            self._last = now
            if self._tokens < 1.0:
                wait_for = (1.0 - self._tokens) / self.rate
                await asyncio.sleep(wait_for)
                self._tokens = 0.0
                self._last = asyncio.get_event_loop().time()
            else:
                self._tokens -= 1.0


def _has_loop() -> bool:
    try:
        asyncio.get_event_loop()
        return True
    except RuntimeError:
        return False


class HttpClient:
    """Cliente HTTP base con retries respetuosos.

    No reintenta:
      - 4xx (excepto 408, 429)
      - errores de auth (401, 403)
    Reintenta con backoff exponencial + jitter:
      - 408, 429, 5xx, errores de red
    Maximo 3 intentos por default.
    """

    def __init__(
        self,
        base_url: str,
        *,
        rate_per_sec: int = 5,
        timeout: float = 15.0,
        max_retries: int = 3,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._client = httpx.AsyncClient(base_url=self.base_url, timeout=timeout)
        self._limiter = RateLimiter(rate_per_sec)
        self._max_retries = max_retries

    async def aclose(self) -> None:
        await self._client.aclose()

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
        headers: Mapping[str, str] | None = None,
    ) -> httpx.Response:
        await self._limiter.acquire()
        attempt = 0
        while True:
            attempt += 1
            try:
                resp = await self._client.request(
                    method, path, params=params, json=json, headers=headers
                )
            except (httpx.NetworkError, httpx.TimeoutException) as e:
                if attempt >= self._max_retries:
                    log.error("http.network_error", path=path, error=str(e))
                    raise
                await self._sleep_backoff(attempt)
                continue

            if resp.status_code in (408, 429) or 500 <= resp.status_code < 600:
                if attempt >= self._max_retries:
                    log.error("http.giving_up", path=path, status=resp.status_code)
                    resp.raise_for_status()
                await self._sleep_backoff(attempt)
                continue

            if resp.status_code >= 400:
                log.warning(
                    "http.client_error",
                    path=path,
                    status=resp.status_code,
                    body=resp.text[:200],
                )
                resp.raise_for_status()
            return resp

    async def get_json(self, path: str, **kwargs: Any) -> Any:
        resp = await self.request("GET", path, **kwargs)
        return resp.json()

    async def post_json(self, path: str, **kwargs: Any) -> Any:
        resp = await self.request("POST", path, **kwargs)
        return resp.json()

    @staticmethod
    async def _sleep_backoff(attempt: int) -> None:
        delay = min(30.0, (2 ** attempt) * 0.1)
        delay += random.uniform(0, delay * 0.25)  # jitter
        await asyncio.sleep(delay)
