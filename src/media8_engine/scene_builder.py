"""Módulo scene-builder: compilador em 3 camadas (Padrão Ouro v2 -> brand-kit.json -> overrides) com lock por cena."""

from __future__ import annotations

import json
import shutil
import subprocess
from html import escape
from pathlib import Path
from typing import Any

from media8_engine.config import Settings

DEFAULTS_PADRAO_OURO_V2: dict[str, Any] = {
    "id": "padrao-ouro-v2",
    "aspect": "9:16",
    "width": 1080,
    "height": 1920,
    "fps": 30,
    "colors": {
        "bg_paper": "#FEF9F3",
        "ink": "#2A241E",
        "accent": "#E6D2A8",
        "accent_secondary": "#B8863B",
        "warn": "#FF7E6B",
        "caption_text": "#F7F4EE",
        "scrim_rgba": "rgba(10,9,7,0.84)",
    },
    "rules": {
        "caption_font_px": 66,
        "caption_single_line": True,
        "caption_max_chars": 22,
        "caption_y_default": 1280,
        "no_zoom_out": True,
        "zoom_in_duration_s": 0.58,
        "zoom_in_ease": "power2.inOut",
        "zoom_min_gap_s": 4.5,
        "zoom_scale": 1.15,
        "split_min_s": 5.0,
        "split_max_s": 12.0,
        "split_top_height_px": 940,
        "fg_mask_bottom_feather": "48%..68%",
        "max_narrator_absence_s": 4.0,
        "graphic_start_delay_s": 0.0,
        "bgremover_keep_fg_prompts": ["person", "microphone", "microphone stand"],
    },
}


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def resolve_brand_kit(settings: Settings, proj_dir: Path, brand_kit_id: str | None = None) -> dict[str, Any]:
    """3 camadas: Defaults Padrão Ouro v2 -> library/brand-kits/<id>.json -> recipe/overrides.json."""
    merged = json.loads(json.dumps(DEFAULTS_PADRAO_OURO_V2))
    kit_name = brand_kit_id or "consultorio-elegancia"
    lib_kit = settings.library_dir / "brand-kits" / f"{kit_name}.json"
    if lib_kit.is_file():
        data = json.loads(lib_kit.read_text(encoding="utf-8"))
        if data.get("inherits") and (settings.library_dir / "brand-kits" / f"{data['inherits']}.json").is_file():
            parent_data = json.loads((settings.library_dir / "brand-kits" / f"{data['inherits']}.json").read_text(encoding="utf-8"))
            merged = _deep_merge(merged, parent_data)
        merged = _deep_merge(merged, data)

    proj_kit = proj_dir / "recipe" / "brand-kit.json"
    if proj_kit.is_file():
        merged = _deep_merge(merged, json.loads(proj_kit.read_text(encoding="utf-8")))

    overrides = proj_dir / "recipe" / "overrides.json"
    if overrides.is_file():
        merged = _deep_merge(merged, json.loads(overrides.read_text(encoding="utf-8")))
    return merged


def validate_spec(spec: dict[str, Any], rules: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    last_zoom_t = -999.0
    for z in spec.get("zooms", []):
        if z.get("volta"):
            errors.append(f"Zoom em {z.get('t')}s usa volta=true (Regra: zero zoom out).")
        if float(z.get("duracao", rules["zoom_in_duration_s"])) < 0.45:
            errors.append(f"Zoom em {z.get('t')}s tem duração < 0,45s (Regra: suave >= 450-580ms).")
        t = float(z.get("t", 0.0))
        if t - last_zoom_t < float(rules["zoom_min_gap_s"]):
            errors.append(f"Zoom em {t:.2f}s a menos de {rules['zoom_min_gap_s']}s do zoom anterior ({last_zoom_t:.2f}s).")
        last_zoom_t = t

    for sc in spec.get("scenes", []):
        stype = sc.get("type", "live_camera")
        dur = float(sc.get("end", 0.0)) - float(sc.get("start", 0.0))
        if dur <= 0:
            errors.append(f"Cena {sc.get('id')} possui duração <= 0.")
        if stype == "split_3_layer" and not sc.get("allow_short_split") and dur < float(rules["split_min_s"]):
            errors.append(f"Cena split {sc.get('id')} tem {dur:.2f}s (< {rules['split_min_s']}s; Regra: splits entre 5-12s).")
        if stype == "topic_card" and float(sc.get("full_screen_s", dur)) > float(rules["max_narrator_absence_s"]):
            errors.append(
                f"Cena {sc.get('id')} esconde narrador por {sc.get('full_screen_s', dur):.2f}s (> {rules['max_narrator_absence_s']}s)."
            )
    return errors


def _sync_shared_fonts(settings: Settings, hf_dir: Path) -> None:
    dst_fonts = hf_dir / "assets" / "fontes"
    if dst_fonts.is_dir() and any(dst_fonts.iterdir()):
        return
    dst_fonts.mkdir(parents=True, exist_ok=True)
    if settings.library_dir.joinpath("fonts").is_dir():
        for f in (settings.library_dir / "fonts").rglob("*"):
            if f.is_file() and f.suffix.lower() in (".ttf", ".otf", ".woff2"):
                shutil.copy2(f, dst_fonts / f.name)


def _render_scene_html(sc: dict[str, Any], kit: dict[str, Any]) -> str:
    sid = sc["id"]
    dur = round(float(sc["end"]) - float(sc["start"]), 3)
    colors = kit["colors"]
    stype = sc.get("type", "live_camera")
    top_label = escape(sc.get("headline", ""))
    broll_src = sc.get("broll_src", "")
    cutout_src = sc.get("cutout_src", "")
    sub_small = escape(sc.get("caption_top", ""))
    sub_big = escape(sc.get("caption_main", ""))
    broll_is_video = broll_src.lower().endswith((".mp4", ".webm", ".mov"))
    media_tag = (
        f'<video class="split-media" src="{escape(broll_src)}" muted playsinline data-start="0" data-duration="{dur:.2f}"></video>'
        if broll_is_video
        else (f'<img class="split-media" src="{escape(broll_src)}" alt="" />' if broll_src else "")
    )
    fg_tag = (
        f'<video class="fg-person" id="fg" src="{escape(cutout_src)}" muted playsinline data-start="0" data-duration="{dur:.2f}"></video>'
        if cutout_src
        else ""
    )
    bw_div = '<div class="bw-grade" id="bw"></div>' if stype == "bw_quote" else ""

    return f"""<template id="{sid}-template">
  <style>
    #root {{ width: 1080px; height: 1920px; position: relative; overflow: hidden; font-family: 'PoppinsBold', sans-serif; }}
    .split-top {{ position: absolute; left: 0; top: 0; width: 1080px; height: 940px; overflow: hidden; z-index: 2; opacity: 0; pointer-events: none;
      -webkit-mask-image: linear-gradient(to bottom, #000 0%, #000 46%, rgba(0,0,0,0.62) 70%, rgba(0,0,0,0.16) 88%, transparent 100%);
      mask-image: linear-gradient(to bottom, #000 0%, #000 46%, rgba(0,0,0,0.62) 70%, rgba(0,0,0,0.16) 88%, transparent 100%); }}
    .split-media {{ width: 1080px; height: 920px; object-fit: cover; object-position: center 45%; filter: brightness(0.88) contrast(1.05); }}
    .depth-top {{ position: absolute; left: 145px; top: 240px; width: 790px; text-align: center; font-size: 72px; line-height: 0.98; text-transform: uppercase; color: {colors['accent']}; text-shadow: 0 10px 36px rgba(0,0,0,0.82); z-index: 3; opacity: 0; }}
    .fg-person {{ position: absolute; left: 0; top: 0; width: 1080px; height: 1920px; object-fit: cover; z-index: 4; pointer-events: none; opacity: 0;
      -webkit-mask-image: linear-gradient(to bottom, #000 0%, #000 48%, rgba(0,0,0,0.74) 58%, transparent 68%);
      mask-image: linear-gradient(to bottom, #000 0%, #000 48%, rgba(0,0,0,0.74) 58%, transparent 68%); }}
    .bw-grade {{ position: absolute; inset: 0; z-index: 1; opacity: 0; pointer-events: none; backdrop-filter: grayscale(1) contrast(1.18) brightness(0.90); -webkit-backdrop-filter: grayscale(1) contrast(1.18) brightness(0.90); }}
    .live-grad {{ position: absolute; left: 0; right: 0; bottom: 0; height: 640px; background: linear-gradient(to top, {colors['scrim_rgba']} 0%, transparent 100%); opacity: 0; z-index: 1; pointer-events: none; }}
    .live-stage {{ position: absolute; left: 90px; top: 1215px; width: 900px; text-align: center; z-index: 5; pointer-events: none; }}
    .live-blk {{ opacity: 0; text-shadow: 0 8px 30px rgba(6,5,4,0.96); }}
    .live-sm {{ display: block; font-size: 38px; color: {colors['accent']}; margin-bottom: 6px; }}
    .live-lg {{ display: block; font-size: 64px; line-height: 1.14; color: {colors['caption_text']}; }}
  </style>
  <div id="root" data-composition-id="{sid}" data-width="1080" data-height="1920" data-duration="{dur:.3f}">
    {bw_div}
    <div class="split-top" id="spt">{media_tag}</div>
    <div class="depth-top" id="dpt" data-layout-allow-occlusion>{top_label}</div>
    {fg_tag}
    <div class="live-grad" id="lg"></div>
    <div class="live-stage" id="st"><div class="live-blk" id="blk"><span class="live-sm">{sub_small}</span><span class="live-lg">{sub_big}</span></div></div>
  </div>
  <script>
    (function () {{
      var dur = {dur:.3f};
      var tl = gsap.timeline({{ paused: true }});
      {"tl.fromTo('#spt', {opacity:0}, {opacity:1, duration:0.20}, 0);" if broll_src else ""}
      {"tl.fromTo('#fg', {opacity:0}, {opacity:1, duration:0.14}, 0);" if cutout_src else ""}
      {"tl.fromTo('#dpt', {opacity:0, y:16}, {opacity:1, y:0, duration:0.30, ease:'power3.out'}, 0.08);" if top_label else ""}
      {"tl.fromTo('#bw', {opacity:0}, {opacity:1, duration:0.25}, 0).to('#bw', {opacity:0, duration:0.25}, dur-0.25);" if stype == "bw_quote" else ""}
      {"tl.fromTo('#lg', {opacity:0}, {opacity:1, duration:0.20}, 0).fromTo('#blk', {opacity:0, y:14}, {opacity:1, y:0, duration:0.28}, 0.08).to(['#blk','#lg'], {opacity:0, duration:0.22}, dur-0.24);" if (sub_small or sub_big) else ""}
      {"tl.to(['#spt','#fg','#dpt'], {opacity:0, duration:0.22}, Math.max(0.3, dur-0.24));" if (broll_src or cutout_src) else ""}
      window.__timelines = window.__timelines || {{}};
      window.__timelines['{sid}'] = tl;
    }})();
  </script>
</template>
"""


def _group_captions(words: list[dict[str, Any]], max_chars: int = 22) -> list[dict[str, Any]]:
    cues: list[dict[str, Any]] = []
    cur: list[dict[str, Any]] = []
    for w in words:
        txt = str(w.get("word") or w.get("texto") or "").strip()
        if not txt:
            continue
        t0 = float(w.get("start") if "start" in w else w.get("t", 0.0))
        t1 = float(w.get("end") if "end" in w else w.get("fim", t0 + 0.25))
        cand = " ".join([*(x["t"] for x in cur), txt])
        if cur and (len(cand) > max_chars or len(cur) >= 3 or (t0 - cur[-1]["fim"] > 0.45)):
            cues.append({"texto": " ".join(x["t"] for x in cur), "de": cur[0]["t0"], "ate": cur[-1]["fim"]})
            cur = []
        cur.append({"t": txt, "t0": t0, "fim": max(t0 + 0.08, t1)})
    if cur:
        cues.append({"texto": " ".join(x["t"] for x in cur), "de": cur[0]["t0"], "ate": cur[-1]["fim"]})
    return cues


def compile_project_scenes(
    settings: Settings,
    project_id: str,
    spec: dict[str, Any],
    *,
    force_unlocked_only: bool = True,
) -> dict[str, Any]:
    proj = settings.projects_dir / project_id
    hf_dir = proj / "hf"
    cenas_dir = hf_dir / "compositions" / "cenas"
    cenas_dir.mkdir(parents=True, exist_ok=True)
    _sync_shared_fonts(settings, hf_dir)

    recipe_dir = proj / "recipe"
    recipe_dir.mkdir(parents=True, exist_ok=True)
    (recipe_dir / "project.spec.json").write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")

    kit = resolve_brand_kit(settings, proj, spec.get("brand_kit"))
    rules = kit["rules"]
    errors = validate_spec(spec, rules)
    if errors:
        raise ValueError("Violações do Padrão Ouro v2:\n- " + "\n- ".join(errors))

    cut_mp4 = hf_dir / "assets" / "cut.mp4"
    dur = float(spec.get("duration") or 0.0)
    if dur <= 0 and cut_mp4.is_file():
        pr = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(cut_mp4)],
            capture_output=True,
            text=True,
        )
        dur = float((pr.stdout or "0").strip() or 0.0)
    if dur <= 0:
        dur = 30.0

    # package.json fixado em HyperFrames 0.10.21
    pkg_json = hf_dir / "package.json"
    pkg_json.write_text(
        json.dumps({"name": project_id, "private": True, "dependencies": {"hyperframes": "0.10.21"}}, indent=2),
        encoding="utf-8",
    )
    (hf_dir / "hyperframes.json").write_text(
        json.dumps({"version": 1, "fps": kit["fps"], "width": kit["width"], "height": kit["height"]}, indent=2),
        encoding="utf-8",
    )

    locked_ids: list[str] = []
    compiled_ids: list[str] = []
    scene_divs: list[str] = []

    for sc in spec.get("scenes", []):
        sid = sc["id"]
        cena_file = cenas_dir / f"{sid}.html"
        is_locked = bool(sc.get("locked", False))
        if is_locked and force_unlocked_only and cena_file.is_file():
            locked_ids.append(sid)
        else:
            cena_file.write_text(_render_scene_html(sc, kit), encoding="utf-8")
            compiled_ids.append(sid)
        s0, s1 = float(sc["start"]), float(sc["end"])
        label = escape(sc.get("name", sid))
        scene_divs.append(
            f'<div id="cena-{sid}" class="faixa" data-composition-id="{sid}" '
            f'data-composition-src="compositions/cenas/{sid}.html" data-start="{s0:.3f}" '
            f'data-duration="{max(0.1, s1 - s0):.3f}" data-track-index="31" data-timeline-label="{label}" '
            f'data-width="1080" data-height="1920"></div>'
        )

    # Legendas automáticas (linha única -40%, y=1280 evitando colisão facial)
    words = spec.get("words") or []
    if not words and (recipe_dir / "whisperx.json").is_file():
        wx = json.loads((recipe_dir / "whisperx.json").read_text(encoding="utf-8"))
        words = wx.get("words") or []
    hidden_spans = [
        (float(sc["start"]), float(sc["end"]))
        for sc in spec.get("scenes", [])
        if sc.get("hide_captions")
    ]
    cues = _group_captions(words, max_chars=int(rules["caption_max_chars"]))
    cap_y = int(rules["caption_y_default"])
    cap_px = int(rules["caption_font_px"])
    cap_divs: list[str] = []
    for idx, cue in enumerate(cues):
        mid = (cue["de"] + cue["ate"]) / 2
        if any(a <= mid <= b for a, b in hidden_spans):
            continue
        cap_divs.append(
            f'<div class="cap caption-cue clip" id="cap{idx}" data-start="{cue["de"]:.3f}" '
            f'data-duration="{max(0.12, cue["ate"] - cue["de"]):.3f}" data-track-index="1" '
            f'data-track-kind="captions" style="top:{cap_y}px;font-size:{cap_px}px">'
            f'<span>{escape(cue["texto"])}</span></div>'
        )

    title = escape(spec.get("title") or project_id)
    html_out = f"""<!DOCTYPE html>
<html lang="pt-BR"><head>
<meta charset="UTF-8"><meta name="viewport" content="width=1080, height=1920">
<title>{title}</title>
<script src="https://cdn.jsdelivr.net/npm/gsap@3.14.2/dist/gsap.min.js"></script>
<style>
  @font-face{{font-family:PoppinsBold;src:url("assets/fontes/Poppins-Bold.ttf") format("truetype");font-weight:700}}
  @font-face{{font-family:OpenSauceOne;src:url("assets/fontes/OpenSauceOne-Bold.ttf") format("truetype");font-weight:700}}
  *{{box-sizing:border-box;margin:0;padding:0}}
  html,body{{width:1080px;height:1920px;overflow:hidden;background:#000}}
  #root{{position:relative;width:100%;height:100%;overflow:hidden;background:#000}}
  #cam{{position:absolute;left:0;top:0;width:1080px;height:1920px;object-fit:cover}}
  .faixa{{position:absolute;inset:0;pointer-events:none}}
  .cap{{position:absolute;left:145px;right:145px;text-align:center;white-space:nowrap;opacity:0;z-index:50;font-family:PoppinsBold,sans-serif}}
  .cap span{{display:inline-block;white-space:nowrap;font-weight:700;color:{kit['colors']['caption_text']};line-height:1.06;text-shadow:0 6px 24px rgba(15,12,8,.88),0 2px 6px rgba(0,0,0,.96)}}
</style></head>
<body>
<div id="root" data-composition-id="main" data-start="0" data-duration="{dur:.3f}" data-width="1080" data-height="1920" data-fps="{kit['fps']}">
  <video id="cam" src="assets/cut.mp4" muted playsinline data-start="0" data-duration="{dur:.3f}" data-track-index="0" data-timeline-label="Vídeo Principal"></video>
  {"".join(scene_divs)}
  {"".join(cap_divs)}
  <audio id="voz" src="assets/cut.mp4" data-start="0" data-duration="{dur:.3f}" data-track-index="80" data-timeline-label="Voz"></audio>
</div>
</body></html>
"""
    (hf_dir / "index.html").write_text(html_out, encoding="utf-8")

    return {
        "project_id": project_id,
        "brand_kit": kit.get("id"),
        "duration_s": round(dur, 3),
        "compiled_scenes": compiled_ids,
        "locked_scenes_preserved": locked_ids,
        "captions_count": len(cap_divs),
        "studio_url": f"{settings.hf_studio_url.rstrip('/')}/#project/{project_id}",
    }
