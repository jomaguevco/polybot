from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from polybot.data.store import Store
from polybot.execution.reconciler import Reconciler, _normalize_external
from polybot.models import Outcome, Position
from polybot.risk.kill_switch import KillSwitch
from polybot.risk.limits import RiskLimits


class FakeDataApi:
    def __init__(self, response):
        self._response = response
        self.calls = 0

    async def get_user_positions(self, wallet):
        self.calls += 1
        if isinstance(self._response, Exception):
            raise self._response
        return self._response

    async def aclose(self):
        pass


def _make_kill():
    limits = RiskLimits(
        max_daily_loss=100, max_position_per_market=100, max_total_exposure=100, min_edge_bps=0
    )
    return KillSwitch(limits=limits, daily_pnl_fn=lambda: 0.0)


def test_normalize_external_handles_variants():
    raw = [
        {"asset": "tok-1", "size": "10.5"},
        {"token_id": "tok-2", "balance": 5},
        {"tokenId": "tok-3", "amount": "2.5"},
        {"asset": "tok-1", "size": "1.0"},  # mismo token, suma
        {"unrelated": True},
    ]
    out = _normalize_external(raw)
    assert out["tok-1"] == pytest.approx(11.5)
    assert out["tok-2"] == pytest.approx(5.0)
    assert out["tok-3"] == pytest.approx(2.5)


@pytest.mark.asyncio
async def test_reconcile_no_drift(tmp_path: Path):
    store = Store(f"sqlite:///{tmp_path / 'r.db'}")
    store.init_schema()
    store.upsert_position(
        Position(token_id="Y", market_condition_id="cid", outcome=Outcome.YES, size=10, avg_price=0.5)
    )
    api = FakeDataApi([{"asset": "Y", "size": 10.0}])
    kill = _make_kill()
    rec = Reconciler(
        store=store,
        data_api=api,
        kill_switch=kill,
        wallet="0xWallet",
        audit_log_path=tmp_path / "audit.jsonl",
    )
    result = await rec.reconcile_once()
    assert not result.pausing
    assert result.drifts == ()
    assert not kill.state.paused


@pytest.mark.asyncio
async def test_reconcile_drift_pauses_kill_switch(tmp_path: Path):
    store = Store(f"sqlite:///{tmp_path / 'r2.db'}")
    store.init_schema()
    store.upsert_position(
        Position(token_id="Y", market_condition_id="cid", outcome=Outcome.YES, size=10, avg_price=0.5)
    )
    # External tiene 15 shares -> drift de 5.
    api = FakeDataApi([{"asset": "Y", "size": 15.0}])
    kill = _make_kill()
    rec = Reconciler(
        store=store,
        data_api=api,
        kill_switch=kill,
        wallet="0xWallet",
        audit_log_path=tmp_path / "audit2.jsonl",
        tolerance_shares=0.5,
    )
    result = await rec.reconcile_once()
    assert result.pausing
    assert len(result.drifts) == 1
    assert result.drifts[0].diff == pytest.approx(5.0)
    assert kill.state.paused


@pytest.mark.asyncio
async def test_reconcile_extra_external_token(tmp_path: Path):
    """Posicion en data API que no esta en store local — drift."""
    store = Store(f"sqlite:///{tmp_path / 'r3.db'}")
    store.init_schema()
    api = FakeDataApi([{"asset": "X", "size": 5.0}])
    kill = _make_kill()
    rec = Reconciler(
        store=store,
        data_api=api,
        kill_switch=kill,
        wallet="0xWallet",
        audit_log_path=tmp_path / "audit3.jsonl",
    )
    result = await rec.reconcile_once()
    assert result.pausing


@pytest.mark.asyncio
async def test_reconcile_within_tolerance(tmp_path: Path):
    store = Store(f"sqlite:///{tmp_path / 'r4.db'}")
    store.init_schema()
    store.upsert_position(
        Position(token_id="Y", market_condition_id="cid", outcome=Outcome.YES, size=10, avg_price=0.5)
    )
    api = FakeDataApi([{"asset": "Y", "size": 10.3}])  # diff 0.3 < tol 0.5
    kill = _make_kill()
    rec = Reconciler(
        store=store,
        data_api=api,
        kill_switch=kill,
        wallet="0xWallet",
        audit_log_path=tmp_path / "audit4.jsonl",
        tolerance_shares=0.5,
    )
    result = await rec.reconcile_once()
    assert not result.pausing


@pytest.mark.asyncio
async def test_reconcile_fetch_error_does_not_pause(tmp_path: Path):
    store = Store(f"sqlite:///{tmp_path / 'r5.db'}")
    store.init_schema()
    api = FakeDataApi(RuntimeError("network down"))
    kill = _make_kill()
    rec = Reconciler(
        store=store,
        data_api=api,
        kill_switch=kill,
        wallet="0xWallet",
        audit_log_path=tmp_path / "audit5.jsonl",
    )
    result = await rec.reconcile_once()
    assert not result.pausing  # error de red != drift confirmado
    assert "fetch_failed" in (result.reason or "")


def test_reconciler_requires_wallet(tmp_path: Path):
    store = Store(f"sqlite:///{tmp_path / 'r6.db'}")
    store.init_schema()
    api = FakeDataApi([])
    kill = _make_kill()
    with pytest.raises(ValueError, match="wallet"):
        Reconciler(
            store=store,
            data_api=api,
            kill_switch=kill,
            wallet="",
            audit_log_path=tmp_path / "audit6.jsonl",
        )


@pytest.mark.asyncio
async def test_reconciler_loop_stops_cleanly(tmp_path: Path):
    store = Store(f"sqlite:///{tmp_path / 'r7.db'}")
    store.init_schema()
    api = FakeDataApi([])
    kill = _make_kill()
    rec = Reconciler(
        store=store,
        data_api=api,
        kill_switch=kill,
        wallet="0xWallet",
        audit_log_path=tmp_path / "audit7.jsonl",
        interval_sec=0.05,
    )
    rec.start()
    await asyncio.sleep(0.15)
    await rec.stop()
    assert api.calls >= 1
