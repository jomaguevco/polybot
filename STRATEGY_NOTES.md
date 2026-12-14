# Strategy notes — limitaciones y cuándo NO usar cada estrategia

Notas honestas sobre qué puede salir mal en cada estrategia. Léelas antes de
activar el flag correspondiente en producción.

---

## Arbitrage (`polybot/strategies/arbitrage.py`)

**Hipótesis de edge.** Cuando dos o más mercados de Polymarket cubren el
mismo evento subyacente (p. ej. "X gana elección" y "X gana por ≥5 puntos"),
las probabilidades implícitas deben ser consistentes. Si difieren más que
fees + slippage, hay un arbitraje libre de riesgo *en teoría*.

**Cuándo funciona.**
- Mercados recién creados con poca atención.
- Eventos con muchos sub-mercados relacionados (deportes con varios props).

**Cuándo falla.**
- Cuando los dos mercados *no* son realmente equivalentes (resolución
  ligeramente distinta, neg-risk vs. binario, fechas que difieren).
- Cuando el edge se cierra en segundos por otros bots.
- Cuando una pata se llena y la otra no (riesgo de ejecución).

**Riesgo principal.** Ejecución parcial. Mitigaciones:
- Usar FOK (Fill-or-Kill) en ambas patas: si una falla, la otra ni se intenta.
- Si una pata se llena y la otra no, cancelar inmediatamente y registrar
  alerta — la posición desbalanceada es direccional, no arbitraje.

**Cuándo NO usar.**
- Mercados con liquidez < $1k por lado.
- Mercados con neg-risk activado (estructura de fees diferente; revisa primero).
- Cuando no puedes verificar manualmente que las dos preguntas resuelven al
  mismo evento.

---

## Market making (`polybot/strategies/market_making.py`)

**Hipótesis de edge.** Capturar el spread bid-ask en mercados ilíquidos
donde el spread es ancho ( > 4 ticks) y el flow está balanceado.

**Cuándo funciona.**
- Mercados con volumen estable y sin catalizador inminente.
- Cuando puedes ofrecer mejores quotes que el book actual sin saturarlo.

**Cuándo falla.**
- Cuando hay noticias o eventos que mueven el precio más de lo que tu spread
  cubre (adverse selection).
- Cuando la volatilidad sube de golpe y tus quotes se quedan colgadas en el
  lado equivocado del book.
- Mercados con liquidez tan baja que tus propias quotes mueven el midpoint.

**Riesgo principal.** Adverse selection. Te ejecutan en la pata equivocada
justo antes de que el precio se mueva en tu contra. Mitigaciones:
- Spread mínimo de **4 ticks** (no compres edge de 1 tick).
- Skew quotes según inventario: si estás cargado de YES, sube tu bid de NO y
  baja tu ask de YES para reducir posición.
- Cancelar y recolocar si el midpoint se mueve > 2 ticks o cada N segundos.
- Pausar (no recolocar) cuando detectas evento de noticia o spike de volatilidad.

**Cuándo NO usar.**
- En mercados muy ilíquidos donde tu propio quote mueve el midpoint.
- En la última hora antes de la resolución de un evento (vol explota).
- Si no tienes sensor de volatilidad / news para pausar.

---

## News-driven (`polybot/strategies/news_driven.py`)

**Hipótesis de edge.** Velocidad de incorporar información pública nueva al
precio. El LLM (Claude) interpreta la noticia y mapea a mercados.

**Cuándo funciona.**
- Noticias claras, no ambiguas, sobre temas que tienen mercado activo.
- Cuando llegas antes que el book se mueva más de 2-3%.

**Cuándo falla.**
- Alucinación del LLM (atribuye implicaciones que no están en la noticia).
- Noticias falsas o satíricas.
- Cuando ya está priced-in (el book ya se movió antes de que tú leyeras).

**Riesgo principal.** Alucinaciones del LLM y noticias incorrectas.
Mitigaciones:
- `confidence > 0.7` mínimo en el JSON del LLM.
- Comparar contra movimiento *ya* observado en el book: si el precio se movió
  > 5% en los últimos 10 min, descartar (priced-in).
- Posición chica: max $5-10 por noticia.

**Cuándo NO usar.**
- Sin un humano revisando el feed durante las primeras semanas.
- En mercados de muy baja liquidez (slippage > edge esperado).
- Cuando los feeds tienen latencia desconocida (p. ej. RSS scrapers de
  agregadores que retransmiten con minutos de delay).

---

## Sports model (`polybot/strategies/sports_model.py`)

**Hipótesis de edge.** Modelo estadístico propio (Elo, Poisson, regresión)
con mejor calibración que la probabilidad implícita del mercado.

**Cuándo funciona.**
- Deportes con datos abundantes y bien estructurados (NBA, NFL, fútbol top).
- Modelos que han sido walk-forward-validados out-of-sample por meses.

**Cuándo falla.**
- Sobreajuste a histórico — el modelo gana en backtest y pierde en live.
- Lesiones/cambios de alineación que el modelo no incorpora.
- Movimientos de línea por información privada (sharps).

**Riesgo principal.** Sobreajuste. Mitigaciones:
- Validación walk-forward, no random split.
- Calibration plot (Brier score) antes de pasar a paper.
- Tamaño chico hasta acumular 100+ trades live confirmando paper.

**Cuándo NO usar.**
- Sin haber publicado el modelo en backtest con métricas robustas (Sharpe,
  Brier, calibración).
- En deportes nicho con datos escasos.
- Sin un mecanismo automático de pausa cuando aparece breaking news (lesión).

---

## Copy trade (`polybot/strategies/copy_trade.py`)

**Hipótesis de edge.** Algunas wallets tienen track record demostrado de
profitabilidad — replicar sus trades captura su skill/información.

**Cuándo funciona.**
- Cuando la wallet target opera en mercados de liquidez suficiente para que
  llegues a tiempo.
- Cuando puedes verificar el track record con métricas robustas (Sharpe,
  no solo ROI cherry-picked).

**Cuándo falla.**
- Sesgo de supervivencia: elegiste la wallet *porque* le fue bien en el
  pasado, lo que no garantiza el futuro.
- Front-running por otros copy bots — para cuando ejecutas, el precio ya se
  movió.
- La wallet target hace plays direccionales que no son edge sino *suerte*.

**Riesgo principal.** Sesgo de selección + latencia. Mitigaciones:
- Validar track record por Sharpe, no por ROI.
- Tamaño escalado al 10-25% del trade target, nunca 100%.
- Latencia máxima 30s desde el fill del target — si llegas tarde, descartar.
- Solo copiar BUYS por default; SELLS requieren posición pre-existente.

**Cuándo NO usar.**
- Wallets con menos de 6 meses de historial.
- Wallets con concentración alta en pocos mercados (no es edge replicable).
- Cuando no entiendes la tesis del trader copiado.

---

## Sobre backtesting (lectura obligatoria antes de creer en los números)

El módulo de backtesting reconstruye orderbooks aproximados desde los trades
históricos. Esto **no captura**:

- Latencia real (tu orden llegaría en T+50ms; el backtest asume T+0).
- Slippage en órdenes grandes (tus propios trades habrían movido el book).
- Cancelaciones del lado contrario justo antes de que ejecutes.
- Halts/disputas/resoluciones tempranas.

Por eso el flujo correcto es **backtest → paper → live**, no
backtest → live. Un backtest con Sharpe 2 puede ser Sharpe 0.3 en live.
