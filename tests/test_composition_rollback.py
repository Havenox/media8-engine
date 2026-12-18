"""Testes do Drill de Reversibilidade (Resolved(Closed) intacto + library-lock.json aditivo)."""

from __future__ import annotations

import json
from pathlib import Path

from media8_engine import asset_library, edit_presets, overlay_profiles, scene_builder, skill_registry
from media8_engine.config import Settings
from media8_engine.composition import composition_hash
from media8_engine.editorial_schema import Resolved, check
from media8_engine.scheduler import ResourceScheduler


def _install_presenter_skill(cfg: Settings, scheduler: ResourceScheduler) -> None:
    import asyncio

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


def _setup_env(tmp_path: Path, **cfg_overrides) -> Settings:
    cfg = Settings(
        m8_studio_data=tmp_path / "studio",
        jobs_dir=tmp_path / "jobs",
        state_dir=tmp_path / "state",
        storage_backend="local-ssd",
        vendor_helpers_dir=Path("/app/vendor_helpers"),
        **cfg_overrides,
    )
    edit_presets.initialize(cfg.library_dir)
    return cfg


def test_traditional_project_has_no_library_lock_and_same_hash(tmp_path: Path) -> None:
    cfg = _setup_env(tmp_path / "on")
    res = scene_builder.compile_project_scenes(cfg, "tradicional", {"duration": 2.0, "scenes": []})
    proj_on = cfg.projects_dir / "tradicional"
    assert not (proj_on / "recipe" / "library-lock.json").exists()
    assert "library_assets" not in res
    assert "overlay_profiles" not in res

    resolved_on = json.loads((proj_on / "recipe" / "resolved-config.json").read_text(encoding="utf-8"))
    check(Resolved, resolved_on)
    h1 = composition_hash(proj_on)

    # Desligando todas as feature flags da Onda 1, projeto tradicional produz mesma composição bit-a-bit
    cfg_off = _setup_env(
        tmp_path / "off",
        library_assets_enabled=False,
        overlay_profiles_enabled=False,
        voice_envelope_enabled=False,
    )
    scene_builder.compile_project_scenes(cfg_off, "tradicional", {"duration": 2.0, "scenes": []})
    proj_off = cfg_off.projects_dir / "tradicional"
    assert not (proj_off / "recipe" / "library-lock.json").exists()
    assert composition_hash(proj_off) == h1
    assert (proj_off / "hf" / "index.html").read_bytes() == (proj_on / "hf" / "index.html").read_bytes()


def test_wave1_project_keeps_resolved_config_1112_compatible(tmp_path: Path) -> None:
    cfg = _setup_env(tmp_path)
    _install_presenter_skill(cfg, ResourceScheduler(cfg.state_dir))

    # Publica Brand-Kit simples + Asset + Overlay Profile
    kit_doc = {
        "schema_version": 1,
        "type": "Brand-Kit",
        "id": "popcine-test",
        "version": "1.0.0",
        "identity_tokens": {
            "font": "Montserrat",
            "fallback_font": "OpenSauceOne",
            "paper": "#101010",
            "ink": "#202020",
            "accent": "#F5C451",
            "caption": "#FFFFFF",
            "logo": "",
            "watermark": "",
            "tone": "didatico",
        },
        "editorial_defaults": {},
    }
    edit_presets.publish(cfg.library_dir, kit_doc)

    src_proj = cfg.projects_dir / "origem"
    (src_proj / "hf" / "assets").mkdir(parents=True, exist_ok=True)
    (src_proj / "hf" / "assets" / "char.svg").write_bytes(_make_svg_bytes())
    asset_library.promote_from_project(
        cfg,
        "origem",
        {
            "id": "ciclope-lock-test",
            "version": "1.0.0",
            "type": "character_25d",
            "name": "Ciclope",
            "entrypoint": "character.svg",
        },
        [{"source_rel": "hf/assets/char.svg", "target_rel": "character.svg"}],
    )
    overlay_profiles.publish_overlay_profile(
        cfg,
        {
            "id": "popcine-ciclope-lock",
            "version": "1.0.0",
            "name": "PopCine Ciclope",
            "aliases": ["popcine_ciclope_lock"],
            "defaults": {"brand_kit": "popcine-test@1.0.0", "voice_profile": "Ciclope"},
            "assets": {"character": "ciclope-lock-test@1.0.0"},
            "skills": [{"ref": "character-presenter-25d@1.0.0", "inputs": {}}],
            "motion_defaults": [
                {
                    "id": "ciclope",
                    "module": "character-presenter-25d@1.0.0",
                    "props": {"character_asset": "character"},
                }
            ],
        },
    )

    spec = {
        "duration": 2.0,
        "edit_preset": "media8-preset-v1@1.0.0",
        "overlay_profiles": ["popcine_ciclope_lock"],
        "scenes": [],
    }
    scene_builder.compile_project_scenes(cfg, "wave1-proj", spec)
    proj = cfg.projects_dir / "wave1-proj"

    # Prova 1: resolved-config.json tem SOMENTE chaves oficiais da 1.11.2 (extra="forbid" passa!)
    resolved_raw = json.loads((proj / "recipe" / "resolved-config.json").read_text(encoding="utf-8"))
    assert set(resolved_raw) <= set(Resolved.model_fields)
    check(Resolved, resolved_raw)
    assert "overlay_profiles" not in resolved_raw
    assert "library_assets" not in resolved_raw

    # Prova 2: o estado novo foi isolado no sidecar library-lock.json
    lock_raw = asset_library.read_library_lock(proj / "recipe")
    assert lock_raw is not None
    assert lock_raw["overlay_profiles"] == ["popcine-ciclope-lock@1.0.0"]
    assert "ciclope-lock-test@1.0.0" in lock_raw["library_assets"]

    # Prova 3: assets materializados permanecem dentro de hf/assets/library/
    assert (proj / "hf" / "assets" / "library" / "ciclope-lock-test" / "1.0.0" / "character.svg").is_file()
