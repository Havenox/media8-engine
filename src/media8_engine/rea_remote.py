"""Controle de um job no REA enquanto a engine detém o lease de GPU."""

import asyncio
import logging
import re
import time
from contextlib import asynccontextmanager

import httpx

from .job_queue import current_job, report_job_stage

logger = logging.getLogger(__name__)
TERMINAL = {"cancelled", "failed", "completed"}
POLL_INTERVAL_SEC = 1.0
DECOMPOSE_TIMEOUT_SEC = 1800
CONFIRMATION_ALERT_SEC = 30


async def track(client, base, headers, submit, persist, *, job=None, reconcile=False, phase="video"):
    execution = current_job.get()
    started = time.monotonic()
    missing_since = None
    cancellation_sent = False
    cancellation_started = None
    alert_sent = False
    while True:
        try:
            if job is None:
                # Uma resposta perdida não prova que o REA não aceitou a submissão.
                response = await submit()
                response.raise_for_status()
                submitted = response.json()
                remote_id = submitted.get("job_id", "")
                if not isinstance(remote_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", remote_id):
                    raise ValueError("REA não retornou ID de job válido")
                persist({"job_id": remote_id})
                if execution is not None:
                    execution.record_remote_job(remote_id, phase)
                job = submitted

            remote_id = job["job_id"]
            endpoint = f"{base}/v1/jobs/{remote_id}"
            cancel = reconcile or bool(execution and execution.cancellation_pending())
            overdue = time.monotonic() - started > DECOMPOSE_TIMEOUT_SEC
            if (cancel or overdue) and cancellation_started is None:
                cancellation_started = time.monotonic()
            if (cancel or overdue) and not cancellation_sent:
                response = await client.post(endpoint + "/cancel", headers=headers, timeout=10)
            else:
                response = await client.get(endpoint, headers=headers, timeout=10)
            # A perda do registro num REA reiniciado deve ser confirmada pela próxima consulta.
            if response.status_code == 404:
                now = time.monotonic()
                if missing_since is not None and now - missing_since >= 5:
                    if reconcile:
                        return {"remote_status": "missing"}
                    if cancel:
                        if execution is not None:
                            execution.checkpoint()
                        raise asyncio.CancelledError
                    raise RuntimeError(f"Job REA {remote_id} desapareceu do satélite")
                missing_since = missing_since or now
                await asyncio.sleep(POLL_INTERVAL_SEC)
                continue
            response.raise_for_status()
            missing_since = None
            if cancel or overdue:
                cancellation_sent = True
            state = response.json()
            status = state["status"]
            if status in TERMINAL:
                if reconcile:
                    return {"job_id": remote_id, "remote_status": status, **(state.get("result") or {})}
                if cancel or (status == "cancelled" and not overdue):
                    if execution is not None:
                        execution.checkpoint()
                    raise asyncio.CancelledError
                if status != "completed" or overdue:
                    raise RuntimeError(state.get("error") or f"REA encerrou com status {status}")
                result = {"job_id": remote_id, **(state.get("result") or {})}
                persist(result)
                return result
            report_job_stage("rea:" + str(state.get("stage") or status))
        except httpx.HTTPStatusError as exc:
            if job is None and exc.response.status_code < 500 and exc.response.status_code not in (408, 429):
                raise
        except httpx.TransportError:
            pass
        if not alert_sent and (
            time.monotonic() - started > DECOMPOSE_TIMEOUT_SEC
            or cancellation_started is not None and time.monotonic() - cancellation_started > CONFIRMATION_ALERT_SEC
        ):
            logger.error("REA sem confirmação de término. Lease retido para evitar sobreposição de GPU.")
            alert_sent = True
        await asyncio.sleep(POLL_INTERVAL_SEC)

async def drain(client, base, headers):
    """Keep the lease until REA confirms that the CUDA process has exited."""
    started = time.monotonic()
    warned = False
    while True:
        try:
            reply = await client.post(base + "/v1/admin/drain", headers=headers, timeout=8)
            if reply.status_code == 404:
                # Compatibility during a staggered satellite upgrade: older REA
                # exits after its idle timeout and exposes that state on /health.
                reply = await client.get(base + "/health", headers=headers, timeout=8)
                if reply.is_success:
                    state = reply.json()
                    if (state.get("worker_active") is False and state.get("queue_depth") == 0
                            and state.get("running_job_id") is None):
                        return
            elif reply.is_success and reply.json().get("drained") is True:
                return
        except (httpx.TransportError, ValueError):
            pass
        if not warned and time.monotonic() - started > CONFIRMATION_ALERT_SEC:
            logger.error("Encerramento do processo GPU do REA ainda não confirmado. Lease retido.")
            warned = True
        await asyncio.sleep(POLL_INTERVAL_SEC)


@asynccontextmanager
async def exclusive(scheduler, client, base, headers, operation):
    async with scheduler.hold(owner="media8-engine", service="rea-video", operation=operation) as lease:
        execution = current_job.get()
        if execution is not None and lease is not None:
            execution.record_episode(lease_id=lease.lease_id)
        try:
            yield lease
        finally:
            await drain(client, base, headers)
