"""Controle de um job no REA enquanto a engine detém o lease de GPU."""

import asyncio
import logging
import re
import time

import httpx

from .job_queue import current_job, report_job_stage

logger = logging.getLogger(__name__)
TERMINAL = {"cancelled", "failed", "completed"}
POLL_INTERVAL_SEC = 1.0
DECOMPOSE_TIMEOUT_SEC = 1800
CONFIRMATION_ALERT_SEC = 30


async def track(client, base, headers, submit, persist, *, job=None, reconcile=False):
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
                    execution.record_remote_job(remote_id)
                job = submitted

            remote_id = job["job_id"]
            endpoint = f"{base}/v1/jobs/{remote_id}"
            cancel = reconcile or bool(execution and execution.cancel_requested)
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
