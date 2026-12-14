<p align="center">
  <img src=".github/banner.svg" alt="Polybot: Bot modular de trading para mercados de predicción" width="100%">
</p>

# polybot — Polymarket Trading Bot

> ⚠️ **DISCLAIMER**
>
> Este bot puede perder **todo tu capital**. No es asesoría financiera.
> Polymarket opera con tokens binarios sobre eventos del mundo real; los precios
> pueden moverse de forma adversa, abrupta y permanente. El autor no garantiza
> ningún rendimiento. Úsalo bajo tu propia responsabilidad y solo con dinero
> que estés dispuesto a perder por completo.
>
> El modo `live` está deliberadamente *gateado*: requiere editar `.env`,
> pasar un flag explícito y confirmar interactivamente. El modo por defecto
> es `paper` (simulado, sin dinero real).

## ¿Qué es polybot?

Bot modular de trading para [Polymarket](https://polymarket.com) (mercados
de predicción binarios sobre Polygon). Diseñado para operar en orden:

1. **Backtest** — validar que la estrategia tendría edge histórico.
2. **Paper trading** — simular contra orderbook real, sin enviar órdenes.
3. **Live trading** — solo después de validar paper durante semanas.

Prioridades del diseño, en este orden: **(1) seguridad del capital,
(2) corrección, (3) observabilidad, (4) rendimiento.**

## Setup

### Requisitos

- Python 3.11+
- Para `live` trading: wallet de Polygon con USDC.e + (opcional) Safe wallet
  configurada en `app.polymarket.com`.

### Instalación

```bash
git clone https://github.com/jomaguevco/polybot.git
cd polybot
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
cp .env.example .env
# Edita .env con tu config (no necesitas wallet para paper trading)
```

### `polybot init`

Genera caché de credenciales (solo necesario en `live`):

```bash
polybot init
```

En `paper` no toca el wallet.

## Workflow recomendado

```
1. polybot markets list                  # explorar mercados disponibles
2. polybot backtest --strategy=arbitrage --from=2026-01-01 --to=2026-04-01
3. polybot paper --strategies=arbitrage  # correr 1-2 semanas, mín. 50 trades
4. revisar métricas: hit rate, P&L, Sharpe
5. si Sharpe < 1.0 en paper: NO PASES A LIVE
6. capital chico ($20-50): polybot live --strategies=arbitrage --i-understand-real-money
7. escalar SOLO si live confirma resultados de paper durante varias semanas
```

## Comandos CLI

```
polybot init                           # setup inicial (auth)
polybot markets list [--filter=...]    # lista mercados de Polymarket
polybot markets show <condition_id>    # detalle de un mercado
polybot backtest --strategy=NAME --from=YYYY-MM-DD --to=YYYY-MM-DD
polybot paper --strategies=NAME[,NAME] # paper trading
polybot live --strategies=NAME --i-understand-real-money  # ¡cuidado!
polybot dashboard                      # UI en vivo (rich)
polybot reconcile                      # fuerza reconciliación
polybot kill                           # cancela todo y cierra
```

## Configuración (`.env`)

Las variables clave están documentadas en `.env.example`. Lo que importa:

| Variable | Default | Significado |
|----------|---------|-------------|
| `MODE` | `paper` | `paper` o `live`. Solo `paper` por default. |
| `MAX_DAILY_LOSS` | `10` | USD. Si se excede, kill switch dispara. |
| `MAX_POSITION_PER_MARKET` | `40` | USD por mercado. |
| `MAX_TOTAL_EXPOSURE` | `150` | USD totales en posiciones abiertas. |
| `MIN_EDGE_BPS` | `300` | bps. Edge mínimo para tomar trade. |
| `ENABLE_*` | `false` | Cada estrategia se activa por flag. |

> **Calibración inicial:** los valores arriba están calibrados para un capital
> objetivo de $50–200 USD. Súbelos manualmente cuando estés listo.

## Estrategias incluidas

| Estrategia | Hipótesis de edge | Riesgo principal | Requiere |
|-----------|-------------------|-------------------|---------|
| `arbitrage` | Sum-1 intra-market: YES + NO suman $1.00 al resolver, si el ask combinado es < $1 hay arbitraje libre de riesgo. | Ejecución parcial. Mitigación: FOK en ambas patas con mismo `arb_pair_id`. | — |
| `market_making` | Capturar spread bid-ask en mercados ilíquidos con flow balanceado. | Adverse selection. Mitigación: spread mínimo 4 ticks, skew por inventario. | — |
| `news_driven` | Velocidad de incorporar info pública nueva (Claude clasifica noticias). | Alucinación del LLM, noticias priced-in. Mitigación: confidence ≥ 0.7, max $5 por trade, detector de priced-in. | `ANTHROPIC_API_KEY`, RSS feeds |
| `sports_model` | Tu modelo estadístico propio (Elo, Poisson, etc.) mejor calibrado que el mercado. | Sobreajuste. Plug-in: implementa `ProbModel.predict(market) -> float`. | Tu modelo (ej. `EloProbModel` incluido) |
| `copy_trade` | Wallets con track record demostrado replican señales. | Sesgo de selección + latencia. Mitigación: solo BUYs por default, scale 10%, descarta trades > 30s. | `COPY_TARGET_WALLETS` validadas |

Para detalles, hipótesis exactas y *cuándo NO usar cada estrategia*, lee
[`STRATEGY_NOTES.md`](STRATEGY_NOTES.md).

## Cómo agregar una estrategia nueva

1. Crea `polybot/strategies/mi_estrategia.py`.
2. Hereda de `polybot.strategies.base.Strategy`.
3. Implementa `on_orderbook`, `on_trade`, `on_news` (los que apliquen) y
   `metadata`. Cada handler retorna `list[Signal]`.
4. Registra el flag `ENABLE_MI_ESTRATEGIA` en `config.py` y `.env.example`.
5. Añade tests unitarios en `tests/unit/strategies/`.
6. Documenta hipótesis y riesgos en `STRATEGY_NOTES.md`.

## When NOT to use this bot

- En mercados con **liquidez < $5k** — el slippage te come el edge.
- En mercados que ya cubren la mayoría de bots arbitrajistas (US elections con
  volumen alto): edges de 3% son raros y se cierran en segundos.
- Sin un edge identificado y validado en backtest+paper. *Si no sabes por qué
  vas a ganar dinero, no vas a ganar dinero.*
- Cuando no entiendes por qué un mercado está al precio que está. Pregunta
  primero: ¿qué sabe el mercado que yo no sé?

## Tests

```bash
pytest                                 # toda la suite
pytest tests/unit/                     # solo unit tests
pytest --cov=polybot --cov-report=term # con cobertura
```

Cobertura mínima requerida: **80% en `risk/`, `execution/`, `auth.py`** —
estos son los módulos donde un bug pierde dinero.

## Estructura del proyecto

```
polybot/
├── config.py            # Pydantic settings
├── cli.py               # Entry point (typer)
├── auth.py              # API key derive/create
├── models.py            # Pydantic: Market, Order, Position, Signal, ...
├── clients/             # Wrappers de las APIs de Polymarket
├── data/                # SQLAlchemy: persistencia
├── strategies/          # Estrategias enchufables
├── execution/           # Engine, sizer, paper simulator
├── risk/                # Límites duros + kill switch
├── backtesting/         # Reproductor histórico
└── observability/       # Logger + métricas
```

## Licencia

MIT.

---

<p align="center">
  <sub>Hecho por <a href="https://github.com/jomaguevco">José Mariano Guevara</a> · Chiclayo, Perú</sub>
</p>
