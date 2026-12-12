"""Módulo qa-gate: mixagem de trilha (-14 LUFS), render GPU e portao.py com RapidOCR CUDA."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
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


def _finish(settings: Settings, project_id: str | None, data: dict, qa: dict, revision: int) -> dict:
    data.update(policy=qa, revision=revision)
    if project_id and data.get("folha") and Path(data["folha"]).is_file():
        proj_renders = settings.projects_dir / project_id / "renders" / "portao.png"
        if Path(data["folha"]).resolve() != proj_renders.resolve():
            proj_renders.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(data["folha"], proj_renders)
    return data


def run_portao_qa(settings: Settings, project_id: str | None, *, video_path: Path,
                  fps: float = 3.0, ajustar_volume: bool | None = None) -> dict[str, Any]:
    args, qa, revision = _portao_args(settings, project_id, video_path=video_path, fps=fps, ajustar_volume=ajustar_volume)
    proc = _run_helper(settings, "portao.py", args)
    if proc.returncode not in (0, 1):
        raise RuntimeError(f"portao.py retornou erro técnico: {(proc.stderr or proc.stdout)[-1500:]}")
    return _finish(settings, project_id, json.loads(proc.stdout.strip().splitlines()[-1]), qa, revision)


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
        return await asyncio.to_thread(_finish, self.settings, project_id, result, qa, revision)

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
