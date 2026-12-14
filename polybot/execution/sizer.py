"""Sizing — Kelly fraccionado (0.25 Kelly default), acotado por limites duros."""
from __future__ import annotations

from polybot.models import Signal


def kelly_fraction(prob: float, price: float) -> float:
    """Kelly clasico para apuesta binaria con payoff 1.

    f* = (b*p - q) / b  donde b = (1 - price) / price (odds netas si compras YES a `price`).
    Limita a [0, 1].
    """
    if not (0.0 < price < 1.0):
        return 0.0
    if not (0.0 <= prob <= 1.0):
        return 0.0
    b = (1.0 - price) / price
    q = 1.0 - prob
    f = (b * prob - q) / b if b > 0 else 0.0
    return max(0.0, min(1.0, f))


def size_signal(
    signal: Signal,
    *,
    equity_usd: float,
    fraction_of_kelly: float = 0.25,
    max_position_per_market: float = 40.0,
    estimated_prob: float | None = None,
) -> float:
    """Devuelve el tamano (en USD) recomendado para una senal.

    - Edge estimado se traduce en una probabilidad: si el LLM/modelo ya pasa una
      `estimated_prob`, la usamos. Si no, derivamos prob ~ price + edge.
    - Aplicamos Kelly fraccionado.
    - Acotamos por:
        a) `signal.max_size_usd` (lo que la estrategia pidio),
        b) `max_position_per_market` (limite duro de risk),
        c) `equity_usd * 0.5` (no apostar mas del 50% del bankroll en un solo trade,
           red de seguridad sobre Kelly).
    """
    if equity_usd <= 0:
        return 0.0
    if estimated_prob is None:
        # Derivacion conservadora: la senal cree que el precio justo es target +/- edge.
        # Para un BUY: prob_real ~ price + edge_bps/10_000.
        edge = signal.edge_bps / 10_000.0
        if signal.side.value == "BUY":
            estimated_prob = min(0.99, signal.target_price + edge)
        else:
            estimated_prob = max(0.01, 1.0 - (signal.target_price - edge))

    f = kelly_fraction(estimated_prob, signal.target_price) * fraction_of_kelly
    raw = f * equity_usd
    capped = min(raw, signal.max_size_usd, max_position_per_market, equity_usd * 0.5)
    return max(0.0, capped)
