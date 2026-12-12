"""Módulo wave-cutter: noise_check, corte na onda (<0,25s), render NVENC (-g 12), grade e face_layout."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from media8_engine.config import Settings


def _run_helper(settings: Settings, script: str, args: list[str], cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["PYTHONPATH"] = f"{settings.vendor_helpers_dir}:{env.get('PYTHONPATH', '')}"
    env["MEDIA8_USE_NVENC"] = "1" if settings.media8_use_nvenc else "0"
    cmd = [sys.executable, str(settings.vendor_helpers_dir / script), *args]
    proc = subprocess.run(cmd, cwd=str(cwd) if cwd else None, env=env, capture_output=True, text=True)
    if check and proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "")[-2000:]
        raise RuntimeError(f"{script} falhou ({proc.returncode}): {tail}")
    return proc


CANONICAL_CUT = "hf/assets/cut.mp4"
LEGACY_CUT = "derived/cut.mp4"


def resolve_cut_source(proj: Path, source_rel: str = CANONICAL_CUT) -> Path:
    if Path(source_rel).as_posix() in (CANONICAL_CUT, LEGACY_CUT):
        canonical = proj / CANONICAL_CUT
        if canonical.is_file() or not (proj / LEGACY_CUT).is_file():
            return canonical.resolve()
        return (proj / LEGACY_CUT).resolve()
    return (proj / source_rel).resolve()


def init_project_skeleton(settings: Settings, project_id: str) -> Path:
    proj = settings.projects_dir / project_id
    for sub in ("inbox", "derived", "derived/edit", "recipe", "hf", "hf/assets", "hf/compositions/cenas", "renders"):
        (proj / sub).mkdir(parents=True, exist_ok=True)
    return proj


def run_noise_check(settings: Settings, project_id: str, target_rel: str | None = None) -> dict[str, Any]:
    proj = settings.projects_dir / project_id
    target = (proj / target_rel).resolve() if target_rel else (proj / "inbox")
    if not target.exists():
        raise FileNotFoundError(f"Caminho não encontrado: {target}")
    edit_dir = proj / "derived" / "edit"
    edit_dir.mkdir(parents=True, exist_ok=True)
    proc = _run_helper(settings, "noise_check.py", [str(target), "--edit-dir", str(edit_dir), "--json"])
    return json.loads(proc.stdout)


def _check_breaths(settings: Settings, cut_out: Path, silence_s: float) -> list[dict[str, float]]:
    if str(settings.vendor_helpers_dir) not in sys.path:
        sys.path.insert(0, str(settings.vendor_helpers_dir))
    import corte_por_onda as onda  # type: ignore
    import respiros  # type: ignore

    db = onda.envelope(cut_out, None)
    th = onda.threshold(db)
    spans = respiros.find(db, th, silence_s)
    return [{"start": round(a, 3), "end": round(b, 3), "duration": round(b - a, 3)} for a, b in spans]


def run_wave_cut(
    settings: Settings,
    project_id: str,
    edl_manual: dict[str, Any],
    *,
    grade: str | None = None,
    limiar: float | None = None,
    crf: int = 18,
    fps: float | None = None,
) -> dict[str, Any]:
    """Executa corte_por_onda -> render_cut (h264_nvenc -g 12) -> face_layout -> respiros."""
    proj = init_project_skeleton(settings, project_id)
    edit_dir = proj / "derived" / "edit"

    from .recipe import resolve_project
    effective = resolve_project(settings, project_id)["effective"]
    if grade is None:
        grade = effective.get("grade", {}).get("preset", "none")
    if fps is None:
        fps = effective["canvas"]["fps"]
    edl_manual_payload = dict(edl_manual)
    resolved_sources: dict[str, str] = {}
    for k, raw_p in (edl_manual_payload.get("sources") or {}).items():
        cand = Path(str(raw_p))
        if not cand.is_absolute():
            if (proj / cand).exists():
                cand = (proj / cand).resolve()
            elif (proj / "inbox" / cand).exists():
                cand = (proj / "inbox" / cand).resolve()
            else:
                cand = (edit_dir / cand).resolve()
        resolved_sources[k] = str(cand)
    if resolved_sources:
        edl_manual_payload["sources"] = resolved_sources

    if grade and "grade" not in edl_manual_payload:
        edl_manual_payload["grade"] = grade
    edl_manual_payload.setdefault("fps", fps)
    edl_manual_payload.setdefault("crf", crf)

    edl_manual_edit = edit_dir / "edl_manual.json"
    edl_manual_edit.write_text(json.dumps(edl_manual_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    shutil.copy2(edl_manual_edit, proj / "recipe" / "edl_manual.json")

    edl_edit = edit_dir / "edl.json"
    args_onda = [str(edl_manual_edit), "-o", str(edl_edit)]
    if limiar is not None:
        args_onda += ["--limiar", str(limiar)]
    proc_onda = _run_helper(settings, "corte_por_onda.py", args_onda, cwd=proj)
    shutil.copy2(edl_edit, proj / "recipe" / "edl.json")

    cut_out = proj / CANONICAL_CUT
    _run_helper(
        settings,
        "render_cut.py",
        [str(edl_edit), "-o", str(cut_out), "--timeline", str(edit_dir / "cut_timeline.json")],
        cwd=proj,
    )

    timeline = edit_dir / "cut_timeline.json"
    if timeline.is_file():
        shutil.copy2(timeline, proj / "recipe" / "cut_timeline.json")

    face_out: dict[str, Any] = {}
    proc_face = _run_helper(
        settings,
        "face_layout.py",
        ["--edit-dir", str(edit_dir), "--video", str(cut_out), "--force", "--json"],
        cwd=proj,
        check=False,
    )
    if proc_face.returncode == 0 and proc_face.stdout.strip():
        face_out = json.loads(proc_face.stdout)
        fl_file = edit_dir / "face_layout.json"
        if fl_file.is_file():
            shutil.copy2(fl_file, proj / "recipe" / "face_layout.json")

    breaths = _check_breaths(settings, cut_out, effective["qa"]["silence_s"])

    return {
        "project_id": project_id,
        "cut_mp4": str(cut_out),
        "hf_cut_mp4": str(cut_out),
        "stored_path": CANONICAL_CUT,
        "size_mb": round(cut_out.stat().st_size / (1024 * 1024), 2),
        "nvenc": settings.media8_use_nvenc,
        "onda_log": proc_onda.stdout.strip()[-1000:],
        "face_recommended": face_out.get("recommended"),
        "breaths_ge_025s": breaths,
        "cut_ok": len(breaths) == 0,
    }


def _extract_raw_words(payload: dict[str, Any]) -> list[dict[str, Any]]:
    raw = payload.get("words")
    if not raw and isinstance(payload.get("segments"), list):
        raw = [w for seg in payload["segments"] for w in (seg.get("words") or [])]
    out: list[dict[str, Any]] = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        txt = str(item.get("text") or item.get("word") or item.get("texto") or "").strip()
        if not txt:
            continue
        t0 = item.get("start", item.get("t"))
        if t0 is None:
            continue
        t1 = item.get("end", item.get("fim", float(t0) + 0.08))
        out.append({"text": txt, "start": float(t0), "end": max(float(t0) + 0.05, float(t1))})
    return out


def run_word_wave_align(
    settings: Settings,
    project_id: str,
    *,
    source_rel: str = CANONICAL_CUT,
    transcript_rel: str = "recipe/whisperx.json",
) -> dict[str, Any]:
    """Mede o início real de cada palavra na onda do áudio e grava recipe/palavras_onda.json."""
    proj = settings.projects_dir / project_id
    video = resolve_cut_source(proj, source_rel)
    transcript = (proj / transcript_rel).resolve()
    if not video.is_file():
        raise FileNotFoundError(f"Vídeo não encontrado para alinhamento na onda: {video}")
    if not transcript.is_file():
        raise FileNotFoundError(f"Transcrição não encontrada: {transcript}")

    raw_data = json.loads(transcript.read_text(encoding="utf-8"))
    words = _extract_raw_words(raw_data if isinstance(raw_data, dict) else {})
    if not words:
        raise ValueError(f"Transcrição {transcript.name} não possui palavras com timestamps.")

    if str(settings.vendor_helpers_dir) not in sys.path:
        sys.path.insert(0, str(settings.vendor_helpers_dir))
    import corte_por_onda as onda  # type: ignore
    import palavras_na_onda as pno  # type: ignore

    db = onda.envelope(video, None)
    th = float(onda.threshold(db))
    measured = pno.medir_palavras(db, th, words)

    out_payload = {
        "video": str(video),
        "transcricao": str(transcript),
        "limiar_db": round(th, 2),
        "palavras": measured,
    }
    recipe_out = proj / "recipe" / "palavras_onda.json"
    recipe_out.parent.mkdir(parents=True, exist_ok=True)
    recipe_out.write_text(json.dumps(out_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    edit_out = proj / "derived" / "edit" / "palavras_onda.json"
    edit_out.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(recipe_out, edit_out)

    moved = sum(1 for item in measured if abs(float(item.get("dif", 0.0))) >= 0.05)
    return {
        "project_id": project_id,
        "saved_to": str(recipe_out),
        "limiar_db": round(th, 2),
        "words_count": len(measured),
        "moved_ge_005s": moved,
    }


def load_cut_points(proj_dir: Path) -> list[float]:
    """Lê os instantes de corte (início dos segmentos >= 1) de cut_timeline.json."""
    for cand in (
        proj_dir / "recipe" / "cut_timeline.json",
        proj_dir / "derived" / "cut_timeline.json",
        proj_dir / "derived" / "edit" / "cut_timeline.json",
    ):
        if cand.is_file():
            try:
                data = json.loads(cand.read_text(encoding="utf-8"))
                segs = data.get("segments") or []
                return sorted(
                    round(float(seg["out_start"]), 3)
                    for seg in segs[1:]
                    if isinstance(seg, dict) and seg.get("out_start") is not None and float(seg["out_start"]) > 0.02
                )
            except Exception:
                return []
    return []
