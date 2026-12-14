"""Resource-Aware Scheduler: orçamento VRAM + RAM WSL2 + slots por pool + afinidade de modelo quente."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections import Counter
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator

from media8_engine.gpu_lock import GpuLockManager
from media8_engine.job_queue import JobExecution, current_job

SERVICE_PROFILES: dict[str, tuple[str, int, int]] = {
    "background-remover": ("ai_heavy", 8000, 6500),
    "whisperx": ("ai_heavy", 6000, 6000),
    "m8-voicebox": ("ai_heavy", 5500, 6000),
    "rea-video": ("ai_light_gpu", 5500, 6500),
    "media8-qa": ("ai_light_gpu", 2200, 2800),
    "hf-renderer": ("render_hf", 2000, 256),
    "media8-wave": ("nvenc_fast", 400, 400),
    "media8-engine": ("nvenc_fast", 400, 400),
    "nvenc-fast": ("nvenc_fast", 400, 400),
    "slice-broll": ("nvenc_fast", 400, 400),
    "media-portaria": ("portaria_nvenc", 400, 400),
}
_DEFAULT_PROFILE = ("ai_heavy", 8000, 4000)
_EXCLUSIVE_SERVICES = frozenset({"background-remover", "whisperx", "m8-voicebox", "rea-video", "media8-qa", "hf-renderer"})
_RESIDENT_SERVICES = frozenset({"whisperx", "media8-qa", "m8-voicebox"})


@dataclass
class ScheduledLease:
    lease_id: str
    owner: str
    service: str
    operation: str
    pool: str
    vram_mb: int
    ram_mb: int
    acquired_at: float
    expires_at: float
    render_profile: str | None = None
    managed: bool = False
    wait_sec: float = 0.0
    drain: dict[str, Any] = field(default_factory=dict)


@dataclass
class _Waiter:
    seq: int
    owner: str
    service: str
    operation: str
    pool: str
    vram_mb: int
    ram_mb: int
    ttl_sec: int
    enqueued_at: float
    render_profile: str | None = None
    cancelled: bool = False
    execution: JobExecution | None = None


class ResourceScheduler(GpuLockManager):
    """Escalona operações concorrentes seguras por pool (VRAM + RAM + afinidade de modelo)."""

    def __init__(
        self,
        state_dir: Path,
        *,
        default_ttl_sec: int = 1800,
        default_acquire_timeout_sec: float = 3600.0,
        vram_budget_mb: int = 10500,
        ram_budget_mb: int = 9500,
        max_ai_heavy: int = 1,
        max_ai_light: int = 2,
        max_render_hf: int = 1,
        max_nvenc_fast: int = 3,
        max_heavy_streak: int = 5,
        hf_vram_mb: int | None = None,
        hf_ram_mb: int | None = None,
        rea_audio_vram_mb: int = 4500,
        rea_audio_ram_mb: int = 3500,
        rea_video_vram_mb: int = 5500,
        rea_video_ram_mb: int = 6500,
        webgl_extra_vram_mb: int = 1500,
        webgl_extra_ram_mb: int = 2048,
        webgl_timeout_sec: int = 3600,
        voicebox_vram_mb: int | None = None,
        voicebox_ram_mb: int | None = None,
    ) -> None:
        super().__init__(state_dir, default_ttl_sec=default_ttl_sec)
        self.default_acquire_timeout_sec = float(default_acquire_timeout_sec)
        self.vram_budget_mb = int(vram_budget_mb)
        self.ram_budget_mb = int(ram_budget_mb)
        self._service_profiles: dict[str, tuple[str, int, int]] = dict(SERVICE_PROFILES)
        if min(rea_audio_vram_mb, rea_audio_ram_mb, rea_video_vram_mb, rea_video_ram_mb) <= 0:
            raise ValueError("Reservas do REA precisam ser positivas")
        self._rea_audio_profile = ("ai_light_gpu", rea_audio_vram_mb, rea_audio_ram_mb)
        self._service_profiles["rea-video"] = ("ai_light_gpu", rea_video_vram_mb, rea_video_ram_mb)
        if hf_vram_mb is not None or hf_ram_mb is not None:
            pool_hf, def_vram, def_ram = self._service_profiles["hf-renderer"]
            self._service_profiles["hf-renderer"] = (
                pool_hf,
                int(hf_vram_mb if hf_vram_mb is not None else def_vram),
                int(hf_ram_mb if hf_ram_mb is not None else def_ram),
            )
        if webgl_extra_vram_mb < 0 or webgl_extra_ram_mb < 0 or webgl_timeout_sec <= 0:
            raise ValueError("Reserva ou timeout de WebGL inválido")
        self.webgl_extra_vram_mb = webgl_extra_vram_mb
        self.webgl_extra_ram_mb = webgl_extra_ram_mb
        self.webgl_timeout_sec = webgl_timeout_sec
        if voicebox_vram_mb is not None or voicebox_ram_mb is not None:
            pool_vb, def_vb_vram, def_vb_ram = self._service_profiles["m8-voicebox"]
            self._service_profiles["m8-voicebox"] = (
                pool_vb,
                int(voicebox_vram_mb if voicebox_vram_mb is not None else def_vb_vram),
                int(voicebox_ram_mb if voicebox_ram_mb is not None else def_vb_ram),
            )
        self.pool_limits: dict[str, int] = {
            "ai_heavy": max(1, int(max_ai_heavy)),
            "ai_light_gpu": max(1, int(max_ai_light)),
            "render_hf": max(1, int(max_render_hf)),
            "nvenc_fast": max(1, int(max_nvenc_fast)),
            "portaria_nvenc": 1,
        }
        self.max_heavy_streak = max(1, int(max_heavy_streak))
        self.anti_starvation_sec = 180.0

        self._cond = asyncio.Condition()
        self._seq = 0
        self._active_leases: dict[str, ScheduledLease] = {}
        self._waiters: list[_Waiter] = []
        self._resident_changes = {service: asyncio.Event() for service in _RESIDENT_SERVICES}
        self._last_heavy_service: str | None = None
        self._last_heavy_released_at: float = 0.0
        self._heavy_streak: int = 0

    def _profile_for(self, service: str) -> tuple[str, int, int]:
        return self._service_profiles.get(service, _DEFAULT_PROFILE)

    def _persist_state(self) -> None:
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            active_list = [asdict(l) for l in self._active_leases.values()]
            (self.state_dir / "gpu_lock_state.json").write_text(
                json.dumps(
                    {
                        "current": active_list[0] if active_list else None,
                        "active": active_list,
                        "recent": self._history[:10],
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
        except OSError:
            pass

    def _evict_expired_sync(self) -> int:
        now = time.time()
        expired_ids = [lid for lid, lease in self._active_leases.items() if not lease.managed and now > lease.expires_at]
        if not expired_ids:
            return 0
        for lid in expired_ids:
            lease = self._active_leases.pop(lid)
            self._record_lease_history(lease, status="expired")
        self._persist_state()
        return len(expired_ids)

    def _record_lease_history(self, lease: ScheduledLease, status: str) -> None:
        entry = {
            **asdict(lease),
            "released_at": round(time.time(), 3),
            "duration_sec": round(max(0.0, time.time() - lease.acquired_at), 3),
            "outcome": status,
        }
        self._history.insert(0, entry)
        del self._history[25:]

    def rea_drain_requested(self) -> bool:
        return any(waiter.service != "rea-video" and not waiter.cancelled for waiter in self._waiters)

    def resident_change(self, service: str) -> asyncio.Event:
        return self._resident_changes[service]

    def resident_drain_requested(self, service: str) -> bool:
        return self.resident_preemption_at(service) is not None

    def resident_preemption_at(self, service: str) -> float | None:
        return min((waiter.enqueued_at for waiter in self._waiters
                    if waiter.service != service and not waiter.cancelled), default=None)

    def active_lease_id(self, service: str) -> str | None:
        for lease in self._active_leases.values():
            if lease.service == service:
                return lease.lease_id
        return None

    def record_resident_drain(self, lease_id: str, result: dict[str, Any]) -> None:
        self._active_leases[lease_id].drain = result

    def _can_admit(self, w: _Waiter) -> bool:
        if w.execution is not None and w.execution.cancel_requested and not w.execution.committed:
            return False
        if w.service == "rea-video":
            # REA owns an exclusive GPU window. Editing work queued during that window
            # runs as soon as REA drains, ahead of subsequent episodes or waves.
            if self._active_leases or any(
                waiter.service != "rea-video" and not waiter.cancelled
                and (waiter.service not in _RESIDENT_SERVICES or waiter.seq < w.seq)
                for waiter in self._waiters
            ):
                return False
        elif any(lease.service == "rea-video" for lease in self._active_leases.values()):
            return False
        if w.service in _RESIDENT_SERVICES and self._active_leases:
            return False
        if any(lease.service in _RESIDENT_SERVICES for lease in self._active_leases.values()):
            return False
        if w.service in _EXCLUSIVE_SERVICES and any(
            lease.service in _EXCLUSIVE_SERVICES and lease.service != w.service
            for lease in self._active_leases.values()
        ):
            return False
        if w.service in _RESIDENT_SERVICES and any(
            other.seq < w.seq and other.service != w.service and not other.cancelled
            for other in self._waiters
        ):
            return False
        pool_counts = Counter(l.pool for l in self._active_leases.values())
        if w.pool == "portaria_nvenc" and (
            any(lease.service in _EXCLUSIVE_SERVICES for lease in self._active_leases.values())
            or any(q.pool == "render_hf" and not q.cancelled for q in self._waiters)
        ):
            return False
        if w.service in _EXCLUSIVE_SERVICES and pool_counts["portaria_nvenc"]:
            return False
        if w.pool == "render_hf":
            if any(l.render_profile == "webgl-heavy" for l in self._active_leases.values()):
                return False
            if w.render_profile == "webgl-heavy" and pool_counts[w.pool]:
                return False
            if any(q.pool == w.pool and not q.cancelled and q.render_profile == "webgl-heavy" and q.seq < w.seq for q in self._waiters):
                return False
        if pool_counts[w.pool] >= self.pool_limits.get(w.pool, 1):
            return False
        used_vram = sum(l.vram_mb for l in self._active_leases.values())
        used_ram = sum(l.ram_mb for l in self._active_leases.values())
        return (used_vram + w.vram_mb <= self.vram_budget_mb) and (used_ram + w.ram_mb <= self.ram_budget_mb)

    def _pick_next_eligible_seq(self) -> int | None:
        eligible = [w for w in self._waiters if not w.cancelled and self._can_admit(w)]
        if not eligible:
            return None
        now = time.time()
        # Afinidade de modelo quente no pool ai_heavy sem causar starvation
        if (
            self._last_heavy_service
            and (now - self._last_heavy_released_at) <= 60.0
            and self._heavy_streak < self.max_heavy_streak
        ):
            starved = [w for w in eligible if (now - w.enqueued_at) >= self.anti_starvation_sec]
            if starved:
                return min(starved, key=lambda w: w.seq).seq
            affinity_hits = [
                w for w in eligible if w.pool == "ai_heavy" and w.service == self._last_heavy_service
            ]
            if affinity_hits:
                # Prefere o waiter de afinidade se não houver outro pool independente à frente, ou sempre drena heavy
                non_heavy_ahead = [w for w in eligible if w.pool != "ai_heavy" and w.seq < affinity_hits[0].seq]
                if not non_heavy_ahead:
                    return affinity_hits[0].seq
        return min(eligible, key=lambda w: w.seq).seq

    async def acquire(
        self,
        owner: str,
        service: str,
        operation: str,
        ttl_sec: int | None = None,
        timeout_sec: float | None = None,
        render_profile: str | None = None,
        managed: bool = False,
    ) -> ScheduledLease:  # type: ignore[override]
        if service == "bgremover":
            service = "background-remover"
        if service == "rea-video" and operation.startswith("series-audio:"):
            pool, vram_mb, ram_mb = self._rea_audio_profile
        else:
            pool, vram_mb, ram_mb = self._profile_for(service)
        ttl = int(ttl_sec or self.default_ttl_sec)
        if render_profile not in (None,"dom-2d","webgl-light","webgl-heavy") or (render_profile and pool != "render_hf"):
            raise ValueError("Perfil de render inválido")
        if render_profile == "webgl-heavy":
            vram_mb += self.webgl_extra_vram_mb
            ram_mb += self.webgl_extra_ram_mb
            ttl = max(ttl, self.webgl_timeout_sec)
        if ram_mb > self.ram_budget_mb or vram_mb > self.vram_budget_mb:
            raise ValueError(f"Reserva excede orçamento para {service}: RAM={ram_mb} MB VRAM={vram_mb} MB")
        wait_timeout = float(timeout_sec if timeout_sec is not None else self.default_acquire_timeout_sec)
        execution = current_job.get()
        if execution is not None:
            execution.waiting()

        async with self._cond:
            self._seq += 1
            waiter = _Waiter(
                seq=self._seq,
                owner=owner,
                service=service,
                operation=operation,
                pool=pool,
                vram_mb=vram_mb,
                ram_mb=ram_mb,
                ttl_sec=ttl,
                enqueued_at=time.time(), render_profile=render_profile,
                execution=execution,
            )
            self._waiters.append(waiter)
            for change in self._resident_changes.values():
                change.set()
            deadline = time.monotonic() + wait_timeout
            try:
                while True:
                    if execution is not None:
                        execution.checkpoint()
                    if self._evict_expired_sync():
                        self._cond.notify_all()
                    if self._pick_next_eligible_seq() == waiter.seq:
                        if execution is not None:
                            execution.running()
                        self._waiters.remove(waiter)
                        now = time.time()
                        lease = ScheduledLease(
                            lease_id=uuid.uuid4().hex[:12],
                            owner=owner,
                            service=service,
                            operation=operation,
                            pool=pool,
                            vram_mb=vram_mb,
                            ram_mb=ram_mb,
                            acquired_at=now,
                            expires_at=now + ttl, render_profile=render_profile, managed=managed,
                            wait_sec=round(now - waiter.enqueued_at, 6),
                        )
                        self._active_leases[lease.lease_id] = lease
                        if pool == "ai_heavy":
                            if service == self._last_heavy_service:
                                self._heavy_streak += 1
                            else:
                                self._last_heavy_service = service
                                self._heavy_streak = 1
                        self._persist_state()
                        self._cond.notify_all()
                        return lease

                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        raise TimeoutError(f"Timeout ({wait_timeout}s) aguardando recurso para {service}:{operation}")
                    next_exp = min(
                        (lease.expires_at for lease in self._active_leases.values() if not lease.managed),
                        default=None,
                    )
                    sleep_cap = 15.0
                    if next_exp is not None:
                        sleep_cap = min(sleep_cap, max(0.05, next_exp - time.time()))
                    try:
                        async with asyncio.timeout(min(rem, sleep_cap)):
                            await self._cond.wait()
                    except TimeoutError:
                        # Acorda periodicamente para checar expiração de leases
                        continue
            except BaseException:
                waiter.cancelled = True
                if waiter in self._waiters:
                    self._waiters.remove(waiter)
                self._cond.notify_all()
                raise

    async def renew(
        self,
        lease_id: str,
        ttl_sec: int | None = None,
        *,
        allow_managed: bool = False,
    ) -> ScheduledLease | None:
        async with self._cond:
            if self._evict_expired_sync():
                self._cond.notify_all()
            lease = self._active_leases.get(lease_id)
            if lease is None or (lease.managed and not allow_managed):
                return None
            ttl = int(ttl_sec or self.default_ttl_sec)
            lease.expires_at = time.time() + ttl
            self._persist_state()
            return lease

    async def release(self, lease_id: str, *, allow_managed: bool = True) -> bool:
        async with self._cond:
            lease = self._active_leases.get(lease_id)
            if lease is None or (lease.managed and not allow_managed):
                return False
            del self._active_leases[lease_id]
            if lease.pool == "ai_heavy":
                self._last_heavy_service = lease.service
                self._last_heavy_released_at = time.time()
            self._record_lease_history(lease, status="released")
            self._persist_state()
            self._cond.notify_all()
            return True

    @asynccontextmanager
    async def hold(
        self,
        owner: str,
        service: str,
        operation: str,
        ttl_sec: int | None = None,
        timeout_sec: float | None = None,
        render_profile: str | None = None,
        managed: bool = False,
    ) -> AsyncIterator[ScheduledLease]:  # type: ignore[override]
        lease = await self.acquire(
            owner=owner,
            service=service,
            operation=operation,
            ttl_sec=ttl_sec,
            timeout_sec=timeout_sec, render_profile=render_profile, managed=True,
        )
        try:
            yield lease
        finally:
            await self.release(lease.lease_id)

    async def status(self) -> dict[str, Any]:
        async with self._cond:
            if self._evict_expired_sync():
                self._cond.notify_all()
            active = [asdict(l) for l in self._active_leases.values()]
            used_vram = sum(l.vram_mb for l in self._active_leases.values())
            used_ram = sum(l.ram_mb for l in self._active_leases.values())
            pool_active = dict(Counter(l.pool for l in self._active_leases.values()))
            waiting_pools = dict(Counter(w.pool for w in self._waiters if not w.cancelled))
            return {
                "busy": bool(active),
                "waiting": len(self._waiters),
                "current": active[0] if active else None,
                "active": active,
                "vram_budget_mb": self.vram_budget_mb,
                "vram_reserved_mb": used_vram,
                "ram_budget_mb": self.ram_budget_mb,
                "ram_reserved_mb": used_ram,
                "pool_limits": dict(self.pool_limits),
                "render_hf_effective": 1 if any(x.render_profile == "webgl-heavy" for x in [*self._active_leases.values(), *self._waiters]) else self.pool_limits["render_hf"],
                "render_hf_reason": "webgl-heavy" if any(x.render_profile=="webgl-heavy" for x in [*self._active_leases.values(),*self._waiters]) else "configured",
                "webgl_extra_vram_mb": self.webgl_extra_vram_mb,
                "webgl_extra_ram_mb": self.webgl_extra_ram_mb,
                "webgl_timeout_sec": self.webgl_timeout_sec,
                "queue": [
                    {key: value for key, value in vars(w).items() if key != "execution"}
                    for w in self._waiters
                ],
                "pool_active": pool_active,
                "waiting_by_pool": waiting_pools,
                "last_heavy_service": self._last_heavy_service,
                "recent": self._history[:10],
            }
