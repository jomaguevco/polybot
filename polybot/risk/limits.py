"""Validaciones pre-trade. Funciones puras: estado actual + propuesta -> Allow|Deny."""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from polybot.models import Orderbook, Position, Side, Signal


@dataclass(frozen=True)
class Allow:
    pass


@dataclass(frozen=True)
class Deny:
    reason: str


Decision = Allow | Deny


@dataclass(frozen=True)
class RiskLimits:
    max_daily_loss: float
    max_position_per_market: float
    max_total_exposure: float
    min_edge_bps: int
    max_slippage_bps: int = 20  # no aceptar mas de 20bps de slippage al barrer book


def check_signal(
    signal: Signal,
    *,
    limits: RiskLimits,
    positions: Iterable[Position],
    daily_pnl: float,
    book: Orderbook | None,
) -> Decision:
    """Valida una senal contra los limites duros.

    Orden de checks (de mas barato a mas caro):
      1. edge >= MIN_EDGE_BPS
      2. tamano propuesto > 0
      3. P&L del dia no excede el limite
      4. limite por mercado tras agregar la propuesta
      5. exposicion total tras agregar la propuesta
      6. liquidez suficiente en el book sin slippearse > max_slippage_bps
    """
    if signal.edge_bps < limits.min_edge_bps:
        return Deny(f"edge {signal.edge_bps}bps < min {limits.min_edge_bps}bps")

    if signal.max_size_usd <= 0:
        return Deny("max_size_usd debe ser > 0")

    # daily_pnl es negativo cuando hay perdidas.
    if daily_pnl <= -abs(limits.max_daily_loss):
        return Deny(
            f"daily_pnl {daily_pnl:.2f} <= -{limits.max_daily_loss:.2f} "
            f"(limite diario alcanzado)"
        )

    pos_list = list(positions)

    # Posicion actual en el mismo token (notional aproximado).
    cur_token_pos = next((p for p in pos_list if p.token_id == signal.token_id), None)
    cur_token_notional = (
        abs(cur_token_pos.size) * (cur_token_pos.avg_price or signal.target_price)
        if cur_token_pos
        else 0.0
    )
    if signal.side == Side.BUY:
        new_token_notional = cur_token_notional + signal.max_size_usd
    else:
        # vender reduce posicion long; si no hay posicion suficiente, denegar.
        if cur_token_pos is None or cur_token_pos.size <= 0:
            return Deny("SELL sin posicion long suficiente")
        new_token_notional = max(0.0, cur_token_notional - signal.max_size_usd)

    if new_token_notional > limits.max_position_per_market:
        return Deny(
            f"posicion en mercado tras trade {new_token_notional:.2f} > "
            f"limite {limits.max_position_per_market:.2f}"
        )

    # Exposicion total.
    cur_total = sum(abs(p.size) * (p.avg_price or 0.0) for p in pos_list)
    delta = signal.max_size_usd if signal.side == Side.BUY else -signal.max_size_usd
    new_total = cur_total + delta
    if new_total > limits.max_total_exposure:
        return Deny(
            f"exposicion total tras trade {new_total:.2f} > "
            f"limite {limits.max_total_exposure:.2f}"
        )

    # Liquidez en el book.
    if book is not None:
        liq = book.liquidity_within_bps(signal.side, limits.max_slippage_bps)
        if liq < signal.max_size_usd:
            return Deny(
                f"liquidez insuficiente: {liq:.2f} USD disponible dentro de "
                f"{limits.max_slippage_bps}bps, propuesta {signal.max_size_usd:.2f}"
            )

    return Allow()
