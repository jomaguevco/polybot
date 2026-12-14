"""Pydantic settings cargados desde .env / variables de entorno.

`MODE=paper` por default. `live` requiere ademas (a) flag CLI y
(b) confirmacion interactiva — esto se hace en el CLI, no aqui.
"""
from __future__ import annotations

from enum import Enum
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Mode(str, Enum):
    PAPER = "paper"
    LIVE = "live"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    mode: Mode = Mode.PAPER
    log_level: str = "INFO"

    # Wallet (solo en live).
    private_key: str = ""
    funder_address: str = ""
    signature_type: int = 0

    # Endpoints.
    clob_host: str = "https://clob.polymarket.com"
    gamma_host: str = "https://gamma-api.polymarket.com"
    data_api_host: str = "https://data-api.polymarket.com"
    polygon_rpc: str = "https://polygon-rpc.com"

    # Limites de riesgo (USD). Calibrados para capital $50-200.
    max_daily_loss: float = 10.0
    max_position_per_market: float = 40.0
    max_total_exposure: float = 150.0
    min_edge_bps: int = 300

    # Estrategias activas.
    enable_arbitrage: bool = False
    enable_market_making: bool = False
    enable_news: bool = False
    enable_sports_model: bool = False
    enable_copy_trade: bool = False

    # Copy trade.
    copy_target_wallets: str = ""

    # News / LLM.
    anthropic_api_key: str = ""
    news_sources: str = ""

    # DB.
    database_url: str = "sqlite:///polybot.db"

    # Paper trading.
    paper_starting_equity: float = 100.0

    # Operacionales.
    rest_rate_limit_per_sec: int = 5
    audit_log_path: Path = Path("logs/audit.jsonl")
    creds_cache_path: Path = Path.home() / ".polybot" / "creds.json"

    @field_validator("max_daily_loss", "max_position_per_market", "max_total_exposure")
    @classmethod
    def _positive(cls, v: float) -> float:
        if v <= 0:
            raise ValueError("limites de riesgo deben ser > 0")
        return v

    @field_validator("min_edge_bps")
    @classmethod
    def _edge_sane(cls, v: int) -> int:
        if v < 0 or v > 5000:
            raise ValueError("min_edge_bps fuera de rango razonable [0, 5000]")
        return v

    @property
    def is_live(self) -> bool:
        return self.mode == Mode.LIVE

    def copy_target_wallets_list(self) -> list[str]:
        return [w.strip() for w in self.copy_target_wallets.split(",") if w.strip()]

    def news_sources_list(self) -> list[str]:
        return [s.strip() for s in self.news_sources.split(",") if s.strip()]

    def assert_live_ready(self) -> None:
        """Levanta si MODE=live pero falta wallet/credenciales para operar."""
        if not self.is_live:
            return
        if not self.private_key:
            raise RuntimeError(
                "MODE=live requiere PRIVATE_KEY en .env. Aborta."
            )
        if self.max_total_exposure > 1000 and not _explicit_high_exposure_ack():
            raise RuntimeError(
                "MAX_TOTAL_EXPOSURE > $1000 sin confirmacion explicita. "
                "Sube manualmente y revisa risk/limits.py."
            )


def _explicit_high_exposure_ack() -> bool:
    """Hook para futura confirmacion adicional al subir limites altos."""
    return False


_settings: Settings | None = None


def get_settings() -> Settings:
    """Singleton lazy. Tests pueden hacer reset_settings()."""
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings


def reset_settings() -> None:
    global _settings
    _settings = None
