"""Testes de contrato para transferência LAN, download Range, words, biblioteca, REA e MCP (19 tools)."""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from media8_engine import clients, storage_manager
from media8_engine.api import create_app
from media8_engine.config import Settings


def _make_settings(tmp_path: Path, **extra: Any) -> Settings:
    lib = tmp_path / "m8" / "library"
    (lib / "brand-kits").mkdir(parents=True, exist_ok=True)
    (lib / "brand-kits" / "padrao-ouro-v2.json").write_text(
        json.dumps({"id": "padrao-ouro-v2", "name": "Padrão Ouro v2", "colors": {"accent": "#E6D2A8"}}),
        encoding="utf-8",
    )
    (lib / "brand-kits" / "consultorio-elegancia.json").write_text(
        json.dumps(
            {
                "id": "consultorio-elegancia",
                "name": "Consultório Elegância",
                "inherits": "padrao-ouro-v2",
                "colors": {"accent_secondary": "#B8863B"},
            }
        ),
        encoding="utf-8",
    )
    return Settings(
        m8_studio_data=tmp_path / "m8",
        jobs_dir=tmp_path / "jobs",
        state_dir=tmp_path / "state",
        vendor_helpers_dir=Path("/app/vendor_helpers"),
        storage_backend="local-ssd",
        **extra,
    )


def test_upload_multipart_raw_dedup_overwrite_and_sha_mismatch(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path)
    app = create_app(cfg)
    payload = b"hello media8 video bytes" * 100
    sha = hashlib.sha256(payload).hexdigest()

    with TestClient(app) as client:
        # 1. Multipart upload inicial
        r1 = client.post(
            "/v1/projects/p_up/upload",
            params={"target": "inbox", "expected_sha256": sha},
            files={"file": ("take1.mp4", payload, "video/mp4")},
        )
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["sha256"] == sha
        assert d1["deduplicated"] is False
        assert d1["rel_path"] == "inbox/take1.mp4"

        # 2. Mesmo SHA sem overwrite -> deduplicated=True
        r2 = client.post(
            "/v1/projects/p_up/upload-raw",
            params={"filename": "take1.mp4", "target": "inbox"},
            headers={"X-Expected-SHA256": sha},
            content=payload,
        )
        assert r2.status_code == 200
        assert r2.json()["deduplicated"] is True

        # 3. Conteúdo diferente sem overwrite -> 409 Conflict
        r3 = client.post(
            "/v1/projects/p_up/upload-raw",
            params={"filename": "take1.mp4", "target": "inbox"},
            content=b"modified bytes",
        )
        assert r3.status_code == 409

        # 4. Conteúdo diferente com overwrite=True -> 200 overwritten=True
        r4 = client.post(
            "/v1/projects/p_up/upload-raw",
            params={"filename": "take1.mp4", "target": "inbox", "overwrite": "true"},
            content=b"modified bytes",
        )
        assert r4.status_code == 200
        assert r4.json()["overwritten"] is True

        # 5. SHA divergente -> 400 Bad Request e não sobrescreve
        r5 = client.post(
            "/v1/projects/p_up/upload",
            params={"target": "references", "expected_sha256": "0" * 64},
            files={"file": ("ref.mp4", b"abc", "video/mp4")},
        )
        assert r5.status_code == 400
        assert not (cfg.projects_dir / "p_up" / "inbox" / "references" / "ref.mp4").exists()


def test_upload_blocks_warm_cold_projects_and_path_traversal(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path)
    app = create_app(cfg)

    with TestClient(app) as client:
        assert client.post("/v1/projects/p_tier/init").status_code == 200
        storage_manager.transition_tier(cfg, "p_tier", "WARM")

        r_warm = client.post(
            "/v1/projects/p_tier/upload-raw",
            params={"filename": "x.mp4", "target": "inbox"},
            content=b"data",
        )
        assert r_warm.status_code == 409

        # Path traversal e arquivos ocultos bloqueados
        for bad_name in ("../escape.mp4", "sub/evil.mp4", ".env", "a\\b.mp4"):
            r_bad = client.post(
                "/v1/projects/p_sec/upload-raw",
                params={"filename": bad_name, "target": "inbox"},
                content=b"x",
            )
            assert r_bad.status_code in (400, 403)

        r_bad_sub = client.post(
            "/v1/projects/p_sec/upload-raw",
            params={"filename": "ok.mp4", "target": "inbox", "subdir": "../outside"},
            content=b"x",
        )
        assert r_bad_sub.status_code == 403

        r_bad_dl = client.get("/v1/projects/p_sec/download", params={"path": "../../etc/passwd"})
        assert r_bad_dl.status_code == 403


def test_upload_max_mb_limit_returns_413(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path, max_upload_mb=1)
    app = create_app(cfg)
    too_big = b"A" * (1024 * 1024 + 512)

    with TestClient(app) as client:
        r = client.post(
            "/v1/projects/p_lim/upload-raw",
            params={"filename": "big.json", "target": "recipe"},
            content=too_big,
        )
        assert r.status_code == 413
        assert not (cfg.projects_dir / "p_lim" / "recipe" / "big.json").exists()


@pytest.mark.parametrize("free_gib", [30, 10])
def test_raw_large_media_checks_disk_only(tmp_path, monkeypatch, free_gib):
    from types import SimpleNamespace
    from media8_engine import media_staging

    cfg = _make_settings(tmp_path, max_upload_mb=1)
    monkeypatch.setattr(media_staging.shutil, "disk_usage",
                        lambda _: SimpleNamespace(free=free_gib * 1024**3))
    with TestClient(create_app(cfg)) as client:
        response = client.post(
            "/v1/projects/p_large/upload-raw", params={"filename": "master.mov", "normalize": "off"},
            headers={"content-length": str(15 * 1024**3)}, content=b"sample",
        )
    assert response.status_code == (200 if free_gib > 15 else 507), response.text

def test_files_listing_and_download_range_206_and_renders(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path)
    app = create_app(cfg)
    proj = cfg.projects_dir / "p_dl"
    (proj / "renders").mkdir(parents=True, exist_ok=True)
    data = b"0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    (proj / "renders" / "final.mp4").write_bytes(data)

    with TestClient(app) as client:
        r_list = client.get("/v1/projects/p_dl/files", params={"scope": "renders"})
        assert r_list.status_code == 200
        files = r_list.json()["files"]
        assert len(files) == 1
        assert files[0]["rel_path"] == "renders/final.mp4"

        r_range = client.get(
            "/v1/projects/p_dl/download",
            params={"path": "renders/final.mp4"},
            headers={"Range": "bytes=0-9"},
        )
        assert r_range.status_code == 206
        assert r_range.content == b"0123456789"
        assert r_range.headers["x-file-size"] == str(len(data))

        r_short = client.get("/v1/projects/p_dl/renders/final.mp4")
        assert r_short.status_code == 200
        assert r_short.content == data


def test_words_endpoint_and_word_timing_endpoint(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path)
    app = create_app(cfg)
    proj = cfg.projects_dir / "p_words"
    cut = proj / "derived" / "cut.mp4"
    cut.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-i", "color=c=black:s=160x160:d=1.5:r=30",
            "-f", "lavfi", "-i", "sine=frequency=520:duration=1.5",
            "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest", str(cut),
        ],
        check=True,
    )
    (proj / "recipe").mkdir(parents=True, exist_ok=True)
    (proj / "recipe" / "whisperx.json").write_text(
        json.dumps({"words": [{"word": "Primeiro", "start": 0.1, "end": 0.5}, {"word": "passo", "start": 0.6, "end": 1.1}]}),
        encoding="utf-8",
    )

    with TestClient(app) as client:
        r_wt = client.post("/v1/projects/p_words/word-timing")
        assert r_wt.status_code == 200
        assert r_wt.json()["words_count"] == 2

        r_w = client.get("/v1/projects/p_words/words", params={"start": 0.0, "end": 1.2})
        assert r_w.status_code == 200
        payload = r_w.json()
        assert payload["source"] == "onda"
        assert payload["words_count"] == 2
        assert [w["text"] for w in payload["words"]] == ["Primeiro", "passo"]


def test_brand_kits_and_sfx_library_endpoints(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path)
    app = create_app(cfg)

    with TestClient(app) as client:
        r_list = client.get("/v1/library/brand-kits")
        assert r_list.status_code == 200
        ids = [k["id"] for k in r_list.json()["brand_kits"]]
        assert "consultorio-elegancia" in ids

        r_det = client.get("/v1/library/brand-kits/consultorio-elegancia")
        assert r_det.status_code == 200
        assert r_det.json()["colors"]["accent"] == "#E6D2A8"
        assert r_det.json()["colors"]["accent_secondary"] == "#B8863B"

        assert client.get("/v1/library/brand-kits/nao-existe").status_code == 404

        r_sfx = client.get("/v1/library/sfx")
        assert r_sfx.status_code == 200
        sfx_data = r_sfx.json()
        assert sfx_data["types_count"] >= 20
        assert any(t["type"] == "whoosh" for t in sfx_data["sfx_types"])


def test_rea_analyze_accepts_project_id_and_rel_path(tmp_path: Path, monkeypatch: Any) -> None:
    cfg = _make_settings(tmp_path)
    app = create_app(cfg)
    ref = cfg.projects_dir / "p_rea" / "inbox" / "references" / "ref.mp4"
    ref.parent.mkdir(parents=True, exist_ok=True)
    ref.write_bytes(b"fake video")

    captured: dict[str, Any] = {}

    async def _fake_rea(_cfg: Settings, _lock: Any, *, server_path: Path, **kwargs: Any) -> dict[str, Any]:
        captured["server_path"] = server_path
        return {"ok": True, "server_path": str(server_path)}

    monkeypatch.setattr(clients, "analyze_reference_via_rea", _fake_rea)

    with TestClient(app) as client:
        r = client.post("/v1/rea/analyze", json={"project_id": "p_rea", "rel_path": "inbox/references/ref.mp4"})
        assert r.status_code == 200
        assert captured["server_path"] == ref.resolve()


def test_mcp_gateway_exposes_19_tools_and_cors_middleware(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path, cors_origins="http://localhost:5173")
    app = create_app(cfg)

    with TestClient(app) as client:
        # CORS preflight / header
        r_opt = client.options(
            "/v1/library/brand-kits",
            headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "GET"},
        )
        assert r_opt.status_code == 200
        assert r_opt.headers["access-control-allow-origin"] == "http://localhost:5173"

        headers = {"Accept": "application/json, text/event-stream"}
        r_init = client.post(
            "/mcp/",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "pytest", "version": "1.0"},
                },
            },
        )
        assert r_init.status_code == 200

        r_tools = client.post(
            "/mcp/",
            headers=headers,
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        )
        assert r_tools.status_code == 200
        names = {t["name"] for t in r_tools.json()["result"]["tools"]}
        assert len(names) >= 19
        assert {"m8_project_files", "m8_project_words", "m8_brand_kits_list", "m8_sfx_types_list", "m8_ingest_url"}.issubset(names)
