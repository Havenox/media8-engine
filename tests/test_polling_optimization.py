import asyncio
import logging
import sqlite3
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from media8_engine.api import _QuietPollingAccessFilter, create_app
from media8_engine.config import Settings
from media8_engine.job_queue import EngineJobQueue


def test_created_at_index_used_for_list_jobs(tmp_path):
    state = tmp_path / "state"
    queue = EngineJobQueue(state)
    assert queue is not None
    with sqlite3.connect(state / "engine_jobs.db") as conn:
        indexes = {row[1] for row in conn.execute("PRAGMA index_list(engine_jobs)").fetchall()}
        assert "idx_engine_jobs_created_at" in indexes
        plan = " ".join(
            row[3]
            for row in conn.execute(
                "EXPLAIN QUERY PLAN SELECT job_id FROM engine_jobs ORDER BY created_at DESC LIMIT 60"
            ).fetchall()
        )
        assert "idx_engine_jobs_created_at" in plan


def test_list_jobs_summary_omits_result_and_preserves_metadata(tmp_path):
    async def run():
        queue = EngineJobQueue(tmp_path / "state")
        ticket = queue.submit_async(
            AsyncMock(return_value={"heavy": "x" * 2048}),
            project_id="proj-demo",
            operation="voice_generate",
        )
        await asyncio.sleep(0)
        await queue.shutdown()

        full = queue.list_jobs(limit=10, include_result=True)
        summary = queue.list_jobs(limit=10, include_result=False)
        assert len(full) == len(summary) == 1
        assert full[0]["job_id"] == summary[0]["job_id"] == ticket["job_id"]
        assert full[0]["result"] == {"heavy": "x" * 2048}
        assert summary[0]["result"] is None
        assert summary[0]["status"] == "completed"
        assert summary[0]["project_id"] == "proj-demo"
        assert summary[0]["operation"] == "voice_generate"

    asyncio.run(run())


def test_jobs_endpoint_summary_query_param(tmp_path):
    cfg = Settings(
        m8_studio_data=tmp_path / "studio",
        state_dir=tmp_path / "state",
        jobs_dir=tmp_path / "jobs",
        api_key="",
    )
    app = create_app(cfg)
    with TestClient(app) as client:
        queue = EngineJobQueue(cfg.state_dir)
        with queue._lock, queue._connect() as conn:
            conn.execute(
                """
                INSERT INTO engine_jobs (job_id, batch_id, project_id, operation, status, stage, created_at, result_json)
                VALUES ('job1', NULL, 'proj-a', 'render', 'completed', 'completed', 1000.0, '{"blob": "grande"}')
                """
            )
        full_resp = client.get("/v1/jobs?limit=10")
        summary_resp = client.get("/v1/jobs?limit=10&summary=true")
        assert full_resp.status_code == 200
        assert summary_resp.status_code == 200
        assert full_resp.json()["jobs"][0]["result"] == {"blob": "grande"}
        assert summary_resp.json()["jobs"][0]["result"] is None


def test_quiet_polling_access_filter_and_httpx_levels(tmp_path):
    flt = _QuietPollingAccessFilter()

    def make_record(method: str, path: str, status: int) -> logging.LogRecord:
        return logging.LogRecord(
            name="uvicorn.access",
            level=logging.INFO,
            pathname="",
            lineno=0,
            msg='%s - "%s %s HTTP/%s" %d',
            args=("172.29.0.2:1234", method, path, "1.1", status),
            exc_info=None,
        )

    assert flt.filter(make_record("GET", "/health", 200)) is False
    assert flt.filter(make_record("GET", "/v1/jobs?limit=60&summary=true", 200)) is False
    assert flt.filter(make_record("GET", "/v1/satellites", 200)) is False
    assert flt.filter(make_record("GET", "/v1/scheduler", 200)) is False

    assert flt.filter(make_record("GET", "/v1/jobs?limit=60", 500)) is True
    assert flt.filter(make_record("GET", "/v1/jobs/abc123", 200)) is True
    assert flt.filter(make_record("POST", "/v1/projects/p/render", 202)) is True

    cfg = Settings(
        m8_studio_data=tmp_path / "studio",
        state_dir=tmp_path / "state",
        jobs_dir=tmp_path / "jobs",
        api_key="",
    )
    create_app(cfg)
    assert logging.getLogger("httpx").level == logging.WARNING
    assert logging.getLogger("httpcore").level == logging.WARNING
