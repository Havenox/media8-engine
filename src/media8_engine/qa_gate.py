"""Módulo qa-gate: mixagem de trilha (-14 LUFS), render GPU e portao.py com RapidOCR CUDA."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from media8_engine.config import Settings


def _run_helper(settings: Settings, script: str, args: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["PYTHONPATH"] = f"{settings.vendor_helpers_dir}:{env.get('PYTHONPATH', '')}"
    env["MEDIA8_USE_NVENC"] = "1" if settings.media8_use_nvenc else "0"
    return subprocess.run(
        [sys.executable, str(settings.vendor_helpers_dir / script), *args],
        cwd=str(cwd) if cwd else None,
        env=env,
        capture_output=True,
        text=True,
    )


def mix_soundtrack(
    settings: Settings,
    project_id: str,
    *,
    input_video: Path,
    track_path: Path,
    output_video: Path,
    abaixo_da_voz: float = 22.0,
    duck: float = 8.0,
    fade_fim: float = 1.5,
) -> dict[str, Any]:
    proj = settings.projects_dir / project_id
    output_video.parent.mkdir(parents=True, exist_ok=True)
    proc = _run_helper(
        settings,
        "mixar_trilha.py",
        [
            "--video", str(input_video),
            "--trilha", str(track_path),
            "--abaixo-da-voz", str(abaixo_da_voz),
            "--duck", str(duck),
            "--fade-fim", str(fade_fim),
            "--saida", str(output_video),
        ],
        cwd=proj,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"mixar_trilha falhou: {(proc.stderr or proc.stdout)[-1500:]}")
    return {
        "project_id": project_id,
        "output_video": str(output_video),
        "log": (proc.stdout or "").strip()[-1000:],
    }


def run_portao_qa(
    settings: Settings,
    project_id: str | None,
    *,
    video_path: Path,
    fps: float = 3.0,
    ajustar_volume: bool | None = None,
) -> dict[str, Any]:
    if not video_path.is_file():
        raise FileNotFoundError(f"Vídeo não encontrado para QA: {video_path}")

    args = [str(video_path), "--fps", str(fps), "--json"]
    from .recipe import resolve_project
    from .edit_presets import resolve
    resolved = resolve_project(settings, project_id) if project_id else resolve(settings.library_dir, "standalone")
    effective = resolved["effective"]
    qa = dict(effective["qa"])
    if ajustar_volume is not None:
        qa["normalize"] = ajustar_volume
    args += ["--policy", json.dumps({"qa": qa, "canvas": effective["canvas"]})]
    if project_id:
        proj_hf = settings.projects_dir / project_id / "hf"
        if proj_hf.is_dir():
            args += ["--projeto", str(proj_hf)]
            folha = settings.projects_dir / project_id / "renders" / "portao.png"
            folha.parent.mkdir(parents=True, exist_ok=True)
            args += ["--folha", str(folha)]
    if qa["normalize"]:
        args.append("--ajustar-volume")

    proc = _run_helper(settings, "portao.py", args)
    if proc.returncode == 2:
        raise RuntimeError(f"portao.py retornou erro técnico: {(proc.stderr or proc.stdout)[-1500:]}")

    data = json.loads(proc.stdout.strip().splitlines()[-1])
    data.update(policy=qa, revision=resolved["revision"])
    if project_id and data.get("folha") and Path(data["folha"]).is_file():
        proj_renders = settings.projects_dir / project_id / "renders" / "portao.png"
        if Path(data["folha"]).resolve() != proj_renders.resolve():
            proj_renders.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(data["folha"], proj_renders)
    return data
