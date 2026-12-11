"""Fila assíncrona persistente para operações e lotes da engine."""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import sqlite3
import threading
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import HTTPException

logger = logging.getLogger(__name__)
ACTIVE_STATES = ("queued", "waiting_resource", "running", "cancelling")
TERMINAL_STATES = ("completed", "failed", "cancelled")


@dataclass
class JobExecution:
    queue: EngineJobQueue
    job_id: str
    cancel_requested: bool = False
    committed: bool = False

    def checkpoint(self) -> None:
        if self.cancel_requested and not self.committed:
            raise asyncio.CancelledError

    def waiting(self) -> None:
        self.checkpoint()
        self.queue._transition(self.job_id, "waiting_resource")

    def running(self) -> None:
        self.checkpoint()
        self.queue._transition(self.job_id, "running")

    def record_remote_job(self, remote_job_id: str) -> None:
        with self.queue._lock, self.queue._connect() as conn:
            conn.execute(
                "UPDATE engine_jobs SET remote_job_id = ? WHERE job_id = ?",
                (remote_job_id, self.job_id),
            )

    def record_progress(self, progress: dict[str, Any]) -> None:
        with self.queue._lock, self.queue._connect() as conn:
            conn.execute(
                "UPDATE engine_jobs SET progress_json = ? WHERE job_id = ?",
                (json.dumps(progress, ensure_ascii=False), self.job_id),
            )


current_job: contextvars.ContextVar[JobExecution | None] = contextvars.ContextVar("m8_current_job", default=None)


def report_job_stage(stage: str) -> None:
    execution = current_job.get()
    if execution is not None and stage:
        execution.queue.update_stage(execution.job_id, stage)


class EngineJobQueue:
    """Mantém as transições locais e o cancelamento de lotes no SQLite."""

    def __init__(self, state_dir: Path, *, history_retention_days: int = 7) -> None:
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.state_dir / "engine_jobs.db"
        self.history_retention_sec = max(3600, int(history_retention_days) * 86400)
        self._lock = threading.RLock()
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._executions: dict[str, JobExecution] = {}
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS engine_jobs (
                    job_id TEXT PRIMARY KEY, batch_id TEXT, project_id TEXT, operation TEXT NOT NULL,
                    status TEXT NOT NULL, stage TEXT NOT NULL DEFAULT 'queued', created_at REAL NOT NULL,
                    started_at REAL, finished_at REAL, result_json TEXT, error TEXT
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_engine_jobs_batch ON engine_jobs (batch_id)")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS engine_cancelled_batches (
                    batch_id TEXT PRIMARY KEY, requested_at REAL NOT NULL, reason TEXT NOT NULL
                )
                """
            )
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(engine_jobs)")}
            for name, data_type in (
                ("cancel_requested_at", "REAL"), ("cancelled_at", "REAL"),
                ("cancel_reason", "TEXT"), ("remote_job_id", "TEXT"),
                ("wait_elapsed", "REAL NOT NULL DEFAULT 0"), ("run_elapsed", "REAL NOT NULL DEFAULT 0"),
                ("phase_at", "REAL"), ("progress_json", "TEXT"),
            ):
                if name not in columns:
                    conn.execute(f"ALTER TABLE engine_jobs ADD COLUMN {name} {data_type}")
            now = time.time()
            conn.execute(
                """
                UPDATE engine_jobs
                SET run_elapsed = run_elapsed + CASE WHEN status IN ('running','cancelling')
                    THEN MAX(0, ? - COALESCE(phase_at, started_at, ?)) ELSE 0 END,
                    wait_elapsed = wait_elapsed + CASE WHEN status IN ('queued','waiting_resource')
                    THEN MAX(0, ? - COALESCE(phase_at, created_at)) ELSE 0 END,
                    status = CASE WHEN cancel_requested_at IS NULL THEN 'failed' ELSE 'cancelled' END,
                    stage = 'engine_restart_orphaned', error = 'engine_restart_orphaned',
                    cancelled_at = CASE WHEN cancel_requested_at IS NOT NULL THEN ? END,
                    cancel_reason = 'engine_restart_orphaned', finished_at = ?
                WHERE status IN ('queued','waiting_resource','running','cancelling')
                """,
                (now, now, now, now, now),
            )
            cutoff = now - self.history_retention_sec
            conn.execute(
                "DELETE FROM engine_jobs WHERE status IN ('completed','failed','cancelled') AND created_at < ?",
                (cutoff,),
            )

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        result = dict(row)
        status = result["status"]
        wait = result.pop("wait_elapsed")
        run = result.pop("run_elapsed")
        phase_at = result.pop("phase_at")
        if phase_at is not None:
            elapsed = max(0, time.time() - phase_at)
            if status in ("queued", "waiting_resource"):
                wait += elapsed
            elif status in ("running", "cancelling"):
                run += elapsed
        elif result["started_at"] is not None and status in TERMINAL_STATES and not (wait or run):
            wait = max(0, result["started_at"] - result["created_at"])
            run = max(0, (result["finished_at"] or result["started_at"]) - result["started_at"])
        result["wait_duration_sec"] = result["wait_sec"] = round(wait, 3)
        result["run_duration_sec"] = result["run_sec"] = round(run, 3)
        raw = result.pop("result_json")
        result["result"] = json.loads(raw) if raw else None
        progress = result.pop("progress_json")
        result["progress"] = json.loads(progress) if progress else None
        if result["operation"] == "render" and result["progress"]:
            result.update(result["progress"])
        return result

    def _transition(
        self, job_id: str, status: str, *, result: Any = None, error: str | None = None,
    ) -> None:
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE engine_jobs SET
                    wait_elapsed = wait_elapsed + CASE WHEN status IN ('queued','waiting_resource')
                        THEN MAX(0, :now - COALESCE(phase_at, created_at)) ELSE 0 END,
                    run_elapsed = run_elapsed + CASE WHEN status IN ('running','cancelling')
                        THEN MAX(0, :now - COALESCE(phase_at, started_at, :now)) ELSE 0 END,
                    phase_at = :now, status = :status, stage = :status,
                    started_at = CASE WHEN :status = 'running' THEN COALESCE(started_at, :now) ELSE started_at END,
                    finished_at = CASE WHEN :status IN ('completed','failed','cancelled') THEN :now END,
                    cancelled_at = CASE WHEN :status = 'cancelled' THEN :now END,
                    result_json = :result, error = :error
                WHERE job_id = :job_id AND status NOT IN ('completed','failed','cancelled') AND status != :status
                """,
                {"job_id": job_id, "status": status, "now": now, "error": error,
                 "result": json.dumps(result, ensure_ascii=False, default=str) if result is not None else None},
            )

    def submit_async(
        self,
        coro_factory: Callable[[], Awaitable[Any]],
        *,
        project_id: str | None,
        operation: str,
        batch_id: str | None = None,
        requires_resource: bool = False,
        initial_progress: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        job_id = uuid.uuid4().hex[:12]
        now = time.time()
        with self._lock, self._connect() as conn:
            if batch_id and conn.execute(
                "SELECT 1 FROM engine_cancelled_batches WHERE batch_id = ?", (batch_id,),
            ).fetchone():
                raise HTTPException(status_code=409, detail=f"Lote cancelado: {batch_id}")
            conn.execute(
                """
                INSERT INTO engine_jobs (job_id, batch_id, project_id, operation, status, stage, created_at, phase_at, progress_json)
                VALUES (?, ?, ?, ?, 'queued', 'queued', ?, ?, ?)
                """,
                (job_id, batch_id, project_id, operation, now, now,
                 json.dumps(initial_progress) if initial_progress else None),
            )

        execution = JobExecution(self, job_id)

        async def runner() -> None:
            token = current_job.set(execution)
            try:
                execution.checkpoint()
                if not requires_resource:
                    execution.running()
                result = await coro_factory()
                execution.checkpoint()
                self._transition(job_id, "completed", result=result)
            except asyncio.CancelledError:
                self._transition(job_id, "cancelled", error="Execução interrompida")
            except Exception as exc:
                detail = None
                if isinstance(exc, HTTPException):
                    error = f"HTTP {exc.status_code}: {exc.detail}"
                    if isinstance(exc.detail, dict):
                        detail = {"status_code": exc.status_code, **exc.detail}
                else:
                    logger.exception("Falha no job %s (%s)", job_id, operation)
                    error = f"{getattr(exc, 'error_code', None) or type(exc).__name__}: {exc}"
                self._transition(job_id, "failed", error=error, result=detail)
            finally:
                current_job.reset(token)

        def forget_task(_: asyncio.Task[None]) -> None:
            self._tasks.pop(job_id, None)
            self._executions.pop(job_id, None)

        self._executions[job_id] = execution
        task = asyncio.create_task(runner())
        self._tasks[job_id] = task
        task.add_done_callback(forget_task)
        return {
            "accepted": True, "job_id": job_id, "batch_id": batch_id,
            "project_id": project_id, "operation": operation, "status": "queued",
        }

    def update_stage(self, job_id: str, stage: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE engine_jobs SET stage = ? WHERE job_id = ? AND status IN ('queued','running')",
                (stage.strip()[:160], job_id),
            )

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM engine_jobs WHERE job_id = ?", (job_id,)).fetchone()
            return self._row_to_dict(row) if row else None

    def list_jobs(
        self, *, batch_id: str | None = None, project_id: str | None = None,
        status: str | None = None, limit: int = 50,
    ) -> list[dict[str, Any]]:
        filters = {"batch_id": batch_id, "project_id": project_id, "status": status}
        clauses = [f"{key} = ?" for key, value in filters.items() if value]
        where = "WHERE " + " AND ".join(clauses) if clauses else ""
        params = [value for value in filters.values() if value]
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM engine_jobs {where} ORDER BY created_at DESC LIMIT ?",
                (*params, max(1, min(500, int(limit)))),
            )
            return [self._row_to_dict(row) for row in rows]

    def get_batch_summary(self, batch_id: str) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            grouped = conn.execute(
                "SELECT status, COUNT(*) AS total FROM engine_jobs WHERE batch_id = ? GROUP BY status",
                (batch_id,),
            ).fetchall()
            cancellation = conn.execute(
                "SELECT requested_at, reason FROM engine_cancelled_batches WHERE batch_id = ?", (batch_id,),
            ).fetchone()
            if not grouped and cancellation is None:
                raise FileNotFoundError(f"Lote não encontrado: {batch_id}")
            counts = dict.fromkeys((*ACTIVE_STATES, *TERMINAL_STATES), 0)
            counts.update({row["status"]: row["total"] for row in grouped})
            return {
                "batch_id": batch_id, "done": not any(counts[state] for state in ACTIVE_STATES),
                "total": sum(counts.values()), **counts,
                "cancel_requested_at": cancellation["requested_at"] if cancellation else None,
                "cancel_reason": cancellation["reason"] if cancellation else None,
                "items": self.list_jobs(batch_id=batch_id, limit=500),
            }

    def cancel_job(self, job_id: str, *, reason: str = "user_requested") -> dict[str, Any]:
        rec = self.get_job(job_id)
        if rec is None:
            raise FileNotFoundError(f"Job não encontrado: {job_id}")
        if rec["status"] in TERMINAL_STATES or rec["status"] == "cancelling":
            return rec
        execution = self._executions.get(job_id)
        if execution is not None and execution.committed:
            return rec
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE engine_jobs SET cancel_requested_at = ?, cancel_reason = ? WHERE job_id = ?",
                (time.time(), reason, job_id),
            )
        if execution is not None:
            execution.cancel_requested = True
        if rec["status"] in ("queued", "waiting_resource"):
            self._transition(job_id, "cancelled", error="Cancelado antes de adquirir recurso")
            task = self._tasks.get(job_id)
            if task is not None:
                task.cancel()
        else:
            self._transition(job_id, "cancelling")
        return self.get_job(job_id)

    def cancel_batch(self, batch_id: str) -> dict[str, Any]:
        self.get_batch_summary(batch_id)
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO engine_cancelled_batches VALUES (?, ?, ?)",
                (batch_id, time.time(), "batch_cancel_requested"),
            )
            rows = conn.execute(
                """
                SELECT job_id FROM engine_jobs WHERE batch_id = ?
                AND status IN ('queued','waiting_resource','running','cancelling')
                """,
                (batch_id,),
            ).fetchall()
        for row in rows:
            self.cancel_job(row["job_id"], reason="batch_cancel_requested")
        return self.get_batch_summary(batch_id)

    async def shutdown(self) -> None:
        running = [(job_id, task) for job_id, task in self._tasks.items() if not task.done()]
        for job_id, _ in running:
            self.cancel_job(job_id, reason="engine_shutdown")
        tasks = [task for _, task in running]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
