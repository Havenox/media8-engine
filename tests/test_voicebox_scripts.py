"""Contract tests for Structured Stories REST proxy (/v1/voice/scripts/*) and MCP tool m8_voice_scripts."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from media8_engine import ENGINE_VERSION
from media8_engine.voicebox_api import create_voicebox_router
from media8_engine.voicebox_mcp import register_core_voice_tools


def _build_fake_service():
    calls: list[tuple[str, tuple, dict]] = []

    def _rec(name: str, ret):
        async def _fn(*args, **kwargs):
            calls.append((name, args, kwargs))
            return ret

        return _fn

    script_idle = {
        "id": "scr-1",
        "name": "Roteiro 1",
        "backing_story_id": "st-hidden-1",
        "use_custom_settings": False,
        "default_gap_ms": 200,
        "metrics": {"total_blocks": 2, "rendered_count": 2, "active_count": 0, "total_duration_ms": 6200},
        "blocks": [
            {"id": "b1", "position": 0, "text": "Um.", "start_time_ms": 0, "status": "rendered"},
            {"id": "b2", "position": 1, "text": "Dois.", "start_time_ms": 3200, "status": "rendered"},
        ],
    }

    session = SimpleNamespace(
        get_script_settings=_rec("get_script_settings", {"min_chars": 160, "default_gap_ms": 200}),
        update_script_settings=_rec("update_script_settings", {"min_chars": 140, "default_gap_ms": 300}),
        preview_script_split=_rec("preview_script_split", {"total_blocks": 2, "blocks": []}),
        list_scripts=_rec("list_scripts", [script_idle]),
        create_script=_rec("create_script", script_idle),
        get_script=_rec("get_script", script_idle),
        update_script=_rec("update_script", script_idle),
        delete_script=_rec("delete_script", {"id": "scr-1", "message": "deleted"}),
        split_script=_rec("split_script", script_idle),
        update_script_block=_rec("update_script_block", script_idle),
        bulk_update_script_blocks=_rec("bulk_update_script_blocks", script_idle),
        split_script_block=_rec("split_script_block", script_idle),
        merge_script_blocks=_rec("merge_script_blocks", script_idle),
        reorder_script_blocks=_rec("reorder_script_blocks", script_idle),
        delete_script_block=_rec("delete_script_block", script_idle),
        render_script=_rec("render_script", {"script_id": "scr-1", "enqueued_block_ids": ["b1", "b2"]}),
        cancel_script=_rec("cancel_script", {"script_id": "scr-1", "cancelled_count": 0}),
        regenerate_script_block=_rec("regenerate_script_block", script_idle),
    )

    svc = SimpleNamespace(
        session=session,
        wait_for_script_idle=AsyncMock(return_value=script_idle),
        export_script_to_project=AsyncMock(
            return_value={"script_id": "scr-1", "stored_path": "hf_assets/voice/scr.wav"}
        ),
    )
    return svc, calls


def test_engine_version_is_at_least_1_13_1():
    parts = tuple(int(p) for p in ENGINE_VERSION.split("."))
    assert parts >= (1, 13, 1)


def test_rest_scripts_proxy_routes_and_wait_mode():
    svc, calls = _build_fake_service()
    app = FastAPI()

    async def _run_or_enqueue(async_job, batch_id, project_id, operation, fn, **kwargs):
        if async_job:
            return {"job_id": "job-1", "operation": operation, "request_id": kwargs.get("request_id")}
        return await fn()

    router = create_voicebox_router(
        svc,
        require_api_key=lambda: None,
        require_admin=lambda: None,
        run_or_enqueue=_run_or_enqueue,
    )
    app.include_router(router)
    client = TestClient(app)

    assert client.get("/v1/voice/scripts/settings").status_code == 200
    assert client.put("/v1/voice/scripts/settings", json={"default_gap_ms": 300}).status_code == 200
    assert client.post("/v1/voice/scripts/preview-split", json={"text": "Olá mundo."}).status_code == 200
    assert client.get("/v1/voice/scripts").status_code == 200
    assert client.post("/v1/voice/scripts", json={"name": "Roteiro 1"}).status_code == 200
    assert client.get("/v1/voice/scripts/scr-1").status_code == 200
    assert client.patch("/v1/voice/scripts/scr-1", json={"use_custom_settings": True}).status_code == 200
    assert client.post("/v1/voice/scripts/scr-1/split", json={"text": "A. B."}).status_code == 200
    assert client.patch("/v1/voice/scripts/scr-1/blocks/b1", json={"text": "Novo."}).status_code == 200
    assert client.post("/v1/voice/scripts/scr-1/blocks/bulk-update", json={"apply_to_all": True}).status_code == 200
    assert client.post("/v1/voice/scripts/scr-1/blocks/b1/split").status_code == 200
    assert client.post("/v1/voice/scripts/scr-1/blocks/b1/merge").status_code == 200
    assert client.put("/v1/voice/scripts/scr-1/blocks/reorder", json={"block_ids": ["b2", "b1"]}).status_code == 200
    assert client.delete("/v1/voice/scripts/scr-1/blocks/b1").status_code == 200
    assert client.post("/v1/voice/scripts/scr-1/cancel").status_code == 200
    assert client.delete("/v1/voice/scripts/scr-1").status_code == 200

    # Sync render with wait=true polls wait_for_script_idle
    r_wait = client.post("/v1/voice/scripts/scr-1/render?wait=true", json={"all_pending": True})
    assert r_wait.status_code == 200
    assert "script" in r_wait.json()
    svc.wait_for_script_idle.assert_awaited()

    # Async render supports request_id idempotency
    r_async = client.post("/v1/voice/scripts/scr-1/render?async_job=true&request_id=req-42", json={})
    assert r_async.status_code == 200
    assert r_async.json()["request_id"] == "req-42"

    # Regenerate block with wait=true
    r_reg = client.post("/v1/voice/scripts/scr-1/blocks/b2/regenerate?wait=true", json={"text": "Novo dois."})
    assert r_reg.status_code == 200
    assert r_reg.json()["id"] == "scr-1"

    # Export requires project_id when async_job=true
    r_bad_exp = client.post("/v1/voice/scripts/scr-1/export?async_job=true", json={"format": "wav"})
    assert r_bad_exp.status_code == 400
    r_exp = client.post("/v1/voice/scripts/scr-1/export", json={"format": "wav", "project_id": "proj-1"})
    assert r_exp.status_code == 200
    assert any(name == "reorder_script_blocks" for name, _, _ in calls)


def test_mcp_m8_voice_scripts_covers_all_actions():
    svc, _calls = _build_fake_service()
    tools = {}

    class _FakeMCP:
        def tool(self):
            def _dec(fn):
                tools[fn.__name__] = fn
                return fn

            return _dec

    def _enqueue(coro_fn, **kwargs):
        return {"job_id": "job-mcp", "operation": kwargs.get("operation"), "request_id": kwargs.get("request_id")}

    register_core_voice_tools(
        _FakeMCP(),
        svc,
        enqueue=_enqueue,
        ticket_json=lambda t: json.dumps(t),
        settings=None,
    )
    assert "m8_voice_scripts" in tools
    fn = tools["m8_voice_scripts"]

    async def _exercise():
        assert json.loads(await fn(action="get_settings"))["min_chars"] == 160
        assert json.loads(await fn(action="update_settings", payload={"default_gap_ms": 300}))["default_gap_ms"] == 300
        assert len(json.loads(await fn(action="list"))) == 1
        assert json.loads(await fn(action="create", name="R1"))["id"] == "scr-1"
        assert json.loads(await fn(action="get", script_id="scr-1"))["id"] == "scr-1"
        assert json.loads(await fn(action="update", script_id="scr-1", payload={"default_gap_ms": 250}))["id"] == "scr-1"
        assert json.loads(await fn(action="preview_split", text="Olá."))["total_blocks"] == 2
        assert json.loads(await fn(action="split", script_id="scr-1", text="Olá."))["id"] == "scr-1"
        assert json.loads(await fn(action="update_block", script_id="scr-1", block_id="b1", text="X."))["id"] == "scr-1"
        assert json.loads(await fn(action="bulk_update", script_id="scr-1", block_ids=["b1"]))["id"] == "scr-1"
        assert json.loads(await fn(action="split_block", script_id="scr-1", block_id="b1"))["id"] == "scr-1"
        assert json.loads(await fn(action="merge_blocks", script_id="scr-1", block_id="b1"))["id"] == "scr-1"
        assert json.loads(await fn(action="reorder", script_id="scr-1", block_ids=["b2", "b1"]))["id"] == "scr-1"
        assert json.loads(await fn(action="delete_block", script_id="scr-1", block_id="b1"))["id"] == "scr-1"
        assert json.loads(await fn(action="render", script_id="scr-1", wait=True))["script"]["id"] == "scr-1"
        assert json.loads(await fn(action="render", script_id="scr-1", async_job=True, request_id="r1"))["request_id"] == "r1"
        assert json.loads(await fn(action="cancel", script_id="scr-1"))["cancelled_count"] == 0
        assert json.loads(await fn(action="regenerate_block", script_id="scr-1", block_id="b2", wait=True))["id"] == "scr-1"
        assert json.loads(await fn(action="export", script_id="scr-1", project_id="proj-1"))["script_id"] == "scr-1"
        assert json.loads(await fn(action="delete", script_id="scr-1"))["id"] == "scr-1"

    asyncio.run(_exercise())


def test_export_formats_default_mp3_and_allow_flac_opus_wav():
    from media8_engine.voicebox_api import VoiceGenerateRequest, VoiceStoryExportRequest
    from media8_engine.voicebox_service import _AUDIO_MEDIA_TYPES

    assert VoiceStoryExportRequest().format == "mp3"
    for fmt in ("mp3", "flac", "opus", "m4b", "wav"):
        assert VoiceStoryExportRequest(format=fmt).format == fmt
        assert fmt in _AUDIO_MEDIA_TYPES
    for fmt in ("mp3", "flac", "opus", "wav"):
        assert VoiceGenerateRequest(text="oi", output_format=fmt).output_format == fmt
    assert _AUDIO_MEDIA_TYPES["mp3"] == "audio/mpeg"
    assert _AUDIO_MEDIA_TYPES["flac"] == "audio/flac"
    assert _AUDIO_MEDIA_TYPES["opus"] == "audio/opus"
    assert _AUDIO_MEDIA_TYPES["wav"] == "audio/wav"
