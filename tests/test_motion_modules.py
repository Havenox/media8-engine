from pathlib import Path

import pytest
from PIL import Image

from media8_engine import edit_events, motion_modules, scene_builder
from media8_engine.config import Settings
from media8_engine.edit_presets import get, initialize, read, write
from media8_engine.ref_profiles import sha


def instance(name, props, at=0.5, duration=0.5, **overrides):
    return {
        "id": name.split("@")[0],
        "module": name,
        "at": at,
        "duration": duration,
        "track": 10,
        "layer": 10,
        "scene": "main",
        "area": [0, 0, 0.5, 0.5],
        "props": props,
        **overrides,
    }


def test_modules_and_locks(tmp_path):
    cfg = Settings(m8_studio_data=tmp_path)
    initialize(cfg.library_dir)
    root = cfg.projects_dir / "test"
    hf = root / "hf"
    assets = hf / "assets"
    assets.mkdir(parents=True)
    Image.new("RGBA", (4, 4), (0, 0, 0, 128)).save(assets / "mask.png")
    Image.new("RGB", (4, 4)).save(assets / "base.png")
    scene = {"id": "first", "start": 0, "end": 2, "locked": True}
    video_props = {
        "base": "base",
        "top": "base",
        "foreground": "mask",
        "height_ratio": 0.5,
        "feather": [0.4, 0.6],
    }
    headline = {"tokens": ["Palavra", "visível"], "font_token": "font", "max_lines": 1}
    spec = {
        "edit_preset": "pulso-3d",
        "duration": 2,
        "scenes": [scene],
        "assets": {"base": "assets/base.png", "mask": "assets/mask.png"},
        "motion_instances": [
            instance("split-3layer@v2", video_props),
            instance(
                "text-behind-subject@v1",
                {
                    "text": "Título",
                    "mask_asset": "mask",
                    "font_token": "font",
                    "depth_px": 8,
                },
                layer=11,
            ),
            instance(
                "beat-zoom-pulse@v1",
                {
                    "scale_from": 1,
                    "scale_peak": 1.08,
                    "scale_to": 1,
                    "origin": [0.5, 0.5],
                    "ease": "linear",
                },
                layer=12,
            ),
            instance(
                "kinetic-headline@v1", headline, "word:Oi#2", layer=13, scene="first"
            ),
        ],
        "words": [
            {"text": "Oi", "start": 0.1, "end": 0.4},
            {"text": "Oi", "start": 0.85, "end": 1.1},
        ],
    }
    compiled = scene_builder.compile_project_scenes(cfg, "test", spec)
    assert compiled["motion_instances"][-1]["start_frame"] == 26
    assert len(compiled["motion_instances"]) == 4
    assert 'data-width="1920"' in (hf / "index.html").read_text(encoding="utf-8")
    muted = scene_builder.compile_project_scenes(
        cfg, "test", {**spec, "motion_instances": []}
    )
    assert len(muted["motion_instances"]) == 1
    assert muted["motion_instances"][0]["module"] == "kinetic-headline@1.0.0"
    assert (root / "recipe/events-r1.json").is_file()
    assert muted["locked_scenes_preserved"] == ["first"]


def test_glass_overlap_and_strict_contrast(tmp_path):
    cfg = Settings(m8_studio_data=tmp_path)
    initialize(cfg.library_dir)
    effective = get(cfg.library_dir, "media8-preset-v1")["engine_params"]
    data = {
        "effective": effective,
        "skills_used": [{"ref": "apple-liquid-glass@1.0.0"}],
    }
    props = {
        "variant": "card",
        "title": "Título",
        "subtitle": "Apoio",
        "radius_px": 12,
        "refraction_strength": 12,
        "tint_token": "accent",
        "safe_contrast": True,
    }
    block = instance("liquid-glass-card@v1", props)
    events = edit_events.build(tmp_path, {}, [], "spec", 3, 30, 1)
    modules, html = motion_modules.compose(
        {"motion_instances": [block]}, data, tmp_path, events, 3
    )
    assert 'data-module="liquid-glass-card@1.0.0"' in html
    assert "liquidGlass" in motion_modules.runtime(modules, 30)
    with pytest.raises(ValueError, match="Vidro sobre vidro"):
        motion_modules.compose(
            {"motion_instances": [block, {**block, "id": "other", "layer": 20}]},
            data,
            tmp_path,
            events,
            3,
        )
    with pytest.raises(ValueError, match="safe_contrast"):
        motion_modules.compose(
            {
                "motion_instances": [
                    {**block, "props": {**props, "safe_contrast": False}}
                ]
            },
            data,
            tmp_path,
            events,
            3,
        )


def test_target_analysis_and_repeated_words(tmp_path):
    audio = tmp_path / "fixture.wav"
    words = [
        {"text": "Luz", "start": 0, "end": 0.1},
        {"text": "Luz", "start": 0.8, "end": 1},
    ]
    start_frames = []
    for variant, beats in [("first", [0, 0.5, 1, 1.5]), ("second", [0, 0.4, 0.8, 1.2])]:
        audio.write_bytes(variant.encode())
        target = {
            "event_source": "fixture.wav",
            "target_events": {
                "source_sha256": sha(audio),
                "events": {"beat": beats},
                "duration": 2,
            },
        }
        timeline = edit_events.build(tmp_path, target, words, "whisper", 2, 30, 1)
        inst = instance("beat-zoom-pulse@v1", {}, "beat:2", "2_beats")
        start_frames.append(edit_events.bind(inst, timeline, 2)[0])
        with pytest.raises(ValueError, match="ambígua"):
            edit_events.select("word:Luz", timeline["events"])
        with pytest.raises(ValueError, match="ausente"):
            edit_events.select("onset:1", timeline["events"])
    assert start_frames == [15, 12]
    assert edit_events.frame(0.25, 30) == 8
    audio.write_bytes(b"changed")
    with pytest.raises(ValueError, match="SHA-256"):
        edit_events.build(tmp_path, target, words, "whisper", 2, 30, 2)
