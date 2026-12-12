"""Testes unitários e de contrato para o storage_manager (local-ssd e S3 agnóstico com verificação)."""

from __future__ import annotations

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


def test_legacy_s3_reader_and_purge_preserve_the_v1_contract(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path, backend="s3")
    _seed_project(cfg, "proj_s3")
    s3 = FakeS3Client()

    # 1. HOT -> WARM
    res_warm = storage_manager._transition_legacy(cfg, "proj_s3", "WARM", s3_client=s3)
    assert res_warm["changed"] is True
    assert res_warm["from_tier"] == "HOT"
    assert res_warm["to_tier"] == "WARM"
    assert res_warm["backend"] == "s3"
    assert res_warm["path"] == "s3://m8studio-warm/proj_s3"
    assert not (cfg.projects_dir / "proj_s3").exists()
    assert "proj_s3/derived/cut.mp4" in s3.buckets["m8studio-warm"]
    assert "proj_s3/recipe/transfer_manifest.json" in s3.buckets["m8studio-warm"]
    assert "proj_s3/inbox/raw.mov" not in s3.buckets["m8studio-warm"]

    listed = storage_manager.list_all_projects(cfg, s3_client=s3)
    assert len(listed) == 1 and listed[0]["tier"] == "WARM"

    # 2. WARM -> COLD (apaga m8studio-warm após validar m8studio-cold)
    res_cold = storage_manager._transition_legacy(cfg, "proj_s3", "COLD", keep_renders_in_cold=True, s3_client=s3)
    assert res_cold["tier"] == "COLD"
    assert res_cold["path"] == "s3://m8studio-cold/proj_s3"
    assert not any(k.startswith("proj_s3/") for k in s3.buckets["m8studio-warm"])
    assert "proj_s3/recipe/project.spec.json" in s3.buckets["m8studio-cold"]
    assert "proj_s3/renders/final.mp4" in s3.buckets["m8studio-cold"]
    assert "proj_s3/derived/cut.mp4" not in s3.buckets["m8studio-cold"]

    # Hydrate check em COLD lê inbox_manifest.json do S3 mesmo após reabertura prévia com inbox vazia
    storage_manager.transition_tier(cfg, "proj_s3", "HOT", s3_client=s3)
    storage_manager._transition_legacy(cfg, "proj_s3", "COLD", keep_renders_in_cold=True, s3_client=s3)
    hyd_missing = storage_manager.verify_hydrate_inputs(cfg, "proj_s3", s3_client=s3)
    assert hyd_missing["manifest_found"] is True
    assert hyd_missing["ready_to_hydrate"] is False
    assert hyd_missing["missing"][0]["rel_path"] == "raw.mov"

    # 3. COLD -> HOT (restaura para SSD e apaga m8studio-cold)
    res_hot = storage_manager.transition_tier(cfg, "proj_s3", "HOT", s3_client=s3)
    assert res_hot["tier"] == "HOT"
    assert res_hot["provenance"] == "legacy"
    assert (cfg.projects_dir / "proj_s3" / "recipe" / "project.spec.json").is_file()
    assert (cfg.projects_dir / "proj_s3" / "renders" / "final.mp4").is_file()
    assert not any(k.startswith("proj_s3/") for k in s3.buckets["m8studio-cold"])

    # 4. HOT -> WARM -> PURGE_TOTAL direto no bucket S3
    storage_manager._transition_legacy(cfg, "proj_s3", "WARM", s3_client=s3)
    purged = storage_manager.purge_total(cfg, "proj_s3", confirm=True, confirm_slug="proj_s3", s3_client=s3)
    assert purged["backend"] == "s3"
    assert not s3.buckets["m8studio-warm"]
    assert not s3.buckets["m8studio-cold"]


def test_s3_integrity_failure_preserves_source(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path, backend="s3")
    proj = _seed_project(cfg, "proj_guard")
    s3 = FakeS3Client()

    # Falha na validação de destino ao arquivar -> NÃO apaga o SSD local
    s3.corrupt_next_head_sha = True
    with pytest.raises(RuntimeError, match="sha256"):
        storage_manager._transition_legacy(cfg, "proj_guard", "WARM", s3_client=s3)
    assert proj.is_dir() and (proj / "inbox" / "raw.mov").is_file()

    # Arquiva limpo e corrompe download na volta -> NÃO apaga o bucket WARM nem cria HOT parcial
    storage_manager._transition_legacy(cfg, "proj_guard", "WARM", s3_client=s3)
    assert not proj.exists()
    s3.corrupt_next_download = True
    with pytest.raises(RuntimeError, match="SHA-256"):
        storage_manager.transition_tier(cfg, "proj_guard", "HOT", s3_client=s3)
    assert not proj.exists()
    assert "proj_guard/derived/cut.mp4" in s3.buckets["m8studio-warm"]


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
