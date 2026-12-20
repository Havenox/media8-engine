"""Gateway MCP (Streamable HTTP em /mcp) para orquestração pelo Agente Comercial."""

from __future__ import annotations

import asyncio
import json
from functools import partial, wraps
from inspect import iscoroutinefunction, signature
from pathlib import Path
from typing import Any
from typing import Literal

from fastapi import HTTPException
from mcp.server.mcpserver import MCPServer

from media8_engine import asset_curator, asset_library, brand_kits, camera_captions, clients, overlay_profiles, qa_gate, scene_builder, storage_manager, transfer, url_ingest, wave_cutter
from media8_engine.config import Settings
from . import edit_presets, rea_series, render_approval
from media8_engine.gpu_lock import GpuLockManager, inspect_gpu_async, inspect_runtime_caps
from media8_engine.job_queue import EngineJobQueue, JobRequest
from media8_engine.schemas import IngestUrlRequest
from media8_engine.storage_guard import guarded_work, mutation
from media8_engine.drive_api import guide_legacy
from media8_engine.drive_ingest import DriveIngestion, IngestRequest, ScanRequest, Selection
from media8_engine import voicebox_mcp


def create_mcp_server(settings: Settings, gpu_lock: GpuLockManager, job_queue: EngineJobQueue | None = None,
                      *, run_qa=None, run_transcription=None, portaria_cpu=None, drive=None,
                      voicebox_service=None, gpu_observer=None, satellite_prober=None) -> MCPServer:
    qa_runner = run_qa
    mcp = MCPServer("media8-engine")
    drive = drive or DriveIngestion(settings, job_queue, gpu_lock, portaria_cpu)

    def enqueue(work, *, project_id, operation, request_id, batch_id, payload, needs_resource=True):
        if job_queue is None:
            raise HTTPException(503, detail={"code": "job_queue_unavailable"})
        return job_queue.submit_async(
            work, project_id=project_id, operation=operation, batch_id=batch_id,
            requires_resource=needs_resource, request=JobRequest.from_payload(request_id, payload, batch_id),
        )

    def ticket_json(ticket):
        return json.dumps({**ticket, "status_url": f"/v1/jobs/{ticket['job_id']}"}, ensure_ascii=False)

    def project_tool(fn=None, *, operation=None):
        if fn is None:
            return partial(project_tool, operation=operation)
        params = signature(fn)

        def slug(args, kwargs):
            return params.bind(*args, **kwargs).arguments.get("project_id")

        if iscoroutinefunction(fn):
            @wraps(fn)
            async def guarded(*args, **kwargs):
                if operation and kwargs.get("async_job") and (operation != "visual_qa" or kwargs.get("capture")):
                    bound = params.bind(*args, **kwargs)
                    bound.apply_defaults()
                    payload = dict(bound.arguments)
                    payload.pop("async_job")
                    request_id = payload.pop("request_id")
                    batch_id = payload.pop("batch_id")
                    project_id = payload["project_id"]

                    async def work():
                        return json.loads(await fn(**payload))

                    try:
                        ticket = enqueue(
                            guarded_work(settings, project_id, work),
                            project_id=project_id, operation=operation, request_id=request_id,
                            batch_id=batch_id, payload=payload,
                        )
                        return ticket_json(ticket)
                    except HTTPException as exc:
                        return json.dumps({"status_code": exc.status_code, "detail": exc.detail}, ensure_ascii=False)
                with mutation(settings, slug(args, kwargs)):
                    return await fn(*args, **kwargs)
        else:
            @wraps(fn)
            def guarded(*args, **kwargs):
                with mutation(settings, slug(args, kwargs)):
                    return fn(*args, **kwargs)
        return mcp.tool()(guarded)

    @project_tool(operation="visual_qa")
    async def m8_visual_qa_artifacts(
        project_id: str, capture: bool = False,
        async_job: bool = False, request_id: str | None = None, batch_id: str | None = None,
    ) -> str:
        """Consulta as evidências, ou gera a folha usando a fila do renderer."""
        from . import visual_qa
        artifact = await visual_qa.capture_composition(settings, gpu_lock, project_id) if capture else None
        report = visual_qa.report(settings, project_id)
        if artifact is not None:
            report["performance"] = artifact.get("performance", {})
        return json.dumps(report, ensure_ascii=False)

    @project_tool
    def m8_visual_qa_verdict(project_id:str, verdict:dict[str,Any]) -> str:
        """Registra um parecer visual vinculado à revisão e ao hash."""
        from . import visual_qa
        return json.dumps(visual_qa.verdict(settings,project_id,verdict),ensure_ascii=False)

    @mcp.tool()
    def m8_skills_list() -> str:
        """Lista metadados dos pacotes instalados."""
        from .skill_registry import listing
        return json.dumps(listing(settings),ensure_ascii=False)

    @mcp.tool()
    def m8_skills_read(skill_id: str,version:str,reference:str|None=None) -> str:
        """Lê instruções, bridge ou uma referência declarada pelo pacote."""
        from .skill_registry import instructions
        return json.dumps(instructions(settings,skill_id,version,reference),ensure_ascii=False)

    @mcp.tool()
    def m8_ref_profiles_list(platform: str | None=None, stable_id: str | None=None, sha256: str | None=None) -> str:
        """Consulta análises de referência publicadas por plataforma e ID ou por SHA-256."""
        from . import ref_profiles as refs
        return json.dumps(refs.catalog(refs.library_root(settings),platform,stable_id,sha256))

    @mcp.tool()
    def m8_ref_profile_read(profile_id:str,revision:int,pointer:str | None=None,episode_id:str | None=None) -> str:
        """Lê o índice ou um trecho por JSON Pointer. O ponteiro vazio devolve o breakdown completo."""
        from . import ref_profiles as refs
        root=refs.library_root(settings)
        directory = refs.revision_dir(root, profile_id, revision)
        if episode_id is not None:
            from .editorial_schema import pointer as select
            episode = edit_presets.read(rea_series.episode_file(root, directory, episode_id, "breakdown.json"))
            return json.dumps(select(episode, pointer or ""), ensure_ascii=False)
        if pointer is not None:
            return json.dumps(refs.evidence(root,profile_id,revision,pointer),ensure_ascii=False)
        document = edit_presets.read(directory / "profile.json")
        document.setdefault("scope", "single")
        return json.dumps(document, ensure_ascii=False)

    @mcp.tool()
    async def m8_rea_analyze_series(request: rea_series.SeriesRequest) -> str:
        """Enfileira uma série ordenada para produzir um ref-profile. Retorna job, lote e cobertura."""
        if job_queue is None:
            raise RuntimeError("Job queue indisponível")
        return json.dumps(rea_series.enqueue(settings, gpu_lock, job_queue, request), ensure_ascii=False)

    @mcp.tool()
    def m8_edit_presets_list() -> str:
        """Lista os edit-presets e identifica a seleção padrão da biblioteca."""
        root = settings.library_dir
        return json.dumps({"edit_presets": edit_presets.catalog(root),
                           "default_edit_preset_id": edit_presets.initialize(root)["default_edit_preset_id"]})

    @mcp.tool()
    def m8_edit_preset_read(preset_id: str) -> str:
        """Lê um edit-preset por ID ou ID@versão."""
        edit_presets.initialize(settings.library_dir)
        return json.dumps(edit_presets.get(settings.library_dir, preset_id))

    @mcp.tool()
    def m8_edit_preset_save(document: dict[str, Any], parent: str | None = None) -> str:
        """Publica o registro completo ou deriva uma nova publicação a partir de parent."""
        root = settings.library_dir
        edit_presets.initialize(root)
        if parent is not None:
            return json.dumps(edit_presets.derive(root, parent, document))
        if document.get("type") != "edit-preset":
            raise ValueError("/type: esperado edit-preset")
        return json.dumps(edit_presets.publish(root, document))

    @mcp.tool()
    async def m8_health_and_gpu_status() -> str:
        """Retorna saúde da RTX 5070, GPU Lock atual e status dos 7 serviços satélites (:8765, :8770, :8785, :3010, :9847, :8790, :8795)."""
        gpu = await inspect_gpu_async(settings, observer=gpu_observer)
        caps = inspect_runtime_caps()
        lock_state = await gpu_lock.status()
        sats = await (satellite_prober.probe() if satellite_prober is not None else clients.probe_satellites(settings))
        return json.dumps({"gpu": gpu, "capabilities": caps, "gpu_lock": lock_state, "satellites": sats}, ensure_ascii=False, indent=2)

    @mcp.tool()
    def m8_projects_list() -> str:
        """Lista todos os projetos (HOT em SSD local + WARM/COLD em S3 ou local) com tamanhos e URL do hf-studio."""
        return json.dumps({"projects": storage_manager.list_all_projects(settings)}, ensure_ascii=False, indent=2)

    @mcp.tool()
    def m8_project_inspect(project_id: str) -> str:
        """Retorna o estado de armazenamento, manifestos e URL no Studio de um projeto específico."""
        return json.dumps(storage_manager.project_storage_status(settings, project_id), ensure_ascii=False, indent=2)

    @mcp.tool()
    def m8_noise_check(project_id: str, target_rel: str | None = None) -> str:
        """Mede ruído de fundo (SNR dB), saturação e eco nas fontes em inbox/ ou caminho relativo do projeto."""
        return json.dumps(wave_cutter.run_noise_check(settings, project_id, target_rel), ensure_ascii=False, indent=2)

    @project_tool(operation="transcribe")
    async def m8_transcribe_project(
        project_id: str,
        source_rel: str = "hf/assets/cut.mp4",
        language: str = "pt",
        diarize: bool = False,
        align_wave: bool = True,
        async_job: bool = False,
        request_id: str | None = None,
        batch_id: str | None = None,
    ) -> str:
        """Transcreve e alinha palavra-a-palavra no WhisperX GPU (:8770) e opcionalmente mede o início real na onda."""
        proj = settings.projects_dir / project_id
        target = transfer._resolve_strict(proj, wave_cutter.resolve_cut_source(proj, source_rel))
        options = dict(server_path=target, language=language, diarize=diarize, align=True)
        res = (await run_transcription(**options) if run_transcription is not None
               else await clients.transcribe_via_whisperx(settings, gpu_lock, **options))
        out_json = proj / "recipe" / "whisperx.json"
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
        wave_align = None
        if align_wave and (res.get("words") or res.get("segments")) and target.is_file():
            try:
                wave_align = await asyncio.to_thread(wave_cutter.run_word_wave_align, settings, project_id, source_rel=source_rel)
            except Exception as exc:
                wave_align = {"error": str(exc)}
        return json.dumps(
            {
                "project_id": project_id,
                "saved_to": str(out_json),
                "segments_count": len(res.get("segments") or []),
                "words_count": len(res.get("words") or []),
                "word_wave_align": wave_align,
                "timings": res.get("timings"),
            },
            ensure_ascii=False,
            indent=2,
        )

    @project_tool(operation="wave_cut")
    async def m8_wave_cut_and_grade(
        project_id: str,
        edl_manual: dict[str, Any],
        grade: str | None = None,
        limiar: float | None = None,
        async_job: bool = False,
        request_id: str | None = None,
        batch_id: str | None = None,
    ) -> str:
        """Executa corte na onda (<0,25s), render NVENC (-g 12), color grading e detecção facial YuNet."""
        async with gpu_lock.hold(owner="mcp", service="media8-engine", operation=f"wave_cut:{project_id}"):
            res = await asyncio.to_thread(wave_cutter.run_wave_cut, settings, project_id, edl_manual, grade=grade, limiar=limiar)
        return json.dumps(res, ensure_ascii=False, indent=2)

    @project_tool(operation="rea_analyze")
    async def m8_rea_analyze_reference(
        server_path: str = "",
        project_id: str = "",
        rel_path: str = "",
        lang: str = "en",
        async_job: bool = False,
        request_id: str | None = None,
        batch_id: str | None = None,
    ) -> str:
        """Executa engenharia reversa de um vídeo de referência no rea-video (:8785) via server_path ou project_id+rel_path."""
        target = transfer.resolve_rea_target(
            settings,
            server_path=server_path or None,
            project_id=project_id or None,
            rel_path=rel_path or None,
        )
        from .ref_profiles import bind
        res = await clients.analyze_reference_via_rea(settings, gpu_lock, server_path=target, lang=lang)
        bind(settings, project_id, res)
        return json.dumps(res, ensure_ascii=False, indent=2)

    @project_tool
    def m8_assets_contact_sheet(project_id: str) -> str:
        """Indexa inbox/ por sha256 e gera contact_sheet.jpg compacta para decisão semântica do agente."""
        return json.dumps(asset_curator.build_contact_sheet(settings, project_id), ensure_ascii=False, indent=2)

    @project_tool(operation="slice_broll")
    async def m8_assets_slice_broll(
        project_id: str,
        source_rel: str,
        start: float,
        duration: float,
        output_name: str,
        async_job: bool = False,
        request_id: str | None = None,
        batch_id: str | None = None,
    ) -> str:
        """Extrai B-roll contínuo em h264_nvenc para hf/assets/stock/."""
        proj = settings.projects_dir / project_id
        src = (proj / source_rel).resolve() if not Path(source_rel).is_absolute() else Path(source_rel).resolve()
        res = await asyncio.to_thread(
            asset_curator.slice_continuous_broll, settings,
            project_id,
            source_path=src,
            start=start,
            duration=duration,
            output_name=output_name,
        )
        return json.dumps(res, ensure_ascii=False, indent=2)

    @project_tool(operation="cutout")
    async def m8_cutout_25d(
        project_id: str,
        start: float,
        duration: float,
        output_name: str,
        source_rel: str = "hf/assets/cut.mp4",
        mode: str = "prompt",
        prompts: list[str] | None = None,
        exclude_prompts: list[str] | None = None,
        feather_px: float | None = None,
        morph_close_px: int | None = None,
        fill_holes_max_area: int | None = None,
        profile: Literal["webm-alpha", "prores4444"] = "webm-alpha",
        points: list[dict[str, Any]] | None = None,
        async_job: bool = False,
        request_id: str | None = None,
        batch_id: str | None = None,
    ) -> str:
        """Fatia janela exata do vídeo e envia ao background-remover (:8765) com a seleção de máscara da receita."""
        proj = settings.projects_dir / project_id
        src = transfer._resolve_strict(proj, wave_cutter.resolve_cut_source(proj, source_rel))
        ext = ".webm" if profile == "webm-alpha" else ".mov"
        safe_name = asset_curator.normalize_asset_output_name(
            output_name, strip_prefixes=asset_curator.CUTOUT_PREFIXES, default_ext=ext,
        )
        rel = f"hf/assets/cutouts/{safe_name}"
        res = await clients.cutout_via_bgremover(
            settings, gpu_lock, clip_path=src, out_path=proj / rel, window=(start, duration),
            mode=mode, project_id=project_id, prompts=prompts, exclude_prompts=exclude_prompts,
            points=points, profile=profile, feather_px=feather_px,
            morph_close_px=morph_close_px, fill_holes_max_area=fill_holes_max_area,
        )
        if res.get("status") != "mask_review_required":
            stored = Path(res["output"]).relative_to(proj)
            res.update(hf_asset=stored.relative_to("hf").as_posix(), stored_path=stored.as_posix())
        return json.dumps(res, ensure_ascii=False, indent=2)

    @project_tool
    def m8_scene_compile_hyperframes(
        project_id: str,
        spec: dict[str, Any],
        force_unlocked_only: bool = True,
    ) -> str:
        """Compila cenas HTML/GSAP em 3 camadas (edit-preset + Brand-Kit + overrides) preservando cenas locked."""
        res = scene_builder.compile_project_scenes(settings, project_id, spec, force_unlocked_only=force_unlocked_only)
        return json.dumps(res, ensure_ascii=False, indent=2)

    @project_tool
    def m8_project_approve(
        project_id: str, composition_hash: str, approval_note: str,
        approved_by: str = "editor", acknowledge_qa_warnings: bool = False,
    ) -> str:
        """Registra a aprovação expressa pelo editor para a composição que ele revisou."""
        request = render_approval.ApprovalRequest(
            composition_hash=composition_hash, approval_note=approval_note,
            approved_by=approved_by, acknowledge_qa_warnings=acknowledge_qa_warnings,
        )
        try:
            return json.dumps(render_approval.approve(settings, project_id, request), ensure_ascii=False)
        except HTTPException as exc:
            return json.dumps({"status_code": exc.status_code, "detail": exc.detail}, ensure_ascii=False)

    @project_tool
    async def m8_render_and_qa(
        project_id: str,
        quality: Literal["draft", "standard", "delivery", "high"] = "delivery",
        output_name: str = "final.mp4",
        soundtrack_path: str | None = None,
        run_qa: bool = True,
        visual_qa_mode: Literal["review", "autopilot"] = "review",
        autopilot_authorized: bool = False,
        authorization_note: str | None = None,
        async_job: bool = False,
        batch_id: str | None = None,
        retain_intermediate: bool = False,
        request_id: str | None = None,
    ) -> str:
        """Renderiza no hf-renderer GPU (:9847), aplica mixagem (-14 LUFS) opcional e valida via qa-gate. retain_intermediate=True guarda o render bruto quando houver mixagem. Com async_job=True retorna job_id imediato."""
        from . import visual_qa
        try:
            if async_job and job_queue is None:
                raise HTTPException(503, detail={"code": "job_queue_unavailable"})
            payload = {
                "quality": quality, "output_name": output_name, "soundtrack_path": soundtrack_path,
                "run_qa": run_qa, "visual_qa_mode": visual_qa_mode,
                "autopilot_authorized": autopilot_authorized, "authorization_note": authorization_note,
                "retain_intermediate": retain_intermediate,
            }
            request = JobRequest.from_payload(request_id, payload, batch_id) if async_job else None
            if async_job and (existing := job_queue.existing_ticket(project_id, "render", request)):
                return ticket_json(existing)
            visual_qa.project(settings, project_id)
            expected, alerts = await render_approval.prepare(
                settings, project_id, quality=quality, mode=visual_qa_mode,
                authorized=autopilot_authorized, note=authorization_note, defer_capture=async_job,
            )
        except HTTPException as exc:
            return json.dumps({"status_code": exc.status_code, "detail": exc.detail}, ensure_ascii=False)

        async def before_dispatch():
            await render_approval.revalidate(settings, project_id, expected, mode=visual_qa_mode)

        async def _work() -> dict[str, Any]:
            current_alerts = alerts
            if async_job and expected and visual_qa_mode == "autopilot":
                _, current_alerts = await render_approval.revalidate(settings, project_id, expected, mode=visual_qa_mode)
            render_res, final_out, final_sec = await qa_gate.publish_render(
                settings, gpu_lock, project_id, output_name=output_name,
                track_path=Path(soundtrack_path) if soundtrack_path else None,
                retain_intermediate=retain_intermediate, quality=quality, gpu=True,
                **({"before_dispatch": before_dispatch} if expected else {}),
            )
            qa_res = None
            if run_qa and qa_runner is not None:
                qa_res = await qa_runner(project_id, video_path=final_out)
            elif run_qa:
                async with gpu_lock.hold(owner="mcp", service="media8-qa", operation=f"portao:{project_id}"):
                    qa_res = await asyncio.to_thread(qa_gate.run_portao_qa, settings, project_id, video_path=final_out)
            return {"render": render_res, "final_mp4": str(final_out), "qa": qa_res,
                    "performance": {"final_copy_or_mix_sec": final_sec},
                    "visual_qa_alerts": current_alerts, **(expected or {})}

        try:
            if async_job:
                ticket = job_queue.submit_async(
                    guarded_work(settings, project_id, _work), project_id=project_id, operation="render",
                    batch_id=batch_id, requires_resource=True, initial_progress=expected,
                    request=request, ticket_fields=expected,
                )
                return ticket_json(ticket)
            return json.dumps(await _work(), ensure_ascii=False, indent=2)
        except HTTPException as exc:
            return json.dumps({"status_code": exc.status_code, "detail": exc.detail}, ensure_ascii=False)

    @project_tool(operation="qa")
    async def m8_qa_project(
        project_id: str, video_rel: str = "renders/final.mp4", fps: float = 3.0,
        ajustar_volume: bool | None = None,
        async_job: bool = False, request_id: str | None = None, batch_id: str | None = None,
    ) -> str:
        """Valida um vídeo publicado. Com async_job=True devolve um ticket de job."""
        root = settings.projects_dir / project_id
        path = transfer._resolve_strict(root, root / video_rel)
        if qa_runner is not None:
            result = await qa_runner(project_id, video_path=path, fps=fps, ajustar_volume=ajustar_volume)
        else:
            async with gpu_lock.hold(owner="mcp", service="media8-qa", operation=f"portao:{project_id}"):
                result = await asyncio.to_thread(qa_gate.run_portao_qa, settings, project_id,
                                                 video_path=path, fps=fps, ajustar_volume=ajustar_volume)
        return json.dumps(result, ensure_ascii=False)

    @mcp.tool()
    def m8_storage_transition(project_id: str, target_tier: str, keep_renders_in_cold: bool = True) -> str:
        """Move explicitamente o projeto entre HOT, WARM e COLD. Em S3, WARM v2 preserva 100% da árvore visível do projeto, incluindo inbox/, inbox/references/, hf/, derived/, renders/, recipe/ e diretórios vazios. Usa CAS SHA-256 e bundle Zstd 3, com verificação integral antes de liberar o SSD. WARM v2 → HOT restaura a árvore e retém a geração para rollback. COLD v2 guarda recipe/ e, por padrão, os renders em cold.tar.zst com seus caminhos relativos preservados. Com keep_renders_in_cold=False, guarda só recipe/."""
        res = storage_manager.transition_tier(settings, project_id, target_tier, keep_renders_in_cold=keep_renders_in_cold)  # type: ignore[arg-type]
        return json.dumps(res, ensure_ascii=False, indent=2)

    @mcp.tool()
    def m8_storage_hydrate_check(project_id: str) -> str:
        """Confere os originais esperados pelo manifesto disponível, principalmente em COLD ou snapshots S3 legados v1. Use o resultado para orientar a reidratação manual. WARM v2 preserva integralmente o inbox/ visível e o restaura ao voltar para HOT."""
        return json.dumps(storage_manager.verify_hydrate_inputs(settings, project_id), ensure_ascii=False, indent=2)

    @mcp.tool()
    def m8_purge_total(project_id: str, confirm: bool, confirm_slug: str) -> str:
        """Apaga 100% do projeto (comando bomba nuclear). Requer confirm=True e confirm_slug == project_id."""
        return json.dumps(storage_manager.purge_total(settings, project_id, confirm=confirm, confirm_slug=confirm_slug), ensure_ascii=False, indent=2)

    @mcp.tool()
    def m8_project_files(project_id: str, scope: str = "all") -> str:
        """Lista arquivos e links de download de um projeto HOT (inbox, derived, recipe, hf, renders)."""
        return json.dumps(transfer.list_project_files(settings, project_id, scope=scope), ensure_ascii=False, indent=2)

    @mcp.tool()
    def m8_project_words(
        project_id: str,
        start: float | None = None,
        end: float | None = None,
        source: str = "auto",
    ) -> str:
        """Retorna palavras com timestamps (onda ou whisperx) e pontos de corte do projeto."""
        return json.dumps(
            camera_captions.get_project_words_payload(settings, project_id, start=start, end=end, source=source),
            ensure_ascii=False,
            indent=2,
        )

    @mcp.tool()
    def m8_brand_kits_list() -> str:
        """Lista os Brand Kits disponíveis em library/brand-kits/ com cores e herança."""
        return json.dumps({"brand_kits": scene_builder.list_brand_kits(settings)}, ensure_ascii=False, indent=2)

    @mcp.tool()
    def m8_sfx_types_list() -> str:
        """Lista os 21 tipos de SFX suportados por plano_sfx e trilhas musicais disponíveis."""
        return json.dumps(camera_captions.list_sfx_library(settings), ensure_ascii=False, indent=2)

    @mcp.tool()
    async def m8_ingest_url(
        url: str,
        intent: str = "inspect",
        project_id: str | None = None,
        target_name: str | None = None,
        subdir: str = "",
        overwrite: bool = False,
        lang: str = "en",
        max_height: int | None = None,
        prepare_broll: bool = True,
        max_resolution: str | None = None,
        normalize_mode: str | None = None,
        normalize: Literal["auto", "off"] = "auto",
        ref_resolution: Literal["720p", "1080p"] = "720p",
        async_job: bool = False,
        request_id: str | None = None,
        batch_id: str | None = None,
    ) -> str:
        """Inspeciona vídeo ou salva mídia via Portaria conforme intent. Use stored_path na receita. normalize='off' preserva os bytes recebidos. ref_resolution controla o perfil save_reference. Para retorno binário use m8 ingest-url --intent return."""
        guide_legacy(url, intent, project_id)
        if intent == "return":
            raise ValueError("intent='return' devolve MP4 binário por streaming; use CLI `m8 ingest-url --intent return --out arquivo.mp4` ou POST /v1/ingest-url.")
        req = IngestUrlRequest(
            url=url,
            intent=intent,  # type: ignore[arg-type]
            project_id=project_id,
            target_name=target_name,
            subdir=subdir,
            overwrite=overwrite,
            lang=lang,  # type: ignore[arg-type]
            max_height=max_height,
            prepare_broll=prepare_broll,
            max_resolution=max_resolution,
            normalize_mode=normalize_mode,
            normalize=normalize,
            ref_resolution=ref_resolution,
        )
        if async_job and intent != "inspect":
            async def work():
                return await url_ingest.handle_ingest_url(settings, gpu_lock, req, cpu_pool=portaria_cpu)

            try:
                ticket = enqueue(
                    guarded_work(settings, project_id, work) if intent == "rea_analyze" else work,
                    project_id=project_id, operation=f"ingest_url:{intent}", request_id=request_id,
                    batch_id=batch_id, payload=req.model_dump(mode="json"), needs_resource=intent == "rea_analyze",
                )
                return ticket_json(ticket)
            except HTTPException as exc:
                return json.dumps({"status_code": exc.status_code, "detail": exc.detail}, ensure_ascii=False)
        if intent == "rea_analyze":
            with mutation(settings, project_id):
                res = await url_ingest.handle_ingest_url(settings, gpu_lock, req, cpu_pool=portaria_cpu)
        else:
            res = await url_ingest.handle_ingest_url(settings, gpu_lock, req, cpu_pool=portaria_cpu)
        return json.dumps(res, ensure_ascii=False, indent=2)

    @mcp.tool()
    async def m8_drive_scan(project_id: str, links: list[str] | None = None) -> dict:
        """Descobre metadados do Drive sem baixar mídia. Omita links para reescanear fontes vinculadas."""
        return await drive.scan(project_id, ScanRequest(links=links))

    @mcp.tool()
    def m8_drive_sources(project_id: str, scan_id: str | None = None,
                         cursor: str | None = None, limit: int = 100) -> dict:
        """Lista fontes, itens da árvore e recibos. Siga next_cursor para ler a página seguinte."""
        return drive.sources(project_id, scan_id, cursor, limit)

    @mcp.tool()
    async def m8_drive_ingest(project_id: str, scan_id: str, items: list[Selection],
                              request_id: str | None = None, batch_id: str | None = None) -> dict:
        """Ingere apenas os drive_file_id selecionados. Consulte m8_job_status e use o stored_path."""
        return await drive.ingest(project_id, IngestRequest(
            scan_id=scan_id, items=items, request_id=request_id, batch_id=batch_id,
        ))

    @mcp.tool()
    def m8_brand_kit_save(
        kit_id: str,
        name: str = "",
        version: str = "1.0.0",
        identity_tokens: dict[str, Any] | None = None,
        editorial_defaults: dict[str, Any] | None = None,
        inherits: str | None = None,
        colors: dict[str, Any] | None = None,
        fonts: dict[str, Any] | None = None,
        rules: dict[str, Any] | None = None,
        grade_preset: str = "natural",
        voice: dict[str, Any] | None = None,
        editorial_directives: list[str] | None = None,
        avoid_rules: list[str] | None = None,
        reference_sources: list[dict[str, Any]] | None = None,
        source_project: str | None = None,
        reason: str = "Criação via briefing/referência",
        overwrite: bool = False,
    ) -> str:
        """Cria e persiste um novo Brand Kit reutilizável em library/brand-kits/ com versionamento."""
        if identity_tokens is not None or editorial_defaults is not None:
            payload: dict[str, Any] = {
                "schema_version": 1, "id": kit_id, "version": version, "type": "Brand-Kit",
                "identity_tokens": identity_tokens or {}, "editorial_defaults": editorial_defaults or {},
            }
            if voice is not None:
                payload["voice"] = voice
            return json.dumps(edit_presets.publish(settings.library_dir, payload))
        res = brand_kits.create_brand_kit(
            settings,
            {
                "id": kit_id,
                "name": name,
                "inherits": inherits,
                "colors": colors or {},
                "fonts": fonts or {},
                "rules": rules or {},
                "grade_preset": grade_preset,
                "voice": voice,
                "editorial_directives": editorial_directives or [],
                "avoid_rules": avoid_rules or [],
                "reference_sources": reference_sources or [],
                "source_project": source_project,
                "reason": reason,
                "overwrite": overwrite,
            },
        )
        return json.dumps(res, ensure_ascii=False, indent=2)

    @mcp.tool()
    def m8_brand_kit_evolve(
        kit_id: str,
        reason: str,
        identity_tokens: dict[str, Any] | None = None,
        editorial_defaults: dict[str, Any] | None = None,
        colors: dict[str, Any] | None = None,
        fonts: dict[str, Any] | None = None,
        rules: dict[str, Any] | None = None,
        voice: dict[str, Any] | None = None,
        add_editorial_directives: list[str] | None = None,
        add_avoid_rules: list[str] | None = None,
        source_project: str | None = None,
    ) -> str:
        """Evolui incrementalmente um Brand Kit existente com preferências aprendidas, incrementando versão e changelog."""
        if identity_tokens is not None or editorial_defaults is not None:
            patch: dict[str, Any] = {
                "identity_tokens": identity_tokens or {}, "editorial_defaults": editorial_defaults or {},
            }
            if voice is not None:
                patch["voice"] = voice
            return json.dumps(edit_presets.evolve_kit(settings.library_dir, kit_id, patch))
        res = brand_kits.evolve_brand_kit(
            settings,
            kit_id,
            {
                "reason": reason,
                "colors": colors or {},
                "fonts": fonts or {},
                "rules": rules or {},
                "voice": voice,
                "add_editorial_directives": add_editorial_directives or [],
                "add_avoid_rules": add_avoid_rules or [],
                "source_project": source_project,
            },
        )
        return json.dumps(res, ensure_ascii=False, indent=2)

    @project_tool
    def m8_project_feedback_log(
        project_id: str,
        note: str | None = None,
        scope: str = "project",
        rule_patch: dict[str, Any] | None = None,
        add_editorial_directives: list[str] | None = None,
        add_avoid_rules: list[str] | None = None,
        apply_override: bool = True,
        promote_to_brand_kit: str | None = None,
    ) -> str:
        """Registra ajuste da rodada em feedback_log.jsonl (aplicando override e/ou promovendo ao Brand Kit) ou consulta histórico quando note for omitido."""
        if not note:
            return json.dumps(brand_kits.list_project_feedback(settings, project_id), ensure_ascii=False, indent=2)
        res = brand_kits.record_project_feedback(
            settings,
            project_id,
            {
                "note": note,
                "scope": scope,
                "rule_patch": rule_patch or {},
                "add_editorial_directives": add_editorial_directives or [],
                "add_avoid_rules": add_avoid_rules or [],
                "apply_override": apply_override,
                "promote_to_brand_kit": promote_to_brand_kit,
            },
        )
        return json.dumps(res, ensure_ascii=False, indent=2)

    @mcp.tool()
    def m8_job_status(job_id: str) -> str:
        """Consulta o status e resultado de um job assíncrono enfileirado via ?async_job=true."""
        if job_queue is None:
            raise RuntimeError("Job queue indisponível")
        rec = job_queue.get_job(job_id)
        if not rec:
            raise FileNotFoundError(f"Job não encontrado: {job_id}")
        return json.dumps(rec, ensure_ascii=False, indent=2, default=str)

    @mcp.tool()
    def m8_batch_status(batch_id: str) -> str:
        """Consulta resumo consolidado de um lote (`batch_id`) com totais e itens individuais."""
        if job_queue is None:
            raise RuntimeError("Job queue indisponível")
        return json.dumps(job_queue.get_batch_summary(batch_id), ensure_ascii=False, indent=2, default=str)

    @mcp.tool()
    async def m8_job_cancel(job_id: str) -> str:
        """Solicita cancelamento de um job e devolve seu estado atual."""
        if job_queue is None:
            raise RuntimeError("Job queue indisponível")
        return json.dumps(job_queue.cancel_job(job_id), ensure_ascii=False)

    @mcp.tool()
    async def m8_batch_cancel(batch_id: str) -> str:
        """Cancela somente o lote informado e impede novos despachos desse lote."""
        if job_queue is None:
            raise RuntimeError("Job queue indisponível")
        return json.dumps(job_queue.cancel_batch(batch_id), ensure_ascii=False)

    @mcp.tool()
    def m8_library_assets_list(
        type: str | None = None,
        tag: str | None = None,
        q: str | None = None,
        latest_only: bool = True,
    ) -> str:
        """Lista assets versionados publicados na Asset Library central (2.5D, 3D, fontes, logos)."""
        if not settings.library_assets_enabled:
            raise RuntimeError("Asset Library desabilitada (LIBRARY_ASSETS_ENABLED=false)")
        items = asset_library.list_assets(
            settings, asset_type=type, tag=tag, q=q, latest_only=latest_only
        )
        return json.dumps({"assets": items, "count": len(items)}, ensure_ascii=False, indent=2)

    @mcp.tool()
    def m8_library_asset_get(asset_id: str, version: str | None = None) -> str:
        """Lê o manifesto, hashes, capabilities e caminho de preview de um asset da Asset Library."""
        if not settings.library_assets_enabled:
            raise RuntimeError("Asset Library desabilitada (LIBRARY_ASSETS_ENABLED=false)")
        _, doc = asset_library.get_manifest(settings, asset_id, version)
        return json.dumps({**doc, "ref": f"{doc['id']}@{doc['version']}"}, ensure_ascii=False, indent=2)

    @mcp.tool()
    def m8_library_asset_publish(
        project_id: str,
        metadata: dict[str, Any],
        files_map: list[dict[str, str]],
    ) -> str:
        """Promove arquivos de um projeto HOT existente para a Asset Library central imutável (dados puros)."""
        if not settings.library_assets_enabled:
            raise RuntimeError("Asset Library desabilitada (LIBRARY_ASSETS_ENABLED=false)")
        res = asset_library.promote_from_project(settings, project_id, metadata, files_map)
        return json.dumps(res, ensure_ascii=False, indent=2)

    @mcp.tool()
    def m8_overlay_profiles_list(
        alias: str | None = None,
        tag: str | None = None,
        brand_kit: str | None = None,
        q: str | None = None,
        latest_only: bool = True,
    ) -> str:
        """Lista perfis complementares (Overlay Profiles) combináveis e filtráveis por alias ou marca."""
        if not settings.overlay_profiles_enabled:
            raise RuntimeError("Overlay Profiles desabilitado (OVERLAY_PROFILES_ENABLED=false)")
        items = overlay_profiles.list_overlay_profiles(
            settings, alias=alias, tag=tag, brand_kit=brand_kit, q=q, latest_only=latest_only
        )
        return json.dumps({"overlay_profiles": items, "count": len(items)}, ensure_ascii=False, indent=2)

    @mcp.tool()
    def m8_overlay_profile_get(profile_or_alias: str) -> str:
        """Consulta um Overlay Profile por ID, ID@versão ou apelido (ex.: popcine_ciclope)."""
        if not settings.overlay_profiles_enabled:
            raise RuntimeError("Overlay Profiles desabilitado (OVERLAY_PROFILES_ENABLED=false)")
        doc, matched_alias = overlay_profiles.get_overlay_profile(settings, profile_or_alias)
        return json.dumps(
            {**doc, "ref": f"{doc['id']}@{doc['version']}", "matched_alias": matched_alias},
            ensure_ascii=False,
            indent=2,
        )

    @mcp.tool()
    def m8_overlay_profile_publish(profile: dict[str, Any]) -> str:
        """Publica um novo Overlay Profile imutável validando assets, skills e unicidade de aliases."""
        if not settings.overlay_profiles_enabled:
            raise RuntimeError("Overlay Profiles desabilitado (OVERLAY_PROFILES_ENABLED=false)")
        res = overlay_profiles.publish_overlay_profile(settings, profile)
        return json.dumps(res, ensure_ascii=False, indent=2)

    voicebox_mcp.register_core_voice_tools(
        mcp,
        voicebox_service,
        enqueue=enqueue,
        ticket_json=ticket_json,
        settings=settings,
    )

    return mcp
