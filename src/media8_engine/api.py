"""API HTTP FastAPI + Gateway MCP em :8780 do media8-engine."""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Awaitable, Callable, Literal

import httpx

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Query, Request, UploadFile, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.routing import APIRoute
from starlette.datastructures import UploadFile as StarletteUploadFile

from media8_engine import media_portaria
from media8_engine import (
    __version__,
    ENGINE_VERSION,
    MIN_CLIENT_VERSION,
    asset_curator,
    asset_library,
    brand_kits,
    edit_events,
    edit_presets,
    overlay_profiles,
    skill_registry,
    ref_profiles,
    camera_captions,
    clients,
    media_staging,
    qa_gate,
    rea_series,
    render_approval,
    scene_builder,
    storage_manager,
    transfer,
    url_ingest,
    visual_qa,
    wave_cutter,
)
from media8_engine.config import Settings, get_settings
from media8_engine.gpu_lock import GpuObserverClient, inspect_gpu_async, inspect_runtime_caps
from media8_engine.job_queue import EngineJobQueue, JobRequest
from media8_engine.mcp_gateway import create_mcp_server
from media8_engine.drive_api import guide_legacy
from media8_engine.drive_ingest import DriveIngestion, IngestRequest as DriveIngestRequest, ScanRequest as DriveScanRequest
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from media8_engine.resident_gpu import ResidentGpuLane
from media8_engine.scheduler import ResourceScheduler
from media8_engine.storage_format import StorageIntegrityError
from media8_engine.storage_guard import StorageConflict, StorageUnavailable, guarded_work, mutation
from media8_engine.storage_v2 import StorageV2
from media8_engine.voicebox_api import create_voicebox_router
from media8_engine.voicebox_client import VoiceboxSession
from media8_engine.voicebox_service import VoiceboxService
from media8_engine.schemas import (
    BrandKitCreateRequest,
    BrandKitEvolveRequest,
    CutoutRequest,
    GpuLockAcquireRequest,
    GpuLockHeartbeatRequest,
    GpuLockReleaseRequest,
    IngestUrlRequest,
    ProjectFeedbackRequest,
    PurgeTotalRequest,
    QaRequest,
    ReaAnalyzeRequest,
    RenderRequest,
    SceneCompileRequest,
    SliceBrollRequest,
    StorageTransitionRequest,
    TranscribeProjectRequest,
    WaveCutRequest,
    WordTimingRequest,
)


_QUIET_POLL_PATHS = frozenset({"/health", "/v1/jobs", "/v1/satellites", "/v1/scheduler"})


class _QuietPollingAccessFilter(logging.Filter):
    """Suprime linhas de access log 200 OK de endpoints de polling contínuo."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 5:
            method = str(args[1])
            raw_path = str(args[2])
            try:
                status_code = int(args[4])
            except (TypeError, ValueError):
                return True
            if method == "GET" and status_code == 200 and raw_path.split("?", 1)[0] in _QUIET_POLL_PATHS:
                return False
        return True


def _validate_id(project_id: str) -> str:
    if not project_id or any(c in project_id for c in ("/", "\\", "..")):
        raise HTTPException(status_code=400, detail="project_id inválido")
    return project_id


def _resolve_within(root: Path, raw: str) -> Path:
    base = root.resolve()
    p = Path(raw)
    target = p.resolve() if p.is_absolute() else (base / p).resolve()
    if target != base and base not in target.parents:
        raise HTTPException(status_code=403, detail=f"Caminho fora do escopo permitido ({base})")
    return target


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or get_settings()
    logging.basicConfig(
        level=getattr(logging, cfg.log_level.upper(), logging.INFO),
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    access_logger = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, _QuietPollingAccessFilter) for f in access_logger.filters):
        access_logger.addFilter(_QuietPollingAccessFilter())
    for d in (cfg.projects_dir, cfg.library_dir, cfg.archive_warm_dir, cfg.archive_cold_dir, cfg.jobs_dir, cfg.state_dir, cfg.ingest_tmp_dir):
        d.mkdir(parents=True, exist_ok=True)

    from mcp.server.transport_security import TransportSecuritySettings

    gpu_lock = ResourceScheduler(
        cfg.state_dir,
        default_ttl_sec=cfg.gpu_lock_default_ttl_sec,
        default_acquire_timeout_sec=cfg.scheduler_acquire_timeout_sec,
        vram_budget_mb=cfg.scheduler_vram_budget_mb,
        ram_budget_mb=cfg.scheduler_ram_budget_mb,
        max_ai_heavy=cfg.scheduler_max_ai_heavy,
        max_ai_light=cfg.scheduler_max_ai_light,
        max_render_hf=cfg.scheduler_max_render_hf,
        max_nvenc_fast=cfg.scheduler_max_nvenc_fast,
        max_heavy_streak=cfg.scheduler_max_heavy_streak,
        hf_vram_mb=cfg.scheduler_hf_vram_mb,
        hf_ram_mb=cfg.scheduler_hf_ram_mb,
        rea_audio_vram_mb=cfg.scheduler_rea_audio_vram_mb,
        rea_audio_ram_mb=cfg.scheduler_rea_audio_ram_mb,
        rea_video_vram_mb=cfg.scheduler_rea_video_vram_mb,
        rea_video_ram_mb=cfg.scheduler_rea_video_ram_mb,
        webgl_extra_vram_mb=cfg.scheduler_webgl_extra_vram_mb,
        webgl_extra_ram_mb=cfg.scheduler_webgl_extra_ram_mb,
        webgl_timeout_sec=cfg.scheduler_webgl_timeout_sec,
        voicebox_vram_mb=cfg.scheduler_voicebox_vram_mb,
        voicebox_ram_mb=cfg.scheduler_voicebox_ram_mb,
    )
    job_queue = EngineJobQueue(cfg.state_dir)
    portao = qa_gate.PortaoWorker(cfg)
    qa_lane = ResidentGpuLane(gpu_lock, "media8-qa", cfg.qa_worker_idle_sec, portao.stop)
    whisperx = clients.WhisperxSession(cfg)
    whisper_lane = ResidentGpuLane(gpu_lock, "whisperx", cfg.whisperx_gpu_idle_sec, whisperx.stop)
    voicebox_sess = VoiceboxSession(cfg, gpu_lock)
    voicebox_lane = ResidentGpuLane(gpu_lock, "m8-voicebox", cfg.voicebox_gpu_idle_sec, voicebox_sess.stop)

    async def run_qa(project_id, **options):
        return await qa_lane.submit(lambda: portao.run(project_id, **options))

    async def run_transcription(*, batch_id=None, **options):
        key = (options.get("language", "pt"), options.get("model", "large-v3-turbo"),
               options.get("diarize", False), options.get("align", True))
        return await whisper_lane.submit(lambda: whisperx.transcribe(**options), batch=batch_id, cache_key=key)

    shared_http = httpx.AsyncClient(timeout=3.0)
    gpu_observer = GpuObserverClient(cfg, client=shared_http)
    satellites_prober = clients.SatelliteProber(cfg, client=shared_http)
    portaria_cpu = asyncio.Semaphore(cfg.media_portaria_cpu_slots)
    drive = DriveIngestion(cfg, job_queue, gpu_lock, portaria_cpu)
    voicebox_service = VoiceboxService(
        cfg,
        gpu_lock,
        voicebox_lane,
        portaria_cpu,
        voicebox_sess,
        run_transcription=run_transcription,
    )
    mcp_srv = create_mcp_server(cfg, gpu_lock, job_queue=job_queue, portaria_cpu=portaria_cpu,
                               run_qa=run_qa, run_transcription=run_transcription, drive=drive,
                               voicebox_service=voicebox_service,
                               gpu_observer=gpu_observer, satellite_prober=satellites_prober)
    mcp_app = mcp_srv.streamable_http_app(
        streamable_http_path="/",
        json_response=True,
        stateless_http=True,
        host="0.0.0.0",
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        from media8_engine.rea_waves import reconcile_audio

        await whisperx.recover()
        await voicebox_sess.recover()
        await ref_profiles.reconcile_remote(cfg, gpu_lock)
        await reconcile_audio(cfg, gpu_lock)
        try:
            async with mcp_srv.session_manager.run():
                yield
        finally:
            await job_queue.shutdown()
            await asyncio.gather(qa_lane.close(), whisper_lane.close(), voicebox_lane.close())
            await shared_http.aclose()

    app = FastAPI(
        title="Media8 Engine — Orchestrator, Scene Builder, QA OCR GPU & MCP Gateway",
        version=__version__,
        lifespan=lifespan,
    )

    class ProjectMutationRoute(APIRoute):
        def get_route_handler(self):
            handler = super().get_route_handler()
            if (not self.path.startswith("/v1/projects/{project_id}/") or "/storage/" in self.path or "/drive/" in self.path
                or self.path.endswith(("/upload", "/upload-raw"))) or not (
                self.methods & {"POST", "PUT", "PATCH", "DELETE"}
            ):
                return handler

            async def guarded(request):
                with mutation(cfg, _validate_id(request.path_params["project_id"])):
                    return await handler(request)
            return guarded

    app.router.route_class = ProjectMutationRoute

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        if "/drive/" not in request.url.path:
            return await request_validation_exception_handler(request, exc)
        return JSONResponse(status_code=422, content={
            "detail": {"code": "drive_request_invalid", "fields": [
                {"loc": error["loc"], "type": error["type"]} for error in exc.errors()
            ]},
        })

    @app.exception_handler(StorageConflict)
    @app.exception_handler(StorageIntegrityError)
    async def storage_refused(_request, exc):
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(StorageUnavailable)
    async def storage_unavailable(_request, exc):
        return JSONResponse(status_code=503, content={"detail": str(exc)})

    @app.exception_handler(clients.DownloaderProxyError)
    async def _downloader_proxy_err(_req: Request, exc: clients.DownloaderProxyError):
        return JSONResponse(
            status_code=exc.status_code,
            headers={"Retry-After": exc.retry_after} if exc.retry_after else None,
            content={
                "error_code": exc.error_code,
                "detail": exc.detail,
                "retryable": exc.retryable,
            },
        )
    if cfg.cors_origins.strip():
        origins = [o.strip() for o in cfg.cors_origins.split(",") if o.strip()]
        if origins:
            app.add_middleware(
                CORSMiddleware,
                allow_origins=origins,
                allow_credentials=False,
                allow_methods=["*"],
                allow_headers=["*"],
            )

    def require_api_key(
        x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
        authorization: Annotated[str | None, Header(alias="Authorization")] = None,
    ) -> None:
        if not cfg.api_key:
            return
        token = x_api_key
        if not token and authorization and authorization.lower().startswith("bearer "):
            token = authorization[7:].strip()
        if not token or not secrets.compare_digest(token, cfg.api_key):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="API key inválida")

    def require_admin(x_admin_key: str = Header(default="", alias="X-Admin-Key")):
        if not cfg.admin_api_key or not secrets.compare_digest(cfg.admin_api_key, x_admin_key):
            raise HTTPException(403, "Credencial administrativa obrigatória")

    def editorial(action, *args):
        try:
            return action(cfg.library_dir, *args)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/v1/library/edit-presets", dependencies=[Depends(require_api_key)])
    def list_presets():
        state = editorial(edit_presets.initialize)
        return {"edit_presets": editorial(edit_presets.catalog), "default_edit_preset_id": state["default_edit_preset_id"]}

    @app.post("/v1/library/edit-presets", dependencies=[Depends(require_api_key)])
    def save_preset(doc: dict):
        if doc.get("type") != "edit-preset":
            raise HTTPException(422, "/type: esperado edit-preset")
        editorial(edit_presets.initialize)
        return editorial(edit_presets.publish, doc)

    @app.get("/v1/library/edit-presets/{preset_id}", dependencies=[Depends(require_api_key)])
    @app.get("/v1/library/edit-presets/{preset_id}/{version}", dependencies=[Depends(require_api_key)])
    def get_preset(preset_id: str, version: str | None = None):
        editorial(edit_presets.initialize)
        return editorial(edit_presets.get, preset_id if version is None else f"{preset_id}@{version}")

    @app.post("/v1/library/edit-presets/{parent}/derive", dependencies=[Depends(require_api_key)])
    def derive_preset(parent: str, patch: dict):
        editorial(edit_presets.initialize)
        return editorial(edit_presets.derive, parent, patch)

    @app.get("/v1/admin/default-edit-preset", dependencies=[Depends(require_api_key), Depends(require_admin)])
    def read_default():
        return editorial(edit_presets.initialize)

    @app.put("/v1/admin/default-edit-preset", dependencies=[Depends(require_api_key), Depends(require_admin)])
    def change_default(body: dict):
        if set(body) != {"default_edit_preset_id", "reason"} or not isinstance(body["reason"], str):
            raise HTTPException(422, "Esperados default_edit_preset_id e reason")
        return editorial(edit_presets.set_default, body["default_edit_preset_id"], body["reason"])

    @app.get("/health")
    async def health():
        portaria_mode, audio_policy = media_portaria.policy(cfg)
        return {
            "status": "ok",
            "version": __version__,
            "engine_version": ENGINE_VERSION,
            "min_client_version": MIN_CLIENT_VERSION,
            "google_drive": {"configured": drive.configured()},
            "media_portaria": {"mode": portaria_mode, "audio_policy": audio_policy,
                               "audio_opus_enabled": audio_policy in {"opus_all", "role_based"}},
            "gpu": await inspect_gpu_async(cfg, observer=gpu_observer),
            "capabilities": inspect_runtime_caps(),
            "gpu_lock": await gpu_lock.status(),
            "storage_backend": cfg.storage_backend,
            "s3_configured": bool(cfg.s3_endpoint and cfg.s3_access_key and cfg.s3_secret_key),
            "s3_endpoint": cfg.s3_endpoint if cfg.storage_backend == "s3" else None,
            "m8_studio_data": str(cfg.m8_studio_data),
        }

    @app.get("/v1/satellites", dependencies=[Depends(require_api_key)])
    async def satellites_health():
        return await satellites_prober.probe()

    # ---------------- GPU Lock / Scheduler & Async Job Queue ----------------

    async def _run_or_enqueue(
        async_job: bool,
        batch_id: str | None,
        project_id: str | None,
        operation: str,
        coro_fn: Callable[[], Awaitable[object]],
        *, request_id=None, payload=None,
    ):
        if operation not in {"ingest_url:save_inbox", "ingest_url:save_reference", "ingest_url:save_asset"}:
            coro_fn = guarded_work(cfg, project_id, coro_fn)
        if async_job:
            ticket = job_queue.submit_async(
                coro_fn, project_id=project_id, operation=operation, batch_id=batch_id,
                request=JobRequest.from_payload(request_id, payload, batch_id),
                requires_resource=not operation.startswith("ingest_url:") or operation == "ingest_url:rea_analyze",
            )
            return JSONResponse(status_code=202, content=ticket)
        return await coro_fn()

    @app.get("/v1/gpu-lock", dependencies=[Depends(require_api_key)])
    @app.get("/v1/scheduler", dependencies=[Depends(require_api_key)])
    async def get_gpu_lock():
        return await gpu_lock.status()

    @app.get("/v1/jobs", dependencies=[Depends(require_api_key)])
    def list_engine_jobs(
        batch_id: str | None = Query(default=None),
        project_id: str | None = Query(default=None),
        job_status: str | None = Query(default=None, alias="status"),
        limit: int = Query(default=50, ge=1, le=500),
        summary: bool = Query(default=False),
    ):
        return {
            "jobs": job_queue.list_jobs(
                batch_id=batch_id,
                project_id=project_id,
                status=job_status,
                limit=limit,
                include_result=not summary,
            )
        }

    @app.get("/v1/jobs/{job_id}", dependencies=[Depends(require_api_key)])
    def get_engine_job(job_id: str):
        rec = job_queue.get_job(job_id)
        if not rec:
            raise HTTPException(status_code=404, detail=f"Job não encontrado: {job_id}")
        return rec

    @app.get("/v1/jobs/{job_id}/episodes", dependencies=[Depends(require_api_key)])
    def list_job_episodes(job_id: str):
        rec = job_queue.get_job(job_id)
        if not rec or rec["operation"] != "rea_series":
            raise HTTPException(status_code=404, detail=f"Série não encontrada: {job_id}")
        return {"job_id": job_id, "episodes": job_queue.get_episodes(job_id)}

    @app.post("/v1/jobs/{job_id}/episodes/{episode_id}/cancel", dependencies=[Depends(require_api_key)])
    async def cancel_job_episode(job_id: str, episode_id: str):
        try:
            return job_queue.cancel_episode(job_id, episode_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/v1/batches/{batch_id}", dependencies=[Depends(require_api_key)])
    def get_engine_batch(batch_id: str):
        try:
            return job_queue.get_batch_summary(batch_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/v1/jobs/{job_id}/cancel", dependencies=[Depends(require_api_key)])
    async def cancel_engine_job(job_id: str):
        try:
            return job_queue.cancel_job(job_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/v1/batches/{batch_id}/cancel", dependencies=[Depends(require_api_key)])
    async def cancel_engine_batch(batch_id: str):
        try:
            return job_queue.cancel_batch(batch_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/v1/gpu-lock/acquire", dependencies=[Depends(require_api_key)])
    async def acquire_gpu_lock(req: GpuLockAcquireRequest, request: Request):
        acquire_task = asyncio.create_task(
            gpu_lock.acquire(
                owner=req.owner,
                service=req.service,
                operation=req.operation,
                ttl_sec=req.ttl_sec,
                timeout_sec=req.timeout_sec,
            )
        )

        async def _watch_disconnect() -> None:
            while not acquire_task.done():
                if await request.is_disconnected():
                    return
                await asyncio.sleep(0.25)

        watch_task = asyncio.create_task(_watch_disconnect())
        try:
            done, _ = await asyncio.wait({acquire_task, watch_task}, return_when=asyncio.FIRST_COMPLETED)
            if acquire_task in done:
                lease = await acquire_task
                if await request.is_disconnected():
                    await asyncio.shield(gpu_lock.release(lease.lease_id, allow_managed=False))
                    return Response(status_code=499)
                return lease.__dict__

            # Client disconnected while waiting in queue
            acquire_task.cancel()
            try:
                lease = await acquire_task
            except asyncio.CancelledError:
                return Response(status_code=499)
            # Race boundary: lease granted right before cancel took effect
            await asyncio.shield(gpu_lock.release(lease.lease_id, allow_managed=False))
            return Response(status_code=499)
        except asyncio.CancelledError:
            if acquire_task.done() and not acquire_task.cancelled():
                try:
                    lease = acquire_task.result()
                except Exception:
                    lease = None
                if lease is not None:
                    await asyncio.shield(gpu_lock.release(lease.lease_id, allow_managed=False))
            else:
                acquire_task.cancel()
                try:
                    lease = await acquire_task
                except BaseException:
                    lease = None
                if lease is not None:
                    await asyncio.shield(gpu_lock.release(lease.lease_id, allow_managed=False))
            raise
        finally:
            if not watch_task.done():
                watch_task.cancel()
                try:
                    await watch_task
                except asyncio.CancelledError:
                    pass

    @app.post("/v1/gpu-lock/heartbeat", dependencies=[Depends(require_api_key)])
    async def heartbeat_gpu_lock(req: GpuLockHeartbeatRequest):
        lease = await gpu_lock.renew(req.lease_id, ttl_sec=req.ttl_sec, allow_managed=False)
        if lease is None:
            raise HTTPException(status_code=404, detail="lease_id não encontrado, gerenciado ou já expirado")
        return {"lease_id": lease.lease_id, "expires_at": lease.expires_at}

    @app.post("/v1/gpu-lock/release", dependencies=[Depends(require_api_key)])
    async def release_gpu_lock(req: GpuLockReleaseRequest):
        released = await gpu_lock.release(req.lease_id, allow_managed=False)
        if not released:
            raise HTTPException(status_code=404, detail="lease_id não encontrado ou já expirado")
        return {"released": req.lease_id}

    # ---------------- Projects & Storage Manager ----------------

    @app.get("/v1/projects", dependencies=[Depends(require_api_key)])
    def list_projects(
        tier: Literal["all", "hot", "warm", "cold"] = "hot",
        include_sizes: bool = True,
    ):
        return storage_manager.project_catalog(cfg, tier=tier, include_sizes=include_sizes)

    @app.post("/v1/projects/{project_id}/init", dependencies=[Depends(require_api_key)])
    def init_project(project_id: str):
        _validate_id(project_id)
        wave_cutter.init_project_skeleton(cfg, project_id)
        return storage_manager.project_storage_status(cfg, project_id)

    @app.get("/v1/projects/{project_id}/storage", dependencies=[Depends(require_api_key)])
    def project_storage(project_id: str):
        _validate_id(project_id)
        try:
            return storage_manager.project_storage_status(cfg, project_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/v1/projects/{project_id}/storage/transition", dependencies=[Depends(require_api_key)])
    def storage_transition(project_id: str, req: StorageTransitionRequest):
        """Em S3, WARM v2 preserva a árvore visível inteira, incluindo inbox/, inbox/references/ e diretórios vazios, com CAS SHA-256 e bundle Zstd 3. WARM v2 → HOT retém a geração de rollback. COLD v2 guarda recipe/ e, por padrão, renders nos caminhos originais. Com keep_renders_in_cold=false, guarda só recipe/."""
        _validate_id(project_id)
        try:
            return storage_manager.transition_tier(cfg, project_id, req.target_tier, keep_renders_in_cold=req.keep_renders_in_cold)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except OSError as exc:
            raise HTTPException(status_code=409, detail=f"Erro de leitura ou publicação de storage: {exc}") from exc

    @app.post("/v1/storage/gc", dependencies=[Depends(require_api_key), Depends(require_admin)])
    def storage_gc(dry_run: bool = Query(default=True)):
        if cfg.storage_backend.strip().lower() != "s3":
            raise HTTPException(409, "GC de blobs só está disponível para storage S3")
        with storage_manager._managed_s3_client(cfg) as s3_client:
            return StorageV2(cfg, s3_client).gc(dry_run=dry_run)

    @app.get("/v1/projects/{project_id}/storage/hydrate-check", dependencies=[Depends(require_api_key)])
    def storage_hydrate_check(project_id: str):
        """Confere originais pelo manifesto disponível, principalmente em COLD e snapshots S3 legados v1. WARM v2 devolve o inbox/ preservado ao voltar para HOT."""
        _validate_id(project_id)
        try:
            return storage_manager.verify_hydrate_inputs(cfg, project_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/v1/projects/{project_id}/storage/purge-total", dependencies=[Depends(require_api_key)])
    def storage_purge_total(project_id: str, req: PurgeTotalRequest):
        _validate_id(project_id)
        try:
            return storage_manager.purge_total(cfg, project_id, confirm=req.confirm, confirm_slug=req.confirm_slug)
        except PermissionError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    # ---------------- Transferência LAN (Upload / Download / Files) ----------------

    @app.post(
        "/v1/projects/{project_id}/media/preflight",
        dependencies=[Depends(require_api_key)],
        response_model=transfer.MediaReused | transfer.MediaUploadRequired,
        responses={409: {"description": "Destino ocupado ou projeto indisponível para escrita"},
                   507: {"description": "Espaço insuficiente no volume do projeto"}},
    )
    def media_preflight(project_id: str, req: transfer.MediaPreflightRequest):
        _validate_id(project_id)
        return transfer.preflight(cfg, project_id, req)

    @app.post(
        "/v1/projects/{project_id}/upload", dependencies=[Depends(require_api_key)],
        response_model=transfer.UploadReceipt,
        openapi_extra={"requestBody": {"required": True, "content": {"multipart/form-data": {"schema": {
            "type": "object", "required": ["file"], "properties": {"file": {"type": "string", "format": "binary"}},
        }}}}},
    )
    async def upload_project_file(
        project_id: str,
        request: Request,
        target: transfer.UploadTarget = Query(default="inbox"),
        subdir: str = Query(default=""),
        overwrite: bool = Query(default=False),
        expected_sha256: str | None = Query(default=None),
        normalize: media_portaria.Normalize = Query(default="auto"),
        ref_resolution: media_portaria.RefResolution = Query(default="720p"),
        allow_sdr_master_transcode: bool = Query(default=False),
    ):
        _validate_id(project_id)
        spool = Path(tempfile.gettempdir())
        margin = cfg.media_portaria_min_free_mb * 1024**2

        async def guarded_receive():
            message = await request.receive()
            if message["type"] == "http.request" and (body := message.get("body")):
                media_staging.check_space(spool, margin + len(body))
            return message

        with media_staging.handle_disk_full():
            async with Request(request.scope, guarded_receive).form() as form:
                file = form.get("file")
                if not isinstance(file, StarletteUploadFile):
                    raise HTTPException(422, detail=[{"loc": ["body", "file"], "msg": "Envie um arquivo multipart."}])
                return await transfer.stream_upload_multipart(
                    cfg, project_id, file, target=target, subdir=subdir, overwrite=overwrite,
                    expected_sha256=expected_sha256, normalize=normalize, ref_resolution=ref_resolution,
                    scheduler=gpu_lock, cpu_pool=portaria_cpu, allow_sdr_master_transcode=allow_sdr_master_transcode,
                )

    @app.post("/v1/projects/{project_id}/upload-raw", dependencies=[Depends(require_api_key)], response_model=transfer.UploadReceipt)
    async def upload_project_file_raw(
        project_id: str,
        request: Request,
        filename: str = Query(...),
        target: transfer.UploadTarget = Query(default="inbox"),
        subdir: str = Query(default=""),
        overwrite: bool = Query(default=False),
        expected_sha256: str | None = Query(default=None),
        x_expected_sha256: Annotated[str | None, Header(alias="X-Expected-SHA256")] = None,
        normalize: media_portaria.Normalize = Query(default="auto"),
        ref_resolution: media_portaria.RefResolution = Query(default="720p"),
        allow_sdr_master_transcode: bool = Query(default=False),
    ):
        _validate_id(project_id)
        sha = expected_sha256 or x_expected_sha256
        return await transfer.stream_upload_raw(
            cfg,
            project_id,
            request,
            filename=filename,
            target=target,
            subdir=subdir,
            overwrite=overwrite,
            expected_sha256=sha,
            normalize=normalize, ref_resolution=ref_resolution, scheduler=gpu_lock, cpu_pool=portaria_cpu,
            allow_sdr_master_transcode=allow_sdr_master_transcode,
        )

    @app.get("/v1/projects/{project_id}/files", dependencies=[Depends(require_api_key)])
    def list_project_files(project_id: str, scope: transfer.FileScope = Query(default="all")):
        _validate_id(project_id)
        try:
            return transfer.list_project_files(cfg, project_id, scope=scope)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/v1/projects/{project_id}/download", dependencies=[Depends(require_api_key)])
    def download_project_file(
        project_id: str,
        path: str = Query(...),
        download: bool = Query(default=False),
    ):
        _validate_id(project_id)
        try:
            target, media_type = transfer.resolve_download_file(cfg, project_id, path)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        headers = {"X-File-Size": str(target.stat().st_size)}
        if download:
            return FileResponse(target, media_type=media_type, filename=target.name, headers=headers)
        return FileResponse(target, media_type=media_type, headers=headers)

    @app.get("/v1/projects/{project_id}/renders/{filename}", dependencies=[Depends(require_api_key)])
    def download_project_render(project_id: str, filename: str, download: bool = Query(default=False)):
        _validate_id(project_id)
        try:
            target, media_type = transfer.resolve_download_file(cfg, project_id, filename, base_subdir="renders")
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        headers = {"X-File-Size": str(target.stat().st_size)}
        if download:
            return FileResponse(target, media_type=media_type, filename=target.name, headers=headers)
        return FileResponse(target, media_type=media_type, headers=headers)

    # ---------------- Wave-Cutter & WhisperX ----------------

    @app.post("/v1/projects/{project_id}/noise-check", dependencies=[Depends(require_api_key)])
    def project_noise_check(project_id: str, target_rel: str | None = None):
        _validate_id(project_id)
        try:
            return wave_cutter.run_noise_check(cfg, project_id, target_rel=target_rel)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/v1/projects/{project_id}/wave-cut", dependencies=[Depends(require_api_key)])
    async def project_wave_cut(
        project_id: str,
        req: WaveCutRequest,
        async_job: bool = Query(default=False),
        batch_id: str | None = Query(default=None),
        request_id: str | None = Query(default=None),
    ):
        _validate_id(project_id)

        async def _work():
            async with gpu_lock.hold(owner="http", service="media8-wave", operation=f"wave_cut:{project_id}"):
                return await asyncio.to_thread(
                    wave_cutter.run_wave_cut,
                    cfg,
                    project_id,
                    req.edl_manual,
                    grade=req.grade,
                    limiar=req.limiar,
                    crf=req.crf,
                    fps=req.fps,
                )

        return await _run_or_enqueue(async_job, batch_id, project_id, "wave_cut", _work,
                                     request_id=request_id, payload=req.model_dump(mode="json"))

    @app.post("/v1/projects/{project_id}/transcribe", dependencies=[Depends(require_api_key)])
    async def project_transcribe(
        project_id: str,
        req: TranscribeProjectRequest,
        async_job: bool = Query(default=False),
        batch_id: str | None = Query(default=None),
        request_id: str | None = Query(default=None),
    ):
        _validate_id(project_id)
        proj = cfg.projects_dir / project_id
        target = _resolve_within(proj, str(wave_cutter.resolve_cut_source(proj, req.source_rel)))

        async def _work():
            res = await run_transcription(
                batch_id=batch_id,
                server_path=target,
                language=req.language,
                model=req.model,
                diarize=req.diarize,
                align=req.align,
            )
            out = proj / "recipe" / "whisperx.json"
            out.parent.mkdir(parents=True, exist_ok=True)
            import json
            out.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
            wave_align = None
            if req.align_wave and (res.get("words") or res.get("segments")) and target.is_file():
                try:
                    wave_align = await asyncio.to_thread(
                        wave_cutter.run_word_wave_align, cfg, project_id, source_rel=req.source_rel
                    )
                except Exception as exc:
                    wave_align = {"error": str(exc)}
            return {"project_id": project_id, "saved_to": str(out), "word_wave_align": wave_align, **res}

        return await _run_or_enqueue(async_job, batch_id, project_id, "transcribe", _work,
                                     request_id=request_id, payload=req.model_dump(mode="json"))

    @app.post("/v1/transcribe/audio", dependencies=[Depends(require_api_key)])
    async def transcribe_standalone_audio(
        file: UploadFile = File(...),
        language: str | None = Form(default=None),
        model: str = Form(default="large-v3-turbo"),
        align: bool = Form(default=True),
        diarize: bool = Form(default=False),
        caller: str = Form(default="m8-voicebox-ui"),
    ):
        """Transcrição avulsa via satélite WhisperX sob ResidentGpuLane (ex.: m8-voicebox UI)."""
        raw = await file.read()
        if not raw:
            raise HTTPException(status_code=400, detail="Arquivo de áudio vazio.")
        eff_lang = None if not language or language.strip().lower() == "auto" else language.strip()
        key = (model, eff_lang or "auto", bool(align), bool(diarize))
        res = await whisper_lane.submit(
            lambda: whisperx.transcribe_bytes(
                filename=file.filename or "audio.wav",
                audio_bytes=raw,
                language=eff_lang,
                model=model,
                diarize=diarize,
                align=align,
            ),
            cache_key=key,
        )
        return {"engine": "m8-whisperx", "caller": caller, **res}

    @app.get("/v1/projects/{project_id}/words", dependencies=[Depends(require_api_key)])
    def get_project_words(
        project_id: str,
        start: float | None = Query(default=None),
        end: float | None = Query(default=None),
        source: Literal["auto", "onda", "whisperx"] = Query(default="auto"),
    ):
        _validate_id(project_id)
        try:
            return camera_captions.get_project_words_payload(cfg, project_id, start=start, end=end, source=source)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/v1/projects/{project_id}/word-timing", dependencies=[Depends(require_api_key)])
    def align_words_on_wave(project_id: str, req: WordTimingRequest | None = None):
        _validate_id(project_id)
        body = req or WordTimingRequest()
        try:
            return wave_cutter.run_word_wave_align(
                cfg,
                project_id,
                source_rel=body.source_rel,
                transcript_rel=body.transcript_rel,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ---------------- Asset Curator & Cutout ----------------

    @app.post("/v1/projects/{project_id}/assets/index", dependencies=[Depends(require_api_key)])
    def index_assets(project_id: str):
        _validate_id(project_id)
        return asset_curator.index_project_assets(cfg, project_id)

    @app.post("/v1/projects/{project_id}/assets/contact-sheet", dependencies=[Depends(require_api_key)])
    def assets_contact_sheet(project_id: str):
        _validate_id(project_id)
        try:
            return asset_curator.build_contact_sheet(cfg, project_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/v1/projects/{project_id}/assets/contact-sheet.jpg", dependencies=[Depends(require_api_key)])
    def get_contact_sheet(project_id: str):
        _validate_id(project_id)
        p = cfg.projects_dir / project_id / "derived" / "contact_sheet.jpg"
        if not p.is_file():
            raise HTTPException(status_code=404, detail="contact_sheet.jpg não encontrada")
        return FileResponse(p, media_type="image/jpeg")

    @app.post("/v1/projects/{project_id}/assets/slice-broll", dependencies=[Depends(require_api_key)])
    async def slice_broll(
        project_id: str,
        req: SliceBrollRequest,
        async_job: bool = Query(default=False),
        batch_id: str | None = Query(default=None),
        request_id: str | None = Query(default=None),
    ):
        _validate_id(project_id)
        proj = cfg.projects_dir / project_id
        src = _resolve_within(cfg.m8_studio_data, req.source_rel_or_abs) if Path(req.source_rel_or_abs).is_absolute() else _resolve_within(proj, req.source_rel_or_abs)
        try:
            safe_out = asset_curator.normalize_asset_output_name(
                req.output_name, strip_prefixes=asset_curator.BROLL_PREFIXES, default_ext=".mp4"
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        async def _work():
            async with gpu_lock.hold(owner="http", service="nvenc-fast", operation=f"slice_broll:{project_id}"):
                return await asyncio.to_thread(
                    asset_curator.slice_continuous_broll,
                    cfg,
                    project_id,
                    source_path=src,
                    start=req.start,
                    duration=req.duration,
                    output_name=safe_out,
                    width=req.width,
                    fps=req.fps,
                )

        return await _run_or_enqueue(async_job, batch_id, project_id, "slice_broll", _work,
                                     request_id=request_id, payload=req.model_dump(mode="json"))

    @app.post("/v1/projects/{project_id}/cutout", dependencies=[Depends(require_api_key)])
    async def cutout_25d(
        project_id: str,
        req: CutoutRequest,
        async_job: bool = Query(default=False),
        batch_id: str | None = Query(default=None),
        request_id: str | None = Query(default=None),
    ):
        _validate_id(project_id)
        proj = cfg.projects_dir / project_id
        src = _resolve_within(proj, str(wave_cutter.resolve_cut_source(proj, req.source_rel)))
        ext = ".webm" if req.profile == "webm-alpha" else ".mov"
        try:
            out_name = asset_curator.normalize_asset_output_name(
                req.output_name, strip_prefixes=asset_curator.CUTOUT_PREFIXES, default_ext=ext
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        async def _work():
            rel = f"hf/assets/cutouts/{out_name}"
            res = await clients.cutout_via_bgremover(
                cfg, gpu_lock, clip_path=src, out_path=proj / rel, window=(req.start, req.duration),
                mode=req.mode, project_id=project_id, prompts=req.prompts, exclude_prompts=req.exclude_prompts,
                points=req.points, profile=req.profile, feather_px=req.feather_px,
                morph_close_px=req.morph_close_px, fill_holes_max_area=req.fill_holes_max_area,
            )
            if res.get("status") == "mask_review_required":
                return res
            stored = Path(res["output"]).relative_to(proj)
            return {**res, "hf_asset": stored.relative_to("hf").as_posix(), "stored_path": stored.as_posix()}

        return await _run_or_enqueue(async_job, batch_id, project_id, "cutout", _work,
                                     request_id=request_id, payload=req.model_dump(mode="json"))

    @app.post("/v1/ingest/url", dependencies=[Depends(require_api_key)], operation_id="ingest_url_legacy")
    @app.post("/v1/ingest-url", dependencies=[Depends(require_api_key)])
    async def ingest_url_endpoint(
        req: IngestUrlRequest,
        async_job: bool = Query(default=False),
        batch_id: str | None = Query(default=None),
        request_id: str | None = Query(default=None),
    ):
        guide_legacy(req.url, req.intent, req.project_id)
        if async_job and req.intent == "return":
            raise HTTPException(status_code=400, detail="intent='return' devolve stream MP4 direto e não suporta async_job=true.")

        async def _work():
            return await url_ingest.handle_ingest_url(cfg, gpu_lock, req, cpu_pool=portaria_cpu)

        return await _run_or_enqueue(async_job, batch_id, req.project_id, f"ingest_url:{req.intent}", _work,
                                     request_id=request_id, payload=req.model_dump(mode="json"))

    @app.post("/v1/projects/{project_id}/drive/scan", dependencies=[Depends(require_api_key)])
    async def scan_project_drive(project_id: str, req: DriveScanRequest):
        return await drive.scan(_validate_id(project_id), req)

    @app.get("/v1/projects/{project_id}/drive/sources", dependencies=[Depends(require_api_key)])
    def list_project_drive_sources(project_id: str, scan_id: str | None = None,
                                   cursor: str | None = None, limit: int = Query(100, ge=1, le=500)):
        return drive.sources(_validate_id(project_id), scan_id, cursor, limit)

    @app.post("/v1/projects/{project_id}/drive/ingest", status_code=202,
              dependencies=[Depends(require_api_key)])
    async def ingest_project_drive(project_id: str, req: DriveIngestRequest):
        return await drive.ingest(_validate_id(project_id), req)

    # ---------------- REA-Video Reference Proxy & Biblioteca ----------------

    @app.post("/v1/rea/analyze", dependencies=[Depends(require_api_key)])
    async def rea_analyze(
        req: ReaAnalyzeRequest,
        async_job: bool = Query(default=False),
        batch_id: str | None = Query(default=None),
        request_id: str | None = Query(default=None),
    ):
        try:
            target = transfer.resolve_rea_target(
                cfg, server_path=req.server_path, project_id=req.project_id, rel_path=req.rel_path
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        async def _work():
            result = await clients.analyze_reference_via_rea(
                cfg, gpu_lock, server_path=target, lang=req.lang, ocr=req.ocr, stems=req.stems, packaging=req.packaging, refresh=req.refresh
            )
            ref_profiles.bind(cfg, req.project_id, result)
            return result

        return await _run_or_enqueue(async_job, batch_id, req.project_id, "rea_analyze", _work,
                                     request_id=request_id, payload=req.model_dump(mode="json"))

    @app.post("/v1/admin/skills/install", dependencies=[Depends(require_api_key),Depends(require_admin)])
    async def install_skill(body: dict):
        try:
            return await skill_registry.install(cfg,gpu_lock,body)
        except (ValueError, OSError) as exc:
            raise HTTPException(422,str(exc)) from exc

    @app.get("/v1/library/skills", dependencies=[Depends(require_api_key)])
    def list_skills():
        return {"skills":skill_registry.listing(cfg)}

    @app.get("/v1/library/skills/{skill_id}/{version}", dependencies=[Depends(require_api_key)])
    def read_skill(skill_id: str,version: str,reference: str | None=None):
        try:
            return skill_registry.instructions(cfg,skill_id,version,reference)
        except (ValueError,FileNotFoundError) as exc:
            raise HTTPException(404,str(exc)) from exc

    @app.get("/v1/library/ref-profiles", dependencies=[Depends(require_api_key)])
    def list_refs(platform: str | None=None, stable_id: str | None=None, sha256: str | None=None,
                  scope: str | None=None, series_id: str | None=None):
        docs = ref_profiles.catalog(ref_profiles.library_root(cfg), platform, stable_id, sha256)
        return {"ref_profiles": [
            doc for doc in docs if (not scope or doc["scope"] == scope)
            and (not series_id or doc.get("series_id") == series_id)
        ]}

    @app.post("/v1/ref-profiles/series", status_code=202, dependencies=[Depends(require_api_key)])
    async def analyze_series(req: rea_series.SeriesRequest):
        return rea_series.enqueue(cfg, gpu_lock, job_queue, req)

    def ref_directory(profile_id: str, revision: int):
        try:
            return ref_profiles.revision_dir(ref_profiles.library_root(cfg),profile_id,revision)
        except (FileNotFoundError,ValueError) as exc:
            raise HTTPException(404,str(exc)) from exc

    @app.get("/v1/library/ref-profiles/{profile_id}/{revision}", dependencies=[Depends(require_api_key)])
    def read_ref(profile_id: str, revision: int):
        directory=ref_directory(profile_id,revision)
        doc=edit_presets.read(directory/"profile.json")
        doc.setdefault("scope", "single")
        return {**doc,"publications":ref_profiles.publications(ref_profiles.library_root(cfg),doc)}

    @app.get("/v1/library/ref-profiles/{profile_id}/{revision}/breakdown", dependencies=[Depends(require_api_key)])
    def ref_breakdown(profile_id: str, revision: int):
        return FileResponse(ref_directory(profile_id,revision)/"breakdown.json",media_type="application/json")

    @app.get(
        "/v1/library/ref-profiles/{profile_id}/{revision}/episodes/{episode_id}/{rel_path:path}",
        dependencies=[Depends(require_api_key)],
    )
    def series_episode_file(profile_id: str, revision: int, episode_id: str, rel_path: str):
        directory = ref_directory(profile_id, revision)
        try:
            file = rea_series.episode_file(ref_profiles.library_root(cfg), directory, episode_id, rel_path)
            if not file.is_file():
                raise FileNotFoundError(rel_path)
        except (ValueError, FileNotFoundError, KeyError) as exc:
            raise HTTPException(404, "Evidência do episódio ausente") from exc
        return FileResponse(file)

    @app.get("/v1/library/ref-profiles/{profile_id}/{revision}/files/{rel_path:path}", dependencies=[Depends(require_api_key)])
    def ref_file(profile_id: str, revision: int,rel_path:str):
        directory=ref_directory(profile_id,revision)
        manifest=edit_presets.read(directory/"files.json")
        if rel_path not in manifest:
            raise HTTPException(404,"Artefato ausente")
        return FileResponse(edit_presets.asset(directory,manifest[rel_path]["path"]))

    @app.get("/v1/library/ref-profiles/{profile_id}/{revision}/evidence", dependencies=[Depends(require_api_key)])
    def ref_evidence(profile_id:str, revision:int, pointer:str):
        ref_directory(profile_id,revision)
        try:
            return ref_profiles.evidence(ref_profiles.library_root(cfg),profile_id,revision,pointer)
        except (KeyError,IndexError,ValueError) as exc:
            raise HTTPException(404,"Evidência ausente") from exc

    @app.get("/v1/library/brand-kits", dependencies=[Depends(require_api_key)])
    def list_brand_kits():
        return {"brand_kits": brand_kits.list_brand_kits(cfg)}

    @app.post("/v1/library/brand-kits", dependencies=[Depends(require_api_key)])
    def create_brand_kit(req: dict):
        if "type" in req or "identity_tokens" in req or "editorial_defaults" in req:
            if req.get("type") != "Brand-Kit":
                raise HTTPException(422, "/type: esperado Brand-Kit")
            return editorial(edit_presets.publish, req)
        try:
            return brand_kits.create_brand_kit(cfg, BrandKitCreateRequest.model_validate(req).model_dump())
        except FileExistsError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/v1/library/brand-kits/{kit_id}", dependencies=[Depends(require_api_key)])
    def get_brand_kit(kit_id: str):
        if "@" in kit_id or (cfg.library_dir / "brand-kits" / kit_id).is_dir():
            return editorial(edit_presets.get, kit_id, "Brand-Kit")
        try:
            return brand_kits.get_brand_kit_detail(cfg, kit_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.patch("/v1/library/brand-kits/{kit_id}", dependencies=[Depends(require_api_key)])
    def evolve_brand_kit(kit_id: str, req: dict):
        if "@" in kit_id or (cfg.library_dir / "brand-kits" / kit_id).is_dir():
            return editorial(edit_presets.evolve_kit, kit_id, req)
        try:
            return brand_kits.evolve_brand_kit(cfg, kit_id, BrandKitEvolveRequest.model_validate(req).model_dump())
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/v1/projects/{project_id}/feedback", dependencies=[Depends(require_api_key)])
    def get_project_feedback(project_id: str):
        _validate_id(project_id)
        try:
            return brand_kits.list_project_feedback(cfg, project_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/v1/projects/{project_id}/feedback", dependencies=[Depends(require_api_key)])
    def post_project_feedback(project_id: str, req: ProjectFeedbackRequest):
        _validate_id(project_id)
        try:
            return brand_kits.record_project_feedback(cfg, project_id, req.model_dump())
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/v1/library/sfx", dependencies=[Depends(require_api_key)])
    def list_sfx():
        return camera_captions.list_sfx_library(cfg)

    # ---------------- Asset Library, Overlay Profiles & Voice Envelope (Plano 025) ----------------

    def _require_library_assets() -> None:
        if not cfg.library_assets_enabled:
            raise HTTPException(
                status_code=503,
                detail={"code": "library_assets_disabled", "message": "Asset Library desabilitada (LIBRARY_ASSETS_ENABLED=false)."},
            )

    def _require_overlay_profiles() -> None:
        if not cfg.overlay_profiles_enabled:
            raise HTTPException(
                status_code=503,
                detail={"code": "overlay_profiles_disabled", "message": "Overlay Profiles desabilitado (OVERLAY_PROFILES_ENABLED=false)."},
            )

    def _require_voice_envelope() -> None:
        if not cfg.voice_envelope_enabled:
            raise HTTPException(
                status_code=503,
                detail={"code": "voice_envelope_disabled", "message": "Voice Envelope desabilitado (VOICE_ENVELOPE_ENABLED=false)."},
            )

    @app.get("/v1/library/assets", dependencies=[Depends(require_api_key)])
    def list_library_assets(
        type: str | None = Query(default=None),
        tag: str | None = Query(default=None),
        q: str | None = Query(default=None),
        latest_only: bool = Query(default=True),
    ):
        _require_library_assets()
        try:
            items = asset_library.list_assets(
                cfg, asset_type=type, tag=tag, q=q, latest_only=latest_only
            )
            return {"assets": items, "count": len(items)}
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/v1/library/assets/publish", dependencies=[Depends(require_api_key)])
    async def publish_library_asset(request: Request):
        _require_library_assets()
        ctype = (request.headers.get("content-type") or "").lower()
        try:
            if "multipart/form-data" in ctype:
                form = await request.form()
                raw_meta = form.get("manifest_json") or form.get("metadata")
                if not raw_meta or not isinstance(raw_meta, str):
                    raise ValueError("manifest_json obrigatório no upload multipart")
                metadata = json.loads(raw_meta)
                upload = form.get("archive")
                if not isinstance(upload, StarletteUploadFile):
                    raise ValueError("archive (.zip) obrigatório no upload multipart")
                archive_bytes = await upload.read()
                return asset_library.publish_from_archive(cfg, metadata, archive_bytes)

            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("Payload JSON inválido")
            mode = body.get("mode") or ("promote" if body.get("from_project") or body.get("project_id") else "")
            if mode != "promote":
                raise ValueError("Envie multipart (manifest_json + archive) ou JSON com mode='promote'")
            project_id = body.get("from_project") or body.get("project_id")
            metadata = body.get("metadata") or {
                k: body[k]
                for k in ("id", "version", "type", "name", "description", "tags", "entrypoint", "preview", "capabilities", "defaults", "origin")
                if k in body
            }
            files_map = body.get("files_map") or body.get("files") or []
            return asset_library.promote_from_project(cfg, str(project_id or ""), metadata, files_map)
        except FileExistsError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (ValueError, json.JSONDecodeError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get("/v1/library/assets/{asset_id}/{version}/files/{rel_path:path}", dependencies=[Depends(require_api_key)])
    def read_library_asset_file(asset_id: str, version: str, rel_path: str):
        _require_library_assets()
        try:
            ver = None if version == "latest" else version
            target = asset_library.resolve_asset_file(cfg, asset_id, ver, rel_path)
            return FileResponse(target)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get("/v1/library/assets/{asset_id}/{version}", dependencies=[Depends(require_api_key)])
    def get_library_asset_version(asset_id: str, version: str):
        _require_library_assets()
        try:
            _, doc = asset_library.get_manifest(cfg, asset_id, version)
            return {**doc, "ref": f"{doc['id']}@{doc['version']}"}
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get("/v1/library/assets/{asset_id}", dependencies=[Depends(require_api_key)])
    def get_library_asset(asset_id: str):
        _require_library_assets()
        try:
            _, doc = asset_library.get_manifest(cfg, asset_id, None)
            return {**doc, "ref": f"{doc['id']}@{doc['version']}"}
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get("/v1/library/overlay-profiles", dependencies=[Depends(require_api_key)])
    def list_library_overlay_profiles(
        alias: str | None = Query(default=None),
        tag: str | None = Query(default=None),
        brand_kit: str | None = Query(default=None),
        q: str | None = Query(default=None),
        latest_only: bool = Query(default=True),
    ):
        _require_overlay_profiles()
        items = overlay_profiles.list_overlay_profiles(
            cfg, alias=alias, tag=tag, brand_kit=brand_kit, q=q, latest_only=latest_only
        )
        return {"overlay_profiles": items, "count": len(items)}

    @app.post("/v1/library/overlay-profiles/resolve", dependencies=[Depends(require_api_key)])
    def resolve_library_overlay_profiles(body: dict):
        _require_overlay_profiles()
        try:
            refs = body.get("overlay_profiles") or body.get("refs") or []
            if not isinstance(refs, list):
                raise ValueError("overlay_profiles deve ser lista")
            return overlay_profiles.resolve_overlay_profiles(
                cfg,
                [str(r) for r in refs],
                explicit_brand_kit=body.get("brand_kit"),
                explicit_voice=body.get("voice_profile"),
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/v1/library/overlay-profiles", dependencies=[Depends(require_api_key)])
    def publish_library_overlay_profile(body: dict):
        _require_overlay_profiles()
        try:
            return overlay_profiles.publish_overlay_profile(cfg, body)
        except FileExistsError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get("/v1/library/overlay-profiles/{profile_id}/{version}", dependencies=[Depends(require_api_key)])
    def get_library_overlay_profile_version(profile_id: str, version: str):
        _require_overlay_profiles()
        try:
            doc, matched_alias = overlay_profiles.get_overlay_profile(cfg, f"{profile_id}@{version}")
            return {**doc, "ref": f"{doc['id']}@{doc['version']}", "matched_alias": matched_alias}
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get("/v1/library/overlay-profiles/{profile_id}", dependencies=[Depends(require_api_key)])
    def get_library_overlay_profile(profile_id: str):
        _require_overlay_profiles()
        try:
            doc, matched_alias = overlay_profiles.get_overlay_profile(cfg, profile_id)
            return {**doc, "ref": f"{doc['id']}@{doc['version']}", "matched_alias": matched_alias}
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get("/v1/projects/{project_id}/voice-envelope", dependencies=[Depends(require_api_key)])
    def get_project_voice_envelope(
        project_id: str,
        fps: float = Query(default=30.0, gt=0, le=120),
        narration_source: str | None = Query(default=None),
        refresh: bool = Query(default=False),
    ):
        _require_voice_envelope()
        _validate_id(project_id)
        proj = cfg.projects_dir / project_id
        if not proj.is_dir():
            raise HTTPException(status_code=404, detail=f"Projeto não encontrado em HOT: {project_id}")
        cache_path = proj / "recipe" / "voice-envelope.json"
        if not refresh and narration_source is None and cache_path.is_file():
            return edit_presets.read(cache_path)
        try:
            spec_env = {"narration_source": narration_source} if narration_source else {}
            return edit_events.extract_voice_envelope(
                proj, spec_env, 0.0, fps, enabled=cfg.voice_envelope_enabled, force_refresh=refresh
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    # ---------------- Scene Builder, Render & QA Gate ----------------

    @app.post("/v1/projects/{project_id}/scene-compile", dependencies=[Depends(require_api_key)])
    def scene_compile(project_id: str, req: SceneCompileRequest):
        _validate_id(project_id)
        try:
            return scene_builder.compile_project_scenes(cfg, project_id, req.spec, force_unlocked_only=req.force_unlocked_only)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get("/v1/projects/{project_id}/visual-qa/artifacts", dependencies=[Depends(require_api_key)])
    def visual_artifacts(project_id: str):
        _validate_id(project_id)
        return visual_qa.report(cfg,project_id)

    @app.get("/v1/projects/{project_id}/visual-qa/artifacts/{artifact_id}/{name}", dependencies=[Depends(require_api_key)])
    def visual_file(project_id: str,artifact_id: str,name: str):
        root=visual_qa.project(cfg,project_id)
        record=visual_qa.state(root)["artifacts"].get(artifact_id,{})
        entry=record.get("files",{}).get(name)
        if not entry: raise HTTPException(404,"Evidência ausente")
        return FileResponse(_resolve_within(root,entry["path"]),media_type="image/png")

    @app.post("/v1/projects/{project_id}/visual-qa/verdict", dependencies=[Depends(require_api_key)])
    def visual_verdict(project_id: str,body:dict):
        try:
            return visual_qa.verdict(cfg,project_id,body)
        except (OSError,ValueError) as exc:
            raise HTTPException(409,str(exc)) from exc

    @app.post("/v1/projects/{project_id}/visual-qa/capture", dependencies=[Depends(require_api_key)])
    async def visual_capture(
        project_id: str,
        async_job: bool = Query(default=False),
        batch_id: str | None = Query(default=None),
        capture_mode: Literal["full_draft", "direct_checkpoints"] | None = Query(default=None),
        request_id: str | None = Query(default=None),
    ):
        _validate_id(project_id)
        return await _run_or_enqueue(
            async_job, batch_id, project_id, "visual_qa",
            lambda: visual_qa.capture_composition(cfg, gpu_lock, project_id, capture_mode=capture_mode),
            request_id=request_id, payload={"capture_mode": capture_mode},
        )

    @app.get("/v1/projects/{project_id}/approve", dependencies=[Depends(require_api_key)])
    def approval_status(project_id: str):
        _validate_id(project_id)
        return render_approval.identity(cfg, project_id)

    @app.post("/v1/projects/{project_id}/approve", dependencies=[Depends(require_api_key)])
    def approve_project(project_id: str, req: render_approval.ApprovalRequest):
        _validate_id(project_id)
        return render_approval.approve(cfg, project_id, req)

    @app.post("/v1/projects/{project_id}/render", dependencies=[Depends(require_api_key)])
    async def render_project(
        project_id: str,
        req: RenderRequest,
        async_job: bool = Query(default=False),
        batch_id: str | None = Query(default=None),
        request_id: str | None = Query(default=None),
    ):
        _validate_id(project_id)
        request = JobRequest.from_payload(request_id, req.model_dump(mode="json"), batch_id) if async_job else None
        if existing := job_queue.existing_ticket(project_id, "render", request):
            return JSONResponse(status_code=202, content=existing)
        expected, visual_alerts = await render_approval.prepare(
            cfg, project_id, quality=req.quality, mode=req.visual_qa_mode,
            authorized=req.autopilot_authorized, note=req.authorization_note, defer_capture=async_job,
        )

        async def before_dispatch():
            await render_approval.revalidate(cfg, project_id, expected, mode=req.visual_qa_mode)

        async def _work():
            alerts = visual_alerts
            if async_job and expected and req.visual_qa_mode == "autopilot":
                _, alerts = await render_approval.revalidate(cfg, project_id, expected, mode=req.visual_qa_mode)
            track = _resolve_within(cfg.m8_studio_data, req.soundtrack_path) if req.soundtrack_path else None
            render_res, final_out, final_sec = await qa_gate.publish_render(
                cfg, gpu_lock, project_id, output_name=req.output_name, track_path=track,
                retain_intermediate=req.retain_intermediate, quality=req.quality, fps=req.fps, gpu=req.gpu,
                **({"before_dispatch": before_dispatch} if expected else {}),
            )
            qa_res = None
            if req.run_qa:
                qa_res = await run_qa(project_id, video_path=final_out)
            return {"render": render_res, "final_mp4": str(final_out), "qa": qa_res,
                    "performance": {"final_copy_or_mix_sec": final_sec},
                    "visual_qa_alerts": alerts, **(expected or {})}

        if async_job:
            ticket = job_queue.submit_async(
                guarded_work(cfg, project_id, _work), project_id=project_id, operation="render",
                batch_id=batch_id, requires_resource=True, initial_progress=expected,
                request=request, ticket_fields=expected,
            )
            return JSONResponse(status_code=202, content=ticket)
        return await _run_or_enqueue(async_job, batch_id, project_id, "render", _work)

    @app.post("/v1/projects/{project_id}/qa", dependencies=[Depends(require_api_key)])
    async def project_qa(
        project_id: str,
        req: QaRequest,
        async_job: bool = Query(default=False),
        batch_id: str | None = Query(default=None),
        request_id: str | None = Query(default=None),
    ):
        _validate_id(project_id)
        proj = cfg.projects_dir / project_id
        target = _resolve_within(proj, req.video_rel)

        async def _work():
            return await run_qa(project_id, video_path=target, fps=req.fps, ajustar_volume=req.ajustar_volume)

        return await _run_or_enqueue(async_job, batch_id, project_id, "qa", _work,
                                     request_id=request_id, payload=req.model_dump(mode="json"))

    # Streamable HTTP MCP endpoint (/mcp) and Voicebox satellite router (/v1/voice/*)
    app.include_router(
        create_voicebox_router(
            voicebox_service,
            require_api_key=require_api_key,
            require_admin=require_admin,
            run_or_enqueue=_run_or_enqueue,
        )
    )
    app.mount("/mcp", mcp_app)
    return app


app = create_app()
