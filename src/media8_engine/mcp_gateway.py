"""Gateway MCP (Streamable HTTP em /mcp) para orquestração pelo Agente Comercial."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer

from media8_engine import asset_curator, camera_captions, clients, qa_gate, scene_builder, storage_manager, transfer, url_ingest, wave_cutter
from media8_engine.config import Settings
from media8_engine.gpu_lock import GpuLockManager, inspect_gpu, inspect_runtime_caps
from media8_engine.schemas import IngestUrlRequest


def create_mcp_server(settings: Settings, gpu_lock: GpuLockManager) -> MCPServer:
    mcp = MCPServer("media8-engine")

    @mcp.tool()
    async def m8_health_and_gpu_status() -> str:
        """Retorna saúde da RTX 5070, GPU Lock atual e status dos serviços satélites (:8765, :8770, :8785, :3010, :9847)."""
        gpu = inspect_gpu()
        caps = inspect_runtime_caps()
        lock_state = await gpu_lock.status()
        sats = await clients.probe_satellites(settings)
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

    @mcp.tool()
    async def m8_transcribe_project(
        project_id: str,
        source_rel: str = "derived/cut.mp4",
        language: str = "pt",
        diarize: bool = False,
        align_wave: bool = True,
    ) -> str:
        """Transcreve e alinha palavra-a-palavra no WhisperX GPU (:8770) e opcionalmente mede o início real na onda."""
        proj = settings.projects_dir / project_id
        target = (proj / source_rel).resolve()
        res = await clients.transcribe_via_whisperx(
            settings,
            gpu_lock,
            server_path=target,
            language=language,
            diarize=diarize,
            align=True,
        )
        out_json = proj / "recipe" / "whisperx.json"
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
        wave_align = None
        if align_wave and (res.get("words") or res.get("segments")) and target.is_file():
            try:
                wave_align = wave_cutter.run_word_wave_align(settings, project_id, source_rel=source_rel)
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

    @mcp.tool()
    async def m8_wave_cut_and_grade(
        project_id: str,
        edl_manual: dict[str, Any],
        grade: str = "natural",
        limiar: float | None = None,
    ) -> str:
        """Executa corte na onda (<0,25s), render NVENC (-g 12), color grading e detecção facial YuNet."""
        async with gpu_lock.hold(owner="mcp", service="media8-engine", operation=f"wave_cut:{project_id}"):
            res = wave_cutter.run_wave_cut(settings, project_id, edl_manual, grade=grade, limiar=limiar)
        return json.dumps(res, ensure_ascii=False, indent=2)

    @mcp.tool()
    async def m8_rea_analyze_reference(
        server_path: str = "",
        project_id: str = "",
        rel_path: str = "",
        lang: str = "en",
    ) -> str:
        """Executa engenharia reversa de um vídeo de referência no rea-video (:8785) via server_path ou project_id+rel_path."""
        target = transfer.resolve_rea_target(
            settings,
            server_path=server_path or None,
            project_id=project_id or None,
            rel_path=rel_path or None,
        )
        res = await clients.analyze_reference_via_rea(settings, gpu_lock, server_path=target, lang=lang)
        return json.dumps(res, ensure_ascii=False, indent=2)

    @mcp.tool()
    def m8_assets_contact_sheet(project_id: str) -> str:
        """Indexa inbox/ por sha256 e gera contact_sheet.jpg compacta para decisão semântica do agente."""
        return json.dumps(asset_curator.build_contact_sheet(settings, project_id), ensure_ascii=False, indent=2)

    @mcp.tool()
    def m8_assets_slice_broll(
        project_id: str,
        source_rel: str,
        start: float,
        duration: float,
        output_name: str,
    ) -> str:
        """Extrai B-roll contínuo (5-12s ideal) em h264_nvenc para derived/brolls/ e hf/assets/stock/."""
        proj = settings.projects_dir / project_id
        src = (proj / source_rel).resolve() if not Path(source_rel).is_absolute() else Path(source_rel).resolve()
        res = asset_curator.slice_continuous_broll(
            settings,
            project_id,
            source_path=src,
            start=start,
            duration=duration,
            output_name=output_name,
        )
        return json.dumps(res, ensure_ascii=False, indent=2)

    @mcp.tool()
    async def m8_cutout_25d(
        project_id: str,
        start: float,
        duration: float,
        output_name: str,
        source_rel: str = "derived/cut.mp4",
        mode: str = "prompt",
        prompts: list[str] | None = None,
        morph_close_px: int | None = None,
        fill_holes_max_area: int | None = None,
    ) -> str:
        """Fatia janela exata do vídeo e envia ao background-remover (:8765) preservando microfone/suporte sobrepostos."""
        proj = settings.projects_dir / project_id
        src = (proj / source_rel).resolve()
        clip_tmp = proj / "derived" / "cutouts" / f".src_{Path(output_name).stem}.mp4"
        clip_tmp.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-ss", f"{start:.3f}", "-i", str(src), "-t", f"{duration:.3f}",
             "-c:v", "h264_nvenc" if settings.media8_use_nvenc else "libx264", "-preset", "p4" if settings.media8_use_nvenc else "veryfast",
             "-an", "-pix_fmt", "yuv420p", str(clip_tmp)],
            check=True,
        )
        out_webm = proj / "derived" / "cutouts" / (output_name if output_name.endswith(".webm") else f"{output_name}.webm")
        res = await clients.cutout_via_bgremover(
            settings,
            gpu_lock,
            clip_path=clip_tmp,
            out_path=out_webm,
            mode=mode,
            prompts=prompts,
            morph_close_px=morph_close_px,
            fill_holes_max_area=fill_holes_max_area,
        )
        hf_cutouts = proj / "hf" / "assets" / "cutouts"
        hf_cutouts.mkdir(parents=True, exist_ok=True)
        import shutil
        shutil.copy2(out_webm, hf_cutouts / out_webm.name)
        return json.dumps({**res, "hf_asset": f"assets/cutouts/{out_webm.name}"}, ensure_ascii=False, indent=2)

    @mcp.tool()
    def m8_scene_compile_hyperframes(
        project_id: str,
        spec: dict[str, Any],
        force_unlocked_only: bool = True,
    ) -> str:
        """Compila cenas HTML/GSAP em 3 camadas (Padrão Ouro v2 + brand-kit + overrides) preservando cenas locked."""
        res = scene_builder.compile_project_scenes(settings, project_id, spec, force_unlocked_only=force_unlocked_only)
        return json.dumps(res, ensure_ascii=False, indent=2)

    @mcp.tool()
    async def m8_render_and_qa(
        project_id: str,
        quality: str = "delivery",
        output_name: str = "final.mp4",
        soundtrack_path: str | None = None,
        run_qa: bool = True,
    ) -> str:
        """Renderiza no hf-renderer GPU (:9847), aplica mixagem (-14 LUFS) opcional e valida via qa-gate (RapidOCR CUDA)."""
        proj = settings.projects_dir / project_id
        raw_out = proj / "renders" / f"raw_{output_name}"
        render_res = await clients.render_project_via_hf(
            settings,
            gpu_lock,
            project_hf_dir=proj / "hf",
            output_mp4=raw_out,
            quality=quality,
            gpu=True,
        )
        final_out = proj / "renders" / output_name
        if soundtrack_path:
            qa_gate.mix_soundtrack(settings, project_id, input_video=raw_out, track_path=Path(soundtrack_path), output_video=final_out)
        else:
            import shutil
            shutil.copy2(raw_out, final_out)
        qa_res = None
        if run_qa:
            async with gpu_lock.hold(owner="mcp", service="media8-qa", operation=f"portao:{project_id}"):
                qa_res = qa_gate.run_portao_qa(settings, project_id, video_path=final_out, ajustar_volume=True)
        return json.dumps({"render": render_res, "final_mp4": str(final_out), "qa": qa_res}, ensure_ascii=False, indent=2)

    @mcp.tool()
    def m8_storage_transition(project_id: str, target_tier: str, keep_renders_in_cold: bool = True) -> str:
        """Move explicitamente o projeto entre HOT, WARM (purga inbox/) e COLD (mantém só recipe/)."""
        res = storage_manager.transition_tier(settings, project_id, target_tier, keep_renders_in_cold=keep_renders_in_cold)  # type: ignore[arg-type]
        return json.dumps(res, ensure_ascii=False, indent=2)

    @mcp.tool()
    def m8_storage_hydrate_check(project_id: str) -> str:
        """Verifica manifesto sha256 para reidratar um projeto COLD/WARM de volta para HOT."""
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
    ) -> str:
        """Baixa ou inspeciona vídeo via m8-media-downloader (zero lixo em tmpfs) conforme intent: inspect, rea_analyze, save_inbox, save_reference ou save_asset. Para retorno binário ao PC local use CLI m8 ingest-url --intent return."""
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
        )
        res = await url_ingest.handle_ingest_url(settings, gpu_lock, req)
        return json.dumps(res, ensure_ascii=False, indent=2)

    return mcp
