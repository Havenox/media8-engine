"""Testes de Overlay Profiles combináveis, aliases e precedência (Plano 025.B)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from media8_engine import asset_library, edit_presets, overlay_profiles, scene_builder, skill_registry
from media8_engine.api import create_app
from media8_engine.config import Settings
from media8_engine.gpu_lock import GpuLockManager
from media8_engine.mcp_gateway import create_mcp_server
from media8_engine.scheduler import ResourceScheduler


def _install_presenter_skill(cfg: Settings, scheduler: ResourceScheduler) -> None:
    seed = Path(__file__).resolve().parents[1] / "src" / "media8_engine" / "seed" / "skills" / "character-presenter-25d" / "1.0.0"

    async def _fake_render(cfg, resource, *, project_hf_dir, output_mp4, render_profile, **kwargs):
        async with resource.hold("test", "hf-renderer", "validation", render_profile=render_profile):
            output_mp4.write_bytes(b"ok-mp4")

    asyncio.run(skill_registry.install(cfg, scheduler, {"path": str(seed), "approve_bridge": True}, render=_fake_render))


def _make_svg_bytes() -> bytes:
    return (
        b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 240 280">'
        b'<g id="torso"><rect x="65" y="130" width="110" height="130" rx="28" fill="#7da06b"/></g>'
        b'<g id="head"><circle cx="120" cy="88" r="52" fill="#7da06b"/>'
        b'<circle id="pupil" cx="120" cy="76" r="8" fill="#182218"/>'
        b'<rect id="eyelid-top" x="102" y="58" width="36" height="18" fill="#7da06b"/>'
        b'<ellipse id="mouth" cx="120" cy="112" rx="16" ry="6" fill="#2a1919"/></g>'
        b'<g id="arm"><line id="wand" x1="185" y1="165" x2="230" y2="145" stroke="#f5c451" stroke-width="5"/></g>'
        b"</svg>"
    )


def _cfg(tmp_path: Path, **overrides) -> Settings:
    cfg = Settings(
        m8_studio_data=tmp_path / "studio",
        jobs_dir=tmp_path / "jobs",
        state_dir=tmp_path / "state",
        storage_backend="local-ssd",
        api_key="test-key",
        admin_api_key="admin-key",
        vendor_helpers_dir=Path("/app/vendor_helpers"),
        **overrides,
    )
    edit_presets.initialize(cfg.library_dir)
    return cfg


def _seed_dependencies(cfg: Settings) -> None:
    _install_presenter_skill(cfg, ResourceScheduler(cfg.state_dir))
    for kit_id, accent in (("popcine", "#F5C451"), ("outra-marca", "#00AAFF")):
        edit_presets.publish(
            cfg.library_dir,
            {
                "schema_version": 1,
                "type": "Brand-Kit",
                "id": kit_id,
                "version": "1.1.0" if kit_id == "popcine" else "1.0.0",
                "identity_tokens": {
                    "font": "Montserrat",
                    "fallback_font": "OpenSauceOne",
                    "paper": "#101010",
                    "ink": "#202020",
                    "accent": accent,
                    "caption": "#FFFFFF",
                    "logo": "",
                    "watermark": "",
                    "tone": "didatico",
                },
                "editorial_defaults": {},
            },
        )
    proj = cfg.projects_dir / "seed-src"
    (proj / "hf" / "assets").mkdir(parents=True, exist_ok=True)
    (proj / "hf" / "assets" / "c.svg").write_bytes(_make_svg_bytes())
    asset_library.promote_from_project(
        cfg,
        "seed-src",
        {
            "id": "ciclope-professor",
            "version": "1.0.0",
            "type": "character_25d",
            "name": "Ciclope Professor",
            "entrypoint": "character.svg",
        },
        [{"source_rel": "hf/assets/c.svg", "target_rel": "character.svg"}],
    )


def test_overlay_publish_alias_collision_precedence_and_errors(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    _seed_dependencies(cfg)

    profile = {
        "id": "popcine-ciclope",
        "version": "1.0.0",
        "name": "Pop Cine Ciclope",
        "aliases": ["popcine_ciclope", "Professor Ciclope"],
        "tags": ["popcine", "narrador"],
        "defaults": {"brand_kit": "popcine@1.1.0", "voice_profile": "Ciclope"},
        "assets": {"character": "ciclope-professor@1.0.0"},
        "skills": [{"ref": "character-presenter-25d@1.0.0", "inputs": {}}],
        "motion_defaults": [
            {
                "id": "presenter",
                "module": "character-presenter-25d@1.0.0",
                "props": {"character_asset": "character"},
            }
        ],
    }
    pub = overlay_profiles.publish_overlay_profile(cfg, profile)
    assert pub["already_published"] is False
    assert "popcine-ciclope" in pub["aliases"]

    # Idempotente
    assert overlay_profiles.publish_overlay_profile(cfg, profile)["already_published"] is True

    # Colisão de versão imutável
    with pytest.raises(FileExistsError, match="Colisão de versão"):
        overlay_profiles.publish_overlay_profile(cfg, {**profile, "name": "Outro Nome"})

    # Colisão de alias entre IDs diferentes
    with pytest.raises(FileExistsError, match="Colisão de alias"):
        overlay_profiles.publish_overlay_profile(
            cfg,
            {
                **profile,
                "id": "outro-overlay",
                "aliases": ["popcine_ciclope"],
            },
        )

    # Dependências ausentes
    with pytest.raises(ValueError, match="Asset ausente"):
        overlay_profiles.publish_overlay_profile(
            cfg,
            {
                **profile,
                "id": "missing-asset",
                "aliases": [],
                "assets": {"character": "nao-existe@1.0.0"},
            },
        )
    with pytest.raises(ValueError, match="Skill ausente"):
        overlay_profiles.publish_overlay_profile(
            cfg,
            {
                **profile,
                "id": "missing-skill",
                "aliases": [],
                "skills": [{"ref": "nao-existe@1.0.0", "inputs": {}}],
            },
        )

    # Resolução por alias e respeito ao override explícito (voz Ether2050 / brand_kit outra-marca)
    resolved_default = overlay_profiles.resolve_overlay_profiles(cfg, ["popcine_ciclope"])
    assert resolved_default["resolved_refs"] == ["popcine-ciclope@1.0.0"]
    assert resolved_default["matched_aliases"] == {"popcine_ciclope": "popcine-ciclope@1.0.0"}
    assert resolved_default["effective_defaults"] == {
        "brand_kit": "popcine@1.1.0",
        "voice_profile": "Ciclope",
    }

    resolved_override = overlay_profiles.resolve_overlay_profiles(
        cfg,
        ["professor ciclope"],
        explicit_brand_kit="outra-marca@1.0.0",
        explicit_voice="Ether2050",
    )
    assert resolved_override["effective_defaults"] == {
        "brand_kit": "outra-marca@1.0.0",
        "voice_profile": "Ether2050",
    }


def test_overlay_profiles_rest_mcp_and_kill_switch(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    _seed_dependencies(cfg)
    hdr = {"X-API-Key": "test-key"}

    with TestClient(create_app(cfg)) as client:
        r_pub = client.post(
            "/v1/library/overlay-profiles",
            headers=hdr,
            json={
                "id": "popcine-ciclope",
                "version": "1.0.0",
                "name": "Pop Cine Ciclope",
                "aliases": ["popcine_ciclope"],
                "defaults": {"brand_kit": "popcine@1.1.0", "voice_profile": "Ciclope"},
                "assets": {"character": "ciclope-professor@1.0.0"},
                "skills": [{"ref": "character-presenter-25d@1.0.0", "inputs": {}}],
            },
        )
        assert r_pub.status_code == 200

        r_list = client.get("/v1/library/overlay-profiles?alias=popcine_ciclope", headers=hdr)
        assert r_list.status_code == 200
        assert r_list.json()["count"] == 1

        r_get = client.get("/v1/library/overlay-profiles/popcine_ciclope", headers=hdr)
        assert r_get.status_code == 200
        assert r_get.json()["ref"] == "popcine-ciclope@1.0.0"

        r_res = client.post(
            "/v1/library/overlay-profiles/resolve",
            headers=hdr,
            json={"overlay_profiles": ["popcine_ciclope"], "voice_profile": "Ether2050"},
        )
        assert r_res.status_code == 200
        assert r_res.json()["effective_defaults"]["voice_profile"] == "Ether2050"

    mcp = create_mcp_server(cfg, GpuLockManager(cfg.state_dir))
    names = {t.name for t in asyncio.run(mcp.list_tools())}
    assert {"m8_overlay_profiles_list", "m8_overlay_profile_get", "m8_overlay_profile_publish"} <= names

    cfg_off = _cfg(tmp_path, overlay_profiles_enabled=False)
    with TestClient(create_app(cfg_off)) as client_off:
        r_off = client_off.get("/v1/library/overlay-profiles", headers=hdr)
        assert r_off.status_code == 503
        assert r_off.json()["detail"]["code"] == "overlay_profiles_disabled"

    # Compilação tradicional continua intacta com overlay desligado
    res = scene_builder.compile_project_scenes(cfg_off, "trad", {"duration": 2.0, "scenes": []})
    assert res["gsap_local"] is True
