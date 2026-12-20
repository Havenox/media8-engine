"""Fila assíncrona persistente para operações e lotes da engine."""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import json
import logging
import re
import sqlite3
import threading
import time
import uuid
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from .storage_guard import StorageConflict
from .storage_format import StorageIntegrityError

logger = logging.getLogger(__name__)
ACTIVE_STATES = ("queued", "waiting_resource", "running", "cancelling")
TERMINAL_STATES = ("completed", "failed", "cancelled")


@dataclass(frozen=True)
class JobRequest:
    request_id: str
    fingerprint: str

    @classmethod
    def from_payload(cls, request_id, payload, batch_id):
        if request_id is None:
            return None
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", request_id):
            raise HTTPException(422, detail={"code": "invalid_request_id"})
        try:
            canonical = json.dumps({"payload": payload, "batch_id": batch_id}, sort_keys=True,
                                   separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise HTTPException(422, detail={"code": "invalid_job_payload"}) from exc
        return cls(request_id, hashlib.sha256(canonical.encode("utf-8")).hexdigest())


class EpisodeCancelled(asyncio.CancelledError):
    """An episode was cancelled while its parent series remains active."""


current_episode: contextvars.ContextVar[str | None] = contextvars.ContextVar("m8_current_episode", default=None)


@dataclass
class JobExecution:
    queue: EngineJobQueue
    job_id: str
    cancel_requested: bool = False
    committed: bool = False
    cancelled_episodes: set[str] = field(default_factory=set)

    def checkpoint(self) -> None:
        if self.cancel_requested and not self.committed:
            raise asyncio.CancelledError
        if current_episode.get() in self.cancelled_episodes:
            raise EpisodeCancelled

    def cancellation_pending(self) -> bool:
        return (self.cancel_requested and not self.committed) or current_episode.get() in self.cancelled_episodes

    def waiting(self) -> None:
        self.checkpoint()
        if report_parent_resource_state.get():
            self.queue._transition(self.job_id, "waiting_resource")
        self.record_episode(status="waiting_resource")

    def running(self) -> None:
        self.checkpoint()
        if report_parent_resource_state.get():
            self.queue._transition(self.job_id, "running")
        self.record_episode(status="running")

    def record_episode(self, **values) -> None:
        episode_id = current_episode.get()
        if episode_id is not None:
            self.queue.update_episode(self.job_id, episode_id, **values)

    def record_remote_job(self, remote_job_id: str, phase: str = "video") -> None:
        if phase == "audio":
            self.record_episode(remote_job_id=remote_job_id, audio_job_id=remote_job_id)
        else:
            self.record_episode(remote_job_id=remote_job_id, video_job_id=remote_job_id)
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

    def record_gpu_drain(self, drain: dict[str, Any]) -> None:
        with self.queue._lock, self.queue._connect() as conn:
            row = conn.execute("SELECT progress_json FROM engine_jobs WHERE job_id = ?", (self.job_id,)).fetchone()
            if row is not None:
                progress = json.loads(row[0]) if row[0] else {}
                progress["gpu_drain"] = drain
                conn.execute("UPDATE engine_jobs SET progress_json = ? WHERE job_id = ?",
                             (json.dumps(progress, ensure_ascii=False), self.job_id))


current_job: contextvars.ContextVar[JobExecution | None] = contextvars.ContextVar("m8_current_job", default=None)
report_parent_resource_state = contextvars.ContextVar("m8_parent_resource_state", default=True)


def report_job_stage(stage: str) -> None:
    execution = current_job.get()
    if execution is not None and stage:
        execution.queue.update_stage(execution.job_id, stage)
        execution.record_episode(stage=stage)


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

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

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
            conn.execute("CREATE INDEX IF NOT EXISTS idx_engine_jobs_created_at ON engine_jobs (created_at DESC)")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS engine_cancelled_batches (
                    batch_id TEXT PRIMARY KEY, requested_at REAL NOT NULL, reason TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS engine_job_episodes (
                    job_id TEXT NOT NULL, episode_id TEXT NOT NULL, ordinal INTEGER NOT NULL,
                    status TEXT NOT NULL, stage TEXT, remote_job_id TEXT, lease_id TEXT,
                    evidence_path TEXT, error TEXT, updated_at REAL NOT NULL, cancel_requested_at REAL,
                    PRIMARY KEY(job_id, episode_id)
                )
                """
            )
            migrate_requests = not conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='engine_job_requests'"
            ).fetchone()
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS engine_job_requests (
                    project_scope TEXT NOT NULL, operation TEXT NOT NULL, request_id TEXT NOT NULL,
                    fingerprint TEXT NOT NULL, job_id TEXT NOT NULL UNIQUE, ticket_json TEXT NOT NULL,
                    PRIMARY KEY(project_scope, operation, request_id)
                )
                """
            )
            episode_columns = {row["name"] for row in conn.execute("PRAGMA table_info(engine_job_episodes)")}
            for column in ("audio_job_id", "video_job_id", "audio_lease_id", "video_lease_id"):
                if column not in episode_columns:
                    conn.execute(f"ALTER TABLE engine_job_episodes ADD COLUMN {column} TEXT")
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
            conn.execute(
                """
                UPDATE engine_job_episodes
                   SET status = CASE WHEN cancel_requested_at IS NOT NULL THEN 'cancelled' ELSE 'failed' END,
                       stage = 'engine_restart_orphaned', updated_at = ?
                 WHERE status IN ('queued', 'running', 'waiting_resource', 'cancelling')
                """,
                (now,),
            )
            if not migrate_requests:
                cutoff = now - self.history_retention_sec
                conn.execute(
                    "DELETE FROM engine_jobs WHERE status IN ('completed','failed','cancelled') AND created_at < ?",
                    (cutoff,),
                )

                conn.execute("DELETE FROM engine_job_episodes WHERE job_id NOT IN (SELECT job_id FROM engine_jobs)")
                conn.execute(
                    "DELETE FROM engine_job_requests WHERE job_id NOT IN (SELECT job_id FROM engine_jobs)"
                )


    def init_episodes(self, job_id: str, manifest: list[tuple[str, bool]]) -> None:
        with self._lock, self._connect() as conn:
            conn.executemany(
                "INSERT INTO engine_job_episodes(job_id, episode_id, ordinal, status, updated_at) VALUES (?, ?, ?, ?, ?)",
                [(job_id, episode_id, index, "queued" if selected else "not_selected", time.time())
                 for index, (episode_id, selected) in enumerate(manifest, 1)],
            )

    def get_episodes(self, job_id: str) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM engine_job_episodes WHERE job_id = ? ORDER BY ordinal", (job_id,),
            ).fetchall()
            return [dict(row) for row in rows]

    def update_episode(
        self, job_id: str, episode_id: str, *, status=None, stage=None, remote_job_id=None,
        lease_id=None, evidence_path=None, error=None,
        audio_job_id=None, video_job_id=None, audio_lease_id=None, video_lease_id=None,
    ) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE engine_job_episodes
                   SET status = CASE WHEN status IN ('completed', 'cancelled') OR
                                           cancel_requested_at IS NOT NULL AND ? != 'cancelled' THEN status
                                     ELSE COALESCE(?, status) END,
                       stage = COALESCE(?, stage), remote_job_id = COALESCE(?, remote_job_id),
                       lease_id = COALESCE(?, lease_id), evidence_path = COALESCE(?, evidence_path),
                       error = COALESCE(?, error), audio_job_id = COALESCE(?, audio_job_id),
                       video_job_id = COALESCE(?, video_job_id), audio_lease_id = COALESCE(?, audio_lease_id),
                       video_lease_id = COALESCE(?, video_lease_id), updated_at = ?
                 WHERE job_id = ? AND episode_id = ?
                """,
                (status, status, stage, remote_job_id, lease_id, evidence_path, error,
                 audio_job_id, video_job_id, audio_lease_id, video_lease_id, time.time(), job_id, episode_id),
            )

    def cancel_episode(self, job_id: str, episode_id: str) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            parent = self.get_job(job_id)
            if parent is None or parent["operation"] != "rea_series":
                raise FileNotFoundError(f"Série não encontrada: {job_id}")
            execution = self._executions.get(job_id)
            if execution is not None and not execution.committed and parent["status"] not in TERMINAL_STATES:
                row = conn.execute(
                    """
                    UPDATE engine_job_episodes
                       SET status = CASE WHEN status = 'queued' THEN 'cancelled' ELSE 'cancelling' END,
                           cancel_requested_at = ?, updated_at = ?
                     WHERE job_id = ? AND episode_id = ? AND cancel_requested_at IS NULL
                       AND status IN ('queued', 'waiting_resource', 'running')
                    RETURNING episode_id
                    """,
                    (time.time(), time.time(), job_id, episode_id),
                ).fetchone()
                if row is not None:
                    execution.cancelled_episodes.add(episode_id)
            row = conn.execute(
                "SELECT * FROM engine_job_episodes WHERE job_id = ? AND episode_id = ?", (job_id, episode_id),
            ).fetchone()
            if row is None:
                raise FileNotFoundError(f"Episódio não encontrado: {episode_id}")
            return dict(row)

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

            if status in TERMINAL_STATES:
                conn.execute(
                    """
                    UPDATE engine_job_episodes
                       SET status = CASE WHEN ? = 'cancelled' OR cancel_requested_at IS NOT NULL
                                         THEN 'cancelled' ELSE 'failed' END,
                           stage = 'parent_finished', updated_at = ?
                     WHERE job_id = ? AND status IN ('queued','waiting_resource','running','cancelling')
                    """,
                    (status, now, job_id),
                )

    @staticmethod
    def _existing_ticket(conn, project_id, operation, request):
        row = conn.execute(
            """SELECT fingerprint, ticket_json FROM engine_job_requests
            WHERE project_scope=? AND operation=? AND request_id=?""",
            (json.dumps(project_id, ensure_ascii=False), operation, request.request_id),
        ).fetchone()
        if row is None:
            return None
        if row["fingerprint"] != request.fingerprint:
            raise HTTPException(409, detail={"code": "request_conflict"})
        return json.loads(row["ticket_json"])

    def existing_ticket(self, project_id, operation, request):
        if request is None:
            return None
        with self._lock, self._connect() as conn:
            return self._existing_ticket(conn, project_id, operation, request)

    def submit_async(
        self,
        coro_factory: Callable[[], Awaitable[Any]],
        *,
        project_id: str | None,
        operation: str,
        batch_id: str | None = None,
        requires_resource: bool = False,
        initial_progress: dict[str, Any] | None = None,
        request: JobRequest | None = None,
        ticket_fields: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        job_id = uuid.uuid4().hex[:12]
        now = time.time()
        ticket = {
            "accepted": True, "job_id": job_id, "batch_id": batch_id,
            "project_id": project_id, "operation": operation, "status": "queued",
            **(ticket_fields or {}),
        }
        if request is not None:
            ticket["status_url"] = f"/v1/jobs/{job_id}"
        with self._lock, self._connect() as conn:
            if request is not None:
                conn.execute("BEGIN IMMEDIATE")
                existing = self._existing_ticket(conn, project_id, operation, request)
                if existing is not None:
                    return existing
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
            if request is not None:
                conn.execute(
                    "INSERT INTO engine_job_requests VALUES (?, ?, ?, ?, ?, ?)",
                    (json.dumps(project_id, ensure_ascii=False), operation, request.request_id,
                     request.fingerprint, job_id, json.dumps(ticket, ensure_ascii=False)),
                )

        execution = JobExecution(self, job_id)

        async def runner() -> None:
            token = current_job.set(execution)
            runner_started = time.time()
            try:
                execution.checkpoint()
                if not requires_resource:
                    execution.running()
                result = await coro_factory()
                execution.checkpoint()
                if isinstance(result, dict) and isinstance(result.get("performance"), dict):
                    result["performance"]["job"] = {
                        "queue_sec": max(0.0, runner_started - now),
                        "wall_sec": max(0.0, time.time() - runner_started),
                    }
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
                        detail = {"status_code": exc.status_code, "detail": exc.detail}
                elif isinstance(exc, (StorageConflict, StorageIntegrityError)):
                    error = "HTTP 409: operação de armazenamento recusada"
                    detail = {"status_code": 409, "detail": str(exc)}
                else:
                    from .clients import DownloaderProxyError

                    if isinstance(exc, DownloaderProxyError):
                        error = f"HTTP {exc.status_code}: {exc.error_code}"
                        detail = {"status_code": exc.status_code,
                                  "detail": {"code": exc.error_code, "detail": exc.detail,
                                             "retryable": exc.retryable}}
                        self._transition(job_id, "failed", error=error, result=detail)
                        return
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
        return ticket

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

    def _list_jobs_with_conn(
        self,
        conn: sqlite3.Connection,
        *,
        batch_id: str | None = None,
        project_id: str | None = None,
        status: str | None = None,
        limit: int = 50,
        include_result: bool = True,
    ) -> list[dict[str, Any]]:
        filters = {"batch_id": batch_id, "project_id": project_id, "status": status}
        clauses = [f"{key} = ?" for key, value in filters.items() if value]
        where = "WHERE " + " AND ".join(clauses) if clauses else ""
        params = [value for value in filters.values() if value]
        columns = (
            "*"
            if include_result
            else (
                "job_id, batch_id, project_id, operation, status, stage, "
                "created_at, started_at, finished_at, NULL AS result_json, error, "
                "cancel_requested_at, cancelled_at, cancel_reason, remote_job_id, "
                "wait_elapsed, run_elapsed, phase_at, progress_json"
            )
        )
        rows = conn.execute(
            f"SELECT {columns} FROM engine_jobs {where} ORDER BY created_at DESC LIMIT ?",
            (*params, max(1, min(500, int(limit)))),
        )
        return [self._row_to_dict(row) for row in rows]

    def list_jobs(
        self, *, batch_id: str | None = None, project_id: str | None = None,
        status: str | None = None, limit: int = 50, include_result: bool = True,
    ) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            return self._list_jobs_with_conn(
                conn,
                batch_id=batch_id,
                project_id=project_id,
                status=status,
                limit=limit,
                include_result=include_result,
            )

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
            items = self._list_jobs_with_conn(conn, batch_id=batch_id, limit=500)
            window_metrics = [item["result"]["performance"]["resource_window"] for item in items
                              if item["operation"] == "transcribe" and item["result"]
                              and "resource_window" in item["result"].get("performance", {})]
            return {
                "batch_id": batch_id, "done": not any(counts[state] for state in ACTIVE_STATES),
                "total": sum(counts.values()), **counts,
                "cancel_requested_at": cancellation["requested_at"] if cancellation else None,
                "cancel_reason": cancellation["reason"] if cancellation else None,
                "items": items,
                **({"transcription_performance": {
                    "measured_files": len(window_metrics),
                    "mean_active_sec": sum(row["active_sec"] for row in window_metrics) / len(window_metrics),
                    "mean_wait_sec": sum(row["wait_sec"] for row in window_metrics) / len(window_metrics),
                }} if window_metrics else {}),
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
