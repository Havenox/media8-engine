"""Módulo qa-gate: mixagem de trilha (-14 LUFS), render GPU e portao.py com RapidOCR CUDA."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from media8_engine.config import Settings


def _run_helper(settings: Settings, script: str, args: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(settings.vendor_helpers_dir / script), *args],
        cwd=str(cwd) if cwd else None,
        env=_helper_env(settings),
        capture_output=True,
        text=True,
    )


def _helper_env(settings: Settings) -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = f"{settings.vendor_helpers_dir}{os.pathsep}{env.get('PYTHONPATH', '')}"
    env["MEDIA8_USE_NVENC"] = "1" if settings.media8_use_nvenc else "0"
    return env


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


def _validate_delivery(path: Path, *, require_audio: bool = False) -> None:
    from .asset_curator import _ffprobe

    info = _ffprobe(path)
    codecs = {stream.get("codec_type") for stream in info.get("streams", [])}
    if not path.is_file() or "video" not in codecs or float(info.get("format", {}).get("duration") or 0) <= 0:
        raise RuntimeError(f"Render sem vídeo válido: {path.name}")
    if require_audio and "audio" not in codecs:
        raise RuntimeError(f"Render mixado sem áudio: {path.name}")


async def publish_render(
    settings: Settings, gpu_lock, project_id: str, *, output_name: str,
    track_path: Path | None = None, retain_intermediate: bool = False, **render_options,
) -> tuple[dict, Path, float]:
    from . import clients, transfer

    filename = transfer.sanitize_filename(output_name)
    project = settings.projects_dir / project_id
    renders = project / "renders"
    renders.mkdir(parents=True, exist_ok=True)
    final = renders / filename
    with tempfile.TemporaryDirectory(prefix=".render-", dir=renders) as directory:
        stage = Path(directory)
        raw = stage / "render.mp4"
        result = await clients.render_project_via_hf(
            settings, gpu_lock, project_hf_dir=project / "hf", output_mp4=raw, **render_options,
        )
        started = time.perf_counter()
        output = raw
        if track_path is not None:
            output = stage / "mixed.mp4"
            mix = asyncio.create_task(asyncio.to_thread(
                mix_soundtrack, settings, project_id, input_video=raw, track_path=track_path, output_video=output,
            ))
            try:
                await asyncio.shield(mix)
            except asyncio.CancelledError:
                await asyncio.shield(mix)
                raise
        await asyncio.to_thread(_validate_delivery, output, require_audio=track_path is not None)
        output.replace(final)
        result["output_mp4"] = str(final)
        if track_path is not None and retain_intermediate:
            retained = renders / f"raw_{filename}"
            raw.replace(retained)
            result["output_mp4"] = str(retained)
            result["retained_intermediate"] = retained.relative_to(project).as_posix()
        return result, final, time.perf_counter() - started


def _portao_args(
    settings: Settings,
    project_id: str | None,
    *,
    video_path: Path,
    fps: float = 3.0,
    ajustar_volume: bool | None = None,
) -> tuple[list[str], dict, int]:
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
    return args, qa, resolved["revision"]


def run_portao_qa(settings: Settings, project_id: str | None, *, video_path: Path,
                  fps: float = 3.0, ajustar_volume: bool | None = None) -> dict[str, Any]:
    args, qa, revision = _portao_args(settings, project_id, video_path=video_path, fps=fps, ajustar_volume=ajustar_volume)
    proc = _run_helper(settings, "portao.py", args)
    if proc.returncode not in (0, 1):
        raise RuntimeError(f"portao.py retornou erro técnico: {(proc.stderr or proc.stdout)[-1500:]}")
    return {**json.loads(proc.stdout.strip().splitlines()[-1]), "policy": qa, "revision": revision}


class PortaoWorker:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.process: asyncio.subprocess.Process | None = None
        self.workdir: tempfile.TemporaryDirectory | None = None

    async def run(self, project_id: str | None, *, video_path: Path, fps: float = 3.0,
                  ajustar_volume: bool | None = None) -> dict[str, Any]:
        args, qa, revision = await asyncio.to_thread(
            _portao_args, self.settings, project_id, video_path=video_path, fps=fps, ajustar_volume=ajustar_volume,
        )
        startup = {"cold_start": self.process is None}
        if self.process is None:
            started = time.perf_counter()
            env = _helper_env(self.settings)
            cache = self.settings.state_dir / "ocr-cuda-cache"
            cache.mkdir(mode=0o700, parents=True, exist_ok=True)
            env["CUDA_CACHE_PATH"] = str(cache)
            env["CUDA_CACHE_MAXSIZE"] = str(self.settings.qa_cuda_cache_max_mb * 1024 * 1024)
            self.workdir = tempfile.TemporaryDirectory(prefix="media8-portao-")
            env["TMPDIR"] = self.workdir.name
            self.process = await asyncio.create_subprocess_exec(
                sys.executable, str(self.settings.vendor_helpers_dir / "portao_worker.py"),
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                env=env, limit=16 * 1024 * 1024,
                start_new_session=os.name == "posix",
            )
            async with asyncio.timeout(30):
                ready = json.loads(await self.process.stdout.readline())
            if ready.get("ready") is not True:
                raise RuntimeError("Worker OCR não inicializou")
            startup.update(process_ready_sec=time.perf_counter() - started, import_sec=ready["import_sec"])
        async with asyncio.timeout(self.settings.qa_worker_timeout_sec):
            self.process.stdin.write(json.dumps(args).encode("utf-8") + b"\n")
            await self.process.stdin.drain()
            response = json.loads(await self.process.stdout.readline())
        if response.get("result") is None:
            raise RuntimeError(f"portao.py retornou erro técnico: {response.get('error')}")
        result = response["result"]
        if "performance" in result:
            result["performance"]["portao"]["worker"] = startup
        return {**result, "policy": qa, "revision": revision}

    async def stop(self) -> dict[str, Any]:
        process = self.process
        if process is None:
            if self.workdir is not None:
                self.workdir.cleanup()
                self.workdir = None
            return {"worker_exited": True}
        if process.returncode is None:
            process.stdin.close()
            try:
                async with asyncio.timeout(3):
                    # Drain obsolete replies if the engine timed out receiving one.
                    await process.communicate()
            except TimeoutError:
                if process.returncode is None:
                    if os.name == "posix":
                        os.killpg(process.pid, signal.SIGKILL)
                    else:
                        process.kill()
                await process.communicate()
        if process.returncode is None:
            raise RuntimeError("Saída do worker OCR não confirmada")
        self.process = None
        if self.workdir is not None:
            self.workdir.cleanup()
            self.workdir = None
        return {"worker_exited": True, "worker_exit_code": process.returncode}
