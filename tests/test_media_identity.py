import asyncio
import hashlib
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from media8_engine import media_identity, storage_format, storage_manager, transfer
from media8_engine.api import create_app
from media8_engine.config import Settings
from test_storage_s3 import FakeS3Client

BASE = "/v1/projects/scratch"
PREFLIGHT = BASE + "/media/preflight"


def settings(tmp_path: Path, **kwargs) -> Settings:
    return Settings(
        m8_studio_data=tmp_path / "studio", jobs_dir=tmp_path / "jobs", state_dir=tmp_path / "state",
        api_key="scratch-key", storage_backend=kwargs.pop("storage_backend", "local-ssd"), **kwargs,
    )


def identity(data: bytes, **kwargs) -> dict:
    return {"role": "inbox", "filename": "camera.mp4",
            "size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(), **kwargs}


def test_preflight_auth_reuse_alias_conflict_and_physical_verification(tmp_path, monkeypatch):
    cfg = settings(tmp_path)
    data = b"original"
    request = identity(data)
    auth = {"X-API-Key": "scratch-key"}
    with TestClient(create_app(cfg)) as client:
        assert client.post(PREFLIGHT, json=request).status_code == 401
        client.headers.update(auth)
        assert client.post(PREFLIGHT, json=request).status_code == 404
        assert client.post(BASE + "/init").status_code == 200
        assert PREFLIGHT.replace("scratch", "{project_id}") in client.get("/openapi.json").json()["paths"]
        assert client.post(PREFLIGHT, json=request).json()["status"] == "upload_required"
        initial = client.post(BASE + "/upload-raw", params={"filename": "camera.mp4"}, content=data).json()
        assert initial["stored_path"] == "inbox/camera.mp4"
        assert initial["original_sha256"] == initial["stored_sha256"] == request["sha256"]
        assert initial["action"] == "pass_through" and initial["reused"] is False

        alias = {**request, "filename": "another-name.mp4"}
        reused = client.post(PREFLIGHT, json=alias).json()
        assert (reused["status"], reused["reused"], reused["stored_path"]) == (
            "reused", True, initial["stored_path"],
        )
        root = cfg.projects_dir / "scratch"
        entry, = media_identity.load(root)
        assert entry["aliases"] == ["inbox/another-name.mp4"]
        same = client.post(BASE + "/upload", files={"file": ("new-name.mp4", data)}).json()
        assert same["reused"] and same["stored_path"] == initial["stored_path"]
        assert sorted(path.name for path in (root / "inbox").iterdir()) == ["camera.mp4"]

        another_role = client.post(PREFLIGHT, json={**alias, "role": "reference"}).json()
        assert another_role["status"] == "upload_required"
        other_project = BASE.replace("scratch", "another")
        client.post(other_project + "/init")
        assert client.post(other_project + "/media/preflight", json=alias).json()["status"] == "upload_required"

        collision = client.post(PREFLIGHT, json=identity(b"different"))
        assert collision.status_code == 409
        assert collision.json()["detail"]["stored_sha256"] == initial["stored_sha256"]
        stored = root / initial["stored_path"]
        assert stored.read_bytes() == data
        stored.write_bytes(b"damaged!")
        assert client.post(PREFLIGHT, json=request).status_code == 409
        assert client.post(PREFLIGHT, json=alias).json()["status"] == "upload_required"
        stored.unlink()
        assert client.post(PREFLIGHT, json=request).json()["status"] == "upload_required"

        monkeypatch.setattr(transfer.shutil, "disk_usage", lambda _: type("Disk", (), {"free": 0})())
        assert client.post(PREFLIGHT, json=request).status_code == 507


def test_concurrent_upload_and_async_cancellation(tmp_path):
    cfg = settings(tmp_path)
    root = cfg.projects_dir / "scratch"

    async def exercise():
        app = create_app(cfg)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test",
                                     headers={"X-API-Key": "scratch-key"}) as client:
            async def upload(data, filename="camera.mp4"):
                return await client.post(BASE + "/upload-raw", content=data, params={"filename": filename})

            results = await asyncio.gather(upload(b"A"), upload(b"B"))
            assert sorted(response.status_code for response in results) == [200, 409]
            winner = (root / "inbox/camera.mp4").read_bytes()
            retries = await asyncio.gather(upload(winner, "copy.mp4"), upload(winner))
            assert all(response.json()["reused"] for response in retries)
            assert all(response.json()["stored_path"] == "inbox/camera.mp4" for response in retries)

            sent = asyncio.Event()

            async def incomplete():
                yield b"unfinished"
                sent.set()
                await asyncio.Future()

            cancelled = asyncio.create_task(upload(incomplete(), "cancelled.mp4"))
            await asyncio.wait_for(sent.wait(), timeout=5)
            cancelled.cancel()
            with pytest.raises(asyncio.CancelledError):
                await cancelled

    asyncio.run(exercise())
    assert sorted(p.name for p in (root / "inbox").iterdir()) == ["camera.mp4"]
    assert not list(root.rglob("*.part*"))
    assert len(media_identity.load(root)) == 1


def test_warm_v2_roundtrip_restores_identity_and_reuse(tmp_path, monkeypatch):
    cfg = settings(tmp_path, storage_backend="s3", s3_endpoint="http://unused",
                   s3_access_key="scratch", s3_secret_key="scratch-secret")
    s3 = FakeS3Client()
    monkeypatch.setattr(storage_manager, "_create_s3_client", lambda _: s3)
    root = cfg.projects_dir / "scratch"
    with TestClient(create_app(cfg), headers={"X-API-Key": "scratch-key"}) as client:
        client.post(BASE + "/init")
        upload = client.post(BASE + "/upload-raw", params={"filename": "cut.mp4", "target": "hf_assets"},
                             content=b"test canonical cut")
        assert upload.status_code == 200, upload.text
        before = storage_format.inventory(root)
        storage_manager.transition_tier(cfg, "scratch", "WARM", s3_client=s3)
        assert not root.exists()
        storage_manager.transition_tier(cfg, "scratch", "HOT", s3_client=s3)
        assert storage_format.inventory(root) == before
        preflight = client.post(PREFLIGHT, json={
            "role": "asset", "filename": "cut.mp4", "size_bytes": len(b"test canonical cut"),
            "sha256": upload.json()["original_sha256"],
        })
        assert preflight.json()["status"] == "reused"
        assert preflight.json()["stored_path"] == "hf/assets/cut.mp4"
