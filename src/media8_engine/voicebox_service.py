"""High-level Voicebox orchestration: ResidentGpuLane, Portaria publishing & ephemeral cleanup."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from fastapi.responses import StreamingResponse

from media8_engine import brand_kits, media_portaria, transfer
from media8_engine.config import Settings
from media8_engine.resident_gpu import ResidentGpuLane
from media8_engine.scheduler import ResourceScheduler
from media8_engine.storage_guard import mutation
from media8_engine.voicebox_client import VoiceboxProxyError, VoiceboxSession

logger = logging.getLogger(__name__)

_CPU_ONLY_ENGINES = frozenset({"kokoro", "parakeet"})


def is_cpu_tts_engine(engine: str | None, profile: dict[str, Any] | None = None) -> bool:
    eff = (engine or "").strip().lower()
    if not eff and profile:
        if profile.get("voice_type") == "preset" and profile.get("preset_engine"):
            eff = str(profile["preset_engine"]).strip().lower()
        elif profile.get("default_engine"):
            eff = str(profile["default_engine"]).strip().lower()
    return eff in _CPU_ONLY_ENGINES


def _safe_audio_filename(filename: str | None, *, default_stem: str = "voice", ext: str = ".wav") -> str:
    if filename and filename.strip():
        clean = transfer.sanitize_filename(filename.strip())
        if "." not in clean:
            clean = f"{clean}{ext}"
        return clean
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", default_stem).strip("._-")[:32] or "voice"
    return f"{stem}_{uuid.uuid4().hex[:8]}{ext}"


def _record_voice_provenance(proj: Path, entry: dict[str, Any]) -> None:
    """Append provenance entry to recipe/voice_generations.json atomically."""
    recipe_dir = proj / "recipe"
    recipe_dir.mkdir(parents=True, exist_ok=True)
    target = recipe_dir / "voice_generations.json"
    entries: list[dict[str, Any]] = []
    if target.is_file():
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                entries = raw
            elif isinstance(raw, dict) and isinstance(raw.get("generations"), list):
                entries = raw["generations"]
        except Exception:
            entries = []
    entries.append(entry)
    tmp = target.with_name(f".{target.name}.{uuid.uuid4().hex[:6]}.part")
    tmp.write_text(json.dumps({"schema_version": 1, "generations": entries[-200:]}, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(target)


_AUDIO_MEDIA_TYPES = {
    "mp3": "audio/mpeg",
    "flac": "audio/flac",
    "opus": "audio/opus",
    "m4b": "audio/mp4",
    "wav": "audio/wav",
}


class VoiceboxService:
    """Coordinates m8-voicebox calls with GPU scheduling and Portaria publishing."""

    def __init__(
        self,
        settings: Settings,
        scheduler: ResourceScheduler,
        voicebox_lane: ResidentGpuLane,
        portaria_cpu: asyncio.Semaphore | None,
        session: VoiceboxSession,
        *,
        run_transcription=None,
    ) -> None:
        self.settings = settings
        self.scheduler = scheduler
        self.lane = voicebox_lane
        self.portaria_cpu = portaria_cpu
        self.session = session
        self.run_transcription = run_transcription

    async def resolve_profile(self, *, profile_id: str | None = None, profile_name: str | None = None) -> dict[str, Any]:
        if profile_id:
            return await self.session.get_profile(profile_id)
        if profile_name:
            needle = profile_name.strip().lower()
            profiles = await self.session.list_profiles()
            for p in profiles:
                if str(p.get("name", "")).strip().lower() == needle:
                    return p
            for p in profiles:
                if str(p.get("id", "")).strip() == profile_name.strip():
                    return p
            raise HTTPException(status_code=404, detail=f"Perfil de voz não encontrado: {profile_name!r}")
        raise HTTPException(status_code=400, detail="Informe profile_id ou profile_name.")

    async def resolve_effects_chain(
        self,
        *,
        effects_chain: list[dict[str, Any]] | None = None,
        effects_preset_id: str | None = None,
    ) -> list[dict[str, Any]] | None:
        if effects_chain is not None:
            return effects_chain
        if not effects_preset_id:
            return None
        presets = await self.session.list_effect_presets()
        needle = effects_preset_id.strip().lower()
        for preset in presets:
            if str(preset.get("id", "")).strip() == effects_preset_id.strip() or str(preset.get("name", "")).strip().lower() == needle:
                return preset.get("effects_chain")
        raise HTTPException(status_code=404, detail=f"Preset de efeito não encontrado: {effects_preset_id!r}")

    async def _run_on_satellite(
        self,
        *,
        payload: dict[str, Any],
        engine: str | None,
        model_size: str | None,
        profile: dict[str, Any],
        ephemeral: bool,
        batch_id: str | None = None,
        on_submitted=None,
    ) -> dict[str, Any]:
        cpu_only = is_cpu_tts_engine(engine, profile)

        async def _exec() -> dict[str, Any]:
            submitted = await self.session.submit_generate(payload, include_lease=not cpu_only, ephemeral=ephemeral)
            gen_id = submitted["id"]
            if on_submitted is not None:
                on_submitted(gen_id)
            return await self.session.poll_generation(gen_id)

        if cpu_only:
            return await _exec()

        eff_engine = engine or profile.get("default_engine") or "qwen"
        eff_size = model_size or profile.get("default_model_size") or "1.7B"
        return await self.lane.submit(_exec, batch=batch_id, cache_key=(eff_engine, eff_size))

    async def generate(
        self,
        *,
        text: str,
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
        target: str = "hf_assets",
        subdir: str = "voice",
        filename: str | None = None,
        overwrite: bool = False,
        portaria_normalize: media_portaria.Normalize = "auto",
        ephemeral: bool = True,
        return_audio: bool = False,
        output_format: str = "wav",
        batch_id: str | None = None,
    ) -> dict[str, Any] | StreamingResponse:
        proj: Path | None = None
        clean_pid: str | None = None
        if project_id and project_id.strip():
            clean_pid = project_id.strip()
            with mutation(self.settings, clean_pid, hold_dependencies=False):
                proj = transfer.ensure_project_hot_for_write(self.settings, clean_pid).resolve()

        voice_cfg: dict[str, Any] = {}
        if brand_kit_id or proj is not None:
            voice_cfg = brand_kits.resolve_voice_config(
                self.settings,
                proj_dir=proj,
                brand_kit_id=brand_kit_id,
            )

        eff_profile_id = profile_id or voice_cfg.get("profile_id")
        eff_profile_name = profile_name or voice_cfg.get("profile_name")
        eff_engine = engine or voice_cfg.get("default_engine")
        eff_model_size = model_size or voice_cfg.get("default_model_size")
        eff_instruct = instruct if instruct is not None else voice_cfg.get("instruct")
        eff_effects_preset = effects_preset_id or voice_cfg.get("effects_preset_id")
        eff_effects_chain = effects_chain if effects_chain is not None else voice_cfg.get("effects_chain")
        eff_chunk = int(max_chunk_chars if max_chunk_chars is not None else (voice_cfg.get("max_chunk_chars") or 800))
        eff_crossfade = int(crossfade_ms if crossfade_ms is not None else (voice_cfg.get("crossfade_ms") or 50))
        spoken_text = brand_kits.apply_phonetic_glossary(text, voice_cfg.get("phonetic_glossary"))

        profile = await self.resolve_profile(profile_id=eff_profile_id, profile_name=eff_profile_name)
        resolved_chain = await self.resolve_effects_chain(
            effects_chain=eff_effects_chain,
            effects_preset_id=eff_effects_preset,
        )
        eff_language = language or voice_cfg.get("language") or profile.get("language") or "pt"
        payload: dict[str, Any] = {
            "profile_id": profile["id"],
            "text": spoken_text,
            "language": eff_language,
            "max_chunk_chars": eff_chunk,
            "crossfade_ms": eff_crossfade,
            "normalize": normalize,
            "personality": personality,
        }
        if eff_engine:
            payload["engine"] = eff_engine
        if eff_model_size:
            payload["model_size"] = eff_model_size
        if seed is not None:
            payload["seed"] = seed
        if eff_instruct is not None:
            payload["instruct"] = eff_instruct
        if resolved_chain is not None:
            payload["effects_chain"] = resolved_chain

        gen_done: dict[str, Any] | None = None
        gen_id_holder: list[str] = []
        gen_id: str | None = None

        try:
            gen_done = await self._run_on_satellite(
                payload=payload,
                engine=eff_engine,
                model_size=eff_model_size,
                profile=profile,
                ephemeral=ephemeral,
                batch_id=batch_id,
                on_submitted=gen_id_holder.append,
            )
            gen_id = gen_done["id"]

            if proj is not None and clean_pid is not None:
                eff_subdir = subdir if target == "hf_assets" else ""
                safe_name = _safe_audio_filename(filename, default_stem=profile.get("name", "voice"), ext=f".{output_format}")
                dest = transfer._destination(proj, target, eff_subdir, safe_name)
                stack, resp = await self.session.open_audio_stream(gen_id, fmt=output_format)
                try:
                    provenance = {
                        "origin": "m8-voicebox",
                        "profile_id": profile["id"],
                        "profile_name": profile.get("name"),
                        "brand_kit_id": brand_kit_id,
                        "engine": gen_done.get("engine") or eff_engine,
                        "model_size": gen_done.get("model_size") or eff_model_size,
                        "language": gen_done.get("language") or eff_language,
                        "seed": gen_done.get("seed"),
                        "instruct": eff_instruct,
                        "effects_preset_id": eff_effects_preset,
                        "glossary_applied": spoken_text != text,
                        "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                        "spoken_text_sha256": hashlib.sha256(spoken_text.encode("utf-8")).hexdigest(),
                        "duration": gen_done.get("duration"),
                        "sample_rate": gen_done.get("sample_rate"),
                    }
                    receipt = await transfer._write_stream_atomic(
                        settings=self.settings,
                        proj=proj,
                        dest=dest,
                        target=target,
                        project_id=proj.name,
                        chunks=resp.aiter_bytes(1 << 20),
                        overwrite=overwrite,
                        expected_sha256=None,
                        origin="voicebox",
                        normalize=portaria_normalize,
                        scheduler=self.scheduler,
                        cpu_pool=self.portaria_cpu,
                        provenance=provenance,
                    )
                    with mutation(self.settings, clean_pid, hold_dependencies=False):
                        _record_voice_provenance(
                            proj,
                            {
                                **provenance,
                                "created_at": datetime.now(UTC).isoformat(),
                                "stored_path": receipt["stored_path"],
                                "stored_sha256": receipt["stored_sha256"],
                                "reused": receipt.get("reused", False),
                            },
                        )
                    return {
                        "generation_id": gen_id,
                        "ephemeral": ephemeral,
                        "purge_deferred": False,
                        "voice": provenance,
                        **receipt,
                    }
                finally:
                    await stack.aclose()

            if return_audio:
                stack, resp = await self.session.open_audio_stream(gen_id, fmt=output_format)
                media_type = _AUDIO_MEDIA_TYPES.get(output_format, "audio/wav")
                dl_name = _safe_audio_filename(filename, default_stem="voice", ext=f".{output_format}")

                async def _stream_and_cleanup() -> AsyncIterator[bytes]:
                    try:
                        async for chunk in resp.aiter_bytes(1 << 20):
                            if chunk:
                                yield chunk
                    finally:
                        await stack.aclose()
                        if ephemeral and gen_id:
                            await self.session.delete_generation(gen_id)

                return StreamingResponse(
                    _stream_and_cleanup(),
                    media_type=media_type,
                    headers={"Content-Disposition": f'attachment; filename="{dl_name}"'},
                )

            # Metadata-only return (caller asked ephemeral=false to keep inside Voicebox)
            return {"generation": gen_done, "ephemeral": ephemeral}
        finally:
            target_del_id = gen_id or (gen_id_holder[0] if gen_id_holder else None)
            if ephemeral and target_del_id and not return_audio:
                await self.session.delete_generation(target_del_id)

    async def generate_batch(
        self,
        *,
        items: list[dict[str, Any]],
        project_id: str | None = None,
        brand_kit_id: str | None = None,
        target: str = "hf_assets",
        subdir: str = "voice",
        batch_id: str | None = None,
        ephemeral: bool = True,
        portaria_normalize: media_portaria.Normalize = "auto",
    ) -> dict[str, Any]:
        if not items:
            raise HTTPException(status_code=400, detail="items não pode ser vazio.")
        results: list[dict[str, Any]] = []
        for idx, item in enumerate(items):
            res = await self.generate(
                text=item["text"],
                profile_id=item.get("profile_id"),
                profile_name=item.get("profile_name"),
                brand_kit_id=item.get("brand_kit_id") or brand_kit_id,
                engine=item.get("engine"),
                model_size=item.get("model_size"),
                language=item.get("language"),
                seed=item.get("seed"),
                instruct=item.get("instruct"),
                personality=bool(item.get("personality", False)),
                max_chunk_chars=item.get("max_chunk_chars"),
                crossfade_ms=item.get("crossfade_ms"),
                normalize=bool(item.get("normalize", True)),
                effects_chain=item.get("effects_chain"),
                effects_preset_id=item.get("effects_preset_id"),
                project_id=item.get("project_id") or project_id,
                target=item.get("target") or target,
                subdir=item.get("subdir") or subdir,
                filename=item.get("filename") or f"line_{idx + 1:03d}.wav",
                overwrite=bool(item.get("overwrite", False)),
                portaria_normalize=item.get("portaria_normalize") or portaria_normalize,
                ephemeral=ephemeral,
                return_audio=False,
                batch_id=batch_id,
            )
            results.append(res)
        return {"count": len(results), "batch_id": batch_id, "items": results}

    async def add_sample_from_project(
        self,
        *,
        profile_id: str,
        project_id: str,
        relative_path: str,
        reference_text: str | None = None,
        start_sec: float | None = None,
        end_sec: float | None = None,
    ) -> dict[str, Any]:
        proj = (self.settings.projects_dir / project_id).resolve()
        if not proj.is_dir():
            raise HTTPException(status_code=404, detail=f"Projeto não encontrado: {project_id}")
        target = (proj / relative_path).resolve()
        if target != proj and proj not in target.parents:
            raise HTTPException(status_code=403, detail="Caminho fora do projeto.")
        if not target.is_file():
            raise HTTPException(status_code=404, detail=f"Arquivo não encontrado: {relative_path}")

        text = (reference_text or "").strip()
        if not text:
            if self.run_transcription is None:
                raise HTTPException(status_code=400, detail="reference_text obrigatório (transcrição indisponível).")
            tr = await self.run_transcription(server_path=target, language="pt", align=False)
            text = str(tr.get("text") or "").strip()
            if not text:
                raise HTTPException(status_code=422, detail="Não foi possível transcrever fala no arquivo de referência.")

        # Zero-copy path inside satellite container (/data/m8studio/projects/<pid>/...)
        rel_from_studio = target.relative_to(self.settings.m8_studio_data.resolve()).as_posix()
        studio_path = f"/data/m8studio/{rel_from_studio}"
        return await self.session.add_sample_from_path(
            profile_id,
            source_path=studio_path,
            reference_text=text,
            start_sec=start_sec,
            end_sec=end_sec,
        )

    async def apply_effects_to_project_audio(
        self,
        *,
        project_id: str,
        source_rel: str,
        effects_chain: list[dict[str, Any]] | None = None,
        preset_id: str | None = None,
        target: str = "hf_assets",
        subdir: str = "voice",
        filename: str | None = None,
        overwrite: bool = False,
        portaria_normalize: media_portaria.Normalize = "auto",
    ) -> dict[str, Any]:
        with mutation(self.settings, project_id, hold_dependencies=False):
            proj = transfer.ensure_project_hot_for_write(self.settings, project_id).resolve()
        src = (proj / source_rel).resolve()
        if src != proj and proj not in src.parents:
            raise HTTPException(status_code=403, detail="Caminho fora do projeto.")
        if not src.is_file():
            raise HTTPException(status_code=404, detail=f"Arquivo não encontrado: {source_rel}")

        rel_from_studio = src.relative_to(self.settings.m8_studio_data.resolve()).as_posix()
        studio_path = f"/data/m8studio/{rel_from_studio}"

        eff_subdir = subdir if target == "hf_assets" else ""
        safe_name = _safe_audio_filename(filename, default_stem=f"{src.stem}_fx", ext=".wav")
        dest = transfer._destination(proj, target, eff_subdir, safe_name)

        stack, resp = await self.session.open_apply_effects_stream(
            source_path=studio_path,
            effects_chain=effects_chain,
            preset_id=preset_id,
        )
        try:
            receipt = await transfer._write_stream_atomic(
                settings=self.settings,
                proj=proj,
                dest=dest,
                target=target,
                project_id=proj.name,
                chunks=resp.aiter_bytes(1 << 20),
                overwrite=overwrite,
                expected_sha256=None,
                origin="voicebox_effects",
                normalize=portaria_normalize,
                scheduler=self.scheduler,
                cpu_pool=self.portaria_cpu,
                provenance={
                    "origin": "m8-voicebox-effects",
                    "source_rel": source_rel,
                    "preset_id": preset_id,
                    "effects_chain": effects_chain,
                },
            )
            return receipt
        finally:
            await stack.aclose()

    # ---------------- Stories (Multi-Track) ----------------

    async def add_generated_item_to_story(
        self,
        *,
        story_id: str,
        generation_id: str | None = None,
        text: str | None = None,
        profile_id: str | None = None,
        profile_name: str | None = None,
        brand_kit_id: str | None = None,
        engine: str | None = None,
        model_size: str | None = None,
        language: str | None = None,
        instruct: str | None = None,
        effects_preset_id: str | None = None,
        start_time_ms: int | None = None,
        track: int = 0,
    ) -> dict[str, Any]:
        gid = generation_id
        gen_meta: dict[str, Any] | None = None
        if not gid:
            if not text:
                raise HTTPException(status_code=400, detail="Informe generation_id ou text para gerar e inserir na story.")
            gen_res = await self.generate(
                text=text,
                profile_id=profile_id,
                profile_name=profile_name,
                brand_kit_id=brand_kit_id,
                engine=engine,
                model_size=model_size,
                language=language,
                instruct=instruct,
                effects_preset_id=effects_preset_id,
                ephemeral=False,
                return_audio=False,
            )
            gen_meta = gen_res.get("generation") if isinstance(gen_res, dict) else None
            if not isinstance(gen_meta, dict) or not gen_meta.get("id"):
                raise HTTPException(status_code=500, detail="Falha ao obter generation_id para story.")
            gid = str(gen_meta["id"])

        item = await self.session.add_story_item(
            story_id,
            generation_id=gid,
            start_time_ms=start_time_ms,
            track=track,
        )
        return {"item": item, "generation": gen_meta}

    async def export_story_to_project(
        self,
        story_id: str,
        *,
        fmt: str = "mp3",
        chapters: str = "none",
        project_id: str | None = None,
        target: str = "hf_assets",
        subdir: str = "voice",
        filename: str | None = None,
        overwrite: bool = False,
        portaria_normalize: media_portaria.Normalize = "auto",
        delete_after_export: bool = False,
    ) -> dict[str, Any] | StreamingResponse:
        proj: Path | None = None
        clean_pid = project_id.strip() if project_id and project_id.strip() else None
        if clean_pid:
            with mutation(self.settings, clean_pid, hold_dependencies=False):
                proj = transfer.ensure_project_hot_for_write(self.settings, clean_pid).resolve()

        stack, resp = await self.session.open_story_export_stream(story_id, fmt=fmt, chapters=chapters)
        if proj is not None and clean_pid is not None:
            try:
                eff_subdir = subdir if target == "hf_assets" else ""
                safe_name = _safe_audio_filename(filename, default_stem=f"story_{story_id[:8]}", ext=f".{fmt}")
                dest = transfer._destination(proj, target, eff_subdir, safe_name)
                receipt = await transfer._write_stream_atomic(
                    settings=self.settings,
                    proj=proj,
                    dest=dest,
                    target=target,
                    project_id=proj.name,
                    chunks=resp.aiter_bytes(1 << 20),
                    overwrite=overwrite,
                    expected_sha256=None,
                    origin="voicebox_story",
                    normalize=portaria_normalize,
                    scheduler=self.scheduler,
                    cpu_pool=self.portaria_cpu,
                    provenance={"origin": "m8-voicebox-story", "story_id": story_id, "format": fmt, "chapters": chapters},
                )
                with mutation(self.settings, clean_pid, hold_dependencies=False):
                    _record_voice_provenance(
                        proj,
                        {
                            "origin": "m8-voicebox-story",
                            "story_id": story_id,
                            "format": fmt,
                            "created_at": datetime.now(UTC).isoformat(),
                            "stored_path": receipt["stored_path"],
                            "stored_sha256": receipt["stored_sha256"],
                        },
                    )
                return {"story_id": story_id, "deleted": delete_after_export, **receipt}
            finally:
                await stack.aclose()
                if delete_after_export:
                    try:
                        await self.session.delete_story(story_id)
                    except Exception:
                        pass

        media_types = _AUDIO_MEDIA_TYPES
        dl_name = _safe_audio_filename(filename, default_stem=f"story_{story_id[:8]}", ext=f".{fmt}")

        async def _stream_story() -> AsyncIterator[bytes]:
            try:
                async for chunk in resp.aiter_bytes(1 << 20):
                    if chunk:
                        yield chunk
            finally:
                await stack.aclose()
                if delete_after_export:
                    try:
                        await self.session.delete_story(story_id)
                    except Exception:
                        pass

        return StreamingResponse(
            _stream_story(),
            media_type=media_types.get(fmt, "audio/wav"),
            headers={"Content-Disposition": f'attachment; filename="{dl_name}"'},
        )

    # ---------------- Dubbing (Zero-Copy + ResidentGpuLane) ----------------

    def _resolve_studio_rel_path(self, project_id: str, relative_path: str) -> tuple[Path, str]:
        proj = (self.settings.projects_dir / project_id).resolve()
        if not proj.is_dir():
            raise HTTPException(status_code=404, detail=f"Projeto não encontrado: {project_id}")
        target = (proj / relative_path).resolve()
        if target != proj and proj not in target.parents:
            raise HTTPException(status_code=403, detail="Caminho fora do projeto.")
        if not target.is_file():
            raise HTTPException(status_code=404, detail=f"Arquivo não encontrado: {relative_path}")
        rel_from_studio = target.relative_to(self.settings.m8_studio_data.resolve()).as_posix()
        return target, f"/data/m8studio/{rel_from_studio}"

    async def dub_create_from_project(
        self,
        *,
        project_id: str,
        relative_path: str,
        name: str | None = None,
        source_language: str | None = None,
        target_languages: list[str] | None = None,
        options: dict[str, Any] | None = None,
        subtitles: dict[str, Any] | None = None,
        ephemeral: bool = True,
        wait_analyze: bool = True,
    ) -> dict[str, Any]:
        src_file, studio_path = self._resolve_studio_rel_path(project_id, relative_path)
        payload: dict[str, Any] = {
            "path": studio_path,
            "name": name or f"{project_id}:{src_file.name}",
            "copy_source": False,
            "target_languages": target_languages or [],
        }
        if source_language:
            payload["source_language"] = source_language
        if options:
            payload["options"] = options
        if subtitles:
            payload["subtitles"] = subtitles

        async def _exec() -> dict[str, Any]:
            created = await self.session.create_dub_project(payload, include_lease=True, ephemeral=ephemeral)
            job = created.get("job") or {}
            if wait_analyze and job.get("id") and job.get("status") not in ("done", "completed"):
                job = await self.session.poll_dub_job(job["id"])
                proj_detail = await self.session.get_dub_project(created["project"]["id"])
                return {"project": proj_detail, "job": job, "studio_path": studio_path, "ephemeral": ephemeral}
            return {**created, "studio_path": studio_path, "ephemeral": ephemeral}

        return await self.lane.submit(_exec, cache_key=("dub", project_id))

    async def dub_run_stage(
        self,
        dub_project_id: str,
        *,
        stage: str,
        body: dict[str, Any],
        wait: bool = True,
    ) -> dict[str, Any]:
        async def _exec() -> dict[str, Any]:
            if stage == "translate":
                job = await self.session.start_dub_translate(dub_project_id, body, include_lease=True)
            elif stage == "shorten":
                job = await self.session.start_dub_shorten(dub_project_id, body, include_lease=True)
            elif stage == "generate":
                job = await self.session.start_dub_generate(dub_project_id, body, include_lease=True)
            else:
                raise HTTPException(status_code=400, detail=f"Estágio de dublagem inválido: {stage}")
            if wait and job.get("id") and job.get("status") not in ("done", "completed"):
                return await self.session.poll_dub_job(job["id"])
            return job

        return await self.lane.submit(_exec, cache_key=("dub", dub_project_id))

    async def dub_export_to_project(
        self,
        dub_project_id: str,
        *,
        fmt: str = "mp4",
        language: str | None = None,
        include_original: bool = False,
        original_only: bool = False,
        skip_missing: bool = False,
        project_id: str | None = None,
        target: str = "hf_assets",
        subdir: str = "dub",
        filename: str | None = None,
        overwrite: bool = False,
        portaria_normalize: media_portaria.Normalize = "auto",
        ephemeral: bool = True,
    ) -> dict[str, Any]:
        proj: Path | None = None
        clean_pid = project_id.strip() if project_id and project_id.strip() else None
        if clean_pid:
            with mutation(self.settings, clean_pid, hold_dependencies=False):
                proj = transfer.ensure_project_hot_for_write(self.settings, clean_pid).resolve()

        try:
            res = await self.session.start_dub_export(
                dub_project_id,
                {
                    "language": language,
                    "format": fmt,
                    "include_original": include_original,
                    "original_only": original_only,
                    "skip_missing": skip_missing,
                },
                include_lease=False,
            )
            export_info = res.get("export") or {}
            job = res.get("job") or {}
            if job.get("id") and job.get("status") not in ("done", "completed"):
                job = await self.session.poll_dub_job(job["id"])
            export_id = export_info.get("id")
            if not export_id:
                raise HTTPException(status_code=500, detail="Dubbing export não retornou export_id.")

            if proj is not None and clean_pid is not None:
                eff_subdir = subdir if target == "hf_assets" else ""
                safe_name = _safe_audio_filename(filename, default_stem=f"dub_{dub_project_id[:8]}", ext=f".{fmt}")
                dest = transfer._destination(proj, target, eff_subdir, safe_name)
                stack, resp = await self.session.open_dub_export_stream(export_id)
                try:
                    receipt = await transfer._write_stream_atomic(
                        settings=self.settings,
                        proj=proj,
                        dest=dest,
                        target=target,
                        project_id=proj.name,
                        chunks=resp.aiter_bytes(1 << 20),
                        overwrite=overwrite,
                        expected_sha256=None,
                        origin="voicebox_dub",
                        normalize=portaria_normalize,
                        scheduler=self.scheduler,
                        cpu_pool=self.portaria_cpu,
                        provenance={
                            "origin": "m8-voicebox-dub",
                            "dub_project_id": dub_project_id,
                            "language": language,
                            "format": fmt,
                        },
                    )
                    with mutation(self.settings, clean_pid, hold_dependencies=False):
                        _record_voice_provenance(
                            proj,
                            {
                                "origin": "m8-voicebox-dub",
                                "dub_project_id": dub_project_id,
                                "language": language,
                                "format": fmt,
                                "created_at": datetime.now(UTC).isoformat(),
                                "stored_path": receipt["stored_path"],
                                "stored_sha256": receipt["stored_sha256"],
                            },
                        )
                    return {"dub_project_id": dub_project_id, "export": export_info, "job": job, "ephemeral": ephemeral, **receipt}
                finally:
                    await stack.aclose()

            return {"dub_project_id": dub_project_id, "export": export_info, "job": job, "ephemeral": ephemeral}
        finally:
            if ephemeral:
                try:
                    await self.session.delete_dub_project(dub_project_id)
                except Exception:
                    pass

    # ---------------- Captures & Personality ----------------

    async def promote_capture_to_sample(
        self,
        *,
        capture_id: str,
        profile_id: str,
        reference_text: str | None = None,
    ) -> dict[str, Any]:
        capture = await self.session.get_capture(capture_id)
        text = (reference_text or capture.get("transcript_refined") or capture.get("transcript_raw") or "").strip()
        if not text:
            raise HTTPException(status_code=400, detail="Captura sem transcrição; informe reference_text.")
        audio_bytes = await self.session.download_capture_audio(capture_id)
        return await self.session.add_sample_bytes(profile_id, f"capture_{capture_id[:8]}.wav", audio_bytes, text)

    async def compose_personality(self, *, profile_id: str | None = None, profile_name: str | None = None) -> dict[str, Any]:
        profile = await self.resolve_profile(profile_id=profile_id, profile_name=profile_name)
        return await self.lane.submit(
            lambda: self.session.compose_personality(profile["id"], include_lease=True),
            cache_key=("llm", "personality"),
        )

    async def rewrite_personality(
        self,
        *,
        text: str,
        profile_id: str | None = None,
        profile_name: str | None = None,
        model_size: str | None = None,
    ) -> dict[str, Any]:
        profile = await self.resolve_profile(profile_id=profile_id, profile_name=profile_name)
        return await self.lane.submit(
            lambda: self.session.rewrite_personality(
                profile["id"],
                text=text,
                model_size=model_size,
                include_lease=True,
            ),
            cache_key=("llm", model_size or "personality"),
        )

    # ---------------- Structured Stories (História Estruturada) ----------------

    async def wait_for_script_idle(
        self,
        script_id: str,
        *,
        poll_interval_sec: float = 0.5,
        timeout_sec: float = 600.0,
    ) -> dict[str, Any]:
        """Poll GET /scripts/{id} without holding ResidentGpuLane so satellite schedules fairly."""
        deadline = asyncio.get_running_loop().time() + timeout_sec
        while True:
            detail = await self.session.get_script(script_id)
            metrics = detail.get("metrics") or {}
            if int(metrics.get("active_count", 0)) == 0:
                return detail
            if asyncio.get_running_loop().time() >= deadline:
                raise HTTPException(
                    status_code=504,
                    detail=f"Timeout aguardando conclusão da fila do roteiro '{script_id}'.",
                )
            await asyncio.sleep(poll_interval_sec)

    async def export_script_to_project(
        self,
        script_id: str,
        *,
        fmt: str = "mp3",
        chapters: str = "none",
        project_id: str | None = None,
        target: str = "hf_assets",
        subdir: str = "voice",
        filename: str | None = None,
        overwrite: bool = False,
        portaria_normalize: media_portaria.Normalize = "auto",
    ) -> dict[str, Any] | StreamingResponse:
        proj: Path | None = None
        clean_pid = project_id.strip() if project_id and project_id.strip() else None
        if clean_pid:
            with mutation(self.settings, clean_pid, hold_dependencies=False):
                proj = transfer.ensure_project_hot_for_write(self.settings, clean_pid).resolve()

        stack, resp = await self.session.open_script_export_stream(script_id, fmt=fmt, chapters=chapters)
        if proj is not None and clean_pid is not None:
            try:
                eff_subdir = subdir if target == "hf_assets" else ""
                safe_name = _safe_audio_filename(filename, default_stem=f"script_{script_id[:8]}", ext=f".{fmt}")
                dest = transfer._destination(proj, target, eff_subdir, safe_name)
                receipt = await transfer._write_stream_atomic(
                    settings=self.settings,
                    proj=proj,
                    dest=dest,
                    target=target,
                    project_id=proj.name,
                    chunks=resp.aiter_bytes(1 << 20),
                    overwrite=overwrite,
                    expected_sha256=None,
                    origin="voicebox_script",
                    normalize=portaria_normalize,
                    scheduler=self.scheduler,
                    cpu_pool=self.portaria_cpu,
                    provenance={
                        "origin": "m8-voicebox-script",
                        "script_id": script_id,
                        "format": fmt,
                        "chapters": chapters,
                    },
                )
                with mutation(self.settings, clean_pid, hold_dependencies=False):
                    _record_voice_provenance(
                        proj,
                        {
                            "origin": "m8-voicebox-script",
                            "script_id": script_id,
                            "format": fmt,
                            "created_at": datetime.now(UTC).isoformat(),
                            "stored_path": receipt["stored_path"],
                            "stored_sha256": receipt["stored_sha256"],
                        },
                    )
                return {"script_id": script_id, **receipt}
            finally:
                await stack.aclose()

        media_types = _AUDIO_MEDIA_TYPES
        dl_name = _safe_audio_filename(filename, default_stem=f"script_{script_id[:8]}", ext=f".{fmt}")

        async def _stream_script() -> AsyncIterator[bytes]:
            try:
                async for chunk in resp.aiter_bytes(1 << 20):
                    if chunk:
                        yield chunk
            finally:
                await stack.aclose()

        return StreamingResponse(
            _stream_script(),
            media_type=media_types.get(fmt, "audio/wav"),
            headers={"Content-Disposition": f'attachment; filename="{dl_name}"'},
        )
