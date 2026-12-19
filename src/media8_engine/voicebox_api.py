"""Dedicated FastAPI router exposing /v1/voice/* core endpoints on media8-engine."""

from __future__ import annotations

from typing import Any, Callable, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from media8_engine import media_portaria
from media8_engine.voicebox_client import VoiceboxProxyError
from media8_engine.voicebox_service import VoiceboxService


class VoiceModelNameRequest(BaseModel):
    model_name: str = Field(..., min_length=1)


class VoiceDesignDescribeRequest(BaseModel):
    description: str = Field(..., min_length=1, max_length=2000)


class VoiceSampleFromProjectRequest(BaseModel):
    project_id: str = Field(..., min_length=1)
    relative_path: str = Field(..., min_length=1)
    reference_text: str | None = None
    start_sec: float | None = Field(default=None, ge=0.0)
    end_sec: float | None = Field(default=None, gt=0.0)


class VoiceGenerateRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=50000)
    profile_id: str | None = None
    profile_name: str | None = None
    brand_kit_id: str | None = None
    engine: str | None = None
    model_size: str | None = None
    language: str | None = None
    seed: int | None = Field(default=None, ge=0)
    instruct: str | None = Field(default=None, max_length=500)
    personality: bool = False
    max_chunk_chars: int | None = Field(default=None, ge=100, le=5000)
    crossfade_ms: int | None = Field(default=None, ge=0, le=500)
    normalize: bool = True
    effects_chain: list[dict[str, Any]] | None = None
    effects_preset_id: str | None = None
    project_id: str | None = None
    target: Literal["inbox", "references", "recipe", "hf_assets"] = "hf_assets"
    subdir: str = "voice"
    filename: str | None = None
    overwrite: bool = False
    portaria_normalize: media_portaria.Normalize = "auto"
    ephemeral: bool = True
    return_audio: bool = False
    output_format: Literal["mp3", "flac", "opus", "wav"] = "wav"


class VoiceGenerateBatchRequest(BaseModel):
    items: list[dict[str, Any]] = Field(..., min_length=1)
    project_id: str | None = None
    brand_kit_id: str | None = None
    target: Literal["inbox", "references", "recipe", "hf_assets"] = "hf_assets"
    subdir: str = "voice"
    ephemeral: bool = True
    portaria_normalize: media_portaria.Normalize = "auto"


class VoiceStoryCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    description: str | None = None


class VoiceStoryAddItemRequest(BaseModel):
    generation_id: str | None = None
    text: str | None = None
    profile_id: str | None = None
    profile_name: str | None = None
    brand_kit_id: str | None = None
    engine: str | None = None
    model_size: str | None = None
    language: str | None = None
    instruct: str | None = None
    effects_preset_id: str | None = None
    start_time_ms: int | None = Field(default=None, ge=0)
    track: int = 0


class VoiceStoryExportRequest(BaseModel):
    format: Literal["mp3", "flac", "opus", "m4b", "wav"] = "mp3"
    chapters: Literal["none", "auto"] = "none"
    project_id: str | None = None
    target: Literal["inbox", "references", "recipe", "hf_assets"] = "hf_assets"
    subdir: str = "voice"
    filename: str | None = None
    overwrite: bool = False
    portaria_normalize: media_portaria.Normalize = "auto"
    delete_after_export: bool = False


class VoiceDubProjectCreateRequest(BaseModel):
    project_id: str = Field(..., min_length=1)
    relative_path: str = Field(..., min_length=1)
    name: str | None = None
    source_language: str | None = None
    target_languages: list[str] = Field(default_factory=list)
    options: dict[str, Any] | None = None
    subtitles: dict[str, Any] | None = None
    ephemeral: bool = True
    wait_analyze: bool = True


class VoiceDubExportRequest(BaseModel):
    format: Literal["mp4", "wav", "srt", "vtt", "txt"] = "mp4"
    language: str | None = None
    include_original: bool = False
    original_only: bool = False
    skip_missing: bool = False
    project_id: str | None = None
    target: Literal["inbox", "references", "recipe", "hf_assets"] = "hf_assets"
    subdir: str = "dub"
    filename: str | None = None
    overwrite: bool = False
    portaria_normalize: media_portaria.Normalize = "auto"
    ephemeral: bool = True


class VoiceCapturePromoteRequest(BaseModel):
    profile_id: str = Field(..., min_length=1)
    reference_text: str | None = None


class VoicePersonalityComposeRequest(BaseModel):
    profile_id: str | None = None
    profile_name: str | None = None


class VoicePersonalityRewriteRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=20000)
    profile_id: str | None = None
    profile_name: str | None = None
    model_size: str | None = None


class VoiceApplyEffectsRequest(BaseModel):
    project_id: str = Field(..., min_length=1)
    source_rel: str = Field(..., min_length=1)
    effects_chain: list[dict[str, Any]] | None = None
    preset_id: str | None = None
    target: Literal["inbox", "references", "recipe", "hf_assets"] = "hf_assets"
    subdir: str = "voice"
    filename: str | None = None
    overwrite: bool = False
    portaria_normalize: media_portaria.Normalize = "auto"


def create_voicebox_router(
    service: VoiceboxService,
    *,
    require_api_key: Callable[..., Any],
    require_admin: Callable[..., Any],
    run_or_enqueue: Callable[..., Any],
) -> APIRouter:
    router = APIRouter(prefix="/v1/voice", tags=["voice"], dependencies=[Depends(require_api_key)])

    async def _call(coro):
        try:
            return await coro
        except VoiceboxProxyError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    # ---------------- Capabilities & Models ----------------

    @router.get("/capabilities")
    async def voice_capabilities():
        return await _call(service.session.capabilities())

    @router.get("/models")
    async def voice_models():
        return await _call(service.session.models_status())

    @router.post("/models/download")
    async def voice_models_download(
        req: VoiceModelNameRequest,
        async_job: bool = Query(default=False),
        batch_id: str | None = Query(default=None),
        request_id: str | None = Query(default=None),
    ):
        return await run_or_enqueue(
            async_job,
            batch_id,
            None,
            "voice_model_download",
            lambda: _call(service.session.download_model(req.model_name)),
            request_id=request_id,
            payload=req.model_dump(mode="json"),
        )

    @router.post("/models/load")
    async def voice_models_load(req: VoiceModelNameRequest):
        async def _load():
            return await _call(service.session.load_model(req.model_name, include_lease=True))

        return await service.lane.submit(_load, cache_key=("load", req.model_name))

    @router.post("/models/unload")
    async def voice_models_unload(req: VoiceModelNameRequest | None = None):
        return await _call(service.session.unload_model(req.model_name if req else None))

    @router.post("/models/drain")
    async def voice_models_drain():
        return await _call(service.session.drain())

    @router.delete("/models/{model_name}", dependencies=[Depends(require_admin)])
    async def voice_models_delete(model_name: str):
        return await _call(service.session.delete_model(model_name))

    # ---------------- Profiles, Samples & Design ----------------

    @router.get("/profiles")
    async def voice_profiles_list():
        return {"profiles": await _call(service.session.list_profiles())}

    @router.get("/profiles/presets/{engine}")
    async def voice_profiles_presets(engine: str):
        return await _call(service.session.list_presets(engine))

    @router.get("/profiles/design/starting-points")
    async def voice_profiles_design_starting_points():
        return await _call(service.session.design_starting_points())

    @router.post("/profiles/design/describe")
    async def voice_profiles_design_describe(req: VoiceDesignDescribeRequest):
        return await _call(service.session.describe_design(req.description))

    @router.post("/profiles/design")
    async def voice_profiles_design_create(body: dict[str, Any]):
        payload = {**body, "voice_type": "designed"}
        return await _call(service.session.create_profile(payload))

    @router.get("/profiles/{profile_id}")
    async def voice_profiles_get(profile_id: str):
        return await _call(service.session.get_profile(profile_id))

    @router.post("/profiles")
    async def voice_profiles_create(body: dict[str, Any]):
        return await _call(service.session.create_profile(body))

    @router.put("/profiles/{profile_id}")
    async def voice_profiles_update(profile_id: str, body: dict[str, Any]):
        return await _call(service.session.update_profile(profile_id, body))

    @router.delete("/profiles/{profile_id}")
    async def voice_profiles_delete(profile_id: str):
        return await _call(service.session.delete_profile(profile_id))

    @router.get("/profiles/{profile_id}/samples")
    async def voice_profile_samples_list(profile_id: str):
        return {"samples": await _call(service.session.list_samples(profile_id))}

    @router.post("/profiles/{profile_id}/samples")
    async def voice_profile_samples_upload(
        profile_id: str,
        file: UploadFile = File(...),
        reference_text: str = Form(...),
    ):
        raw = await file.read()
        return await _call(
            service.session.add_sample_bytes(profile_id, file.filename or "sample.wav", raw, reference_text)
        )

    @router.post("/profiles/{profile_id}/samples-from-project")
    async def voice_profile_samples_from_project(
        profile_id: str,
        req: VoiceSampleFromProjectRequest,
        async_job: bool = Query(default=False),
        batch_id: str | None = Query(default=None),
        request_id: str | None = Query(default=None),
    ):
        return await run_or_enqueue(
            async_job,
            batch_id,
            req.project_id,
            "voice_sample_from_project",
            lambda: _call(
                service.add_sample_from_project(
                    profile_id=profile_id,
                    project_id=req.project_id,
                    relative_path=req.relative_path,
                    reference_text=req.reference_text,
                    start_sec=req.start_sec,
                    end_sec=req.end_sec,
                )
            ),
            request_id=request_id,
            payload=req.model_dump(mode="json"),
        )

    @router.delete("/profiles/samples/{sample_id}")
    async def voice_profile_samples_delete(sample_id: str):
        return await _call(service.session.delete_sample(sample_id))

    @router.put("/profiles/{profile_id}/effects")
    async def voice_profile_set_effects(profile_id: str, body: dict[str, Any]):
        return await _call(service.session.set_profile_effects(profile_id, body.get("effects_chain")))

    @router.get("/profiles/{profile_id}/export")
    async def voice_profile_export(profile_id: str):
        stack, resp = await _call(service.session.export_profile(profile_id))

        async def _iter():
            try:
                async for chunk in resp.aiter_bytes(1 << 16):
                    if chunk:
                        yield chunk
            finally:
                await stack.aclose()

        return StreamingResponse(
            _iter(),
            media_type="application/zip",
            headers={"Content-Disposition": resp.headers.get("content-disposition", f'attachment; filename="{profile_id}.zip"')},
        )

    @router.post("/profiles/import")
    async def voice_profile_import(file: UploadFile = File(...)):
        raw = await file.read()
        return await _call(service.session.import_profile(file.filename or "profile.zip", raw))

    # ---------------- TTS Generation & Batch ----------------

    @router.post("/generate")
    async def voice_generate(
        req: VoiceGenerateRequest,
        async_job: bool = Query(default=False),
        batch_id: str | None = Query(default=None),
        request_id: str | None = Query(default=None),
    ):
        if async_job and req.return_audio:
            raise HTTPException(status_code=400, detail="return_audio=true não suporta async_job=true; informe project_id.")
        return await run_or_enqueue(
            async_job,
            batch_id,
            req.project_id,
            "voice_generate",
            lambda: _call(service.generate(**req.model_dump(), batch_id=batch_id)),
            request_id=request_id,
            payload=req.model_dump(mode="json"),
        )

    @router.post("/generate/batch")
    async def voice_generate_batch(
        req: VoiceGenerateBatchRequest,
        async_job: bool = Query(default=False),
        batch_id: str | None = Query(default=None),
        request_id: str | None = Query(default=None),
    ):
        return await run_or_enqueue(
            async_job,
            batch_id,
            req.project_id,
            "voice_generate_batch",
            lambda: _call(service.generate_batch(**req.model_dump(), batch_id=batch_id)),
            request_id=request_id,
            payload=req.model_dump(mode="json"),
        )

    # ---------------- Pedalboard Effects & Presets ----------------

    @router.get("/effects/available")
    async def voice_effects_available():
        return await _call(service.session.list_available_effects())

    @router.get("/effects/presets")
    async def voice_effects_presets_list():
        return {"presets": await _call(service.session.list_effect_presets())}

    @router.post("/effects/presets")
    async def voice_effects_presets_create(body: dict[str, Any]):
        return await _call(service.session.create_effect_preset(body))

    @router.put("/effects/presets/{preset_id}")
    async def voice_effects_presets_update(preset_id: str, body: dict[str, Any]):
        return await _call(service.session.update_effect_preset(preset_id, body))

    @router.delete("/effects/presets/{preset_id}")
    async def voice_effects_presets_delete(preset_id: str):
        return await _call(service.session.delete_effect_preset(preset_id))

    @router.post("/audio/apply-effects")
    async def voice_audio_apply_effects(
        req: VoiceApplyEffectsRequest,
        async_job: bool = Query(default=False),
        batch_id: str | None = Query(default=None),
        request_id: str | None = Query(default=None),
    ):
        return await run_or_enqueue(
            async_job,
            batch_id,
            req.project_id,
            "voice_apply_effects",
            lambda: _call(service.apply_effects_to_project_audio(**req.model_dump())),
            request_id=request_id,
            payload=req.model_dump(mode="json"),
        )

    # ---------------- Stories (Multi-Track) ----------------

    @router.get("/stories")
    async def voice_stories_list():
        return {"stories": await _call(service.session.list_stories())}

    @router.post("/stories")
    async def voice_stories_create(req: VoiceStoryCreateRequest):
        return await _call(service.session.create_story(req.name, req.description))

    @router.get("/stories/{story_id}")
    async def voice_stories_get(story_id: str):
        return await _call(service.session.get_story(story_id))

    @router.put("/stories/{story_id}")
    async def voice_stories_update(story_id: str, req: VoiceStoryCreateRequest):
        return await _call(service.session.update_story(story_id, req.name, req.description))

    @router.delete("/stories/{story_id}")
    async def voice_stories_delete(story_id: str):
        return await _call(service.session.delete_story(story_id))

    @router.post("/stories/{story_id}/items")
    async def voice_stories_add_item(story_id: str, req: VoiceStoryAddItemRequest):
        return await _call(service.add_generated_item_to_story(story_id=story_id, **req.model_dump()))

    @router.delete("/stories/{story_id}/items/{item_id}")
    async def voice_stories_remove_item(story_id: str, item_id: str):
        return await _call(service.session.remove_story_item(story_id, item_id))

    @router.put("/stories/{story_id}/items/times")
    async def voice_stories_update_times(story_id: str, body: dict[str, Any]):
        return await _call(service.session.update_story_item_times(story_id, body.get("updates") or []))

    @router.put("/stories/{story_id}/items/reorder")
    async def voice_stories_reorder(story_id: str, body: dict[str, Any]):
        return await _call(service.session.reorder_story_items(story_id, body.get("generation_ids") or []))

    @router.put("/stories/{story_id}/items/{item_id}/move")
    async def voice_stories_move(story_id: str, item_id: str, body: dict[str, Any]):
        return await _call(
            service.session.move_story_item(
                story_id,
                item_id,
                start_time_ms=int(body["start_time_ms"]),
                track=int(body.get("track", 0)),
            )
        )

    @router.put("/stories/{story_id}/items/{item_id}/trim")
    async def voice_stories_trim(story_id: str, item_id: str, body: dict[str, Any]):
        return await _call(
            service.session.trim_story_item(
                story_id,
                item_id,
                trim_start_ms=int(body["trim_start_ms"]),
                trim_end_ms=int(body["trim_end_ms"]),
            )
        )

    @router.put("/stories/{story_id}/items/{item_id}/volume")
    async def voice_stories_volume(story_id: str, item_id: str, body: dict[str, Any]):
        return await _call(service.session.set_story_item_volume(story_id, item_id, float(body["volume"])))

    @router.post("/stories/{story_id}/items/{item_id}/split")
    async def voice_stories_split(story_id: str, item_id: str, body: dict[str, Any]):
        return await _call(service.session.split_story_item(story_id, item_id, int(body["split_time_ms"])))

    @router.post("/stories/{story_id}/items/{item_id}/duplicate")
    async def voice_stories_duplicate(story_id: str, item_id: str):
        return await _call(service.session.duplicate_story_item(story_id, item_id))

    @router.put("/stories/{story_id}/items/{item_id}/version")
    async def voice_stories_version(story_id: str, item_id: str, body: dict[str, Any]):
        return await _call(service.session.set_story_item_version(story_id, item_id, body.get("version_id")))

    @router.post("/stories/{story_id}/export")
    async def voice_stories_export(
        story_id: str,
        req: VoiceStoryExportRequest,
        async_job: bool = Query(default=False),
        batch_id: str | None = Query(default=None),
        request_id: str | None = Query(default=None),
    ):
        if async_job and not req.project_id:
            raise HTTPException(status_code=400, detail="async_job=true exige project_id no export de story.")
        return await run_or_enqueue(
            async_job,
            batch_id,
            req.project_id,
            "voice_story_export",
            lambda: _call(
                service.export_story_to_project(
                    story_id,
                    fmt=req.format,
                    chapters=req.chapters,
                    project_id=req.project_id,
                    target=req.target,
                    subdir=req.subdir,
                    filename=req.filename,
                    overwrite=req.overwrite,
                    portaria_normalize=req.portaria_normalize,
                    delete_after_export=req.delete_after_export,
                )
            ),
            request_id=request_id,
            payload={"story_id": story_id, **req.model_dump(mode="json")},
        )

    # ---------------- Dubbing ----------------

    @router.get("/dub/capabilities")
    async def voice_dub_capabilities():
        return await _call(service.session.dub_capabilities())

    @router.get("/dub/models")
    async def voice_dub_models():
        return await _call(service.session.dub_models())

    @router.post("/dub/models/{name}")
    async def voice_dub_models_install(name: str):
        return await _call(service.session.dub_install_model(name))

    @router.delete("/dub/models/{name}", dependencies=[Depends(require_admin)])
    async def voice_dub_models_delete(name: str):
        return await _call(service.session.dub_delete_model(name))

    @router.post("/dub/projects")
    async def voice_dub_projects_create(
        req: VoiceDubProjectCreateRequest,
        async_job: bool = Query(default=False),
        batch_id: str | None = Query(default=None),
        request_id: str | None = Query(default=None),
    ):
        return await run_or_enqueue(
            async_job,
            batch_id,
            req.project_id,
            "voice_dub_create",
            lambda: _call(service.dub_create_from_project(**req.model_dump())),
            request_id=request_id,
            payload=req.model_dump(mode="json"),
        )

    @router.get("/dub/projects")
    async def voice_dub_projects_list():
        return await _call(service.session.list_dub_projects())

    @router.get("/dub/projects/{dub_project_id}")
    async def voice_dub_projects_get(dub_project_id: str):
        return await _call(service.session.get_dub_project(dub_project_id))

    @router.patch("/dub/projects/{dub_project_id}")
    async def voice_dub_projects_patch(dub_project_id: str, body: dict[str, Any]):
        return await _call(service.session.patch_dub_project(dub_project_id, body))

    @router.delete("/dub/projects/{dub_project_id}")
    async def voice_dub_projects_delete(dub_project_id: str):
        return await _call(service.session.delete_dub_project(dub_project_id))

    @router.get("/dub/projects/{dub_project_id}/lines")
    async def voice_dub_lines_get(
        dub_project_id: str,
        lang: str | None = Query(default=None),
        only_issues: bool = Query(default=False),
        format: str = Query(default="json"),
    ):
        return await _call(service.session.get_dub_lines(dub_project_id, lang=lang, only_issues=only_issues, fmt=format))

    @router.patch("/dub/projects/{dub_project_id}/lines")
    async def voice_dub_lines_patch(dub_project_id: str, body: dict[str, Any]):
        return await _call(service.session.patch_dub_lines(dub_project_id, body))

    @router.post("/dub/projects/{dub_project_id}/subtitles")
    async def voice_dub_subtitles_import(dub_project_id: str, body: dict[str, Any]):
        return await _call(service.session.import_dub_subtitles(dub_project_id, body))

    @router.post("/dub/projects/{dub_project_id}/translate")
    async def voice_dub_translate(
        dub_project_id: str,
        body: dict[str, Any],
        wait: bool = Query(default=True),
        async_job: bool = Query(default=False),
        batch_id: str | None = Query(default=None),
        request_id: str | None = Query(default=None),
    ):
        return await run_or_enqueue(
            async_job,
            batch_id,
            None,
            "voice_dub_translate",
            lambda: _call(service.dub_run_stage(dub_project_id, stage="translate", body=body, wait=wait)),
            request_id=request_id,
            payload={"dub_project_id": dub_project_id, **body},
        )

    @router.post("/dub/projects/{dub_project_id}/shorten")
    async def voice_dub_shorten(
        dub_project_id: str,
        body: dict[str, Any],
        wait: bool = Query(default=True),
        async_job: bool = Query(default=False),
        batch_id: str | None = Query(default=None),
        request_id: str | None = Query(default=None),
    ):
        return await run_or_enqueue(
            async_job,
            batch_id,
            None,
            "voice_dub_shorten",
            lambda: _call(service.dub_run_stage(dub_project_id, stage="shorten", body=body, wait=wait)),
            request_id=request_id,
            payload={"dub_project_id": dub_project_id, **body},
        )

    @router.post("/dub/projects/{dub_project_id}/paste")
    async def voice_dub_paste(dub_project_id: str, body: dict[str, Any]):
        return await _call(service.session.paste_dub_text(dub_project_id, body))

    @router.post("/dub/projects/{dub_project_id}/generate")
    async def voice_dub_generate(
        dub_project_id: str,
        body: dict[str, Any],
        wait: bool = Query(default=True),
        async_job: bool = Query(default=False),
        batch_id: str | None = Query(default=None),
        request_id: str | None = Query(default=None),
    ):
        return await run_or_enqueue(
            async_job,
            batch_id,
            None,
            "voice_dub_generate",
            lambda: _call(service.dub_run_stage(dub_project_id, stage="generate", body=body, wait=wait)),
            request_id=request_id,
            payload={"dub_project_id": dub_project_id, **body},
        )

    @router.get("/dub/projects/{dub_project_id}/plan")
    async def voice_dub_plan(dub_project_id: str, language: str | None = Query(default=None)):
        return await _call(service.session.get_dub_plan(dub_project_id, language=language))

    @router.get("/dub/projects/{dub_project_id}/speakers")
    async def voice_dub_speakers_list(dub_project_id: str):
        return await _call(service.session.list_dub_speakers(dub_project_id))

    @router.patch("/dub/projects/{dub_project_id}/speakers/{speaker_id}")
    async def voice_dub_speakers_patch(dub_project_id: str, speaker_id: str, body: dict[str, Any]):
        return await _call(service.session.patch_dub_speaker(dub_project_id, speaker_id, body))

    @router.post("/dub/projects/{dub_project_id}/speakers/{speaker_id}/save-voice")
    async def voice_dub_speakers_save_voice(dub_project_id: str, speaker_id: str, body: dict[str, Any]):
        return await _call(service.session.save_dub_speaker_voice(dub_project_id, speaker_id, str(body["name"])))

    @router.post("/dub/projects/{dub_project_id}/export")
    async def voice_dub_export(
        dub_project_id: str,
        req: VoiceDubExportRequest,
        async_job: bool = Query(default=False),
        batch_id: str | None = Query(default=None),
        request_id: str | None = Query(default=None),
    ):
        return await run_or_enqueue(
            async_job,
            batch_id,
            req.project_id,
            "voice_dub_export",
            lambda: _call(
                service.dub_export_to_project(
                    dub_project_id,
                    fmt=req.format,
                    language=req.language,
                    include_original=req.include_original,
                    original_only=req.original_only,
                    skip_missing=req.skip_missing,
                    project_id=req.project_id,
                    target=req.target,
                    subdir=req.subdir,
                    filename=req.filename,
                    overwrite=req.overwrite,
                    portaria_normalize=req.portaria_normalize,
                    ephemeral=req.ephemeral,
                )
            ),
            request_id=request_id,
            payload={"dub_project_id": dub_project_id, **req.model_dump(mode="json")},
        )

    @router.get("/dub/jobs/{job_id}")
    async def voice_dub_job_get(job_id: str):
        return await _call(service.session.get_dub_job(job_id))

    @router.post("/dub/jobs/{job_id}/cancel")
    async def voice_dub_job_cancel(job_id: str):
        return await _call(service.session.cancel_dub_job(job_id))

    @router.post("/dub/jobs/{job_id}/resume")
    async def voice_dub_job_resume(job_id: str):
        return await _call(service.session.resume_dub_job(job_id))

    # ---------------- Captures & Personality ----------------

    @router.get("/captures")
    async def voice_captures_list(source: str | None = Query(default=None), limit: int = 50, offset: int = 0):
        return await _call(service.session.list_captures(source=source, limit=limit, offset=offset))

    @router.get("/captures/{capture_id}")
    async def voice_captures_get(capture_id: str):
        return await _call(service.session.get_capture(capture_id))

    @router.delete("/captures/{capture_id}")
    async def voice_captures_delete(capture_id: str):
        return await _call(service.session.delete_capture(capture_id))

    @router.post("/captures/{capture_id}/refine")
    async def voice_captures_refine(capture_id: str, body: dict[str, Any] | None = None):
        return await _call(
            service.lane.submit(
                lambda: service.session.refine_capture(capture_id, body, include_lease=True),
                cache_key=("llm", "refine"),
            )
        )

    @router.post("/captures/{capture_id}/promote-sample")
    async def voice_captures_promote_sample(capture_id: str, req: VoiceCapturePromoteRequest):
        return await _call(
            service.promote_capture_to_sample(
                capture_id=capture_id,
                profile_id=req.profile_id,
                reference_text=req.reference_text,
            )
        )

    @router.post("/personality/compose")
    async def voice_personality_compose(req: VoicePersonalityComposeRequest):
        return await _call(service.compose_personality(profile_id=req.profile_id, profile_name=req.profile_name))

    @router.post("/personality/rewrite")
    async def voice_personality_rewrite(req: VoicePersonalityRewriteRequest):
        return await _call(
            service.rewrite_personality(
                text=req.text,
                profile_id=req.profile_id,
                profile_name=req.profile_name,
                model_size=req.model_size,
            )
        )

    # ---------------- Structured Stories (História Estruturada) ----------------

    @router.get("/scripts/settings")
    async def voice_scripts_get_settings():
        return await _call(service.session.get_script_settings())

    @router.put("/scripts/settings")
    async def voice_scripts_update_settings(body: dict[str, Any]):
        return await _call(service.session.update_script_settings(body))

    @router.post("/scripts/preview-split")
    async def voice_scripts_preview_split(body: dict[str, Any]):
        return await _call(service.session.preview_script_split(body))

    @router.get("/scripts")
    async def voice_scripts_list():
        return await _call(service.session.list_scripts())

    @router.post("/scripts")
    async def voice_scripts_create(body: dict[str, Any]):
        return await _call(service.session.create_script(body))

    @router.get("/scripts/{script_id}")
    async def voice_scripts_get(script_id: str):
        return await _call(service.session.get_script(script_id))

    @router.patch("/scripts/{script_id}")
    async def voice_scripts_update(script_id: str, body: dict[str, Any]):
        return await _call(service.session.update_script(script_id, body))

    @router.delete("/scripts/{script_id}")
    async def voice_scripts_delete(script_id: str):
        return await _call(service.session.delete_script(script_id))

    @router.post("/scripts/{script_id}/split")
    async def voice_scripts_split(script_id: str, body: dict[str, Any]):
        return await _call(service.session.split_script(script_id, body))

    @router.post("/scripts/{script_id}/blocks/bulk-update")
    async def voice_scripts_blocks_bulk_update(script_id: str, body: dict[str, Any]):
        return await _call(service.session.bulk_update_script_blocks(script_id, body))

    @router.put("/scripts/{script_id}/blocks/reorder")
    async def voice_scripts_blocks_reorder(script_id: str, body: dict[str, Any]):
        return await _call(service.session.reorder_script_blocks(script_id, list(body.get("block_ids") or [])))

    @router.patch("/scripts/{script_id}/blocks/{block_id}")
    async def voice_scripts_block_update(script_id: str, block_id: str, body: dict[str, Any]):
        return await _call(service.session.update_script_block(script_id, block_id, body))

    @router.post("/scripts/{script_id}/blocks/{block_id}/split")
    async def voice_scripts_block_split(script_id: str, block_id: str, body: dict[str, Any] | None = None):
        return await _call(service.session.split_script_block(script_id, block_id, body))

    @router.post("/scripts/{script_id}/blocks/{block_id}/merge")
    async def voice_scripts_block_merge(script_id: str, block_id: str, body: dict[str, Any] | None = None):
        return await _call(service.session.merge_script_blocks(script_id, block_id, body))

    @router.delete("/scripts/{script_id}/blocks/{block_id}")
    async def voice_scripts_block_delete(script_id: str, block_id: str):
        return await _call(service.session.delete_script_block(script_id, block_id))

    @router.post("/scripts/{script_id}/render")
    async def voice_scripts_render(
        script_id: str,
        body: dict[str, Any] | None = None,
        wait: bool = Query(default=False),
        async_job: bool = Query(default=False),
        batch_id: str | None = Query(default=None),
        request_id: str | None = Query(default=None),
    ):
        req_body = body if body is not None else {"all_pending": True}

        async def _exec():
            enq = await service.session.render_script(script_id, req_body)
            if wait or async_job:
                detail = await service.wait_for_script_idle(script_id)
                return {"render": enq, "script": detail}
            return enq

        return await run_or_enqueue(
            async_job,
            batch_id,
            None,
            "voice_script_render",
            lambda: _call(_exec()),
            request_id=request_id,
            payload={"script_id": script_id, **req_body},
        )

    @router.post("/scripts/{script_id}/cancel")
    async def voice_scripts_cancel(script_id: str):
        return await _call(service.session.cancel_script(script_id))

    @router.post("/scripts/{script_id}/blocks/{block_id}/regenerate")
    async def voice_scripts_block_regenerate(
        script_id: str,
        block_id: str,
        body: dict[str, Any] | None = None,
        wait: bool = Query(default=False),
        async_job: bool = Query(default=False),
        batch_id: str | None = Query(default=None),
        request_id: str | None = Query(default=None),
    ):
        req_body = body or {}

        async def _exec():
            res = await service.session.regenerate_script_block(script_id, block_id, req_body)
            if wait or async_job:
                return await service.wait_for_script_idle(script_id)
            return res

        return await run_or_enqueue(
            async_job,
            batch_id,
            None,
            "voice_script_regenerate_block",
            lambda: _call(_exec()),
            request_id=request_id,
            payload={"script_id": script_id, "block_id": block_id, **req_body},
        )

    @router.post("/scripts/{script_id}/export")
    async def voice_scripts_export(
        script_id: str,
        req: VoiceStoryExportRequest,
        async_job: bool = Query(default=False),
        batch_id: str | None = Query(default=None),
        request_id: str | None = Query(default=None),
    ):
        if async_job and not req.project_id:
            raise HTTPException(status_code=400, detail="async_job=true exige project_id no export de script.")
        return await run_or_enqueue(
            async_job,
            batch_id,
            req.project_id,
            "voice_script_export",
            lambda: _call(
                service.export_script_to_project(
                    script_id,
                    fmt=req.format,
                    chapters=req.chapters,
                    project_id=req.project_id,
                    target=req.target,
                    subdir=req.subdir,
                    filename=req.filename,
                    overwrite=req.overwrite,
                    portaria_normalize=req.portaria_normalize,
                )
            ),
            request_id=request_id,
            payload={"script_id": script_id, **req.model_dump(mode="json")},
        )

    return router
