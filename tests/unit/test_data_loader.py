from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from polybot.backtesting.data_loader import (
    filter_trades,
    load_trades_from_jsonl,
    parse_trade,
    write_trades_jsonl,
)
from polybot.models import Side, Trade


def test_parse_trade_iso_timestamp():
    raw = {
        "timestamp": "2026-01-01T12:00:00Z",
        "token_id": "tok",
        "side": "BUY",
        "price": 0.42,
        "size": 10.0,
    }
    t = parse_trade(raw)
    assert t is not None
    assert t.token_id == "tok"
    assert t.side == Side.BUY
    assert t.price == 0.42
    assert t.timestamp.tzinfo is not None


def test_parse_trade_epoch_ms():
    raw = {
        "timestamp": 1735689600000,  # 2025-01-01 UTC
        "token_id": "tok",
        "side": "sell",
        "price": 0.5,
        "size": 1.0,
    }
    t = parse_trade(raw)
    assert t is not None
    assert t.side == Side.SELL


def test_parse_trade_epoch_seconds():
    raw = {
        "timestamp": 1735689600,
        "token_id": "tok",
        "side": "buy",
        "price": 0.5,
        "size": 1.0,
    }
    t = parse_trade(raw)
    assert t is not None


def test_parse_trade_returns_none_when_missing_fields():
    assert parse_trade({}) is None
    assert parse_trade({"timestamp": "x", "price": 0.5}) is None  # falta size+token
    assert parse_trade({"timestamp": "bad", "price": 0.5, "size": 1, "token_id": "t"}) is None


def test_load_trades_from_jsonl_round_trip(tmp_path: Path):
    p = tmp_path / "trades.jsonl"
    raws = [
        {"timestamp": "2026-01-01T10:00:00Z", "token_id": "Y", "side": "BUY", "price": 0.4, "size": 10},
        {"timestamp": "2026-01-01T09:00:00Z", "token_id": "Y", "side": "SELL", "price": 0.5, "size": 5},
        # invalido
        "not json",
        # invalido (sin token)
        json.dumps({"timestamp": "2026-01-01", "price": 0.5, "size": 1}),
    ]
    p.write_text("\n".join(json.dumps(r) if isinstance(r, dict) else r for r in raws))
    trades = load_trades_from_jsonl(p)
    assert len(trades) == 2
    # Estan ordenados ascendentemente.
    assert trades[0].timestamp < trades[1].timestamp


def test_load_trades_missing_file_raises(tmp_path: Path):
    with pytest.raises(FileNotFoundError):
        load_trades_from_jsonl(tmp_path / "nope.jsonl")


def test_filter_trades_by_token_and_dates():
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    trades = [
        Trade(token_id="Y", side=Side.BUY, price=0.5, size=1, timestamp=base.replace(hour=10)),
        Trade(token_id="N", side=Side.BUY, price=0.5, size=1, timestamp=base.replace(hour=11)),
        Trade(token_id="Y", side=Side.SELL, price=0.5, size=1, timestamp=base.replace(hour=12)),
    ]
    out = filter_trades(trades, token_ids={"Y"})
    assert len(out) == 2
    out2 = filter_trades(
        trades, since=base.replace(hour=11), until=base.replace(hour=11, minute=59)
    )
    assert len(out2) == 1


def test_write_trades_jsonl(tmp_path: Path):
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    trades = [
        Trade(token_id="Y", side=Side.BUY, price=0.5, size=1, timestamp=base),
        Trade(token_id="N", side=Side.SELL, price=0.6, size=2, timestamp=base),
    ]
    p = tmp_path / "out.jsonl"
    n = write_trades_jsonl(p, trades)
    assert n == 2
    reloaded = load_trades_from_jsonl(p)
    assert len(reloaded) == 2
    assert {t.token_id for t in reloaded} == {"Y", "N"}
