"""Fila assíncrona em SQLite (`engine_jobs.db`) para operações e lotes sem timeout HTTP."""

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
from pathlib import Path
from typing import Any

from fastapi import HTTPException

logger = logging.getLogger(__name__)

_current_stage_reporter: contextvars.ContextVar[Callable[[str], None] | None] = contextvars.ContextVar(
    "m8_current_stage_reporter", default=None
)


def report_job_stage(stage: str) -> None:
    """Atualiza o estágio do job assíncrono corrente, se houver."""
    cb = _current_stage_reporter.get()
    if cb is not None and stage:
        cb(stage)


class EngineJobQueue:
    """Gerencia execução em background de jobs e lotes (`batch_id`) com persistência leve de metadados."""

    def __init__(self, state_dir: Path, *, history_retention_days: int = 7) -> None:
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.state_dir / "engine_jobs.db"
        self.history_retention_sec = max(3600, int(history_retention_days) * 86400)
        self._lock = threading.RLock()
        self._tasks: dict[str, asyncio.Task[Any]] = {}
        self._cancelled: set[str] = set()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS engine_jobs (
                    job_id TEXT PRIMARY KEY,
                    batch_id TEXT,
                    project_id TEXT,
                    operation TEXT NOT NULL,
                    status TEXT NOT NULL,
                    stage TEXT NOT NULL DEFAULT 'queued',
                    created_at REAL NOT NULL,
                    started_at REAL,
                    finished_at REAL,
                    result_json TEXT,
                    error TEXT
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_engine_jobs_batch ON engine_jobs (batch_id)")
            # Jobs interrompidos em restart anterior do container
            conn.execute(
                """
                UPDATE engine_jobs
                SET status = 'failed',
                    stage = 'interrupted',
                    finished_at = ?,
                    error = 'Container reiniciado durante execução do job'
                WHERE status IN ('queued', 'running')
                """,
                (time.time(),),
            )
            cutoff = time.time() - self.history_retention_sec
            conn.execute(
                "DELETE FROM engine_jobs WHERE status IN ('completed', 'failed', 'cancelled') AND created_at < ?",
                (cutoff,),
            )
            conn.commit()

    @staticmethod
    def _row_to_dict(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
        r = dict(row)
        created = float(r["created_at"])
        started = float(r["started_at"]) if r.get("started_at") is not None else None
        finished = float(r["finished_at"]) if r.get("finished_at") is not None else None
        return {
            "job_id": r["job_id"],
            "batch_id": r.get("batch_id"),
            "project_id": r.get("project_id"),
            "operation": r["operation"],
            "status": r["status"],
            "stage": r["stage"],
            "created_at": created,
            "started_at": started,
            "finished_at": finished,
            "wait_sec": round(started - created, 3) if started is not None else None,
            "run_sec": round(finished - started, 3) if (started is not None and finished is not None) else None,
            "result": json.loads(r["result_json"]) if r.get("result_json") else None,
            "error": r.get("error"),
        }

    def submit_async(
        self,
        coro_factory: Callable[[], Awaitable[Any]],
        *,
        project_id: str | None,
        operation: str,
        batch_id: str | None = None,
    ) -> dict[str, Any]:
        job_id = uuid.uuid4().hex[:12]
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO engine_jobs (job_id, batch_id, project_id, operation, status, stage, created_at)
                VALUES (?, ?, ?, ?, 'queued', 'queued', ?)
                """,
                (job_id, batch_id, project_id, operation, now),
            )
            conn.commit()

        async def _runner() -> None:
            if job_id in self._cancelled:
                return
            with self._lock, self._connect() as conn:
                cur = conn.execute("SELECT status FROM engine_jobs WHERE job_id = ?", (job_id,)).fetchone()
                if not cur or cur["status"] == "cancelled":
                    return
                conn.execute(
                    "UPDATE engine_jobs SET status = 'running', stage = 'running', started_at = ? WHERE job_id = ?",
                    (time.time(), job_id),
                )
                conn.commit()
            token = _current_stage_reporter.set(lambda st: self.update_stage(job_id, st))
            try:
                res = await coro_factory()
                with self._lock, self._connect() as conn:
                    conn.execute(
                        """
                        UPDATE engine_jobs
                        SET status = 'completed', stage = 'completed', finished_at = ?, result_json = ?, error = NULL
                        WHERE job_id = ?
                        """,
                        (time.time(), json.dumps(res, ensure_ascii=False, default=str), job_id),
                    )
                    conn.commit()
            except asyncio.CancelledError:
                with self._lock, self._connect() as conn:
                    conn.execute(
                        """
                        UPDATE engine_jobs
                        SET status = 'cancelled', stage = 'cancelled', finished_at = ?, error = 'Cancelado pelo usuário'
                        WHERE job_id = ?
                        """,
                        (time.time(), job_id),
                    )
                    conn.commit()
            except HTTPException as exc:
                with self._lock, self._connect() as conn:
                    conn.execute(
                        """
                        UPDATE engine_jobs
                        SET status = 'failed', stage = 'failed', finished_at = ?, error = ?
                        WHERE job_id = ?
                        """,
                        (time.time(), f"HTTP {exc.status_code}: {exc.detail}", job_id),
                    )
                    conn.commit()
            except Exception as exc:
                logger.exception("Async job %s (%s) failed: %s", job_id, operation, exc)
                err_txt = getattr(exc, "detail", None) or str(exc) or type(exc).__name__
                code = getattr(exc, "error_code", None)
                formatted = f"{code}: {err_txt}" if code else f"{type(exc).__name__}: {err_txt}"
                with self._lock, self._connect() as conn:
                    conn.execute(
                        """
                        UPDATE engine_jobs
                        SET status = 'failed', stage = 'failed', finished_at = ?, error = ?
                        WHERE job_id = ?
                        """,
                        (time.time(), formatted, job_id),
                    )
                    conn.commit()
            finally:
                _current_stage_reporter.reset(token)
                self._tasks.pop(job_id, None)
                self._cancelled.discard(job_id)

        task = asyncio.create_task(_runner())
        self._tasks[job_id] = task
        return {
            "accepted": True,
            "job_id": job_id,
            "batch_id": batch_id,
            "project_id": project_id,
            "operation": operation,
            "status": "queued",
        }

    def update_stage(self, job_id: str, stage: str) -> None:
        cleaned = str(stage or "").strip()[:160]
        if not cleaned:
            return
        try:
            with self._lock, self._connect() as conn:
                conn.execute(
                    "UPDATE engine_jobs SET stage = ? WHERE job_id = ? AND status = 'running'",
                    (cleaned, job_id),
                )
                conn.commit()
        except sqlite3.Error:
            pass

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM engine_jobs WHERE job_id = ?", (job_id,)).fetchone()
            return self._row_to_dict(row) if row else None

    def list_jobs(
        self,
        *,
        batch_id: str | None = None,
        project_id: str | None = None,
        status: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if batch_id:
            clauses.append("batch_id = ?")
            params.append(batch_id)
        if project_id:
            clauses.append("project_id = ?")
            params.append(project_id)
        if status:
            clauses.append("status = ?")
            params.append(status)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(max(1, min(500, int(limit))))
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM engine_jobs {where} ORDER BY created_at DESC LIMIT ?",
                tuple(params),
            ).fetchall()
            return [self._row_to_dict(r) for r in rows]

    def get_batch_summary(self, batch_id: str) -> dict[str, Any]:
        items = self.list_jobs(batch_id=batch_id, limit=500)
        if not items:
            raise FileNotFoundError(f"Batch não encontrado: {batch_id}")
        counts = {"queued": 0, "running": 0, "completed": 0, "failed": 0, "cancelled": 0}
        for it in items:
            st = it["status"]
            counts[st] = counts.get(st, 0) + 1
        active = counts["queued"] + counts["running"]
        done = active == 0
        return {
            "batch_id": batch_id,
            "done": done,
            "total": len(items),
            **counts,
            "items": items,
        }

    def cancel_job(self, job_id: str) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM engine_jobs WHERE job_id = ?", (job_id,)).fetchone()
            if not row:
                raise FileNotFoundError(f"Job não encontrado: {job_id}")
            if row["status"] != "queued":
                raise RuntimeError(f"Somente jobs em 'queued' podem ser cancelados (status atual: {row['status']}).")
            self._cancelled.add(job_id)
            task = self._tasks.get(job_id)
            if task and not task.done():
                task.cancel()
            conn.execute(
                "UPDATE engine_jobs SET status = 'cancelled', stage = 'cancelled', finished_at = ?, error = 'Cancelado antes de iniciar' WHERE job_id = ?",
                (time.time(), job_id),
            )
            conn.commit()
        return self.get_job(job_id) or {"job_id": job_id, "status": "cancelled"}

    async def shutdown(self) -> None:
        tasks = [t for t in self._tasks.values() if not t.done()]
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
