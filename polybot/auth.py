"""Auth flow: derive-first, create-fallback. Cachea creds con permisos 0600.

Solo se usa en MODE=live. NUNCA pide credenciales por stdin: se derivan de la
private key de la wallet.
"""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Any

from polybot.config import Settings, get_settings
from polybot.observability.logger import get_logger

log = get_logger(__name__)


def load_cached_creds(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        with path.open("r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return None


def save_creds(path: Path, creds: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(creds, f, indent=2)
    try:
        # 0600 (solo dueno lee/escribe). En Windows es no-op pero no falla.
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    except OSError as e:
        log.warning("auth.chmod_failed", path=str(path), error=str(e))


def derive_or_create_api_key(settings: Settings | None = None) -> dict[str, Any]:
    """Solo en live: deriva API key de la wallet, cachea, retorna creds dict.

    En paper levanta RuntimeError — paper trading no usa auth.
    """
    s = settings or get_settings()
    if not s.is_live:
        raise RuntimeError("derive_or_create_api_key solo aplica en MODE=live")

    cached = load_cached_creds(s.creds_cache_path)
    if cached:
        log.info("auth.creds.loaded_from_cache", path=str(s.creds_cache_path))
        return cached

    # Import diferido — py-clob-client + web3 son pesados.
    from polybot.clients.clob import ClobAuthClient

    client = ClobAuthClient(s)
    sdk_creds = client.derive_or_create_creds()

    creds = {
        "api_key": getattr(sdk_creds, "api_key", None),
        "api_secret": getattr(sdk_creds, "api_secret", None),
        "api_passphrase": getattr(sdk_creds, "api_passphrase", None),
    }
    save_creds(s.creds_cache_path, creds)
    log.info("auth.creds.cached", path=str(s.creds_cache_path))
    return creds
