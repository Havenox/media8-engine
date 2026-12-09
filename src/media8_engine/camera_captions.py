"""Utilitários de palavras alinhadas, legendas semânticas, câmera viva sobre YuNet e plano SFX."""

from __future__ import annotations

import json
import re
import shutil
import sys
import unicodedata
from pathlib import Path
from typing import Any

from media8_engine.config import Settings

_SEM_QUEBRA_DEPOIS = {
    "a", "o", "as", "os", "um", "uma", "uns", "umas",
    "de", "da", "do", "das", "dos", "em", "na", "no", "nas", "nos",
    "por", "pra", "para", "com", "sem", "e", "ou", "que", "se", "ao", "aos",
    "nao", "não", "ja", "já", "mais", "muito",
}
_FONT_CHAR_WIDTH_FACTOR = 0.56


def _norm(txt: str) -> str:
    s = unicodedata.normalize("NFD", str(txt).lower())
    return re.sub(r"[^a-z0-9]", "", "".join(c for c in s if unicodedata.category(c) != "Mn"))


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def _apply_corrections(words: list[dict[str, Any]], corrections: dict[str, str] | None) -> list[dict[str, Any]]:
    if not corrections or not words:
        return words
    items = [dict(w) for w in words]
    # Ordena chaves mais longas primeiro para casar expressões compostas antes de palavras únicas
    rules: list[tuple[list[str], str]] = []
    for raw_k, raw_v in corrections.items():
        tokens = [_norm(tok) for tok in str(raw_k).split() if _norm(tok)]
        if tokens:
            rules.append((tokens, str(raw_v).strip()))
    rules.sort(key=lambda item: -len(item[0]))

    out: list[dict[str, Any]] = []
    i = 0
    while i < len(items):
        matched = False
        for tokens, repl in rules:
            n = len(tokens)
            if i + n > len(items):
                continue
            if all(_norm(items[i + j]["text"]) == tokens[j] for j in range(n)):
                last_orig = items[i + n - 1]["text"]
                punct_m = re.search(r"([,.;:!?…]+)$", last_orig)
                punct = punct_m.group(1) if punct_m and not re.search(r"[,.;:!?…]+$", repl) else ""
                start = items[i]["start"]
                end = items[i + n - 1]["end"]
                # Espaço sem quebra (\u00a0) cola duas palavras na mesma unidade
                parts = [p for p in repl.split(" ") if p]
                if not parts:
                    parts = [repl]
                parts[-1] = parts[-1] + punct
                step = max(0.05, (end - start) / len(parts))
                for idx, part in enumerate(parts):
                    w0 = round(start + idx * step, 3)
                    w1 = round(end if idx == len(parts) - 1 else start + (idx + 1) * step, 3)
                    out.append({"text": part, "start": w0, "end": max(w0 + 0.04, w1)})
                i += n
                matched = True
                break
        if not matched:
            out.append(items[i])
            i += 1
    return out


def normalize_words(
    raw_words: list[dict[str, Any]] | None,
    corrections: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Normaliza palavras de formatos WhisperX (`word`), skill (`text`) ou spec (`texto`)."""
    words: list[dict[str, Any]] = []
    for raw in raw_words or []:
        if not isinstance(raw, dict):
            continue
        txt = str(raw.get("text") or raw.get("word") or raw.get("texto") or "").strip()
        if not txt:
            continue
        t0_raw = raw.get("start") if "start" in raw else raw.get("t")
        if t0_raw is None:
            continue
        t0 = float(t0_raw)
        t1_raw = raw.get("end") if "end" in raw else raw.get("fim", t0 + 0.25)
        t1 = float(t1_raw) if t1_raw is not None else t0 + 0.25
        words.append({"text": txt, "start": round(t0, 3), "end": round(max(t0 + 0.04, t1), 3)})

    words.sort(key=lambda w: w["start"])
    for idx in range(1, len(words)):
        prev = words[idx - 1]
        cur = words[idx]
        if cur["start"] < prev["end"]:
            mid = round((cur["start"] + prev["end"]) / 2.0, 3)
            prev["end"] = round(max(prev["start"] + 0.04, mid), 3)
            cur["start"] = round(max(cur["start"], prev["end"]), 3)
            cur["end"] = round(max(cur["start"] + 0.04, cur["end"]), 3)
    return _apply_corrections(words, corrections)


def load_project_words(proj_dir: Path, spec: dict[str, Any]) -> tuple[list[dict[str, Any]], str]:
    """Carrega palavras alinhadas (prioridade: spec.words -> recipe/palavras_onda.json -> recipe/whisperx.json)."""
    corrections = spec.get("corrections") or spec.get("correcoes")
    if spec.get("words"):
        return normalize_words(spec["words"], corrections), "spec"

    onda_path = proj_dir / "recipe" / "palavras_onda.json"
    if onda_path.is_file():
        try:
            onda_data = json.loads(onda_path.read_text(encoding="utf-8"))
            raw = onda_data.get("palavras") or []
            if raw:
                return normalize_words(raw, corrections), "onda"
        except Exception:
            pass

    wx_path = proj_dir / "recipe" / "whisperx.json"
    if wx_path.is_file():
        try:
            wx_data = json.loads(wx_path.read_text(encoding="utf-8"))
            raw = wx_data.get("words") or []
            if not raw and isinstance(wx_data.get("segments"), list):
                raw = [w for seg in wx_data["segments"] for w in (seg.get("words") or [])]
            return normalize_words(raw, corrections), "whisper"
        except Exception:
            pass

    return [], "whisper"


def load_face_segments(proj_dir: Path) -> tuple[list[dict[str, Any]], int, int]:
    """Carrega segmentos de face_layout.json (recipe/ ou derived/edit/)."""
    for cand in (proj_dir / "recipe" / "face_layout.json", proj_dir / "derived" / "edit" / "face_layout.json"):
        if cand.is_file():
            try:
                data = json.loads(cand.read_text(encoding="utf-8"))
                return list(data.get("segments") or []), int(data.get("width") or 1080), int(data.get("height") or 1920)
            except Exception:
                pass
    return [], 1080, 1920


def face_at(face_segments: list[dict[str, Any]], t: float) -> dict[str, float]:
    """Retorna caixa facial normalizada [0..1] para o instante t."""
    last: dict[str, float] | None = None
    for seg in face_segments:
        face = seg.get("face")
        if face:
            last = face
        s0 = float(seg.get("start", 0.0))
        s1 = float(seg.get("end", 0.0))
        if (s0 - 0.002) <= t < (s1 - 0.002) and face:
            return face
    return last or {"x0": 0.35, "y0": 0.28, "x1": 0.65, "y1": 0.47}


def face_box_px(face_segments: list[dict[str, Any]], t: float, width: int = 1080, height: int = 1920) -> dict[str, int] | None:
    if not face_segments:
        return None
    f = face_at(face_segments, t)
    y0 = round(float(f["y0"]) * height)
    y1 = round(float(f["y1"]) * height)
    return {
        "x0": round(float(f["x0"]) * width),
        "y0": y0,
        "x1": round(float(f["x1"]) * width),
        "y1": y1,
        "topo": max(0, y0 - round(0.18 * (y1 - y0))),
    }


def place_camera(
    face_segments: list[dict[str, Any]],
    t: float,
    zoom: float,
    *,
    width: int = 1080,
    height: int = 1920,
) -> dict[str, float]:
    """Calcula transform GSAP (x, y, scale) centralizando o rosto sem expor bordas."""
    z = float(zoom)
    if z <= 1.0001:
        return {"x": 0.0, "y": 0.0, "scale": z}
    f = face_at(face_segments, t)
    cx = ((float(f["x0"]) + float(f["x1"])) / 2.0) * width
    cy = ((float(f["y0"]) + float(f["y1"])) / 2.0) * height
    y_alvo = 0.34 if z >= 1.12 else 0.42
    x = _clamp(width / 2.0 - z * cx, width - z * width, 0.0)
    y = _clamp(y_alvo * height - z * cy, height - z * height, 0.0)
    return {"x": round(x, 1), "y": round(y, 1), "scale": round(z, 4)}


def _split_phrase_dp(phrase: list[dict[str, Any]], max_words: int, max_chars: int) -> list[list[dict[str, Any]]]:
    n = len(phrase)
    if n <= 1:
        return [phrase] if phrase else []

    def fits(i: int, j: int) -> bool:
        if j - i == 1:
            return True
        return (j - i) <= max_words and len(" ".join(w["text"] for w in phrase[i:j])) <= max_chars

    def cost(i: int, j: int) -> float:
        c = 0.1 * ((j - i) ** 2)
        if j - i == 1:
            c += 4.0
        if j < n:
            if _norm(phrase[j - 1]["text"]) in _SEM_QUEBRA_DEPOIS:
                c += 3.0
            gap = _clamp(phrase[j]["start"] - phrase[j - 1]["end"], 0.0, 0.6)
            c -= 2.0 * gap
        return c

    best: list[tuple[int, float, list[tuple[int, int]]] | None] = [None] * (n + 1)
    best[0] = (0, 0.0, [])
    for j in range(1, n + 1):
        for i in range(max(0, j - max_words), j):
            prev = best[i]
            if prev is None or not fits(i, j):
                continue
            cand = (prev[0] + 1, round(prev[1] + cost(i, j), 6), [*prev[2], (i, j)])
            cur = best[j]
            if cur is None or cand[:2] < cur[:2]:
                best[j] = cand

    chosen = best[n]
    if chosen is None:
        return [[w] for w in phrase]
    return [phrase[i:j] for i, j in chosen[2]]


def group_captions(
    words: list[dict[str, Any]],
    rules: dict[str, Any],
    *,
    hidden_spans: list[tuple[float, float]] | tuple[tuple[float, float], ...] = (),
    cut_points: list[float] | tuple[float, ...] = (),
    duration: float = 0.0,
    face_segments: list[dict[str, Any]] = (),
    spec_captions: dict[str, Any] | None = None,
    width: int = 1080,
    height: int = 1920,
) -> list[dict[str, Any]]:
    """Agrupa palavras em legendas 1-linha respeitando zona segura e evitando rosto."""
    cfg = spec_captions or {}
    if cfg.get("enabled") is False or cfg.get("ligada") is False:
        return []
    if not words:
        return []

    max_chars = int(cfg.get("max_chars", rules["caption_max_chars"]))
    max_words = max(1, int(cfg.get("max_words", rules["caption_max_words"])))
    style = str(cfg.get("style", rules["caption_style"])).lower()
    default_y = int(cfg.get("y", rules["caption_y_default"]))
    base_font_px = int(cfg.get("font_px", rules["caption_font_px"]))

    extra_hide = [
        (float(x[0]), float(x[1]))
        for x in (cfg.get("hide_spans") or cfg.get("esconder") or [])
        if isinstance(x, (list, tuple)) and len(x) >= 2
    ]
    all_hidden = [*hidden_spans, *extra_hide]

    def is_visible(t: float) -> bool:
        return not any(a <= t < b for a, b in all_hidden)

    phrases: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    for w in words:
        if duration > 0 and w["start"] >= duration - 0.05:
            continue
        if not is_visible(w["start"]):
            if cur:
                phrases.append(cur)
                cur = []
            continue
        if cur and (w["start"] - cur[-1]["end"] > 0.6 or any(cur[-1]["end"] < c <= w["start"] for c in cut_points)):
            phrases.append(cur)
            cur = []
        cur.append(w)
        if w["text"][-1] in ",.?!…":
            phrases.append(cur)
            cur = []
    if cur:
        phrases.append(cur)

    chunks = [chunk for ph in phrases for chunk in _split_phrase_dp(ph, max_words, max_chars)]
    stops = sorted([*cut_points, *(x for ab in all_hidden for x in ab), *( [duration] if duration > 0 else [] )])

    def cue_window(idx: int) -> tuple[float, float]:
        c = chunks[idx]
        a = c[0]["start"]
        next_start = [chunks[idx + 1][0]["start"]] if idx + 1 < len(chunks) else []
        candidates = [x for x in stops if x > a + 0.05] + next_start
        limit = min(candidates) if candidates else (c[-1]["end"] + 0.12)
        b = min(c[-1]["end"] + 0.12, limit)
        return a, max(b, min(a + 0.35, limit))

    def can_join(x: list[dict[str, Any]], y: list[dict[str, Any]]) -> bool:
        return (
            y[0]["start"] - x[-1]["end"] <= 0.6
            and x[-1]["text"][-1] not in ".?!…"
            and not any(x[0]["start"] + 0.05 < p <= y[-1]["end"] for p in stops)
        )

    changed = True
    while changed:
        changed = False
        for i, c in enumerate(chunks):
            a, b = cue_window(i)
            if len(c) != 1 or (b - a) >= 0.30:
                continue
            cands: list[int] = []
            if i > 0 and can_join(chunks[i - 1], c):
                cands.append(i - 1)
            if i + 1 < len(chunks) and can_join(c, chunks[i + 1]):
                cands.append(i + 1)
            if not cands:
                continue
            j = min(cands, key=lambda idx: len(" ".join(x["text"] for x in chunks[idx])))
            chunks[j] = chunks[j] + c if j < i else c + chunks[j]
            del chunks[i]
            changed = True
            break

    left, safe_y_min, right, safe_y_max = rules["qa"]["safe_box"]
    caption = rules["caption"]
    safe_width = min(right - left, caption.get("safe_width_px", width - 2 * caption["margin_px"]))

    cues: list[dict[str, Any]] = []
    last_y: int | None = None
    for idx in range(len(chunks)):
        a, b = cue_window(idx)
        txt = " ".join(w["text"] for w in chunks[idx]).rstrip(",.")
        if style == "padrao":
            txt = txt.upper()
        # Ajuste automático de fonte para nunca invadir bordas laterais x < 140 ou x > 940
        fs = base_font_px
        est_w = len(txt) * fs * _FONT_CHAR_WIDTH_FACTOR
        if est_w > safe_width > 0:
            fs = max(caption["min_size_px"], int(fs * (safe_width / est_w)))
        h_cap = round(fs * 1.25)

        face = face_box_px(list(face_segments), a, width=width, height=height) if face_segments else None
        y_choices = ([last_y] if last_y is not None and abs(last_y - default_y) < 40 else []) + [
            default_y, *caption.get("alternate_y_px", []), safe_y_max - h_cap - 8
        ]
        chosen_y = default_y
        for cand_y in y_choices:
            cy = int(_clamp(cand_y, safe_y_min, safe_y_max - h_cap - 6))
            if face is None or not (cy < face["y1"] + 12 and face["y0"] - 12 < cy + h_cap):
                chosen_y = cy
                break
        else:
            chosen_y = int(_clamp(default_y, safe_y_min, safe_y_max - h_cap - 6))
        last_y = chosen_y

        cues.append(
            {
                "id": f"cap{len(cues)}",
                "texto": txt,
                "de": round(a, 3),
                "ate": round(max(a + 0.12, b), 3),
                "y": chosen_y,
                "font_px": fs,
                "style": style,
            }
        )
    return cues


def split_lock_windows(spec: dict[str, Any]) -> list[tuple[float, float, str]]:
    """Janelas em que a câmera deve ficar travada em 1.0x (splits e sobre_a_pessoa)."""
    windows: list[tuple[float, float, str]] = []
    for sc in spec.get("scenes", []):
        sid = str(sc.get("id", "scene"))
        s0 = float(sc.get("start", 0.0))
        s1 = float(sc.get("end", 0.0))
        stype = sc.get("type", "live_camera")
        if stype == "split_3_layer":
            dur_split = float(sc.get("split_duration_s", s1 - s0))
            windows.append((s0, min(s1, s0 + dur_split), sid))
        elif stype == "hook_25d" and (sc.get("broll_src") or sc.get("cutout_src")):
            dur_split = float(sc.get("split_duration_s", min(6.5, s1 - s0)))
            windows.append((s0, min(s1, s0 + dur_split), sid))
        elif sc.get("lock_camera") or sc.get("sobre_a_pessoa"):
            windows.append((s0, s1, sid))
    return windows


def build_camera_events(
    spec: dict[str, Any],
    rules: dict[str, Any],
    *,
    duration: float,
    cut_points: list[float],
    face_segments: list[dict[str, Any]],
    width: int = 1080,
    height: int = 1920,
) -> list[str]:
    """Gera comandos GSAP da `.camera` (resets em cortes/splits + zoom-ins sobre face_layout)."""
    lines: list[str] = []
    camera = rules["camera"]
    lock_wins = split_lock_windows(spec) if camera["lock_split"] else []
    cut_points = cut_points if camera["reset_on_cut"] else []
    resets = sorted({round(t, 3) for t in [*cut_points, *(w[0] for w in lock_wins)] if 0.02 < t < duration})
    for t_reset in resets:
        lines.append(f'tl.set(".camera",{{"x":0.0,"y":0.0,"scale":{camera["scale_from"]:.1f}}},{t_reset:g});')

    zooms = list(spec.get("zooms") or [])
    if not zooms and spec.get("auto_camera"):
        gap = max(camera["duration_s"], rules["zoom_min_gap_s"] + camera["auto_extra_gap_s"])
        t_cur = camera["auto_start_s"]
        while t_cur < duration - camera["duration_s"]:
            if not any(a - 0.3 <= t_cur <= b + 0.3 for a, b, _ in lock_wins):
                zooms.append({"t": round(t_cur, 3), "scale": float(rules["zoom_scale"])})
                t_cur += gap
            else:
                t_cur += 1.0

    for z in zooms:
        t = float(z.get("t", z.get("em", 0.0)))
        dur_z = float(z.get("duration", z.get("duracao", rules["zoom_in_duration_s"])))
        scale = float(z.get("scale", z.get("escala", rules["zoom_scale"])))
        ease = str(z.get("ease", rules["zoom_in_ease"]))
        tf = place_camera(face_segments, t + dur_z, scale, width=width, height=height)
        from_tf = {"x": 0.0, "y": 0.0, "scale": camera["scale_from"]}
        to_tf = {
            "x": float(z["x"]) if z.get("x") is not None else tf["x"],
            "y": float(z["y"]) if z.get("y") is not None else tf["y"],
            "scale": tf["scale"],
            "duration": round(dur_z, 3),
            "ease": ease,
            "immediateRender": False,
        }
        if z.get("volta"):
            to_tf.update(yoyo=True, repeat=1, duration=dur_z / 2)
        lines.append(
            f'tl.fromTo(".camera",{json.dumps(from_tf, separators=(",", ":"))},{json.dumps(to_tf, separators=(",", ":"))},{round(t, 3):g});'
        )
    return lines


def build_sfx_plan(
    settings: Settings,
    proj_dir: Path,
    hf_dir: Path,
    spec: dict[str, Any],
    duration: float,
) -> list[dict[str, Any]]:
    """Planeja e copia WAVs do Motion Pro/Woven para hf/assets/sfx/, retornando metadados <audio>."""
    events: list[dict[str, Any]] = []
    for ev in spec.get("sfx_events") or []:
        if isinstance(ev, dict):
            item = dict(ev)
            if "t" not in item and "em" in item:
                item["t"] = item["em"]
            if "t" in item:
                events.append(item)

    if spec.get("auto_sfx") and not events:
        for sc in spec.get("scenes", []):
            s0 = float(sc.get("start", 0.0))
            stype = sc.get("type", "live_camera")
            if stype == "split_3_layer" and s0 > 0.2:
                events.append({"t": round(s0, 3), "tipo": "whoosh", "nota": sc.get("id", "")})
            elif stype == "inline_tag":
                at = float(sc.get("at", 0.8))
                events.append({"t": round(s0 + at, 3), "tipo": "pop", "nota": sc.get("id", "")})
            elif stype == "bw_quote":
                punch = sc.get("punch") or {}
                if punch:
                    events.append({"t": round(s0 + float(punch.get("at", 1.0)), 3), "tipo": "impacto", "nota": sc.get("id", "")})
        end_card = spec.get("end_card") or {}
        if end_card.get("enabled"):
            hold_s = float(spec.get("hold_end_s", 0.0) or 0.0)
            card_s = float(end_card["seconds"])
            t_card = max(0.2, duration - card_s)
            events.append({"t": round(t_card, 3), "tipo": "whoosh", "nota": "end_card"})
            if t_card + 0.35 < duration:
                events.append({"t": round(t_card + 0.35, 3), "tipo": "pop", "nota": "end_card_cta"})

    if not events:
        return []

    vh = str(settings.vendor_helpers_dir)
    if vh not in sys.path:
        sys.path.insert(0, vh)
    import plano_sfx  # type: ignore

    # Garantir que bibliotecas de SFX apontem para vendor_helpers ou M8StudioData
    sfx_root = settings.vendor_helpers_dir / "assets" / "sfx"
    if not sfx_root.exists() and not settings.vendor_helpers_dir.exists():
        sfx_root = Path(plano_sfx.__file__).parent / "assets" / "sfx"
    if not sfx_root.exists():
        sfx_root = settings.library_dir / "sfx-trilhas"
    plano_sfx.WOVEN = sfx_root / "woven"
    plano_sfx.KIT = sfx_root

    modo = str(spec.get("sfx_mode") or "motion")
    espaco = float(spec.get("sfx_min_gap_s", 0.65))
    max_sons = spec.get("sfx_max_count")
    try:
        plano = plano_sfx.montar(events, duration, modo, int(max_sons) if max_sons is not None else None, espaco, True, 0.0)
    except plano_sfx.SfxError as exc:
        raise ValueError(f"Erro no plano de SFX: {exc}") from exc

    recipe_dir = proj_dir / "recipe"
    recipe_dir.mkdir(parents=True, exist_ok=True)
    (recipe_dir / "plano_sfx.json").write_text(json.dumps(plano, ensure_ascii=False, indent=2), encoding="utf-8")

    sfx_dst_dir = hf_dir / "assets" / "sfx"
    sfx_dst_dir.mkdir(parents=True, exist_ok=True)
    clips: list[dict[str, Any]] = []
    used_names: dict[str, Path] = {}
    licenses: list[str] = []
    for idx, s in enumerate(plano.get("sons") or []):
        src = Path(s["arquivo"])
        if not src.is_file():
            continue
        name = src.name
        if name in used_names and used_names[name] != src.resolve():
            name = f"{s.get('id', 'sfx').split(':')[0]}_{src.name}"
        used_names[name] = src.resolve()
        dst = sfx_dst_dir / name
        if not dst.exists() or dst.stat().st_size != src.stat().st_size:
            shutil.copy2(src, dst)
        lic_txt, lic_file = plano_sfx.licenca_do_som(src)
        licenses.append(f"{name}: {s.get('id')} · {lic_txt}")
        if lic_file is not None and lic_file.is_file():
            lic_dst = sfx_dst_dir / ("LICENCA-woven.md" if lic_file.parent == plano_sfx.WOVEN else f"licencas/{lic_file.name}")
            lic_dst.parent.mkdir(parents=True, exist_ok=True)
            if not lic_dst.exists():
                shutil.copy2(lic_file, lic_dst)

        clips.append(
            {
                "id": f"som{idx}",
                "src": f"assets/sfx/{name}",
                "start": round(float(s["inicio"]), 3),
                "duration": round(float(s["dur"]), 3),
                "media_start": round(float(s["offset"]), 4),
                "volume": round(float(s["volume"]), 3),
                "fade_out": round(float(s.get("fade_out", 0.0)), 3),
                "label": f"Som · {s.get('tipo', name)}" + (f" · {s['nota']}" if s.get("nota") else ""),
            }
        )
    if licenses:
        (sfx_dst_dir / "LICENCAS.txt").write_text("\n".join(sorted(set(licenses))) + "\n", encoding="utf-8")
    return clips


def get_project_words_payload(
    settings: Settings,
    project_id: str,
    *,
    start: float | None = None,
    end: float | None = None,
    source: str = "auto",
) -> dict[str, Any]:
    """Retorna palavras com timestamps (onda ou whisperx) e pontos de corte para planejamento enxuto."""
    proj = (settings.projects_dir / project_id).resolve()
    if not proj.is_dir():
        raise FileNotFoundError(f"Projeto não encontrado: {project_id}")

    onda_path = proj / "recipe" / "palavras_onda.json"
    wx_path = proj / "recipe" / "whisperx.json"
    mode = source.lower().strip()
    if mode not in ("auto", "onda", "whisperx"):
        raise ValueError(f"source inválido: {source!r}")

    used_source = ""
    raw_words: list[dict[str, Any]] = []
    if mode in ("auto", "onda") and onda_path.is_file():
        data = json.loads(onda_path.read_text(encoding="utf-8"))
        raw_words = [
            {
                "i": int(w.get("i", idx)),
                "text": str(w.get("text") or "").strip(),
                "start": round(float(w["start"]), 3),
                "end": round(float(w.get("end", w["start"])), 3),
                "como": w.get("como"),
            }
            for idx, w in enumerate(data.get("palavras") or [])
            if str(w.get("text") or "").strip()
        ]
        used_source = "onda"
    elif mode in ("auto", "whisperx") and wx_path.is_file():
        data = json.loads(wx_path.read_text(encoding="utf-8"))
        normed = normalize_words(data.get("words") or [w for seg in (data.get("segments") or []) for w in (seg.get("words") or [])])
        raw_words = [{"i": idx, **w} for idx, w in enumerate(normed)]
        used_source = "whisper"
    else:
        raise FileNotFoundError(f"Transcrição ({mode}) não encontrada em {proj / 'recipe'}")

    if start is not None:
        raw_words = [w for w in raw_words if float(w["end"]) >= float(start)]
    if end is not None:
        raw_words = [w for w in raw_words if float(w["start"]) <= float(end)]

    from media8_engine.wave_cutter import load_cut_points

    cuts = load_cut_points(proj)
    duration = 0.0
    for cand in (
        proj / "recipe" / "cut_timeline.json",
        proj / "derived" / "cut_timeline.json",
        proj / "derived" / "edit" / "cut_timeline.json",
    ):
        if cand.is_file():
            try:
                duration = float(json.loads(cand.read_text(encoding="utf-8")).get("duration") or 0.0)
                break
            except Exception:
                pass
    if duration <= 0 and raw_words:
        duration = float(raw_words[-1]["end"])

    return {
        "project_id": project_id,
        "source": used_source,
        "duration_s": round(duration, 3),
        "cuts": cuts,
        "words_count": len(raw_words),
        "words": raw_words,
    }


def list_sfx_library(settings: Settings) -> dict[str, Any]:
    """Lista tipos de SFX suportados por plano_sfx e trilhas em library/sfx-trilhas/."""
    vh = str(settings.vendor_helpers_dir)
    if vh not in sys.path:
        sys.path.insert(0, vh)
    import plano_sfx  # type: ignore

    sfx_root = settings.vendor_helpers_dir / "assets" / "sfx"
    if not sfx_root.exists():
        sfx_root = settings.library_dir / "sfx-trilhas"
    plano_sfx.WOVEN = sfx_root / "woven"
    plano_sfx.KIT = sfx_root

    sfx_types: list[dict[str, Any]] = []
    for tipo, info in plano_sfx.TIPOS.items():
        available = [s for s in info[1] if plano_sfx.resolver_som(s)]
        sfx_types.append(
            {
                "type": tipo,
                "description": info[0],
                "default_db": info[2],
                "align": info[3],
                "aliases": info[5],
                "sounds": available,
            }
        )

    soundtracks: list[dict[str, Any]] = []
    lib_sfx = settings.library_dir / "sfx-trilhas"
    if lib_sfx.is_dir():
        for p in sorted(lib_sfx.glob("*")):
            if p.is_file() and p.suffix.lower() in (".wav", ".mp3", ".m4a", ".flac") and p.name not in ("cash.wav", "click.wav", "coin.wav", "count.wav", "gears.wav", "keyboard.wav", "metal_hit.wav", "metal_riser.wav", "mouse_click.wav", "notification.wav", "pop.wav", "rise.wav", "snap.wav", "success.wav", "whoosh.wav"):
                soundtracks.append({"name": p.name, "path": str(p), "size_bytes": p.stat().st_size})

    return {
        "types_count": len(sfx_types),
        "sfx_types": sfx_types,
        "levels": {
            "destaque": -12.0,
            "medio": -15.0,
            "discreto": -18.0,
            "baixo": -20.0,
            "aliases": {"forte": "destaque", "alto": "destaque", "leve": "discreto", "suave": "discreto", "sutil": "discreto", "fraco": "discreto"},
        },
        "soundtracks": soundtracks,
    }

