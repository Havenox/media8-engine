"""Compilador de uma receita resolvida com preservação de cenas bloqueadas."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from html import escape
from pathlib import Path
from time import perf_counter
from typing import Any

from . import asset_library, gsap_asset, media_portaria, overlay_profiles, recipe
from media8_engine.brand_kits import (
    DEFAULTS_PADRAO_OURO_V2,
    deep_merge as _deep_merge,
    get_brand_kit_detail,
    list_brand_kits,
    resolve_brand_kit,
)
from media8_engine.camera_captions import (
    build_camera_events,
    build_sfx_plan,
    face_box_px,
    group_captions,
    load_face_segments,
    load_project_words,
    split_lock_windows,
)
from media8_engine.config import Settings
from media8_engine.scene_templates import render_end_card_html, render_scene_html
from media8_engine.wave_cutter import load_cut_points, resolve_cut_source


def validate_spec(spec: dict[str, Any], rules: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    camera = rules["camera"]
    lock_wins = split_lock_windows(spec) if camera["lock_split"] else []
    last_zoom_t = -999.0
    for z in spec.get("zooms", []):
        if z.get("volta") and rules["no_zoom_out"]:
            errors.append(f"Zoom em {z.get('t', z.get('em'))}s usa volta=true (Regra: zero zoom out).")
        dur_z = float(z.get("duration", z.get("duracao", rules["zoom_in_duration_s"])))
        if dur_z <= 0 or dur_z < camera["min_duration_s"]:
            minimum = str(camera["min_duration_s"]).replace(".", ",")
            errors.append(f"Zoom em {z.get('t', z.get('em'))}s tem duração < {minimum}s.")
        if float(z.get("scale", z.get("escala", camera["scale_peak"]))) < camera["min_scale"]:
            errors.append("Escala inferior ao mínimo definido pelo edit-preset.")
        t = float(z.get("t", z.get("em", 0.0)))
        if t - last_zoom_t < float(rules["zoom_min_gap_s"]):
            errors.append(f"Zoom em {t:.2f}s a menos de {rules['zoom_min_gap_s']}s do zoom anterior ({last_zoom_t:.2f}s).")
        for a, b, sid in lock_wins:
            if a - 0.05 <= t < b - 0.05:
                errors.append(f"Zoom em {t:.2f}s proibido durante janela de split/câmera travada da cena {sid} ({a:.2f}..{b:.2f}s).")
                break
        last_zoom_t = t

    for sc in spec.get("scenes", []):
        stype = sc.get("type", "live_camera")
        dur = float(sc.get("end", 0.0)) - float(sc.get("start", 0.0))
        if dur <= 0:
            errors.append(f"Cena {sc.get('id')} possui duração <= 0.")
        if stype == "split_3_layer" and not sc.get("allow_short_split"):
            if "split_min_s" not in rules:
                errors.append("Split desativado na receita.")
                continue
            eff_split = float(sc.get("split_duration_s", dur))
            if dur < float(rules["split_min_s"]) or eff_split < float(rules["split_min_s"]):
                errors.append(
                    f"Cena split {sc.get('id')} tem {min(dur, eff_split):.2f}s (< {rules['split_min_s']}s)."
                )
        if "max_narrator_absence_s" in rules and (stype == "topic_card" or (stype == "cinema_25d" and not sc.get("cutout_src"))) and float(
            sc.get("full_screen_s", dur)
        ) > float(rules["max_narrator_absence_s"]):
            errors.append(
                f"Cena {sc.get('id')} esconde narrador por {sc.get('full_screen_s', dur):.2f}s (> {rules['max_narrator_absence_s']}s)."
            )

    hold_end = float(spec.get("hold_end_s") or 0.0)
    if hold_end < 0.0 or ("max_hold_s" in rules and hold_end > rules["max_hold_s"]):
        errors.append(f"hold_end_s ({hold_end:.2f}s) fora do intervalo permitido.")
    return errors


def _sync_shared_assets(settings: Settings, hf_dir: Path, gsap: bytes) -> None:
    """Sincroniza fontes, ícones SVG e gsap.min.js para hf/assets/ (offline-first)."""
    dst_fonts = hf_dir / "assets" / "fontes"
    dst_fonts.mkdir(parents=True, exist_ok=True)
    if settings.library_dir.joinpath("fonts").is_dir():
        for f in (settings.library_dir / "fonts").rglob("*"):
            if f.is_file() and f.suffix.lower() in (".ttf", ".otf", ".woff2"):
                dst = dst_fonts / f.name
                if not dst.exists():
                    shutil.copy2(f, dst)

    src_icons = settings.library_dir / "icons"
    if src_icons.is_dir():
        dst_icons = hf_dir / "assets" / "icones"
        dst_icons.mkdir(parents=True, exist_ok=True)
        for f in src_icons.iterdir():
            if f.is_file() and f.suffix.lower() == ".svg":
                dst = dst_icons / f.name
                if not dst.exists():
                    shutil.copy2(f, dst)

    gsap_asset.install(hf_dir, gsap)


def _probe_duration(path: Path) -> float:
    if not path.is_file():
        return 0.0
    pr = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        capture_output=True,
        text=True,
    )
    try:
        return float((pr.stdout or "0").strip() or 0.0)
    except ValueError:
        return 0.0


def _extract_last_frame(cut_mp4: Path, hf_dir: Path) -> str | None:
    if not cut_mp4.is_file():
        return None
    out = hf_dir / "assets" / "gerado" / "ultimo_quadro.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_streams", "-of", "json", str(cut_mp4)],
        capture_output=True, text=True,
    )
    streams = json.loads(probe.stdout).get("streams", []) if probe.returncode == 0 else []
    if not streams:
        return None
    decoder = media_portaria.vp_decoder(streams[0])
    pixel_format = ["-pix_fmt", "rgba"] if media_portaria.declares_alpha(streams[0]) else []
    tmp = out.with_name(".ultimo_quadro.png")
    try:
        for seek in (["-sseof", "-1"], []):
            tmp.unlink(missing_ok=True)
            proc = subprocess.run(
                ["ffmpeg", "-v", "error", "-y", *seek, *decoder, "-i", str(cut_mp4),
                 "-map", "0:v:0", *pixel_format, "-update", "1", str(tmp)],
                capture_output=True, text=True,
            )
            if proc.returncode == 0 and tmp.is_file():
                tmp.replace(out)
                return "assets/gerado/ultimo_quadro.png"
    finally:
        tmp.unlink(missing_ok=True)
    return None


def _collect_asset_warnings(hf_dir: Path, spec: dict[str, Any], has_faces: bool) -> list[str]:
    warnings: list[str] = []
    if not has_faces and (spec.get("zooms") or spec.get("auto_camera")):
        warnings.append("face_layout.json não encontrado; zooms calculados sobre o centro padrão.")
    cenas_dir = hf_dir / "compositions" / "cenas"
    dup_cut_re = re.compile(r"<video\b[^>]*\bsrc\s*=\s*[\"']assets/cut\.mp4[\"']", re.IGNORECASE)
    for sc in spec.get("scenes", []):
        sid = str(sc.get("id", ""))
        for key in ("broll_src", "cutout_src", "bg_src"):
            rel = sc.get(key)
            if rel and not str(rel).startswith(("http://", "https://")) and not (hf_dir / str(rel)).is_file():
                warnings.append(f"Cena {sid}: {key}='{rel}' não encontrado em hf/.")
        scene_html = sc.get("html") if sc.get("type") == "custom_html" and sc.get("html") else None
        if scene_html is None and sid:
            cf = cenas_dir / f"{sid}.html"
            if cf.is_file():
                scene_html = cf.read_text(encoding="utf-8", errors="ignore")
        if scene_html and dup_cut_re.search(scene_html):
            warnings.append(
                f"Cena {sid} referencia 'assets/cut.mp4' em <video>; prefira a camada #cam principal para evitar extração/decodificação duplicada."
            )
    return warnings


def compile_project_scenes(settings: Settings, project_id: str, spec: dict[str, Any], *, force_unlocked_only: bool = True):
    """Serializa revisões do projeto e restaura os arquivos compilados em caso de falha."""
    started = perf_counter()
    if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", project_id):
        raise ValueError("project_id inválido")
    project = settings.projects_dir / project_id
    with recipe.publication(project):
        from .legacy_recipe import approved_output, preserve_output
        archived = approved_output(project, spec)
        result, checkpoint_plan = _compile(settings, project_id, spec, force_unlocked_only=force_unlocked_only)
        if archived:
            preserve_output(project, archived)
            result["preserved_legacy_output"] = True
        from .composition import composition_hash
        result["composition_hash"] = composition_hash(project)
        if not checkpoint_plan["ineligible_reason"]:
            checkpoint_plan["composition_hash"] = result["composition_hash"]
        recipe.library.write(project / "recipe/visual-checkpoint-plan.json", checkpoint_plan)
        result["performance"] = {"scene_compile_sec": perf_counter() - started}
        return result


def _compile(
    settings: Settings,
    project_id: str,
    spec: dict[str, Any],
    *,
    force_unlocked_only: bool = True,
) -> dict[str, Any]:
    if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", project_id):
        raise ValueError("project_id inválido")
    gsap = gsap_asset.bundled_bytes()
    proj = settings.projects_dir / project_id
    hf_dir = proj / "hf"
    cenas_dir = hf_dir / "compositions" / "cenas"
    recipe_dir = proj / "recipe"
    existing_lock = asset_library.read_library_lock(recipe_dir)

    overlay_refs: list[str] | None = spec.get("overlay_profiles")
    if overlay_refs is None and existing_lock and not spec.get("refresh_profiles"):
        pinned_overlays = existing_lock.get("overlay_profiles") or []
        if pinned_overlays:
            overlay_refs = list(pinned_overlays)

    overlay_res: dict[str, Any] = {
        "resolved_refs": [],
        "matched_aliases": {},
        "effective_defaults": {"brand_kit": None, "voice_profile": None},
        "assets": {},
        "skills": [],
        "motion_defaults": [],
    }
    if overlay_refs:
        if not settings.overlay_profiles_enabled:
            raise ValueError("Overlay Profiles desabilitado (OVERLAY_PROFILES_ENABLED=false)")
        overlay_res = overlay_profiles.resolve_overlay_profiles(
            settings,
            list(overlay_refs),
            explicit_brand_kit=spec.get("brand_kit"),
            explicit_voice=spec.get("voice_profile"),
        )

    resolve_spec = spec
    if not spec.get("brand_kit") and overlay_res["effective_defaults"].get("brand_kit"):
        resolve_spec = {**spec, "brand_kit": overlay_res["effective_defaults"]["brand_kit"]}

    resolved = recipe.resolve_project(settings, project_id, resolve_spec)
    from .skill_registry import mount
    from .editorial_schema import SkillRef, check
    requested = spec.get("skills")
    if requested is None:
        last_path = proj / "recipe" / "resolved-config.json"
        last = recipe.library.read(last_path) if last_path.is_file() else {}
        requested = last.get("skills_used", []) if last.get("edit_preset") == resolved["edit_preset"] else []
    else:
        requested = list(requested)
    for ov_skill in overlay_res["skills"]:
        if not any(skill.get("ref") == ov_skill["ref"] for skill in requested):
            requested = [*requested, ov_skill]
    planned_modules = [
        *(spec.get("motion_instances") or []),
        *overlay_res["motion_defaults"],
    ]
    if any(i.get("module", "").startswith("liquid-glass-card@") for i in planned_modules):
        if not any(skill.get("ref") == "apple-liquid-glass@1.0.0" for skill in requested):
            requested = [*requested, {"ref": "apple-liquid-glass@1.0.0", "inputs": {}}]
    if any(i.get("module", "").startswith("character-presenter-25d@") for i in planned_modules):
        if not any(skill.get("ref") == "character-presenter-25d@1.0.0" for skill in requested):
            requested = [*requested, {"ref": "character-presenter-25d@1.0.0", "inputs": {}}]
    check(list[SkillRef], requested, "/skills")
    refs = {entry["ref"]:entry for entry in resolved["skills_used"]}
    refs.update({entry["ref"]:entry for entry in requested})
    resolved["skills_used"] = list(refs.values())

    effective = resolved["effective"]
    kit = recipe.project_view(effective, resolved["brand_kit"])
    rules = kit["rules"]
    errors = validate_spec(spec, rules)
    if errors:
        raise ValueError("Violações da receita:\n- " + "\n- ".join(errors))

    cut_mp4 = resolve_cut_source(proj)
    cut_src = escape(Path(os.path.relpath(cut_mp4, hf_dir)).as_posix())
    voice_dur = float(spec.get("duration") or 0.0)
    if voice_dur <= 0:
        voice_dur = _probe_duration(cut_mp4)
    if voice_dur <= 0:
        voice_dur = max((float(sc["end"]) for sc in spec.get("scenes", [])), default=0.0)
        if voice_dur <= 0:
            raise ValueError("Informe a duração ou uma mídia válida.")

    hold_end_s = float(spec.get("hold_end_s") or 0.0)
    end_card = spec.get("end_card") or {}
    end_card_s = 0.0
    if end_card.get("enabled"):
        seconds = end_card.get("seconds", effective.get("timing", {}).get("end_card_s"))
        if seconds is None:
            raise ValueError("Informe a duração do cartão final.")
        end_card_s = float(seconds)
        spec = {**spec, "end_card": {**end_card, "seconds": end_card_s}}
    total_dur = round(voice_dur + hold_end_s + end_card_s, 3)

    words, timing_source = load_project_words(proj, spec)
    from . import edit_events, motion_modules

    # Resolução de assets da Asset Library (025.A), motion_defaults (025.B) e voice-envelope (025.C)
    merged_assets = {**overlay_res["assets"], **(spec.get("assets") or {})}
    pinned_assets = (existing_lock or {}).get("library_assets", {}) if not spec.get("refresh_profiles") else {}
    library_assets_lock: dict[str, Any] = {}
    resolved_assets: dict[str, str] = {}
    for asset_key, raw_val in merged_assets.items():
        if isinstance(raw_val, str) and raw_val.startswith("library:"):
            if not settings.library_assets_enabled:
                raise ValueError("Asset Library desabilitada (LIBRARY_ASSETS_ENABLED=false)")
            aid, rver, sub = asset_library.parse_library_ref(raw_val)
            effective_ref = raw_val
            if rver is None:
                for pinned_ref in pinned_assets:
                    if pinned_ref.startswith(f"{aid}@"):
                        effective_ref = f"library:{pinned_ref}" + (f"/{sub}" if sub else "")
                        break
            mat = asset_library.materialize_asset(settings, hf_dir, effective_ref)
            resolved_assets[asset_key] = mat["selected_rel"]
            library_assets_lock[mat["ref"]] = {
                "snapshot_sha256": mat["snapshot_sha256"],
                "type": mat["type"],
                "entrypoint": mat["entrypoint_rel"],
            }
        else:
            resolved_assets[asset_key] = raw_val

    effective_spec = dict(spec)
    if resolved_assets or "assets" in spec:
        effective_spec["assets"] = resolved_assets

    spec_instances = list(spec.get("motion_instances") or [])
    existing_ids = {item.get("id") for item in spec_instances if item.get("id")}
    for idx_ov, default_inst in enumerate(overlay_res["motion_defaults"]):
        inst_id = default_inst.get("id") or f"overlay-{idx_ov + 1}"
        if inst_id in existing_ids:
            continue
        item = dict(default_inst)
        item["id"] = inst_id
        item.setdefault("scene", "main")
        item.setdefault("track", 25 + idx_ov)
        item.setdefault("layer", 55 + idx_ov)
        item.setdefault("at", 0.0)
        if item.get("duration") in (None, "full"):
            item["duration"] = total_dur
        item.setdefault("area", [0.0, 0.0, 1.0, 1.0])
        spec_instances.append(item)
        existing_ids.add(inst_id)
    if spec_instances or "motion_instances" in spec:
        effective_spec["motion_instances"] = spec_instances

    needs_envelope = bool(spec.get("voice_envelope")) or any(
        str(i.get("module", "")).startswith("character-presenter-25d@")
        for i in spec_instances
    )
    if needs_envelope:
        env_spec = dict(spec)
        for inst in spec_instances:
            if str(inst.get("module", "")).startswith("character-presenter-25d@"):
                ns = (inst.get("props") or {}).get("narration_source")
                if ns and not env_spec.get("narration_source"):
                    env_spec["narration_source"] = ns
                    break
        envelope_payload = edit_events.extract_voice_envelope(
            proj,
            env_spec,
            total_dur,
            kit["fps"],
            enabled=settings.voice_envelope_enabled,
        )
        env_target = hf_dir / "assets" / "gerado" / "voice-envelope.json"
        recipe.library.write(env_target, envelope_payload)

    end_card_start_frame = (
        edit_events.frame(round(voice_dur + hold_end_s, 3), kit["fps"])
        if (end_card.get("enabled") and end_card_s > 0.05)
        else None
    )

    events = edit_events.build(proj,effective_spec,words,timing_source,voice_dur,kit["fps"],resolved["revision"])
    previous_modules = proj/"recipe"/"motion-instances.json"
    old = recipe.library.read(previous_modules) if previous_modules.is_file() else []
    instances,module_html = motion_modules.compose(effective_spec,resolved,hf_dir,events,total_dur,old)
    resolved["render_profile"] = mount(settings,hf_dir,resolved["skills_used"])
    resolved["motion_modules"] = list(dict.fromkeys([*resolved["motion_modules"], *(i["module"] for i in instances)]))
    module_script = motion_modules.runtime(instances,kit["fps"],end_card_start_frame=end_card_start_frame)
    face_segments, _fw, _fh = load_face_segments(proj)
    cut_points = load_cut_points(proj)

    locked_ids: list[str] = []
    compiled_ids: list[str] = []
    scene_divs: list[str] = []
    cenas_js: dict[str, Any] = {}
    pending_scene_files: list[tuple[Path, str]] = []
    colors = kit["colors"]
    cenas_colors = {
        "papel": colors["bg_paper"],
        "destaque": colors["accent"],
        "tinta": colors["ink"],
        "vermelho": colors.get("warn", colors["accent"]),
    }

    for idx, sc in enumerate(spec.get("scenes", [])):
        sid = str(sc["id"])
        if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", sid):
            raise ValueError("ID de cena inválido")
        cena_file = cenas_dir / f"{sid}.html"
        is_locked = bool(sc.get("locked", False))
        stype = sc.get("type", "live_camera")
        if is_locked and cena_file.is_file():
            locked_ids.append(sid)
        elif stype == "custom_html":
            if sc.get("html") and not (is_locked and force_unlocked_only):
                pending_scene_files.append((cena_file, str(sc["html"])))
            compiled_ids.append(sid)
        else:
            pending_scene_files.append((cena_file, render_scene_html(sc, kit)))
            compiled_ids.append(sid)

        s0, s1 = float(sc["start"]), float(sc["end"])
        if hold_end_s > 0 and voice_dur - 0.25 <= s1 <= voice_dur + 0.05:
            s1 = round(voice_dur + hold_end_s, 3)
        label = escape(str(sc.get("name", sid)))
        track_idx = int(sc.get("track_index", 31 + idx))
        scene_divs.append(
            f'<div id="cena-{sid}" class="faixa" data-composition-id="{sid}" '
            f'data-composition-src="compositions/cenas/{sid}.html" data-start="{s0:.3f}" '
            f'data-duration="{max(0.1, s1 - s0):.3f}" data-track-index="{track_idx}" data-timeline-label="{label}" '
            f'data-width="{kit["width"]}" data-height="{kit["height"]}"></div>'
        )
        cenas_js[sid] = {
            "de": round(s0, 3),
            "ate": round(s1, 3),
            "duracao": round(max(0.1, s1 - s0), 3),
            "largura": kit["width"],
            "altura": kit["height"],
            "seguro": effective["qa"]["safe_box"],
            "cores": cenas_colors,
            "rosto": face_box_px(face_segments, s0 + 0.02, width=kit["width"], height=kit["height"]),
            "palavras": [
                {"texto": w["text"], "t": round(w["start"] - s0, 3), "fim": round(w["end"] - s0, 3)}
                for w in words
                if (s0 - 0.05) <= w["start"] < s1
            ],
            "tempo": timing_source,
        }

    # Legendas automáticas, câmera e SFX planejados antes de qualquer escrita em disco (atomicidade)
    hidden_spans = [
        (float(sc["start"]) - 0.08, float(sc["end"]))
        for sc in spec.get("scenes", [])
        if sc.get("hide_captions")
    ]
    cues = [] if not effective.get("caption", {}).get("enabled") else group_captions(
        words,
        rules,
        hidden_spans=hidden_spans,
        cut_points=cut_points,
        duration=voice_dur,
        face_segments=face_segments,
        spec_captions={key: value for key, value in (spec.get("captions") or {}).items()
                       if key not in {"style", "font_px", "max_chars", "max_words", "y"}},
        width=kit["width"],
        height=kit["height"],
    )

    cap_divs: list[str] = []
    cap_tl_lines: list[str] = []
    for cue in cues:
        cid = cue["id"]
        dur_c = max(0.12, round(cue["ate"] - cue["de"], 3))
        inner = escape(cue["texto"]) if cue["style"] == "padrao" else f'<span>{escape(cue["texto"])}</span>'
        cap_divs.append(
            f'<div class="cap caption-cue clip" id="{cid}" data-start="{cue["de"]:.3f}" '
            f'data-duration="{dur_c:.3f}" data-track-index="1" data-track-kind="captions" '
            f'data-timeline-label="Legenda · {escape(cue["texto"])}" '
            f'style="top:{cue["y"]}px;font-size:{cue["font_px"]}px">{inner}</div>'
        )
        cap_tl_lines.append(
            f'tl.fromTo("#{cid}",{{"opacity":0,"y":14}},{{"opacity":1,"y":0,"duration":0.12,"immediateRender":false}},{cue["de"]:g});'
        )
        cap_tl_lines.append(f'tl.set("#{cid}",{{"opacity":0}},{cue["ate"]:g});')

    cam_lines = build_camera_events(
        spec,
        rules,
        duration=total_dur,
        cut_points=cut_points,
        face_segments=face_segments,
        width=kit["width"],
        height=kit["height"],
    )
    audio = effective.get("audio", {})
    voice_volume = 1.0
    sound_spec = dict(spec)
    if audio.get("enabled"):
        voice_volume = 0.0 if audio["voice"] == "mute" else 10 ** (audio.get("gain_db", 0) / 20)
        sound_spec.setdefault("sfx_mode", audio["sfx"])
        if "min_gap_s" in audio:
            sound_spec.setdefault("sfx_min_gap_s", audio["min_gap_s"])
    sfx_clips = build_sfx_plan(settings, proj, hf_dir, sound_spec, total_dur)

    # A partir daqui todas as validações passaram: materializa diretórios e arquivos
    cenas_dir.mkdir(parents=True, exist_ok=True)
    _sync_shared_assets(settings, hf_dir, gsap)

    recipe_dir = proj / "recipe"
    recipe_dir.mkdir(parents=True, exist_ok=True)
    (recipe_dir / "project.spec.json").write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")

    # package.json fixado em HyperFrames 0.10.21
    (hf_dir / "package.json").write_text(
        json.dumps({"name": project_id, "private": True, "dependencies": {"hyperframes": "0.10.21"}}, indent=2),
        encoding="utf-8",
    )
    (hf_dir / "hyperframes.json").write_text(
        json.dumps({"version": 1, "fps": kit["fps"], "width": kit["width"], "height": kit["height"]}, indent=2),
        encoding="utf-8",
    )

    for target_file, content in pending_scene_files:
        target_file.write_text(content, encoding="utf-8")

    # Fim parado opcional (segura_fim) sem quadros pretos
    ultimo_tag = ""
    ultimo_rel = _extract_last_frame(cut_mp4, hf_dir) if (hold_end_s > 0.02 or end_card_s > 0.05) else None
    if ultimo_rel and (hold_end_s > 0.02 or end_card_s > 0.05):
        fps = int(kit["fps"])
        u_start = round(max(0.0, voice_dur - 2.0 / fps), 3)
        u_extra = 0.35 if end_card_s > 0.05 else 0.0
        u_dur = round(hold_end_s + u_extra + 2.0 / fps, 3)
        ultimo_tag = (
            f'<img id="ultimo" class="clip ultimo" src="{ultimo_rel}" alt="" '
            f'data-start="{u_start:.3f}" data-duration="{u_dur:.3f}" data-track-index="2" '
            f'data-timeline-label="Fim parado ({hold_end_s:g} s)" />'
        )

    # Cartão final opcional
    if end_card.get("enabled") and end_card_s > 0.05:
        card_start = round(voice_dur + hold_end_s, 3)
        card_file = cenas_dir / "_end_card.html"
        card_file.write_text(
            render_end_card_html(end_card, kit, end_card_s, fade_in_bg=bool(ultimo_rel)),
            encoding="utf-8",
        )
        scene_divs.append(
            f'<div id="cena-_end_card" class="faixa" data-composition-id="_end_card" '
            f'data-composition-src="compositions/cenas/_end_card.html" data-start="{card_start:.3f}" '
            f'data-duration="{end_card_s:.3f}" data-track-index="48" data-timeline-label="Cartão Final" '
            f'data-width="{kit["width"]}" data-height="{kit["height"]}"></div>'
        )
        compiled_ids.append("_end_card")

    # Sincroniza projeto.json no hf/ para portao.py reconhecer segura_fim e cartao_final
    hf_proj_json = hf_dir / "projeto.json"
    hf_proj_data: dict[str, Any] = {}
    if hf_proj_json.is_file():
        try:
            hf_proj_data = json.loads(hf_proj_json.read_text(encoding="utf-8"))
        except Exception:
            hf_proj_data = {}
    hf_proj_data.update(
        {
            "titulo": spec.get("title") or project_id,
            "segura_fim": hold_end_s,
            "cartao_final": {"ligado": bool(end_card.get("enabled") and end_card_s > 0.05), "segundos": end_card_s},
        }
    )
    hf_proj_json.write_text(json.dumps(hf_proj_data, ensure_ascii=False, indent=2), encoding="utf-8")

    sfx_tags = [
        f'<audio id="{c["id"]}" src="{escape(c["src"])}" data-start="{c["start"]:.3f}" '
        f'data-duration="{c["duration"]:.3f}" data-media-start="{c["media_start"]:.4f}" '
        f'data-volume="{c["volume"]:.3f}"'
        + (f' data-fade-out="{c["fade_out"]:.3f}"' if c["fade_out"] > 0 else "")
        + f' data-track-index="{81 + i}" data-timeline-label="{escape(c["label"])}"></audio>'
        for i, c in enumerate(sfx_clips)
    ]

    frame_init = (
        'tl.fromTo("#frame",{"clipPath":"inset(0px 0px 0px 0px round 0px)","opacity":1},{"clipPath":"inset(0px 0px 0px 0px round 0px)","opacity":1,"duration":0.04,"ease":"none"},0);'
        if spec.get("frame_events")
        else 'tl.fromTo("#frame",{"opacity":1},{"opacity":1,"duration":0.04,"ease":"none"},0);'
    )
    scale_from = effective["camera"]["scale_from"]
    tl_init = [
        frame_init,
        f'tl.fromTo(".camera",{{"x":0.0,"y":0.0,"scale":{scale_from}}},{{"x":0.0,"y":0.0,"scale":{scale_from},"duration":0.04,"ease":"none"}},0);',
        'tl.fromTo("#bg",{"opacity":0},{"opacity":0,"duration":0.04,"ease":"none"},0);',
        'tl.fromTo("#borda",{"opacity":0},{"opacity":0,"duration":0.04,"ease":"none"},0);',
    ]
    tl_all = "\n".join([*tl_init, *cam_lines, *cap_tl_lines])
    cenas_script = (
        "<script>window.__cenas = "
        + json.dumps(cenas_js, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
        + ";</script>\n"
    )
    gsap_src = gsap_asset.RELATIVE_URL
    title = escape(spec.get("title") or project_id)
    bg_css = f"background-color:{colors.get('bg_paper', '#FEF9F3')};"
    caption = effective.get("caption", {})
    identity = effective["identity"]
    cap_css = ""
    if caption.get("enabled"):
        margin = caption["margin_px"]
        wrap = "nowrap" if caption["max_lines"] == 1 else "normal"
        cap_css = (
            f'.cap{{position:absolute;left:{margin}px;right:{margin}px;text-align:center;white-space:{wrap};'
            f'opacity:0;z-index:50;font-family:{identity["font"]},{identity["fallback_font"]},sans-serif;'
            f'color:{identity["caption"]};font-weight:{caption.get("weight", "inherit")}}}'
        )
        if caption["style"] == "padrao" and "stroke_px" in caption:
            cap_css += f'.cap{{-webkit-text-stroke:{caption["stroke_px"]}px {identity["ink"]};paint-order:stroke fill}}'
        variant = "standard_" if caption["style"] == "padrao" else ""
        shadow = caption.get(variant + "shadow", "none")
        weight = caption.get(variant + "weight", "inherit")
        color = caption.get(variant + "color", identity["caption"])
        cap_css += f'.cap{{text-shadow:{shadow};font-weight:{weight};color:{color}}}'
        cap_css += '.cap span{display:inline-block;line-height:1.06}'

    html_out = f"""<!DOCTYPE html>
<html lang="pt-BR"><head>
<meta charset="UTF-8"><meta name="viewport" content="width={kit['width']}, height={kit['height']}">
<title>{title}</title>
<script src="{gsap_src}"></script>
{cenas_script}<style>
  @font-face{{font-family:Montserrat;src:url("assets/fontes/Montserrat.ttf") format("truetype");font-weight:100 900;font-display:block}}
  @font-face{{font-family:Caveat;src:url("assets/fontes/Caveat.ttf") format("truetype");font-weight:400 700;font-display:block}}
  @font-face{{font-family:OpenSauceOne;src:url("assets/fontes/OpenSauceOne-Regular.ttf") format("truetype");font-weight:400;font-display:block}}
  @font-face{{font-family:OpenSauceOne;src:url("assets/fontes/OpenSauceOne-Bold.ttf") format("truetype");font-weight:700;font-display:block}}
  @font-face{{font-family:TimesBoldItalic;src:url("assets/fontes/TimesBoldItalic.ttf") format("truetype");font-weight:700;font-style:italic;font-display:block}}
  @font-face{{font-family:PoppinsBold;src:url("assets/fontes/Poppins-Bold.ttf") format("truetype");font-weight:700;font-display:block}}
  *{{box-sizing:border-box;margin:0;padding:0}}
  html,body{{width:{kit['width']}px;height:{kit['height']}px;overflow:hidden;background:#000}}
  #root{{position:relative;width:100%;height:100%;overflow:hidden;font-family:Montserrat,sans-serif;background:#000}}
  #palco{{position:absolute;inset:0}}
  #bg{{position:absolute;inset:0;opacity:0;{bg_css}}}
  #borda{{position:absolute;left:520px;top:980px;width:400px;height:540px;border-radius:40px;opacity:0}}
  #frame{{position:absolute;left:0;top:0;width:{kit['width']}px;height:{kit['height']}px;overflow:hidden}}
  #inner{{position:absolute;left:0;top:0;width:{kit['width']}px;height:{kit['height']}px;transform-origin:0 0}}
  #cam,.ultimo{{position:absolute;left:0;top:0;width:{kit['width']}px;height:{kit['height']}px;object-fit:cover}}
  #pecas,.faixa{{position:absolute;inset:0;pointer-events:none}}
  {cap_css}
</style></head>
<body>
<div id="root" data-composition-id="main" data-start="0" data-duration="{total_dur:.3f}" data-width="{kit['width']}" data-height="{kit['height']}" data-fps="{kit['fps']}">
<div id="palco" data-track-index="60" data-timeline-label="Câmera e cenas">
<div id="bg" data-track-index="63" data-timeline-label="Papel de fundo"></div>
<div id="borda" data-track-index="64" data-timeline-label="Borda da moldura"></div>
<div id="frame" data-track-index="62" data-timeline-label="Moldura: recorte"><div id="inner" class="camera" data-track-index="61" data-timeline-label="Câmera: zoom e posição">{ultimo_tag}
  <video id="cam" src="{cut_src}" muted playsinline data-start="0" data-duration="{voice_dur:.3f}" data-media-start="0.0" data-track-index="0" data-timeline-label="Vídeo Principal"></video>
</div></div>
<div id="pecas" data-track-index="67" data-timeline-label="Camada das peças">
  {"".join(scene_divs)}
  {"".join(cap_divs)}
  {module_html}
</div>
</div>
<audio id="voz" data-volume="{voice_volume:g}" src="{cut_src}" data-start="0" data-duration="{voice_dur:.3f}" data-media-start="0.0" data-track-index="80" data-timeline-label="Voz"></audio>
{"".join(sfx_tags)}
</div>
<script>
const tl = gsap.timeline({{ paused: true }});
{tl_all}
window.__timelines["main"] = tl;
</script>
{module_script}
</body></html>
"""
    (hf_dir / "index.html").write_text(html_out, encoding="utf-8")

    for name,data in (
        (resolved["events"],events),("events.json",events),
        (resolved["inputs_manifest"],{"media": events["source"],"sha256":events["source_sha256"],"words_sha256":events["words_sha256"]}),
        ("motion-instances.json",instances),
        (f"motion-instances-r{resolved['revision']}.json",instances),
    ):
        recipe.library.write(recipe_dir/name,data)
    recipe.save(recipe_dir, resolved)
    if library_assets_lock or overlay_res["resolved_refs"]:
        asset_library.write_library_lock(
            recipe_dir,
            resolved["revision"],
            {
                "library_assets": library_assets_lock,
                "overlay_profiles": overlay_res["resolved_refs"],
                "overlay_defaults": overlay_res["effective_defaults"],
            },
        )
    from .checkpoint_plan import compile_metadata
    from .visual_qa import checkpoints
    markers = checkpoints(spec, events, total_dur, cues[0]["de"] if cues else None)
    recipe.library.write(recipe_dir / "visual-checkpoints.json", markers)
    checkpoint_plan = compile_metadata(
        spec, events, total_dur, markers, render_profile=resolved["render_profile"], html=html_out,
        locked=bool(locked_ids),
    )
    return {
        "project_id": project_id,
        "edit_preset": resolved["edit_preset"],
        "revision": resolved["revision"],
        "brand_kit": kit.get("id"),
        "duration_s": total_dur,
        "voice_duration_s": round(voice_dur, 3),
        "timing_source": timing_source,
        "compiled_scenes": compiled_ids,
        "locked_scenes_preserved": locked_ids,
        "motion_instances": instances,
        "visual_qa_alerts": ["Inspeção visual pendente nesta revisão"],
        "captions_count": len(cap_divs),
        "sfx_count": len(sfx_clips),
        "gsap_local": True,
        "warnings": _collect_asset_warnings(hf_dir, spec, bool(face_segments)),
        "studio_url": f"{settings.hf_studio_url.rstrip('/')}/#project/{project_id}",
        **({"library_assets": list(library_assets_lock)} if library_assets_lock else {}),
        **({"overlay_profiles": overlay_res["resolved_refs"]} if overlay_res["resolved_refs"] else {}),
    }, checkpoint_plan
