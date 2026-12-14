from __future__ import annotations

from pathlib import Path

import pytest

from polybot.auth import (
    derive_or_create_api_key,
    load_cached_creds,
    save_creds,
)
from polybot.config import Mode, Settings


def test_load_returns_none_when_missing(tmp_path: Path):
    assert load_cached_creds(tmp_path / "no.json") is None


def test_save_and_load_round_trip(tmp_path: Path):
    p = tmp_path / "creds.json"
    creds = {"api_key": "k", "api_secret": "s", "api_passphrase": "p"}
    save_creds(p, creds)
    assert p.exists()
    assert load_cached_creds(p) == creds


def test_derive_in_paper_mode_raises(tmp_path: Path):
    s = Settings(
        _env_file=None,
        mode=Mode.PAPER,
        creds_cache_path=tmp_path / "creds.json",
    )
    with pytest.raises(RuntimeError, match="MODE=live"):
        derive_or_create_api_key(s)


def test_derive_uses_cache_when_present(tmp_path: Path):
    p = tmp_path / "creds.json"
    save_creds(p, {"api_key": "from_cache", "api_secret": "x", "api_passphrase": "y"})
    s = Settings(
        _env_file=None,
        mode=Mode.LIVE,
        private_key="0x" + "1" * 64,  # cualquier string no vacio
        creds_cache_path=p,
    )
    creds = derive_or_create_api_key(s)
    assert creds["api_key"] == "from_cache"


def test_load_corrupt_returns_none(tmp_path: Path):
    p = tmp_path / "broken.json"
    p.write_text("{not valid json")
    assert load_cached_creds(p) is None


def test_derive_creates_when_no_cache(tmp_path: Path, monkeypatch):
    """En live sin cache, dispara ClobAuthClient.derive_or_create_creds()
    y guarda el resultado. Mockeamos el client para no tocar py-clob-client."""
    from types import SimpleNamespace

    class FakeClient:
        def __init__(self, settings):  # noqa: ARG002
            pass

        def derive_or_create_creds(self):
            return SimpleNamespace(
                api_key="new", api_secret="sec", api_passphrase="pass"
            )

    import polybot.auth as auth_mod
    import polybot.clients.clob as clob_mod

    monkeypatch.setattr(clob_mod, "ClobAuthClient", FakeClient)

    p = tmp_path / "creds.json"
    s = Settings(
        _env_file=None,
        mode=Mode.LIVE,
        private_key="0x" + "a" * 64,
        creds_cache_path=p,
    )
    creds = auth_mod.derive_or_create_api_key(s)
    assert creds["api_key"] == "new"
    assert p.exists()
    assert load_cached_creds(p) == creds
