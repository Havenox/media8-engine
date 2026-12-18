"""Testes da skill character-presenter-25d@1.0.0 e dos Cenários A-E do Piloto Pop Cine."""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from pathlib import Path

from media8_engine import (
    asset_library,
    edit_presets,
    overlay_profiles,
    scene_builder,
    skill_registry,
    storage_manager,
)
from media8_engine.config import Settings
from media8_engine.scheduler import ResourceScheduler


def _make_speech_fixture(wav_path: Path) -> None:
    wav_path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=48000:cl=mono:d=0.6",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=320:sample_rate=48000:duration=0.8",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=48000:cl=mono:d=0.6",
            "-filter_complex",
            "[0:a][1:a][2:a]concat=n=3:v=0:a=1[out]",
            "-map",
            "[out]",
            str(wav_path),
        ],
        check=True,
        capture_output=True,
    )


def _seed_skill_dir() -> Path:
    return (
        Path(__file__).resolve().parents[1]
        / "src"
        / "media8_engine"
        / "seed"
        / "skills"
        / "character-presenter-25d"
        / "1.0.0"
    )


def _make_svg_bytes(color: str = "#7da06b") -> bytes:
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 240 280">'
        f'<g id="torso"><rect x="65" y="130" width="110" height="130" rx="28" fill="{color}"/></g>'
        '<g id="head"><circle cx="120" cy="88" r="52" fill="#7da06b"/>'
        '<circle id="pupil" cx="120" cy="76" r="8" fill="#182218"/>'
        '<rect id="eyelid-top" x="102" y="58" width="36" height="18" fill="#7da06b"/>'
        '<ellipse id="mouth" cx="120" cy="112" rx="16" ry="6" fill="#2a1919"/></g>'
        '<g id="arm"><line id="wand" x1="185" y1="165" x2="230" y2="145" stroke="#f5c451" stroke-width="5"/></g>'
        "</svg>"
    ).encode("utf-8")


def _install_presenter_skill(cfg: Settings, scheduler: ResourceScheduler) -> dict:
    async def _fake_render(cfg, resource, *, project_hf_dir, output_mp4, render_profile, **kwargs):
        async with resource.hold("test", "hf-renderer", "validation", render_profile=render_profile):
            assert render_profile == "dom-2d"
            html = (project_hf_dir / "index.html").read_text(encoding="utf-8")
            assert "connect-src 'none'" in html
            output_mp4.write_bytes(b"ok-mp4")

    return asyncio.run(
        skill_registry.install(
            cfg,
            scheduler,
            {"path": str(_seed_skill_dir()), "approve_bridge": True},
            render=_fake_render,
        )
    )


def test_seed_presenter_skill_validates_and_installs_cleanly(tmp_path: Path) -> None:
    cfg = Settings(
        m8_studio_data=tmp_path / "studio",
        state_dir=tmp_path / "state",
        storage_backend="local-ssd",
    )
    doc, digest = skill_registry.validate(_seed_skill_dir())
    assert doc["id"] == "character-presenter-25d"
    assert doc["version"] == "1.0.0"
    assert digest

    res = _install_presenter_skill(cfg, ResourceScheduler(cfg.state_dir))
    assert res["ref"] == "character-presenter-25d@1.0.0"
    assert res["bridge_approved"] is True


def test_pilot_scenarios_a_to_e_popcine_ciclope(tmp_path: Path) -> None:
    cfg = Settings(
        m8_studio_data=tmp_path / "studio",
        jobs_dir=tmp_path / "jobs",
        state_dir=tmp_path / "state",
        storage_backend="local-ssd",
        vendor_helpers_dir=Path("/app/vendor_helpers"),
    )
    edit_presets.initialize(cfg.library_dir)
    _install_presenter_skill(cfg, ResourceScheduler(cfg.state_dir))

    # Brand-Kit e Edit-Preset tradicionais intactos
    edit_presets.publish(
        cfg.library_dir,
        {
            "schema_version": 1,
            "type": "Brand-Kit",
            "id": "popcine",
            "version": "1.1.0",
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
        },
    )

    # Cenário A: promover Ciclope do projeto original + publicar popcine-ciclope@1.0.0
    orig = cfg.projects_dir / "popcine-shrek-brejo-fortaleza-v2"
    (orig / "hf" / "assets").mkdir(parents=True, exist_ok=True)
    (orig / "hf" / "assets" / "ciclope.svg").write_bytes(_make_svg_bytes())
    (orig / "hf" / "assets" / "rig.json").write_text(
        json.dumps({"wand": {"length_px": 240, "fixed_length": True, "direction_only": True}}),
        encoding="utf-8",
    )
    (orig / "hf" / "assets" / "preview.png").write_bytes(b"\x89PNG\r\n\x1a\n")

    asset_library.promote_from_project(
        cfg,
        "popcine-shrek-brejo-fortaleza-v2",
        {
            "id": "ciclope-professor",
            "version": "1.0.0",
            "type": "character_25d",
            "name": "Ciclope Professor",
            "tags": ["popcine", "ciclope"],
            "entrypoint": "character.svg",
            "preview": "preview.png",
            "capabilities": ["lip_sync", "pointing", "eye_tracking"],
            "defaults": {"wand_length_px": 240, "wand_fixed_length": True},
        },
        [
            {"source_rel": "hf/assets/ciclope.svg", "target_rel": "character.svg"},
            {"source_rel": "hf/assets/rig.json", "target_rel": "rig.json"},
            {"source_rel": "hf/assets/preview.png", "target_rel": "preview.png"},
        ],
    )
    overlay_profiles.publish_overlay_profile(
        cfg,
        {
            "id": "popcine-ciclope",
            "version": "1.0.0",
            "name": "Pop Cine Ciclope",
            "aliases": ["popcine_ciclope"],
            "defaults": {"brand_kit": "popcine@1.1.0", "voice_profile": "Ciclope"},
            "assets": {"character": "ciclope-professor@1.0.0"},
            "skills": [{"ref": "character-presenter-25d@1.0.0", "inputs": {}}],
            "motion_defaults": [
                {
                    "id": "ciclope-narrador",
                    "module": "character-presenter-25d@1.0.0",
                    "layer": 55,
                    "track": 25,
                    "area": [0.0, 0.45, 0.45, 0.55],
                    "props": {
                        "character_asset": "character",
                        "position": "bottom-left",
                        "wand_length_px": 240,
                        "wand_fixed_length": True,
                        "wand_direction_only": True,
                        "hide_on_final_card": True,
                    },
                }
            ],
        },
    )

    # Cenário B: novo cliente limpo usa apenas alias popcine_ciclope + voz isolada
    novo = cfg.projects_dir / "popcine-titanic"
    _make_speech_fixture(novo / "inbox" / "voz.wav")
    spec_overlay = {
        "duration": 2.0,
        "edit_preset": "media8-preset-v1@1.0.0",
        "overlay_profiles": ["popcine_ciclope"],
        "narration_source": "inbox/voz.wav",
        "scenes": [],
        "end_card": {"enabled": True, "seconds": 1.0, "title": "Pop Cine"},
    }
    compiled_b = scene_builder.compile_project_scenes(cfg, "popcine-titanic", spec_overlay)
    assert compiled_b["overlay_profiles"] == ["popcine-ciclope@1.0.0"]
    assert compiled_b["library_assets"] == ["ciclope-professor@1.0.0"]
    html_b = (novo / "hf" / "index.html").read_text(encoding="utf-8")
    assert "createCharacterPresenter25D" in html_b
    assert '"wandLengthPx":240' in html_b
    assert (novo / "hf" / "assets" / "gerado" / "voice-envelope.json").is_file()
    assert (novo / "hf" / "assets" / "library" / "ciclope-professor" / "1.0.0" / "character.svg").is_file()
    assert (novo / "hf" / "assets" / "skills" / "character-presenter-25d" / "1.0.0" / "presenter-25d.js").is_file()

    # Cenário C: pedido tradicional popcine sem overlay continua 100% intacto
    compiled_c = scene_builder.compile_project_scenes(
        cfg,
        "popcine-tradicional",
        {"duration": 2.0, "brand_kit": "popcine@1.1.0", "edit_preset": "media8-preset-v1@1.0.0", "scenes": []},
    )
    assert "overlay_profiles" not in compiled_c
    assert "createCharacterPresenter25D" not in (cfg.projects_dir / "popcine-tradicional" / "hf" / "index.html").read_text(encoding="utf-8")

    # Cenário D: arquivar/remover projeto original em COLD não afeta novos projetos
    storage_manager.transition_tier(cfg, "popcine-shrek-brejo-fortaleza-v2", "COLD")
    shutil.rmtree(orig, ignore_errors=True)
    _make_speech_fixture(cfg.projects_dir / "popcine-apos-cold" / "inbox" / "voz.wav")
    compiled_d = scene_builder.compile_project_scenes(
        cfg,
        "popcine-apos-cold",
        {**spec_overlay, "end_card": {"enabled": False}},
    )
    assert compiled_d["library_assets"] == ["ciclope-professor@1.0.0"]

    # Cenário E: publicar versão 1.1.0 não quebra nem altera projeto antigo travado em 1.0.0
    src_v11 = cfg.projects_dir / "src-v11"
    (src_v11 / "hf" / "assets").mkdir(parents=True, exist_ok=True)
    (src_v11 / "hf" / "assets" / "ciclope.svg").write_bytes(_make_svg_bytes("#5090aa"))
    asset_library.promote_from_project(
        cfg,
        "src-v11",
        {
            "id": "ciclope-professor",
            "version": "1.1.0",
            "type": "character_25d",
            "name": "Ciclope Professor v1.1",
            "entrypoint": "character.svg",
        },
        [{"source_rel": "hf/assets/ciclope.svg", "target_rel": "character.svg"}],
    )
    recompiled_b = scene_builder.compile_project_scenes(
        cfg,
        "popcine-titanic",
        {k: v for k, v in spec_overlay.items() if k != "overlay_profiles"},
    )
    assert recompiled_b["library_assets"] == ["ciclope-professor@1.0.0"]
    assert asset_library.read_library_lock(novo / "recipe")["library_assets"]["ciclope-professor@1.0.0"]["snapshot_sha256"]


def test_svg_transform_rig_mode_compiles_with_short_fixed_wand(tmp_path: Path) -> None:
    cfg = Settings(
        m8_studio_data=tmp_path / "studio",
        jobs_dir=tmp_path / "jobs",
        state_dir=tmp_path / "state",
        storage_backend="local-ssd",
        vendor_helpers_dir=Path("/app/vendor_helpers"),
    )
    edit_presets.initialize(cfg.library_dir)
    doc, digest = skill_registry.validate(_seed_skill_dir())
    assert doc["id"] == "character-presenter-25d"
    assert digest
    _install_presenter_skill(cfg, ResourceScheduler(cfg.state_dir))

    proj = cfg.projects_dir / "svg-transform-smoke"
    (proj / "hf" / "assets").mkdir(parents=True, exist_ok=True)
    _make_speech_fixture(proj / "inbox" / "voz.wav")
    svg = (
        '<svg id="mentor" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1080 1920">'
        '<g id="professor" transform="translate(0 1360)">'
        '<g id="arm"><g id="pointer"><path d="M333 254L437 -207"/></g></g>'
        '<g id="body"/><g id="head"><g id="eye"><g id="pupil"/></g><g id="mouth"/></g>'
        "</g></svg>"
    )
    rig = {
        "mode": "svg_transform",
        "viewport": [1080, 1920],
        "base_y": 1360,
        "origin_norm": [0.328, 0.802],
        "selectors": {"root": "#professor", "wand": "#pointer"},
        "wand": {"pivot": [354, 180], "length_px": 240, "base_length_px": 396, "fixed_length": True, "direction_only": True},
    }
    (proj / "hf" / "assets" / "ciclope.svg").write_text(svg, encoding="utf-8")
    (proj / "hf" / "assets" / "rig.json").write_text(json.dumps(rig), encoding="utf-8")

    spec = {
        "duration": 2.0,
        "edit_preset": "media8-preset-v1@1.0.0",
        "narration_source": "inbox/voz.wav",
        "assets": {
            "character": "assets/ciclope.svg",
            "character_rig": "assets/rig.json",
        },
        "scenes": [],
        "motion_instances": [
            {
                "id": "presenter",
                "module": "character-presenter-25d@1.0.0",
                "scene": "main",
                "track": 25,
                "layer": 55,
                "at": 0.0,
                "duration": 2.0,
                "area": [0.0, 0.0, 1.0, 1.0],
                "props": {
                    "character_asset": "character",
                    "rig_asset": "character_rig",
                    "envelope_asset": "assets/gerado/voice-envelope.json",
                    "wand_length_px": 240,
                    "wand_fixed_length": True,
                    "wand_direction_only": True,
                    "events": [{"start": 0.2, "end": 1.6, "action": "point", "target_xy": [0.7, 0.35]}],
                },
            }
        ],
    }
    compiled = scene_builder.compile_project_scenes(cfg, "svg-transform-smoke", spec)
    assert any(m["module"] == "character-presenter-25d@1.0.0" for m in compiled["motion_instances"])
    resolved_cfg = json.loads((proj / "recipe" / "resolved-config.json").read_text(encoding="utf-8"))
    assert any(s["ref"] == "character-presenter-25d@1.0.0" for s in resolved_cfg["skills_used"])
    html = (proj / "hf" / "index.html").read_text(encoding="utf-8")
    assert '"mode":"svg_transform"' in html
    assert '"wandFixedLength":true' in html
    assert "const clock={t:0};timeline.to(clock," in html
