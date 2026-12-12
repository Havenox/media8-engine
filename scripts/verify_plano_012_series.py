"""Verify a real staged series against an isolated engine and satellite."""

import argparse
import hashlib
import json
import os
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor


def request(base, path, body=None, *, headers=None, timeout=15):
    headers = dict(headers or {})
    if body is not None:
        headers["Content-Type"] = "application/json"
    data = json.dumps(body).encode() if body is not None else None
    with urllib.request.urlopen(urllib.request.Request(base + path, data=data, headers=headers), timeout=timeout) as response:
        return json.load(response)


def production_quiet():
    key = os.getenv("M8_PLAN012_GATE_KEY")
    if key is None:
        return True
    gate = request("http://127.0.0.1:8780", "/v1/scheduler", headers={"X-API-Key": key})
    return not gate["waiting"]


def render_during_series(engine, rea, project, output_name, started, job_id):
    renderer = "http://127.0.0.1:9847"
    print(json.dumps({"renderer_queued_sec": round(time.monotonic() - started, 2)}), flush=True)
    lease = request(engine, "/v1/gpu-lock/acquire", {
        "owner": "plano012-isolated-render", "service": "hf-renderer", "operation": "isolated-preemption",
        "timeout_sec": 540, "ttl_sec": 120,
    }, timeout=545)
    try:
        assert production_quiet(), "A produção recebeu trabalho antes do render sintético"
        state = request(rea, "/health")
        assert not state["running_job_ids"] and not state["worker_active"], state
        episodes = request(engine, f"/v1/jobs/{job_id}/episodes")["episodes"]
        assert not episodes[-1]["video_job_id"], episodes
        health = request(renderer, "/health")
        assert health["activeRenders"] == health["activeChunkSlots"] == 0, health
        token = os.environ["M8_PLAN012_RENDER_TOKEN"]
        print(json.dumps({"renderer_acquired_sec": round(time.monotonic() - started, 2),
                          "rea_worker_active": state["worker_active"]}), flush=True)
        payload = request(renderer, "/render", {
            "projectDir": project, "outputPath": output_name, "format": "mp4",
            "fps": 30, "gpu": True, "quality": "standard", "workers": 1,
        }, headers={"Authorization": "Bearer " + token}, timeout=95)
        assert payload["success"] and payload["outcome"] == "completed", payload
        state = request(rea, "/health")
        assert not state["running_job_ids"] and not state["worker_active"], state
        print(json.dumps({"renderer_finished_sec": round(time.monotonic() - started, 2),
                          "perf": payload.get("perf")}), flush=True)
    finally:
        request(engine, "/v1/gpu-lock/release", {"lease_id": lease["lease_id"]})


def await_series(engine, rea, job, *, renderer_project=None, renderer_output=None, cancel_after_render=False,
                 timeout_sec=840):
    job_id = job["job_id"]
    started = time.monotonic()
    concurrent = False
    previous = None
    observed = set()
    render = None
    render_pool = ThreadPoolExecutor(max_workers=1) if renderer_project else None
    cancelled = False
    while time.monotonic() - started < timeout_sec:
        if not production_quiet():
            request(engine, f"/v1/jobs/{job_id}/cancel", {})
            raise RuntimeError("A produção recebeu trabalho durante o ensaio")
        state = request(engine, f"/v1/jobs/{job_id}")
        entries = request(engine, f"/v1/jobs/{job_id}/episodes")["episodes"]
        service = request(rea, "/health")
        observed.update(job for item in entries if (job := item["video_job_id"]))
        ids = service.get("running_job_ids", [])
        concurrent |= len(ids) >= 2
        if render_pool is not None and render is None and concurrent:
            render = render_pool.submit(
                render_during_series, engine, rea, renderer_project, renderer_output, started, job_id,
            )
        if cancel_after_render and render is not None and render.done() and not cancelled:
            render.result()
            last = entries[-1]
            if last["status"] == "running" and last["video_job_id"] in ids:
                status = request(engine, f"/v1/jobs/{job_id}/episodes/{last['episode_id']}/cancel", {})
                assert status["status"] in {"cancelling", "cancelled"}, status
                cancelled = True
                print(json.dumps({"episode_cancelled_sec": round(time.monotonic() - started, 2),
                                  "episode": last["episode_id"]}), flush=True)
        snapshot = (state["status"], tuple((item["episode_id"], item["status"]) for item in entries), tuple(ids))
        if snapshot != previous:
            print(json.dumps({"elapsed_sec": round(time.monotonic() - started, 2), "state": snapshot, "rea": ids}), flush=True)
            previous = snapshot
        if state["status"] in {"completed", "cancelled", "failed"}:
            break
        time.sleep(0.8)
    else:
        request(engine, f"/v1/jobs/{job_id}/cancel", {})
        raise TimeoutError("Isolated series timed out")
    assert not service["worker_active"], service
    if render_pool is not None:
        assert render is not None
        render.result(timeout=10)
        render_pool.shutdown()
    info = {
        "wall_sec": round(time.monotonic() - started, 2), "job": job_id, "status": state["status"],
        "concurrent": concurrent, "profile": (state["result"] or {}).get("ref_profile"),
        "observed_video_jobs": len(observed), "remaining_remote_jobs": service["jobs_count"],
        "revision": (state["result"] or {}).get("revision"),
    }
    print(json.dumps(info), flush=True)
    return info, entries


def run(engine, rea, videos, renderer_project=None, renderer_output=None, cancel_after_render=False,
        timeout_sec=840, series_id="plano012-isolated"):
    job = request(engine, "/v1/ref-profiles/series", {
        "series_id": series_id,
        "episodes": [{"episode_id": f"ep-{idx}", "server_path": name} for idx, name in enumerate(videos, 1)],
    })
    info, entries = await_series(
        engine, rea, job, renderer_project=renderer_project, renderer_output=renderer_output,
        cancel_after_render=cancel_after_render, timeout_sec=timeout_sec,
    )
    assert info["concurrent"] and info["observed_video_jobs"] == len(videos), info
    if cancel_after_render:
        assert info["status"] == "failed", info
        assert [item["status"] for item in entries] == ["completed"] * (len(entries) - 1) + ["cancelled"], entries
        assert not info["profile"], info
        retry = request(engine, "/v1/ref-profiles/series", {"series_id": series_id, "resume": True})
        info, retried = await_series(engine, rea, retry, timeout_sec=timeout_sec)
        assert info["observed_video_jobs"] == 1, info
        assert [item["evidence_path"] for item in entries[:-1]] == [item["evidence_path"] for item in retried[:-1]]
        entries = retried
    else:
        assert all(item["audio_job_id"] and item["video_job_id"] for item in entries), entries
    assert info["status"] == "completed" and info["profile"] and info["remaining_remote_jobs"] == 0, info
    assert all(item["evidence_path"] for item in entries), entries
    profile = f"/v1/library/ref-profiles/{info['profile']}/{info['revision']}"
    manifest = request(engine, profile + "/breakdown")
    assert manifest["rea_coverage"] == f"{len(videos)}/{len(videos)}", manifest["rea_coverage"]
    assert [item["episode_id"] for item in manifest["episodes"]] == [item["episode_id"] for item in entries]
    for item in manifest["episodes"]:
        url = engine + profile + f"/episodes/{item['episode_id']}/breakdown.json"
        with urllib.request.urlopen(url, timeout=15) as response:
            assert hashlib.sha256(response.read()).hexdigest() == item["breakdown_sha256"], item["episode_id"]
    print(json.dumps({"verified_episode_breakdowns": len(videos), "revision": info["revision"]}), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--engine", required=True)
    parser.add_argument("--rea", required=True)
    parser.add_argument("--renderer-project")
    parser.add_argument("--renderer-output")
    parser.add_argument("--cancel-after-render", action="store_true")
    parser.add_argument("--timeout", type=int, default=840)
    parser.add_argument("--series-id", default="plano012-isolated")
    parser.add_argument("videos", nargs="+")
    args = parser.parse_args()
    run(args.engine, args.rea, args.videos, args.renderer_project, args.renderer_output, args.cancel_after_render,
        args.timeout, args.series_id)
