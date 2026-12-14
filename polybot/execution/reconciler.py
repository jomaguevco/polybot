"""Reconciliacion: compara posiciones internas vs Data API cada N segundos.

Si detecta drift > tolerancia (en notional USD por token, sumado), pausa el
kill_switch — el engine deja de aceptar nuevas signals hasta que el operador
revise y haga `polybot reconcile` manualmente.

Drift legitimo puede surgir por:
  - Fills que llegaron despues de un crash del bot.
  - Trades manuales del operador en la UI de Polymarket.
  - Bug del bot (lo mas peligroso — por eso pausamos antes de seguir).
"""
from __future__ import annotations

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass

from polybot.clients.data_api import DataApiClient
from polybot.data.store import Store
from polybot.models import Position
from polybot.observability.logger import get_logger, write_audit
from polybot.risk.kill_switch import KillSwitch

log = get_logger(__name__)


@dataclass(frozen=True)
class DriftEntry:
    token_id: str
    internal_size: float
    external_size: float

    @property
    def diff(self) -> float:
        return self.external_size - self.internal_size


@dataclass(frozen=True)
class ReconcileResult:
    drifts: tuple[DriftEntry, ...]
    pausing: bool
    reason: str | None


class Reconciler:
    """Tarea async que polea Data API cada `interval_sec`."""

    def __init__(
        self,
        *,
        store: Store,
        data_api: DataApiClient,
        kill_switch: KillSwitch,
        wallet: str,
        audit_log_path,
        interval_sec: float = 300.0,
        tolerance_shares: float = 0.5,
    ) -> None:
        if not wallet:
            raise ValueError("wallet vacia — no se puede reconciliar sin direccion")
        self.store = store
        self.data_api = data_api
        self.kill = kill_switch
        self.wallet = wallet
        self.audit_log_path = audit_log_path
        self.interval = interval_sec
        self.tolerance_shares = tolerance_shares
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        if self._task is not None:
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            await self._task
            self._task = None

    async def reconcile_once(self) -> ReconcileResult:
        try:
            external_raw = await self.data_api.get_user_positions(self.wallet)
        except Exception as e:  # noqa: BLE001
            log.warning("reconciler.fetch_failed", error=str(e))
            return ReconcileResult(drifts=(), pausing=False, reason=f"fetch_failed: {e}")

        external = _normalize_external(external_raw)
        internal = {p.token_id: p for p in self.store.get_positions() if p.size != 0}

        drifts: list[DriftEntry] = []
        token_ids = set(internal.keys()) | set(external.keys())
        for tid in token_ids:
            int_size = internal[tid].size if tid in internal else 0.0
            ext_size = external.get(tid, 0.0)
            if abs(ext_size - int_size) > self.tolerance_shares:
                drifts.append(
                    DriftEntry(
                        token_id=tid,
                        internal_size=int_size,
                        external_size=ext_size,
                    )
                )

        if drifts:
            reason = (
                f"drift detectado en {len(drifts)} token(s); "
                f"max_diff={max(abs(d.diff) for d in drifts):.4f} shares"
            )
            self.kill.pause(reason)
            write_audit(
                self.audit_log_path,
                "reconcile_drift",
                drifts=[
                    {
                        "token_id": d.token_id,
                        "internal": d.internal_size,
                        "external": d.external_size,
                        "diff": d.diff,
                    }
                    for d in drifts
                ],
                wallet=self.wallet,
            )
            log.warning("reconciler.drift", count=len(drifts), reason=reason)
            return ReconcileResult(drifts=tuple(drifts), pausing=True, reason=reason)

        log.info("reconciler.ok", n_positions=len(internal))
        return ReconcileResult(drifts=(), pausing=False, reason=None)

    async def _run(self) -> None:
        while not self._stop.is_set():
            try:
                await self.reconcile_once()
            except Exception as e:  # noqa: BLE001
                log.error("reconciler.loop_error", error=str(e))
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.interval)
            except asyncio.TimeoutError:
                continue


def _normalize_external(raw: Iterable[dict]) -> dict[str, float]:
    """Mapea response de Data API a {token_id: size_shares}.

    Data API responde con campos variables; toleramos varios casings.
    """
    out: dict[str, float] = {}
    for r in raw:
        tid = str(r.get("asset") or r.get("token_id") or r.get("tokenId") or "")
        if not tid:
            continue
        try:
            size = float(r.get("size") or r.get("balance") or r.get("amount") or 0.0)
        except (TypeError, ValueError):
            continue
        out[tid] = out.get(tid, 0.0) + size
    return out
