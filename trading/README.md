# REYES TRADING — prueba histórica CSV

Este módulo es independiente de los informes y alertas deportivas. No consulta IQ Option, no usa credenciales de broker y no ejecuta operaciones ni envía señales.

## Preparar el CSV
1. En la raíz del repositorio crea la carpeta `data`.
2. Sube el histórico EUR/USD de 1 minuto como `data/EURUSD_1M_2026-11-26_2026-12-26.csv`.
3. Debe contener las columnas `time,open,high,low,close`. La fecha debe ser ISO 8601; se aceptan timestamps con zona horaria o UTC sin zona.

## Ejecutar
En GitHub: Actions → Reyes Trading CSV Backtest → Run workflow. Mantén `data/EURUSD_1M_2026-11-26_2026-12-26.csv` como ruta si usaste el nombre indicado.

Al terminar, abre el workflow y descarga el artefacto `reyes-trading-backtest`. Incluye `summary.md` y `trades.csv`.

## Reglas probadas
- CALL: precio sobre EMA200, EMA200 ascendente respecto a cinco velas antes, mínimo toca EMA20, cierre recupera EMA20 y RSI14 cruza 50 al alza.
- PUT: reglas espejo bajistas.
- La señal se confirma al cierre de la vela; entrada en la apertura de la vela siguiente y expiración al cierre de esa vela.
- No se toman señales si faltan velas consecutivas de un minuto; no se solapan operaciones.
- Se separa cronológicamente 70% TRAIN y 30% HOLDOUT. No ajustar la estrategia usando HOLDOUT.

Este resultado es un backtest teórico sobre el CSV, no una promesa de rentabilidad. No incorpora payout, spread, latencia ni diferencias entre proveedor de datos y cotización de IQ Option. Primero compara las señales en cuenta demo.
