"""Paper-trading runner: polea books, dispara estrategias, despacha al engine.

Diseno minimal pero correcto:
  - Selecciona mercados activos por liquidez (o pasados por CLI).
  - Cada `tick_seconds` polea el orderbook de cada token via REST.
  - Pasa el book a cada estrategia activa.
  - Las signals resultantes pasan por el ExecutionEngine.
  - Cada `metrics_seconds` persiste un MetricsSnapshot.
  - Loop hasta `duration_min` o ctrl-c o kill_switch.

No usa WebSocket en Fase 2 — REST poll es suficiente para validar logica.
WS llega cuando salgamos a live.
"""
from __future__ import annotations

import asyncio
import signal as _signal
from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any

from polybot.clients.clob import ClobReadClient
from polybot.clients.data_api import DataApiClient
from polybot.clients.gamma import GammaClient
from polybot.clients.ws import WsClient
from polybot.clients.ws_market import (
    apply_price_change,
    market_subscribe_message,
    parse_book_message,
    parse_last_trade_price,
)
from polybot.clients.ws_user import (
    fill_dedup_key,
    parse_user_order_update,
    parse_user_trade,
    user_subscribe_message,
)
from polybot.config import Settings
from polybot.copy.monitor import WalletMonitor
from polybot.data.store import Store
from polybot.execution.engine import ExecutionEngine
from polybot.models import Market, NewsItem, Orderbook, Position, Trade
from polybot.news.collector import NewsCollector
from polybot.observability.logger import get_logger, write_audit
from polybot.observability.metrics import (
    daily_pnl as _daily_pnl,
    snapshot as _snapshot,
)
from polybot.risk.kill_switch import KillSwitch
from polybot.risk.limits import RiskLimits
from polybot.strategies.base import Strategy
from polybot.strategies.copy_trade import CopyTradeStrategy
from polybot.strategies.market_making import MarketMakingStrategy
from polybot.strategies.news_driven import NewsDrivenStrategy
from polybot.utils.time import start_of_utc_day, utcnow

log = get_logger(__name__)


def build_strategies(settings: Settings) -> list[Strategy]:
    """Construye estrategias segun flags ENABLE_* de Settings.

    Para `news_driven` y `sports_model` se necesita inyectar dependencias
    externas (classifier / model) — esto retorna placeholders y debe
    completarse con `wire_news_strategy()` / providers de sports separadamente.
    Usa `wire_runtime()` para el pipeline completo.
    """
    strategies: list[Strategy] = []
    if settings.enable_arbitrage:
        from polybot.strategies.arbitrage import ArbitrageStrategy

        strategies.append(
            ArbitrageStrategy(
                min_edge_bps=settings.min_edge_bps,
                max_per_leg_usd=settings.max_position_per_market,
            )
        )
    if settings.enable_market_making:
        strategies.append(
            MarketMakingStrategy(
                min_edge_bps=settings.min_edge_bps,
                max_inventory_usd=settings.max_position_per_market,
            )
        )
    if settings.enable_copy_trade:
        wallets = settings.copy_target_wallets_list()
        if not wallets:
            log.warning("build_strategies.copy_trade_no_wallets — skipping")
        else:
            strategies.append(CopyTradeStrategy(target_wallets=wallets))
    return strategies


def wire_news_strategy(settings: Settings) -> NewsDrivenStrategy | None:
    """Construye NewsDrivenStrategy con classifier real (requiere ANTHROPIC_API_KEY)."""
    if not settings.enable_news:
        return None
    if not settings.anthropic_api_key:
        log.warning("wire_news.no_api_key — strategy disabled")
        return None
    from polybot.news.classifier import AnthropicNewsClassifier

    try:
        classifier = AnthropicNewsClassifier(api_key=settings.anthropic_api_key)
    except RuntimeError as e:
        log.warning("wire_news.classifier_init_failed", error=str(e))
        return None
    return NewsDrivenStrategy(
        classifier=classifier,
        max_size_usd=min(5.0, settings.max_position_per_market),
    )


class PaperRunner:
    def __init__(
        self,
        *,
        settings: Settings,
        store: Store,
        engine: ExecutionEngine,
        kill_switch: KillSwitch,
        gamma: GammaClient,
        clob: ClobReadClient,
        strategies: list[Strategy],
        markets: list[Market],
        tick_seconds: float = 5.0,
        metrics_seconds: float = 60.0,
        ws: WsClient | None = None,
        news_strategy: NewsDrivenStrategy | None = None,
        news_collector: NewsCollector | None = None,
        wallet_monitor: WalletMonitor | None = None,
        user_ws_creds: dict[str, str] | None = None,
    ) -> None:
        self.settings = settings
        self.store = store
        self.engine = engine
        self.kill = kill_switch
        self.gamma = gamma
        self.clob = clob
        self.strategies = strategies
        self.markets = markets
        self.tick_seconds = tick_seconds
        self.metrics_seconds = metrics_seconds
        self.ws = ws
        self.news_strategy = news_strategy
        self.news_collector = news_collector
        self.wallet_monitor = wallet_monitor
        self.user_ws_creds = user_ws_creds
        self._fill_dedup: set[str] = set()
        self._stop = asyncio.Event()
        # Mark prices conocidos para calcular pnl no-realizado.
        self._marks: dict[str, float] = {}
        # Cache del ultimo orderbook por token (poblado por WS o REST).
        self._book_cache: dict[str, Orderbook] = {}
        # token_id -> Market lookup.
        self._market_by_token: dict[str, Market] = {
            tok.token_id: m for m in markets for tok in m.tokens
        }
        # Si la news_strategy esta enchufada, inyectamos providers.
        if self.news_strategy is not None:
            self.news_strategy.set_markets_provider(lambda: self.markets)
            self.news_strategy.set_market_prices_provider(
                lambda tid: self._marks.get(tid)
            )
            # Tambien la incluimos en la lista para que se notifique on_news.
            if self.news_strategy not in self.strategies:
                self.strategies.append(self.news_strategy)

    def request_stop(self) -> None:
        self._stop.set()

    async def run(self, *, duration_min: int = 0) -> None:
        """Loop principal. Si duration_min <= 0, corre hasta stop o kill_switch."""
        deadline: datetime | None = None
        if duration_min > 0:
            deadline = utcnow() + timedelta(minutes=duration_min)

        last_metrics_at = utcnow() - timedelta(seconds=self.metrics_seconds)

        log.info(
            "paper_runner.started",
            n_markets=len(self.markets),
            n_strategies=len(self.strategies),
            tick_s=self.tick_seconds,
            ws=self.ws is not None,
            duration_min=duration_min,
        )
        write_audit(
            self.settings.audit_log_path,
            "runner_started",
            mode=self.settings.mode.value,
            strategies=[s.name for s in self.strategies],
            markets=[m.condition_id for m in self.markets],
            ws=self.ws is not None,
        )

        if self.ws is not None:
            self._setup_ws()
        self._setup_aux_loops()

        try:
            while not self._stop.is_set():
                if deadline and utcnow() >= deadline:
                    log.info("paper_runner.deadline_reached")
                    break
                if self.kill.state.triggered:
                    log.warning("paper_runner.kill_switch_triggered_exiting")
                    break

                await self._tick()

                if (utcnow() - last_metrics_at).total_seconds() >= self.metrics_seconds:
                    self._record_metrics()
                    last_metrics_at = utcnow()

                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=self.tick_seconds)
                except asyncio.TimeoutError:
                    pass
        finally:
            if self.ws is not None:
                try:
                    await self.ws.stop()
                except Exception as e:  # noqa: BLE001
                    log.warning("paper_runner.ws_stop_failed", error=str(e))
            if self.news_collector is not None:
                try:
                    await self.news_collector.stop()
                except Exception as e:  # noqa: BLE001
                    log.warning("paper_runner.news_stop_failed", error=str(e))
            if self.wallet_monitor is not None:
                try:
                    await self.wallet_monitor.stop()
                except Exception as e:  # noqa: BLE001
                    log.warning("paper_runner.wallet_stop_failed", error=str(e))
            # Snapshot final.
            self._record_metrics()
            write_audit(
                self.settings.audit_log_path,
                "runner_stopped",
                kill_triggered=self.kill.state.triggered,
            )
            log.info("paper_runner.stopped")

    def _setup_aux_loops(self) -> None:
        """Conecta NewsCollector y WalletMonitor al pipeline si estan configurados."""
        if self.news_collector is not None and self.news_strategy is not None:
            self.news_collector.on_news(self._handle_news_item)
            self.news_collector.start()
            log.info("paper_runner.news_collector_started")

        if self.wallet_monitor is not None:
            self.wallet_monitor.on_trade(self._handle_external_trade)
            self.wallet_monitor.start()
            log.info("paper_runner.wallet_monitor_started")

    async def _handle_news_item(self, item: NewsItem) -> None:
        if self.news_strategy is None:
            return
        if self.kill.is_blocked():
            return
        try:
            signals = await self.news_strategy.on_news(item)
        except Exception as e:  # noqa: BLE001
            log.error("paper_runner.news_strategy_failed", error=str(e))
            return
        positions = self.store.get_positions()
        equity = self._equity(positions)
        pnl = _daily_pnl(self.store.get_fills(since=start_of_utc_day()), positions, self._marks)
        for sig in signals:
            book = await self._ensure_book(sig.token_id)
            await self.engine.handle_signal(
                sig,
                book=book,
                equity_usd=equity,
                positions=positions,
                daily_pnl=pnl,
            )

    async def _handle_external_trade(self, wallet: str, trade: Trade) -> None:  # noqa: ARG002
        """Recibe trades del WalletMonitor y los pasa a la CopyTradeStrategy."""
        if self.kill.is_blocked():
            return
        market = self._market_by_token.get(trade.token_id)
        if market is None:
            log.info("paper_runner.copy_unknown_token", token=trade.token_id)
            return
        positions = self.store.get_positions()
        equity = self._equity(positions)
        pnl = _daily_pnl(self.store.get_fills(since=start_of_utc_day()), positions, self._marks)
        for strat in self.strategies:
            if not isinstance(strat, CopyTradeStrategy):
                continue
            try:
                signals = await strat.on_trade(market, trade)
            except Exception as e:  # noqa: BLE001
                log.error("paper_runner.copy_strategy_failed", error=str(e))
                continue
            for sig in signals:
                book = await self._ensure_book(sig.token_id)
                await self.engine.handle_signal(
                    sig,
                    book=book,
                    equity_usd=equity,
                    positions=positions,
                    daily_pnl=pnl,
                )

    def _setup_ws(self) -> None:
        """Suscribe al canal market (y user, si hay creds) y registra handlers."""
        if self.ws is None:
            return
        token_ids = [tok.token_id for m in self.markets for tok in m.tokens]
        self.ws.subscribe(market_subscribe_message(token_ids))
        self.ws.on("book", self._handle_ws_book)
        self.ws.on("price_change", self._handle_ws_price_change)
        self.ws.on("last_trade_price", self._handle_ws_last_trade_price)

        if self.user_ws_creds is not None:
            self.ws.subscribe(
                user_subscribe_message(
                    api_key=self.user_ws_creds.get("api_key", ""),
                    secret=self.user_ws_creds.get("api_secret", ""),
                    passphrase=self.user_ws_creds.get("api_passphrase", ""),
                    markets=[m.condition_id for m in self.markets],
                )
            )
            self.ws.on("trade", self._handle_user_trade)
            self.ws.on("order", self._handle_user_order)
            log.info("paper_runner.ws_user_subscribed")

        self.ws.start()
        log.info(
            "paper_runner.ws_subscribed",
            n_tokens=len(token_ids),
            user_channel=self.user_ws_creds is not None,
        )

    async def _handle_user_trade(self, msg: dict) -> None:
        fill = parse_user_trade(msg)
        if fill is None:
            return
        key = fill_dedup_key(fill)
        if key in self._fill_dedup:
            return
        self._fill_dedup.add(key)
        self.store.insert_fill(fill)
        write_audit(
            self.settings.audit_log_path,
            "ws_user_fill",
            order_id=fill.order_id,
            token_id=fill.token_id,
            side=fill.side.value,
            price=fill.price,
            size=fill.size,
        )
        log.info(
            "paper_runner.ws_user_fill",
            order_id=fill.order_id,
            price=fill.price,
            size=fill.size,
        )

    async def _handle_user_order(self, msg: dict) -> None:
        upd = parse_user_order_update(msg)
        if upd is None:
            return
        # Reflejar el cambio en el store si tenemos la orden.
        opens = {o.id: o for o in self.store.get_open_orders()}
        order = opens.get(upd["order_id"])
        if order is None:
            log.info("paper_runner.ws_user_order_unknown", order_id=upd["order_id"])
            return
        from polybot.models import Order

        new_order = Order(
            **{
                **order.model_dump(),
                "status": upd["status"],
                "filled_size": max(order.filled_size, upd["filled_size"]),
            }
        )
        self.store.upsert_order(new_order, paper=False)
        log.info(
            "paper_runner.ws_user_order_update",
            order_id=upd["order_id"],
            status=upd["status"].value,
        )

    async def _handle_ws_book(self, msg: dict) -> None:
        book = parse_book_message(msg)
        if book is None:
            return
        await self._on_book_update(book)

    async def _handle_ws_price_change(self, msg: dict) -> None:
        token_id = str(msg.get("asset_id") or "")
        if not token_id or token_id not in self._book_cache:
            # Sin snapshot previo no podemos aplicar diff; ignoramos.
            return
        new_book = apply_price_change(self._book_cache[token_id], msg)
        if new_book is None:
            return
        await self._on_book_update(new_book)

    async def _handle_ws_last_trade_price(self, msg: dict) -> None:
        # Este evento solo actualiza el mark; no genera dispatch sobre book.
        from polybot.clients.ws_market import parse_last_trade_price as _ptp

        trade = _ptp(msg)
        if trade is None:
            return
        self._marks[trade.token_id] = trade.price
        market = self._market_by_token.get(trade.token_id)
        if market is None:
            return
        # Notificar a las estrategias que reaccionen a trades.
        positions = self.store.get_positions()
        equity = self._equity(positions)
        pnl = _daily_pnl(self.store.get_fills(since=start_of_utc_day()), positions, self._marks)
        for strat in self.strategies:
            try:
                signals = await strat.on_trade(market, trade)
            except Exception as e:  # noqa: BLE001
                log.error("paper_runner.strategy_on_trade_failed", strategy=strat.name, error=str(e))
                continue
            book = self._book_cache.get(trade.token_id)
            for sig in signals:
                await self.engine.handle_signal(
                    sig,
                    book=book,
                    equity_usd=equity,
                    positions=positions,
                    daily_pnl=pnl,
                )

    async def _on_book_update(self, book: Orderbook) -> None:
        """Punto de entrada comun (WS o REST) cuando llega un orderbook nuevo."""
        self._book_cache[book.token_id] = book
        if book.midpoint is not None:
            self._marks[book.token_id] = book.midpoint
        market = self._market_by_token.get(book.token_id)
        if market is None:
            return
        await self._dispatch(market, book)

    async def _ensure_book(self, token_id: str) -> Orderbook | None:
        """Devuelve un book fresco para `token_id`. Si no esta en cache, lo trae."""
        book = self._book_cache.get(token_id)
        if book is not None:
            return book
        try:
            book = await self.clob.get_orderbook(token_id)
        except Exception as e:  # noqa: BLE001
            log.warning("paper_runner.book_on_demand_failed", token=token_id, error=str(e))
            return None
        self._book_cache[token_id] = book
        if book.midpoint is not None:
            self._marks[token_id] = book.midpoint
        return book

    async def _tick(self) -> None:
        if self.kill.is_blocked():
            return
        for market in self.markets:
            for token in market.tokens:
                try:
                    book = await self.clob.get_orderbook(token.token_id)
                except Exception as e:  # noqa: BLE001
                    log.warning(
                        "paper_runner.book_fetch_failed",
                        token=token.token_id,
                        error=str(e),
                    )
                    continue
                self._book_cache[token.token_id] = book
                if book.midpoint is not None:
                    self._marks[token.token_id] = book.midpoint
                await self._dispatch(market, book)

    async def _dispatch(self, market: Market, book: Orderbook) -> None:
        positions = self.store.get_positions()
        equity = self._equity(positions)
        pnl = _daily_pnl(self.store.get_fills(since=start_of_utc_day()), positions, self._marks)

        for strat in self.strategies:
            try:
                signals = await strat.on_orderbook(market, book)
            except Exception as e:  # noqa: BLE001
                log.error(
                    "paper_runner.strategy_failed",
                    strategy=strat.name,
                    error=str(e),
                )
                continue
            for sig in signals:
                await self.engine.handle_signal(
                    sig,
                    book=book,
                    equity_usd=equity,
                    positions=positions,
                    daily_pnl=pnl,
                )
                # Actualizar inventario si la estrategia lo usa.
                if isinstance(strat, MarketMakingStrategy):
                    pos = next((p for p in self.store.get_positions() if p.token_id == sig.token_id), None)
                    if pos is not None:
                        notional = pos.size * (self._marks.get(pos.token_id, pos.avg_price) or 0.0)
                        strat.update_inventory(pos.token_id, notional)

    def _equity(self, positions: Iterable[Position]) -> float:
        pos_list = list(positions)
        realized = sum(p.realized_pnl for p in pos_list)
        unrealized = sum(p.unrealized_pnl(self._marks.get(p.token_id, p.avg_price)) for p in pos_list)
        return self.settings.paper_starting_equity + realized + unrealized

    def _record_metrics(self) -> None:
        positions = self.store.get_positions()
        fills_today = self.store.get_fills(since=start_of_utc_day())
        equity = self._equity(positions)
        snap = _snapshot(
            equity=equity,
            positions=positions,
            marks=self._marks,
            open_orders=len(self.store.get_open_orders()),
            fills_today=fills_today,
        )
        self.store.insert_metrics(snap)
        log.info(
            "metrics.snapshot",
            equity=snap.equity,
            exposure=snap.exposure,
            daily_pnl=snap.daily_pnl,
            open_orders=snap.open_orders,
            open_positions=snap.open_positions,
        )


async def select_markets(
    gamma: GammaClient,
    *,
    condition_ids: list[str] | None = None,
    top_n: int = 5,
    min_liquidity: float = 5_000.0,
) -> list[Market]:
    """Si se pasan condition_ids: usa esos. Si no, los top_n por liquidez."""
    if condition_ids:
        out: list[Market] = []
        for cid in condition_ids:
            try:
                m = await gamma.get_market(cid)
            except Exception as e:  # noqa: BLE001
                log.warning("paper_runner.market_lookup_failed", cid=cid, error=str(e))
                continue
            if m.tokens[0].token_id and m.tokens[1].token_id:
                out.append(m)
        return out
    candidates = await gamma.get_markets(active=True, closed=False, limit=100)
    candidates = [m for m in candidates if m.liquidity >= min_liquidity and m.tokens[0].token_id]
    candidates.sort(key=lambda m: m.liquidity, reverse=True)
    return candidates[:top_n]


def install_signal_handlers(runner: PaperRunner) -> None:
    """SIGINT/SIGTERM detiene el runner limpiamente."""
    loop = asyncio.get_event_loop()
    for sig in (_signal.SIGINT, _signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, runner.request_stop)
        except NotImplementedError:
            # Windows no soporta add_signal_handler en algunas versiones.
            pass
