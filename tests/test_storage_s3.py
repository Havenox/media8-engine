"""Testes unitários e de contrato para o storage_manager (local-ssd e S3 agnóstico com verificação)."""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from media8_engine import storage_manager
from media8_engine.api import create_app
from media8_engine.config import Settings


class _FakePaginator:
    def __init__(self, client: "FakeS3Client") -> None:
        self._client = client

    def paginate(self, *, Bucket: str, Prefix: str = "", Delimiter: str = "") -> list[dict[str, Any]]:
        return [self._client.list_objects_v2(Bucket=Bucket, Prefix=Prefix, Delimiter=Delimiter)]


class FakeS3Client:
    """Simulador leve de S3 compatível com SigV4 / HeadObject / Paginator."""

    def __init__(self) -> None:
        self.buckets: dict[str, dict[str, tuple[bytes, dict[str, str]]]] = {
            "m8studio-warm": {},
            "m8studio-cold": {},
        }
        self.corrupt_next_download: bool = False
        self.corrupt_next_head_sha: bool = False

    def get_paginator(self, name: str) -> _FakePaginator:
        assert name == "list_objects_v2"
        return _FakePaginator(self)

    def list_objects_v2(
        self,
        *,
        Bucket: str,
        Prefix: str = "",
        Delimiter: str = "",
        MaxKeys: int = 1000,
    ) -> dict[str, Any]:
        store = self.buckets[Bucket]
        keys = sorted(k for k in store if k.startswith(Prefix))
        if Delimiter == "/":
            prefixes: set[str] = set()
            for k in keys:
                rest = k[len(Prefix) :]
                if "/" in rest:
                    prefixes.add(Prefix + rest.split("/", 1)[0] + "/")
            return {"CommonPrefixes": [{"Prefix": p} for p in sorted(prefixes)]}
        contents = [{"Key": k, "Size": len(store[k][0]), "ETag": '"fake"'} for k in keys[:MaxKeys]]
        return {"Contents": contents, "KeyCount": len(contents)}

    def upload_file(
        self,
        Filename: str,
        Bucket: str,
        Key: str,
        ExtraArgs: dict[str, Any] | None = None,
        Config: Any = None,
    ) -> None:
        data = Path(Filename).read_bytes()
        meta = dict((ExtraArgs or {}).get("Metadata") or {})
        self.buckets[Bucket][Key] = (data, meta)

    def head_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        if Key not in self.buckets[Bucket]:
            raise FileNotFoundError(f"Key not found: {Bucket}/{Key}")
        data, meta = self.buckets[Bucket][Key]
        out_meta = dict(meta)
        if self.corrupt_next_head_sha:
            self.corrupt_next_head_sha = False
            out_meta["sha256"] = "0" * 64
        return {"ContentLength": len(data), "Metadata": out_meta}

    def download_file(self, Bucket: str, Key: str, Filename: str, Config: Any = None) -> None:
        data, _ = self.buckets[Bucket][Key]
        if self.corrupt_next_download:
            self.corrupt_next_download = False
            data = bytes([data[0] ^ 0xFF]) + data[1:]
        Path(Filename).write_bytes(data)

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        if Key not in self.buckets[Bucket]:
            raise FileNotFoundError(f"NoSuchKey: {Key}")
        data, _ = self.buckets[Bucket][Key]
        return {"Body": io.BytesIO(data)}

    def delete_objects(self, *, Bucket: str, Delete: dict[str, Any]) -> dict[str, Any]:
        deleted = []
        for item in Delete.get("Objects", []):
            k = item["Key"]
            self.buckets[Bucket].pop(k, None)
            deleted.append({"Key": k})
        return {"Deleted": deleted, "Errors": []}


def _make_settings(tmp_path: Path, *, backend: str = "s3") -> Settings:
    return Settings(
        m8_studio_data=tmp_path / "m8",
        jobs_dir=tmp_path / "jobs",
        state_dir=tmp_path / "state",
        storage_backend=backend,
        s3_endpoint="http://127.0.0.1:9000",
        s3_region="us-east-1",
        s3_force_path_style=True,
        s3_access_key="ak",
        s3_secret_key="sk",
        s3_bucket_warm="m8studio-warm",
        s3_bucket_cold="m8studio-cold",
    )


def _seed_project(settings: Settings, project_id: str) -> Path:
    proj = settings.projects_dir / project_id
    for sub in ("inbox", "derived", "recipe", "hf", "renders"):
        (proj / sub).mkdir(parents=True, exist_ok=True)
    (proj / "inbox" / "raw.mov").write_bytes(b"RAW-CAMERA-BYTES" * 100)
    (proj / "derived" / "cut.mp4").write_bytes(b"DERIVED-CUT-BYTES" * 40)
    (proj / "recipe" / "project.spec.json").write_text('{"title": "Teste"}', encoding="utf-8")
    (proj / "hf" / "index.html").write_text("<html></html>", encoding="utf-8")
    (proj / "hf" / "renders").mkdir(parents=True, exist_ok=True)
    (proj / "hf" / "renders" / "final.mp4").write_bytes(b"FINAL-MP4-BYTES" * 20)
    return proj


def test_local_ssd_roundtrip(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path, backend="local-ssd")
    _seed_project(cfg, "proj_local")

    w = storage_manager.transition_tier(cfg, "proj_local", "WARM")
    assert w["changed"] and w["tier"] == "WARM"
    assert not (cfg.projects_dir / "proj_local").exists()
    assert not (cfg.archive_warm_dir / "proj_local" / "inbox").exists()

    c = storage_manager.transition_tier(cfg, "proj_local", "COLD")
    assert c["changed"] and c["tier"] == "COLD"
    assert not (cfg.archive_warm_dir / "proj_local").exists()
    assert (cfg.archive_cold_dir / "proj_local" / "renders" / "final.mp4").is_file()

    h = storage_manager.transition_tier(cfg, "proj_local", "HOT")
    assert h["changed"] and h["tier"] == "HOT"
    assert (cfg.projects_dir / "proj_local" / "recipe" / "project.spec.json").is_file()

    p = storage_manager.purge_total(cfg, "proj_local", confirm=True, confirm_slug="proj_local")
    assert p["action"] == "PURGE_TOTAL"
    assert not (cfg.projects_dir / "proj_local").exists()


def _seed_legacy(client, bucket, slug, files):
    def put(path, data):
        sha = hashlib.sha256(data).hexdigest()
        client.buckets[bucket][f"{slug}/{path}"] = data, {"sha256": sha}
        return {"rel_path": path, "size_bytes": len(data), "sha256": sha}

    entries = [put(path, data) for path, data in files.items()]
    put("recipe/transfer_manifest.json", json.dumps({"project_id": slug, "files": entries}).encode())


def test_legacy_s3_reader_and_purge_preserve_the_v1_contract(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path, backend="s3")
    s3 = FakeS3Client()
    recipe = {
        "recipe/project.spec.json": b"{}",
        "recipe/inbox_manifest.json": b'{"files":[{"rel_path":"raw.mov","size_bytes":10,"sha256":"example"}]}',
        "renders/final.mp4": b"rendition",
    }
    _seed_legacy(s3, cfg.s3_bucket_warm, "warm-v1", {**recipe, "hf/index.html": b"<html></html>"})
    _seed_legacy(s3, cfg.s3_bucket_cold, "cold-v1", recipe)
    listed = storage_manager.list_all_projects(cfg, s3_client=s3)
    assert {item["tier"] for item in listed} == {"WARM", "COLD"}
    for slug in ("warm-v1", "cold-v1"):
        hyd = storage_manager.verify_hydrate_inputs(cfg, slug, s3_client=s3)
        assert hyd["manifest_found"] and not hyd["ready_to_hydrate"]
        assert hyd["missing"][0]["rel_path"] == "raw.mov"
    hot = storage_manager.transition_tier(cfg, "cold-v1", "HOT", s3_client=s3)
    assert hot["tier"] == "HOT" and hot["provenance"] == "legacy"
    assert not hot["original_inputs_attested"]
    assert (cfg.projects_dir / "cold-v1" / "renders" / "final.mp4").read_bytes() == b"rendition"
    purged = storage_manager.purge_total(cfg, "warm-v1", confirm=True, confirm_slug="warm-v1", s3_client=s3)
    assert purged["backend"] == "s3"
    assert not any(s3.buckets.values())


def test_s3_integrity_failure_preserves_source(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path, backend="s3")
    s3 = FakeS3Client()
    _seed_legacy(s3, cfg.s3_bucket_warm, "proj_guard", {"derived/cut.mp4": b"original"})
    s3.corrupt_next_download = True
    with pytest.raises(RuntimeError, match="SHA-256"):
        storage_manager.transition_tier(cfg, "proj_guard", "HOT", s3_client=s3)
    assert not (cfg.projects_dir / "proj_guard").exists()
    assert "proj_guard/derived/cut.mp4" in s3.buckets[cfg.s3_bucket_warm]


@pytest.mark.parametrize("tier", ["WARM", "COLD"])
def test_legacy_helper_refuses_s3_writes(tmp_path, tier):
    cfg, s3 = _make_settings(tmp_path), FakeS3Client()
    source = _seed_project(cfg, "legacy-refusal")
    with pytest.raises(ValueError, match="só restaura para HOT"):
        storage_manager._transition_legacy(cfg, source.name, tier, s3_client=s3)
    assert (source / "inbox/raw.mov").is_file()
    assert not any(s3.buckets.values())


@pytest.mark.parametrize("transport", ["rest", "mcp"])
@pytest.mark.parametrize("destination", ["WARM", "COLD", "WARM-to-COLD", "v1-to-COLD"])
def test_public_s3_transition_writes_only_v2(tmp_path, monkeypatch, transport, destination):
    cfg, s3 = _make_settings(tmp_path), FakeS3Client()
    monkeypatch.setattr(storage_manager, "_create_s3_client", lambda _: s3)
    slug = "contract"
    original_files = {
        "inbox/raw.mov": b"raw footage",
        "inbox/references/reference.mp4": b"reference",
    }
    if destination == "v1-to-COLD":
        _seed_legacy(s3, cfg.s3_bucket_warm, slug, {"recipe/project.spec.json": b"{}"})
    else:
        root = _seed_project(cfg, slug)
        for path, data in original_files.items():
            dest = root / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        (root / "inbox" / "empty").mkdir()

    upload = s3.upload_file

    def v2_upload(filename, bucket, key, **kwargs):
        assert key.startswith("v2/"), key
        return upload(filename, bucket, key, **kwargs)

    monkeypatch.setattr(s3, "upload_file", v2_upload)
    with TestClient(create_app(cfg)) as http:
        def transition(tier):
            request = {"target_tier": tier}
            if transport == "rest":
                response = http.post(f"/v1/projects/{slug}/storage/transition", json=request)
                assert response.status_code == 200, response.text
                return response.json()
            response = http.post("/mcp/", headers={"Accept": "application/json, text/event-stream"}, json={
                "jsonrpc": "2.0", "method": "tools/call", "id": 1,
                "params": {"name": "m8_storage_transition", "arguments": {"project_id": slug, **request}},
            })
            assert response.status_code == 200, response.text
            result = response.json()["result"]
            assert not result.get("isError"), result
            return json.loads(result["content"][0]["text"])

        if destination == "WARM-to-COLD":
            assert transition("WARM")["storage_format"] == "v2"
        tier = destination.split("-to-")[-1]
        result = transition(tier)
        assert result["storage_format"] == "v2"
        assert result["tier"] == tier
        bucket = cfg.s3_bucket_warm if tier == "WARM" else cfg.s3_bucket_cold
        assert all(key.startswith("v2/") for store in s3.buckets.values() for key in store)
        manifest, = [data for key, (data, _) in s3.buckets[bucket].items() if key.endswith("/manifest.json")]
        paths = {item["path"] for item in json.loads(manifest)["entries"]}
        if tier == "WARM":
            assert paths >= {*original_files, "inbox/empty"}
            transition("HOT")
            for path, data in original_files.items():
                assert (root / path).read_bytes() == data
            assert (root / "inbox" / "empty").is_dir()
        else:
            assert "recipe/project.spec.json" in paths
            assert any(key.endswith("/cold.tar.zst") for key in s3.buckets[bucket])


def test_invalid_backend_and_health_contract(tmp_path: Path) -> None:
    bad = Settings(m8_studio_data=tmp_path / "m8", jobs_dir=tmp_path / "j", state_dir=tmp_path / "s", storage_backend="minio-s3")
    with pytest.raises(ValueError, match="storage_backend inválido"):
        storage_manager.list_all_projects(bad)

    app = create_app(_make_settings(tmp_path, backend="s3"))
    with TestClient(app) as client:
        r = client.get("/health")
        assert r.status_code == 200
        body = r.json()
        assert body["storage_backend"] == "s3"
        assert body["s3_configured"] is True
        assert body["s3_endpoint"] == "http://127.0.0.1:9000"

def test_skills_runtime_survives_warm_hot_via_s3(tmp_path):
    cfg=_make_settings(tmp_path,backend="s3")
    project=_seed_project(cfg,"runtime")
    rel=Path("hf/assets/skills/demo/1.0.0/runtime.js")
    (project/rel).parent.mkdir(parents=True)
    content=b"export const runtime = true;"
    (project/rel).write_bytes(content)
    fake=FakeS3Client()
    storage_manager.transition_tier(cfg,"runtime","WARM",s3_client=fake)
    storage_manager.transition_tier(cfg,"runtime","HOT",s3_client=fake)
    assert not (project/rel).is_symlink()
    assert (project/rel).read_bytes()==content
