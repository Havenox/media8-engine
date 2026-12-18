"""Testes unitários, REST e MCP da Asset Library central (Plano 025.A)."""

from __future__ import annotations

import asyncio
import io
import json
import shutil
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from media8_engine import asset_library, storage_manager
from media8_engine.api import create_app
from media8_engine.config import Settings
from media8_engine.gpu_lock import GpuLockManager
from media8_engine.mcp_gateway import create_mcp_server


def _cfg(tmp_path: Path, **overrides) -> Settings:
    return Settings(
        m8_studio_data=tmp_path / "studio",
        jobs_dir=tmp_path / "jobs",
        state_dir=tmp_path / "state",
        storage_backend="local-ssd",
        api_key="test-key",
        admin_api_key="admin-key",
        vendor_helpers_dir=Path("/app/vendor_helpers"),
        **overrides,
    )


def _zip_bytes(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel, content in files.items():
            zf.writestr(rel, content)
    return buf.getvalue()


def test_asset_library_archive_publish_idempotency_conflict_and_security(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><circle id="head" cx="5" cy="5" r="4"/></svg>'
    rig = json.dumps({"wand": {"length_px": 240, "fixed_length": True}}).encode("utf-8")
    archive = _zip_bytes(
        {
            "character.svg": svg,
            "rig.json": rig,
            "preview.png": b"\x89PNG\r\n\x1a\n",
        }
    )
    meta = {
        "id": "ciclope-hero",
        "version": "1.0.0",
        "type": "character_25d",
        "name": "Ciclope Hero",
        "tags": ["popcine", "ciclope"],
        "entrypoint": "character.svg",
        "preview": "preview.png",
        "capabilities": ["lip_sync", "pointing"],
    }

    pub1 = asset_library.publish_from_archive(cfg, meta, archive)
    assert pub1["already_published"] is False
    assert pub1["ref"] == "ciclope-hero@1.0.0"

    # Mesmos bytes = idempotente
    pub2 = asset_library.publish_from_archive(cfg, meta, archive)
    assert pub2["already_published"] is True
    assert pub2["snapshot_sha256"] == pub1["snapshot_sha256"]

    # Mesmo id@versão com conteúdo alterado = colisão 409 (FileExistsError)
    changed_archive = _zip_bytes({"character.svg": svg + b" ", "rig.json": rig})
    with pytest.raises(FileExistsError, match="Colisão"):
        asset_library.publish_from_archive(cfg, {**meta, "preview": None}, changed_archive)

    # Bloqueio de código executável (.js, .html) e SVG com <script>
    bad_js = _zip_bytes({"evil.js": b"console.log(1)"})
    with pytest.raises(ValueError, match="Skill Registry"):
        asset_library.publish_from_archive(
            cfg,
            {"id": "bad-js", "version": "1.0.0", "type": "image", "name": "Bad"},
            bad_js,
        )

    bad_svg = _zip_bytes(
        {"character.svg": b'<svg><script>alert(1)</script></svg>'}
    )
    with pytest.raises(ValueError, match="script"):
        asset_library.publish_from_archive(
            cfg,
            {"id": "bad-svg", "version": "1.0.0", "type": "character_25d", "name": "Bad SVG"},
            bad_svg,
        )


def test_asset_library_promote_from_project_survives_cold_and_delete(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    proj = cfg.projects_dir / "popcine-origem"
    (proj / "hf" / "assets").mkdir(parents=True, exist_ok=True)
    svg_bytes = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><g id="head"><circle cx="10" cy="10" r="5"/></g></svg>'
    (proj / "hf" / "assets" / "ciclope.svg").write_bytes(svg_bytes)
    (proj / "hf" / "assets" / "rig.json").write_text('{"wand":{"length_px":240}}', encoding="utf-8")

    res = asset_library.promote_from_project(
        cfg,
        "popcine-origem",
        {
            "id": "ciclope-prof",
            "version": "1.0.0",
            "type": "character_25d",
            "name": "Ciclope Professor",
            "tags": ["popcine"],
            "entrypoint": "character.svg",
        },
        [
            {"source_rel": "hf/assets/ciclope.svg", "target_rel": "character.svg"},
            {"source_rel": "hf/assets/rig.json", "target_rel": "rig.json"},
        ],
    )
    assert res["origin"]["mode"] == "promote"
    assert res["origin"]["project_id"] == "popcine-origem"

    # Arquiva e remove o projeto original — asset na biblioteca permanece intacto
    storage_manager.transition_tier(cfg, "popcine-origem", "COLD")
    shutil.rmtree(cfg.projects_dir / "popcine-origem", ignore_errors=True)

    hf_new = cfg.projects_dir / "novo-projeto" / "hf"
    hf_new.mkdir(parents=True, exist_ok=True)
    mat = asset_library.materialize_asset(cfg, hf_new, "library:ciclope-prof@1.0.0")
    assert mat["entrypoint_rel"] == "assets/library/ciclope-prof/1.0.0/character.svg"
    assert (hf_new / mat["entrypoint_rel"]).read_bytes() == svg_bytes


def test_asset_library_rest_mcp_and_kill_switch(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    proj = cfg.projects_dir / "proj-rest"
    (proj / "hf" / "assets").mkdir(parents=True, exist_ok=True)
    (proj / "hf" / "assets" / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n")

    app = create_app(cfg)
    hdr = {"X-API-Key": "test-key"}
    with TestClient(app) as client:
        r_pub = client.post(
            "/v1/library/assets/publish",
            headers=hdr,
            json={
                "mode": "promote",
                "from_project": "proj-rest",
                "metadata": {
                    "id": "popcine-logo",
                    "version": "1.0.0",
                    "type": "logo",
                    "name": "Pop Cine Logo",
                    "tags": ["popcine", "marca"],
                    "entrypoint": "logo.png",
                    "preview": "logo.png",
                },
                "files_map": [
                    {"source_rel": "hf/assets/logo.png", "target_rel": "logo.png"}
                ],
            },
        )
        assert r_pub.status_code == 200
        assert r_pub.json()["ref"] == "popcine-logo@1.0.0"

        r_list = client.get("/v1/library/assets?type=logo&tag=popcine", headers=hdr)
        assert r_list.status_code == 200
        assert r_list.json()["count"] == 1

        r_get = client.get("/v1/library/assets/popcine-logo/1.0.0", headers=hdr)
        assert r_get.status_code == 200
        assert r_get.json()["entrypoint"] == "logo.png"

        r_file = client.get("/v1/library/assets/popcine-logo/1.0.0/files/logo.png", headers=hdr)
        assert r_file.status_code == 200
        assert r_file.content == b"\x89PNG\r\n\x1a\n"

        # Upload multipart .zip + erro 422 JSON malformado + colisão 409
        zip_ok = _zip_bytes({"icon.png": b"\x89PNG\r\n\x1a\n"})
        zip_meta = json.dumps(
            {
                "id": "zip-icon",
                "version": "1.0.0",
                "type": "image",
                "name": "Zip Icon",
                "entrypoint": "icon.png",
            }
        )
        r_zip = client.post(
            "/v1/library/assets/publish",
            headers=hdr,
            data={"manifest_json": zip_meta},
            files={"archive": ("icon.zip", zip_ok, "application/zip")},
        )
        assert r_zip.status_code == 200
        assert r_zip.json()["ref"] == "zip-icon@1.0.0"

        r_bad_json = client.post(
            "/v1/library/assets/publish",
            headers=hdr,
            data={"manifest_json": "{not-valid-json"},
            files={"archive": ("icon.zip", zip_ok, "application/zip")},
        )
        assert r_bad_json.status_code == 422

        zip_diff = _zip_bytes({"icon.png": b"\x89PNG\r\n\x1a\nDIFF"})
        r_conflict = client.post(
            "/v1/library/assets/publish",
            headers=hdr,
            data={"manifest_json": zip_meta},
            files={"archive": ("icon.zip", zip_diff, "application/zip")},
        )
        assert r_conflict.status_code == 409

    # MCP tools
    mcp = create_mcp_server(cfg, GpuLockManager(cfg.state_dir))
    names = {t.name for t in asyncio.run(mcp.list_tools())}
    assert {"m8_library_assets_list", "m8_library_asset_get", "m8_library_asset_publish"} <= names

    # Kill-switch LIBRARY_ASSETS_ENABLED=false
    cfg_off = _cfg(tmp_path, library_assets_enabled=False)
    with TestClient(create_app(cfg_off)) as client_off:
        r_off = client_off.get("/v1/library/assets", headers=hdr)
        assert r_off.status_code == 503
        assert r_off.json()["detail"]["code"] == "library_assets_disabled"
