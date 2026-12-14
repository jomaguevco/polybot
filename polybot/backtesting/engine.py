"""Backtest engine — replay trades historicos y reproduce estrategias.

**LIMITACIONES (importantes, lealas):**
- El orderbook se reconstruye sinteticamente alrededor del ultimo precio
  observado. Esto NO captura cancelaciones, tamanos reales por nivel, ni
  movimiento del book entre trades.
- No simula latencia: la estrategia "ve" cada trade en T+0; en live llegarias
  con T+50-200ms.
- No considera fees a menos que se pasen explicitamente.
- Tus propios fills no mueven el book sintetico (asumimos que tu tamano es
  pequeno respecto a la liquidez real).
- El P&L final asume que la posicion se "marca a market" al ultimo precio
  observado. Si el mercado resolvio durante el periodo, una variante mas
  precisa marcaria al precio de resolucion (0 o 1).

Por eso el flujo recomendado es siempre:  backtest -> paper -> live.

Un backtest con Sharpe 2 puede ser Sharpe 0.3 en live.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from polybot.backtesting.metrics import (
    calmar_ratio as _calmar,
    equity_buckets as _equity_buckets,
    win_loss_breakdown as _wl_breakdown,
)
from polybot.execution.sizer import size_signal
from polybot.execution.paper import PaperBroker
from polybot.models import (
    Fill,
    Market,
    Orderbook,
    OrderbookLevel,
    OrderStatus,
    Outcome,
    Position,
    Side,
    Signal,
    Trade,
)
from polybot.observability.logger import get_logger
from polybot.observability.metrics import (
    hit_rate as _hit_rate,
    max_drawdown as _max_drawdown,
    sharpe as _sharpe,
)
from polybot.risk.limits import RiskLimits, check_signal, Allow
from polybot.strategies.base import Strategy
from polybot.utils.time import utcnow

log = get_logger(__name__)


@dataclass
class BacktestReport:
    strategy: str
    market_condition_id: str
    starting_equity: float
    final_equity: float
    n_signals: int
    n_signals_accepted: int
    n_fills: int
    total_pnl: float
    realized_pnl: float
    unrealized_pnl: float
    hit_rate: float
    max_drawdown: float
    sharpe: float
    fills: list[Fill] = field(default_factory=list)
    equity_curve: list[tuple[datetime, float]] = field(default_factory=list)
    rejections: dict[str, int] = field(default_factory=dict)
    brier_score: float | None = None  # solo si la strategy expone model_prob
    n_brier_samples: int = 0
    calmar_ratio: float | None = None
    win_loss: dict[str, float] = field(default_factory=dict)
    daily_pnl_buckets: dict[str, dict[str, float]] = field(default_factory=dict)
    weekly_pnl_buckets: dict[str, dict[str, float]] = field(default_factory=dict)

    def summary(self) -> dict[str, Any]:
        return {
            "strategy": self.strategy,
            "market": self.market_condition_id[:14] + "..." if len(self.market_condition_id) > 14 else self.market_condition_id,
            "starting_equity": round(self.starting_equity, 2),
            "final_equity": round(self.final_equity, 2),
            "total_pnl": round(self.total_pnl, 4),
            "realized_pnl": round(self.realized_pnl, 4),
            "unrealized_pnl": round(self.unrealized_pnl, 4),
            "n_signals": self.n_signals,
            "n_signals_accepted": self.n_signals_accepted,
            "n_fills": self.n_fills,
            "hit_rate": round(self.hit_rate, 4),
            "sharpe": round(self.sharpe, 4),
            "max_drawdown": round(self.max_drawdown, 4),
            "brier_score": (
                round(self.brier_score, 4) if self.brier_score is not None else None
            ),
            "n_brier_samples": self.n_brier_samples,
            "calmar_ratio": (
                round(self.calmar_ratio, 4) if self.calmar_ratio is not None else None
            ),
            "n_wins": self.win_loss.get("n_wins", 0),
            "n_losses": self.win_loss.get("n_losses", 0),
            "avg_win_usd": round(self.win_loss.get("avg_win_usd", 0.0), 4),
            "avg_loss_usd": round(self.win_loss.get("avg_loss_usd", 0.0), 4),
            "profit_factor": (
                round(self.win_loss.get("profit_factor", 0.0), 4)
                if self.win_loss.get("profit_factor") not in (None, float("inf"))
                else self.win_loss.get("profit_factor")
            ),
            "rejections": dict(self.rejections),
        }


class BacktestEngine:
    """Replay un historial de trades sobre un solo mercado binario.

    Mantiene state interno (positions, equity_curve). Usa PaperBroker para
    matchear signals contra el book sintetico.
    """

    def __init__(
        self,
        *,
        market: Market,
        starting_equity: float = 100.0,
        risk_limits: RiskLimits | None = None,
        synthetic_size_per_level: float = 500.0,
        synthetic_levels: int = 3,
        synthetic_half_spread_bps: int = 50,
    ) -> None:
        self.market = market
        self.starting_equity = starting_equity
        self.limits = risk_limits or RiskLimits(
            max_daily_loss=1e9,
            max_position_per_market=starting_equity * 0.5,
            max_total_exposure=starting_equity * 0.9,
            min_edge_bps=0,  # backtest no aplica el filtro extra; ya lo aplica la estrategia
        )
        self.synthetic_size_per_level = synthetic_size_per_level
        self.synthetic_levels = synthetic_levels
        self.synthetic_half_spread_bps = synthetic_half_spread_bps

        self._broker = PaperBroker()
        # token_id -> ultimo precio observado
        self._last_price: dict[str, float] = {}
        # token_id -> Position
        self._positions: dict[str, Position] = {}
        # Acumuladores.
        self._fills: list[Fill] = []
        self._equity_curve: list[tuple[datetime, float]] = []
        self._rejections: dict[str, int] = {}
        self._n_signals = 0
        self._n_accepted = 0
        # Para Brier score: lista de (token_id, model_prob) recolectada de signals.
        self._brier_samples: list[tuple[str, float]] = []

    async def run(
        self,
        *,
        strategy: Strategy,
        trades: Iterable[Trade],
        resolution: dict[str, int] | None = None,
    ) -> BacktestReport:
        """Replay completo. Retorna report inmutable al final.

        `resolution`: opcional, mapping token_id -> 0 o 1 para el outcome real.
        Si no se pasa, el Brier score (cuando aplique) se calcula contra el
        ultimo precio observado redondeado (proxy de la resolucion).
        """
        valid_tokens = {t.token_id for t in self.market.tokens}

        for trade in trades:
            if trade.token_id not in valid_tokens:
                # Trade de un token que no es de este mercado.
                continue
            self._last_price[trade.token_id] = trade.price

            # Actualizar el book sintetico antes de notificar.
            book = self._build_synthetic_book(trade.token_id)

            # 1) Notificar trade.
            try:
                signals_t = await strategy.on_trade(self.market, trade)
            except Exception as e:  # noqa: BLE001
                log.error("backtest.on_trade_failed", error=str(e))
                signals_t = []

            # 2) Notificar orderbook.
            try:
                signals_b = await strategy.on_orderbook(self.market, book)
            except Exception as e:  # noqa: BLE001
                log.error("backtest.on_orderbook_failed", error=str(e))
                signals_b = []

            for signal in [*signals_t, *signals_b]:
                self._process_signal(signal, book)

            self._record_equity(trade.timestamp)

        return self._build_report(strategy, resolution=resolution)

    def _process_signal(self, signal: Signal, book: Orderbook) -> None:
        self._n_signals += 1
        # Brier sample: si la signal trae model_prob (convencion sports_model:
        # siempre prob YES), normalizamos al token al que apunta el signal.
        mp = signal.metadata.get("model_prob") if isinstance(signal.metadata, dict) else None
        if isinstance(mp, (int, float)) and 0.0 <= float(mp) <= 1.0:
            try:
                outcome = self.market.token_by_id(signal.token_id).outcome
            except ValueError:
                outcome = None
            if outcome is not None:
                prob_for_token = (
                    1.0 - float(mp) if outcome == Outcome.NO else float(mp)
                )
                self._brier_samples.append((signal.token_id, prob_for_token))
        positions = list(self._positions.values())

        # Polymarket no permite short directo: cap el SELL al tamano de la
        # posicion existente. Esto evita posiciones negativas espurias.
        if signal.side == Side.SELL:
            cur = self._positions.get(signal.token_id)
            if cur is None or cur.size <= 0:
                self._rejections["sell_without_long"] = (
                    self._rejections.get("sell_without_long", 0) + 1
                )
                return
            cap_usd = cur.size * (cur.avg_price or signal.target_price)
            if signal.max_size_usd > cap_usd:
                signal = signal.model_copy(update={"max_size_usd": cap_usd})

        # Risk check (en backtest la mayoria pasa, salvo limites de exposicion).
        decision = check_signal(
            signal,
            limits=self.limits,
            positions=positions,
            daily_pnl=0.0,  # ignoramos diario en backtest, la PnL global se ve al final
            book=book,
        )
        if not isinstance(decision, Allow):
            self._rejections[decision.reason] = self._rejections.get(decision.reason, 0) + 1
            return

        # Sizer simple: respeta max_size_usd y limite por mercado.
        size_usd = size_signal(
            signal,
            equity_usd=self._equity(),
            max_position_per_market=self.limits.max_position_per_market,
        )
        if size_usd <= 0:
            self._rejections["sizer_zero"] = self._rejections.get("sizer_zero", 0) + 1
            return

        # En backtest matcheamos contra el book SINTETICO del token de la signal,
        # no contra el de la signal generadora del trigger.
        sig_book = self._build_synthetic_book(signal.token_id)
        result = self._broker.place_order(
            token_id=signal.token_id,
            side=signal.side,
            price=signal.target_price,
            size_usd=size_usd,
            order_type=signal.order_type,
            book=sig_book,
            strategy=signal.strategy_name,
        )
        if result.order.status == OrderStatus.CANCELLED and not result.fills:
            self._rejections["unfilled_FOK"] = self._rejections.get("unfilled_FOK", 0) + 1
            return

        self._n_accepted += 1
        for f in result.fills:
            self._fills.append(f)
            self._apply_fill(signal, f)

    def _apply_fill(self, signal: Signal, fill: Fill) -> None:
        outcome = self._outcome_for_token(fill.token_id)
        existing = self._positions.get(
            fill.token_id,
            Position(
                token_id=fill.token_id,
                market_condition_id=signal.market_condition_id,
                outcome=outcome,
            ),
        )
        new_realized = existing.realized_pnl
        if fill.side == Side.BUY:
            total_cost = existing.size * existing.avg_price + fill.size * fill.price
            new_size = existing.size + fill.size
            new_avg = total_cost / new_size if new_size > 0 else 0.0
        else:
            close_size = min(existing.size, fill.size)
            new_realized += (fill.price - existing.avg_price) * close_size
            # Polymarket no permite short directo: clamp a 0.
            new_size = max(0.0, existing.size - fill.size)
            new_avg = existing.avg_price if new_size > 0 else 0.0

        self._positions[fill.token_id] = Position(
            token_id=fill.token_id,
            market_condition_id=signal.market_condition_id,
            outcome=existing.outcome,
            size=new_size,
            avg_price=new_avg,
            realized_pnl=new_realized,
        )

    def _outcome_for_token(self, token_id: str) -> Outcome:
        try:
            return self.market.token_by_id(token_id).outcome
        except ValueError:
            return Outcome.YES

    def _build_synthetic_book(self, token_id: str) -> Orderbook:
        last = self._last_price.get(token_id, 0.5)
        # Half spread en bps -> precio absoluto.
        half = max(self.market.tick_size, last * (self.synthetic_half_spread_bps / 10_000))
        bids: list[OrderbookLevel] = []
        asks: list[OrderbookLevel] = []
        for i in range(1, self.synthetic_levels + 1):
            bp = max(self.market.tick_size, last - half * i)
            ap = min(1.0 - self.market.tick_size, last + half * i)
            bids.append(OrderbookLevel(price=round(bp, 4), size=self.synthetic_size_per_level))
            asks.append(OrderbookLevel(price=round(ap, 4), size=self.synthetic_size_per_level))
        return Orderbook(
            token_id=token_id,
            timestamp=utcnow(),
            bids=tuple(bids),
            asks=tuple(asks),
        )

    def _equity(self) -> float:
        realized = sum(p.realized_pnl for p in self._positions.values())
        unrealized = sum(
            p.unrealized_pnl(self._last_price.get(p.token_id, p.avg_price))
            for p in self._positions.values()
        )
        return self.starting_equity + realized + unrealized

    def _record_equity(self, ts: datetime) -> None:
        self._equity_curve.append((ts, self._equity()))

    def _build_report(
        self,
        strategy: Strategy,
        *,
        resolution: dict[str, int] | None = None,
    ) -> BacktestReport:
        realized = sum(p.realized_pnl for p in self._positions.values())
        unrealized = sum(
            p.unrealized_pnl(self._last_price.get(p.token_id, p.avg_price))
            for p in self._positions.values()
        )
        equity_values = [v for _, v in self._equity_curve] or [self.starting_equity]
        # Returns por step (trade-to-trade).
        returns: list[float] = []
        for i in range(1, len(equity_values)):
            prev = equity_values[i - 1]
            cur = equity_values[i]
            if prev > 0:
                returns.append((cur - prev) / prev)
        # Brier score: outcomes desde resolution (preferido) o ultimo precio.
        # Si no tenemos last_price del token directamente, derivamos del token
        # complementario del market (1 - last_price del otro).
        brier: float | None = None
        n_brier = 0
        if self._brier_samples:
            squared: list[float] = []
            for token_id, prob in self._brier_samples:
                if resolution is not None and token_id in resolution:
                    out = float(resolution[token_id])
                else:
                    last = self._last_price.get(token_id)
                    if last is None:
                        for tok in self.market.tokens:
                            if tok.token_id != token_id and tok.token_id in self._last_price:
                                last = 1.0 - self._last_price[tok.token_id]
                                break
                    if last is None:
                        continue
                    out = 1.0 if last >= 0.5 else 0.0
                squared.append((prob - out) ** 2)
            if squared:
                brier = sum(squared) / len(squared)
                n_brier = len(squared)

        max_dd = _max_drawdown(equity_values)
        return BacktestReport(
            strategy=strategy.name,
            market_condition_id=self.market.condition_id,
            starting_equity=self.starting_equity,
            final_equity=equity_values[-1],
            n_signals=self._n_signals,
            n_signals_accepted=self._n_accepted,
            n_fills=len(self._fills),
            total_pnl=realized + unrealized,
            realized_pnl=realized,
            unrealized_pnl=unrealized,
            hit_rate=_hit_rate(self._fills),
            max_drawdown=max_dd,
            sharpe=_sharpe(returns),
            fills=list(self._fills),
            equity_curve=list(self._equity_curve),
            rejections=dict(self._rejections),
            brier_score=brier,
            n_brier_samples=n_brier,
            calmar_ratio=_calmar(self._equity_curve, max_dd),
            win_loss=_wl_breakdown(self._fills),
            daily_pnl_buckets=_equity_buckets(self._equity_curve, period="day"),
            weekly_pnl_buckets=_equity_buckets(self._equity_curve, period="week"),
        )
