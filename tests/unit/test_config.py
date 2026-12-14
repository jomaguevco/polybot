from __future__ import annotations

import os

import pytest

from polybot.config import Mode, Settings, reset_settings


def test_default_mode_is_paper(monkeypatch):
    # Asegura que las defaults son seguras.
    for k in ("MODE", "PRIVATE_KEY"):
        monkeypatch.delenv(k, raising=False)
    reset_settings()
    s = Settings(_env_file=None)
    assert s.mode == Mode.PAPER
    assert not s.is_live


def test_live_requires_private_key(monkeypatch):
    monkeypatch.setenv("MODE", "live")
    monkeypatch.delenv("PRIVATE_KEY", raising=False)
    reset_settings()
    s = Settings(_env_file=None)
    with pytest.raises(RuntimeError, match="PRIVATE_KEY"):
        s.assert_live_ready()


def test_negative_limits_rejected():
    with pytest.raises(ValueError):
        Settings(_env_file=None, max_daily_loss=-1)


def test_min_edge_bps_range():
    with pytest.raises(ValueError):
        Settings(_env_file=None, min_edge_bps=-1)
    with pytest.raises(ValueError):
        Settings(_env_file=None, min_edge_bps=10_000)


def test_csv_helpers():
    s = Settings(
        _env_file=None,
        copy_target_wallets="0xa, 0xb,0xc",
        news_sources="https://a.com,https://b.com",
    )
    assert s.copy_target_wallets_list() == ["0xa", "0xb", "0xc"]
    assert s.news_sources_list() == ["https://a.com", "https://b.com"]
