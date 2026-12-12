from __future__ import annotations

import asyncio
import json

import httpx

from media8_engine import rea_remote, rea_series, ref_profiles
from media8_engine.config import Settings
from media8_engine.job_queue import EngineJobQueue
from media8_engine.scheduler import ResourceScheduler


def test_staged_series_drains_before_render_and_persists_out_of_order(tmp_path, monkeypatch):
    cfg = Settings(
        m8_studio_data=tmp_path / "studio", state_dir=tmp_path / "state",
        rea_series_staged=True, rea_series_wave_size=3, rea_series_video_workers=2,
    )
    cfg.m8_studio_data.mkdir()
    queue = EngineJobQueue(cfg.state_dir)
    scheduler = ResourceScheduler(cfg.state_dir)
    monkeypatch.setattr(rea_remote, "POLL_INTERVAL_SEC", 0.001)
    episodes = []
    for index in range(3):
        filename = f"ep{index}.mp4"
        (cfg.m8_studio_data / filename).write_bytes(filename.encode())
        episodes.append(rea_series.Episode(episode_id=f"ep{index}", server_path=filename))

    async def run():
        audio_ids = {}
        remote_video_ids = {}
        running, finish_first, finish_second, render_started, finish_render = [asyncio.Event() for _ in range(5)]
        calls = []

        async def reply(req):
            path = req.url.path
            if path == "/v1/admin/drain":
                calls.append("drained")
                return httpx.Response(200, json={"drained": True})
            if req.method == "POST":
                data = json.loads(req.content)
                episode = data["server_path"].replace("\\", "/").split("/")[-1].split(".")[0]
                if path == "/v1/prepare-audio-json":
                    audio_ids[episode] = "audio_" + episode
                    return httpx.Response(202, json={"job_id": audio_ids[episode]})
                assert path == "/v1/decompose-json"
                assert data["staged"] is True
                assert data["prepared_audio_job_id"] == audio_ids[episode]
                calls.append(episode)
                remote_video_ids[episode] = "video_" + episode
                if len(remote_video_ids) == 2:
                    running.set()
                return httpx.Response(202, json={"job_id": remote_video_ids[episode]})
            if req.method == "DELETE":
                return httpx.Response(200)
            if path.endswith("/breakdown"):
                return httpx.Response(200, json={"shots": [], "source": {"duration": 3}})
            if path.endswith("/summary"):
                return httpx.Response(200, text="Fixture")
            if "/files/" in path:
                return httpx.Response(404)
            job = path.rsplit("/", 1)[-1]
            if job.startswith("audio_"):
                return httpx.Response(200, json={"status": "completed", "result": {"stems_ready": True}})
            pending = ((job == "video_ep0" and not finish_first.is_set()) or
                       (job == "video_ep1" and not finish_second.is_set()))
            return httpx.Response(200, json={"status": "running" if pending else "completed", "result": {}})

        real = httpx.AsyncClient
        monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(reply), **kw))

        async def render():
            async with scheduler.hold("test", "hf-renderer", "render"):
                calls.append("render")
                render_started.set()
                await finish_render.wait()

        ticket = rea_series.enqueue(cfg, scheduler, queue, rea_series.SeriesRequest(series_id="wave", episodes=episodes))
        parent_id = ticket["job_id"]
        async with asyncio.timeout(10):
            await running.wait()
            renderer = asyncio.create_task(render())
            while not scheduler.rea_drain_requested():
                await asyncio.sleep(0.001)
            finish_second.set()
            while queue.get_episodes(parent_id)[1]["status"] != "completed":
                await asyncio.sleep(0.001)
            first, second, third = queue.get_episodes(parent_id)
            assert first["status"] == "running"
            assert {first["video_job_id"], second["video_job_id"]} == {"video_ep0", "video_ep1"}
            assert first["video_lease_id"] == second["video_lease_id"]
            assert third["video_job_id"] is None
            assert not render_started.is_set()
            assert queue.get_job(parent_id)["progress"]["rea_coverage"] == "1/3"
            progress_file = ref_profiles.library_root(cfg) / rea_series.profile_id("wave") / "episode-progress.json"
            assert list(ref_profiles.read(progress_file).values()) == [ref_profiles.digest("ep1.mp4")]
            finish_first.set()
            await render_started.wait()
            assert calls[0] == "drained"
            assert set(calls[1:3]) == {"ep0", "ep1"}
            assert calls[3:] == ["drained", "render"]
            finish_render.set()
            await renderer
            while queue.get_job(parent_id)["status"] not in {"completed", "failed", "cancelled"}:
                await asyncio.sleep(0.001)

        assert queue.get_job(parent_id)["status"] == "completed"
        directory = ref_profiles.library_root(cfg)
        profile, = ref_profiles.catalog(directory)
        assert profile["rea_coverage"] == "3/3"
        manifest = ref_profiles.read(ref_profiles.revision_dir(directory, profile["id"], 1) / "breakdown.json")
        assert [episode["episode_id"] for episode in manifest["episodes"]] == ["ep0", "ep1", "ep2"]
        assert calls[-2:] == ["ep2", "drained"]

    asyncio.run(run())
