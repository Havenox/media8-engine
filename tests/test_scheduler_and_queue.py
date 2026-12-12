from __future__ import annotations

import asyncio
import sqlite3
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from fastapi import HTTPException

from media8_engine.api import create_app
from media8_engine.config import Settings
from media8_engine.job_queue import EngineJobQueue
from media8_engine.scheduler import ResourceScheduler


def test_webgl_vram_reservation_only_applies_to_heavy_profile(tmp_path: Path) -> None:
    scheduler = ResourceScheduler(tmp_path)

    async def run() -> None:
        for profile, expected in (("dom-2d", 2000), ("webgl-light", 2000), ("webgl-heavy", 3500)):
            async with scheduler.hold("test", "hf-renderer", profile, render_profile=profile) as lease:
                assert lease.vram_mb == expected
                assert (await scheduler.status())["vram_reserved_mb"] == expected

    asyncio.run(run())


def test_webgl_and_whisperx_obey_total_vram_budget(tmp_path: Path) -> None:
    scheduler = ResourceScheduler(tmp_path, vram_budget_mb=9500, max_nvenc_fast=4)

    async def run() -> None:
        async with (
            scheduler.hold("test", "whisperx", "transcription"),
            scheduler.hold("test", "hf-renderer", "heavy", render_profile="webgl-heavy"),
            scheduler.hold("test", "nvenc-fast", "encode-1"),
            scheduler.hold("test", "nvenc-fast", "encode-2"),
            scheduler.hold("test", "nvenc-fast", "encode-3"),
        ):
            assert (await scheduler.status())["vram_reserved_mb"] == 9500
            with pytest.raises(TimeoutError):
                await scheduler.acquire("test", "nvenc-fast", "over-budget", timeout_sec=0.01)
        assert (await scheduler.status())["vram_reserved_mb"] == 0

    asyncio.run(run())


def test_scheduler_api_exposes_vram_settings_from_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SCHEDULER_VRAM_BUDGET_MB", "9500")
    monkeypatch.setenv("SCHEDULER_WEBGL_EXTRA_VRAM_MB", "1500")
    settings = Settings(
        m8_studio_data=tmp_path / "studio",
        jobs_dir=tmp_path / "jobs",
        state_dir=tmp_path / "state",
        api_key="",
    )
    with TestClient(create_app(settings)) as client:
        response = client.get("/v1/scheduler")
        assert response.status_code == 200
        status = response.json()
        assert status["vram_budget_mb"] == 9500
        assert status["webgl_extra_vram_mb"] == 1500
        assert status["webgl_extra_ram_mb"] == 2048
        assert status["webgl_timeout_sec"] == 3600


def test_scheduler_allows_parallel_light_and_nvenc_but_serializes_heavy(tmp_path: Path) -> None:
    sched = ResourceScheduler(
        tmp_path / "state",
        vram_budget_mb=10500,
        ram_budget_mb=9500,
        max_ai_heavy=1,
        max_ai_light=2,
        max_render_hf=2,
        max_nvenc_fast=3,
    )

    async def _run():
        # 3 nvenc_fast concorrentes cabem juntos (1200 VRAM, 1200 RAM)
        l1 = await sched.acquire("t", "nvenc-fast", "w1")
        l2 = await sched.acquire("t", "nvenc-fast", "w2")
        l3 = await sched.acquire("t", "media8-wave", "w3")
        st = await sched.status()
        assert st["pool_active"]["nvenc_fast"] == 3

        # background-remover (8000 VRAM + 6500 RAM) cabe junto com apenas <= 2500 VRAM usados -> 3x nvenc (1200) + bgremover (8000) = 9200 <= 10500, RAM 7700 <= 9500
        lb = await sched.acquire("t", "background-remover", "cut1")
        # Com bgremover ativo, whisperx (4800 VRAM, ai_heavy=1) deve esperar!
        with pytest.raises(TimeoutError):
            await sched.acquire("t", "whisperx", "tr1", timeout_sec=0.05)

        await sched.release(lb.lease_id)
        await sched.release(l1.lease_id)
        await sched.release(l2.lease_id)
        await sched.release(l3.lease_id)

        # 2x hf-renderer concorrentes cabem juntos (1200 VRAM, 6400 RAM <= 9500)
        r1 = await sched.acquire("t", "hf-renderer", "p1")
        r2 = await sched.acquire("t", "hf-renderer", "p2")
        with pytest.raises(TimeoutError):
            await sched.acquire("t", "hf-renderer", "p3", timeout_sec=0.05)
        await sched.release(r1.lease_id)
        await sched.release(r2.lease_id)

    asyncio.run(_run())


def test_scheduler_warm_model_affinity_drains_same_heavy_model_respecting_streak(tmp_path: Path) -> None:
    sched = ResourceScheduler(
        tmp_path / "state",
        vram_budget_mb=10500,
        ram_budget_mb=9500,
        max_ai_heavy=1,
        max_heavy_streak=2,
    )

    async def _run():
        order: list[str] = []
        hold_ev = asyncio.Event()

        l_init = await sched.acquire("t", "background-remover", "seed")

        async def _wait_for(svc: str, tag: str) -> None:
            lease = await sched.acquire("t", svc, tag, timeout_sec=5.0)
            order.append(tag)
            await sched.release(lease.lease_id)

        t_wx = asyncio.create_task(_wait_for("whisperx", "wx_first"))
        await asyncio.sleep(0.02)
        t_bg2 = asyncio.create_task(_wait_for("background-remover", "bg_second"))
        await asyncio.sleep(0.02)
        t_bg3 = asyncio.create_task(_wait_for("background-remover", "bg_third"))
        await asyncio.sleep(0.02)

        # Libera seed (heavy_streak=1 para bgremover -> bg_second ganha por afinidade, atingindo streak=2; depois wx_first entra antes de bg_third!)
        await sched.release(l_init.lease_id)
        await asyncio.gather(t_wx, t_bg2, t_bg3)
        assert order[0] == "bg_second"
        assert order[1] == "wx_first"
        assert order[2] == "bg_third"
        assert not hold_ev.is_set()

    asyncio.run(_run())


def test_async_job_queue_batch_isolation_cancel_and_25_mcp_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = Settings(
        m8_studio_data=tmp_path / "studio",
        jobs_dir=tmp_path / "jobs",
        state_dir=tmp_path / "state",
        scheduler_max_render_hf=2,
    )
    app = create_app(cfg)

    for pid in ("p_ok", "p_fail"):
        (cfg.projects_dir / pid / "hf").mkdir(parents=True, exist_ok=True)
        (cfg.projects_dir / pid / "renders").mkdir(parents=True, exist_ok=True)

    async def _fake_render(_cfg, lock, *, project_hf_dir: Path, output_mp4: Path, **_kwargs):
        async with lock.hold(owner="test", service="hf-renderer", operation=project_hf_dir.parent.name):
            await asyncio.sleep(0.05)
            if project_hf_dir.parent.name == "p_fail":
                raise RuntimeError("falha simulada em p_fail")
            output_mp4.write_bytes(b"MP4_OK")
            return {"output_mp4": str(output_mp4), "size_bytes": 6}

    monkeypatch.setattr("media8_engine.clients.render_project_via_hf", _fake_render)

    with TestClient(app) as client:
        r_ok = client.post(
            "/v1/projects/p_ok/render?async_job=true&batch_id=lote_teste",
            json={"quality": "draft", "run_qa": False},
        )
        r_fail = client.post(
            "/v1/projects/p_fail/render?async_job=true&batch_id=lote_teste",
            json={"quality": "draft", "run_qa": False},
        )
        assert r_ok.status_code == 202
        assert r_fail.status_code == 202
        jid_ok = r_ok.json()["job_id"]
        jid_fail = r_fail.json()["job_id"]

        batch = None
        for _ in range(50):
            b = client.get("/v1/batches/lote_teste")
            assert b.status_code == 200
            batch = b.json()
            if batch["done"]:
                break
            time.sleep(0.05)

        assert batch is not None and batch["done"] is True
        assert batch["completed"] == 1
        assert batch["failed"] == 1
        assert client.get(f"/v1/jobs/{jid_ok}").json()["status"] == "completed"
        assert "falha simulada" in client.get(f"/v1/jobs/{jid_fail}").json()["error"]
        assert client.get("/v1/scheduler").json()["vram_budget_mb"] == 10500

        # O MCP expõe as ferramentas de status e cancelamento.
        hdr = {"Accept": "application/json, text/event-stream"}
        client.post(
            "/mcp/",
            headers=hdr,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "pytest", "version": "1.0"}},
            },
        )
        tools = {
            t["name"]
            for t in client.post(
                "/mcp/",
                headers=hdr,
                json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            ).json()["result"]["tools"]
        }
        assert {"m8_edit_presets_list", "m8_edit_preset_read", "m8_edit_preset_save"} <= tools
        assert {"m8_brand_kit_save", "m8_brand_kit_evolve", "m8_project_feedback_log", "m8_job_status", "m8_batch_status"} <= tools
        assert {"m8_job_cancel", "m8_batch_cancel"} <= tools


def test_cancel_58_waiters_keeps_other_batch_and_render(tmp_path: Path) -> None:
    scheduler = ResourceScheduler(tmp_path, max_ai_light=2, ram_budget_mb=13500)
    jobs = EngineJobQueue(tmp_path)

    async def run() -> None:
        finish_first = asyncio.Event()
        finish_render = asyncio.Event()
        admitted = []

        async def work(operation: str, service: str, finish: asyncio.Event) -> None:
            async with scheduler.hold("test", service, operation):
                admitted.append(operation)
                await finish.wait()

        for batch, count in (("first", 9), ("second", 58)):
            for index in range(count):
                operation = f"{batch}-{index}"
                jobs.submit_async(
                    lambda operation=operation: work(operation, "rea-video", finish_first),
                    project_id=None, operation=operation, batch_id=batch, requires_resource=True,
                )
        unrelated = jobs.submit_async(
            lambda: work("render", "hf-renderer", finish_render),
            project_id=None, operation="render", requires_resource=True,
        )
        await asyncio.sleep(0)
        active = (await scheduler.status())["active"]
        assert [lease["service"] for lease in active] == ["rea-video"]
        assert jobs.get_job(unrelated["job_id"])["status"] == "waiting_resource"
        assert jobs.get_batch_summary("first")["running"] == 1
        assert jobs.get_batch_summary("second")["waiting_resource"] == 58
        summary = jobs.cancel_batch("second")
        assert summary["cancelled"] == 58
        assert jobs.cancel_batch("second")["cancel_requested_at"] == summary["cancel_requested_at"]
        with pytest.raises(HTTPException) as blocked:
            jobs.submit_async(lambda: work("late", "rea-video", finish_first),
                              project_id=None, operation="late", batch_id="second")
        assert blocked.value.status_code == 409

        finish_first.set()
        for _ in range(100):
            if jobs.get_job(unrelated["job_id"])["status"] == "running":
                break
            await asyncio.sleep(0.01)
        assert admitted == ["first-0", "render"]
        assert [lease["service"] for lease in (await scheduler.status())["active"]] == ["hf-renderer"]
        finish_render.set()
        for _ in range(100):
            if jobs.get_batch_summary("first")["done"]:
                break
            await asyncio.sleep(0.01)
        assert jobs.get_batch_summary("first")["completed"] == 9
        assert all(not operation.startswith("second") for operation in admitted)
        assert (await scheduler.status())["waiting"] == 0
        assert jobs.get_job(unrelated["job_id"])["status"] == "completed"

    asyncio.run(run())


def test_running_cancellation_and_startup_reconciliation(tmp_path: Path) -> None:
    jobs = EngineJobQueue(tmp_path)

    async def run() -> None:
        finish = asyncio.Event()
        ticket = jobs.submit_async(finish.wait, project_id=None, operation="test")
        await asyncio.sleep(0)
        job_id = ticket["job_id"]
        pending = jobs.cancel_job(job_id)
        assert pending["status"] == "cancelling"
        assert jobs.cancel_job(job_id)["cancel_requested_at"] == pending["cancel_requested_at"]
        finish.set()
        await asyncio.sleep(0)
        assert jobs.get_job(job_id)["status"] == "cancelled"
        assert jobs.get_job(job_id)["cancelled_at"] is not None
        with sqlite3.connect(jobs.db_path) as conn:
            for state in ("queued", "waiting_resource", "running", "cancelling"):
                conn.execute(
                    "INSERT INTO engine_jobs (job_id, operation, status, created_at, cancel_requested_at) "
                    "VALUES (?, 'fixture', ?, ?, ?)",
                    (state, state, time.time(), time.time() if state == "cancelling" else None),
                )

    asyncio.run(run())
    restarted = EngineJobQueue(tmp_path)
    assert restarted.get_job("cancelling")["status"] == "cancelled"
    for state in ("queued", "waiting_resource", "running"):
        assert restarted.get_job(state)["status"] == "failed"
        assert restarted.get_job(state)["error"] == "engine_restart_orphaned"
