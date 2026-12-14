from __future__ import annotations

import asyncio

import pytest

from polybot.risk.kill_switch import KillSwitch
from polybot.risk.limits import RiskLimits


@pytest.fixture
def limits() -> RiskLimits:
    return RiskLimits(
        max_daily_loss=10.0,
        max_position_per_market=40.0,
        max_total_exposure=150.0,
        min_edge_bps=300,
    )


def test_pause_resume(limits):
    ks = KillSwitch(limits=limits, daily_pnl_fn=lambda: 0.0)
    assert not ks.is_blocked()
    ks.pause("reconcile_drift")
    assert ks.is_blocked()
    ks.resume()
    assert not ks.is_blocked()


def test_trigger_is_idempotent(limits):
    ks = KillSwitch(limits=limits, daily_pnl_fn=lambda: 0.0)
    ks.trigger("reason 1")
    ks.trigger("reason 2")
    assert ks.state.reason == "reason 1"
    assert ks.state.triggered


@pytest.mark.asyncio
async def test_loop_triggers_on_loss(limits):
    triggered: list[str] = []

    async def on_trig(reason: str) -> None:
        triggered.append(reason)

    pnl = -100.0  # ya excede el limite

    ks = KillSwitch(
        limits=limits,
        daily_pnl_fn=lambda: pnl,
        on_trigger=on_trig,
        interval_sec=0.05,
    )
    ks.start()
    await asyncio.sleep(0.15)
    await ks.stop()

    assert ks.state.triggered
    assert triggered, "on_trigger callback no se llamo"
