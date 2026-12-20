"""Testes direcionados do Plano 030 (Onda 1: OPT-02, OPT-03, OPT-04, OPT-05)."""

from __future__ import annotations

import asyncio
import sqlite3
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

from media8_engine import storage_manager
from media8_engine.api import create_app
from media8_engine.clients import SatelliteProber
from media8_engine.config import Settings
from media8_engine.gpu_lock import GpuObserverClient
from media8_engine.job_queue import EngineJobQueue


def _cfg(tmp_path, **extra) -> Settings:
    return Settings(
        m8_studio_data=tmp_path / "studio",
        state_dir=tmp_path / "state",
        jobs_dir=tmp_path / "jobs",
        api_key="",
        **extra,
    )


def test_opt02_gpu_observer_client_caches_and_never_spawns_nvidia_smi(tmp_path):
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert str(request.url) == "http://observer.local:8791/internal/gpu"
        return httpx.Response(
            200,
            json={
                "available": True,
                "name": "NVIDIA GeForce RTX 5070",
                "vram_total_mb": 12227.0,
                "vram_free_mb": 9850.6,
                "vram_used_mb": 2376.4,
                "gpu_util_pct": 14.2,
            },
        )

    async def run():
        cfg = _cfg(
            tmp_path,
            observer_gpu_url="http://observer.local:8791/internal/gpu",
            observer_gpu_cache_ttl_sec=10.0,
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            obs = GpuObserverClient(cfg, client=client)
            with patch("subprocess.run", side_effect=AssertionError("nvidia-smi não deve ser chamado")):
                r1 = await obs.inspect()
                r2 = await obs.inspect()
                assert r1 == r2
                assert r1 == {
                    "gpu_available": True,
                    "gpu_name": "NVIDIA GeForce RTX 5070",
                    "vram_total_mb": 12227,
                    "vram_free_mb": 9851,
                    "vram_used_mb": 2376,
                    "gpu_util_pct": 14,
                }
                assert calls == 1

    asyncio.run(run())


def test_opt02_gpu_observer_fallback_on_error_without_blocking(tmp_path):
    def fail(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timeout")

    async def run():
        cfg = _cfg(tmp_path, observer_gpu_url="http://observer.local:8791/internal/gpu")
        async with httpx.AsyncClient(transport=httpx.MockTransport(fail)) as client:
            obs = GpuObserverClient(cfg, client=client)
            with patch("subprocess.run", side_effect=AssertionError("nvidia-smi não deve ser chamado")):
                res = await obs.inspect()
                assert res["gpu_available"] is False
                assert res["gpu_name"] is None
                assert res["vram_free_mb"] is None

    asyncio.run(run())


def test_opt03_satellite_prober_reuses_client_and_caches(tmp_path):
    hits = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal hits
        hits += 1
        return httpx.Response(200, json={"status": "ok", "worker_active": False})

    async def run():
        cfg = _cfg(tmp_path, satellites_cache_ttl_sec=60.0)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            prober = SatelliteProber(cfg, client=client)
            s1 = await prober.probe()
            s2 = await prober.probe()
            assert hits == 7
            assert len(s1) == 7 and all(v["reachable"] for v in s1.values())
            assert s1 == s2

            await prober.probe(force_refresh=True)
            assert hits == 14

    asyncio.run(run())


def test_opt04_job_queue_closes_sqlite_connections_immediately(tmp_path):
    queue = EngineJobQueue(tmp_path / "state")
    with queue._connect() as conn:
        assert conn.execute("SELECT 1").fetchone()[0] == 1
    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute("SELECT 1")

    # Verify get_batch_summary uses a single _connect() call (no nested connection)
    with queue._connect() as conn:
        conn.execute(
            """
            INSERT INTO engine_jobs (job_id, batch_id, project_id, operation, status, stage, created_at)
            VALUES ('j1', 'b1', 'proj', 'render', 'completed', 'completed', 100.0)
            """
        )

    connect_calls = 0
    orig_connect = queue._connect

    def counting_connect():
        nonlocal connect_calls
        connect_calls += 1
        return orig_connect()

    queue._connect = counting_connect  # type: ignore[method-assign]
    summary = queue.get_batch_summary("b1")
    assert summary["total"] == 1
    assert connect_calls == 1


def test_opt05_s3_client_closed_and_hot_default(tmp_path, monkeypatch):
    cfg = _cfg(
        tmp_path,
        storage_backend="s3",
        s3_endpoint="http://127.0.0.1:9000",
        s3_access_key="ak",
        s3_secret_key="sk",
        s3_bucket_warm="warm",
        s3_bucket_cold="cold",
    )
    hot = cfg.projects_dir / "hot-demo"
    (hot / "hf").mkdir(parents=True)
    (hot / "hf/index.html").touch()

    created = []

    class FakeS3:
        def __init__(self):
            self.closed = False

        def list_objects_v2(self, **_kwargs):
            return {"Contents": []}

        def get_paginator(self, _name):
            class _Pag:
                def paginate(self, **_kwargs):
                    return [{"CommonPrefixes": []}]

            return _Pag()

        def close(self):
            self.closed = True

    def make_client(_settings, **_kwargs):
        c = FakeS3()
        created.append(c)
        return c

    monkeypatch.setattr(storage_manager, "_create_s3_client", make_client)

    # Default GET /v1/projects queries HOT only -> zero S3 clients created
    with TestClient(create_app(cfg)) as client:
        r = client.get("/v1/projects?include_sizes=false")
        assert r.status_code == 200
        assert [p["project_id"] for p in r.json()["projects"]] == ["hot-demo"]
        assert created == []

        # Explicit ?tier=all creates 1 S3 client and closes it immediately
        r_all = client.get("/v1/projects?tier=all&include_sizes=false")
        assert r_all.status_code == 200
        assert len(created) == 1 and created[0].closed is True

    # project_storage_status for missing project creates exactly 1 S3 client and closes it
    with pytest.raises(FileNotFoundError):
        storage_manager.project_storage_status(cfg, "does-not-exist")
    assert len(created) == 2 and created[1].closed is True
