"""Run pytest on this file with the patched WhisperX service on PYTHONPATH."""

import threading

import pytest
from fastapi.testclient import TestClient

from whisperx_svc.api import create_app
from whisperx_svc.config import Settings
from whisperx_svc.worker import GpuSessionConflict, WhisperGpuWorker


TOKEN = "0d186d15eb5f4bda91833c2433240201"
OTHER = "6c4d16190dfb42c1b947ba69ef378916"


def test_transcribe_requires_owned_session_and_revoked_token_cannot_submit(tmp_path):
    asset = tmp_path / "fixture.mp4"
    asset.write_bytes(b"fixture")
    settings = Settings(gpu_session_required=True, jobs_dir=tmp_path / "jobs", m8_studio_root=tmp_path,
                        api_key="test-api-key")
    payload = {"server_path": str(asset)}
    with TestClient(create_app(settings), headers={"X-API-Key": "test-api-key"}) as client:
        assert client.post("/v1/transcribe-json?wait=false", json=payload).status_code == 409
        assert client.post(f"/v1/gpu-session/{TOKEN}").status_code == 200
        assert client.post(f"/v1/gpu-session/{OTHER}").status_code == 409
        evidence = client.delete(f"/v1/gpu-session/{TOKEN}")
        assert evidence.status_code == 200 and evidence.json()["worker_exited"] is True
        assert client.delete(f"/v1/gpu-session/{TOKEN}").json() == evidence.json()
        assert client.post(f"/v1/gpu-session/{TOKEN}").status_code == 409
        assert client.post("/v1/transcribe-json?wait=false", headers={"X-GPU-Session": TOKEN}, json=payload).status_code == 409
        assert not list(settings.jobs_dir.iterdir())


def test_drain_holds_ownership_until_worker_exit(tmp_path, monkeypatch):
    worker = WhisperGpuWorker(Settings(jobs_dir=tmp_path, gpu_session_required=True))
    shutting_down = threading.Event()
    allowed_to_exit = threading.Event()

    def stop_process():
        shutting_down.set()
        assert allowed_to_exit.wait(3)
        return -15

    monkeypatch.setattr(worker, "_shutdown_proc", stop_process)
    worker.start()
    result = {}
    try:
        worker.open_session(TOKEN)
        drain = threading.Thread(target=lambda: result.update(worker.drain_session(TOKEN)))
        drain.start()
        assert shutting_down.wait(3)
        assert not result
        with pytest.raises(GpuSessionConflict):
            worker.open_session(OTHER)
        with pytest.raises(GpuSessionConflict):
            worker.submit("late", tmp_path / "input", tmp_path / "job", {}, TOKEN)
        allowed_to_exit.set()
        drain.join(3)
        assert result["worker_exited"] and result["worker_exit_code"] == -15
        worker.open_session(OTHER)
    finally:
        allowed_to_exit.set()
        worker.stop()
