"""Kill switch — monitor async cada 30s. Apaga el bot si se cruzan limites duros."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from polybot.observability.logger import get_logger
from polybot.risk.limits import RiskLimits

log = get_logger(__name__)


@dataclass
class KillSwitchState:
    triggered: bool = False
    reason: str | None = None
    paused: bool = False
    pause_reason: str | None = None


class KillSwitch:
    """Monitor periodico. Llama a `daily_pnl_fn()` cada `interval_sec` segundos.

    Acciones:
      - Si daily_pnl <= -max_daily_loss: trigger() — set flag, log, llama a `on_trigger`.
      - Si reconciliacion detecta drift (set externamente con `pause()`): pausa
        nuevas senales pero no cierra el bot (recuperable con resume()).

    El engine debe consultar `is_blocked()` antes de cada trade.
    """

    def __init__(
        self,
        *,
        limits: RiskLimits,
        daily_pnl_fn: Callable[[], float],
        on_trigger: Callable[[str], Awaitable[None]] | None = None,
        interval_sec: float = 30.0,
    ) -> None:
        self.limits = limits
        self._daily_pnl_fn = daily_pnl_fn
        self._on_trigger = on_trigger
        self._interval = interval_sec
        self.state = KillSwitchState()
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def is_blocked(self) -> bool:
        return self.state.triggered or self.state.paused

    def trigger(self, reason: str) -> None:
        if self.state.triggered:
            return
        self.state.triggered = True
        self.state.reason = reason
        log.error("kill_switch.triggered", reason=reason)

    def pause(self, reason: str) -> None:
        self.state.paused = True
        self.state.pause_reason = reason
        log.warning("kill_switch.paused", reason=reason)

    def resume(self) -> None:
        self.state.paused = False
        self.state.pause_reason = None
        log.info("kill_switch.resumed")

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
        while not self._stop.is_set():
            try:
                pnl = self._daily_pnl_fn()
                if pnl <= -abs(self.limits.max_daily_loss):
                    reason = (
                        f"daily_pnl {pnl:.2f} <= -{self.limits.max_daily_loss:.2f}"
                    )
                    self.trigger(reason)
                    if self._on_trigger:
                        await self._on_trigger(reason)
            except Exception as e:  # noqa: BLE001
                log.error("kill_switch.check_failed", error=str(e))
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self._interval)
            except asyncio.TimeoutError:
                continue
