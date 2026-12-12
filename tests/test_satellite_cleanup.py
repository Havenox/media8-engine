from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from media8_engine import clients
from media8_engine.config import Settings
from media8_engine.gpu_lock import GpuLockManager


def test_satellite_clients_cleanup_jobs_on_success_and_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = Settings(
        m8_studio_data=tmp_path / "studio",
        jobs_dir=tmp_path / "jobs",
        state_dir=tmp_path / "state",
    )
    lock = GpuLockManager(cfg.state_dir)
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"FAKE_CLIP")

    calls: list[tuple[str, str, dict | None]] = []

    class _MockAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def post(self, url: str, **kwargs):
            req = httpx.Request("POST", url)
            if "/v1/transcribe-json" in url:
                calls.append(("POST", url, None))
                return httpx.Response(200, json={"job_id": "wx_1", "segments": []}, request=req)
            if url.endswith("/v1/admin/drain"):
                return httpx.Response(200, json={"drained": True}, request=req)
            if "/v1/decompose-json" in url:
                calls.append(("POST", url, None))
                return httpx.Response(200, json={"job_id": "rea_1", "status": "queued"}, request=req)
            if "/v1/jobs" in url:
                data = kwargs.get("data") or {}
                parsed = json.loads(data["config"])
                calls.append(("POST", url, parsed))
                return httpx.Response(200, json={"job_id": "bgr_fail"}, request=req)
            raise AssertionError(url)

        def stream(self,method,url,**kwargs):
            from contextlib import asynccontextmanager
            @asynccontextmanager
            async def response():
                yield httpx.Response(200, json={"shots":[]}, request=httpx.Request(method,url))
            return response()

        async def get(self, url: str, **_kwargs):
            req = httpx.Request("GET", url)
            calls.append(("GET", url, None))
            if url.endswith("/v1/jobs/rea_1"):
                return httpx.Response(200, json={"status": "completed", "result": {}}, request=req)
            return httpx.Response(200, json={"status": "failed", "error": "boom"}, request=req)

        async def delete(self, url: str, **_kwargs):
            req = httpx.Request("DELETE", url)
            calls.append(("DELETE", url, None))
            return httpx.Response(200, json={"deleted": True}, request=req)

    monkeypatch.setattr("media8_engine.clients.httpx.AsyncClient", _MockAsyncClient)

    asyncio.run(clients.transcribe_via_whisperx(cfg, lock, server_path=clip))
    asyncio.run(clients.analyze_reference_via_rea(cfg, lock, server_path=clip))

    with pytest.raises(RuntimeError, match="boom"):
        asyncio.run(clients.cutout_via_bgremover(cfg, lock, clip_path=clip, out_path=tmp_path / "out.webm"))

    deletes = [url for method, url, _ in calls if method == "DELETE"]
    assert any(u.endswith("/v1/jobs/wx_1") for u in deletes)
    assert any(u.endswith("/v1/jobs/rea_1") for u in deletes)
    assert any(u.endswith("/v1/jobs/bgr_fail") for u in deletes)

    bgr_posts = [cfg_obj for method, url, cfg_obj in calls if method == "POST" and url.endswith("/v1/jobs")]
    assert len(bgr_posts) == 1
    assert bgr_posts[0]["ephemeral"] is True
