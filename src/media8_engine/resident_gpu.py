"""Serial GPU work with a managed lease covering the worker's full lifetime."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable
from contextvars import Context
from dataclasses import dataclass
from typing import Any

from .job_queue import JobExecution, current_job
from .scheduler import ResourceScheduler

logger = logging.getLogger(__name__)


@dataclass
class _Work:
    run: Callable[[], Awaitable[dict[str, Any]]]
    result: asyncio.Future[dict[str, Any]]
    execution: JobExecution | None
    queued_at: float
    batch: str | None
    cache_key: tuple | None
    cancelled: bool = False

    def cancellation_pending(self) -> bool:
        return self.cancelled or (self.execution is not None and self.execution.cancellation_pending())


class ResidentGpuLane:
    def __init__(self, scheduler: ResourceScheduler, service: str, ttl: float,
                 stop_worker: Callable[[], Awaitable[dict[str, Any]]]) -> None:
        self.scheduler = scheduler
        self.service = service
        self.ttl = ttl
        self.stop_worker = stop_worker
        self._change = scheduler.resident_change(service)
        self._pending: deque[_Work] = deque()
        self._dispatcher: asyncio.Task[None] | None = None
        self._closed = False
        self._last_drain: dict[str, Any] = {}

    async def submit(self, run: Callable[[], Awaitable[dict[str, Any]]], *,
                     batch: str | None = None, cache_key: tuple | None = None) -> dict[str, Any]:
        if self._closed:
            raise RuntimeError(f"GPU lane closed: {self.service}")
        execution = current_job.get()
        if execution is not None:
            execution.waiting()
        work = _Work(run, asyncio.get_running_loop().create_future(), execution, time.monotonic(), batch, cache_key)
        self._pending.append(work)
        self._change.set()
        if self._dispatcher is None or self._dispatcher.done():
            self._dispatcher = asyncio.create_task(self._dispatch(), context=Context())
        try:
            return await asyncio.shield(work.result)
        except asyncio.CancelledError:
            work.cancelled = True
            work.result.cancel()
            self._change.set()
            raise

    def _drop_cancelled(self) -> None:
        while self._pending and self._pending[0].cancellation_pending():
            self._pending.popleft().result.cancel()

    async def _dispatch(self) -> None:
        while not self._closed:
            self._drop_cancelled()
            if not self._pending:
                return
            try:
                lease = await self.scheduler.acquire("media8-engine", self.service, "resident-window", managed=True)
            except (TimeoutError, ValueError) as exc:
                if not self._pending:
                    return
                work = self._pending.popleft()
                if not work.result.done():
                    work.result.set_exception(exc)
                continue

            drain_reason = "idle_timeout"
            active_elapsed = 0.0
            first_dispatch = True
            window_key = None
            preemption_at = None
            last_execution: JobExecution | None = None
            batches: dict[str | None, tuple[int, float]] = {}
            while not self._closed:
                self._change.clear()
                self._drop_cancelled()
                preemption_at = self.scheduler.resident_preemption_at(self.service)
                if preemption_at is not None and (not first_dispatch or not self._pending):
                    drain_reason = "preempted"
                    break
                if not self._pending:
                    try:
                        await asyncio.wait_for(self._change.wait(), timeout=self.ttl)
                    except TimeoutError:
                        break
                    continue
                if not first_dispatch and self._pending[0].cache_key != window_key:
                    drain_reason = "cache_key_changed"
                    break

                work = self._pending.popleft()
                first_dispatch = False
                window_key = work.cache_key
                last_execution = work.execution
                started = time.monotonic()
                token = current_job.set(work.execution)
                try:
                    if work.execution is not None:
                        work.execution.running()
                    payload = await work.run()
                    active_elapsed = time.monotonic() - started
                    count, wall = batches.get(work.batch, (0, 0.0))
                    batches[work.batch] = count + 1, wall + active_elapsed
                    payload.setdefault("performance", {})["resource_window"] = {
                        "wait_sec": round(started - work.queued_at, 6),
                        "lease_wait_sec": lease.wait_sec,
                        "active_sec": round(active_elapsed, 6),
                        "files_in_batch_window": count + 1,
                        "batch_active_sec": round(wall + active_elapsed, 6),
                        "previous_drain": dict(self._last_drain),
                    }
                    if work.cancellation_pending():
                        raise asyncio.CancelledError
                except asyncio.CancelledError:
                    drain_reason = "cancelled"
                    work.result.cancel()
                    break
                except Exception as exc:
                    drain_reason = "failed"
                    if not work.result.done():
                        work.result.set_exception(exc)
                    break
                else:
                    work.result.set_result(payload)
                finally:
                    active_elapsed = time.monotonic() - started
                    current_job.reset(token)

            drain_started = time.monotonic()
            preemption_wait = max(0.0, time.time() - preemption_at) if preemption_at is not None else None
            # A failed drain cannot give a different service a lease. Retry until
            # the worker acknowledges exit or the engine is taken out of service.
            while True:
                try:
                    evidence = await self.stop_worker()
                    break
                except Exception:
                    logger.exception("GPU worker did not confirm exit: %s", self.service)
                    await asyncio.sleep(2)
            self._last_drain = {
                "reason": "shutdown" if self._closed else drain_reason,
                "active_file_sec": round(active_elapsed, 6),
                "preemption_to_drain_sec": round(preemption_wait, 6) if preemption_wait is not None else None,
                "drain_sec": round(time.monotonic() - drain_started, 6),
                **evidence,
            }
            self.scheduler.record_resident_drain(lease.lease_id, self._last_drain)
            await self.scheduler.release(lease.lease_id)
            if last_execution is not None:
                try:
                    last_execution.record_gpu_drain(self._last_drain)
                except Exception:
                    logger.exception("Could not persist GPU drain metrics: %s", self.service)

    async def close(self) -> None:
        self._closed = True
        while self._pending:
            self._pending.popleft().result.cancel()
        self._change.set()
        if self._dispatcher is not None:
            await self._dispatcher
