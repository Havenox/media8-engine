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


def init_project_skeleton(settings: Settings, project_id: str) -> Path:
    proj = settings.projects_dir / project_id
    for sub in ("inbox", "derived", "derived/edit", "derived/cutouts", "derived/brolls", "recipe", "hf", "hf/assets", "hf/compositions/cenas", "renders"):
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


def _check_breaths(settings: Settings, cut_out: Path) -> list[dict[str, float]]:
    if str(settings.vendor_helpers_dir) not in sys.path:
        sys.path.insert(0, str(settings.vendor_helpers_dir))
    import corte_por_onda as onda  # type: ignore
    import respiros  # type: ignore

    db = onda.envelope(cut_out, None)
    th = onda.threshold(db)
    spans = respiros.find(db, th, respiros.MIN_S)
    return [{"start": round(a, 3), "end": round(b, 3), "duration": round(b - a, 3)} for a, b in spans]


def run_wave_cut(
    settings: Settings,
    project_id: str,
    edl_manual: dict[str, Any],
    *,
    grade: str = "natural",
    limiar: float | None = None,
    crf: int = 18,
    fps: int = 30,
) -> dict[str, Any]:
    """Executa corte_por_onda -> render_cut (h264_nvenc -g 12) -> face_layout -> respiros."""
    proj = init_project_skeleton(settings, project_id)
    edit_dir = proj / "derived" / "edit"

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

    cut_out = proj / "derived" / "cut.mp4"
    _run_helper(
        settings,
        "render_cut.py",
        [str(edl_edit), "-o", str(cut_out)],
        cwd=proj,
    )

    hf_cut = proj / "hf" / "assets" / "cut.mp4"
    hf_cut.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(cut_out, hf_cut)

    tl_src = edit_dir / "cut_timeline.json"
    if tl_src.is_file():
        shutil.copy2(tl_src, proj / "recipe" / "cut_timeline.json")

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

    breaths = _check_breaths(settings, cut_out)

    return {
        "project_id": project_id,
        "cut_mp4": str(cut_out),
        "hf_cut_mp4": str(hf_cut),
        "size_mb": round(cut_out.stat().st_size / (1024 * 1024), 2),
        "nvenc": settings.media8_use_nvenc,
        "onda_log": proc_onda.stdout.strip()[-1000:],
        "face_recommended": face_out.get("recommended"),
        "breaths_ge_025s": breaths,
        "cut_ok": len(breaths) == 0,
    }
