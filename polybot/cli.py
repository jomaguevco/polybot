"""CLI con typer. Entry point: `polybot ...`."""
from __future__ import annotations

import asyncio
import sys
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

from polybot.config import Mode, get_settings, reset_settings
from polybot.observability.logger import configure_logging, get_logger

app = typer.Typer(
    help="polybot — Polymarket trading bot. Paper-first.",
    no_args_is_help=True,
    add_completion=False,
)
console = Console()
log = get_logger(__name__)


@app.callback()
def _main_callback() -> None:
    """Setup global. Configura logging segun .env."""
    settings = get_settings()
    configure_logging(level=settings.log_level, audit_log_path=settings.audit_log_path)


@app.command()
def init() -> None:
    """Setup inicial. En paper: no toca wallet. En live: deriva API key."""
    s = get_settings()
    console.print(f"[bold]MODE:[/bold] {s.mode.value}")
    console.print(f"[bold]Audit log:[/bold] {s.audit_log_path}")
    console.print(f"[bold]DB:[/bold] {s.database_url}")

    # Inicializa schema.
    from polybot.data.store import Store

    store = Store(s.database_url)
    store.init_schema()
    console.print("[green]DB schema OK[/green]")

    if s.is_live:
        from polybot.auth import derive_or_create_api_key

        creds = derive_or_create_api_key(s)
        console.print(
            f"[green]API creds cacheadas en[/green] {s.creds_cache_path}"
        )
    else:
        console.print(
            "[yellow]Modo paper — no se requiere wallet. "
            "Para activar live edita .env y vuelve a correr `init`.[/yellow]"
        )


markets_app = typer.Typer(help="Operaciones sobre mercados de Polymarket.")
app.add_typer(markets_app, name="markets")


@markets_app.command("list")
def markets_list(
    limit: int = typer.Option(20, help="Numero de mercados a mostrar"),
    active: bool = typer.Option(True),
    closed: bool = typer.Option(False),
) -> None:
    """Lista mercados desde Gamma API."""
    s = get_settings()

    async def _run() -> None:
        from polybot.clients.gamma import GammaClient

        gamma = GammaClient(s.gamma_host)
        try:
            markets = await gamma.get_markets(active=active, closed=closed, limit=limit)
        finally:
            await gamma.aclose()

        table = Table(show_lines=False)
        table.add_column("Question", overflow="fold", max_width=60)
        table.add_column("Vol $", justify="right")
        table.add_column("Liq $", justify="right")
        table.add_column("End", overflow="fold")
        table.add_column("ID", overflow="fold")
        for m in markets:
            table.add_row(
                m.question[:80],
                f"{m.volume:,.0f}",
                f"{m.liquidity:,.0f}",
                m.end_date.strftime("%Y-%m-%d") if m.end_date else "-",
                m.condition_id[:14] + "...",
            )
        console.print(table)

    asyncio.run(_run())


@markets_app.command("show")
def markets_show(condition_id: str) -> None:
    """Detalle de un mercado."""
    s = get_settings()

    async def _run() -> None:
        from polybot.clients.clob import ClobReadClient
        from polybot.clients.gamma import GammaClient

        gamma = GammaClient(s.gamma_host)
        clob = ClobReadClient(s.clob_host)
        try:
            m = await gamma.get_market(condition_id)
            console.print(f"[bold]{m.question}[/bold]")
            console.print(f"end_date: {m.end_date}")
            console.print(f"tick_size: {m.tick_size}  neg_risk: {m.neg_risk}")
            console.print(f"liquidity: ${m.liquidity:,.2f}  volume: ${m.volume:,.2f}")
            for tok in m.tokens:
                book = await clob.get_orderbook(tok.token_id)
                mid = book.midpoint
                bb = book.best_bid
                ba = book.best_ask
                console.print(
                    f"  {tok.outcome.value} ({tok.token_id[:10]}...): "
                    f"mid={mid:.3f} bid={bb.price if bb else 'n/a'} "
                    f"ask={ba.price if ba else 'n/a'}"
                )
        finally:
            await gamma.aclose()
            await clob.aclose()

    asyncio.run(_run())


@app.command()
def backtest(
    strategy: str = typer.Option(
        ..., help="Estrategia: arbitrage | market_making"
    ),
    market: str = typer.Option(
        ..., help="condition_id del mercado a backtestear"
    ),
    from_: Optional[str] = typer.Option(None, "--from", help="YYYY-MM-DD (opcional)"),
    to: Optional[str] = typer.Option(None, "--to", help="YYYY-MM-DD (opcional)"),
    source: str = typer.Option("api", help="api | jsonl"),
    input_file: Optional[str] = typer.Option(
        None, "--input", help="Ruta al JSONL si source=jsonl"
    ),
    starting_equity: float = typer.Option(100.0),
    api_limit: int = typer.Option(1000, help="Trades a traer de Data API"),
    walk_forward: int = typer.Option(
        0, help="Si > 0, walk-forward con N folds temporales"
    ),
) -> None:
    """Backtest historico de una estrategia sobre un mercado."""
    asyncio.run(
        _run_backtest(
            strategy_name=strategy,
            condition_id=market,
            since=from_,
            until=to,
            source=source,
            input_file=input_file,
            starting_equity=starting_equity,
            api_limit=api_limit,
            walk_forward_n=walk_forward,
        )
    )


async def _run_backtest(
    *,
    strategy_name: str,
    condition_id: str,
    since: Optional[str],
    until: Optional[str],
    source: str,
    input_file: Optional[str],
    starting_equity: float,
    api_limit: int,
    walk_forward_n: int = 0,
) -> None:
    from datetime import datetime, timezone
    from pathlib import Path

    from polybot.backtesting.data_loader import (
        fetch_trades_from_api,
        filter_trades,
        load_trades_from_jsonl,
    )
    from polybot.backtesting.engine import BacktestEngine
    from polybot.clients.data_api import DataApiClient
    from polybot.clients.gamma import GammaClient
    from polybot.strategies.arbitrage import ArbitrageStrategy
    from polybot.strategies.market_making import MarketMakingStrategy

    s = get_settings()

    def _parse_date(d: str | None) -> datetime | None:
        if d is None:
            return None
        return datetime.fromisoformat(d).replace(tzinfo=timezone.utc)

    since_dt = _parse_date(since)
    until_dt = _parse_date(until)

    # Carga el market.
    gamma = GammaClient(s.gamma_host)
    try:
        market = await gamma.get_market(condition_id)
    finally:
        await gamma.aclose()

    console.print(f"[bold]Mercado:[/bold] {market.question}")
    console.print(
        f"  YES={market.yes_token().token_id[:14]}... "
        f"NO={market.no_token().token_id[:14]}..."
    )

    # Construye la estrategia.
    if strategy_name == "arbitrage":
        strat = ArbitrageStrategy(min_edge_bps=s.min_edge_bps)
    elif strategy_name == "market_making":
        strat = MarketMakingStrategy(min_edge_bps=s.min_edge_bps)
    else:
        console.print(f"[red]Estrategia desconocida: {strategy_name}[/red]")
        raise typer.Exit(code=1)

    # Trae trades.
    if source == "jsonl":
        if not input_file:
            console.print("[red]--input es obligatorio cuando source=jsonl[/red]")
            raise typer.Exit(code=1)
        trades = load_trades_from_jsonl(Path(input_file))
    elif source == "api":
        api = DataApiClient(s.data_api_host)
        try:
            trades = await fetch_trades_from_api(
                api, condition_id=condition_id, limit=api_limit
            )
        finally:
            await api.aclose()
    else:
        console.print(f"[red]source desconocido: {source}[/red]")
        raise typer.Exit(code=1)

    valid_tokens = {t.token_id for t in market.tokens}
    trades = filter_trades(
        trades, token_ids=valid_tokens, since=since_dt, until=until_dt
    )
    if not trades:
        console.print("[yellow]No hay trades en el rango. Aborto.[/yellow]")
        return
    console.print(
        f"[green]Trades cargados:[/green] {len(trades)} "
        f"(de {trades[0].timestamp.date()} a {trades[-1].timestamp.date()})"
    )

    if walk_forward_n > 0:
        from polybot.backtesting.walk_forward import walk_forward as _walk_forward

        # Reusamos la misma `strategy_name` para crear estrategias frescas por fold.
        def _factory():
            if strategy_name == "arbitrage":
                return ArbitrageStrategy(min_edge_bps=s.min_edge_bps)
            return MarketMakingStrategy(min_edge_bps=s.min_edge_bps)

        wf = await _walk_forward(
            market=market,
            trades=trades,
            strategy_factory=_factory,
            n_folds=walk_forward_n,
            starting_equity=starting_equity,
        )
        wf_table = Table(title=f"Walk-forward — {wf.n_folds} folds")
        wf_table.add_column("metric")
        wf_table.add_column("value", justify="right")
        for k, v in wf.summary().items():
            wf_table.add_row(k, str(v))
        console.print(wf_table)
        if not wf.is_consistent:
            console.print(
                "[yellow]Warning:[/yellow] el edge no es consistente entre folds. "
                "No pases a paper sin investigar."
            )
        return

    engine = BacktestEngine(market=market, starting_equity=starting_equity)
    report = await engine.run(strategy=strat, trades=trades)

    table = Table(title=f"Backtest report — {strat.name}")
    table.add_column("Metric")
    table.add_column("Value", justify="right")
    summary = report.summary()
    for k, v in summary.items():
        if k == "rejections":
            continue
        table.add_row(k, str(v))
    console.print(table)
    if report.rejections:
        rej_table = Table(title="Rechazos")
        rej_table.add_column("reason")
        rej_table.add_column("count", justify="right")
        for reason, n in sorted(report.rejections.items(), key=lambda kv: -kv[1]):
            rej_table.add_row(reason, str(n))
        console.print(rej_table)
    console.print(
        "[yellow]Recordatorio:[/yellow] el backtest reconstruye orderbooks "
        "sintéticamente. Ver STRATEGY_NOTES.md para limitaciones."
    )


@app.command()
def paper(
    strategies: str = typer.Option(
        ..., help="Lista separada por coma: arbitrage,market_making"
    ),
    duration_min: int = typer.Option(0, help="Si > 0, corre por N minutos y se cierra"),
    markets: Optional[str] = typer.Option(
        None, help="Condition IDs especificos separados por coma. Si vacio: top 5 por liquidez"
    ),
    top_n: int = typer.Option(5, help="Si --markets vacio, cuantos mercados top tomar"),
    min_liquidity: float = typer.Option(5000.0, help="Filtro de liquidez minima en USD"),
    tick_seconds: float = typer.Option(5.0, help="Frecuencia de poll del orderbook"),
    ws: bool = typer.Option(False, "--ws/--no-ws", help="Usar WebSocket para books en vivo"),
) -> None:
    """Paper trading: simula contra orderbook real, sin enviar ordenes."""
    s = get_settings()
    if s.is_live:
        console.print(
            "[red]MODE=live detectado en .env. `paper` solo corre en MODE=paper.[/red]"
        )
        raise typer.Exit(code=1)

    # Activa flags solo para esta corrida segun lo pedido.
    requested = {x.strip() for x in strategies.split(",") if x.strip()}
    flag_map = {
        "arbitrage": "enable_arbitrage",
        "market_making": "enable_market_making",
        "news": "enable_news",
        "sports_model": "enable_sports_model",
        "copy_trade": "enable_copy_trade",
    }
    overrides: dict[str, bool] = {flag_map[r]: True for r in requested if r in flag_map}
    unknown = requested - flag_map.keys()
    if unknown:
        console.print(f"[red]Estrategias desconocidas: {sorted(unknown)}[/red]")
        raise typer.Exit(code=1)
    s = s.model_copy(update=overrides)

    asyncio.run(
        _run_paper(
            s,
            duration_min=duration_min,
            markets=markets,
            top_n=top_n,
            min_liquidity=min_liquidity,
            tick_seconds=tick_seconds,
            use_ws=ws,
        )
    )


async def _run_paper(
    settings,
    *,
    duration_min: int,
    markets: Optional[str],
    top_n: int,
    min_liquidity: float,
    tick_seconds: float,
    use_ws: bool,
) -> None:
    from polybot.clients.clob import ClobReadClient
    from polybot.clients.data_api import DataApiClient
    from polybot.clients.gamma import GammaClient
    from polybot.clients.ws import WsClient
    from polybot.copy.monitor import WalletMonitor
    from polybot.data.store import Store
    from polybot.execution.engine import ExecutionEngine
    from polybot.execution.paper import PaperBroker
    from polybot.news.collector import NewsCollector
    from polybot.observability.metrics import daily_pnl as _daily_pnl
    from polybot.risk.kill_switch import KillSwitch
    from polybot.risk.limits import RiskLimits
    from polybot.runner import (
        PaperRunner,
        build_strategies,
        install_signal_handlers,
        select_markets,
        wire_news_strategy,
    )
    from polybot.utils.time import start_of_utc_day

    store = Store(settings.database_url)
    store.init_schema()

    limits = RiskLimits(
        max_daily_loss=settings.max_daily_loss,
        max_position_per_market=settings.max_position_per_market,
        max_total_exposure=settings.max_total_exposure,
        min_edge_bps=settings.min_edge_bps,
    )

    marks: dict[str, float] = {}

    def _pnl_now() -> float:
        return _daily_pnl(
            store.get_fills(since=start_of_utc_day()),
            store.get_positions(),
            marks,
        )

    kill = KillSwitch(limits=limits, daily_pnl_fn=_pnl_now)
    engine = ExecutionEngine(
        settings=settings,
        store=store,
        kill_switch=kill,
        limits=limits,
        paper_broker=PaperBroker(),
    )

    strategies = build_strategies(settings)
    if not strategies:
        console.print("[red]Ninguna estrategia activa. Aborto.[/red]")
        return

    gamma = GammaClient(settings.gamma_host)
    clob = ClobReadClient(settings.clob_host)
    data_api: DataApiClient | None = None
    try:
        cids = [c.strip() for c in markets.split(",")] if markets else None
        market_list = await select_markets(
            gamma, condition_ids=cids, top_n=top_n, min_liquidity=min_liquidity
        )
        if not market_list:
            console.print("[red]No hay mercados que cumplan los filtros.[/red]")
            return
        console.print(f"[green]Mercados seleccionados:[/green] {len(market_list)}")
        for m in market_list:
            console.print(f"  - {m.question[:80]} (liq=${m.liquidity:,.0f})")

        ws_client = WsClient() if use_ws else None

        # Wire news.
        news_strategy = wire_news_strategy(settings)
        news_collector: NewsCollector | None = None
        if news_strategy is not None and settings.news_sources_list():
            news_collector = NewsCollector(feeds=settings.news_sources_list())
            console.print(
                f"[green]News collector:[/green] {len(settings.news_sources_list())} feed(s)"
            )

        # Wire copy_trade monitor.
        wallet_monitor: WalletMonitor | None = None
        if settings.enable_copy_trade and settings.copy_target_wallets_list():
            data_api = DataApiClient(settings.data_api_host)
            wallet_monitor = WalletMonitor(
                data_api=data_api,
                wallets=settings.copy_target_wallets_list(),
            )
            console.print(
                f"[green]Wallet monitor:[/green] "
                f"{len(settings.copy_target_wallets_list())} wallet(s)"
            )

        runner = PaperRunner(
            settings=settings,
            store=store,
            engine=engine,
            kill_switch=kill,
            gamma=gamma,
            clob=clob,
            strategies=strategies,
            markets=market_list,
            tick_seconds=tick_seconds,
            ws=ws_client,
            news_strategy=news_strategy,
            news_collector=news_collector,
            wallet_monitor=wallet_monitor,
        )
        # Permite acceder a marks desde fuera para el kill_switch.
        runner._marks = marks
        install_signal_handlers(runner)
        kill.start()
        await runner.run(duration_min=duration_min)
    finally:
        await kill.stop()
        await gamma.aclose()
        await clob.aclose()
        if data_api is not None:
            await data_api.aclose()


@app.command()
def live(
    strategies: str = typer.Option(..., help="Lista separada por coma"),
    i_understand_real_money: bool = typer.Option(
        False,
        "--i-understand-real-money",
        help="Flag obligatorio para reconocer que vas a operar con dinero real",
    ),
    duration_min: int = typer.Option(0, help="Si > 0, corre por N minutos"),
    markets: Optional[str] = typer.Option(None, help="condition_ids, separados por coma"),
    top_n: int = typer.Option(3, help="Si --markets vacio, cuantos top por liquidez"),
    min_liquidity: float = typer.Option(10000.0, help="Liquidez minima en live"),
    tick_seconds: float = typer.Option(5.0),
    reconcile_interval_sec: float = typer.Option(300.0),
    ws: bool = typer.Option(True, "--ws/--no-ws", help="Usar WebSocket (default en live)"),
) -> None:
    """Live trading. REQUIERE flag explicito + confirmacion interactiva."""
    s = get_settings()
    if not s.is_live:
        console.print(
            "[red]Tu .env tiene MODE=paper. Edita .env para MODE=live antes de "
            "correr `live`.[/red]"
        )
        raise typer.Exit(code=1)
    if not i_understand_real_money:
        console.print(
            "[red]Falta el flag --i-understand-real-money. Live abortado.[/red]"
        )
        raise typer.Exit(code=1)

    try:
        s.assert_live_ready()
    except RuntimeError as e:
        console.print(f"[red]{e}[/red]")
        raise typer.Exit(code=1)

    console.print("[bold red]ATENCION:[/bold red] vas a operar con DINERO REAL.")
    console.print(f"  MAX_DAILY_LOSS         = ${s.max_daily_loss}")
    console.print(f"  MAX_POSITION_PER_MARKET = ${s.max_position_per_market}")
    console.print(f"  MAX_TOTAL_EXPOSURE     = ${s.max_total_exposure}")
    console.print(f"  estrategias            = {strategies}")
    console.print(f"  duration_min           = {duration_min}")

    answer = input('Escribe exactamente "CONFIRMO" para continuar: ')
    if answer.strip() != "CONFIRMO":
        console.print("[red]Confirmacion no recibida. Live abortado.[/red]")
        raise typer.Exit(code=1)

    # Aplica overrides de estrategias.
    requested = {x.strip() for x in strategies.split(",") if x.strip()}
    flag_map = {
        "arbitrage": "enable_arbitrage",
        "market_making": "enable_market_making",
        "news": "enable_news",
        "sports_model": "enable_sports_model",
        "copy_trade": "enable_copy_trade",
    }
    overrides: dict[str, bool] = {flag_map[r]: True for r in requested if r in flag_map}
    unknown = requested - flag_map.keys()
    if unknown:
        console.print(f"[red]Estrategias desconocidas: {sorted(unknown)}[/red]")
        raise typer.Exit(code=1)
    s = s.model_copy(update=overrides)

    asyncio.run(
        _run_live(
            s,
            duration_min=duration_min,
            markets=markets,
            top_n=top_n,
            min_liquidity=min_liquidity,
            tick_seconds=tick_seconds,
            reconcile_interval_sec=reconcile_interval_sec,
            use_ws=ws,
        )
    )


async def _run_live(
    settings,
    *,
    duration_min: int,
    markets: Optional[str],
    top_n: int,
    min_liquidity: float,
    tick_seconds: float,
    reconcile_interval_sec: float,
    use_ws: bool,
) -> None:
    from polybot.clients.clob import ClobReadClient
    from polybot.clients.data_api import DataApiClient
    from polybot.clients.gamma import GammaClient
    from polybot.clients.ws import WsClient
    from polybot.copy.monitor import WalletMonitor
    from polybot.data.store import Store
    from polybot.execution.engine import ExecutionEngine
    from polybot.execution.live import LiveBroker
    from polybot.execution.reconciler import Reconciler
    from polybot.news.collector import NewsCollector
    from polybot.observability.metrics import daily_pnl as _daily_pnl
    from polybot.risk.kill_switch import KillSwitch
    from polybot.risk.limits import RiskLimits
    from polybot.runner import (
        PaperRunner,
        build_strategies,
        install_signal_handlers,
        select_markets,
        wire_news_strategy,
    )
    from polybot.utils.time import start_of_utc_day

    store = Store(settings.database_url)
    store.init_schema()

    limits = RiskLimits(
        max_daily_loss=settings.max_daily_loss,
        max_position_per_market=settings.max_position_per_market,
        max_total_exposure=settings.max_total_exposure,
        min_edge_bps=settings.min_edge_bps,
    )

    marks: dict[str, float] = {}

    def _pnl_now() -> float:
        return _daily_pnl(
            store.get_fills(since=start_of_utc_day()),
            store.get_positions(),
            marks,
        )

    kill = KillSwitch(limits=limits, daily_pnl_fn=_pnl_now)

    live_broker = LiveBroker(settings)
    engine = ExecutionEngine(
        settings=settings,
        store=store,
        kill_switch=kill,
        limits=limits,
        live_broker=live_broker,
    )

    strategies = build_strategies(settings)
    if not strategies:
        console.print("[red]Ninguna estrategia activa. Aborto.[/red]")
        return

    gamma = GammaClient(settings.gamma_host)
    clob = ClobReadClient(settings.clob_host)
    data_api = DataApiClient(settings.data_api_host)

    reconciler = None
    if settings.funder_address:
        reconciler = Reconciler(
            store=store,
            data_api=data_api,
            kill_switch=kill,
            wallet=settings.funder_address,
            audit_log_path=settings.audit_log_path,
            interval_sec=reconcile_interval_sec,
        )
    else:
        console.print(
            "[yellow]FUNDER_ADDRESS vacio: reconciliacion automatica deshabilitada. "
            "Configurala para activar el watchdog de drift.[/yellow]"
        )

    try:
        cids = [c.strip() for c in markets.split(",")] if markets else None
        market_list = await select_markets(
            gamma, condition_ids=cids, top_n=top_n, min_liquidity=min_liquidity
        )
        if not market_list:
            console.print("[red]No hay mercados que cumplan los filtros.[/red]")
            return
        console.print(f"[green]Mercados live:[/green] {len(market_list)}")
        for m in market_list:
            console.print(f"  - {m.question[:80]} (liq=${m.liquidity:,.0f})")

        ws_client = WsClient() if use_ws else None

        news_strategy = wire_news_strategy(settings)
        news_collector: NewsCollector | None = None
        if news_strategy is not None and settings.news_sources_list():
            news_collector = NewsCollector(feeds=settings.news_sources_list())
            console.print(
                f"[green]News collector activo:[/green] "
                f"{len(settings.news_sources_list())} feed(s)"
            )

        wallet_monitor: WalletMonitor | None = None
        if settings.enable_copy_trade and settings.copy_target_wallets_list():
            wallet_monitor = WalletMonitor(
                data_api=data_api,
                wallets=settings.copy_target_wallets_list(),
            )
            console.print(
                f"[green]Wallet monitor activo:[/green] "
                f"{len(settings.copy_target_wallets_list())} wallet(s)"
            )

        # Si hay creds cacheadas, suscribimos al canal user para fills en vivo.
        from polybot.auth import load_cached_creds

        user_ws_creds = (
            load_cached_creds(settings.creds_cache_path) if use_ws else None
        )
        if user_ws_creds:
            console.print("[green]WS canal user activo[/green]")

        runner = PaperRunner(  # mismo loop, diferente broker (engine ya routes a live)
            settings=settings,
            store=store,
            engine=engine,
            kill_switch=kill,
            gamma=gamma,
            clob=clob,
            strategies=strategies,
            markets=market_list,
            tick_seconds=tick_seconds,
            ws=ws_client,
            news_strategy=news_strategy,
            news_collector=news_collector,
            wallet_monitor=wallet_monitor,
            user_ws_creds=user_ws_creds,
        )
        runner._marks = marks
        install_signal_handlers(runner)
        kill.start()
        if reconciler is not None:
            reconciler.start()
        await runner.run(duration_min=duration_min)
    finally:
        if reconciler is not None:
            await reconciler.stop()
        await kill.stop()
        await gamma.aclose()
        await clob.aclose()
        await data_api.aclose()


@app.command()
def dashboard(
    live: bool = typer.Option(False, "--live", help="Modo en vivo, refresca cada N seg"),
    refresh_sec: float = typer.Option(2.0, help="Frecuencia de refresh en --live"),
) -> None:
    """UI con `rich`. Lee de la DB. Sin --live: snapshot unico. Con --live: stream."""
    s = get_settings()
    from polybot.observability.dashboard import build_dashboard_panel, fetch_dashboard_state
    from polybot.data.store import Store

    store = Store(s.database_url)
    store.init_schema()

    if not live:
        state = fetch_dashboard_state(store)
        console.print(build_dashboard_panel(state, mode=s.mode.value))
        return

    from rich.live import Live

    with Live(console=console, refresh_per_second=max(1.0, 1.0 / refresh_sec)) as live_view:
        try:
            while True:
                state = fetch_dashboard_state(store)
                live_view.update(build_dashboard_panel(state, mode=s.mode.value))
                import time as _t

                _t.sleep(refresh_sec)
        except KeyboardInterrupt:
            console.print("[yellow]Dashboard cerrado.[/yellow]")


@app.command()
def reconcile() -> None:
    """Fuerza una reconciliacion contra Data API (live) o un dump de la DB (paper)."""
    s = get_settings()
    console.print(f"[bold]Reconciliando[/bold] (mode={s.mode.value})...")
    if s.is_live:
        if not s.funder_address:
            console.print("[red]FUNDER_ADDRESS vacio en .env. No puedo reconciliar.[/red]")
            raise typer.Exit(code=1)
        asyncio.run(_run_reconcile(s))
    else:
        from polybot.data.store import Store

        store = Store(s.database_url)
        store.init_schema()
        positions = store.get_positions()
        console.print(f"posiciones en DB: {len(positions)}")
        for p in positions:
            console.print(
                f"  {p.token_id[:10]}... size={p.size:.2f} avg={p.avg_price:.3f} "
                f"realized={p.realized_pnl:.2f}"
            )


async def _run_reconcile(settings) -> None:
    from polybot.clients.data_api import DataApiClient
    from polybot.data.store import Store
    from polybot.execution.reconciler import Reconciler
    from polybot.risk.kill_switch import KillSwitch
    from polybot.risk.limits import RiskLimits

    store = Store(settings.database_url)
    store.init_schema()
    api = DataApiClient(settings.data_api_host)
    limits = RiskLimits(
        max_daily_loss=settings.max_daily_loss,
        max_position_per_market=settings.max_position_per_market,
        max_total_exposure=settings.max_total_exposure,
        min_edge_bps=settings.min_edge_bps,
    )
    kill = KillSwitch(limits=limits, daily_pnl_fn=lambda: 0.0)
    rec = Reconciler(
        store=store,
        data_api=api,
        kill_switch=kill,
        wallet=settings.funder_address,
        audit_log_path=settings.audit_log_path,
    )
    try:
        result = await rec.reconcile_once()
    finally:
        await api.aclose()

    if not result.drifts:
        console.print("[green]OK — sin drift.[/green]")
        return
    console.print(f"[red]Drift detectado:[/red] {result.reason}")
    table = Table()
    table.add_column("token_id")
    table.add_column("internal", justify="right")
    table.add_column("external", justify="right")
    table.add_column("diff", justify="right")
    for d in result.drifts:
        table.add_row(
            d.token_id[:14] + "...",
            f"{d.internal_size:.4f}",
            f"{d.external_size:.4f}",
            f"{d.diff:+.4f}",
        )
    console.print(table)


@app.command()
def serve(
    host: str = typer.Option("127.0.0.1", help="Bind address"),
    port: int = typer.Option(8000),
) -> None:
    """Levanta la web UI minimal (FastAPI + uvicorn) en read-only."""
    s = get_settings()
    try:
        import uvicorn
    except ImportError:
        console.print(
            "[red]uvicorn no instalado. Corre: pip install fastapi uvicorn[/red]"
        )
        raise typer.Exit(code=1)
    from polybot.web.app import create_app

    web_app = create_app(s)
    console.print(f"[green]polybot web[/green] → http://{host}:{port}")
    uvicorn.run(web_app, host=host, port=port, log_level=s.log_level.lower())


@app.command()
def kill() -> None:
    """Cancela todo y cierra (live) / limpia ordenes abiertas (paper)."""
    s = get_settings()
    console.print(f"[red]Kill switch manual[/red] (mode={s.mode.value})")
    if s.is_live:
        try:
            s.assert_live_ready()
        except RuntimeError as e:
            console.print(f"[red]{e}[/red]")
            raise typer.Exit(code=1)
        from polybot.execution.live import LiveBroker

        broker = LiveBroker(s)
        n = broker.cancel_all()
        console.print(f"[green]Cancel-all enviado.[/green] ordenes canceladas: {n}")
    else:
        from polybot.data.store import Store

        store = Store(s.database_url)
        store.init_schema()
        opens = store.get_open_orders()
        console.print(f"ordenes abiertas en DB (paper): {len(opens)}")
    sys.exit(0)


if __name__ == "__main__":
    app()
