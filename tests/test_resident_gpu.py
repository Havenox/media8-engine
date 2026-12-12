import asyncio

import pytest

from media8_engine.resident_gpu import ResidentGpuLane
from media8_engine.scheduler import ResourceScheduler
from media8_engine.clients import _producer_performance
from media8_engine.config import Settings
from media8_engine.qa_gate import PortaoWorker


def test_producer_metrics_allow_only_numeric_data_from_completed_sse():
    perf = {
        "captureAvgMs": 7,
        "chunks": [{"chunk": 0, "wallMs": 51}, {"chunk": 1, "wallMs": 62}],
        "observability": {"events": [
            {"phase": "browser_probe", "durationMs": 2, "message": "private path"},
            {"phase": "capture_disk", "status": "started"},
            {"phase": "capture_disk", "durationMs": 18, "data": {"private": "value"}},
        ]},
    }
    result = _producer_performance(perf)
    assert result["events_scope"] == "first_chunk"
    assert "parallel_chunks" in result["overlap_possible"]
    assert result["events"] == [{"stage": "browser_probe", "durationMs": 2},
                                {"stage": "capture_disk", "durationMs": 18}]


@pytest.mark.parametrize("service,competitor", [("media8-qa", "hf-renderer"), ("whisperx", "rea-video")])
def test_preempt_only_after_confirmed_exit_and_resume_in_order(tmp_path, service, competitor):
    async def run():
        scheduler = ResourceScheduler(tmp_path)
        active = asyncio.Event()
        complete_active = asyncio.Event()
        draining = asyncio.Event()
        exited = asyncio.Event()
        timeline = []

        async def stop():
            draining.set()
            await exited.wait()
            timeline.append("exit")
            return {"worker_exited": True}

        async def first():
            timeline.append("first")
            active.set()
            await complete_active.wait()
            return {}

        async def second():
            timeline.append("second")
            return {}

        async def competing():
            async with scheduler.hold("test", competitor, "competing"):
                timeline.append("competitor")

        lane = ResidentGpuLane(scheduler, service, 10, stop)
        initial = asyncio.create_task(lane.submit(first, batch="batch"))
        await active.wait()
        competitor_job = asyncio.create_task(competing())
        while not scheduler.resident_drain_requested(service):
            await asyncio.sleep(0)
        next_job = asyncio.create_task(lane.submit(second, batch="batch"))
        complete_active.set()
        await draining.wait()
        assert timeline == ["first"]
        active_lease = (await scheduler.status())["active"][0]
        assert active_lease["service"] == service
        assert not await scheduler.release(active_lease["lease_id"], allow_managed=False)
        exited.set()
        result, _, subsequent = await asyncio.gather(initial, competitor_job, next_job)
        assert timeline[:4] == ["first", "exit", "competitor", "second"]
        assert result["performance"]["resource_window"]["files_in_batch_window"] == 1
        assert subsequent["performance"]["resource_window"]["previous_drain"]["reason"] == "preempted"
        await lane.close()
        assert not (await scheduler.status())["busy"]

    asyncio.run(asyncio.wait_for(run(), 5))


@pytest.mark.parametrize("error", [ValueError, TimeoutError, asyncio.CancelledError])
def test_error_timeout_and_cancellation_clean_up_before_next_file(tmp_path, error):
    async def run():
        timeline = []
        scheduler = ResourceScheduler(tmp_path)

        async def stop():
            timeline.append("drain")
            return {"worker_exited": True}

        async def broken():
            timeline.append("broken")
            raise error

        async def pending():
            timeline.append("pending")
            return {}

        lane = ResidentGpuLane(scheduler, "whisperx", 10, stop)
        first = asyncio.create_task(lane.submit(broken))
        next_job = asyncio.create_task(lane.submit(pending))
        with pytest.raises(error):
            await first
        await next_job
        await lane.close()
        assert timeline == ["broken", "drain", "pending", "drain"]

    asyncio.run(asyncio.wait_for(run(), 5))


def test_portao_subprocess_reuse_and_confirmed_exit(tmp_path, monkeypatch):
    from media8_engine import qa_gate

    script = tmp_path / "portao_worker.py"
    script.write_text(
        "import json, os, sys\n"
        "print(json.dumps({'ready': True, 'import_sec': 0}), flush=True)\n"
        "for line in sys.stdin:\n"
        "    print(json.dumps({'result': {'worker_pid': os.getpid(), 'performance': {'portao': {}}}}), flush=True)\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(qa_gate, "_portao_args", lambda *a, **kw: ([], {}, 1))

    async def run():
        cfg = Settings(state_dir=tmp_path, vendor_helpers_dir=tmp_path)
        scheduler = ResourceScheduler(tmp_path)
        worker = PortaoWorker(cfg)
        lane = ResidentGpuLane(scheduler, "media8-qa", 10, worker.stop)
        operation = lambda: worker.run(None, video_path=tmp_path / "fixture.mp4")
        a = await lane.submit(operation)
        b = await lane.submit(operation)
        process = worker.process
        assert a["worker_pid"] == b["worker_pid"] == process.pid
        async with scheduler.hold("test", "hf-renderer", "verify_exit"):
            assert process.returncode == 0
            assert worker.process is None
            assert (await scheduler.status())["recent"][0]["drain"]["worker_exited"]
        await lane.close()

    asyncio.run(asyncio.wait_for(run(), 5))


def test_transcription_cache_key_changes_only_after_drain(tmp_path):
    async def run():
        starts = []

        async def stop():
            starts.append("exit")
            return {"worker_exited": True}

        async def inference(label):
            starts.append(label)
            return {}

        lane = ResidentGpuLane(ResourceScheduler(tmp_path), "whisperx", 10, stop)
        results = await asyncio.gather(
            lane.submit(lambda: inference("one"), cache_key=("pt",)),
            lane.submit(lambda: inference("two"), cache_key=("pt",)),
            lane.submit(lambda: inference("three"), cache_key=("en",)),
        )
        assert starts == ["one", "two", "exit", "three"]
        assert results[-1]["performance"]["resource_window"]["previous_drain"]["reason"] == "cache_key_changed"
        await lane.close()

    asyncio.run(asyncio.wait_for(run(), 5))
