"""Testes unitários e de contrato para scene_builder, camera_captions, scene_templates e wave_cutter."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from media8_engine import camera_captions, scene_builder, wave_cutter
from media8_engine.config import Settings


def _settings(tmp_path: Path) -> Settings:
    lib = tmp_path / "m8" / "library"
    (lib / "brand-kits").mkdir(parents=True, exist_ok=True)
    (lib / "fonts").mkdir(parents=True, exist_ok=True)
    (lib / "icons").mkdir(parents=True, exist_ok=True)
    (lib / "vendor").mkdir(parents=True, exist_ok=True)
    (lib / "brand-kits" / "padrao-ouro-v2.json").write_text(
        json.dumps({"id": "padrao-ouro-v2", "colors": {"accent": "#E6D2A8"}}),
        encoding="utf-8",
    )
    (lib / "brand-kits" / "consultorio-elegancia.json").write_text(
        json.dumps({"id": "consultorio-elegancia", "inherits": "padrao-ouro-v2", "colors": {"accent_secondary": "#B8863B"}}),
        encoding="utf-8",
    )
    return Settings(
        m8_studio_data=tmp_path / "m8",
        jobs_dir=tmp_path / "jobs",
        state_dir=tmp_path / "state",
        vendor_helpers_dir=Path("/app/vendor_helpers"),
    )


def test_brand_kit_three_layer_inheritance_and_overrides(tmp_path: Path) -> None:
    cfg = _settings(tmp_path)
    proj = cfg.projects_dir / "demo"
    (proj / "recipe").mkdir(parents=True, exist_ok=True)
    (proj / "recipe" / "brand-kit.json").write_text(
        json.dumps({"colors": {"warn": "#FF5500"}}),
        encoding="utf-8",
    )
    (proj / "recipe" / "overrides.json").write_text(
        json.dumps({"rules": {"caption_y_default": 1340}}),
        encoding="utf-8",
    )
    kit = scene_builder.resolve_brand_kit(cfg, proj, "consultorio-elegancia")
    assert kit["id"] == "consultorio-elegancia"
    assert kit["colors"]["accent"] == "#E6D2A8"
    assert kit["colors"]["accent_secondary"] == "#B8863B"
    assert kit["colors"]["warn"] == "#FF5500"
    assert kit["rules"]["caption_y_default"] == 1340


def test_validate_spec_blocks_zoom_out_fast_zoom_and_split_zoom(tmp_path: Path) -> None:
    cfg = _settings(tmp_path)
    rules = scene_builder.DEFAULTS_PADRAO_OURO_V2["rules"]
    bad_spec = {
        "duration": 20.0,
        "zooms": [
            {"t": 2.0, "volta": True, "duration": 0.30},
            {"t": 4.0, "duration": 0.58},
            {"t": 9.5, "duration": 0.58},
        ],
        "scenes": [
            {"id": "s1", "type": "split_3_layer", "start": 8.0, "end": 16.0, "split_duration_s": 6.0},
        ],
    }
    errors = scene_builder.validate_spec(bad_spec, rules)
    assert any("volta=true" in e for e in errors)
    assert any("duração < 0,45s" in e for e in errors)
    assert any("menos de 4.5s" in e for e in errors)
    assert any("proibido durante janela de split" in e for e in errors)


def test_validate_spec_blocks_short_split_narrator_absence_and_bad_hold_end(tmp_path: Path) -> None:
    rules = scene_builder.DEFAULTS_PADRAO_OURO_V2["rules"]
    bad_spec = {
        "hold_end_s": 9.0,
        "scenes": [
            {"id": "sp_short", "type": "split_3_layer", "start": 0.0, "end": 3.5},
            {"id": "tc_long", "type": "topic_card", "start": 4.0, "end": 10.0},
            {"id": "cin_long", "type": "cinema_25d", "start": 10.0, "end": 16.0},
        ],
    }
    errors = scene_builder.validate_spec(bad_spec, rules)
    assert any("sp_short" in e for e in errors)
    assert any("tc_long" in e for e in errors)
    assert any("cin_long" in e for e in errors)
    assert any("hold_end_s" in e for e in errors)


def test_word_normalization_whisperx_wave_and_corrections(tmp_path: Path) -> None:
    cfg = _settings(tmp_path)
    proj = cfg.projects_dir / "words_demo"
    (proj / "recipe").mkdir(parents=True, exist_ok=True)
    # Formato whisperx (:8770) usa chave "word"
    (proj / "recipe" / "whisperx.json").write_text(
        json.dumps(
            {
                "words": [
                    {"word": "a", "start": 0.0, "end": 0.1},
                    {"word": "forma,", "start": 0.12, "end": 0.45},
                    {"word": "construiu", "start": 0.5, "end": 0.9},
                ]
            }
        ),
        encoding="utf-8",
    )
    words, source = camera_captions.load_project_words(
        proj,
        {"corrections": {"a forma": "a\u00a0Forma", "construiu": "construir"}},
    )
    assert source == "whisper"
    assert [w["text"] for w in words] == ["a\u00a0Forma,", "construir"]

    # Quando palavras_onda.json existe, ele tem prioridade ("onda")
    (proj / "recipe" / "palavras_onda.json").write_text(
        json.dumps({"palavras": [{"text": "Sendo", "start": 0.03, "end": 0.28}]}),
        encoding="utf-8",
    )
    words_wave, source_wave = camera_captions.load_project_words(proj, {})
    assert source_wave == "onda"
    assert words_wave[0]["start"] == 0.03


def test_caption_grouping_dp_single_line_no_orphan_and_face_avoidance() -> None:
    rules = scene_builder.DEFAULTS_PADRAO_OURO_V2["rules"]
    words = [
        {"text": "Eu", "start": 0.1, "end": 0.25},
        {"text": "gravei", "start": 0.26, "end": 0.60},
        {"text": "esse", "start": 0.62, "end": 0.85},
        {"text": "vídeo", "start": 0.86, "end": 1.20},
        {"text": "uma", "start": 1.22, "end": 1.40},
        {"text": "vez", "start": 1.41, "end": 1.65},
        {"text": "só.", "start": 1.66, "end": 2.00},
    ]
    # Rosto cobrindo exatamente y=1280 deve deslocar legenda para y=1400 ou y=1140
    face_segs = [{"start": 0.0, "end": 5.0, "face": {"x0": 0.35, "y0": 0.62, "x1": 0.65, "y1": 0.72}}]
    cues = camera_captions.group_captions(words, rules, duration=3.0, face_segments=face_segs)
    assert len(cues) >= 2
    assert all(len(c["texto"]) <= 22 for c in cues)
    assert all(c["y"] != 1280 for c in cues)
    assert all(240 <= c["y"] <= 1460 for c in cues)


def test_camera_timeline_place_over_face_layout_and_cut_resets() -> None:
    rules = scene_builder.DEFAULTS_PADRAO_OURO_V2["rules"]
    face_segs = [{"start": 0.0, "end": 15.0, "face": {"x0": 0.50, "y0": 0.24, "x1": 0.76, "y1": 0.48}}]
    tf = camera_captions.place_camera(face_segs, 7.7, 1.15, width=1080, height=1920)
    assert tf["scale"] == 1.15
    assert -162.0 <= tf["x"] <= 0.0
    assert -288.0 <= tf["y"] <= 0.0

    spec = {
        "zooms": [{"t": 7.7, "scale": 1.15, "duration": 0.58}],
        "scenes": [{"id": "s_sp", "type": "split_3_layer", "start": 0.0, "end": 6.0, "split_duration_s": 5.5}],
    }
    lines = camera_captions.build_camera_events(
        spec, rules, duration=12.0, cut_points=[6.2], face_segments=face_segs
    )
    joined = "\n".join(lines)
    assert 'tl.set(".camera"' in joined
    assert 'tl.fromTo(".camera"' in joined
    assert '"scale":1.15' in joined


def test_compile_generates_gsap_timeline_for_captions_and_window_cenas(tmp_path: Path) -> None:
    cfg = _settings(tmp_path)
    proj = cfg.projects_dir / "c6_sim"
    (proj / "recipe").mkdir(parents=True, exist_ok=True)
    (proj / "recipe" / "palavras_onda.json").write_text(
        json.dumps(
            {
                "palavras": [
                    {"text": "Reconhecer", "start": 0.1, "end": 0.6},
                    {"text": "que", "start": 0.65, "end": 0.8},
                    {"text": "mudou", "start": 0.82, "end": 1.3},
                    {"text": "agora.", "start": 6.2, "end": 6.8},
                ]
            }
        ),
        encoding="utf-8",
    )
    (proj / "recipe" / "face_layout.json").write_text(
        json.dumps({"width": 1080, "height": 1920, "segments": [{"start": 0.0, "end": 15.0, "face": {"x0": 0.48, "y0": 0.24, "x1": 0.76, "y1": 0.48}}]}),
        encoding="utf-8",
    )
    spec = {
        "title": "Teste GSAP Corte 6",
        "brand_kit": "consultorio-elegancia",
        "duration": 10.0,
        "zooms": [{"t": 7.0, "scale": 1.15, "duration": 0.58}],
        "scenes": [
            {
                "id": "s01",
                "type": "hook_25d",
                "start": 0.0,
                "end": 5.5,
                "hide_captions": True,
                "headline": "EVOLUÇÃO",
            }
        ],
    }
    res = scene_builder.compile_project_scenes(cfg, "c6_sim", spec)
    assert res["timing_source"] == "onda"
    assert res["captions_count"] >= 1
    html = (proj / "hf" / "index.html").read_text(encoding="utf-8")
    assert "window.__cenas" in html
    assert 'window.__timelines["main"] = tl;' in html
    assert 'tl.fromTo("#cap0"' in html
    assert 'tl.set("#cap0",{"opacity":0}' in html
    assert 'tl.fromTo(".camera"' in html
    # Palavra dentro da cena hide_captions=true foi omitida da legenda
    assert "Reconhecer" not in html.split("window.__timelines")[0].split("#pecas")[1]


def test_compile_preserves_locked_scenes_when_force_unlocked_only(tmp_path: Path) -> None:
    cfg = _settings(tmp_path)
    proj = cfg.projects_dir / "lock_demo"
    cenas = proj / "hf" / "compositions" / "cenas"
    cenas.mkdir(parents=True, exist_ok=True)
    sentinel = "<template id='s01-template'><div>STUDIO_LOCK_SENTINEL</div></template>"
    (cenas / "s01.html").write_text(sentinel, encoding="utf-8")

    spec = {
        "duration": 12.0,
        "scenes": [
            {"id": "s01", "type": "live_blocks", "start": 0.0, "end": 6.0, "locked": True, "blocks": [{"small": "A", "main": "B"}]},
            {"id": "s02", "type": "inline_tag", "start": 6.0, "end": 12.0, "label": "Método", "icon": "zap"},
        ],
    }
    res = scene_builder.compile_project_scenes(cfg, "lock_demo", spec, force_unlocked_only=True)
    assert res["locked_scenes_preserved"] == ["s01"]
    assert res["compiled_scenes"] == ["s02"]
    assert (cenas / "s01.html").read_text(encoding="utf-8") == sentinel


def test_compile_all_corte_1_6_scene_types(tmp_path: Path) -> None:
    cfg = _settings(tmp_path)
    spec = {
        "duration": 42.0,
        "scenes": [
            {
                "id": "s01_hook",
                "type": "hook_25d",
                "start": 0.0,
                "end": 10.0,
                "split_duration_s": 5.5,
                "broll_src": "assets/stock/b1.mp4",
                "cutout_src": "assets/cutouts/c1.webm",
                "headline": "EVOLUÇÃO CLÍNICA",
                "hook_lines": [{"words": [{"text": "Está", "at": 0.8}, {"text": "travado.", "at": 1.4, "gold": True}]}],
                "live_blocks": [{"at": 6.0, "until": 9.6, "small": "Mercado", "main": "COMPETITIVO"}],
            },
            {
                "id": "s02_split",
                "type": "split_3_layer",
                "start": 10.0,
                "end": 18.0,
                "split_duration_s": 5.5,
                "broll_src": "assets/stock/b2.jpg",
                "cutout_src": "assets/cutouts/c2.webm",
                "headline": "EXTRAIR POTENCIAL",
                "split_pill": {"icon": "shield-check", "title": "Conduta segura", "subtitle": "Base técnica", "at": 1.0, "until": 4.8},
            },
            {
                "id": "s03_live",
                "type": "live_blocks",
                "start": 18.0,
                "end": 25.0,
                "blocks": [{"at": 0.4, "until": 6.5, "small": "Qual profissional", "main": "VOCÊ", "accent_text": "quer ser"}],
            },
            {
                "id": "s04_bw",
                "type": "bw_quote",
                "start": 25.0,
                "end": 32.0,
                "bw_start_s": 0.5,
                "bw_end_s": 6.5,
                "cycle_nodes": [
                    {"text": "Nova", "ital": "queixa", "at": 0.4},
                    {"text": "Sem oferta", "at": 1.6},
                    {"text": "Perde cliente", "at": 2.8},
                ],
                "punch": {"top": "Não vai deixar", "highlight": "barato.", "at": 4.5},
            },
            {
                "id": "s05_tag",
                "type": "inline_tag",
                "start": 32.0,
                "end": 37.0,
                "icon": "arrow-up-right",
                "label": "Fazer diferente",
                "label_ital": "· Resultado",
                "pill": True,
            },
            {
                "id": "s06_cin",
                "type": "cinema_25d",
                "start": 37.0,
                "end": 42.0,
                "bg_src": "assets/stock/bg.jpg",
                "cutout_src": "assets/cutouts/c6.webm",
                "headline": "UNIR AS DUAS",
                "headline_ital": "vertentes",
            },
        ],
    }
    res = scene_builder.compile_project_scenes(cfg, "all_types", spec)
    assert len(res["compiled_scenes"]) == 6
    cenas_dir = cfg.projects_dir / "all_types" / "hf" / "compositions" / "cenas"
    assert "hl-gold" in (cenas_dir / "s01_hook.html").read_text(encoding="utf-8")
    assert "split-card" in (cenas_dir / "s02_split.html").read_text(encoding="utf-8")
    assert "live-ital" in (cenas_dir / "s03_live.html").read_text(encoding="utf-8")
    bw_html = (cenas_dir / "s04_bw.html").read_text(encoding="utf-8")
    assert "c-arc1" in bw_html and "punch-box" in bw_html
    assert "assets/icones/arrow-up-right.svg" in (cenas_dir / "s05_tag.html").read_text(encoding="utf-8")
    assert "c-bg-wrap" in (cenas_dir / "s06_cin.html").read_text(encoding="utf-8")


def test_compile_with_sfx_plan_and_audio_tags(tmp_path: Path) -> None:
    cfg = _settings(tmp_path)
    spec = {
        "duration": 14.0,
        "auto_sfx": True,
        "scenes": [
            {"id": "s01", "type": "split_3_layer", "start": 0.0, "end": 7.0, "headline": "TESTE"},
            {"id": "s02", "type": "inline_tag", "start": 7.0, "end": 14.0, "icon": "zap", "label": "CTA"},
        ],
    }
    res = scene_builder.compile_project_scenes(cfg, "sfx_demo", spec)
    assert res["sfx_count"] >= 1
    proj = cfg.projects_dir / "sfx_demo"
    assert (proj / "recipe" / "plano_sfx.json").is_file()
    sfx_files = list((proj / "hf" / "assets" / "sfx").glob("*.wav"))
    assert len(sfx_files) >= 1
    html = (proj / "hf" / "index.html").read_text(encoding="utf-8")
    assert '<audio id="som0"' in html


def test_compile_with_hold_end_and_end_card_syncs_projeto_json(tmp_path: Path) -> None:
    cfg = _settings(tmp_path)
    proj = cfg.projects_dir / "end_demo"
    cut = proj / "hf" / "assets" / "cut.mp4"
    cut.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-i", "color=c=blue:s=1080x1920:d=2.0:r=30",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=2.0",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest", str(cut),
        ],
        check=True,
    )
    spec = {
        "title": "Com Fim e Cartão",
        "hold_end_s": 1.2,
        "end_card": {
            "enabled": True,
            "seconds": 1.8,
            "title": "Conheça a *Forma*",
            "subtitle": "Turmas abertas",
            "cta": "Clique abaixo",
        },
        "scenes": [{"id": "s01", "type": "live_blocks", "start": 0.0, "end": 2.0, "blocks": [{"small": "Oi", "main": "FINAL"}]}],
    }
    res = scene_builder.compile_project_scenes(cfg, "end_demo", spec)
    assert res["voice_duration_s"] == pytest.approx(2.0, abs=0.15)
    assert res["duration_s"] == pytest.approx(res["voice_duration_s"] + 3.0, abs=0.05)
    assert "_end_card" in res["compiled_scenes"]
    assert (proj / "hf" / "assets" / "gerado" / "ultimo_quadro.png").is_file()
    pj = json.loads((proj / "hf" / "projeto.json").read_text(encoding="utf-8"))
    assert pj["segura_fim"] == 1.2
    assert pj["cartao_final"] == {"ligado": True, "segundos": 1.8}
    assert "TimesBoldItalic" in (proj / "hf" / "compositions" / "cenas" / "_end_card.html").read_text(encoding="utf-8")


def test_wave_cutter_run_word_wave_align_supports_whisperx_word_key(tmp_path: Path) -> None:
    cfg = _settings(tmp_path)
    proj = cfg.projects_dir / "wave_align"
    cut = proj / "derived" / "cut.mp4"
    cut.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-i", "color=c=black:s=320x240:d=1.5:r=30",
            "-f", "lavfi", "-i", "sine=frequency=500:duration=1.5",
            "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest", str(cut),
        ],
        check=True,
    )
    (proj / "recipe").mkdir(parents=True, exist_ok=True)
    (proj / "recipe" / "whisperx.json").write_text(
        json.dumps({"words": [{"word": "Olá", "start": 0.1, "end": 0.4}, {"word": "mundo", "start": 0.5, "end": 0.9}]}),
        encoding="utf-8",
    )
    res = wave_cutter.run_word_wave_align(cfg, "wave_align")
    assert res["words_count"] == 2
    onda_data = json.loads((proj / "recipe" / "palavras_onda.json").read_text(encoding="utf-8"))
    assert [w["text"] for w in onda_data["palavras"]] == ["Olá", "mundo"]


def test_sync_shared_assets_copies_fonts_icons_and_local_gsap(tmp_path: Path) -> None:
    cfg = _settings(tmp_path)
    (cfg.library_dir / "fonts" / "Poppins-Bold.ttf").write_bytes(b"font")
    (cfg.library_dir / "icons" / "zap.svg").write_text("<svg/>", encoding="utf-8")
    (cfg.library_dir / "vendor" / "gsap.min.js").write_text("// gsap", encoding="utf-8")

    res = scene_builder.compile_project_scenes(cfg, "assets_demo", {"duration": 5.0, "scenes": []})
    assert res["gsap_local"] is True
    hf = cfg.projects_dir / "assets_demo" / "hf"
    assert (hf / "assets" / "fontes" / "Poppins-Bold.ttf").is_file()
    assert (hf / "assets" / "icones" / "zap.svg").is_file()
    from media8_engine import gsap_asset
    copied = hf / "assets" / "gsap.min.js"
    assert not copied.is_symlink()
    assert copied.read_bytes() == gsap_asset.bundled_bytes()
    assert not copied.samefile(gsap_asset.SOURCE)
    assert '<script src="assets/gsap.min.js"></script>' in (hf / "index.html").read_text(encoding="utf-8")
