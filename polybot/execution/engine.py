"""Execution engine — coordina senales -> validacion -> sizing -> orden.

Funciona en MODE=paper (PaperBroker) o MODE=live (LiveBroker).
Registra todo en audit log y persistencia.
"""
from __future__ import annotations

import asyncio
from collections.abc import Iterable
from typing import Any

from polybot.config import Settings
from polybot.data.store import Store
from polybot.execution.paper import PaperBroker
from polybot.execution.sizer import size_signal
from polybot.models import (
    Fill,
    Order,
    OrderStatus,
    OrderType,
    Orderbook,
    Outcome,
    Position,
    Side,
    Signal,
)
from polybot.observability.logger import get_logger, write_audit
from polybot.risk.kill_switch import KillSwitch
from polybot.risk.limits import Allow, Deny, RiskLimits, check_signal

log = get_logger(__name__)


class ExecutionEngine:
    """Procesa senales en orden FIFO. No bloquea — cada handle_signal es atomico."""

    def __init__(
        self,
        *,
        settings: Settings,
        store: Store,
        kill_switch: KillSwitch,
        limits: RiskLimits,
        paper_broker: PaperBroker | None = None,
        live_broker: Any | None = None,
    ) -> None:
        self.settings = settings
        self.store = store
        self.kill = kill_switch
        self.limits = limits
        self.paper = paper_broker if paper_broker is not None else PaperBroker()
        self.live = live_broker

        if settings.is_live and self.live is None:
            raise RuntimeError(
                "MODE=live requiere live_broker (ClobAuthClient). "
                "El engine no instancia el broker live por seguridad."
            )

    async def handle_signal(
        self,
        signal: Signal,
        *,
        book: Orderbook | None,
        equity_usd: float,
        positions: Iterable[Position],
        daily_pnl: float,
    ) -> Order | None:
        """Pipeline completo: risk -> sizer -> broker -> persist."""
        if self.kill.is_blocked():
            self._reject(signal, f"kill_switch_blocked: {self.kill.state.reason or self.kill.state.pause_reason}")
            return None

        decision = check_signal(
            signal,
            limits=self.limits,
            positions=positions,
            daily_pnl=daily_pnl,
            book=book,
        )
        if isinstance(decision, Deny):
            self._reject(signal, decision.reason)
            return None
        assert isinstance(decision, Allow)

        size_usd = size_signal(
            signal,
            equity_usd=equity_usd,
            max_position_per_market=self.limits.max_position_per_market,
        )
        if size_usd <= 0:
            self._reject(signal, "sizer_returned_zero")
            return None

        self.store.record_signal(signal, accepted=True)
        write_audit(
            self.settings.audit_log_path,
            "signal_accepted",
            strategy=signal.strategy_name,
            token_id=signal.token_id,
            side=signal.side.value,
            target_price=signal.target_price,
            size_usd=size_usd,
            edge_bps=signal.edge_bps,
            reason=signal.reason,
        )

        if self.settings.is_live:
            return await self._send_live(signal, size_usd=size_usd)
        return self._send_paper(signal, size_usd=size_usd, book=book)

    def _reject(self, signal: Signal, reason: str) -> None:
        self.store.record_signal(signal, accepted=False, rejection_reason=reason)
        write_audit(
            self.settings.audit_log_path,
            "signal_rejected",
            strategy=signal.strategy_name,
            token_id=signal.token_id,
            reason=reason,
        )
        log.info(
            "signal.rejected",
            strategy=signal.strategy_name,
            token_id=signal.token_id,
            reason=reason,
        )

    def _send_paper(self, signal: Signal, *, size_usd: float, book: Orderbook | None) -> Order:
        if book is None:
            raise RuntimeError("paper trading requiere orderbook actual")
        result = self.paper.place_order(
            token_id=signal.token_id,
            side=signal.side,
            price=signal.target_price,
            size_usd=size_usd,
            order_type=signal.order_type,
            book=book,
            strategy=signal.strategy_name,
        )
        self.store.upsert_order(result.order, paper=True)
        for f in result.fills:
            self.store.insert_fill(f)
            self._apply_fill_to_position(signal, f)
            write_audit(
                self.settings.audit_log_path,
                "fill",
                paper=True,
                order_id=f.order_id,
                token_id=f.token_id,
                side=f.side.value,
                price=f.price,
                size=f.size,
            )
        return result.order

    async def _send_live(self, signal: Signal, *, size_usd: float) -> Order | None:
        """Envia la orden al CLOB via LiveBroker.

        El LiveBroker se inyecta en `__init__`. Este metodo:
          - Llama al broker en thread separado (SDK es sync) para no bloquear loop.
          - Si el broker levanta `LiveBrokerFatalError` (auth/saldo), dispara
            kill_switch y NO permite mas trades en esta sesion.
          - Persiste order + fills + actualiza posiciones igual que en paper.
        """
        from polybot.execution.live import LiveBroker, LiveBrokerFatalError

        if not isinstance(self.live, LiveBroker):
            raise RuntimeError(
                "engine.live debe ser instancia de LiveBroker en MODE=live"
            )
        try:
            order, fills = await asyncio.to_thread(
                self.live.place_order, signal, size_usd=size_usd
            )
        except LiveBrokerFatalError as e:
            self.kill.trigger(f"live_fatal: {e}")
            write_audit(
                self.settings.audit_log_path,
                "live_fatal",
                strategy=signal.strategy_name,
                token_id=signal.token_id,
                error=str(e),
            )
            log.error("live.fatal", error=str(e))
            return None

        self.store.upsert_order(order, paper=False)
        for f in fills:
            self.store.insert_fill(f)
            self._apply_fill_to_position(signal, f)
            write_audit(
                self.settings.audit_log_path,
                "fill",
                paper=False,
                order_id=f.order_id,
                token_id=f.token_id,
                side=f.side.value,
                price=f.price,
                size=f.size,
                fee=f.fee,
            )
        return order

    def _apply_fill_to_position(self, signal: Signal, fill: Fill) -> None:
        """Actualiza posicion neta tras un fill. Registra realized P&L al cerrar."""
        existing = next(
            (p for p in self.store.get_positions() if p.token_id == fill.token_id),
            None,
        )
        if existing is None:
            existing = Position(
                token_id=fill.token_id,
                market_condition_id=signal.market_condition_id,
                outcome=Outcome.YES,  # determinado por el caller en realidad
                size=0.0,
                avg_price=0.0,
                realized_pnl=0.0,
            )

        new_size: float
        new_avg: float
        new_realized = existing.realized_pnl

        if fill.side == Side.BUY:
            total_cost = existing.size * existing.avg_price + fill.size * fill.price
            new_size = existing.size + fill.size
            new_avg = total_cost / new_size if new_size > 0 else 0.0
        else:  # SELL
            close_size = min(existing.size, fill.size)
            pnl = (fill.price - existing.avg_price) * close_size
            new_realized += pnl
            new_size = existing.size - fill.size
            new_avg = existing.avg_price if new_size > 0 else 0.0

        updated = Position(
            token_id=existing.token_id,
            market_condition_id=existing.market_condition_id,
            outcome=existing.outcome,
            size=new_size,
            avg_price=new_avg,
            realized_pnl=new_realized,
        )
        self.store.upsert_position(updated)
