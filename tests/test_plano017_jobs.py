import asyncio
import json
import sqlite3
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from media8_engine import url_ingest
from media8_engine.api import create_app
from media8_engine.config import Settings
from media8_engine.job_queue import EngineJobQueue, JobRequest


def test_request_ledger_is_additive_and_persistent(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    with sqlite3.connect(state / "engine_jobs.db") as legacy:
        legacy.execute("""CREATE TABLE engine_jobs (
            job_id TEXT PRIMARY KEY, batch_id TEXT, project_id TEXT, operation TEXT NOT NULL,
            status TEXT NOT NULL, stage TEXT NOT NULL DEFAULT 'queued', created_at REAL NOT NULL,
            started_at REAL, finished_at REAL, result_json TEXT, error TEXT)""")
        legacy.execute("INSERT INTO engine_jobs VALUES ('old',NULL,'p','legacy','completed','done',0,0,0,'{}',NULL)")

    async def run():
        queue = EngineJobQueue(state)
        assert queue.get_job("old")["status"] == "completed"
        work = AsyncMock(return_value={"ok": True})
        a = JobRequest.from_payload("request-a", {"y": 2, "x": 1}, None)
        b = JobRequest.from_payload("request-a", {"x": 1, "y": 2}, None)
        options = {"project_id": None, "operation": "test"}
        ticket = queue.submit_async(work, **options, request=a)
        assert queue.submit_async(work, **options, request=b) == ticket
        with pytest.raises(HTTPException) as conflict:
            queue.submit_async(work, **options, request=JobRequest.from_payload("request-a", {"x": 2}, None))
        assert conflict.value.status_code == 409
        await asyncio.sleep(0)
        assert work.await_count == 1
        await queue.shutdown()
        again = EngineJobQueue(state)
        assert again.existing_ticket(None, "test", a) == ticket
        assert again.get_job(ticket["job_id"])["result"] == {"ok": True}
    asyncio.run(run())


def test_ingest_retry_works_across_aliases_and_preserves_streaming_guard(tmp_path, monkeypatch):
    cfg = Settings(m8_studio_data=tmp_path / "studio", state_dir=tmp_path / "state",
                   jobs_dir=tmp_path / "jobs", api_key="")
    worker = AsyncMock(return_value={"metadata": {"title": "example"}})
    monkeypatch.setattr(url_ingest, "handle_ingest_url", worker)
    query = "?async_job=true&request_id=stable"
    body = {"url": "https://example.invalid/v", "intent": "inspect"}
    with TestClient(create_app(cfg)) as client:
        first = client.post("/v1/ingest-url"+query, json=body)
        again = client.post("/v1/ingest/url"+query, json=body)
        assert first.status_code == again.status_code == 202
        assert first.json() == again.json()
        assert client.get(first.json()["status_url"]).json()["job_id"] == first.json()["job_id"]
        changed = client.post("/v1/ingest-url"+query, json={**body, "url": "https://example.invalid/other"})
        assert changed.status_code == 409
        assert changed.json()["detail"]["code"] == "request_conflict"
        assert client.post("/v1/ingest-url"+query, json={**body, "intent": "return"}).status_code == 400
        assert client.post("/v1/ingest-url", json=body).json() == {"metadata": {"title": "example"}}


def test_mcp_async_visual_capture_is_explicit_and_idempotent(tmp_path, monkeypatch):
    from media8_engine import visual_qa

    cfg = Settings(m8_studio_data=tmp_path / "studio", state_dir=tmp_path / "state",
                   jobs_dir=tmp_path / "jobs", api_key="")
    monkeypatch.setattr(visual_qa, "capture_composition", AsyncMock(return_value={"performance": {}}))
    monkeypatch.setattr(visual_qa, "report", lambda *_: {"artifacts": []})
    headers = {"Accept": "application/json, text/event-stream"}

    def invoke(client, **arguments):
        rpc = {"jsonrpc": "2.0", "method": "tools/call", "id": 1, "params": {
            "name": "m8_visual_qa_artifacts", "arguments": {"project_id": "demo", "capture": True, **arguments},
        }}
        reply = client.post("/mcp/", headers=headers, json=rpc)
        return json.loads(reply.json()["result"]["content"][0]["text"])

    with TestClient(create_app(cfg)) as client:
        assert invoke(client) == {"artifacts": [], "performance": {}}
        ticket = invoke(client, async_job=True, request_id="mcp-stable")
        assert ticket["status"] == "queued" and ticket["status_url"].endswith(ticket["job_id"])
        assert invoke(client, async_job=True, request_id="mcp-stable") == ticket
