# syntax=docker/dockerfile:1.7
# Imagen reproducible para correr polybot.
# Default: paper mode. Para live, monta .env con MODE=live + creds y pasa flag.

FROM python:3.11-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Toolchain solo para build de wheels nativos (web3, ciertos cryptos).
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        build-essential \
        libssl-dev \
        libffi-dev \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Copia metadata primero para cachear deps.
COPY pyproject.toml README.md ./
COPY polybot/__init__.py polybot/__init__.py

# Instala deps base (sin live ni news) — para activarlas, build con
# `--build-arg EXTRAS=news,web` o instala manualmente en runtime.
ARG EXTRAS=web
RUN pip install --upgrade pip \
    && pip install ".[${EXTRAS}]"

# Despues copia el resto del codigo.
COPY polybot ./polybot
COPY examples ./examples
COPY .env.example ./

# Usuario no-root.
RUN useradd --create-home --shell /bin/bash polybot \
    && mkdir -p /app/logs /home/polybot/.polybot \
    && chown -R polybot:polybot /app /home/polybot
USER polybot
ENV PATH="/home/polybot/.local/bin:${PATH}"

# Volumen para logs y DB.
VOLUME ["/app/logs", "/app/data"]
ENV DATABASE_URL=sqlite:////app/data/polybot.db

# El usuario sobrescribe con sus comandos:
#   docker run polybot polybot init
#   docker run polybot polybot paper --strategies arbitrage --duration-min 60
#   docker run polybot polybot serve --host 0.0.0.0
ENTRYPOINT ["polybot"]
CMD ["--help"]
