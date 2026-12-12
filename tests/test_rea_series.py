from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from media8_engine import rea_remote, rea_series, ref_profiles
from media8_engine.config import Settings
from media8_engine.job_queue import EngineJobQueue
from media8_engine.scheduler import ResourceScheduler


def test_two_series_reuse_67_episodes_and_extend_one_revision(tmp_path, monkeypatch):
    cfg = Settings(m8_studio_data=tmp_path / "media", state_dir=tmp_path / "state", rea_series_staged=False)
    scheduler = ResourceScheduler(cfg.state_dir)
    cfg.m8_studio_data.mkdir()
    posts = {}
    sample_breakdown = {
        "source": {"duration": 20},
        "shots": [{"start": 0, "end": 8}, {"start": 8, "end": 20}],
        "audio": {"has_audio": True, "cuts_on_beat_ratio": 0.5,
                  "music": {"bpm": 110}, "sfx": {"events": [{"t": 9, "confidence": 0.2}]}},
        "packaging": {"text_cues": [{"start": 5, "confidence": 0.3}]},
    }

    async def remote(request):
        path = request.url.path
        if path == "/v1/admin/drain":
            return httpx.Response(200, json={"drained": True})
        if request.method == "POST":
            server_path = json.loads(request.content)["server_path"]
            assert request.url.params["wait"] == "false"
            key = request.url.params["idempotency_key"]
            posts[key] = server_path
            return httpx.Response(202, json={"job_id": key, "status": "queued"})
        if request.method == "DELETE":
            return httpx.Response(200)
        if path.endswith("/breakdown"):
            return httpx.Response(200, json=sample_breakdown)
        if path.endswith("/summary"):
            return httpx.Response(200, text="fixture")
        if "/files/" in path:
            return httpx.Response(404)
        return httpx.Response(200, json={"status": "completed", "result": {}})

    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(
        **kwargs, transport=httpx.MockTransport(remote),
    ))

    def manifest(series, total):
        entries = []
        for number in range(total):
            stem = f"{series}-{number:02}"
            path = cfg.m8_studio_data / (stem + ".mp4")
            path.write_bytes(stem.encode())
            entries.append(rea_series.Episode(episode_id=stem, server_path=path.name, transcript=f"Fala {number}"))
        return rea_series.SeriesRequest(series_id=series, episodes=entries)

    async def run():
        first, second = manifest("first", 9), manifest("second", 58)
        a = await rea_series.analyze(cfg, scheduler, first)
        b = await rea_series.analyze(cfg, scheduler, second)
        assert (a["rea_coverage"], b["rea_coverage"]) == ("9/9", "58/58")
        root = ref_profiles.library_root(cfg)
        assert len(posts) == 67
        assert sorted(doc["scope"] for doc in ref_profiles.catalog(root)) == ["series", "series"]
        directory = ref_profiles.revision_dir(root, a["ref_profile"], 1)
        breakdown = ref_profiles.read(directory / "breakdown.json")
        assert breakdown["episode_distributions"]["cuts_per_minute"]["median"] == 3
        assert breakdown["patterns"]["cut"]["episodes_detected"] == 9
        example = breakdown["patterns"]["sound_effect"]["evidence"][0]
        assert example["timestamp_sec"] == 9
        assert example["confidence"] == 0.2
        assert ref_profiles.read(rea_series.episode_file(root, directory, "first-00", "transcript.json")) == "Fala 0"
        assert ref_profiles.read(rea_series.episode_file(root, directory, "first-00", "breakdown.json")) == sample_breakdown
        assert await rea_series.analyze(cfg, scheduler, first) == a
        assert await rea_series.analyze(cfg, scheduler, second) == b
        assert len(posts) == 67
        new = await rea_series.analyze(cfg, scheduler, manifest("first", 10))
        assert len(posts) == 68 and new["revision"] == 2 and new["ref_profile"] == a["ref_profile"]

    asyncio.run(run())


def test_refuses_unapproved_partial_series_and_keeps_progress(tmp_path, monkeypatch):
    cfg = Settings(m8_studio_data=tmp_path / "media", state_dir=tmp_path / "state")
    scheduler = ResourceScheduler(cfg.state_dir)
    queue = EngineJobQueue(cfg.state_dir)
    root = ref_profiles.library_root(cfg)
    folder = root / ".episode-evidence" / "test"
    folder.mkdir(parents=True)
    ref_profiles.write(folder / "breakdown.json", {"source": {"duration": 1}, "shots": []})

    async def get_episode(_cfg, _scheduler, _client, item, wanted):
        if item.episode_id == "missing":
            raise FileNotFoundError
        return folder, {"variant": {"sha256": "0" * 64}, "breakdown_sha256": "x", "options": wanted}

    monkeypatch.setattr(rea_series, "_episode", get_episode)
    monkeypatch.setattr(ref_profiles, "find_episode", lambda _root, sha, wanted: (
        (folder, {"variant": {"sha256": sha}, "breakdown_sha256": "x", "options": wanted})
        if sha == "0" * 64 else None
    ))
    request = rea_series.SeriesRequest(
        series_id="partial", episodes=[rea_series.Episode(episode_id=episode, sha256=str(index) * 64)
                                       for index, episode in enumerate(("present", "missing"))],
    )

    async def run():
        async def wait(ticket):
            async with asyncio.timeout(10):
                while not queue.get_batch_summary(ticket["batch_id"])["done"]:
                    await asyncio.sleep(0.01)
            return queue.get_job(ticket["job_id"])

        ticket = rea_series.enqueue(cfg, scheduler, queue, request)
        assert ticket["rea_coverage"] == "0/2" and ticket["series_job_id"] == ticket["job_id"]
        first = await wait(ticket)
        assert first["status"] == "failed" and first["progress"]["rea_coverage"] == "1/2"
        assert ref_profiles.catalog(root) == []
        explicit = rea_series.SeriesRequest(series_id="partial", resume=True, publish_partial=True)
        second = await wait(rea_series.enqueue(cfg, scheduler, queue, explicit))
        assert second["result"]["coverage_status"] == "partial"
        assert second["result"]["rea_coverage"] == "1/2"

    asyncio.run(run())


def test_remote_cancel_retries_network_and_preserves_lease(tmp_path, monkeypatch):
    cfg = Settings(m8_studio_data=tmp_path / "media", state_dir=tmp_path / "state")
    scheduler = ResourceScheduler(cfg.state_dir)
    queue = EngineJobQueue(cfg.state_dir)
    monkeypatch.setattr(rea_remote, "POLL_INTERVAL_SEC", 0.001)
    media = cfg.m8_studio_data / "sample.mp4"
    media.parent.mkdir()
    media.write_bytes(b"sample")
    original = httpx.AsyncClient

    async def run():
        cancel_received = asyncio.Event()
        allow_end = asyncio.Event()
        running = asyncio.Event()
        submitted = []
        attempts = 0

        async def remote(request):
            nonlocal attempts
            path = request.url.path
            if path == "/v1/admin/drain":
                return httpx.Response(200, json={"drained": True})
            if request.method == "DELETE":
                assert allow_end.is_set()
                return httpx.Response(200)
            assert (await scheduler.status())["busy"]
            if path.endswith("/decompose-json"):
                submitted.append(request.url.params["idempotency_key"])
                if len(submitted) == 1:
                    raise httpx.ReadError("resposta se perdeu", request=request)
                return httpx.Response(202, json={"job_id": "owned", "status": "queued"})
            if path.endswith("/cancel"):
                attempts += 1
                if attempts == 1:
                    raise httpx.ReadError("cancelamento sem resposta", request=request)
                cancel_received.set()
                return httpx.Response(200, json={"status": "cancelling"})
            running.set()
            return httpx.Response(200, json={"status": "cancelled" if allow_end.is_set() else "running"})

        async with original(transport=httpx.MockTransport(remote)) as client:
            async def work():
                return await ref_profiles.collect(
                    cfg, scheduler, client, {}, media, ref_profiles.options(cfg, "en", True, True, True),
                    multipart=False,
                )

            ticket = queue.submit_async(work, project_id=None, operation="rea_analyze", requires_resource=True)
            async with asyncio.timeout(10):
                await running.wait()
                assert queue.get_job(ticket["job_id"])["remote_job_id"] == "owned"
                assert queue.cancel_job(ticket["job_id"])["status"] == "cancelling"
                await cancel_received.wait()
                assert (await scheduler.status())["busy"]
                allow_end.set()
                while queue.get_job(ticket["job_id"])["status"] != "cancelled":
                    await asyncio.sleep(0.001)
        assert len(submitted) == 2 and len(set(submitted)) == 1
        assert not (await scheduler.status())["busy"]
        assert ref_profiles.catalog(ref_profiles.library_root(cfg)) == []

    asyncio.run(run())


@pytest.mark.parametrize("after_commit", [False, True])
def test_cancel_against_atomic_ref_profile_publication(tmp_path, after_commit):
    cfg = Settings(m8_studio_data=tmp_path / "media", state_dir=tmp_path / "state")
    queue = EngineJobQueue(cfg.state_dir)
    scheduler = ResourceScheduler(cfg.state_dir)
    media = cfg.m8_studio_data / "sample.mp4"
    media.parent.mkdir()
    media.write_bytes(b"source")

    async def run():
        gate = asyncio.Event()
        release = asyncio.Event()

        async def remote(request):
            path = request.url.path
            if path == "/v1/admin/drain":
                return httpx.Response(200, json={"drained": True})
            if request.method == "POST":
                return httpx.Response(202, json={"job_id": "race"})
            if path.endswith("/race") and request.method == "GET":
                return httpx.Response(200, json={"status": "completed", "result": {}})
            if path.endswith("/breakdown"):
                return httpx.Response(200, json={"shots": []})
            if path.endswith("/summary"):
                if not after_commit:
                    gate.set()
                    await release.wait()
                return httpx.Response(200, text="summary")
            if request.method == "DELETE":
                if after_commit:
                    gate.set()
                    await release.wait()
                return httpx.Response(200)
            return httpx.Response(404)

        async with httpx.AsyncClient(transport=httpx.MockTransport(remote)) as client:
            async def work():
                return await ref_profiles.collect(
                    cfg, scheduler, client, {}, media, ref_profiles.options(cfg, "en", True, True, True),
                    multipart=False,
                )

            ticket = queue.submit_async(work, project_id=None, operation="rea_analyze", requires_resource=True)
            async with asyncio.timeout(10):
                await gate.wait()
                queue.cancel_job(ticket["job_id"])
                release.set()
                while queue.get_job(ticket["job_id"])["status"] not in {"cancelled", "completed", "failed"}:
                    await asyncio.sleep(0.001)
        assert queue.get_job(ticket["job_id"])["status"] == ("completed" if after_commit else "cancelled")
        assert len(ref_profiles.catalog(ref_profiles.library_root(cfg))) == int(after_commit)

    asyncio.run(run())


def test_series_can_cancel_one_episode_without_cancelling_the_parent(tmp_path, monkeypatch):
    from media8_engine.job_queue import current_job

    cfg = Settings(m8_studio_data=tmp_path / "studio", state_dir=tmp_path / "state", rea_series_staged=False)
    scheduler = ResourceScheduler(cfg.state_dir)
    queue = EngineJobQueue(cfg.state_dir)
    root = ref_profiles.library_root(cfg)
    stored = root / ".episode-evidence" / "ref-test" / "r1"
    stored.mkdir(parents=True)
    (stored / "breakdown.json").write_text(
        json.dumps({"shots": [{"start": 0, "end": 4}], "source": {"duration": 4}}), encoding="utf-8",
    )

    async def run():
        running, finish = asyncio.Event(), asyncio.Event()

        async def fake_episode(_cfg, _scheduler, _client, item, wanted):
            if item.episode_id == "first":
                running.set()
                await finish.wait()
            current_job.get().checkpoint()
            return stored, {
                "variant": {"sha256": "b" * 64}, "breakdown_sha256": "c" * 64, "options": wanted,
            }

        monkeypatch.setattr(rea_series, "_episode", fake_episode)
        ticket = rea_series.enqueue(cfg, scheduler, queue, rea_series.SeriesRequest(
            series_id="cancel-individual", allow_partial_publish=True, episodes=[
                rea_series.Episode(episode_id="first", server_path="first.mp4"),
                rea_series.Episode(episode_id="second", server_path="second.mp4"),
            ],
        ))
        job_id = ticket["job_id"]
        async with asyncio.timeout(5):
            await running.wait()
            assert queue.cancel_episode(job_id, "first")["status"] == "cancelling"
            finish.set()
            while queue.get_job(job_id)["status"] not in {"completed", "failed", "cancelled"}:
                await asyncio.sleep(0.005)
        assert queue.get_job(job_id)["status"] == "completed"
        assert [row["status"] for row in queue.get_episodes(job_id)] == ["cancelled", "completed"]
        assert queue.get_episodes(job_id)[1]["evidence_path"] == ".episode-evidence/ref-test/r1"
        doc, = ref_profiles.catalog(root)
        assert doc["coverage_status"] == "partial"

    asyncio.run(run())
