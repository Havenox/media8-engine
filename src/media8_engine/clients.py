"""Clientes HTTP para os serviços satélites (bgremover, whisperx, rea-video, hf-studio, hf-renderer)."""

from __future__ import annotations

from contextlib import AsyncExitStack
import asyncio
import hashlib
import json
import logging
import mimetypes
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

import httpx

from media8_engine import media_identity
from media8_engine.config import Settings
from media8_engine.gpu_lock import GpuLockManager
from media8_engine.job_queue import report_job_stage


_logger = logging.getLogger(__name__)
_PRODUCER_EVENT_LIMIT = 64
_PRODUCER_TIMINGS = (
    "compileOnlyMs", "browserProbeMs", "compileMs", "videoExtractMs", "audioProcessMs",
    "captureMs", "captureFrameMs", "captureSetupMs", "encodeMs", "encoderDrainWaitMs", "assembleMs",
)
_PRODUCER_EVENTS = frozenset({
    "compile", "browser_probe", "video_extract", "audio_process", "capture_disk",
    "capture_streaming", "encode", "encode_drain", "assemble", "file_server",
})


def _producer_performance(perf: dict[str, Any], *, requested_gpu: bool | None = None) -> dict[str, Any]:
    def numeric(source, keys):
        return {key: source[key] for key in keys if type(source.get(key)) in (int, float)}

    def stages(source):
        return numeric(source.get("stages") or {}, _PRODUCER_TIMINGS)

    def completed_events(source):
        return [
            {"stage": event["phase"], **numeric(event, ("durationMs", "wallMs", "elapsedMs", "chunk"))}
            for event in source[:_PRODUCER_EVENT_LIMIT]
            if isinstance(event, dict) and isinstance(event.get("phase"), str) and event["phase"] in _PRODUCER_EVENTS
            and type(event.get("durationMs")) in (int, float)
        ]

    chunks = [
        {
            **numeric(chunk, ("chunk", "wallMs", "frames", "avgMs")),
            **({"encoder": chunk["encoder"]} if isinstance(chunk.get("encoder"), dict) else {}),
            "stages_ms": stages(chunk),
            "events": completed_events(chunk.get("events") or []),
        }
        for chunk in perf.get("chunks") or []
        if isinstance(chunk, dict)
    ]
    chunk_codecs = [
        chunk.get("encoder", {}).get("codec")
        for chunk in perf.get("chunks") or []
        if isinstance(chunk, dict) and isinstance(chunk.get("encoder"), dict)
    ]
    unique_codecs: list[str] = []
    for codec in chunk_codecs:
        if isinstance(codec, str) and codec and codec not in unique_codecs:
            unique_codecs.append(codec)
    raw_encoder_used = perf.get("encoder_used")
    if isinstance(raw_encoder_used, str) and raw_encoder_used:
        encoder_used: str | None = raw_encoder_used
    elif unique_codecs:
        encoder_used = "+".join(unique_codecs)
    else:
        top_codec = (perf.get("encoder") or {}).get("codec") if isinstance(perf.get("encoder"), dict) else None
        encoder_used = top_codec if isinstance(top_codec, str) and top_codec else None

    if isinstance(perf.get("encoder_mismatch"), bool):
        encoder_mismatch = perf["encoder_mismatch"]
    else:
        encoder_mismatch = len(unique_codecs) > 1

    raw_fallback = perf.get("gpu_fallback_reason")
    if isinstance(raw_fallback, str) and raw_fallback:
        gpu_fallback_reason: str | None = raw_fallback
    elif requested_gpu is True:
        observed_codecs = unique_codecs or ([c for c in (encoder_used or "").split("+") if c])
        if any(c in ("libx264", "libx265") for c in observed_codecs):
            gpu_fallback_reason = "partial_chunk_cpu_fallback" if encoder_mismatch else "cpu_encoder_used_when_gpu_requested"
        else:
            gpu_fallback_reason = None
    else:
        gpu_fallback_reason = None

    events = (perf.get("observability") or {}).get("events") or []
    return {
        "stages_ms": stages(perf),
        "capture_ms": numeric(perf, ("captureAvgMs", "captureSeekAvgMs", "totalElapsedMs", "totalFrames")),
        "chunks": chunks,
        "encoder_used": encoder_used,
        "encoder_mismatch": encoder_mismatch,
        "gpu_fallback_reason": gpu_fallback_reason,
        "overlap_possible": ["capture_encode", "parallel_chunks"] if len(chunks) > 1 else ["capture_encode"],
        "events_scope": "first_chunk" if len(chunks) > 1 else "render",
        "events": completed_events(events),
    }


class DownloaderProxyError(Exception):
    """Propaga erro semântico do m8-media-downloader ao cliente HTTP/MCP."""

    def __init__(
        self,
        *,
        status_code: int,
        error_code: str,
        detail: str,
        retryable: bool = False,
        retry_after: str | None = None,
    ) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.error_code = error_code
        self.detail = detail
        self.retryable = retryable
        self.retry_after = retry_after


def _headers(api_key: str = "", bearer: str = "") -> dict[str, str]:
    h: dict[str, str] = {}
    if api_key.strip():
        h["X-API-Key"] = api_key.strip()
    if bearer.strip():
        h["Authorization"] = f"Bearer {bearer.strip()}"
    return h


async def probe_satellites(
    settings: Settings,
    *,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    targets = {
        "bgremover": (settings.bgr_url, {}),
        "whisperx": (settings.whisperx_url, {}),
        "rea_video": (settings.rea_video_url, {}),
        "hf_studio": (settings.hf_studio_health_url or settings.hf_studio_url, {}),
        "hf_renderer": (settings.hf_renderer_url, {}),
        "downloader": (settings.downloader_url, _headers(api_key=settings.downloader_api_key)),
        "voicebox": (settings.voicebox_url, _headers(api_key=settings.voicebox_api_key)),
    }

    async def _run(http: httpx.AsyncClient) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for name, (base, hdr) in targets.items():
            url = f"{base.rstrip('/')}/health"
            try:
                r = await http.get(url, headers=hdr, timeout=3.0)
                data = r.json() if "application/json" in r.headers.get("content-type", "") else {}
                out[name] = {
                    "reachable": r.is_success,
                    "status_code": r.status_code,
                    "url": base,
                    "gpu_name": data.get("gpu_name"),
                    "vram_free_mb": data.get("vram_free_mb"),
                    "worker_active": data.get("worker_active"),
                }
            except Exception as exc:
                out[name] = {"reachable": False, "url": base, "error": str(exc)[:140]}
        return out

    if client is not None:
        return await _run(client)
    async with httpx.AsyncClient(timeout=3.0) as tmp:
        return await _run(tmp)


class SatelliteProber:
    """Reutiliza um único httpx.AsyncClient com cache TTL anti-stampede (Plano 030 / OPT-03)."""

    def __init__(self, settings: Settings, *, client: httpx.AsyncClient | None = None) -> None:
        self._settings = settings
        self._client = client
        self._ttl = float(getattr(settings, "satellites_cache_ttl_sec", 12.0))
        self._lock = asyncio.Lock()
        self._cached: dict[str, Any] | None = None
        self._cached_at: float = 0.0

    async def probe(self, *, force_refresh: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        if not force_refresh and self._cached is not None and (now - self._cached_at) < self._ttl:
            return {k: dict(v) for k, v in self._cached.items()}
        async with self._lock:
            now = time.monotonic()
            if not force_refresh and self._cached is not None and (now - self._cached_at) < self._ttl:
                return {k: dict(v) for k, v in self._cached.items()}
            fresh = await probe_satellites(self._settings, client=self._client)
            self._cached = fresh
            self._cached_at = time.monotonic()
            return {k: dict(v) for k, v in fresh.items()}


async def transcribe_via_whisperx(
    settings: Settings,
    gpu_lock: GpuLockManager,
    *,
    server_path: Path,
    language: str = "pt",
    model: str = "large-v3-turbo",
    diarize: bool = False,
    align: bool = True,
) -> dict[str, Any]:
    payload = {
        "server_path": str(server_path),
        "language": language,
        "model": model,
        "diarize": diarize,
        "align": align,
        "vad_method": "silero",
    }
    headers = _headers(api_key=settings.whisperx_api_key)
    job_id: str | None = None
    async with gpu_lock.hold(owner="media8-engine", service="whisperx", operation=f"transcribe:{server_path.name}"):
        async with httpx.AsyncClient(timeout=900.0) as client:
            try:
                r = await client.post(
                    f"{settings.whisperx_url.rstrip('/')}/v1/transcribe-json?wait=true",
                    json=payload,
                    headers=headers,
                )
                r.raise_for_status()
                data = r.json()
                job_id = data.get("job_id")
                return data
            finally:
                if job_id:
                    try:
                        await client.delete(f"{settings.whisperx_url.rstrip('/')}/v1/jobs/{job_id}", headers=headers)
                    except Exception:
                        pass


class WhisperxSession:
    """Owns a revocable satellite session for the duration of a scheduler lease."""

    def __init__(self, settings: Settings) -> None:
        self.base = settings.whisperx_url.rstrip("/")
        self.headers = _headers(api_key=settings.whisperx_api_key)
        self.timeout_sec = settings.whisperx_transcription_timeout_sec
        self.session_id: str | None = None
        self.client: httpx.AsyncClient | None = None
        self.session_state = settings.state_dir / "whisperx-gpu-session.json"

    async def recover(self) -> None:
        if self.session_state.is_file():
            self.session_id = uuid.UUID(self.session_state.read_text(encoding="utf-8")).hex
            self.client = httpx.AsyncClient(timeout=15.0, headers=self.headers)
            await self.stop()

    async def _ensure_session(self) -> tuple[httpx.AsyncClient, dict[str, str]]:
        if self.client is None:
            self.session_id = uuid.uuid4().hex
            pending = self.session_state.with_suffix(".tmp")
            pending.write_text(self.session_id, encoding="utf-8")
            pending.replace(self.session_state)
            self.client = httpx.AsyncClient(timeout=15.0, headers=self.headers)
            opened = await self.client.post(f"{self.base}/v1/gpu-session/{self.session_id}")
            opened.raise_for_status()
        return self.client, {"X-GPU-Session": self.session_id}

    async def _poll_job(self, client: httpx.AsyncClient, job_id: str) -> dict[str, Any]:
        from .job_queue import current_job

        execution = current_job.get()
        if execution is not None:
            execution.record_remote_job(job_id)
        job_url = f"{self.base}/v1/jobs/{job_id}"
        previous_stage = None
        while True:
            response = await client.get(job_url)
            response.raise_for_status()
            job = response.json()
            stage = job.get("stage")
            if stage != previous_stage and stage in {"queued", "audio_prep", "asr_transcribe", "wav2vec2_align", "pyannote_diarize"}:
                report_job_stage(f"whisperx:{stage}")
                previous_stage = stage
            if job["status"] not in ("queued", "running"):
                break
            if execution is not None:
                execution.checkpoint()
            await asyncio.sleep(0.15)
        if job["status"] != "completed":
            raise RuntimeError(job.get("error") or "WhisperX não concluiu a transcrição")
        result = job["result"]
        try:
            deletion = await client.delete(job_url, timeout=2.0)
            result.setdefault("performance", {})["purge_deferred"] = not deletion.is_success
        except httpx.HTTPError:
            result.setdefault("performance", {})["purge_deferred"] = True
        return {"job_id": job_id, **result}

    async def transcribe(self, *, server_path: Path, language: str = "pt", model: str = "large-v3-turbo",
                         diarize: bool = False, align: bool = True) -> dict[str, Any]:
        client, headers = await self._ensure_session()
        payload = {"server_path": str(server_path), "language": language, "model": model,
                   "diarize": diarize, "align": align, "vad_method": "silero"}
        async with asyncio.timeout(self.timeout_sec):
            response = await client.post(f"{self.base}/v1/transcribe-json?wait=false", json=payload, headers=headers)
            response.raise_for_status()
            return await self._poll_job(client, response.json()["job_id"])

    async def transcribe_bytes(
        self,
        *,
        filename: str,
        audio_bytes: bytes,
        language: str | None = None,
        model: str = "large-v3-turbo",
        diarize: bool = False,
        align: bool = True,
    ) -> dict[str, Any]:
        import json as _json

        client, headers = await self._ensure_session()
        cfg_payload: dict[str, Any] = {
            "model": model,
            "diarize": diarize,
            "align": align,
            "vad_method": "silero",
        }
        if language and language.strip().lower() != "auto":
            cfg_payload["language"] = language.strip()
        async with asyncio.timeout(self.timeout_sec):
            response = await client.post(
                f"{self.base}/v1/transcribe?wait=false",
                data={"config": _json.dumps(cfg_payload)},
                files={"file": (filename or "audio.wav", audio_bytes, "application/octet-stream")},
                headers=headers,
                timeout=60.0,
            )
            response.raise_for_status()
            return await self._poll_job(client, response.json()["job_id"])

    async def stop(self) -> dict[str, Any]:
        if self.client is None:
            return {"worker_exited": True}
        response = await self.client.delete(f"{self.base}/v1/gpu-session/{self.session_id}", timeout=30.0)
        response.raise_for_status()
        evidence = response.json()
        if evidence.get("worker_exited") is not True:
            raise RuntimeError("WhisperX não confirmou encerramento do processo CUDA")
        self.session_state.unlink(missing_ok=True)
        await self.client.aclose()
        self.client = None
        self.session_id = None
        keys = ("worker_exited", "worker_exit_code", "satellite_drain_sec",
                "vram_free_before_mib", "vram_free_after_mib")
        return {key: evidence[key] for key in keys if key in evidence}


async def analyze_reference_via_rea(
    settings: Settings,
    gpu_lock: GpuLockManager,
    *,
    server_path: Path,
    lang: str = "en",
    ocr: bool = True,
    stems: bool = True,
    packaging: bool = True,
    refresh: bool = False,
) -> dict[str, Any]:
    from . import ref_profiles
    async with httpx.AsyncClient(timeout=900) as client:
        return await ref_profiles.collect(settings, gpu_lock, client, _headers(api_key=settings.rea_video_api_key),
            server_path, ref_profiles.options(settings, lang, ocr, stems, packaging), multipart=False, refresh=refresh)


async def cutout_via_bgremover(
    settings: Settings,
    gpu_lock: GpuLockManager,
    *,
    clip_path: Path,
    out_path: Path,
    window: tuple[float, float] | None = None,
    mode: str = "prompt",
    prompts: list[str] | None = None,
    exclude_prompts: list[str] | None = None,
    points: list[dict[str, Any]] | None = None,
    profile: str = "webm-alpha",
    project_id: str | None = None,
    feather_px: float | None = None,
    morph_close_px: int | None = None,
    fill_holes_max_area: int | None = None,
) -> dict[str, Any]:
    from .recipe import resolve_project
    mask = resolve_project(settings, project_id)["effective"].get("mask", {}) if project_id else {}
    resolved_prompts = prompts if prompts is not None else mask.get("keep", [])
    if exclude_prompts is None:
        exclude_prompts = mask.get("exclude", [])
    if feather_px is None:
        feather_px = mask.get("feather_px", 0)
    clip_cfg: dict[str, Any] = {
        "mode": mode,
        "prompts": resolved_prompts if mode == "prompt" else [],
        "exclude_prompts": exclude_prompts or [],
        "points": points or [],
        "feather_px": feather_px,
        "decontaminate": True,
    }
    if morph_close_px is not None:
        clip_cfg["morph_close_px"] = morph_close_px
    if fill_holes_max_area is not None:
        clip_cfg["fill_holes_max_area"] = fill_holes_max_area
    config_obj: dict[str, Any] = {
        "profile": profile,
        "concat": False,
        "output_name": out_path.name,
        "ephemeral": True,
        "clips": [clip_cfg],
    }

    source_sha = await asyncio.to_thread(media_identity.sha256_file, clip_path)
    source = {"sha256": source_sha, "window": list(window) if window else None}
    parameters = {key: value for key, value in config_obj.items() if key != "output_name"}
    cache_key = hashlib.sha256(json.dumps([source, parameters], sort_keys=True).encode()).hexdigest()
    own_meta = out_path.with_suffix(out_path.suffix + ".meta.json")
    candidates = [own_meta]
    if not out_path.exists():
        candidates.extend(meta for meta in sorted(out_path.parent.glob(f"*{out_path.suffix}.meta.json"))
                          if meta != own_meta)
    for meta_path in candidates:
        candidate = meta_path.with_suffix("").with_suffix("")
        if not candidate.is_file():
            continue
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if meta.get("cache_key") == cache_key and meta.get("stored_sha256") == await asyncio.to_thread(
                media_identity.sha256_file, candidate,
            ):
                return {**meta, "cached": True, "output": str(candidate)}
        except (OSError, ValueError):
            pass

    out_path.parent.mkdir(parents=True, exist_ok=True)
    async with AsyncExitStack() as stack:
        if window:
            from media8_engine.video_encode import cutout_window

            folder = stack.enter_context(tempfile.TemporaryDirectory(prefix=".cutout-", dir=out_path.parent))
            sliced = Path(folder) / f"{out_path.stem}.mp4"
            await cutout_window(settings, gpu_lock, clip_path, sliced, *window)
            clip_path = sliced
        return await _publish_cutout(
            settings, gpu_lock, clip_path, out_path, config_obj, project_id, cache_key, source,
        )


async def _publish_cutout(settings, gpu_lock, clip_path, out_path, config_obj, project_id, cache_key, source):
    clip_cfg = config_obj["clips"][0]
    headers = _headers(api_key=settings.bgr_api_key)
    if project_id:
        from . import visual_qa
        root = visual_qa.project(settings, project_id)
        key = f"{cache_key}-r{visual_qa.revision(root)}"
        audit = visual_qa.state(root)
        artifact = audit["artifacts"].get(key)
        if not artifact:
            artifact = await visual_qa.preview(settings,gpu_lock,root,clip_path,clip_cfg,headers,key)
        decision = audit["verdicts"].get(key,{})
        if decision.get("outcome") != "approved" or decision.get("sha256") != artifact["sha256"] or any(
            not (root/f["path"]).is_file() or visual_qa.sha(root/f["path"]) != f["sha256"] for f in artifact["files"].values()
        ):
            return {"status":"mask_review_required","artifact":artifact,"previous_output":str(out_path) if out_path.is_file() else None}
    job_id: str | None = None
    async with gpu_lock.hold(owner="media8-engine", service="background-remover", operation=f"cutout:{clip_path.name}"):
        async with httpx.AsyncClient(timeout=900.0) as client:
            try:
                with clip_path.open("rb") as f_bin:
                    content_type = mimetypes.guess_type(clip_path.name)[0] or "application/octet-stream"
                    files = {"files": (clip_path.name, f_bin, content_type)}
                    data = {"config": json.dumps(config_obj)}
                    r = await client.post(f"{settings.bgr_url.rstrip('/')}/v1/jobs", files=files, data=data, headers=headers)
                    r.raise_for_status()
                    job = r.json()
                job_id = job["job_id"]

                import asyncio

                final_status: dict[str, Any] = {}
                for _ in range(360):
                    sr = await client.get(f"{settings.bgr_url.rstrip('/')}/v1/jobs/{job_id}", headers=headers)
                    sr.raise_for_status()
                    final_status = sr.json()
                    if final_status["status"] == "completed":
                        break
                    if final_status["status"] in ("failed", "cancelled"):
                        raise RuntimeError(f"bgremover falhou: {final_status.get('error')}")
                    await asyncio.sleep(1.5)
                else:
                    raise TimeoutError(f"bgremover timeout para job {job_id}")

                dl = await client.get(f"{settings.bgr_url.rstrip('/')}/v1/jobs/{job_id}/download", headers=headers)
                dl.raise_for_status()
                if not dl.content:
                    raise RuntimeError("bgremover retornou um arquivo vazio")
                with tempfile.TemporaryDirectory(prefix=".cutout-result-", dir=out_path.parent) as directory:
                    tmp = Path(directory) / out_path.name
                    tmp.write_bytes(dl.content)
                    tmp.replace(out_path)
            finally:
                if job_id:
                    try:
                        await client.delete(f"{settings.bgr_url.rstrip('/')}/v1/jobs/{job_id}", headers=headers)
                    except Exception:
                        pass

    meta_payload = {
        "cached": False,
        "cache_key": cache_key,
        "source": source,
        "profile": config_obj["profile"],
        "parameters": clip_cfg,
        "stored_sha256": hashlib.sha256(dl.content).hexdigest(),
        "job_id": job_id,
        "output": str(out_path),
        "size_bytes": out_path.stat().st_size,
        "prompts_used": final_status.get("prompts_used"),
        "segmenter_used": final_status.get("segmenter_used"),
        "timings": final_status.get("timings"),
    }
    meta_path = out_path.with_suffix(out_path.suffix + ".meta.json")
    with tempfile.TemporaryDirectory(prefix=".cutout-meta-", dir=out_path.parent) as directory:
        temporary = Path(directory) / meta_path.name
        temporary.write_text(json.dumps(meta_payload, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(meta_path)
    return meta_payload


async def render_project_via_hf(
    settings: Settings,
    gpu_lock: GpuLockManager,
    *,
    project_hf_dir: Path,
    output_mp4: Path,
    quality: str = "delivery",
    fps: float | None = None,
    gpu: bool = True,
    render_profile: str | None = None,
    before_dispatch=None,
) -> dict[str, Any]:
    """Dispara render direto no hf-renderer (:9847) sob GPU Lock e salva em output_mp4 via streaming."""
    from .gsap_asset import validate_render

    validate_render(project_hf_dir)
    try:
        project_dir_arg = project_hf_dir.resolve().relative_to(settings.projects_dir.resolve()).as_posix()
    except ValueError:
        project_dir_arg = str(project_hf_dir)

    from .recipe import resolve_project
    if fps is None or render_profile is None:
        resolved = resolve_project(settings, project_hf_dir.parent.name)
        if fps is None:
            fps = resolved["effective"]["canvas"]["fps"]
        if render_profile is None:
            render_profile = resolved["render_profile"]
    is_heavy = render_profile == "webgl-heavy"
    execution_timeout = settings.scheduler_webgl_timeout_sec if is_heavy else 1800
    payload = {
        "projectDir": project_dir_arg,
        "format": "mp4",
        "quality": quality,
        "fps": fps,
        "gpu": gpu,
    }
    headers = _headers(bearer=settings.hf_renderer_token)
    headers["Content-Type"] = "application/json"

    output_mp4.parent.mkdir(parents=True, exist_ok=True)
    completed_evt: dict[str, Any] | None = None
    timings: dict[str, Any] = {}
    last_stage_ts = 0.0
    last_stage_pct = -1
    from .scheduler import ResourceScheduler
    lease_options = {"render_profile":render_profile} if isinstance(gpu_lock, ResourceScheduler) else {}
    async def capture():
        nonlocal completed_evt, last_stage_ts, last_stage_pct
        report_job_stage("hf_renderer:connecting")
        started = time.perf_counter()
        async with asyncio.timeout(execution_timeout), httpx.AsyncClient(timeout=execution_timeout) as client:
            async with client.stream(
                "POST",
                f"{settings.hf_renderer_url.rstrip('/')}/render/stream",
                json=payload,
                headers=headers,
            ) as resp:
                resp.raise_for_status()
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    raw = line[5:].strip()
                    if not raw:
                        continue
                    try:
                        evt = json.loads(raw)
                    except ValueError:
                        continue
                    etype = evt.get("type")
                    if etype == "progress":
                        pct = int(evt.get("progress") or 0)
                        now = time.monotonic()
                        if pct >= last_stage_pct + 5 or (now - last_stage_ts) >= 3.0:
                            frames = int(evt.get("framesRendered") or 0)
                            total_frames = int(evt.get("totalFrames") or 0)
                            stage_lbl = str(evt.get("stage") or "rendering")
                            if total_frames > 0:
                                report_job_stage(f"{stage_lbl}: {frames}/{total_frames} ({pct}%)")
                            else:
                                report_job_stage(f"{stage_lbl}: {pct}%")
                            last_stage_ts = now
                            last_stage_pct = pct
                    elif etype == "queued":
                        report_job_stage(f"hf_renderer:queued({evt.get('position', 0)})")
                    elif etype == "complete":
                        completed_evt = evt
                    elif etype == "error":
                        raise RuntimeError(evt.get("error") or "Erro no hf-renderer")

            if not completed_evt or not completed_evt.get("outputUrl"):
                raise RuntimeError("hf-renderer concluiu stream sem outputUrl")

            transfer_start = time.perf_counter()
            timings["stream_sec"] = transfer_start - started
            report_job_stage("hf_renderer:downloading")
            tmp = output_mp4.with_suffix(".part.mp4")
            try:
                async with client.stream(
                    "GET",
                    f"{settings.hf_renderer_url.rstrip('/')}{completed_evt['outputUrl']}",
                    headers=_headers(bearer=settings.hf_renderer_token),
                ) as dl:
                    dl.raise_for_status()
                    with tmp.open("wb") as fh:
                        async for chunk in dl.aiter_bytes(1 << 20):
                            if chunk:
                                fh.write(chunk)
                tmp.replace(output_mp4)
                timings["transfer_sec"] = time.perf_counter() - transfer_start
            except Exception:
                tmp.unlink(missing_ok=True)
                raise

    lease_start = time.perf_counter()
    async with gpu_lock.hold(owner="media8-engine", service="hf-renderer", operation=f"render:{project_hf_dir.parent.name}", **lease_options) as lease:
        timings["wait_sec"] = getattr(lease, "wait_sec", time.perf_counter() - lease_start)
        if before_dispatch is not None:
            await before_dispatch()
        # Manter a reserva durante o encerramento real do stream quando o chamador cancela.
        task=asyncio.create_task(capture())
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            await asyncio.shield(task)
            raise

    prod_perf = _producer_performance(completed_evt.get("perf") or {}, requested_gpu=gpu)
    if gpu and (prod_perf.get("gpu_fallback_reason") or prod_perf.get("encoder_mismatch")):
        _logger.warning(
            "Render %s concluido com fallback/mismatch de encoder (encoder_used=%s, encoder_mismatch=%s, gpu_fallback_reason=%s)",
            project_hf_dir.parent.name,
            prod_perf.get("encoder_used"),
            prod_perf.get("encoder_mismatch"),
            prod_perf.get("gpu_fallback_reason"),
        )

    return {
        "output_mp4": str(output_mp4),
        "size_bytes": output_mp4.stat().st_size,
        "perf": completed_evt.get("perf"),
        "performance": {"renderer": {**timings, **prod_perf}},
        "encoder_used": prod_perf.get("encoder_used"),
        "encoder_mismatch": prod_perf.get("encoder_mismatch"),
        "gpu_fallback_reason": prod_perf.get("gpu_fallback_reason"),
        "gpu": gpu,
    }


class CheckpointCaptureError(RuntimeError):
    """The renderer could not produce an eligible checkpoint artifact."""


async def capture_checkpoints_via_hf(settings, scheduler, *, project_hf_dir, composition_hash, plan, render_profile):
    from .gsap_asset import validate_render
    from .job_queue import current_job

    validate_render(project_hf_dir)
    path = project_hf_dir.resolve().relative_to(settings.projects_dir.resolve()).as_posix()
    base = f"{settings.hf_renderer_url.rstrip('/')}/checkpoints/{uuid.uuid4().hex}"
    headers = _headers(bearer=settings.hf_renderer_token)
    payload = {**plan, "projectDir": path, "composition_hash": composition_hash}
    timeout = settings.scheduler_webgl_timeout_sec if render_profile == "webgl-heavy" else 300
    async with scheduler.hold("media8-engine", "hf-renderer", "visual-checkpoints", render_profile=render_profile) as lease:
        async with httpx.AsyncClient(headers=headers, timeout=timeout) as client:
            started = time.perf_counter()
            execution = current_job.get()
            outgoing = asyncio.create_task(client.post(base, json=payload))
            try:
                while not outgoing.done():
                    if execution is not None:
                        execution.checkpoint()
                    await asyncio.wait({outgoing}, timeout=0.2)
                response = outgoing.result()
                if response.status_code == 404:
                    raise CheckpointCaptureError("renderer_checkpoint_route_unavailable")
                if response.status_code >= 500:
                    response.raise_for_status()
                try:
                    result = response.json()
                except ValueError as exc:
                    raise httpx.ProtocolError("Invalid checkpoint renderer response") from exc
                if not isinstance(result, dict) or result.get("worker_exited") is not True:
                    if response.is_success:
                        raise httpx.ProtocolError("Checkpoint renderer did not confirm worker exit")
                    raise CheckpointCaptureError("checkpoint_worker_unconfirmed")
                if not response.is_success:
                    raise CheckpointCaptureError("renderer_rejected_checkpoint_capture")
            except (httpx.HTTPError, asyncio.CancelledError) as exc:
                # Never release the lease just because the upload/response was lost.
                # The renderer cancellation endpoint waits for the worker and cleanup.
                async def drain():
                    while True:
                        try:
                            request = await client.delete(base)
                            if request.is_success and request.json().get("worker_exited") is True:
                                return
                        except (httpx.HTTPError, ValueError):
                            pass
                        await asyncio.sleep(1.0)
                cleanup = asyncio.create_task(drain())
                interrupted = isinstance(exc, asyncio.CancelledError)
                while not cleanup.done():
                    try:
                        await asyncio.shield(cleanup)
                    except asyncio.CancelledError:
                        interrupted = True
                cleanup.result()
                outgoing.cancel()
                await asyncio.gather(outgoing, return_exceptions=True)
                if interrupted:
                    raise asyncio.CancelledError from exc
                raise CheckpointCaptureError("checkpoint_transport_failure") from exc
            elapsed = time.perf_counter() - started
    if result.get("composition_hash") != composition_hash:
        raise CheckpointCaptureError("checkpoint_composition_hash_mismatch")
    perf = result.get("performance", {})
    perf.update(wait_sec=lease.wait_sec, http_sec=elapsed, worker_exited=True)
    return result


def _raise_downloader_error(resp: httpx.Response, raw_body: bytes | None = None) -> None:
    text = raw_body.decode("utf-8", errors="replace") if raw_body is not None else resp.text
    try:
        payload = json.loads(text)
    except Exception:
        payload = {}
    raise DownloaderProxyError(
        status_code=resp.status_code,
        error_code=str(payload.get("error_code") or f"HTTP_{resp.status_code}"),
        detail=str(payload.get("detail") or text[:300] or f"Downloader HTTP {resp.status_code}"),
        retryable=bool(payload.get("retryable", False)),
        retry_after=resp.headers.get("retry-after"),
    )


def _downloader_options(max_height, max_resolution, normalize_mode) -> dict[str, Any]:
    return {key: value for key, value in {
        "max_height": max_height, "max_resolution": max_resolution, "normalize_mode": normalize_mode,
    }.items() if value is not None}


async def inspect_url_via_downloader(
    settings: Settings, *, url: str, max_height: int | None = None,
    max_resolution: str | None = None, normalize_mode: str | None = None,
) -> dict[str, Any]:
    headers = _headers(api_key=settings.downloader_api_key)
    try:
        async with httpx.AsyncClient(timeout=90.0) as client:
            r = await client.post(
                f"{settings.downloader_url.rstrip('/')}/v1/inspect",
                json={"url": url, **_downloader_options(max_height, max_resolution, normalize_mode)},
                headers=headers,
            )
            if not r.is_success:
                _raise_downloader_error(r)
            return r.json()
    except DownloaderProxyError:
        raise
    except httpx.HTTPError as exc:
        raise DownloaderProxyError(
            status_code=503,
            error_code="DOWNLOADER_UNAVAILABLE",
            detail=f"m8-media-downloader indisponível: {exc}",
            retryable=True,
        ) from exc


async def open_downloader_stream(
    settings: Settings,
    *,
    url: str,
    max_height: int | None = None,
    normalize_h264: bool = True,
    max_resolution: str | None = None,
    normalize_mode: str | None = None,
) -> tuple[AsyncExitStack, httpx.Response]:
    """Abre stream no m8-media-downloader validando status antes de iniciar repasse."""
    headers = _headers(api_key=settings.downloader_api_key)
    payload = {"url": url, "normalize_h264": normalize_h264,
               **_downloader_options(max_height, max_resolution, normalize_mode)}

    stack = AsyncExitStack()
    try:
        timeout = httpx.Timeout(connect=10.0, read=settings.downloader_read_timeout_sec, write=30.0, pool=10.0)
        client = await stack.enter_async_context(httpx.AsyncClient(timeout=timeout))
        resp = await stack.enter_async_context(
            client.stream("POST", f"{settings.downloader_url.rstrip('/')}/v1/download", json=payload, headers=headers)
        )
        if not resp.is_success:
            body = await resp.aread()
            _raise_downloader_error(resp, body)
        return stack, resp
    except DownloaderProxyError:
        await stack.aclose()
        raise
    except httpx.HTTPError as exc:
        await stack.aclose()
        raise DownloaderProxyError(
            status_code=503,
            error_code="DOWNLOADER_UNAVAILABLE",
            detail=f"m8-media-downloader indisponível: {exc}",
            retryable=True,
        ) from exc
    except BaseException:
        await stack.aclose()
        raise


async def analyze_file_via_rea(
    settings: Settings,
    gpu_lock: GpuLockManager,
    *,
    file_path: Path,
    lang: str = "en",
    ocr: bool = True,
    stems: bool = True,
    packaging: bool = True,
    pub: dict | None = None,
    variant: dict | None = None,
    refresh: bool = False,
) -> dict[str, Any]:
    from . import ref_profiles
    async with httpx.AsyncClient(timeout=900) as client:
        return await ref_profiles.collect(settings, gpu_lock, client, _headers(api_key=settings.rea_video_api_key),
            file_path, ref_profiles.options(settings, lang, ocr, stems, packaging), multipart=True,
            pub=pub, variant=variant, refresh=refresh)
