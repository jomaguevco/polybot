"""Walk-forward validation: divide trades en N folds temporales y evalua OOS.

Para estrategias sin training explicito (las nuestras hoy), el walk-forward
sirve para detectar **inestabilidad temporal del edge**: si el Sharpe es 2 en
2026-Q1 y -0.5 en 2026-Q2, el modelo o el edge no es robusto.

Para estrategias con training (futuras), `strategy_factory(in_sample_trades)`
permite re-fittear el modelo en cada fold con solo la data anterior.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from statistics import mean

from polybot.backtesting.engine import BacktestEngine, BacktestReport
from polybot.models import Market, Trade
from polybot.strategies.base import Strategy


@dataclass
class WalkForwardReport:
    n_folds: int
    fold_reports: list[BacktestReport] = field(default_factory=list)
    avg_sharpe: float = 0.0
    avg_total_pnl: float = 0.0
    avg_max_drawdown: float = 0.0
    n_folds_positive: int = 0  # folds con total_pnl > 0
    n_folds_negative: int = 0
    is_consistent: bool = False  # heuristica: > 60% de folds positivos

    def summary(self) -> dict:
        return {
            "n_folds": self.n_folds,
            "avg_sharpe": round(self.avg_sharpe, 4),
            "avg_total_pnl": round(self.avg_total_pnl, 4),
            "avg_max_drawdown": round(self.avg_max_drawdown, 4),
            "n_folds_positive": self.n_folds_positive,
            "n_folds_negative": self.n_folds_negative,
            "is_consistent": self.is_consistent,
            "fold_pnls": [round(r.total_pnl, 4) for r in self.fold_reports],
            "fold_sharpes": [round(r.sharpe, 4) for r in self.fold_reports],
        }


def split_trades_by_folds(trades: list[Trade], n_folds: int) -> list[list[Trade]]:
    """Divide la lista en N segmentos temporales secuenciales aprox iguales.

    Asume que `trades` ya viene ordenada por timestamp (load_trades_from_jsonl
    lo garantiza).
    """
    if n_folds <= 0:
        raise ValueError("n_folds debe ser > 0")
    if not trades:
        return [[] for _ in range(n_folds)]
    n = len(trades)
    fold_size = max(1, n // n_folds)
    folds: list[list[Trade]] = []
    for i in range(n_folds):
        start = i * fold_size
        # Ultimo fold absorbe el resto.
        end = n if i == n_folds - 1 else min(n, (i + 1) * fold_size)
        folds.append(trades[start:end])
    return folds


async def walk_forward(
    *,
    market: Market,
    trades: Iterable[Trade],
    strategy_factory: Callable[[], Strategy],
    n_folds: int = 5,
    starting_equity: float = 100.0,
) -> WalkForwardReport:
    """Para cada fold, instancia una strategy fresca (via factory) y la evalua
    OOS contra esos trades. No re-entrena (las strategies actuales no entrenan).
    """
    trade_list = list(trades)
    folds = split_trades_by_folds(trade_list, n_folds)

    reports: list[BacktestReport] = []
    for fold_trades in folds:
        if not fold_trades:
            continue
        strat = strategy_factory()
        engine = BacktestEngine(market=market, starting_equity=starting_equity)
        report = await engine.run(strategy=strat, trades=fold_trades)
        reports.append(report)

    if not reports:
        return WalkForwardReport(n_folds=0)

    avg_sharpe = mean(r.sharpe for r in reports)
    avg_pnl = mean(r.total_pnl for r in reports)
    avg_dd = mean(r.max_drawdown for r in reports)
    n_pos = sum(1 for r in reports if r.total_pnl > 0)
    n_neg = sum(1 for r in reports if r.total_pnl < 0)
    consistent = (n_pos / len(reports)) >= 0.6

    return WalkForwardReport(
        n_folds=len(reports),
        fold_reports=reports,
        avg_sharpe=avg_sharpe,
        avg_total_pnl=avg_pnl,
        avg_max_drawdown=avg_dd,
        n_folds_positive=n_pos,
        n_folds_negative=n_neg,
        is_consistent=consistent,
    )
