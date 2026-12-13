from __future__ import annotations

import asyncio
import hashlib
import shutil
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from media8_engine import clients
from media8_engine.api import create_app
from media8_engine.config import Settings
from media8_engine.gpu_lock import GpuLockManager
from media8_engine.mcp_gateway import create_mcp_server


class _FakeStreamResp:
    def __init__(self, payload: bytes, headers: dict[str, str] | None = None) -> None:
        self._payload = payload
        sha = hashlib.sha256(payload).hexdigest()
        self.headers = {
            "x-media-sha256": sha,
            "x-media-size-bytes": str(len(payload)),
            "x-media-duration": "8.5",
            "x-media-width": "1080",
            "x-media-height": "1920",
            "x-media-transcoded": "false",
            "x-source-extractor": "youtube",
            "x-source-platform": "youtube",
            "x-source-title": "Demo%20Short",
            "x-auth-mode": "anonymous",
            **(headers or {}),
        }
        self.closed = False

    async def aiter_bytes(self, chunk_size: int = 1 << 20):
        for i in range(0, len(self._payload), chunk_size):
            yield self._payload[i : i + chunk_size]


def _make_cfg(tmp_path: Path) -> Settings:
    return Settings(
        m8_studio_data=tmp_path / "studio",
        jobs_dir=tmp_path / "jobs",
        state_dir=tmp_path / "state",
        ingest_tmp_dir=tmp_path / "tmp_ingest",
        media8_use_nvenc=False,
    )


def test_ingest_url_inspect_return_and_proxy_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _make_cfg(tmp_path)
    app = create_app(cfg)
    sample = b"MP4_RETURN_BYTES_" * 512

    async def _fake_inspect(_cfg, *, url: str, **options):
        if options:
            assert options == {"max_height": 480, "max_resolution": "480p", "normalize_mode": "light"}
        return {"normalized_url": url, "platform": "youtube", "extractor": "youtube",
                "duration": 15.0, "filesize_approx": 15 * 1024**3}

    async def _fake_stream(_cfg, *, url: str, **_kwargs):
        if "auth-fail" in url:
            raise clients.DownloaderProxyError(
                status_code=401, error_code="AUTH_REQUIRED", detail="Login required", retryable=False
            )
        stack = AsyncExitStack()
        return stack, _FakeStreamResp(sample)

    monkeypatch.setattr("media8_engine.url_ingest.clients.inspect_url_via_downloader", _fake_inspect)
    monkeypatch.setattr("media8_engine.url_ingest.clients.open_downloader_stream", _fake_stream)

    with TestClient(app) as client:
        r1 = client.post("/v1/ingest-url", json={"url": "https://youtube.com/shorts/demo", "intent": "inspect"})
        assert r1.status_code == 200
        assert r1.json()["platform"] == "youtube"
        assert r1.json()["filesize_approx"] == 15 * 1024**3
        limited = client.post("/v1/ingest/url", json={
            "url": "https://youtube.com/watch?v=demo", "intent": "inspect",
            "max_height": 480, "resolution": "480p", "mode": "light",
        })
        assert limited.status_code == 200

        r2 = client.post("/v1/ingest-url", json={"url": "https://youtube.com/shorts/demo", "intent": "return"})
        assert r2.status_code == 200
        assert r2.content == sample
        assert r2.headers["X-Source-Platform"] == "youtube"
        assert not (cfg.projects_dir / "any").exists()

        r3 = client.post("/v1/ingest-url", json={"url": "https://instagram.com/reel/auth-fail/", "intent": "return"})
        assert r3.status_code == 401
        assert r3.json()["error_code"] == "AUTH_REQUIRED"


def test_ingest_url_rea_analyze_cleans_staging_on_success_and_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _make_cfg(tmp_path)
    app = create_app(cfg)
    sample = b"REA_VIDEO_BYTES_" * 128

    async def _fake_stream(_cfg, **_kwargs):
        return AsyncExitStack(), _FakeStreamResp(sample)

    async def inspect(_cfg,*,url,**options):
        assert options["max_resolution"] == "720p"
        return {"platform":"tiktok","id":"1","normalized_url":url}
    monkeypatch.setattr(clients,"inspect_url_via_downloader",inspect)
    seen_files: list[Path] = []

    async def _fake_rea(_cfg, _lock, *, file_path: Path, **_kwargs):
        assert file_path.is_file()
        assert file_path.read_bytes() == sample
        seen_files.append(file_path)
        if _kwargs.get("lang") == "zh":
            raise RuntimeError("boom in rea")
        return {"job_id": "rea123", "summary_text": "ok"}

    monkeypatch.setattr("media8_engine.url_ingest.clients.open_downloader_stream", _fake_stream)
    monkeypatch.setattr("media8_engine.url_ingest.clients.analyze_file_via_rea", _fake_rea)

    with TestClient(app) as client:
        ok = client.post("/v1/ingest-url", json={"url": "https://tiktok.com/@a/video/1", "intent": "rea_analyze", "lang": "en"})
        assert ok.status_code == 200
        assert ok.json()["rea"]["job_id"] == "rea123"
        assert list(cfg.ingest_tmp_dir.iterdir()) == []

        with pytest.raises(RuntimeError, match="boom in rea"):
            client.post("/v1/ingest-url", json={"url": "https://tiktok.com/@a/video/1", "intent": "rea_analyze", "lang": "zh"})
        assert list(cfg.ingest_tmp_dir.iterdir()) == []
        assert len(seen_files) == 2


def test_ingest_url_save_routes_respect_warm_lock_and_broll(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _make_cfg(tmp_path)
    app = create_app(cfg)
    sample = b"BROLL_RAW_" * 256

    async def _fake_stream(_cfg, **_kwargs):
        assert _kwargs["normalize_h264"] is False
        assert _kwargs["max_resolution"] == "source"
        return AsyncExitStack(), _FakeStreamResp(sample)

    monkeypatch.setattr("media8_engine.url_ingest.clients.open_downloader_stream", _fake_stream)

    with TestClient(app) as client:
        r_ref = client.post(
            "/v1/ingest-url",
            json={
                "url": "https://instagram.com/reel/ref1/",
                "intent": "save_reference",
                "project_id": "proj_url",
                "target_name": "ref_corte.mp4",
                "ref_resolution": "720p",
            },
        )
        assert r_ref.status_code == 200
        assert r_ref.json()["rel_path"] == "inbox/references/ref_corte.mp4"
        assert (cfg.projects_dir / "proj_url" / "inbox" / "references" / "ref_corte.mp4").read_bytes() == sample

        r_asset = client.post(
            "/v1/ingest-url",
            json={
                "url": "https://youtube.com/shorts/b1",
                "intent": "save_asset",
                "project_id": "proj_url",
                "target_name": "stock_b1.mp4",
            },
        )
        assert r_asset.status_code == 200
        assert r_asset.json()["stored_path"] == "hf/assets/stock/stock_b1.mp4"
        assert r_asset.json()["action"] == "bypass"
        assert not (cfg.projects_dir / "proj_url" / "derived" / "brolls" / "stock_b1.mp4").exists()
        assert (cfg.projects_dir / "proj_url" / "hf" / "assets" / "stock" / "stock_b1.mp4").is_file()
        assert list(cfg.ingest_tmp_dir.iterdir()) == []

        # Projeto WARM bloqueado com 409
        warm_meta = cfg.archive_warm_dir / "proj_warm" / "recipe"
        warm_meta.mkdir(parents=True, exist_ok=True)
        (warm_meta / "inbox_manifest.json").write_text("{}", encoding="utf-8")
        r_warm = client.post(
            "/v1/ingest-url",
            json={"url": "https://youtube.com/shorts/b1", "intent": "save_inbox", "project_id": "proj_warm"},
        )
        assert r_warm.status_code == 409


def test_mcp_has_20_tools_and_blocks_return_intent(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    lock = GpuLockManager(cfg.state_dir)
    mcp = create_mcp_server(cfg, lock)

    async def _check() -> list[str]:
        tools = await mcp.list_tools()
        return [t.name for t in tools]

    names = asyncio.run(_check())
    assert len(names) >= 20
    assert "m8_ingest_url" in names

    tool_fn = next(t for t in asyncio.run(mcp.list_tools()) if t.name == "m8_ingest_url")
    assert "return" in (tool_fn.description or "")


def test_ingest_resolution_mode_and_timing_headers(tmp_path, monkeypatch):
    async def stream(_cfg, **kwargs):
        assert kwargs["max_resolution"] == "720p"
        assert kwargs["normalize_mode"] == "light"
        return AsyncExitStack(), _FakeStreamResp(b"video", {
            "x-media-extract-download-ms": "80",
            "x-media-normalize-ms": "15",
            "x-media-encoder-used": "h264_nvenc",
        })

    monkeypatch.setattr(clients, "open_downloader_stream", stream)
    with TestClient(create_app(_make_cfg(tmp_path))) as client:
        response = client.post("/v1/ingest/url", json={
            "url": "https://example.org/video.mp4", "intent": "return",
            "max_resolution": "720p", "normalize_mode": "light",
        })
        assert response.status_code == 200 and response.content == b"video"
        assert response.headers["X-Media-Extract-Download-Ms"] == "80"
        assert response.headers["X-Media-Normalize-Ms"] == "15"
        assert response.headers["X-Media-Encoder-Used"] == "h264_nvenc"


@pytest.mark.parametrize("free_gib", [20, 10])
def test_save_large_url_checks_hot_disk(tmp_path, monkeypatch, free_gib):
    from types import SimpleNamespace
    from media8_engine import media_staging

    cfg = _make_cfg(tmp_path).model_copy(update={"max_upload_mb": 1})
    monkeypatch.setattr(media_staging.shutil, "disk_usage",
                        lambda _: SimpleNamespace(free=free_gib * 1024**3))

    async def stream(_cfg, **kwargs):
        assert kwargs["max_height"] == 480
        assert kwargs["normalize_mode"] == "light"
        return AsyncExitStack(), _FakeStreamResp(b"sample", {"x-media-size-bytes": str(15 * 1024**3)})

    monkeypatch.setattr(clients, "open_downloader_stream", stream)
    with TestClient(create_app(cfg)) as client:
        response = client.post("/v1/ingest-url", json={
            "url": "https://example.org/video.mp4", "intent": "save_inbox",
            "project_id": "huge", "max_height": 480, "normalize_mode": "light",
        })
    assert response.status_code == (200 if free_gib > 15 else 507), response.text


def test_preprocess_nvenc_first_fallback_under_scheduler(tmp_path, monkeypatch, caplog):
    from subprocess import CompletedProcess
    from media8_engine import video_encode
    from media8_engine.scheduler import ResourceScheduler

    settings = _make_cfg(tmp_path).model_copy(update={"media8_use_nvenc": True})
    scheduler = ResourceScheduler(tmp_path / "scheduler")
    encoders = []

    def run(args, **kwargs):
        encoder = args[args.index("-c:v") + 1]
        encoders.append(encoder)
        assert next(iter(scheduler._active_leases.values())).pool == "nvenc_fast"
        return CompletedProcess(args, int(encoder == "h264_nvenc"), "", "synthetic encoder error")

    monkeypatch.setattr(video_encode.subprocess, "run", run)
    asyncio.run(video_encode.cutout_window(settings, scheduler, tmp_path / "input.mp4",
                                          tmp_path / "clip.mp4", 2.0, 3.0))
    assert encoders == ["h264_nvenc", "libx264"]
    assert "encoder_used=libx264 gpu_fallback_reason=nvenc_exit_1" in caplog.text
    assert asyncio.run(scheduler.status())["vram_reserved_mb"] == 0
