"""MCP tool definitions for m8-voicebox integration (kept modular outside mcp_gateway.py)."""

from __future__ import annotations

import base64
import json
from typing import Any, Literal

from fastapi import HTTPException

from media8_engine.voicebox_client import VoiceboxProxyError
from media8_engine.voicebox_service import VoiceboxService


def _wrap_call(fn):
    async def _runner(*args, **kwargs):
        try:
            res = await fn(*args, **kwargs)
            return json.dumps(res, ensure_ascii=False, indent=2, default=str)
        except VoiceboxProxyError as exc:
            return json.dumps({"error": exc.detail, "status_code": exc.status_code}, ensure_ascii=False)
        except HTTPException as exc:
            return json.dumps({"error": exc.detail, "status_code": exc.status_code}, ensure_ascii=False)

    return _runner


def register_core_voice_tools(
    mcp,
    service: VoiceboxService | None,
    *,
    enqueue,
    ticket_json,
    settings,
) -> None:
    def _svc() -> VoiceboxService:
        if service is None:
            raise HTTPException(503, detail="VoiceboxService indisponível nesta instância.")
        return service

    @mcp.tool()
    async def m8_voice_models(
        action: Literal["capabilities", "status", "download", "load", "unload", "drain", "delete"] = "status",
        model_name: str | None = None,
        async_job: bool = False,
        request_id: str | None = None,
        batch_id: str | None = None,
    ) -> str:
        """Gerencia engines, modelos TTS/STT e VRAM do satélite m8-voicebox (:8795)."""
        svc = _svc()
        if action == "capabilities":
            return json.dumps(await svc.session.capabilities(), ensure_ascii=False, indent=2)
        if action == "status":
            return json.dumps(await svc.session.models_status(), ensure_ascii=False, indent=2)
        if action == "drain":
            return json.dumps(await svc.session.drain(), ensure_ascii=False, indent=2)
        if action == "unload":
            return json.dumps(await svc.session.unload_model(model_name), ensure_ascii=False, indent=2)
        if not model_name:
            raise ValueError("model_name é obrigatório para esta ação.")
        if action == "load":
            res = await svc.lane.submit(
                lambda: svc.session.load_model(model_name, include_lease=True),
                cache_key=("load", model_name),
            )
            return json.dumps(res, ensure_ascii=False, indent=2)
        if action == "delete":
            return json.dumps(await svc.session.delete_model(model_name), ensure_ascii=False, indent=2)
        if action == "download":
            if async_job:
                ticket = enqueue(
                    lambda: svc.session.download_model(model_name),
                    project_id=None,
                    operation="voice_model_download",
                    request_id=request_id,
                    batch_id=batch_id,
                    payload={"model_name": model_name},
                    needs_resource=False,
                )
                return ticket_json(ticket)
            return json.dumps(await svc.session.download_model(model_name), ensure_ascii=False, indent=2)
        raise ValueError(f"Ação inválida: {action}")

    @mcp.tool()
    async def m8_voice_profiles(
        action: Literal[
            "list",
            "get",
            "create",
            "update",
            "delete",
            "list_samples",
            "add_sample",
            "delete_sample",
            "design",
            "describe_design",
            "list_presets",
            "set_effects",
            "export",
            "import",
        ] = "list",
        profile_id: str | None = None,
        sample_id: str | None = None,
        engine: str | None = None,
        payload: dict[str, Any] | None = None,
        project_id: str | None = None,
        relative_path: str | None = None,
        reference_text: str | None = None,
        start_sec: float | None = None,
        end_sec: float | None = None,
        description: str | None = None,
        effects_chain: list[dict[str, Any]] | None = None,
        archive_base64: str | None = None,
        async_job: bool = False,
        request_id: str | None = None,
        batch_id: str | None = None,
    ) -> str:
        """Gerencia perfis de voz, clonagem zero-copy de projetos, Voice Design, presets e efeitos padrão."""
        svc = _svc()
        data = dict(payload or {})
        if action == "list":
            return json.dumps({"profiles": await svc.session.list_profiles()}, ensure_ascii=False, indent=2)
        if action == "get":
            if not profile_id:
                raise ValueError("profile_id obrigatório.")
            return json.dumps(await svc.session.get_profile(profile_id), ensure_ascii=False, indent=2)
        if action == "create":
            return json.dumps(await svc.session.create_profile(data), ensure_ascii=False, indent=2)
        if action == "update":
            if not profile_id:
                raise ValueError("profile_id obrigatório.")
            return json.dumps(await svc.session.update_profile(profile_id, data), ensure_ascii=False, indent=2)
        if action == "delete":
            if not profile_id:
                raise ValueError("profile_id obrigatório.")
            return json.dumps(await svc.session.delete_profile(profile_id), ensure_ascii=False, indent=2)
        if action == "list_samples":
            if not profile_id:
                raise ValueError("profile_id obrigatório.")
            return json.dumps({"samples": await svc.session.list_samples(profile_id)}, ensure_ascii=False, indent=2)
        if action == "add_sample":
            if not profile_id or not project_id or not relative_path:
                raise ValueError("profile_id, project_id e relative_path são obrigatórios para add_sample.")
            if async_job:
                ticket = enqueue(
                    lambda: svc.add_sample_from_project(
                        profile_id=profile_id,
                        project_id=project_id,
                        relative_path=relative_path,
                        reference_text=reference_text,
                        start_sec=start_sec,
                        end_sec=end_sec,
                    ),
                    project_id=project_id,
                    operation="voice_sample_from_project",
                    request_id=request_id,
                    batch_id=batch_id,
                    payload={"profile_id": profile_id, "project_id": project_id, "relative_path": relative_path},
                )
                return ticket_json(ticket)
            res = await svc.add_sample_from_project(
                profile_id=profile_id,
                project_id=project_id,
                relative_path=relative_path,
                reference_text=reference_text,
                start_sec=start_sec,
                end_sec=end_sec,
            )
            return json.dumps(res, ensure_ascii=False, indent=2)
        if action == "delete_sample":
            if not sample_id:
                raise ValueError("sample_id obrigatório.")
            return json.dumps(await svc.session.delete_sample(sample_id), ensure_ascii=False, indent=2)
        if action == "describe_design":
            desc = description or str(data.get("description") or "")
            return json.dumps(await svc.session.describe_design(desc), ensure_ascii=False, indent=2)
        if action == "design":
            design_payload = {**data, "voice_type": "designed"}
            if description and "design_prompt" not in design_payload:
                design_payload["design_prompt"] = description
            return json.dumps(await svc.session.create_profile(design_payload), ensure_ascii=False, indent=2)
        if action == "list_presets":
            if not engine:
                raise ValueError("engine obrigatório (ex.: kokoro, qwen_custom_voice).")
            return json.dumps(await svc.session.list_presets(engine), ensure_ascii=False, indent=2)
        if action == "set_effects":
            if not profile_id:
                raise ValueError("profile_id obrigatório.")
            return json.dumps(await svc.session.set_profile_effects(profile_id, effects_chain), ensure_ascii=False, indent=2)
        if action == "export":
            if not profile_id:
                raise ValueError("profile_id obrigatório.")
            stack, resp = await svc.session.export_profile(profile_id)
            try:
                raw = await resp.aread()
            finally:
                await stack.aclose()
            return json.dumps(
                {"profile_id": profile_id, "size_bytes": len(raw), "archive_base64": base64.b64encode(raw).decode("ascii")},
                ensure_ascii=False,
            )
        if action == "import":
            if not archive_base64:
                raise ValueError("archive_base64 obrigatório.")
            raw = base64.b64decode(archive_base64)
            return json.dumps(await svc.session.import_profile("profile.zip", raw), ensure_ascii=False, indent=2)
        raise ValueError(f"Ação inválida: {action}")

    @mcp.tool()
    async def m8_voice_generate(
        text: str | None = None,
        items: list[dict[str, Any]] | None = None,
        profile_id: str | None = None,
        profile_name: str | None = None,
        brand_kit_id: str | None = None,
        engine: str | None = None,
        model_size: str | None = None,
        language: str | None = None,
        seed: int | None = None,
        instruct: str | None = None,
        personality: bool = False,
        max_chunk_chars: int | None = None,
        crossfade_ms: int | None = None,
        normalize: bool = True,
        effects_chain: list[dict[str, Any]] | None = None,
        effects_preset_id: str | None = None,
        project_id: str | None = None,
        target: Literal["inbox", "references", "recipe", "hf_assets"] = "hf_assets",
        subdir: str = "voice",
        filename: str | None = None,
        overwrite: bool = False,
        portaria_normalize: Literal["auto", "off"] = "auto",
        ephemeral: bool = True,
        async_job: bool = False,
        request_id: str | None = None,
        batch_id: str | None = None,
    ) -> str:
        """Gera narração/fala única ou em lote nos 9 engines do m8-voicebox, aplica Brand-Kit.voice/glossário e publica via Portaria."""
        svc = _svc()
        if items:
            async def _batch():
                return await svc.generate_batch(
                    items=items,
                    project_id=project_id,
                    brand_kit_id=brand_kit_id,
                    target=target,
                    subdir=subdir,
                    batch_id=batch_id,
                    ephemeral=ephemeral,
                    portaria_normalize=portaria_normalize,
                )

            if async_job:
                ticket = enqueue(
                    _batch,
                    project_id=project_id,
                    operation="voice_generate_batch",
                    request_id=request_id,
                    batch_id=batch_id,
                    payload={"count": len(items), "project_id": project_id, "target": target},
                )
                return ticket_json(ticket)
            return json.dumps(await _batch(), ensure_ascii=False, indent=2)

        if not text:
            raise ValueError("Informe text ou items.")

        async def _single():
            return await svc.generate(
                text=text,
                profile_id=profile_id,
                profile_name=profile_name,
                brand_kit_id=brand_kit_id,
                engine=engine,
                model_size=model_size,
                language=language,
                seed=seed,
                instruct=instruct,
                personality=personality,
                max_chunk_chars=max_chunk_chars,
                crossfade_ms=crossfade_ms,
                normalize=normalize,
                effects_chain=effects_chain,
                effects_preset_id=effects_preset_id,
                project_id=project_id,
                target=target,
                subdir=subdir,
                filename=filename,
                overwrite=overwrite,
                portaria_normalize=portaria_normalize,
                ephemeral=ephemeral,
                return_audio=False,
                batch_id=batch_id,
            )

        if async_job:
            ticket = enqueue(
                _single,
                project_id=project_id,
                operation="voice_generate",
                request_id=request_id,
                batch_id=batch_id,
                payload={"text": text[:200], "project_id": project_id, "engine": engine},
            )
            return ticket_json(ticket)
        return json.dumps(await _single(), ensure_ascii=False, indent=2)

    @mcp.tool()
    async def m8_voice_effects(
        action: Literal[
            "list_available",
            "list_presets",
            "create_preset",
            "update_preset",
            "delete_preset",
            "apply_to_project_audio",
        ] = "list_available",
        preset_id: str | None = None,
        payload: dict[str, Any] | None = None,
        project_id: str | None = None,
        source_rel: str | None = None,
        effects_chain: list[dict[str, Any]] | None = None,
        target: Literal["inbox", "references", "recipe", "hf_assets"] = "hf_assets",
        subdir: str = "voice",
        filename: str | None = None,
        overwrite: bool = False,
        portaria_normalize: Literal["auto", "off"] = "auto",
        async_job: bool = False,
        request_id: str | None = None,
        batch_id: str | None = None,
    ) -> str:
        """Lista efeitos pedalboard, gerencia presets e aplica efeitos a qualquer áudio de um projeto."""
        svc = _svc()
        data = dict(payload or {})
        if action == "list_available":
            return json.dumps(await svc.session.list_available_effects(), ensure_ascii=False, indent=2)
        if action == "list_presets":
            return json.dumps({"presets": await svc.session.list_effect_presets()}, ensure_ascii=False, indent=2)
        if action == "create_preset":
            return json.dumps(await svc.session.create_effect_preset(data), ensure_ascii=False, indent=2)
        if action == "update_preset":
            if not preset_id:
                raise ValueError("preset_id obrigatório.")
            return json.dumps(await svc.session.update_effect_preset(preset_id, data), ensure_ascii=False, indent=2)
        if action == "delete_preset":
            if not preset_id:
                raise ValueError("preset_id obrigatório.")
            return json.dumps(await svc.session.delete_effect_preset(preset_id), ensure_ascii=False, indent=2)
        if action == "apply_to_project_audio":
            if not project_id or not source_rel:
                raise ValueError("project_id e source_rel são obrigatórios.")

            async def _apply():
                return await svc.apply_effects_to_project_audio(
                    project_id=project_id,
                    source_rel=source_rel,
                    effects_chain=effects_chain,
                    preset_id=preset_id,
                    target=target,
                    subdir=subdir,
                    filename=filename,
                    overwrite=overwrite,
                    portaria_normalize=portaria_normalize,
                )

            if async_job:
                ticket = enqueue(
                    _apply,
                    project_id=project_id,
                    operation="voice_apply_effects",
                    request_id=request_id,
                    batch_id=batch_id,
                    payload={"project_id": project_id, "source_rel": source_rel},
                    needs_resource=False,
                )
                return ticket_json(ticket)
            return json.dumps(await _apply(), ensure_ascii=False, indent=2)
        raise ValueError(f"Ação inválida: {action}")

    @mcp.tool()
    async def m8_voice_stories(
        action: Literal[
            "list",
            "get",
            "create",
            "update",
            "delete",
            "add_item",
            "remove_item",
            "move",
            "trim",
            "split",
            "volume",
            "reorder",
            "duplicate",
            "version",
            "export",
        ] = "list",
        story_id: str | None = None,
        item_id: str | None = None,
        name: str | None = None,
        description: str | None = None,
        generation_id: str | None = None,
        text: str | None = None,
        profile_id: str | None = None,
        profile_name: str | None = None,
        brand_kit_id: str | None = None,
        engine: str | None = None,
        track: int = 0,
        start_time_ms: int | None = None,
        trim_start_ms: int | None = None,
        trim_end_ms: int | None = None,
        split_time_ms: int | None = None,
        volume: float | None = None,
        generation_ids: list[str] | None = None,
        version_id: str | None = None,
        format: Literal["mp3", "flac", "opus", "m4b", "wav"] = "mp3",
        chapters: Literal["none", "auto"] = "none",
        project_id: str | None = None,
        target: Literal["inbox", "references", "recipe", "hf_assets"] = "hf_assets",
        subdir: str = "voice",
        filename: str | None = None,
        overwrite: bool = False,
        portaria_normalize: Literal["auto", "off"] = "auto",
        delete_after_export: bool = False,
        async_job: bool = False,
        request_id: str | None = None,
        batch_id: str | None = None,
    ) -> str:
        """Gerencia timelines multi-voz (Stories) e exporta MP3/FLAC/Opus/M4B/WAV (padrão MP3) direto para projetos HOT via Portaria."""
        svc = _svc()
        if action == "list":
            return json.dumps({"stories": await svc.session.list_stories()}, ensure_ascii=False, indent=2)
        if action == "create":
            if not name:
                raise ValueError("name obrigatório.")
            return json.dumps(await svc.session.create_story(name, description), ensure_ascii=False, indent=2)
        if not story_id:
            raise ValueError("story_id obrigatório.")
        if action == "get":
            return json.dumps(await svc.session.get_story(story_id), ensure_ascii=False, indent=2)
        if action == "update":
            if not name:
                raise ValueError("name obrigatório.")
            return json.dumps(await svc.session.update_story(story_id, name, description), ensure_ascii=False, indent=2)
        if action == "delete":
            return json.dumps(await svc.session.delete_story(story_id), ensure_ascii=False, indent=2)
        if action == "add_item":
            return json.dumps(
                await svc.add_generated_item_to_story(
                    story_id=story_id,
                    generation_id=generation_id,
                    text=text,
                    profile_id=profile_id,
                    profile_name=profile_name,
                    brand_kit_id=brand_kit_id,
                    engine=engine,
                    start_time_ms=start_time_ms,
                    track=track,
                ),
                ensure_ascii=False,
                indent=2,
            )
        if action == "reorder":
            return json.dumps(
                await svc.session.reorder_story_items(story_id, generation_ids or []),
                ensure_ascii=False,
                indent=2,
            )
        if action == "export":
            if not project_id:
                raise ValueError("project_id obrigatório para exportar Story via MCP.")

            async def _export():
                return await svc.export_story_to_project(
                    story_id,
                    fmt=format,
                    chapters=chapters,
                    project_id=project_id,
                    target=target,
                    subdir=subdir,
                    filename=filename,
                    overwrite=overwrite,
                    portaria_normalize=portaria_normalize,
                    delete_after_export=delete_after_export,
                )

            if async_job:
                ticket = enqueue(
                    _export,
                    project_id=project_id,
                    operation="voice_story_export",
                    request_id=request_id,
                    batch_id=batch_id,
                    payload={"story_id": story_id, "project_id": project_id, "format": format},
                )
                return ticket_json(ticket)
            return json.dumps(await _export(), ensure_ascii=False, indent=2)

        if not item_id:
            raise ValueError("item_id obrigatório para esta ação.")
        if action == "remove_item":
            return json.dumps(await svc.session.remove_story_item(story_id, item_id), ensure_ascii=False, indent=2)
        if action == "move":
            return json.dumps(
                await svc.session.move_story_item(story_id, item_id, start_time_ms=int(start_time_ms or 0), track=track),
                ensure_ascii=False,
                indent=2,
            )
        if action == "trim":
            return json.dumps(
                await svc.session.trim_story_item(
                    story_id, item_id, trim_start_ms=int(trim_start_ms or 0), trim_end_ms=int(trim_end_ms or 0)
                ),
                ensure_ascii=False,
                indent=2,
            )
        if action == "split":
            return json.dumps(
                await svc.session.split_story_item(story_id, item_id, int(split_time_ms or 0)),
                ensure_ascii=False,
                indent=2,
            )
        if action == "volume":
            return json.dumps(
                await svc.session.set_story_item_volume(story_id, item_id, float(volume if volume is not None else 1.0)),
                ensure_ascii=False,
                indent=2,
            )
        if action == "duplicate":
            return json.dumps(await svc.session.duplicate_story_item(story_id, item_id), ensure_ascii=False, indent=2)
        if action == "version":
            return json.dumps(
                await svc.session.set_story_item_version(story_id, item_id, version_id),
                ensure_ascii=False,
                indent=2,
            )
        raise ValueError(f"Ação inválida: {action}")

    @mcp.tool()
    async def m8_voice_dub(
        action: Literal[
            "capabilities",
            "models",
            "list_projects",
            "create_project",
            "status",
            "patch_project",
            "get_lines",
            "patch_lines",
            "import_subtitles",
            "translate",
            "shorten",
            "generate",
            "list_speakers",
            "patch_speaker",
            "save_speaker_voice",
            "export",
            "job_status",
            "cancel",
            "resume",
            "delete_project",
        ] = "list_projects",
        dub_project_id: str | None = None,
        project_id: str | None = None,
        relative_path: str | None = None,
        name: str | None = None,
        source_language: str | None = None,
        target_languages: list[str] | None = None,
        language: str | None = None,
        speaker_id: str | None = None,
        job_id: str | None = None,
        payload: dict[str, Any] | None = None,
        format: Literal["mp4", "wav", "srt", "vtt", "txt"] = "mp4",
        target: Literal["inbox", "references", "recipe", "hf_assets"] = "hf_assets",
        subdir: str = "dub",
        filename: str | None = None,
        overwrite: bool = False,
        portaria_normalize: Literal["auto", "off"] = "auto",
        ephemeral: bool = True,
        wait: bool = True,
        async_job: bool = False,
        request_id: str | None = None,
        batch_id: str | None = None,
    ) -> str:
        """Pipeline completo de dublagem de vídeo/áudio zero-copy (/data/m8studio:ro) com entrega na Portaria."""
        svc = _svc()
        data = dict(payload or {})
        if action == "capabilities":
            return json.dumps(await svc.session.dub_capabilities(), ensure_ascii=False, indent=2)
        if action == "models":
            return json.dumps(await svc.session.dub_models(), ensure_ascii=False, indent=2)
        if action == "list_projects":
            return json.dumps(await svc.session.list_dub_projects(), ensure_ascii=False, indent=2)
        if action == "create_project":
            if not project_id or not relative_path:
                raise ValueError("project_id e relative_path são obrigatórios para create_project.")

            async def _create():
                return await svc.dub_create_from_project(
                    project_id=project_id,
                    relative_path=relative_path,
                    name=name,
                    source_language=source_language,
                    target_languages=target_languages,
                    options=data.get("options"),
                    subtitles=data.get("subtitles"),
                    ephemeral=ephemeral,
                    wait_analyze=wait,
                )

            if async_job:
                ticket = enqueue(
                    _create,
                    project_id=project_id,
                    operation="voice_dub_create",
                    request_id=request_id,
                    batch_id=batch_id,
                    payload={"project_id": project_id, "relative_path": relative_path},
                )
                return ticket_json(ticket)
            return json.dumps(await _create(), ensure_ascii=False, indent=2)

        if action == "job_status":
            if not job_id:
                raise ValueError("job_id obrigatório.")
            return json.dumps(await svc.session.get_dub_job(job_id), ensure_ascii=False, indent=2)
        if action == "cancel":
            if not job_id:
                raise ValueError("job_id obrigatório.")
            return json.dumps(await svc.session.cancel_dub_job(job_id), ensure_ascii=False, indent=2)
        if action == "resume":
            if not job_id:
                raise ValueError("job_id obrigatório.")
            return json.dumps(await svc.session.resume_dub_job(job_id), ensure_ascii=False, indent=2)

        if not dub_project_id:
            raise ValueError("dub_project_id obrigatório.")
        if action == "status":
            return json.dumps(await svc.session.get_dub_project(dub_project_id), ensure_ascii=False, indent=2)
        if action == "patch_project":
            return json.dumps(await svc.session.patch_dub_project(dub_project_id, data), ensure_ascii=False, indent=2)
        if action == "delete_project":
            return json.dumps(await svc.session.delete_dub_project(dub_project_id), ensure_ascii=False, indent=2)
        if action == "get_lines":
            return json.dumps(await svc.session.get_dub_lines(dub_project_id, lang=language), ensure_ascii=False, indent=2)
        if action == "patch_lines":
            return json.dumps(await svc.session.patch_dub_lines(dub_project_id, data), ensure_ascii=False, indent=2)
        if action == "import_subtitles":
            return json.dumps(await svc.session.import_dub_subtitles(dub_project_id, data), ensure_ascii=False, indent=2)
        if action in ("translate", "shorten", "generate"):
            body = dict(data)
            if language and "language" not in body:
                body["language"] = language

            async def _stage():
                return await svc.dub_run_stage(dub_project_id, stage=action, body=body, wait=wait)

            if async_job:
                ticket = enqueue(
                    _stage,
                    project_id=project_id,
                    operation=f"voice_dub_{action}",
                    request_id=request_id,
                    batch_id=batch_id,
                    payload={"dub_project_id": dub_project_id, **body},
                )
                return ticket_json(ticket)
            return json.dumps(await _stage(), ensure_ascii=False, indent=2)
        if action == "list_speakers":
            return json.dumps(await svc.session.list_dub_speakers(dub_project_id), ensure_ascii=False, indent=2)
        if action == "patch_speaker":
            if not speaker_id:
                raise ValueError("speaker_id obrigatório.")
            return json.dumps(
                await svc.session.patch_dub_speaker(dub_project_id, speaker_id, data), ensure_ascii=False, indent=2
            )
        if action == "save_speaker_voice":
            if not speaker_id or not name:
                raise ValueError("speaker_id e name são obrigatórios.")
            return json.dumps(
                await svc.session.save_dub_speaker_voice(dub_project_id, speaker_id, name),
                ensure_ascii=False,
                indent=2,
            )
        if action == "export":
            if not project_id:
                raise ValueError("project_id obrigatório para exportar dublagem para projeto HOT.")

            async def _export_dub():
                return await svc.dub_export_to_project(
                    dub_project_id,
                    fmt=format,
                    language=language,
                    include_original=bool(data.get("include_original", False)),
                    original_only=bool(data.get("original_only", False)),
                    skip_missing=bool(data.get("skip_missing", False)),
                    project_id=project_id,
                    target=target,
                    subdir=subdir,
                    filename=filename,
                    overwrite=overwrite,
                    portaria_normalize=portaria_normalize,
                    ephemeral=ephemeral,
                )

            if async_job:
                ticket = enqueue(
                    _export_dub,
                    project_id=project_id,
                    operation="voice_dub_export",
                    request_id=request_id,
                    batch_id=batch_id,
                    payload={"dub_project_id": dub_project_id, "project_id": project_id, "format": format},
                )
                return ticket_json(ticket)
            return json.dumps(await _export_dub(), ensure_ascii=False, indent=2)
        raise ValueError(f"Ação inválida: {action}")

    @mcp.tool()
    async def m8_voice_captures(
        action: Literal[
            "list",
            "get",
            "refine",
            "promote_to_sample",
            "delete",
            "personality_compose",
            "personality_rewrite",
        ] = "list",
        capture_id: str | None = None,
        profile_id: str | None = None,
        profile_name: str | None = None,
        text: str | None = None,
        reference_text: str | None = None,
        model_size: str | None = None,
        source: str | None = None,
        limit: int = 50,
        offset: int = 0,
        payload: dict[str, Any] | None = None,
    ) -> str:
        """Gerencia capturas gravadas, promove capturas para amostras de voz e executa personalidade LLM."""
        svc = _svc()
        if action == "list":
            return json.dumps(
                await svc.session.list_captures(source=source, limit=limit, offset=offset),
                ensure_ascii=False,
                indent=2,
            )
        if action in ("get", "refine", "promote_to_sample", "delete"):
            if not capture_id:
                raise ValueError("capture_id obrigatório.")
            if action == "get":
                return json.dumps(await svc.session.get_capture(capture_id), ensure_ascii=False, indent=2)
            if action == "delete":
                return json.dumps(await svc.session.delete_capture(capture_id), ensure_ascii=False, indent=2)
            if action == "refine":
                res = await svc.lane.submit(
                    lambda: svc.session.refine_capture(capture_id, payload, include_lease=True),
                    cache_key=("llm", "refine"),
                )
                return json.dumps(res, ensure_ascii=False, indent=2)
            if action == "promote_to_sample":
                if not profile_id:
                    raise ValueError("profile_id obrigatório para promote_to_sample.")
                return json.dumps(
                    await svc.promote_capture_to_sample(
                        capture_id=capture_id,
                        profile_id=profile_id,
                        reference_text=reference_text,
                    ),
                    ensure_ascii=False,
                    indent=2,
                )
        if action == "personality_compose":
            return json.dumps(
                await svc.compose_personality(profile_id=profile_id, profile_name=profile_name),
                ensure_ascii=False,
                indent=2,
            )
        if action == "personality_rewrite":
            if not text:
                raise ValueError("text obrigatório para personality_rewrite.")
            return json.dumps(
                await svc.rewrite_personality(
                    text=text,
                    profile_id=profile_id,
                    profile_name=profile_name,
                    model_size=model_size,
                ),
                ensure_ascii=False,
                indent=2,
            )
        raise ValueError(f"Ação inválida: {action}")

    @mcp.tool()
    async def m8_voice_scripts(
        action: Literal[
            "get_settings",
            "update_settings",
            "list",
            "create",
            "get",
            "update",
            "delete",
            "preview_split",
            "split",
            "update_block",
            "bulk_update",
            "split_block",
            "merge_blocks",
            "reorder",
            "delete_block",
            "render",
            "cancel",
            "regenerate_block",
            "export",
        ] = "list",
        script_id: str | None = None,
        block_id: str | None = None,
        block_ids: list[str] | None = None,
        name: str | None = None,
        text: str | None = None,
        mode: str = "replace",
        wait: bool = False,
        async_job: bool = False,
        request_id: str | None = None,
        batch_id: str | None = None,
        project_id: str | None = None,
        format: Literal["mp3", "flac", "opus", "m4b", "wav"] = "mp3",
        chapters: Literal["none", "auto"] = "none",
        target: Literal["inbox", "references", "recipe", "hf_assets"] = "hf_assets",
        subdir: str = "voice",
        filename: str | None = None,
        overwrite: bool = False,
        payload: dict[str, Any] | None = None,
    ) -> str:
        """Gerencia Histórias Estruturadas (roteiros longos PT-BR em blocos, configurações globais/personalizadas, fila server-side, re-geração com Auto-Ripple e exportação)."""
        svc = _svc()
        data = dict(payload or {})

        if action == "get_settings":
            return json.dumps(await svc.session.get_script_settings(), ensure_ascii=False, indent=2)
        if action == "update_settings":
            return json.dumps(await svc.session.update_script_settings(data), ensure_ascii=False, indent=2)
        if action == "list":
            return json.dumps(await svc.session.list_scripts(), ensure_ascii=False, indent=2)
        if action == "preview_split":
            if text and "text" not in data:
                data["text"] = text
            if script_id and "script_id" not in data:
                data["script_id"] = script_id
            if not data.get("text"):
                raise ValueError("text obrigatório para preview_split.")
            return json.dumps(await svc.session.preview_script_split(data), ensure_ascii=False, indent=2)
        if action == "create":
            if name and "name" not in data:
                data["name"] = name
            if text and "raw_script" not in data:
                data["raw_script"] = text
            if not data.get("name"):
                raise ValueError("name obrigatório para create.")
            return json.dumps(await svc.session.create_script(data), ensure_ascii=False, indent=2)

        if not script_id:
            raise ValueError(f"script_id obrigatório para action='{action}'.")

        if action == "get":
            return json.dumps(await svc.session.get_script(script_id), ensure_ascii=False, indent=2)
        if action == "update":
            return json.dumps(await svc.session.update_script(script_id, data), ensure_ascii=False, indent=2)
        if action == "delete":
            return json.dumps(await svc.session.delete_script(script_id), ensure_ascii=False, indent=2)
        if action == "split":
            if text and "text" not in data:
                data["text"] = text
            data.setdefault("mode", mode)
            if not data.get("text"):
                raise ValueError("text obrigatório para split.")
            return json.dumps(await svc.session.split_script(script_id, data), ensure_ascii=False, indent=2)
        if action == "bulk_update":
            if block_ids is not None and "block_ids" not in data:
                data["block_ids"] = block_ids
            return json.dumps(await svc.session.bulk_update_script_blocks(script_id, data), ensure_ascii=False, indent=2)
        if action == "reorder":
            ids = block_ids or list(data.get("block_ids") or [])
            if not ids:
                raise ValueError("block_ids obrigatório para reorder.")
            return json.dumps(await svc.session.reorder_script_blocks(script_id, ids), ensure_ascii=False, indent=2)
        if action == "cancel":
            return json.dumps(await svc.session.cancel_script(script_id), ensure_ascii=False, indent=2)

        if action == "render":
            if block_ids is not None and "block_ids" not in data:
                data["block_ids"] = block_ids
            data.setdefault("all_pending", not bool(data.get("block_ids")))
            if async_job:
                async def _render_job():
                    enq = await svc.session.render_script(script_id, data)
                    detail = await svc.wait_for_script_idle(script_id)
                    return {"render": enq, "script": detail}

                ticket = enqueue(
                    _render_job,
                    project_id=project_id,
                    operation="voice_script_render",
                    request_id=request_id,
                    batch_id=batch_id,
                    payload={"script_id": script_id, **data},
                    needs_resource=False,
                )
                return ticket_json(ticket)
            enq = await svc.session.render_script(script_id, data)
            if wait:
                detail = await svc.wait_for_script_idle(script_id)
                return json.dumps({"render": enq, "script": detail}, ensure_ascii=False, indent=2)
            return json.dumps(enq, ensure_ascii=False, indent=2)

        if action == "export":
            if not project_id:
                raise ValueError("project_id obrigatório para export via MCP (salva via Portaria no projeto).")
            if async_job:
                ticket = enqueue(
                    lambda: svc.export_script_to_project(
                        script_id,
                        fmt=format,
                        chapters=chapters,
                        project_id=project_id,
                        target=target,
                        subdir=subdir,
                        filename=filename,
                        overwrite=overwrite,
                    ),
                    project_id=project_id,
                    operation="voice_script_export",
                    request_id=request_id,
                    batch_id=batch_id,
                    payload={"script_id": script_id, "format": format, "chapters": chapters},
                    needs_resource=False,
                )
                return ticket_json(ticket)
            res = await svc.export_script_to_project(
                script_id,
                fmt=format,
                chapters=chapters,
                project_id=project_id,
                target=target,
                subdir=subdir,
                filename=filename,
                overwrite=overwrite,
            )
            return json.dumps(res, ensure_ascii=False, indent=2, default=str)

        if not block_id:
            raise ValueError(f"block_id obrigatório para action='{action}'.")

        if action == "update_block":
            if text and "text" not in data:
                data["text"] = text
            return json.dumps(
                await svc.session.update_script_block(script_id, block_id, data),
                ensure_ascii=False,
                indent=2,
            )
        if action == "split_block":
            return json.dumps(
                await svc.session.split_script_block(script_id, block_id, data),
                ensure_ascii=False,
                indent=2,
            )
        if action == "merge_blocks":
            return json.dumps(
                await svc.session.merge_script_blocks(script_id, block_id, data),
                ensure_ascii=False,
                indent=2,
            )
        if action == "delete_block":
            return json.dumps(
                await svc.session.delete_script_block(script_id, block_id),
                ensure_ascii=False,
                indent=2,
            )
        if action == "regenerate_block":
            if text and "text" not in data:
                data["text"] = text
            if async_job:
                async def _regen_job():
                    await svc.session.regenerate_script_block(script_id, block_id, data)
                    return await svc.wait_for_script_idle(script_id)

                ticket = enqueue(
                    _regen_job,
                    project_id=project_id,
                    operation="voice_script_regenerate_block",
                    request_id=request_id,
                    batch_id=batch_id,
                    payload={"script_id": script_id, "block_id": block_id, **data},
                    needs_resource=False,
                )
                return ticket_json(ticket)
            res = await svc.session.regenerate_script_block(script_id, block_id, data)
            if wait:
                res = await svc.wait_for_script_idle(script_id)
            return json.dumps(res, ensure_ascii=False, indent=2)

        raise ValueError(f"Ação inválida: {action}")
