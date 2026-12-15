from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx

from media8_engine.clients import _producer_performance, render_project_via_hf
from media8_engine.config import Settings


class _NoopLock:
    @asynccontextmanager
    async def hold(self, **kwargs):
        yield type("Lease", (), {"wait_sec": 0.0})()


def test_producer_performance_all_nvenc_chunks():
    perf = {
        "encoder": {"codec": "h264_nvenc", "preset": "p4"},
        "chunks": [
            {"chunk": i, "wallMs": 10000, "frames": 300, "avgMs": 120, "encoder": {"codec": "h264_nvenc", "preset": "p4"}}
            for i in range(4)
        ],
    }
    res = _producer_performance(perf, requested_gpu=True)
    assert res["encoder_used"] == "h264_nvenc"
    assert res["encoder_mismatch"] is False
    assert res["gpu_fallback_reason"] is None
    assert [c["encoder"]["codec"] for c in res["chunks"]] == ["h264_nvenc"] * 4


def test_producer_performance_mixed_chunk_fallback():
    perf = {
        "encoder": {"codec": "libx264", "preset": "medium"},
        "chunks": [
            {"chunk": 0, "wallMs": 55000, "frames": 300, "avgMs": 120, "encoder": {"codec": "libx264"}},
            {"chunk": 1, "wallMs": 10000, "frames": 300, "avgMs": 120, "encoder": {"codec": "h264_nvenc"}},
            {"chunk": 2, "wallMs": 10000, "frames": 300, "avgMs": 120, "encoder": {"codec": "h264_nvenc"}},
            {"chunk": 3, "wallMs": 10000, "frames": 300, "avgMs": 120, "encoder": {"codec": "h264_nvenc"}},
        ],
    }
    res = _producer_performance(perf, requested_gpu=True)
    assert res["encoder_used"] == "libx264+h264_nvenc"
    assert res["encoder_mismatch"] is True
    assert res["gpu_fallback_reason"] == "partial_chunk_cpu_fallback"


def test_producer_performance_legacy_payload_and_cpu_requested():
    legacy = {"encoder": {"codec": "libx264", "preset": "medium"}, "chunks": [{"chunk": 0, "wallMs": 12000}]}
    res_gpu = _producer_performance(legacy, requested_gpu=True)
    assert res_gpu["encoder_used"] == "libx264"
    assert res_gpu["encoder_mismatch"] is False
    assert res_gpu["gpu_fallback_reason"] == "cpu_encoder_used_when_gpu_requested"

    res_cpu = _producer_performance(legacy, requested_gpu=False)
    assert res_cpu["encoder_used"] == "libx264"
    assert res_cpu["encoder_mismatch"] is False
    assert res_cpu["gpu_fallback_reason"] is None


def test_render_project_via_hf_propagates_encoder_telemetry(tmp_path: Path, monkeypatch, caplog):
    studio = tmp_path / "studio"
    proj_hf = studio / "projects" / "demo" / "hf"
    (proj_hf / "vendor").mkdir(parents=True)
    (proj_hf / "index.html").write_text("<html></html>", encoding="utf-8")
    (proj_hf / "vendor" / "gsap.min.js").write_text("// gsap", encoding="utf-8")

    monkeypatch.setattr("media8_engine.gsap_asset.validate_render", lambda _: None)

    sse_payload = (
        "data: "
        + json.dumps({
            "type": "complete",
            "outputUrl": "/renders/tok-123",
            "perf": {
                "encoder": {"codec": "libx264"},
                "encoder_used": "libx264+h264_nvenc",
                "encoder_mismatch": True,
                "gpu_fallback_reason": "partial_chunk_cpu_fallback",
                "chunks": [
                    {"chunk": 0, "wallMs": 40000, "frames": 100, "encoder": {"codec": "libx264"}},
                    {"chunk": 1, "wallMs": 10000, "frames": 100, "encoder": {"codec": "h264_nvenc"}},
                ],
            },
        })
        + "\n\n"
    ).encode("utf-8")

    class FakeStreamResponse:
        def __init__(self, body: bytes):
            self._body = body

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def raise_for_status(self):
            return None

        async def aiter_lines(self):
            for line in self._body.decode("utf-8").splitlines():
                yield line

        async def aiter_bytes(self, chunk_size: int = 1024):
            yield self._body

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def stream(self, method: str, url: str, **kwargs):
            if method == "POST":
                return FakeStreamResponse(sse_payload)
            return FakeStreamResponse(b"FAKE_MP4_BYTES")

    monkeypatch.setattr(httpx, "AsyncClient", FakeAsyncClient)

    cfg = Settings(
        m8_studio_data=studio,
        jobs_dir=tmp_path / "jobs",
        state_dir=tmp_path / "state",
        hf_renderer_url="http://mock-renderer:9847",
        hf_renderer_token="tok",
    )
    out_mp4 = studio / "projects" / "demo" / "renders" / "final.mp4"

    with caplog.at_level(logging.WARNING):
        res = asyncio.run(
            render_project_via_hf(
                cfg,
                _NoopLock(),
                project_hf_dir=proj_hf,
                output_mp4=out_mp4,
                fps=30,
                render_profile="dom-2d",
                gpu=True,
            )
        )

    assert res["encoder_used"] == "libx264+h264_nvenc"
    assert res["encoder_mismatch"] is True
    assert res["gpu_fallback_reason"] == "partial_chunk_cpu_fallback"
    assert "partial_chunk_cpu_fallback" in caplog.text
