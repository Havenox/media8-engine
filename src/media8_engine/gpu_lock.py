"""Semáforo único na RTX 5070 (12 GB VRAM) coordenando workloads pesados."""

from __future__ import annotations

import asyncio
import json
import logging
import subprocess
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, AsyncIterator

import httpx

logger = logging.getLogger(__name__)


def _unavailable_gpu_payload() -> dict[str, Any]:
    return {
        "gpu_available": False,
        "gpu_name": None,
        "vram_total_mb": None,
        "vram_free_mb": None,
        "vram_used_mb": None,
        "gpu_util_pct": None,
    }


def _opt_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return None


def _normalize_observer_gpu(data: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(data, dict) or not data.get("available"):
        return _unavailable_gpu_payload()
    return {
        "gpu_available": True,
        "gpu_name": data.get("name"),
        "vram_total_mb": _opt_int(data.get("vram_total_mb")),
        "vram_free_mb": _opt_int(data.get("vram_free_mb")),
        "vram_used_mb": _opt_int(data.get("vram_used_mb")),
        "gpu_util_pct": _opt_int(data.get("gpu_util_pct")),
    }


class GpuObserverClient:
    """Lê telemetria da GPU via snapshot em memória do media8-observer (zero nvidia-smi)."""

    def __init__(self, settings: Any, *, client: httpx.AsyncClient | None = None) -> None:
        self._url = str(getattr(settings, "observer_gpu_url", "") or "").strip()
        self._timeout = float(getattr(settings, "observer_gpu_timeout_sec", 0.3))
        self._ttl = float(getattr(settings, "observer_gpu_cache_ttl_sec", 1.5))
        self._client = client
        self._lock = asyncio.Lock()
        self._cached: dict[str, Any] | None = None
        self._cached_at: float = 0.0

    async def inspect(self, *, force_refresh: bool = False) -> dict[str, Any]:
        if not self._url:
            return _unavailable_gpu_payload()
        now = time.monotonic()
        if not force_refresh and self._cached is not None and (now - self._cached_at) < self._ttl:
            return dict(self._cached)
        async with self._lock:
            now = time.monotonic()
            if not force_refresh and self._cached is not None and (now - self._cached_at) < self._ttl:
                return dict(self._cached)
            try:
                if self._client is not None:
                    resp = await self._client.get(self._url, timeout=self._timeout)
                else:
                    async with httpx.AsyncClient(timeout=self._timeout) as tmp:
                        resp = await tmp.get(self._url)
                resp.raise_for_status()
                payload = _normalize_observer_gpu(resp.json())
            except Exception as exc:
                logger.debug("Observer GPU indisponível (%s): %s", self._url, exc)
                payload = _unavailable_gpu_payload()
            self._cached = payload
            self._cached_at = time.monotonic()
            return dict(payload)


async def inspect_gpu_async(
    settings: Any,
    *,
    client: httpx.AsyncClient | None = None,
    observer: GpuObserverClient | None = None,
    force_refresh: bool = False,
) -> dict[str, Any]:
    if observer is not None:
        return await observer.inspect(force_refresh=force_refresh)
    return await GpuObserverClient(settings, client=client).inspect(force_refresh=force_refresh)


def inspect_gpu() -> dict[str, Any]:
    try:
        res = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.total,memory.free,memory.used,utilization.gpu",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
        first = res.stdout.strip().splitlines()[0]
        name, total, free, used, util = [p.strip() for p in first.split(",", 4)]
        return {
            "gpu_available": True,
            "gpu_name": name,
            "vram_total_mb": int(total),
            "vram_free_mb": int(free),
            "vram_used_mb": int(used),
            "gpu_util_pct": int(util),
        }
    except Exception:
        return {
            "gpu_available": False,
            "gpu_name": None,
            "vram_total_mb": None,
            "vram_free_mb": None,
            "vram_used_mb": None,
            "gpu_util_pct": None,
        }


@lru_cache(maxsize=1)
def inspect_runtime_caps() -> dict[str, Any]:
    nvenc = False
    try:
        enc = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=5)
        nvenc = "h264_nvenc" in (enc.stdout or "")
    except Exception:
        nvenc = False

    providers: list[str] = []
    try:
        import onnxruntime as ort

        providers = list(ort.get_available_providers())
    except Exception:
        providers = []

    return {
        "nvenc_available": nvenc,
        "cuda_onnx_available": "CUDAExecutionProvider" in providers,
        "onnx_providers": providers,
    }


@dataclass
class GpuLease:
    lease_id: str
    owner: str
    service: str
    operation: str
    acquired_at: float
    expires_at: float


class GpuLockManager:
    """Serializa cargas GPU na RTX 5070 evitando OOM e concorrência cruzada."""

    def __init__(self, state_dir: Path, default_ttl_sec: int = 1800) -> None:
        self.state_dir = state_dir
        self.default_ttl_sec = default_ttl_sec
        self._state_lock = asyncio.Lock()
        self._sem = asyncio.Semaphore(1)
        self._current: GpuLease | None = None
        self._waiting: int = 0
        self._history: list[dict[str, Any]] = []

    def _evict_expired_sync(self) -> None:
        if self._current and time.time() > self._current.expires_at:
            expired = self._current
            self._current = None
            self._record_history(expired, status="expired")
            try:
                self._sem.release()
            except ValueError:
                pass

    def _record_history(self, lease: GpuLease, status: str) -> None:
        entry = {
            **asdict(lease),
            "released_at": round(time.time(), 3),
            "duration_sec": round(max(0.0, time.time() - lease.acquired_at), 3),
            "outcome": status,
        }
        self._history.insert(0, entry)
        del self._history[25:]
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            (self.state_dir / "gpu_lock_state.json").write_text(
                json.dumps({"current": asdict(self._current) if self._current else None, "recent": self._history[:10]}, indent=2),
                encoding="utf-8",
            )
        except OSError:
            pass

    async def acquire(
        self,
        owner: str,
        service: str,
        operation: str,
        ttl_sec: int | None = None,
        timeout_sec: float = 1200.0,
    ) -> GpuLease:
        async with self._state_lock:
            self._evict_expired_sync()
            self._waiting += 1
        try:
            await asyncio.wait_for(self._sem.acquire(), timeout=timeout_sec)
        except Exception:
            async with self._state_lock:
                self._waiting = max(0, self._waiting - 1)
            raise

        now = time.time()
        ttl = ttl_sec or self.default_ttl_sec
        lease = GpuLease(
            lease_id=uuid.uuid4().hex[:12],
            owner=owner,
            service=service,
            operation=operation,
            acquired_at=now,
            expires_at=now + ttl,
        )
        async with self._state_lock:
            self._waiting = max(0, self._waiting - 1)
            self._current = lease
        return lease

    async def release(self, lease_id: str) -> bool:
        async with self._state_lock:
            if self._current is None or self._current.lease_id != lease_id:
                return False
            finished = self._current
            self._current = None
            self._record_history(finished, status="released")
            try:
                self._sem.release()
            except ValueError:
                pass
            return True

    @asynccontextmanager
    async def hold(
        self,
        owner: str,
        service: str,
        operation: str,
        ttl_sec: int | None = None,
        timeout_sec: float = 1200.0,
    ) -> AsyncIterator[GpuLease]:
        lease = await self.acquire(owner=owner, service=service, operation=operation, ttl_sec=ttl_sec, timeout_sec=timeout_sec)
        try:
            yield lease
        finally:
            await self.release(lease.lease_id)

    async def status(self) -> dict[str, Any]:
        async with self._state_lock:
            self._evict_expired_sync()
            return {
                "busy": self._current is not None,
                "waiting": self._waiting,
                "current": asdict(self._current) if self._current else None,
                "recent": self._history[:10],
            }
