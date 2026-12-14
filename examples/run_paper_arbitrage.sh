#!/usr/bin/env bash
# Demo end-to-end: setup + listar mercados + paper trading con arbitraje.
# Asume que ya tienes el venv activado y `pip install -e .` corrio.
set -euo pipefail

cd "$(dirname "$0")/.."

if [ ! -f .env ]; then
  cp .env.example .env
  echo "[demo] .env creado desde .env.example"
fi

# Asegura paper mode.
sed -i.bak 's/^MODE=live/MODE=paper/' .env || true
rm -f .env.bak

# Init: crea schema + (en paper) no toca wallet.
polybot init

# Lista 10 mercados activos.
polybot markets list --limit 10

# Paper trading con arbitrage (placeholder Fase 1).
polybot paper --strategies arbitrage --duration-min 1
