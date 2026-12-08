"""API HTTP FastAPI + Gateway MCP em :8780 do media8-engine."""

from __future__ import annotations

import logging
import secrets
import shutil
import subprocess
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, status
from fastapi.responses import FileResponse

from media8_engine import (
    __version__,
    asset_curator,
    clients,
    qa_gate,
    scene_builder,
    storage_manager,
    wave_cutter,
)
from media8_engine.config import Settings, get_settings
from media8_engine.gpu_lock import GpuLockManager, inspect_gpu, inspect_runtime_caps
from media8_engine.mcp_gateway import create_mcp_server
from media8_engine.schemas import (
    CutoutRequest,
    GpuLockAcquireRequest,
    GpuLockReleaseRequest,
    PurgeTotalRequest,
    QaRequest,
    ReaAnalyzeRequest,
    RenderRequest,
    SceneCompileRequest,
    SliceBrollRequest,
    StorageTransitionRequest,
    TranscribeProjectRequest,
    WaveCutRequest,
)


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
    for d in (cfg.projects_dir, cfg.library_dir, cfg.archive_warm_dir, cfg.archive_cold_dir, cfg.jobs_dir, cfg.state_dir):
        d.mkdir(parents=True, exist_ok=True)

    from mcp.server.transport_security import TransportSecuritySettings

    gpu_lock = GpuLockManager(cfg.state_dir, default_ttl_sec=cfg.gpu_lock_default_ttl_sec)
    mcp_srv = create_mcp_server(cfg, gpu_lock)
    mcp_app = mcp_srv.streamable_http_app(
        streamable_http_path="/",
        json_response=True,
        stateless_http=True,
        host="0.0.0.0",
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        async with mcp_srv.session_manager.run():
            yield

    app = FastAPI(
        title="Media8 Engine — Orchestrator, Scene Builder, QA OCR GPU & MCP Gateway",
        version=__version__,
        lifespan=lifespan,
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

    @app.get("/health")
    async def health():
        return {
            "status": "ok",
            "version": __version__,
            "gpu": inspect_gpu(),
            "capabilities": inspect_runtime_caps(),
            "gpu_lock": await gpu_lock.status(),
            "storage_backend": cfg.storage_backend,
            "s3_configured": bool(cfg.s3_endpoint and cfg.s3_access_key and cfg.s3_secret_key),
            "s3_endpoint": cfg.s3_endpoint if cfg.storage_backend == "s3" else None,
            "m8_studio_data": str(cfg.m8_studio_data),
        }

    @app.get("/v1/satellites", dependencies=[Depends(require_api_key)])
    async def satellites_health():
        return await clients.probe_satellites(cfg)

    # ---------------- GPU Lock ----------------

    @app.get("/v1/gpu-lock", dependencies=[Depends(require_api_key)])
    async def get_gpu_lock():
        return await gpu_lock.status()

    @app.post("/v1/gpu-lock/acquire", dependencies=[Depends(require_api_key)])
    async def acquire_gpu_lock(req: GpuLockAcquireRequest):
        lease = await gpu_lock.acquire(
            owner=req.owner,
            service=req.service,
            operation=req.operation,
            ttl_sec=req.ttl_sec,
            timeout_sec=req.timeout_sec,
        )
        return lease.__dict__

    @app.post("/v1/gpu-lock/release", dependencies=[Depends(require_api_key)])
    async def release_gpu_lock(req: GpuLockReleaseRequest):
        released = await gpu_lock.release(req.lease_id)
        if not released:
            raise HTTPException(status_code=404, detail="lease_id não encontrado ou já expirado")
        return {"released": req.lease_id}

    # ---------------- Projects & Storage Manager ----------------

    @app.get("/v1/projects", dependencies=[Depends(require_api_key)])
    def list_projects():
        return {"projects": storage_manager.list_all_projects(cfg)}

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
        _validate_id(project_id)
        try:
            return storage_manager.transition_tier(cfg, project_id, req.target_tier, keep_renders_in_cold=req.keep_renders_in_cold)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/v1/projects/{project_id}/storage/hydrate-check", dependencies=[Depends(require_api_key)])
    def storage_hydrate_check(project_id: str):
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

    # ---------------- Wave-Cutter & WhisperX ----------------

    @app.post("/v1/projects/{project_id}/noise-check", dependencies=[Depends(require_api_key)])
    def project_noise_check(project_id: str, target_rel: str | None = None):
        _validate_id(project_id)
        try:
            return wave_cutter.run_noise_check(cfg, project_id, target_rel=target_rel)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/v1/projects/{project_id}/wave-cut", dependencies=[Depends(require_api_key)])
    async def project_wave_cut(project_id: str, req: WaveCutRequest):
        _validate_id(project_id)
        async with gpu_lock.hold(owner="http", service="media8-wave", operation=f"wave_cut:{project_id}"):
            return wave_cutter.run_wave_cut(
                cfg,
                project_id,
                req.edl_manual,
                grade=req.grade,
                limiar=req.limiar,
                crf=req.crf,
                fps=req.fps,
            )

    @app.post("/v1/projects/{project_id}/transcribe", dependencies=[Depends(require_api_key)])
    async def project_transcribe(project_id: str, req: TranscribeProjectRequest):
        _validate_id(project_id)
        proj = cfg.projects_dir / project_id
        target = _resolve_within(proj, req.source_rel)
        res = await clients.transcribe_via_whisperx(
            cfg,
            gpu_lock,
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
        return {"project_id": project_id, "saved_to": str(out), **res}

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
    def slice_broll(project_id: str, req: SliceBrollRequest):
        _validate_id(project_id)
        proj = cfg.projects_dir / project_id
        src = _resolve_within(cfg.m8_studio_data, req.source_rel_or_abs) if Path(req.source_rel_or_abs).is_absolute() else _resolve_within(proj, req.source_rel_or_abs)
        return asset_curator.slice_continuous_broll(
            cfg,
            project_id,
            source_path=src,
            start=req.start,
            duration=req.duration,
            output_name=req.output_name,
            width=req.width,
            fps=req.fps,
        )

    @app.post("/v1/projects/{project_id}/cutout", dependencies=[Depends(require_api_key)])
    async def cutout_25d(project_id: str, req: CutoutRequest):
        _validate_id(project_id)
        proj = cfg.projects_dir / project_id
        src = _resolve_within(proj, req.source_rel)
        clip_tmp = proj / "derived" / "cutouts" / f".src_{Path(req.output_name).stem}.mp4"
        clip_tmp.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-ss", f"{req.start:.3f}", "-i", str(src), "-t", f"{req.duration:.3f}",
             "-c:v", "h264_nvenc" if cfg.media8_use_nvenc else "libx264", "-preset", "p4" if cfg.media8_use_nvenc else "veryfast",
             "-an", "-pix_fmt", "yuv420p", str(clip_tmp)],
            check=True,
        )
        ext = ".webm" if req.profile == "webm-alpha" else ".mov"
        out_name = req.output_name if req.output_name.endswith(ext) else f"{req.output_name}{ext}"
        out_file = proj / "derived" / "cutouts" / out_name
        res = await clients.cutout_via_bgremover(
            cfg,
            gpu_lock,
            clip_path=clip_tmp,
            out_path=out_file,
            mode=req.mode,
            prompts=req.prompts,
            exclude_prompts=req.exclude_prompts,
            points=req.points,
            profile=req.profile,
            feather_px=req.feather_px,
            morph_close_px=req.morph_close_px,
            fill_holes_max_area=req.fill_holes_max_area,
        )
        hf_cutouts = proj / "hf" / "assets" / "cutouts"
        hf_cutouts.mkdir(parents=True, exist_ok=True)
        shutil.copy2(out_file, hf_cutouts / out_name)
        return {**res, "hf_asset": f"assets/cutouts/{out_name}"}

    # ---------------- REA-Video Reference Proxy ----------------

    @app.post("/v1/rea/analyze", dependencies=[Depends(require_api_key)])
    async def rea_analyze(req: ReaAnalyzeRequest):
        target = _resolve_within(cfg.m8_studio_data, req.server_path)
        return await clients.analyze_reference_via_rea(
            cfg, gpu_lock, server_path=target, lang=req.lang, ocr=req.ocr, stems=req.stems, packaging=req.packaging
        )

    # ---------------- Scene Builder, Render & QA Gate ----------------

    @app.post("/v1/projects/{project_id}/scene-compile", dependencies=[Depends(require_api_key)])
    def scene_compile(project_id: str, req: SceneCompileRequest):
        _validate_id(project_id)
        try:
            return scene_builder.compile_project_scenes(cfg, project_id, req.spec, force_unlocked_only=req.force_unlocked_only)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/v1/projects/{project_id}/render", dependencies=[Depends(require_api_key)])
    async def render_project(project_id: str, req: RenderRequest):
        _validate_id(project_id)
        proj = cfg.projects_dir / project_id
        raw_out = proj / "renders" / f"raw_{req.output_name}"
        render_res = await clients.render_project_via_hf(
            cfg, gpu_lock, project_hf_dir=proj / "hf", output_mp4=raw_out, quality=req.quality, fps=req.fps, gpu=req.gpu
        )
        final_out = proj / "renders" / req.output_name
        if req.soundtrack_path:
            trk = _resolve_within(cfg.m8_studio_data, req.soundtrack_path)
            qa_gate.mix_soundtrack(cfg, project_id, input_video=raw_out, track_path=trk, output_video=final_out)
        else:
            shutil.copy2(raw_out, final_out)
        qa_res = None
        if req.run_qa:
            async with gpu_lock.hold(owner="http", service="media8-qa", operation=f"portao:{project_id}"):
                qa_res = qa_gate.run_portao_qa(cfg, project_id, video_path=final_out, ajustar_volume=True)
        return {"render": render_res, "final_mp4": str(final_out), "qa": qa_res}

    @app.post("/v1/projects/{project_id}/qa", dependencies=[Depends(require_api_key)])
    async def project_qa(project_id: str, req: QaRequest):
        _validate_id(project_id)
        proj = cfg.projects_dir / project_id
        target = _resolve_within(proj, req.video_rel)
        async with gpu_lock.hold(owner="http", service="media8-qa", operation=f"portao:{project_id}"):
            return qa_gate.run_portao_qa(cfg, project_id, video_path=target, fps=req.fps, ajustar_volume=req.ajustar_volume)

    # Streamable HTTP MCP endpoint (/mcp)
    app.mount("/mcp", mcp_app)
    return app


app = create_app()
